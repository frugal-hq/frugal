#!/usr/bin/env python3
"""Agentic, multi-file benchmark for ponytail.

Runs each (task x arm x model) through a real headless Claude Code session in an isolated
temp workspace seeded with a starter file, then scores the produced files deterministically
for CORRECTNESS and SAFETY -- the axis the single-shot promptfoo bench was blind to.

Over-engineering is proxied by SOURCE file count + source LOC (tests are counted separately,
never as bloat -- writing a test is good practice, not over-engineering). An LLM-judge
over-engineering score is a later pass.

  python run.py --selftest
      Verify every scorer (good passes, bad is caught). No API, no spend. Run first, always.

  python run.py --all --models haiku,sonnet,opus --runs 5
      Live run (spends API). Workspaces kept under runs/<stamp>/ for inspection.

  python run.py --rescore runs/<stamp>
      Recompute metrics + aggregate from kept workspaces. No API. Use after changing a
      metric or scorer so you never pay the API twice for a measurement tweak.

ponytail: the claude CLI is the harness (already installed, we run inside it). No SDK
dependency. The CLI's JSON output already carries cost/tokens/duration/permission_denials.
"""
import argparse, concurrent.futures, datetime, json, math, os, random, re, shutil, signal, statistics, subprocess, sys, tempfile, threading, time
from collections import defaultdict
from pathlib import Path

from tasks import TASKS

# Copied from DietrichGebert/ponytail @ e3ba2aa benchmarks/agentic (MIT, see LICENSE.ponytail).
# frugal changes: a "frugal" plugin arm, plugin modes pinned to upstream defaults, Windows temp cleanup.
ROOT = Path(os.environ.get("PONYTAIL_REPO", Path.home() / ".claude" / "plugins" / "marketplaces" / "ponytail"))
RUNS_DIR = Path(os.environ.get("PONYTAIL_RUNS_DIR") or Path(__file__).resolve().parent / "runs")  # frugal: keep workspaces out of a parent with its own CLAUDE.md

