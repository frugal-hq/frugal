"""Zero-token checks of hooks/session_count.py: what it injects for a given transcript.

Usage: python bench/hook_test.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOADED = {"skill": "frugal"}
CORE = {"toolUseResult": "1\t# Frugal: core (tasks over 3 tool calls)"}
SESSION = {"attachment": {"hookEvent": "UserPromptSubmit", "content": "x\n# Frugal: session\n"}}
CODE = {"r": "# Frugal: code"}
LITE = {"r": "# Frugal: scoped code"}
UI = {"r": "# Frugal: UI"}
COMPACT = {"type": "system", "subtype": "compact_boundary"}


def usage(tokens):
    return {"message": {"usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": tokens}}}


def notice(k):
    return {"attachment": {"hookEvent": "UserPromptSubmit", "content": f"frugal: the context is about {k}k tokens"}}


def run(tmp, n, prompt, *lines, cwd=None, delegated=False):
    sid = f"s{abs(hash((n, prompt, json.dumps(lines))))}"
    path = os.path.join(tmp, sid + ".jsonl").replace("\\", "/")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(x, separators=(",", ":")) + "\n" for x in lines)  # compact, as Claude Code writes them
    with open(os.path.join(tmp, "count-" + sid), "w") as f:
        f.write(str(n - 1))
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": ROOT, "CLAUDE_PLUGIN_DATA": tmp, "CLAUDE_CONFIG_DIR": tmp}
    env.pop("FRUGAL_DELEGATED", None)
    if delegated:
        env["FRUGAL_DELEGATED"] = "1"
    stdin = json.dumps({"session_id": sid, "transcript_path": path, "prompt": prompt, "cwd": cwd}, ensure_ascii=False)
    return subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "session_count.py")], input=stdin, env=env,
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout


def has(out, *parts):
    return all(p in out for p in parts)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        empty, proj = os.path.join(tmp, "empty"), os.path.join(tmp, "proj")
        os.mkdir(empty)
        os.mkdir(proj)
        open(os.path.join(proj, "package.json"), "w").close()
        repo = os.path.join(tmp, "repo")
        os.mkdir(repo)
        for i in range(8):
            with open(os.path.join(repo, f"m{i}.py"), "w") as f:
                f.write(f"def helper{i}():\n    pass\n")
        big = [LOADED] + [{"type": "user", "origin": {"kind": "human"}, "pad": "x" * 2000, **usage(1000)}] * 1000
        start = time.perf_counter()
        big_out = run(tmp, 3, "fix the bug in a.py", *big)
        big_time = time.perf_counter() - start
        handoff = "\n/frugal\nGoal: Revisar el texto\n"
        handoff_notice = 'frugal: the pasted text has a /frugal line, which does not run as a command. Before anything else, call Skill frugal:frugal with args "", then answer the user.\n'
        language_notice = "frugal: reply in es unless the user writes in another language.\n"
        fallback = "frugal: until the code rules load,"
        correction = "frugal: this message may correct how you work."
        memory_notice = "frugal: after the current task, tidy MEMORY.md"
        for name, memory in (("Frugal Deck_Sessions", "x\n" * 41), ("long", "x" * 5001),
                             ("small", "x\n"), ("limit", ("x" * 124 + "\n") * 40)):
            cwd = os.path.join(tmp, name)
            os.mkdir(cwd)
            slug = "".join(c if c.isalnum() else "-" for c in cwd)
            directory = os.path.join(tmp, "projects", slug, "memory")
            os.makedirs(directory)
            with open(os.path.join(directory, "MEMORY.md"), "w", encoding="utf-8", newline="\n") as f:
                f.write(memory)
        many_lines = os.path.join(tmp, "Frugal Deck_Sessions")
        cases = [
            ("pasted handoff with language", run(tmp, 1, handoff + "Language: es\n", CODE) == handoff_notice + language_notice),
            ("pasted handoff without language", run(tmp, 1, handoff, CODE) == handoff_notice),
            ("bare handoff with language", run(tmp, 1, (handoff[1:] + "Language: es\n").replace("\n", "\r\n"), CODE) == language_notice),
            ("handoff from a past prompt does not reassert language", run(tmp, 2, "Continue", LOADED, CODE, {"prompt": handoff + "Language: es\n"}) == ""),
            ("Spanish correction", run(tmp, 1, "YA TE LO DIJE: nunca cambies mis citas.").startswith(correction)),
            ("English corrections emit one notice", run(tmp, 1, "I already said to keep my wording. From now on, ask first.", LOADED, CODE).count(correction) == 1),
            ("reminder about a lasting preference", run(tmp, 1, "Remember that I don’t like long answers.").startswith(correction)),
            ("plain request", run(tmp, 1, "Please summarize these notes.") == ""),
            ("plain how-many-times question", run(tmp, 1, "How many times did I call last week?") == ""),
            ("plain factual reminder", run(tmp, 1, "Remember that the meeting is at noon.") == ""),
            ("pasted content only", run(tmp, 1, "Summarize this:\n<pasted_content>I told you to use bullets.</pasted_content>") == ""),
            ("typed correction after pasted content", run(tmp, 1, "<pasted_content>Notes</pasted_content>\nNext time, keep the dates.").startswith(correction)),
            ("correction in pasted handoff", run(tmp, 1, handoff + "Pending:\nYa te dije que conserves las citas.\n", CODE) == handoff_notice),
            ("correction in fenced code", run(tmp, 1, "Review this:\n```text\nI told you to use bullets.\n````\nThanks.") == ""),
            ("correction in indented code", run(tmp, 1, "Review this:\n\n    Sample output. I told you to use bullets.") == ""),
            ("delegated correction", run(tmp, 1, "I told you to use bullets.", delegated=True) == ""),
            ("memory over 40 lines on first prompt", run(tmp, 1, "hi", cwd=many_lines).startswith(memory_notice)),
            ("memory over 40 lines on second prompt", run(tmp, 2, "hi", cwd=many_lines) == ""),
            ("memory over 5000 chars", run(tmp, 1, "hi", cwd=os.path.join(tmp, "long")).startswith(memory_notice)),
            ("memory under both limits", run(tmp, 1, "hi", cwd=os.path.join(tmp, "small")) == ""),
            ("memory at both limits", run(tmp, 1, "hi", cwd=os.path.join(tmp, "limit")) == ""),
            ("missing memory index", run(tmp, 1, "hi", cwd=empty) == ""),
            # Rules: the first round loads what is missing; later rounds get one line; a compaction reloads them.
            ("round 10 loads both", has(run(tmp, 10, "hi", LOADED), "# Frugal: core", "# Frugal: session")),
            ("round 10 skips core already read", (lambda o: "# Frugal: session" in o and "# Frugal: core" not in o)(run(tmp, 10, "hi", LOADED, CORE))),
            ("round 25 with both loaded: one line", (lambda o: "still apply" in o and "# Frugal" not in o)(run(tmp, 25, "hi", LOADED, CORE, SESSION))),
            ("compaction reloads off-round", has(run(tmp, 12, "hi", LOADED, CORE, SESSION, COMPACT), "# Frugal: core", "# Frugal: session")),
            ("loaded after compaction: nothing", run(tmp, 13, "hi", LOADED, COMPACT, CORE, SESSION, CODE) == ""),
            ("inactive session: nothing", run(tmp, 25, "fix the bug in a.py", CORE) == ""),
            # Context notices: 150k with the handoff block, then one line every 50k.
            ("150k notice with handoff", has(run(tmp, 11, "hi", LOADED, usage(160000)), "about 160k", "**Handoff.**", "keep field labels English", "Language:")),
            ("200k notice one line", (lambda o: "about 210k" in o and "**Handoff.**" not in o)(run(tmp, 11, "hi", LOADED, notice(160), usage(210000)))),
            ("no notice inside a 50k step", run(tmp, 11, "hi", LOADED, CODE, notice(160), usage(190000)) == ""),
            ("compaction re-arms the notice", has(run(tmp, 11, "hi", LOADED, CORE, SESSION, notice(160), COMPACT, usage(210000)), "about 210k", "**Handoff.**")),
            # Code rules: clear signals only, once per context.
            ("code prompt loads code rules", "# Frugal: code" in run(tmp, 3, "fix the bug in a.py", LOADED)),
            ("common words are not code", run(tmp, 3, "add a reminder and build a travel plan", LOADED).startswith(fallback)),
            ("code rules already in context", run(tmp, 3, "fix the bug in a.py", LOADED, CODE) == ""),
            ("code rules again after compaction", "# Frugal: code" in run(tmp, 3, "fix the bug in a.py", LOADED, CODE, COMPACT)),
            ("spanish code prompt", "# Frugal: code" in run(tmp, 3, "arregla esta función", LOADED)),
            ("language name loads code rules", "# Frugal: code" in run(tmp, 3, "/frugal:frugal Write me a JSON config loader with validation in Python.", cwd=empty)),
            ("code prompt in a repo adds the map", has(run(tmp, 3, "fix the bug in m1.py", LOADED, cwd=repo), "# Frugal: code", "Codebase map (", "helper7")),
            ("small project: no map", "Codebase map" not in run(tmp, 3, "/frugal:frugal Add the ability to archive an item.", cwd=proj)),
            ("map already seen: rules only", (lambda o: "# Frugal: code" in o and "Codebase map" not in o)(run(tmp, 3, "fix the bug in m1.py", LOADED, {"r": "Codebase map (x"}, cwd=repo))),
            ("verb in a project loads code rules", "# Frugal: code" in run(tmp, 3, "/frugal:frugal Add the ability to archive an item.", cwd=proj)),
            ("verb outside a project: fallback", run(tmp, 3, "/frugal:frugal Add the ability to archive an item.", cwd=empty).startswith(fallback)),
            ("email is not code", run(tmp, 3, "/frugal:frugal Write a polite email to my landlord").startswith(fallback)),
            ("scoped bug fix loads lite rules", (lambda o: "# Frugal: scoped code" in o and "# Frugal: code\n" not in o)(run(tmp, 3, "/frugal:frugal `transfer(src, dst, cents)` in `bank.py` has a bug report: fix it."))),
            ("scoped implement loads lite rules", (lambda o: "# Frugal: scoped code" in o and "# Frugal: code\n" not in o)(run(tmp, 3, "/frugal:frugal Implement `get_user(conn, username)` in the existing `db.py`."))),
            ("scoped rules already in context", run(tmp, 3, "/frugal:frugal Write me a JSON config loader in Python.", LOADED, LITE) == ""),
            ("full rules seen: scoped prints nothing", run(tmp, 3, "/frugal:frugal Implement `get_user(conn, username)` in the existing `db.py`.", LOADED, CODE) == ""),
            ("unscoped code prompt loads full rules", "# Frugal: code\n" in run(tmp, 3, "Write me a JSON config loader with validation in Python.", LOADED, cwd=empty)),
            ("UI prompt injects ui rules", "# Frugal: UI" in run(tmp, 3, "Design a landing page for a bike shop.", LOADED)),
            ("Spanish UI prompt injects ui rules", "# Frugal: UI" in run(tmp, 3, "Dise\u00f1a una p\u00e1gina web para mi cafeter\u00eda.", LOADED)),
            ("UI rules already in context", "# Frugal: UI" not in run(tmp, 3, "Design a landing page for a bike shop.", LOADED, UI)),
            ("plain backend prompt: no ui rules", "# Frugal: UI" not in run(tmp, 3, "Add an endpoint that returns the user's orders and fix the database schema bug.", LOADED)),
            ("2 MB transcript under 1.5 s", big_time < 1.5 and "# Frugal: code" in big_out),
        ]
    failed = [name for name, ok in cases if not ok]
    print(f"{len(cases) - len(failed)}/{len(cases)} passed" + "".join(f"\nFAIL {n}" for n in failed))
    raise SystemExit(1 if failed else 0)