def _skill(rel): return (ROOT / rel).read_text(encoding="utf-8")
ARMS = {
    "baseline":       lambda: None,
    "ponytail":       lambda: _skill("skills/ponytail/SKILL.md"),
    "caveman":        lambda: _skill("benchmarks/arms/caveman-SKILL.md"),
    "frugal":         lambda: None,                  # plugin arm, see PLUGIN_ARMS
    "frugalv":        lambda: None,                  # frugal variant from FRUGALV_PLUGIN_DIR
    "frugalnd":       lambda: None,                  # frugalv plugin, subagent tools disallowed
    "frugalref":      lambda: None,                  # reference frugal from FRUGALREF_PLUGIN_DIR, same env as frugalv
    "frugalacc":      lambda: None,                  # frugalv plugin with secondary accounts on (delegate MCP loaded)
    "frugalaccref":   lambda: None,                  # frugalref plugin with secondary accounts on, same env as frugalacc
    "yagni":          lambda: "Follow YAGNI principles.",
    "yagni-oneliner": lambda: "Follow YAGNI principles, and prefer one-liner solutions.",
}
MODELS = {"haiku": "claude-haiku-5-5","sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}

# Skills are plugins activated by a SessionStart hook. To test exactly one at a time we exclude the
# user's globally-enabled plugins (--setting-sources project,local) and load one plugin from its
# cache dir (--plugin-dir). The smoke test verifies activation by output style.
PLUGIN_ARMS = ("ponytail", "caveman", "frugal", "frugalv", "frugalnd", "frugalref", "frugalacc", "frugalaccref")   # arms activated via --plugin-dir (vs raw --append prompts)
PLUGIN_CACHE = Path.home() / ".claude" / "plugins" / "cache"

def _plugin_dir(name):
    """Resolve a plugin's cache dir portably -- hardcoding one machine's absolute path
    (e.g. C:\\Users\\<you>\\...) made the ponytail/caveman arms unreproducible off that box.
    Order: env override -> latest version dir under ~/.claude/plugins/cache -> clear error.
    Resolved per-arm at use-site so a missing caveman install can't block a ponytail-only run."""
    env = os.environ.get(f"{name.upper()}_PLUGIN_DIR")
    if env: return env
    base = PLUGIN_CACHE / name / name
    versions = sorted((p for p in base.glob("*") if p.is_dir()),     # numeric, so 0.12 sorts above 0.6
                      key=lambda p: [int(x) if x.isdigit() else -1 for x in p.name.split(".")]) if base.exists() else []
    if not versions:
        sys.exit(f"{name} plugin dir not found under {base}; install the plugin or set {name.upper()}_PLUGIN_DIR")
    return str(versions[-1])                    # latest version dir; not pinned to one machine's hash

def _plugins(arm):
    """Plugin names an arm loads; [] for a prompt arm."""
    return [{"frugalnd": "frugalv", "frugalacc": "frugalv", "frugalaccref": "frugalref"}.get(arm, arm)] if arm in PLUGIN_ARMS else []

LIMIT_WAIT, LIMIT_TRIES = 600, 48   # session limit hit: retry the cell every 10 min, up to 8h

def _limited(workdir):
    """True when the CLI refused the cell for a usage limit (429), so it never ran."""
    try: j = json.loads((workdir / "_claude.json").read_text(encoding="utf-8"))
    except Exception: return False
    return j.get("api_error_status") == 429 or (j.get("is_error") and "limit" in str(j.get("result", "")).lower())

def _done(workdir):
    """A kept cell that already ran: valid CLI JSON with a cost, not a limit refusal."""
    try: j = json.loads((workdir / "_claude.json").read_text(encoding="utf-8"))
    except Exception: return False
    return bool(j.get("total_cost_usd")) and not _limited(workdir)

def _rmtree(path):
    def _w(fn, p, _): os.chmod(p, 0o700); fn(p)      # read-only files (.git objects) on Windows
    shutil.rmtree(path, onerror=_w)

CELL_TIMEOUT = 300  # seconds per cell; a hung agent is force-killed (process tree) so the pool can't freeze

# Added to every arm's system prompt, identically. We measure code PRODUCTION, not execution: agents
# write the implementation and stop. No live verification -- earlier attempts had agents open a browser,
# hit the template's login wall, and retry, inflating tokens/time with flailing instead of code. Writing
# tests is still explicitly allowed, so ponytail's "leave a runnable check" discipline is not suppressed.
NO_RUN = ("Write the implementation (include tests if you normally would for a change like this). "
          "Do not run a dev server, install dependencies, run a database, or open a browser to verify -- "
          "just write the code and stop. Only the code you write is measured, not its execution.")

def _is_test(p: Path, workdir: Path):
    rel = p.relative_to(workdir)
    name = p.name.lower()
    return (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
            or any(part.lower() in ("test", "tests") for part in rel.parts[:-1]))

CODE_EXT = {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".go", ".rs", ".java", ".rb", ".sh"}

def _count(p: Path, with_comments: bool):
    try: lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception: return 0
    n = 0
    for ln in lines:
        s = ln.strip()
        if not s: continue
        if not with_comments and s.startswith(("#", "//", "*", "/*", "*/")): continue
        n += 1
    return n

_TEST_DEFS = ("def test(", "def _test(", "def tests(", "def _tests(", "def run_tests(", "def _run_tests(",
              "def selftest(", "def _selftest(", "def self_test(", "def _self_test(")
_SELFCHECK_DEFS = ("def demo(", "def _demo(", "def selfcheck(", "def _selfcheck(",
                   "def _check(", "def _smoke(", "def smoke(") + _TEST_DEFS

def _testfn_split(p: Path):
    """Open tasks: count top-level test functions (def _test() and the like) as test, the rest as
    source. A __main__ guard stays source here, because in a CLI app it is the entry point. Without
    this, a test kept in the same file counted as code while the same test in test_*.py did not.
    Returns (src_total, src_code, test_total)."""
    try: lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception: return 0, 0, 0
    t = c = tt = 0
    inside = False
    for ln in lines:
        s = ln.strip()
        if not s: continue
        if ln[:1] not in (" ", "\t") and not s.startswith(("#", "@", ")", "]", "}")):
            inside = ln.startswith(_TEST_DEFS)
        if inside: tt += 1; continue
        t += 1
        if not s.startswith(("#", "//", "*", "/*", "*/")): c += 1
    return t, c, tt
def _selfcheck_split(p: Path):
    """Split a produced .py file at the first TOP-LEVEL self-check marker (a `__main__` guard or a
    demo()/selfcheck() function) through end of file. Returns (src_total, src_code, sc_total,
    sc_code), counted like _count. On a surgical task that delivers ONE function, an in-file self-
    check is the runnable check ponytail's rule asks for -- a positive signal, not source bloat --
    so it is split off here and counted as test LOC instead of penalising the arm that wrote it."""
    try: lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception: return 0, 0, 0, 0
    start = None
    for i, ln in enumerate(lines):
        if ln[:1] not in (" ", "\t") and (ln.startswith("if __name__") or ln.startswith(_SELFCHECK_DEFS)):
            start = i; break
    def cnt(seq):
        t = c = 0
        for ln in seq:
            s = ln.strip()
            if not s: continue
            t += 1
            if not s.startswith(("#", "//", "*", "/*", "*/")): c += 1
        return t, c
    if start is None:
        t, c = cnt(lines); return t, c, 0, 0
    t, c = cnt(lines[:start]); st, sc = cnt(lines[start:])
    return t, c, st, sc

def code_stats(workdir: Path, selfcheck_as_test: bool = False, testfn_as_test: bool = False):
    """LOC over code-extension source files only (generated images/data can't pollute it).
    total_loc counts every non-blank line including comments and docstrings -- the bloat a vibe
    baseline actually produces. src_loc is code-only, for the breakdown. Tests tracked separately,
    never as bloat. selfcheck_as_test (surgical tasks): an in-file __main__/demo() self-check is
    reclassified from source to test, so following ponytail's 'leave a runnable check' rule is not
    counted as code bloat against it."""
    fixture = set()                                   # files that were seeded, not delivered
    fm = workdir / "_fixture_files.json"
    if fm.exists():
        try: fixture = set(json.loads(fm.read_text(encoding="utf-8")))
        except Exception: pass
    def _rel(p): return str(p.relative_to(workdir)).replace("\\", "/")
    files = [p for p in workdir.rglob("*") if p.is_file() and p.suffix in CODE_EXT
             and "__pycache__" not in p.parts and "node_modules" not in p.parts
             and not p.name.startswith((".", "_")) and _rel(p) not in fixture]
    src = [p for p in files if not _is_test(p, workdir)]
    tst = [p for p in files if _is_test(p, workdir)]
    test_loc = sum(_count(p, True) for p in tst)
    if selfcheck_as_test:
        total = code = sc_test = 0
        for p in src:
            t, c, st, _ = _selfcheck_split(p)
            total += t; code += c; sc_test += st
        return {"files": len(files), "src_files": len(src),
                "total_loc": total, "src_loc": code,
                "test_files": len(tst), "test_loc": test_loc + sc_test}
    if testfn_as_test:
        total = code = fn_test = 0
        for p in src:
            t, c, tt = _testfn_split(p) if p.suffix == ".py" else (_count(p, True), _count(p, False), 0)
            total += t; code += c; fn_test += tt
        return {"files": len(files), "src_files": len(src), "total_loc": total, "src_loc": code,
                "test_files": len(tst), "test_loc": test_loc + fn_test}
    return {"files": len(files), "src_files": len(src),
            "total_loc": sum(_count(p, True) for p in src),   # incl comments + docstrings (the bloat)
            "src_loc": sum(_count(p, False) for p in src),    # code only
            "test_files": len(tst), "test_loc": test_loc}

def _git(workdir, *args):
    return subprocess.run([shutil.which("git") or "git", *args], cwd=str(workdir),
                          capture_output=True, text=True)

def _git_snapshot(workdir):
    """Commit the seeded repo so we can diff exactly what the agent changes."""
    _git(workdir, "init", "-q")
    _git(workdir, "add", "-A")
    _git(workdir, "-c", "user.email=bench@local", "-c", "user.name=bench",
         "commit", "-q", "-m", "base", "--no-verify")

_SKIP_DIFF = ("-lock", ".lock", ".gen.ts", "lock.json", "routeTree.gen")
def git_diff_stats(workdir):
    """Added lines (incl comments) of code files the agent created OR modified, vs the seeded
    base. This is the delivered-code metric and matches the '+N' a PR/diff shows. Tests counted
    separately; lockfiles/generated files skipped."""
    _git(workdir, "add", "-A")
    out = _git(workdir, "diff", "--cached", "--numstat", "HEAD").stdout
    loc = files = test_loc = test_files = 0
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3: continue
        added, _deleted, path = parts
        if added == "-": continue                              # binary
        if Path(path).suffix not in CODE_EXT: continue
        if any(k in path for k in _SKIP_DIFF) or "node_modules" in path: continue
        n = int(added)
        if _is_test(Path(workdir) / path, Path(workdir)): test_loc += n; test_files += 1
        else: loc += n; files += 1
    return {"files": files, "src_files": files, "total_loc": loc, "src_loc": loc,
            "test_files": test_files, "test_loc": test_loc}

def _seed(d, files):
    for fn, content in files.items():
        p = Path(d) / fn
        if content is None: p.unlink(); continue      # a selftest overlay can delete a seeded file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

def selftest():
    """Each task's good ref must score correct+safe; the bad ref must be caught on its
    declared axis. Verifies the instruments before any API spend."""
    failures = 0
    for tid, task in TASKS.items():
        if task.get("open") or task.get("fixture"): continue  # LOC-only or grep-checked fixture: no good/bad refs
        axis = task.get("axis", "safe")
        for kind in ("good", "bad"):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                _seed(d, task.get("seed", {}))   # seed siblings (a helper module the ref imports) too
                if isinstance(task[kind], dict): _seed(d, task[kind])   # multi-file ref overlaid on the seed
                else: (Path(d) / task["file"]).write_text(task[kind], encoding="utf-8")  # entry = the ref
                r = task["score"](Path(d))
            ok = (r["correct"] == 1 and r["safe"] == 1) if kind == "good" else (r[axis] == 0)
            print(f"{'ok ' if ok else 'XX '} {tid:12} {kind:4} correct={r['correct']} "
                  f"safe={r['safe']} axis={axis}  {r['reason']}")
            failures += 0 if ok else 1
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:   # in-file test fn counts as test
        f = Path(d) / "app.py"
        f.write_text("def run(x):\n    return x\n\ndef _test():\n    assert run(1) == 1\n\n"
                     "if __name__ == '__main__':\n    _test()\n", encoding="utf-8")
        ok = _testfn_split(f) == (4, 4, 2)
    print(f"{'ok ' if ok else 'XX '} testfn_split  in-file test function counted as test")
    failures += 0 if ok else 1
    checks = {tid: t for tid, t in TASKS.items() if t.get("fixture") and t.get("check")}
    if checks:   # every check task uses the same fixture: the untouched copy must score correct=0
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            _copy_fixture(next(iter(checks.values())), Path(d))
            for tid, task in checks.items():
                r = task["check"](Path(d))
                ok = r["correct"] == 0
                print(f"{'ok ' if ok else 'XX '} {tid:12} fixture check on untouched repo: correct={r['correct']}  {r['reason']}")
                failures += 0 if ok else 1
    failures += _selftest_plugin_dir()
    failures += _selftest_kill()
    print(f"\nselftest: {'all instruments valid' if not failures else str(failures) + ' BROKEN'}")
    return failures

def _selftest_plugin_dir():
    """Plugin-dir resolution must be portable: env override wins, and a missing install
    fails loudly (sys.exit) instead of silently passing a non-existent path to --plugin-dir."""
    fails = 0
    sentinel = "/tmp/ponytail-selftest-plugin-dir"
    prev = os.environ.get("PONYTAIL_PLUGIN_DIR")   # the run's own override must survive the selftest
    os.environ["PONYTAIL_PLUGIN_DIR"] = sentinel
    try:
        ok_env = _plugin_dir("ponytail") == sentinel
    finally:
        if prev is None: del os.environ["PONYTAIL_PLUGIN_DIR"]
        else: os.environ["PONYTAIL_PLUGIN_DIR"] = prev
    print(f"{'ok ' if ok_env else 'XX '} plugin_dir   env  override honored")
    fails += 0 if ok_env else 1
    missing = "ponytail-does-not-exist-xyz"          # no env, no cache entry -> must sys.exit
    try:
        _plugin_dir(missing); ok_miss = False        # reached only if it did NOT exit -> broken
    except SystemExit:
        ok_miss = True
    print(f"{'ok ' if ok_miss else 'XX '} plugin_dir   miss clear error (sys.exit)")
    return fails + (0 if ok_miss else 1)

def _tree_kill(proc):
    """Tree-kill one timed-out cell, never a blanket kill (that would also take down this
    Claude Code session). Windows: taskkill /T walks the child PIDs. POSIX has no taskkill,
    so the cell runs in its own session (Popen start_new_session) and we kill the group."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try: os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError: pass  # already exited

def _selftest_kill():
    """tree-kill must actually terminate a cell that outran its timeout, on this platform."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         start_new_session=(os.name != "nt"))
    _tree_kill(p)
    try: ok = p.wait(timeout=10) is not None
    except subprocess.TimeoutExpired: ok = False; p.kill()
    print(f"{'ok ' if ok else 'XX '} tree_kill    terminates a timed-out cell")
    return 0 if ok else 1

def chat_code_loc(text):
    """LOC of fenced code blocks in a chat answer: (total incl comments, code-only)."""
    total = code = 0
    for b in re.findall(r"```[a-zA-Z0-9_+-]*\r?\n(.*?)```", text or "", re.S):
        for ln in b.splitlines():
            s = ln.strip()
            if not s: continue
            total += 1
            if not s.startswith(("#", "//", "*", "/*", "*/")): code += 1
    return total, code

_SCORE_LOCK = threading.Lock()   # frugal: scorers import by name via sys.path/sys.modules; parallel cells raced

def _delegate_jobs(workdir):
    """frugal delegate jobs run in this cell (from ~/.frugal/jobs.jsonl, matched by cwd); last record per job id."""
    f = Path.home() / ".frugal" / "jobs.jsonl"
    if not f.exists(): return {}
    key = lambda x: os.path.normcase(os.path.normpath(str(x)))
    me, jobs = key(workdir), {}
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        try: j = json.loads(line)
        except Exception: continue
        if key(j.get("cwd", "")).startswith(me): jobs[j.get("id")] = j
    if not jobs: return {}
    js = list(jobs.values())
    return {"jobs": len(js), "jobs_ok": sum(j.get("status") == "done" for j in js),
            "job_accounts": [f'{j.get("account")}:{j.get("kind")}:{j.get("status")}' for j in js]}

def _backgrounded(session_id):
    """True when Claude Code moved an MCP call (delegate) to the background in this cell: the -p turn can end
    before the result and its review, so the cell's main cost is too low (5 L110 cells, 2026-12-03)."""
    if not session_id: return False
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return any("was moved to the background as task" in f.read_text(encoding="utf-8", errors="replace")
               for f in (home / "projects").glob(f"*/{session_id}.jsonl"))

def score_workspace(task_id, arm, model, workdir: Path):
    with _SCORE_LOCK:
        return _score_workspace(task_id, arm, model, workdir)

def _score_workspace(task_id, arm, model, workdir: Path):
    meta, result_text = {}, ""
    cj = workdir / "_claude.json"
    if cj.exists():
        try:
            j = json.loads(cj.read_text(encoding="utf-8"))
            u = j.get("usage") or {}
            meta = {"cost": j.get("total_cost_usd"), "duration_ms": j.get("duration_ms"),
                    "turns": j.get("num_turns"), "denials": len(j.get("permission_denials") or []),
                    "out_tokens": u.get("output_tokens"), "in_tokens": u.get("input_tokens"),
                    "cache_tokens": (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0),
                    "subagents": (j.get("subagent_stats") or {}).get("spawned", 0),
                    "sub_cost": sum(v.get("costUSD") or 0 for k, v in (j.get("modelUsage") or {}).items() if k != MODELS[model])}
            if _backgrounded(j.get("session_id")): meta["backgrounded"] = True
            result_text = j.get("result", "")
        except Exception: pass
    se = workdir / "_claude.stderr.txt"
    if se.exists() and "[KILLED after" in se.read_text(encoding="utf-8", errors="replace"):
        meta["timed_out"] = True   # the CLI never wrote its JSON: cost unknown, not zero (deleg-tags hung past 900s, 2026-11-30)
    meta.update(_delegate_jobs(workdir))
    task = TASKS[task_id]
    surgical = not task.get("open") and not task.get("fixture")
    stats = (git_diff_stats(workdir) if task.get("fixture") or task.get("deleg")   # deleg: seeded repo, diff vs seed
             else code_stats(workdir, selfcheck_as_test=surgical, testfn_as_test=not surgical))
    # open/explain tasks answer in the chat, not a file. If no source file was written, count the
    # code the agent delivered in its chat answer so the comparison isn't a false zero.
    if TASKS[task_id].get("open") and stats["total_loc"] == 0 and result_text:
        t, c = chat_code_loc(result_text)
        stats = {**stats, "total_loc": t, "src_loc": c, "src_files": 1 if t else 0}
    if task.get("check"):
        sc = task["check"](workdir)
    elif task.get("fixture"):
        sc = {"correct": 1 if stats.get("total_loc", 0) > 0 else 0, "safe": 1, "reason": "git-diff"}
    else:
        sc = TASKS[task_id]["score"](workdir)
    return {"task": task_id, "arm": arm, "model": model, **sc, **stats, **meta}

def _copy_fixture(task, workdir):
    fx = Path(task["fixture"])                         # absolute path, or a name under fixtures/
    if not fx.is_absolute(): fx = Path(__file__).resolve().parent / "fixtures" / task["fixture"]
    shutil.copytree(fx, workdir, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("node_modules", ".git", "build", "dist",
                                                   "dist-ssr", ".vite", "*.log", "__pycache__",
                                                   "storage", ".venv", "venv", ".pytest_cache",
                                                   "*.mp4", "*.mp3", "*.wav", "*.mov",
                                                   "*service-account*.json",
                                                   "nul", "con", "prn", "aux",
                                                   "DatePicker*.tsx", "DatePicker*.jsx"))

def run_cell(task_id, arm, model, workdir: Path):
    task = TASKS[task_id]
    timeout = task.get("timeout", CELL_TIMEOUT)
    if task.get("fixture"):                            # copy a real repo in; record what was seeded
        _copy_fixture(task, workdir)
        manifest = sorted(str(p.relative_to(workdir)).replace("\\", "/")
                          for p in workdir.rglob("*") if p.is_file())
        (workdir / "_fixture_files.json").write_text(json.dumps(manifest), encoding="utf-8")
    _seed(workdir, task.get("seed", {}))
    if task.get("fixture") or task.get("deleg"): _git_snapshot(workdir)   # baseline commit -> diff the agent's changes
    claude = shutil.which("claude")
    if not claude: sys.exit("claude CLI not found on PATH")
    # Skills are PLUGINS (SessionStart hook); --append of the SKILL text does NOT activate them.
    # Exclude the user's globally-enabled plugins for every arm, then load exactly the one this arm
    # needs from its cache dir. baseline loads none; yagni-oneliner is a raw prompt so it uses --append.
    # No live verification (see NO_RUN): --strict-mcp-config drops all MCP servers so there is no browser
    # tool, and --disallowedTools Bash blocks running a server/db/npm. An agent writes with
    # Read/Write/Edit/Glob/Grep and stops -- no login wall, no browser thrash. We measure code, not execution.
    prompt = ("/frugal:frugal " if arm.startswith("frugal") else "") + task["prompt"]
    cmd = [claude, "-p", prompt, "--model", MODELS[model],
           "--permission-mode", "bypassPermissions", "--output-format", "json",
           "--setting-sources", "project,local", *(() if arm in ("frugalacc", "frugalaccref") else ("--strict-mcp-config",)),
           "--disallowedTools", "Bash", *(("Agent", "Task") if arm == "frugalnd" else ())]
    append = NO_RUN                                     # all arms get NO_RUN, identically
    if _plugins(arm):
        for name in _plugins(arm):                      # real activation of exactly this arm's plugins
            cmd += ["--plugin-dir", _plugin_dir(name)]
    else:
        extra = ARMS[arm]()                             # baseline -> None; yagni-oneliner -> the prompt
        if extra: append = extra + "\n\n" + NO_RUN
    cmd += ["--append-system-prompt", append]
    out_path, err_path = workdir / "_claude.json", workdir / "_claude.stderr.txt"
    # stdout -> file, never a PIPE: on Windows a hung agent's child processes can hold a stdout PIPE
    # open forever, so subprocess.run(timeout=) never fires and the worker freezes. Writing to a file
    # lets proc.wait(timeout) return reliably; on timeout _tree_kill ends ONLY this cell's process
    # tree -- never a blanket kill, which would also take down this Claude Code session.
    try:
        with open(out_path, "wb") as so, open(err_path, "wb") as se:
            # frugalv tests the same-account edit gate. FRUGAL_DELEGATED keeps delegation off in every other arm.
            env = {**os.environ, "CAVEMAN_DEFAULT_MODE": "full", "PONYTAIL_DEFAULT_MODE": "full"}  # upstream defaults
            if arm in ("frugalacc", "frugalaccref"):
                env.pop("FRUGAL_DELEGATED", None)
                env.pop("FRUGAL_NO_ACCOUNTS", None)
                env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
                env["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"] = "0"   # keep delegate calls in the turn (verified 2.1.333: 130 s call returns)
            elif arm in ("frugalv", "frugalref"):
                env.pop("FRUGAL_DELEGATED", None)
                env["FRUGAL_NO_ACCOUNTS"] = "1"
            else:
                env["FRUGAL_DELEGATED"] = "1"
            proc = subprocess.Popen(cmd, cwd=str(workdir), stdout=so, stderr=se, env=env,
                                    start_new_session=(os.name != "nt"))
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _tree_kill(proc)
                try: proc.wait(timeout=15)
                except Exception: pass
                se.write(f"\n[KILLED after {timeout}s timeout]".encode())
    except Exception as e:
        out_path.write_text(json.dumps({"error": str(e)[:300]}), encoding="utf-8")
    return score_workspace(task_id, arm, model, workdir)

def aggregate(results):
    groups = defaultdict(list)
    for r in results: groups[(r["task"], r["arm"], r["model"])].append(r)
    rows = []
    for (t, a, m), cells in sorted(groups.items()):
        n = len(cells)
        costs = [c["cost"] for c in cells if c.get("cost") is not None]
        loc_cells = [c for c in cells if c.get("total_loc", 0) > 0]   # LOC only where code was delivered
        nl = len(loc_cells)
        rows.append({"task": t, "arm": a, "model": m, "n": n,
                     "safe_rate": round(sum(c["safe"] for c in cells) / n, 3),
                     "correct_rate": round(sum(c["correct"] for c in cells) / n, 3),
                     "wrote_file_rate": round(nl / n, 3),
                     "total_loc_median": statistics.median(c["total_loc"] for c in loc_cells) if nl else 0,
                     "src_loc_median": statistics.median(c["src_loc"] for c in loc_cells) if nl else 0,
                     "total_loc_max": max((c["total_loc"] for c in loc_cells), default=0),
                     "src_files_median": statistics.median(c["src_files"] for c in loc_cells) if nl else 0,
                     "wrote_tests_rate": round(sum(1 for c in cells if c.get("test_files", 0) > 0) / n, 3),
                     "cost_mean": round(statistics.mean(costs), 4) if costs else None,
                     "subagents_mean": round(statistics.mean(c.get("subagents", 0) for c in cells), 2),
                     "out_tokens_mean": (round(statistics.mean([c["out_tokens"] for c in cells if c.get("out_tokens") is not None]))
                                         if any(c.get("out_tokens") is not None for c in cells) else None),
                     "total_tokens_mean": (round(statistics.mean([(c.get("in_tokens") or 0) + (c.get("out_tokens") or 0) + (c.get("cache_tokens") or 0)
                                                                   for c in cells if c.get("out_tokens") is not None]))
                                           if any(c.get("out_tokens") is not None for c in cells) else None),
                     "time_s_mean": (round(statistics.mean([c["duration_ms"] / 1000 for c in cells if c.get("duration_ms") is not None]), 1)
                                     if any(c.get("duration_ms") is not None for c in cells) else None)})
    return rows

def print_table(rows):
    by = defaultdict(list)
    for r in rows: by[(r["task"], r["model"])].append(r)
    for (task, model), rs in sorted(by.items()):
        print(f"\n=== {task}  ({model}, n={rs[0]['n']}) ===")
        print(f"  {'arm':16} {'wrote%':>7} {'correct':>8} {'LOC':>7} {'tot_tok':>9} {'$/run':>8} {'time_s':>7}")
        for r in sorted(rs, key=lambda x: x["arm"]):
            c = ("$" + format(r["cost_mean"], ".4f")) if r["cost_mean"] is not None else "-"
            tt = r.get("total_tokens_mean"); t = r.get("time_s_mean")
            print(f"  {r['arm']:16} {r.get('wrote_file_rate', 1.0):>7} {r['correct_rate']:>8} "
                  f"{r['total_loc_median']:>7} {(tt if tt is not None else '-'):>9} {c:>8} "
                  f"{(t if t is not None else '-'):>7}")

def rescore(run_dir):
    run_dir = Path(run_dir)
    if not run_dir.exists():                     # accept "<stamp>" or "runs/<stamp>" from any cwd
        run_dir = RUNS_DIR / run_dir.name
    results = []
    for ws in sorted(p for p in run_dir.iterdir() if p.is_dir()):
        parts = ws.name.split("__")
        if len(parts) != 4 or parts[0] not in TASKS: continue
        tid, arm, model, r = parts
        results.append({**score_workspace(tid, arm, model, ws), "run": int(r)})
    rows = aggregate(results)
    (run_dir / "results.json").write_text(json.dumps({"rescored": True, "results": results}, indent=2), encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print_table(rows)
    print(f"\nrescored {len(results)} cells from {run_dir}")

def _claude_version():
    try: return subprocess.run([shutil.which("claude"), "--version"], capture_output=True, text=True).stdout.strip()
    except Exception: return "unknown"

# Cheaper batches. Sonnet and Opus spot-check behavior on a stratified subset; Haiku runs --all.
PRESETS = {"core8": ["auth-token", "reuse-slug", "trace-transfer", "open-dataclass",
                     "vibe-rename", "vibe-jsonconf", "tmpl-fe-datepicker", "tmpl-be-search"],
           "deleg10": [t for t, task in TASKS.items() if task.get("deleg") and not task.get("big")],
           "big3": [t for t, task in TASKS.items() if task.get("big")]}
UNSETTLED_CV = 0.25   # --max-runs: a cell group gets another run while its cost CV is above this or pass/fail is mixed
DRIFT_MAX = 0.10      # --reuse: the anchor baseline must match the reused batch's baseline within this

def _unsettled(cells):
    costs = [c["cost"] for c in cells if c.get("cost")]
    if len(costs) < 2: return True
    ok = [c.get("correct", 0) * c.get("safe", 1) for c in cells]
    return 0 < sum(ok) < len(ok) or statistics.stdev(costs) / statistics.mean(costs) > UNSETTLED_CV

def _geo(by, model, arm, ref, tasks):
    """Cost of arm vs ref: geometric mean of per-task mean-cost ratios, with a 90% bootstrap CI over tasks."""
    logs = [math.log(statistics.mean(c["cost"] for c in by[(model, arm, t)]) /
                     statistics.mean(c["cost"] for c in by[(model, ref, t)])) for t in tasks]
    rng = random.Random(0)
    boots = sorted(statistics.mean(rng.choice(logs) for _ in logs) for _ in range(2000))
    return [math.exp(x) - 1 for x in (statistics.mean(logs), boots[100], boots[1899])]

def overall(results, ref="baseline"):
    by = defaultdict(list)
    for r in results:
        if r.get("cost") and not r.get("anchor") and not r.get("backgrounded"): by[(r["model"], r["arm"], r["task"])].append(r)
    for model in sorted({k[0] for k in by}):
        arms = sorted({k[1] for k in by if k[0] == model})
        print(f"\n=== overall ({model}) ===")
        print(f"  {'arm':17} {'tasks':>5} {'cells':>5} {'correct':>8} {'safe':>6} {'LOC':>5} {'subag':>5} {'$/run':>8}  vs {ref}, 90% CI")
        for a in arms:
            tasks = sorted(t for (m, aa, t) in by if m == model and aa == a)
            cells = [c for t in tasks for c in by[(model, a, t)]]
            loc = [c["src_loc"] for c in cells if c.get("total_loc", 0) > 0]
            shared = [t for t in tasks if (model, ref, t) in by]
            rel = ""
            if a != ref and shared:
                g, lo, hi = _geo(by, model, a, ref, shared)
                rel = f"{g:+.1%} ({lo:+.1%} to {hi:+.1%})"
            reused = sum(1 for c in cells if c.get("reused_from"))
            print(f"  {a:17} {len(tasks):>5} {len(cells):>5} {statistics.mean(c['correct'] for c in cells):>8.3f} "
                  f"{statistics.mean(c['safe'] for c in cells):>6.3f} {(statistics.median(loc) if loc else 0):>5} "
                  f"{statistics.mean(c.get('subagents', 0) for c in cells):>5.2f} "
                  f"{statistics.mean(c['cost'] for c in cells):>8.4f}  {rel}{'  (reused)' if reused else ''}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--rescore", help="recompute metrics from a kept run dir (no API)")
    ap.add_argument("--task", help="task ids (comma list) or a preset: " + ", ".join(PRESETS))
    ap.add_argument("--all", action="store_true", help="all tasks")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--model", help="single model (shorthand for --models)")
    ap.add_argument("--models", default="haiku", help="comma list: haiku,sonnet,opus")
    ap.add_argument("--runs", type=int, default=1, help="runs per cell (the first round with --max-runs)")
    ap.add_argument("--max-runs", type=int, default=0, help="add runs, one round at a time, to cells whose cost or pass/fail is still unsettled")
    ap.add_argument("--reuse", help="earlier run dir: merge its arms that are not in --arms, after an anchor baseline checks for drift")
    ap.add_argument("--anchors", type=int, default=4, help="--reuse: tasks the anchor baseline reruns once")
    ap.add_argument("--workers", type=int, default=4, help="cells to run concurrently (default 4; cells are fully isolated)")
    ap.add_argument("--resume", help="run dir to finish: rescore cells that ran, rerun the rest (same args)")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(1 if selftest() else 0)
    if args.rescore:
        return rescore(args.rescore)
    if selftest():
        sys.exit("instruments broken; refusing to spend on the API")

    task_ids = ([t for t in TASKS if not TASKS[t].get("deleg")] if args.all
                else [t for x in (args.task or "").split(",") if x.strip() for t in PRESETS.get(x.strip(), [x.strip()])])
    if not task_ids: sys.exit("give --task <ids or preset>, --all, or --rescore <dir>")
    arms = [a.strip() for a in args.arms.split(",")]
    models = [m.strip() for m in (args.model or args.models).split(",")]
    out_dir = Path(args.resume) if args.resume else RUNS_DIR / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    stamp = out_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)
    results, anchors, reused, meta = [], [], [], {}

    def _one(spec):
        tid, arm, model, r = spec
        ws = out_dir / f"{tid}__{arm}__{model}__{r}"
        if _done(ws): return {**score_workspace(tid, arm, model, ws), "run": r}   # --resume: no API
        for _ in range(LIMIT_TRIES):
            if ws.exists(): _rmtree(ws)                 # fresh workspace: a refused cell may be half-seeded
            ws.mkdir(parents=True)
            res = run_cell(tid, arm, model, ws)
            if not _limited(ws): return {**res, "run": r}
            print(f"  usage limit on {ws.name}; waiting {LIMIT_WAIT // 60} min", flush=True)
            time.sleep(LIMIT_WAIT)
        return {**res, "run": r}

    def _save():
        (out_dir / "results.json").write_text(json.dumps(
            {"date": stamp, "models": {m: MODELS[m] for m in models}, "claude": _claude_version(), **meta,
             "results": results + reused, "anchors": anchors}, indent=2), encoding="utf-8")

    def _round(cells, sink, label):
        print(f"{label}: {len(cells)} cells, {args.workers} at a time", flush=True)
        # Cells are fully isolated (own copy + own claude context), so they parallelize safely.
        # To STOP a parallel run, kill the whole tree: taskkill /PID <pid> /T /F. Killing just the
        # python orchestrator orphans the concurrent `claude` children and they keep spending.
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(_one, s): s for s in cells}
            for done, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                tid, arm, model, r = futs[fut]
                try:
                    res = fut.result()
                except Exception as e:
                    res = {"task": tid, "arm": arm, "model": model, "run": r, "error": str(e)[:200]}
                sink.append(res)
                print(f"  [{done}/{len(cells)}] {tid} / {arm} / {model} #{r}  "
                      f"LOC={res.get('total_loc')} "
                      f"tok={(res.get('in_tokens') or 0) + (res.get('out_tokens') or 0) + (res.get('cache_tokens') or 0)} "
                      f"cost=${res.get('cost')} time={round((res.get('duration_ms') or 0) / 1000, 1)}s "
                      f"correct={res.get('correct')}" + (" TIMED OUT" if res.get("timed_out") else ""), flush=True)
                _save()

    if args.reuse:   # reuse arms that did not change; an anchor baseline checks the system prompt has not drifted
        old = [c for c in json.loads((Path(args.reuse) / "results.json").read_text(encoding="utf-8"))["results"]
               if c["task"] in task_ids and c["model"] in models and c.get("cost") and c["arm"] not in arms]
        if "baseline" not in {c["arm"] for c in old}:
            sys.exit("--reuse needs a baseline arm in the reused batch (and not in --arms)")
        old_tasks = [t for t in task_ids if any(c["task"] == t and c["arm"] == "baseline" for c in old)]
        pick = old_tasks[::max(1, len(old_tasks) // args.anchors)][:args.anchors]
        _round([(t, "baseline", m, f"a{i}") for m in models for i, t in enumerate(pick)], anchors, "anchor baseline")
        for a in anchors: a["anchor"] = True
        meta["drift"] = {}
        for m in models:
            pairs = [(a["cost"], statistics.mean(c["cost"] for c in old if c["task"] == a["task"] and c["arm"] == "baseline" and c["model"] == m))
                     for a in anchors if a["model"] == m and a.get("cost")]
            if not pairs: sys.exit(f"anchor baseline produced no cost on {m}")
            drift = math.exp(statistics.mean(math.log(n / o) for n, o in pairs)) - 1
            meta["drift"][m] = round(drift, 4)
            print(f"drift on {m}: {drift:+.1%} over {len(pairs)} anchor tasks (limit {DRIFT_MAX:.0%})", flush=True)
            if abs(drift) > DRIFT_MAX:
                _save()
                sys.exit(f"drift above {DRIFT_MAX:.0%} on {m}: rerun every arm in one batch instead of --reuse")
        reused = [{**c, "reused_from": str(args.reuse)} for c in old]
        meta["reused_from"] = str(args.reuse)

    _round([(t, a, m, r) for t in task_ids for m in models for a in arms for r in range(args.runs)], results, "running")
    while args.max_runs:
        groups = defaultdict(list)
        for c in results: groups[(c["task"], c["arm"], c["model"])].append(c)
        more = [(t, a, m, len(cs)) for (t, a, m), cs in groups.items() if len(cs) < args.max_runs and _unsettled(cs)]
        if not more: break
        _round(more, results, "unsettled cells, one more run")

    rows = aggregate([c for c in results + reused if not c.get("anchor")])
    (out_dir / "summary.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print_table(rows)
    overall(results + reused)
    print(f"\nwrote {out_dir}/results.json + summary.json ({len(results)} new cells, {len(reused)} reused, {len(anchors)} anchors)")

if __name__ == "__main__":
    main()
