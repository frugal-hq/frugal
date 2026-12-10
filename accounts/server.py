"""frugal accounts: secondary Claude, Codex, Grok, Antigravity, OpenCode and API-key logins that take delegated work.

One file, stdlib only, four roles:
  server.py                 MCP server (stdio) exposing `delegate` while an account is set up
  server.py hook-prompt     UserPromptSubmit hook: the delegation rule, then a one-line reminder
  server.py hook-pretool    PreToolUse hook: sends long explorations (shell reads too), long edit runs and subagents to delegate
  server.py hook-stop       Stop hook (Claude Desktop only): a side agent reads the session and may wake Claude with a heads-up
  server.py list | plan <id> <free|basic|paid|auto> | add <claude|codex|grok> <id> | add antigravity <id> [--paid] | add opencode <id> <provider/model> | add api <id> <provider> <model> [--limit <usd> <day|week|month|quarter|year>] [--paid] | add <openrouter|deepseek> [<key>] | limit <id> <usd> <period> | limit <id> off | providers | training [off|all|some <id>...] | opencode-training <on|off> | remove <id> | login <id> | status <id> | login-command <id> | ranking | selftest
  server.py hook-gate       PreToolUse: wait for a free shell slot and RAM under the performance mode (no accounts required)
  server.py notice dismiss <id> [--all | --session <sid>] | notice undismiss <id> | notice list --json | notice band --json
  server.py perf status | set <mode> | profile | reap [--kill]
With no ready account, or FRUGAL_NO_ACCOUNTS set, delegate stays off and subagents run only from Opus or Fable, on Sonnet or Haiku.
Performance modes are separate: they apply with no accounts, from ~/.frugal/performance.json (missing means balanced).
"""
import base64, concurrent.futures, contextlib, datetime, hashlib, http.client, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time, tomllib, traceback, urllib.request
from pathlib import Path

import perf

HOME = Path.home()
DIR = HOME / ".frugal"
FILE = DIR / "accounts.json"
TOOL = "mcp__plugin_frugal_accounts__delegate"
DELEGATED = "FRUGAL_DELEGATED"  # set on every delegated run, so it never delegates again
NO_ACCOUNTS = "FRUGAL_NO_ACCOUNTS"  # no-accounts mode: the delegate tool and the accounts gate stay off
BAND = "FRUGAL_BAND"  # the mod shows login notices above the prompt
DECK = "FRUGAL_DECK"  # Frugal Deck shows its own login notice
ONLY = "FRUGAL_ONLY"  # comma-separated account ids: only these take delegated work (benchmarks pin one account)
ROLES = "FRUGAL_ROLES"  # "off" from Frugal Deck's settings: a session may also delegate to its own account
LOCK = threading.Lock()

LEVELS = ["light", "standard", "heavy", "max"]
EFFORTS = ["minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
# Per provider: model and effort per level, and the efforts it takes (claude --help, ~/.codex/models_cache.json).
RULES = {
    "claude": {"efforts": ["low", "medium", "high", "xhigh", "max"],
               # heavy on sonnet high: deleg10 Opus 20/20 as with opus high, delegate cost $0.186 vs $0.417 per run (AK vs AI, 2026-11-30)
               "levels": {"light": ("haiku", "low"), "standard": ("sonnet", "medium"), "heavy": ("sonnet", "high"), "max": ("opus", "max")}},
    "codex": {"efforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
              "levels": {"light": ("luna", "low"), "standard": ("sol", "medium"), "heavy": ("sol", "high"), "max": ("astra", "xhigh")}},
    # grok uses the CLI default model; it takes low, medium, high, xhigh (rejects minimal and max yet still exits 0).
    "grok": {"efforts": ["low", "medium", "high", "xhigh"],
             "levels": {"light": (None, "low"), "standard": (None, "medium"), "heavy": (None, "high"), "max": (None, "xhigh")}},
    # Antigravity (agy) names the effort in the model id: gemini-<version>-<name>-<effort>; max falls back to high.
    "antigravity": {"efforts": [],
                    "levels": {"light": ("flash-low", None), "standard": ("flash-medium", None), "heavy": ("high", None), "max": ("xhigh", None)}},
    # OpenCode runs the one model its account names; --variant is per provider, and one a model lacks is ignored.
    "opencode": {"efforts": ["low", "medium", "high"],
                 "levels": {"light": (None, "low"), "standard": (None, "medium"), "heavy": (None, "high"), "max": (None, "high")}},
}
RULES["api"] = RULES["opencode"]  # a pay-per-token key runs through OpenCode on the one model its account names
PERIODS = ("day", "week", "month", "quarter", "year")
PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex", "grok": "@xai-official/grok",
            "opencode": "opencode-ai", "antigravity": "the Antigravity CLI"}
# Antigravity's CLI is not on npm (verified with agy 1.5.18).
AGY_INSTALL = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://antigravity.google/cli/install.ps1 | iex"] if os.name == "nt"
               else ["bash", "-c", "curl -fsSL https://antigravity.google/cli/install.sh | bash"])
DEFAULT_LEVEL = {"search": "standard", "run": "standard", "edit": "standard", "note": "light"}  # light (haiku, low) missed most of a 5-question lookup; pass level "light" only for trivial greps. A heads-up note is one judgment, which haiku makes as well as sonnet
LIMIT = re.compile(r"usage limit|rate limit|limit reached|session limit|hit your [\w-]+ limit|quota|too many requests|\b429\b", re.I)
# A logged-out account fails every task until the user signs in again, so it leaves the pool and the user is told.
AUTH = re.compile(r"\b(?:401|unauthorized)\b|not logged in|run /login|failed to authenticate|oauth token (has )?(expired|been revoked)"
                  r"|invalid (api|x-api) key|api key not valid|authentication_error|not authenticated|not signed in|login required"
                  r"|authentication required|no longer supported for Gemini Code Assist|IneligibleTier", re.I)  # the last two: Gemini CLI with a personal Google login, ended 2026-06-18
# codex fails every task while config.toml does not parse ("Error loading configuration" / "Error loading config.toml"); a NUL-filled file after a crash did this to 17 jobs.
CONFIG = re.compile(r"error loading config", re.I)
SCRATCH_RULE = " Put scratch files (prompts, notes, intermediate data) in the system temp folder, never in the working directory."
INSTALL_RULE = " Do not run npm, pnpm, yarn, pip or cargo install, or add packages, unless the task asks; if a check needs missing dependencies, say so instead."
CODEX_RULES = (
    "Work rules: report results, not process; no filler, preamble or closing summary. Keep exact terms, code, commands, errors, "
    "numbers and every not, never and only. Verify APIs, versions and flags; never guess. Read only what the task needs; stop "
    "searching once you can act or answer. For code: reuse what the codebase has, "
    "then the stdlib or native features, then installed dependencies; never add one for a few lines. Minimum code: no unrequested "
    "features, files, abstractions or config. Fix bugs at the root cause, and fix siblings with the same bug. Never cut validation, "
    "security or error handling that prevents data loss."
) + SCRATCH_RULE + INSTALL_RULE
EXPLORE_BUDGET = 5
# Shell commands per prompt that neither only read nor build: one chat ran 87 (scripts, edits by sed) in two sessions and delegated none.
SHELL_BUDGET = 8
# Edits per prompt before the next one goes to delegate: of 31,524 prompts, 1,340 made more than 3 (93% across 2+ files) and 51 delegated.
EDIT_BUDGET = 3
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# The session's own notes (memory, plans, settings under .claude*) and its scratchpad are not delegable work.
OWN_FILE = re.compile(r"[\\/](\.claude[^\\/]*|Temp[\\/]claude)[\\/]", re.I)
# Shell commands that only read. A chain of them counts against EXPLORE_BUDGET as Read and Grep do: in one day 816 shell reads went uncounted.
READ_ONLY = re.compile(r"(cat|head|tail|less|grep|egrep|fgrep|rg|ls|dir|find|tree|wc|stat|file|du|awk|sed|jq|sort|uniq|cut|column|nl|diff|cmp"
                       r"|basename|dirname|realpath|which|where|git\s+(log|show|diff|status|grep|ls-files|blame|branch|rev-parse)"
                       r"|Get-Content|Get-ChildItem|Select-String|Test-Path)(\s|$)", re.I)
NEUTRAL = re.compile(r"(cd|echo|printf|true)(\s|$)")
TIMEOUT = {"heavy": 1200, "max": 1800}  # seconds per agent run; heavy edits ran past 10 minutes and started over
HEADS_UP = DIR / "heads-up.json"
JOBS = DIR / "jobs.jsonl"  # one line per delegated brief as it starts and ends; Frugal Deck's details panel reads it
HEADS_UP_CALLS = 6  # tool calls in a turn before the side agent looks; shorter turns are not worth a check
HEADS_UP_MAX = 4  # notes per session, as in Claude Code's own "You should know"
HEADS_UP_CHECKS = 8  # checks per session: each one costs the secondary account, and a spent account leaves delegate for an hour
HEADS_UP_ASK = (
    "You watch a Claude Code session on the user's behalf. Below is the end of its transcript. Name the one thing the user most "
    "needs to know but could miss: a risk Claude took or left (a secret exposed, data that can be lost, a destructive or "
    "outward-facing step), a claim Claude made without verifying it, something asked that was not done, or a side effect the "
    "user would not expect. Skip anything Claude already told the user plainly, style points and guesses. If nothing clears "
    "that bar, reply exactly: none. Otherwise reply with one plain sentence under 40 words, in the user's language, no preamble."
)
# OpenCode Zen models that may train on, or warn against, what they receive (opencode.ai/docs/zen). Blocked unless training allows them.
TRAINING_MODELS = ("big-pickle", "mimo", "flint", "iceman", "inkling", "nemotron")
MAX_TRIES = 3  # failed tries of Claude or Codex before brief gives up; a failed weak account or a quick provider error never uses one
QUICK = 10  # seconds: an agent exiting non-zero sooner failed on its provider, not on the work
STRONG_KINDS = ("claude", "codex")
HOUR = 3600


def load():
    data = read_json(FILE) or {"accounts": []}
    if "opencode_allow_training" in data or not CATALOG_DOWN and any(a.get("kind") == "gemini" and legacy_key(a) for a in data["accounts"]):
        with file_lock():
            data = read_json(FILE) or {"accounts": []}  # another process may have migrated it meanwhile
            if migrate(data):
                save(data)
    return data


CATALOG_DOWN = False  # the catalog failed once in this process: legacy Gemini accounts wait for the next one


def legacy_key(a):
    # The API key of a legacy Gemini CLI account (that kind ended with Google's personal login, 2026-06-18).
    try:
        m = re.search(r"^GEMINI_API_KEY=(.*)$", (Path(a["home"]) / ".gemini" / ".env").read_text(encoding="utf-8"), re.M)
    except (OSError, KeyError, TypeError):
        return ""
    return m[1].strip() if m else ""


def gemini_flash(models):
    # The newest Gemini Flash by release_date that calls tools and is not lite, image, tts, live, preview or exp; else any Gemini Flash.
    flash = [(m.get("release_date") or "", mid) for mid, m in models.items() if re.match(r"gemini-.*flash", mid)]
    best = [f for f in flash if models[f[1]].get("tool_call") and not re.search(r"lite|image|tts|live|preview|exp", f[1])]
    return max(best or flash, default=(None, None))[1]


def migrate(data):
    """Legacy migrations, idempotent: opencode_allow_training becomes training "all"; a legacy Gemini CLI account with an
    API key becomes an api account on Google. One without a key stays in the file, out of the pool, until removed."""
    global CATALOG_DOWN
    changed = "opencode_allow_training" in data
    if data.pop("opencode_allow_training", False):
        data["training"] = "all"
    legacy = [(a, key) for a in data["accounts"] if a.get("kind") == "gemini" and (key := legacy_key(a))]
    if legacy and not CATALOG_DOWN:
        try:
            model = gemini_flash(catalog()["google"].get("models") or {})
        except (SystemExit, KeyError, TypeError, AttributeError):
            CATALOG_DOWN, model = True, None
        for a, key in legacy if model else []:
            for k in ("home", "auth"):
                a.pop(k, None)
            a.update(kind="api", provider="google", model=f"google/{model}", data_dir=str(DIR / f"api-{a['id']}"), paid=bool(a.get("paid", False)))
            write_private(Path(a["data_dir"]) / "key", key + "\n")
            changed = True
    return changed


HELD = threading.local()  # file_lock depth per thread: load() migrates under the lock, and is often called while it is held


@contextlib.contextmanager
def file_lock():
    """Serializes read-modify-write of frugal's files across processes: the MCP server and every session's hooks."""
    if getattr(HELD, "n", 0):
        HELD.n += 1
        try:
            yield
        finally:
            HELD.n -= 1
        return
    path = DIR / "files.lock"
    DIR.mkdir(exist_ok=True)
    fd = None
    for _ in range(500):  # 5 seconds, then go ahead unlocked rather than stall delegate or a hook
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL)
            break
        except (FileExistsError, PermissionError):  # Windows: PermissionError while another process deletes the lock
            try:
                if time.time() - path.stat().st_mtime > 10:
                    path.unlink()  # left by a killed process
            except OSError:
                pass
            time.sleep(0.01)
    HELD.n = 1
    try:
        yield
    finally:
        HELD.n = 0
        if fd is not None:
            os.close(fd)
            try:
                path.unlink(missing_ok=True)
            except OSError:  # Windows: another process judged the lock stale and holds a new one; it removes its own
                pass


def save(data):
    write_json(FILE, data)


def write_json(path, data):
    path.parent.mkdir(exist_ok=True)
    f = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, suffix=".tmp", delete=False)
    try:
        with f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())  # without it a crash left accounts.json as 4694 null bytes (2026-11-30): replace landed, data did not
        os.replace(f.name, path)  # atomic, so parallel sessions never leave a half-written file
    finally:
        Path(f.name).unlink(missing_ok=True)


def today():
    return datetime.date.today().isoformat()


def agent(kind):
    # The CLI an account kind runs: an api key runs OpenCode, minus OpenCode's free-model and Zen training rules.
    return "opencode" if kind == "api" else kind


def period_start(period, day=None):
    d = day or datetime.date.today()
    return {"day": d, "week": d - datetime.timedelta(days=d.weekday()), "month": d.replace(day=1),
            "quarter": d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1), "year": d.replace(month=1, day=1)}[period].isoformat()


def spent(a, day=None):
    # USD in the current period; spend from an earlier period counts as 0.
    s = a.get("spend") or {}
    return s.get("usd", 0) if s.get("since") == period_start(a.get("spend_period") or "month", day) else 0


def add_spend(a, usd, day=None):
    a["spend"] = {"since": period_start(a.get("spend_period") or "month", day), "usd": spent(a, day) + usd}


def over_limit(a):
    return a.get("kind") == "api" and a.get("spend_limit") is not None and spent(a) >= a["spend_limit"]


def spend_limit(usd, period):
    try:
        v = float(usd)
    except ValueError:
        v = 0
    if not 0 < v < float("inf") or period not in PERIODS:
        raise SystemExit(f"Limit must be a positive USD amount per {', '.join(PERIODS)}.")
    return v


def catalog():
    """models.dev's providers and models (cost in USD per 1M tokens), cached a day in models.json; the stale copy when a fetch fails."""
    path = DIR / "models.json"
    try:
        fresh = time.time() - path.stat().st_mtime < 86400
    except OSError:
        fresh = False
    if not fresh:
        try:
            # models.dev answers urllib's default User-Agent with 403
            with urllib.request.urlopen(urllib.request.Request("https://models.dev/api.json", headers={"User-Agent": "frugal"}), timeout=20) as r:
                data = json.loads(r.read())
            DIR.mkdir(exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
            return data
        except (OSError, ValueError):
            pass
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("Could not load the model catalog from models.dev.")


def same(p):
    return os.path.normcase(os.path.abspath(p))


def own(a):
    # The account this session runs on is its primary, never one of its secondaries.
    mine = os.environ.get("CLAUDE_CONFIG_DIR") or str(HOME / ".claude")
    return os.environ.get(ROLES) != "off" and bool(a.get("config_dir")) and same(a["config_dir"]) == same(mine)


def session_mcp(cwd):
    """This session's MCP servers, user scope plus the project's. A delegate gets only the ones a task names; Grok never,
    and Codex or OpenCode never a server in claude_only_mcp: which agents may reach a server's data is each project's rule.
    In a Frugal Deck chat, FRUGAL_DECK_MCP holds the chat's resolved set: the account's servers its allow and deny lists pass, plus the Deck's,
    plus the ones on its delegateOnly list, which the chat itself never loads."""
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    try:
        data = json.loads((Path(folder) / ".claude.json" if folder else HOME / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    servers = dict(data.get("mcpServers") or {})
    for project, conf in (data.get("projects") or {}).items():
        if same(project) == same(cwd):
            servers.update(conf.get("mcpServers") or {})
    try:
        deck = json.loads(os.environ.get("FRUGAL_DECK_MCP") or "null")
    except ValueError:
        deck = None
    if not isinstance(deck, dict):
        return servers
    def entries(name, conf):  # the forms Claude Code's allowedMcpServers and deniedMcpServers match a server by
        target = {"serverUrl": conf["url"]} if conf.get("url") else {"serverCommand": [conf.get("command"), *(conf.get("args") or [])]}
        return {"serverName": name}, target
    allowed, denied, only = deck.get("allowed") or [], deck.get("denied") or [], deck_only()
    servers = {n: c for n, c in servers.items()
               if n in only or any(e in allowed for e in entries(n, c)) and not any(e in denied for e in entries(n, c))}
    servers.update(deck.get("mcpServers") or {})
    return servers


def deck_only():
    """The servers a Frugal Deck chat leaves to delegates: not loaded in the chat, so their tools cost it no context."""
    try:
        deck = json.loads(os.environ.get("FRUGAL_DECK_MCP") or "null")
    except ValueError:
        return []
    return [n for n in (deck.get("delegateOnly") or []) if isinstance(n, str)] if isinstance(deck, dict) else []


def refresh_token(entry):
    """Refresh an MCP OAuth login using its discovered token endpoint, or return None on failure."""
    import http.client, urllib.error, urllib.parse, urllib.request
    try:
        discovery = entry["discoveryState"]
        metadata_url = discovery.get("authServerMetadataUrl")
        base = discovery.get("authorizationServerUrl", "").rstrip("/")
        urls = [metadata_url] if metadata_url else [base + "/.well-known/oauth-authorization-server", base + "/.well-known/openid-configuration"]
        for i, url in enumerate(urls):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "frugal"}), timeout=20) as r:
                    if r.status != 200:
                        return None
                    metadata = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code != 404 or i + 1 == len(urls):
                    return None
        form = {"grant_type": "refresh_token", "refresh_token": entry["refreshToken"], "client_id": entry["clientId"]}
        if entry.get("clientSecret"):
            form["client_secret"] = entry["clientSecret"]
        headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "frugal"}
        with urllib.request.urlopen(urllib.request.Request(metadata["token_endpoint"], urllib.parse.urlencode(form).encode(), headers), timeout=20) as r:
            return json.load(r) if r.status == 200 else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return None


def with_auth(servers, now=None):
    """Hands this session's MCP OAuth access token to the delegate as a header, so no account logs in to a server twice.
    Frugal refreshes an expired token itself and writes it back, as the session would. The delegate never sees the refresh
    token, so it never rotates the session's login. Returns (servers, expired names)."""
    folder = os.environ.get("CLAUDE_CONFIG_DIR")
    path = (Path(folder) if folder else HOME / ".claude") / ".credentials.json"
    try:
        tokens = json.loads(path.read_text(encoding="utf-8")).get("mcpOAuth") or {}
    except (OSError, ValueError):
        return servers, []  # frugal: macOS keeps these in the keychain; read it with `security find-generic-password` if needed
    now = time.time() if now is None else now
    out, expired = {}, []
    for name, conf in servers.items():
        headers = conf.get("headers") or {}
        key, t = max(((k, t) for k, t in tokens.items() if t.get("serverName") == name and t.get("serverUrl") == conf.get("url") and t.get("accessToken")),
                     key=lambda pair: (pair[1].get("expiresAt") or 0, bool(pair[1].get("refreshToken"))), default=(None, None))
        if not t or not conf.get("url") or any(k.lower() == "authorization" for k in headers):
            out[name] = conf
            continue
        if t.get("expiresAt") is not None and t["expiresAt"] / 1000 <= now + 300:
            tmp = None
            try:
                result = refresh_token(t) if t.get("refreshToken") and t.get("clientId") else None
                if not isinstance(result, dict) or not isinstance(result.get("access_token"), str) or not result["access_token"]:
                    raise ValueError("Missing access token")
                updates = {"accessToken": result["access_token"]}
                if "expires_in" in result:
                    updates["expiresAt"] = int(now * 1000) + int(float(result["expires_in"]) * 1000)
                if "refresh_token" in result:
                    if not isinstance(result["refresh_token"], str) or not result["refresh_token"]:
                        raise ValueError("Invalid refresh token")
                    updates["refreshToken"] = result["refresh_token"]
                data = json.loads(path.read_text(encoding="utf-8"))  # keep other keys changed during the HTTP call
                current = data["mcpOAuth"][key]
                if any(current.get(k) != t.get(k) for k in ("serverName", "serverUrl", "accessToken", "refreshToken")):
                    if not (current.get("serverName") == t.get("serverName") and current.get("serverUrl") == t.get("serverUrl")
                            and current.get("accessToken") and current["accessToken"] != t["accessToken"]
                            and (current.get("expiresAt") is None or current["expiresAt"] / 1000 > now + 300)):
                        raise ValueError("Login changed during refresh")
                else:
                    current.update(updates)
                    if "expires_in" not in result:
                        current.pop("expiresAt", None)
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
                        tmp = Path(f.name)
                        json.dump(data, f, indent=2)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, path)
                t = current
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                expired.append(name)
                continue
            finally:
                if tmp is not None:
                    with contextlib.suppress(OSError):
                        tmp.unlink(missing_ok=True)
        out[name] = {**conf, "headers": {**headers, "Authorization": f"Bearer {t['accessToken']}"}}
    return out, expired


def mcp_rule(server, tool=None):
    # Claude Code names a server's tools mcp__<name>__<tool>, with characters outside [A-Za-z0-9_-] turned into _.
    return "mcp__" + "__".join(re.sub(r"[^A-Za-z0-9_-]", "_", x) for x in (server, tool) if x)


def list_tools(conf, cwd=None):
    """An MCP server's tools, over streamable HTTP or from a stdio server started for the purpose, or None when they cannot be listed."""
    import queue, urllib.request
    # Cloudflare's browser check (error 1010) refuses urllib's default Python-urllib agent.
    head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "frugal", **(conf.get("headers") or {})}
    proc, lines, end = None, queue.Queue(), time.time() + 30

    def call(body):
        if proc:
            proc.stdin.write(json.dumps(body) + "\n")
            proc.stdin.flush()
            while "id" in body:
                if (m := json.loads(lines.get(timeout=max(0.1, end - time.time())))).get("id") == body["id"]:
                    return m
            return None
        with urllib.request.urlopen(urllib.request.Request(conf["url"], json.dumps(body).encode(), head), timeout=20) as r:
            if sid := r.headers.get("Mcp-Session-Id"):
                head["Mcp-Session-Id"] = sid
            text = r.read().decode("utf-8")
        data = [line[6:] for line in text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1] if data else text) if "id" in body else None

    try:
        if not conf.get("url"):
            proc = subprocess.Popen([shutil.which(conf["command"]) or conf["command"], *(conf.get("args") or [])], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, **(conf.get("env") or {})},
                                    text=True, encoding="utf-8", cwd=cwd, start_new_session=os.name != "nt")
            threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout], daemon=True).start()
        call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "frugal", "version": "1"}}})
        call({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools, cursor = [], None
        while True:
            res = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", **({"params": {"cursor": cursor}} if cursor else {})})["result"]
            tools += res["tools"]
            if not (cursor := res.get("nextCursor")):
                return tools
    except (OSError, ValueError, KeyError, TypeError, queue.Empty):
        return None
    finally:
        if proc:
            kill_tree(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)  # the child can still hold its working directory on Windows


def cached_tools(name, tools=None):
    """Saves a server's listed tools, or with none returns the last saved list. Safe when stale: an unlisted tool is never allowed."""
    path = DIR / "mcp-tools.json"
    with LOCK:
        try:
            cache = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        if tools is None:
            return cache.get(name)
        cache[name] = [{"name": t["name"], "annotations": t.get("annotations") or {}} for t in tools]
        path.write_text(json.dumps(cache), encoding="utf-8")
        return tools


def mcp_rules(servers, cwd=None):
    """A delegate gets only the tools a server marks readOnlyHint and is denied the rest: it can read a ticket, never answer one.
    Returns (allowed, denied, servers whose tools could not be listed, {server: its read-only tool names})."""
    allow, deny, failed, ro = [], [], [], {}
    for name, conf in servers.items():
        tools = list_tools(conf, cwd)
        if tools is None:
            tools = list_tools(conf, cwd)  # a server still connecting often answers the second time
        tools = cached_tools(name) if tools is None else cached_tools(name, tools)
        if tools is None:
            failed.append(name)
            continue
        ro[name] = [t["name"] for t in tools if (t.get("annotations") or {}).get("readOnlyHint")]
        for t in tools:
            (allow if t["name"] in ro[name] else deny).append(mcp_rule(name, t["name"]))
    return allow, deny, failed, ro


def mcp_for(kind, servers, ro):
    """Codex -c overrides, or OpenCode's config, for this session's servers: (args, env). Header and env values go in env vars,
    never on the command line. Codex enables only the read-only tools; OpenCode denies the server's other tools."""
    args, env, conf = [], {}, {"mcp": {}, "permission": {}}
    for i, (name, c) in enumerate(servers.items()):
        key, heads, envs = mcp_rule(name)[5:], c.get("headers") or {}, c.get("env") or {}
        if agent(kind) == "opencode":
            conf["mcp"][key] = ({"type": "remote", "url": c["url"], "headers": heads} if c.get("url")
                                else {"type": "local", "command": [c["command"], *(c.get("args") or [])], "environment": envs})
            conf["permission"].update({f"{key}_*": "deny", **{f"{key}_{mcp_rule(t)[5:]}": "allow" for t in ro[name]}})  # the last matching rule wins
            continue
        p = f"mcp_servers.{key}."
        if c.get("url"):
            var = {h: f"FRUGAL_MCP_{i}_{j}" for j, h in enumerate(heads)}
            env.update({var[h]: v for h, v in heads.items()})
            args += ["-c", p + "url=" + json.dumps(c["url"])]
            args += ["-c", p + "env_http_headers={" + ", ".join(f"{json.dumps(h)} = {json.dumps(v)}" for h, v in var.items()) + "}"] if var else []
        else:
            env.update(envs)
            args += ["-c", p + "command=" + json.dumps(c["command"]), "-c", p + "args=" + json.dumps(c.get("args") or [])]
            args += ["-c", p + "env_vars=" + json.dumps(list(envs))] if envs else []
        args += ["-c", p + "enabled_tools=" + json.dumps(ro[name])]
    if agent(kind) == "opencode":
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(conf)
    return args, env


def clear_needs_auth(config_dir, names):
    # Claude Code skips a server it marked as needing a login, even when frugal hands it this session's token.
    p = Path(config_dir) / "mcp-needs-auth-cache.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if any(n in d for n in names):
        p.write_text(json.dumps({k: v for k, v in d.items() if k not in names}), encoding="utf-8")


def ready(accounts, now=None):
    now = time.time() if now is None else now
    only = set(filter(None, os.environ.get(ONLY, "").split(",")))
    return [a for a in accounts if a.get("enabled", True) and not a.get("needs_login") and a.get("exhausted_until", 0) <= now and not own(a) and not over_limit(a)
            and a.get("kind") in RULES and (not only or a["id"] in only)]  # a legacy kind waits in the file to be removed


def active():
    return not os.environ.get(DELEGATED) and not os.environ.get(NO_ACCOUNTS) and bool(ready(load()["accounts"]))


def fit(effort, efforts):
    if not efforts:
        return None
    i = EFFORTS.index(effort) if effort in EFFORTS else 1
    below = [e for e in efforts if EFFORTS.index(e) <= i]
    return below[-1] if below else efforts[0]


def choose(a, kind, level=None, effort=None):
    rule = RULES[a["kind"]]
    level = level if level in LEVELS else DEFAULT_LEVEL.get(kind, "light")
    level = min(level, top(a), key=LEVELS.index)  # a plan never runs above its top level
    model, base = rule["levels"][level]
    # A Codex model the login does not list falls back to the one in its config.toml.
    if a["kind"] == "codex":
        models = codex_models(a) or a.get("models") or []
        model = max((slug for slug in models if re.fullmatch(rf"gpt-[\d.]+-{model}", slug)),
                    key=lambda slug: tuple(map(int, slug.split("-")[1].split("."))), default=None)
    if a["kind"] == "antigravity":
        tiers = [model.removeprefix("flash-")] + (["high"] if model == "xhigh" else [])
        pick = lambda name: next((m for t in tiers for m in agy_models(a) if re.fullmatch(rf"gemini-[\d.]+-{name}-{t}", m)), None)
        model = pick("flash" if model.startswith("flash") else "(?!flash)[a-z]+") or (pick("(?!flash)[a-z]+") if model.startswith("flash") else None)
    if agent(a["kind"]) == "opencode":
        model = a["model"]
    return model, fit(effort or base, rule["efforts"])


# heavy and max take these kinds only, never free OpenCode models; the values break rank ties (OpenCode last).
STRONG = {"codex": 0, "grok": 1, "claude": 2, "antigravity": 3}
STATS = {}


def job_lost(j):
    pid, owner = j.get("pid"), j.get("server_pid")
    return (type(pid) is int and pid > 0 and os.getpid() not in (pid, owner)
            and not perf.pid_alive(pid) and (not owner or not perf.pid_alive(owner)))


def job_stats(kind=None):
    """{account id: (tries, ok)} over the last 30 days of jobs.jsonl, of one task kind if given; reparsed only when the file changes."""
    # frugal: jobs.jsonl is never trimmed, so a change reparses the whole file; read only its tail if that gets slow.
    try:
        st = JOBS.stat()
    except OSError:
        return {}
    key = (str(JOBS), st.st_mtime_ns, st.st_size)
    if STATS.get("key") != key or any(map(job_lost, STATS["running"])):
        with file_lock():
            last = {}
            for line in JOBS.read_text(encoding="utf-8").splitlines():
                try:
                    j = json.loads(line.strip("\0"))  # a crash can leave NUL bytes before the next appended line
                    last[j["id"]] = j  # a job is logged again as its status changes; the last line wins
                except (ValueError, KeyError, TypeError):
                    continue
            since, stats, by, running = time.time() - 30 * 86400, {}, {}, []
            for j in last.values():
                # 22 jobs stayed running in the 2026-12-01 onward sample.
                if j.get("status") == "running" and j.get("pid"):
                    if job_lost(j):
                        log_job({**j, "status": "lost", "cause": "frugal", "end": time.time(), "result": "Delegate process exited before the job finished."})
                    else:
                        running.append(j)
                if j.get("status") not in ("done", "failed") or (j.get("start") or j.get("end") or 0) < since:
                    continue
                failed = [f.get("account") for f in j.get("failures") or [] if f.get("account")]
                acc = j.get("account")
                if acc and (j["status"] == "done" or acc not in failed):
                    failed.append(acc)
                for aid in failed:
                    ok = aid == acc and j["status"] == "done"
                    t, k = stats.get(aid, (0, 0))
                    stats[aid] = (t + 1, k + ok)
                    t, k = by.get((aid, j.get("kind")), (0, 0))
                    by[aid, j.get("kind")] = (t + 1, k + ok)
            st = JOBS.stat()
            STATS.update(key=(str(JOBS), st.st_mtime_ns, st.st_size), stats=stats, by=by, running=running)
    return STATS["stats"] if kind is None else {aid: v for (aid, k), v in STATS["by"].items() if k == kind}


def ranked(accounts, data, kind=None):
    """Recommended: success rate over 30 days (on this task kind, if given), then kind strength, then file order. Custom: data["order"] first."""
    stats, per = job_stats(), job_stats(kind) if kind else {}

    def rate(a):
        t, k = stats.get(a["id"], (0, 0))
        t2, k2 = per.get(a["id"], (0, 0))
        return (k2 + 2 * (k + 1) / (t + 2)) / (t2 + 2)  # this kind's record, with the overall rate as a prior worth two jobs
    out = sorted(accounts, key=lambda a: (-rate(a), STRONG.get(a.get("kind"), 5)))
    if data.get("order_mode") == "custom":
        pos = {aid: i for i, aid in enumerate(data.get("order") or [])}
        out.sort(key=lambda a: pos.get(a["id"], len(pos)))
    return out


# Top level each plan runs. Free Antigravity failed 30/54 edits on high, 16 on the quota.
PLAN_TOP = {"free": "standard", "basic": "heavy", "paid": "max"}
CLAUDE_PLANS = {"pro": "basic", "max": "paid", "team": "paid", "enterprise": "paid"}
CODEX_PLANS = {"free": "free", "plus": "basic", "pro": "paid", "team": "paid", "business": "paid", "enterprise": "paid", "edu": "paid"}
GROK_PLANS = {"free": "free", "heavy": "paid"}  # substring of subscription_tier or its display name; any other plan is basic
PLAN_HOME = HOME
TIERS = {}  # account id -> ((source file, mtime_ns), tier)
PLAN_LABELS = {"free": "Free tier", "basic": "Basic", "paid": "Paid"}
KEY_PLANS = {"openrouter": ("https://openrouter.ai/api/v1/key", "openrouter-key"),
             "deepseek": ("https://api.deepseek.com/user/balance", "deepseek-balance")}
KEY_NAMES = {"openrouter": "OpenRouter", "deepseek": "DeepSeek"}
# `add openrouter|deepseek` takes the newest DeepSeek Flash that calls tools, as gemini_flash does for Google.
KEY_MODELS = {"openrouter": r"deepseek/deepseek-v[\d.]+-flash(-\d+)?", "deepseek": r"deepseek-(v[\d.]+-)?flash"}


def read_plans():
    data = read_json(DIR / "plans.json")
    return data if isinstance(data, dict) else {}


def record_plan(aid, t=None, source=None, *, checked=None, previous=None, locked=False):
    with contextlib.nullcontext() if locked else file_lock():
        plans = read_plans()
        old = plans.get(aid) or {}
        if t is None:
            if aid in plans:
                del plans[aid]
                write_json(DIR / "plans.json", plans)
            return
        if previous is not None and old != previous:
            return old.get("tier", t)  # another process updated the account during the check
        label = "Credits" if source == "deepseek-balance" and t == "paid" else PLAN_LABELS[t]
        entry = {"tier": t, "label": label, "source": source}
        if checked is None and all(old.get(k) == v for k, v in entry.items()) and isinstance(old.get("checked"), (int, float)):
            return t
        plans[aid] = {**entry, "checked": time.time() if checked is None else checked}
        write_json(DIR / "plans.json", plans)
        if (before := old.get("tier")) in PLAN_TOP and before != t:
            print(f"frugal: {aid} plan changed: {before} -> {t}", file=sys.stderr)
        return t


def key_tier(a, url):
    key = api_key(a)
    if not key:
        return None
    req = urllib.request.Request(url)
    req.add_unredirected_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        if a["provider"] == "openrouter":
            free = data["data"]["is_free_tier"]
            return ("free" if free else "paid") if isinstance(free, bool) else None
        balances = data["balance_infos"]
        if isinstance(balances, list):
            return "paid" if any(float(b["topped_up_balance"]) > 0 for b in balances) else "free"
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass  # keep the last plan when the key endpoint fails


def refresh_key_plan(a, *, force=False):
    if a.get("kind") != "api" or a.get("provider") not in KEY_PLANS or a.get("plan") in PLAN_TOP:
        return None
    url, source = KEY_PLANS[a["provider"]]
    old = read_plans().get(a["id"]) or {}
    if old.get("source") == source and old.get("tier") in PLAN_TOP:
        checked = old.get("checked")
        if not force and isinstance(checked, (int, float)) and time.time() - checked <= 24 * HOUR:
            return old["tier"]
        fallback = old["tier"]
    else:
        fallback = "paid"
    t = key_tier(a, url)
    if t is None:
        return fallback
    return record_plan(a["id"], t, source, checked=time.time(), previous=old)


def refresh_key_plans(accounts):
    plans, now, stale = read_plans(), time.time(), []
    for a in accounts:
        if a.get("kind") != "api" or a.get("provider") not in KEY_PLANS or a.get("plan") in PLAN_TOP:
            continue
        _, source = KEY_PLANS[a["provider"]]
        old = plans.get(a["id"]) or {}
        checked = old.get("checked")
        if not (old.get("source") == source and old.get("tier") in PLAN_TOP and isinstance(checked, (int, float)) and now - checked <= 24 * HOUR):
            stale.append(a)
    if len(stale) == 1:
        refresh_key_plan(stale[0], force=True)
    elif len(stale) > 1:
        with concurrent.futures.ThreadPoolExecutor(len(stale)) as ex:
            list(ex.map(lambda a: refresh_key_plan(a, force=True), stale))


def tier(a):
    """The effective plan. Reads only, so it is safe under LOCK; record_plans publishes it."""
    return plan_of(a)[0]


def plan_of(a):
    """(plan, plans.json source, entry it came from); a None source means only a key check publishes it."""
    aid, kind = a["id"], a["kind"]
    provider = a.get("provider") if kind == "api" else None
    manual = a.get("plan")
    if provider == "google":
        old = read_plans().get(aid) or {}
        detected_free = old.get("source") == "google-429"
        t = manual if manual in PLAN_TOP else "paid" if a.get("paid") and not detected_free else "free"
        return t, "google-429" if detected_free else "flag", old
    if manual in PLAN_TOP:
        return manual, "flag", None
    if provider in KEY_PLANS:
        _, source = KEY_PLANS[provider]
        old = read_plans().get(aid) or {}
        return old["tier"] if old.get("source") == source and old.get("tier") in PLAN_TOP else "paid", None, None
    if kind == "antigravity":
        return "paid" if a.get("paid") else "free", "flag", None
    if kind == "opencode":
        m = (a.get("model") or "").lower()
        t = "free" if m.endswith(("-free", ":free")) or m.startswith("opencode/") and any(t in m for t in TRAINING_MODELS) else "paid"
        return t, "model", None
    if kind not in ("claude", "codex", "grok"):
        return "paid", "flag", None
    return login_tier(a), "login", None


def record_plans(accounts, *, locked=False):
    """Publish plans.json for Frugal Deck. Writes under file_lock, so never call it holding LOCK."""
    for a in accounts:
        if a.get("kind") in RULES:
            t, source, old = plan_of(a)
            if source:
                record_plan(a["id"], t, source, previous=old, locked=locked)


def login_tier(a):
    kind = a["kind"]
    if kind == "claude":
        src = Path(a.get("config_dir") or PLAN_HOME / ".claude") / ".credentials.json"
    elif kind == "codex":
        src = Path(a.get("home") or PLAN_HOME / ".codex") / "auth.json"
    else:
        src = Path(a.get("home") or os.environ.get("GROK_HOME") or PLAN_HOME / ".grok") / "settings_cache.json"
    try:
        key = (str(src), src.stat().st_mtime_ns)
    except OSError:
        key = (str(src), None)
    old = TIERS.get(a["id"])
    if old and old[0] == key:
        return old[1]
    try:  # an unreadable login never blocks an account
        if kind == "claude":
            sub = json.loads(src.read_text(encoding="utf-8")).get("claudeAiOauth", {}).get("subscriptionType")
            t = CLAUDE_PLANS.get(sub, "free" if sub in (None, "free") else "paid")
        elif kind == "codex":
            body = json.loads(src.read_text(encoding="utf-8"))["tokens"]["id_token"].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            t = CODEX_PLANS.get(claims["https://api.openai.com/auth"]["chatgpt_plan_type"], "paid")
        else:
            s = json.loads(json.loads(src.read_text(encoding="utf-8"))["payload"])["settings"]
            v = str(s.get("subscription_tier") or s.get("subscription_tier_display") or "").strip().lower()
            t = next((p for k, p in GROK_PLANS.items() if k in v), "basic") if v else "paid"
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        t = "paid"
    TIERS[a["id"]] = key, t
    return t


def top(a):
    """Top level an account runs. Free OpenCode finished 0/7 real edits since 12-01: searches only."""
    t = tier(a)
    return "light" if a["kind"] == "opencode" and t == "free" else PLAN_TOP[t]


def too_light(a, level):
    return level in LEVELS and LEVELS.index(level) > LEVELS.index(top(a))


def order(accounts, busy, level=None, data=None, kind=None):
    day = today()
    rank = {a["id"]: i for i, a in enumerate(ranked(accounts, data or {}, kind))}
    pool = ready(accounts)
    pool = [a for a in pool if not too_light(a, level)]
    if level in ("heavy", "max"):
        pool = [a for a in pool if a["kind"] in STRONG]
    # jobs.jsonl to 2026-11-29: free OpenCode models finished 56% of edits and 47% of runs (Claude, Codex, Grok 80-100%), but 62% of searches.
    # An account under 60% on 10+ jobs of this kind sits out while another can take it; the 30-day window lets it back.
    per = job_stats(kind) if kind else {}
    pool = [a for a in pool if not (per.get(a["id"], (0, 0))[0] >= 10 and per[a["id"]][1] < 0.6 * per[a["id"]][0])] or pool
    used = lambda a: a.get("used", 0) if a.get("day") == day else 0
    # An account that ran out of time on a heavy job today goes last: a 20-minute timeout costs more than a slower pick.
    # Then the least busy; then used today weighted by rank, so work spreads while higher-ranked accounts take more.
    # 2026-11-24: Claude ranked first took 22 of 30 heavy jobs and hit its 5-hour limit; busy Codex kept Grok idle.
    # jobs.jsonl 2026-11-08..22: Grok averaged ~375k tokens per search against ~44k for Codex and was the only paid delegate
    # ($18.36 in 43 jobs), so the recommended order keeps it last for light and standard work, and pay-per-token api keys with it;
    # a custom order decides for itself.
    paid_last = level not in ("heavy", "max") and (data or {}).get("order_mode") != "custom"
    return sorted(pool, key=lambda a: (a.get("slow_day") == day, paid_last and a.get("kind") in ("grok", "api"), busy.get(a["id"], 0),
                                       used(a) * (1 + rank[a["id"]] / 2), rank[a["id"]]))


def limit_until(text, now=None):
    # Claude: "You've hit your 5-hour limit · resets 11:30am (America/Lima)"; read as local time.
    now = time.time() if now is None else now
    m = re.search(r"resets (\d{1,2})(?::(\d\d))?\s*([ap]m)\b", text, re.I)
    if not m:
        return now + HOUR
    t = datetime.datetime.fromtimestamp(now).replace(hour=int(m[1]) % 12 + 12 * (m[3].lower() == "pm"), minute=int(m[2] or 0), second=0, microsecond=0)
    return (t if t.timestamp() > now else t + datetime.timedelta(days=1)).timestamp()


def codex_models(a=None):
    try:
        cache = json.loads((Path(a["home"]) if a and a.get("home") else HOME / ".codex").joinpath("models_cache.json").read_text(encoding="utf-8"))
        return [m["slug"] for m in cache.get("models", []) if m.get("visibility") != "hide"]
    except (OSError, ValueError, KeyError):
        return []


AGY_MODELS = {}


def agy_models(a):
    # `agy models` prints "<id>\t<label>" per line; it needs a signed-in account's env. Newest version first; cached per account.
    if a["id"] not in AGY_MODELS:
        exe = which("agy")
        r = run_tree([exe, "models"], 60, env=child_env(a)) if exe else None
        models = set(re.findall(r"(?m)^gemini-\d+(?:\.\d+)*-[a-z-]+(?=\s)", r[1])) if r and r[0] == 0 else set()
        AGY_MODELS[a["id"]] = sorted(models, key=lambda m: tuple(map(int, m.split("-")[1].split("."))), reverse=True)
    return AGY_MODELS[a["id"]]


def codex_mcp(a=None):
    try:
        return set(tomllib.loads((Path(a["home"]) if a and a.get("home") else HOME / ".codex").joinpath("config.toml").read_text(encoding="utf-8")).get("mcp_servers", {}))
    except (OSError, ValueError):
        return set()


def may_train(a):
    m = (a.get("model") or "").lower()
    return (a["kind"] == "antigravity" and not a.get("paid")
            or a["kind"] == "api" and a.get("provider") == "google"
            and (not a.get("paid") or (read_plans().get(a["id"]) or {}).get("source") == "google-429")
            or a["kind"] == "opencode" and m.startswith("opencode/") and any(t in m for t in TRAINING_MODELS))


def blocked(a, data):
    # data["training"]: "off" (default), "all", or "some" with the allowed ids in data["training_allowed"]; set in Frugal Deck's Settings.
    mode = data.get("training", "off")
    return may_train(a) and not (mode == "all" or mode == "some" and a["id"] in data.get("training_allowed", []))


def why_none(data, servers, level, now=None):
    # Why no account was even tried: "no secondary account finished this" read as if one had failed.
    now = time.time() if now is None else now
    only, kinds = data.get("claude_only_mcp", []), data.get("mcp_kinds", {})
    rules = [f"{n} goes only to {', '.join(['claude'] if n in only else kinds[n])} accounts" for n in servers if n in only or n in kinds]
    states = []
    for a in data["accounts"]:
        if a.get("kind") not in RULES or own(a) or servers and a["kind"] == "antigravity" or any(a["kind"] != "claude" and n in only or n in kinds and a["kind"] not in kinds[n] for n in servers):
            continue
        state = ("off" if not a.get("enabled", True) else "logged out" if a.get("needs_login")
                 else f"{'benched for errors' if a.get('bench_reason') == 'errors' else 'config file unreadable' if a.get('bench_reason') == 'config' else 'at its limit'} until {time.strftime('%H:%M', time.localtime(a['exhausted_until']))}" if a.get("exhausted_until", 0) > now
                 else "over its spend limit" if over_limit(a) else "blocked" if blocked(a, data) else "too light for heavy work" if level in ("heavy", "max") and a["kind"] not in STRONG
                 else f"{tier(a)} plan is too light for {level} work" if too_light(a, level) else "")
        if state:
            states.append(f"{name(a['id'])} {state}")
    return "; ".join(rules + (states or ["no account of those kinds"] if rules else states))


def train_reason(a):
    return ("Antigravity collects interactions for training by default" if a["kind"] == "antigravity"
            else "Google trains on free-tier API traffic" if a["kind"] == "api" else "this OpenCode Zen model may train on what it receives")


def training_message(a):
    paid = {"antigravity": "; or re-add with --paid if a paid Google plan is on", "api": "; or re-add with --paid if billing is on for this key"}.get(a["kind"], "")
    return f"{train_reason(a)} (allow it with: training all, or training some {a['id']}, or in Frugal Deck Settings{paid})"


AGY_BRIEF = "<brief>"
AGY_ARG_MAX = 24000  # Windows caps a command line at 32767 chars


def argv_for(a, kind, model, effort, mcp_off=(), mcp_file=None, mcp_allow=(), mcp_deny=(), mcp_args=()):
    if a["kind"] == "antigravity":
        # agy 1.5.21 ignores stdin: run_cli swaps AGY_BRIEF for the brief itself (or a file path when it is too long for a command line).
        # Headless agy soft-denies every shell call it cannot prompt for; permissions.allow/deny rules did not stop its file-write tool
        # (agy 1.5.18, 2026-11-26), so it always approves, and plan mode keeps search on reading, as Grok's search keeps the shell.
        return ["agy", "-p", AGY_BRIEF, "--output-format", "json", *(["--model", model] if model else []),
                *(["--mode", "plan"] if kind in ("search", "note") else []), "--dangerously-skip-permissions"]
    if a["kind"] == "claude" and kind == "note":
        return ["claude", "-p", "--output-format", "json", "--model", model, "--effort", effort, "--tools", "", "--strict-mcp-config"]  # no tools: it only reads the brief
    if a["kind"] == "claude":
        allowed = " ".join(["Bash Read Grep Glob" if kind in ("search", "run") else "Bash Read Grep Glob Edit Write", *mcp_allow])
        tools = ["--allowedTools", allowed] if kind in ("search", "run") else ["--permission-mode", "acceptEdits", "--allowedTools", allowed]
        tools += ["--disallowedTools", " ".join(mcp_deny)] if mcp_deny else []
        # Strict: without it every delegated run starts all of the user's MCP servers (WSL, Python, Node) and leaves them running.
        # --plugin-dir replaces the account's own frugal: a delegate runs the same version as this session, never an older install.
        return ["claude", "-p", "--output-format", "json", "--model", model, "--effort", effort, *tools, "--strict-mcp-config", *(["--mcp-config", mcp_file] if mcp_file else []),
                "--plugin-dir", str(Path(__file__).resolve().parent.parent)]
    if a["kind"] == "grok":
        # A headless grok refuses every call that needs approval and still exits 0, so it always approves; search keeps read tools and the shell, as Claude's does.
        tools = ["--tools", "read_file,grep,list_dir,run_terminal_cmd"] if kind == "search" else []
        # MCP servers come in an agent file; deny rules (server__tool) block the tools that are not read-only, even under --always-approve.
        tools += (["--agent", mcp_file] if mcp_file else []) + [x for r in mcp_deny for x in ("--deny", f"MCPTool({r[5:]})")]
        return ["grok", "--no-auto-update", *(["-m", model] if model else []), "--effort", effort, "--always-approve", "--output-format", "json", *tools]
    if agent(a["kind"]) == "opencode":
        # --auto approves what is not denied; the plan agent denies edits, so search stays read-only (tested on opencode 1.19.5)
        return ["opencode", "run", "-m", model, "--variant", effort, "--agent", "plan" if kind == "search" else "build", "--auto", "--format", "json"]
    sandbox = ["-s", "workspace-write"] if kind in ("edit", "run") else []
    off = [x for n in mcp_off for x in ("-c", f"mcp_servers.{n}.enabled=false")]  # only servers its config has: an unknown one breaks codex
    return ["codex", "exec", "--skip-git-repo-check", *(["-m", model] if model else []), "-c", f"model_reasoning_effort={effort}", *off, *mcp_args, *sandbox, "-"]


class Cancelled(Exception):
    pass


# One per tools/call: the processes it runs, so a cancel or the end of the session kills them, and the jobs its progress names.
class Request:
    def __init__(self):
        self.lock, self.cancelled, self.procs, self.jobs = threading.Lock(), False, set(), []

    def cancel(self):
        with self.lock:
            self.cancelled, procs = True, list(self.procs)
        for p in procs:
            kill_tree(p)


TL = threading.local()  # .req: the Request this thread works for; unset in hooks and the CLI


def kill_tree(p):
    if os.name == "nt":
        r = subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL, capture_output=True)
        if r.returncode and p.poll() is None:
            p.kill()  # a sandbox may deny taskkill; the owned process handle can still be terminated
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_tree(cmd, timeout, input=None, **kw):
    # On timeout kill the whole tree: subprocess.run kills only the .cmd shim or shell, and the
    # grandchild keeps the pipes open, so communicate() never returns. None means timed out.
    # Never inherit stdin: in the MCP server it carries the protocol, and a command that reads it would eat requests.
    # On Windows, starting a child that inherits it also blocks until the next message arrives (the hung edit delegates).
    req = getattr(TL, "req", None)
    if req and req.cancelled:
        raise Cancelled
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt", **kw)
    if req:
        with req.lock:
            req.procs.add(p)
            dead = req.cancelled
        if dead:
            kill_tree(p)
    if (job := getattr(TL, "job", None)) is not None:
        job["pid"] = p.pid
        log_job({**job, "status": "running"})  # a hung agent can be found by its pid while it runs
    err, result = "", None
    try:
        out, err = p.communicate(input, timeout=timeout)
        result = p.returncode, out, err
    except subprocess.TimeoutExpired:
        kill_tree(p)
        try:
            err = p.communicate(timeout=10)[1]
        except subprocess.TimeoutExpired:
            pass  # a process that escaped the tree still holds the pipes; give up on it
        result = None
    finally:
        if req:
            with req.lock:
                req.procs.discard(p)
        if job is not None and (result is None or (req and req.cancelled)):
            job["stderr"] = (err or "")[-500:]  # why a timed-out or cancelled agent never answered
    if req and req.cancelled:
        raise Cancelled  # stops the retries too: every try and check runs through here
    return result


def unshim(exe):
    """An npm .cmd shim's target: the shim runs through cmd.exe, which stops at 8191 characters
    (Pylon's 254 tool rules made every Claude delegate fail with "The command line is too long.", 2026-11-24)."""
    try:
        found = [p for p in re.findall(r'"%dp0%\\([^"]+)"', Path(exe).read_text(encoding="utf-8", errors="replace")) if p.lower() != "node.exe"]
    except OSError:
        return [exe]
    if not exe.lower().endswith(".cmd") or not found:
        return [exe]
    target = str(Path(exe).parent / found[-1])  # a native binary, or a script for node (grok's bin/grok has no extension)
    return [target] if target.lower().endswith(".exe") else [shutil.which("node") or "node", target]


def which(cmd):
    # shutil.which finds npm's .cmd shims on Windows; agy also in its install folders, as a running process misses the installer's PATH change.
    found = shutil.which(cmd)
    if found or cmd != "agy":
        return found
    local = os.environ.get("LOCALAPPDATA")
    return next((str(p) for p in [*([Path(local) / "agy" / "bin" / "agy.exe"] if local else []), HOME / ".local" / "bin" / "agy"] if p.is_file()), None)


def run_cli(argv, prompt, cwd, env, timeout=600):
    exe = which(argv[0])
    if not exe:
        return 127, "", f"{argv[0]} not found"
    tmp = None
    if argv[0] == "agy" and AGY_BRIEF in argv:  # agy takes the brief as the -p argument, not on stdin
        i = argv.index(AGY_BRIEF)
        if len(prompt) > AGY_ARG_MAX:
            fd, tmp = tempfile.mkstemp(suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(prompt)
            argv = [*argv[:i], f"Read the file {tmp} and follow the brief in it exactly.", *argv[i + 1:]]
        else:
            argv = [*argv[:i], prompt, *argv[i + 1:]]
        prompt = None
    if os.name == "nt" and len(subprocess.list2cmdline([exe, *argv[1:]])) > 8000:
        exe, *pre = unshim(exe)
        argv = [argv[0], *pre, *argv[1:]]
    if argv[0] == "grok":  # grok takes no prompt on stdin, and a long one overflows the command line
        fd, tmp = tempfile.mkstemp(suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(prompt)
        argv, prompt = [*argv, "--prompt-file", tmp], None
    try:
        # PWD is inherited from this session's shell; opencode works there instead of in cwd, so it must match
        r = run_tree([exe, *argv[1:]], timeout, input=prompt, cwd=cwd, env={**env, "PWD": cwd} if cwd else env)
    finally:
        if tmp:
            os.unlink(tmp)
    if r is None:
        return 124, "", f"timed out after {timeout // 60} minutes"
    return r[0], r[1].strip(), r[2].strip()


def bash():
    # shell=True would mean cmd.exe on Windows, which fails on bash syntax; System32's bash.exe is WSL, another machine.
    found = shutil.which("bash")
    if os.name != "nt":
        return found or shutil.which("sh")
    git = [os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe"),
           os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Git", "bin", "bash.exe")]
    return next((p for p in [found, *git] if p and os.path.isfile(p) and "system32" not in p.lower()), None)


def run_check(check, cwd, timeout=300):
    sh = bash()
    if not sh:
        return 127, "bash not found; on Windows it comes with Git for Windows"
    if re.search(r"\|\s*tail\b", check) and "pipefail" not in check:
        check = "set -o pipefail; " + check  # `pytest | tail` exited 0 with FAILED in its output (deleg10 testfix); tail reads all input, so no SIGPIPE
    r = run_tree([sh, "-c", check], timeout, cwd=cwd)
    if r is None:
        return 124, f"check timed out after {timeout // 60} minutes"
    return r[0], (r[1] + r[2]).strip()


# The command could not run on this machine (missing tool, no permission, timeout); the code was never tested.
ENV_FAIL = re.compile(r"command not found|is not recognized as an internal|permission denied while trying to connect to the docker"
                      r"|cannot connect to the docker daemon|docker daemon is not running|failed to connect to the docker api"
                      r"|error during connect", re.I)
CHECK_ERROR = re.compile(r"error|fail|traceback|assert|exception|not ok", re.I)


def env_failure(code, out):
    return code in (124, 126, 127) or (code != 0 and bool(ENV_FAIL.search(out)))


def do_here(check, code, out, job):
    if code == 124:  # it ran and was stopped at its limit: "could not run here" sent a 30-minute scraper back as missing tools (2026-11-24)
        job["cause"] = "brief"
        return (f"frugal: check `{check}` {out} and was stopped, unfinished. A command that long: run it here in the background, "
                "or split it into shorter runs.")
    job["cause"] = "env"
    return (f"frugal: check `{check}` exited {code} and could not run here:\n{out[-800:]}\n"
            "Do it here: run the same command in your shell. If it fails the same way there, the tool is missing or not running "
            "on this machine (start or install it); the code was not tested.")


def run_brief(text, check, level, effort, cwd, job):
    # The check runs once, here; its exit code and output are the result. An agent only explains a failure, from that output.
    code, out = run_check(check, cwd, TIMEOUT.get(level, 600))  # a data build ran past the old fixed 5 minutes and came back to the chat
    if env_failure(code, out):
        return do_here(check, code, out, job)
    if code == 0:
        return f"frugal: check `{check}` exited 0, passed:\n{out[-300:]}"
    if len(out) <= 4000 and out.count("\n") <= 60:  # short output says it all: an agent explaining it cost 50-130k tokens and ~10 s per failure (deleg10 bugtrace)
        job["cause"] = "code" if CHECK_ERROR.search(out) else "brief"
        return f"frugal: check `{check}` exited {code}: {out}"
    notes = brief(f"{text}\n\nThe command `{check}` already ran and exited {code}. The end of its output:\n{out[-8000:]}\n\n"
                  "Find the cause of each failure from this output and the code. Do not run the command again, and do not change any file.",
                  "search", None, level, effort, cwd, job=job)
    job["cause"] = "code" if CHECK_ERROR.search(out) else "brief"
    reason = f"check `{check}` exited {code}: {out[-400:]}"
    if not CHECK_ERROR.search(out):
        reason += " (no error in the output: a silent part such as test, grep -q or git diff --quiet failed)"
    return f"frugal: {reason}\n\nAgent notes, not a test result:\n{notes}"


def cli_reply(agent, out, err, job):
    """The agent's answer from its CLI output; the tokens and cost it reports add up in job across tries."""
    def add(tokens, cost=0):
        job["tokens"] = job.get("tokens", 0) + (tokens or 0)
        if cost or "cost" in job or agent == "claude":
            job["cost"] = job.get("cost", 0) + (cost or 0)
    try:
        if agent == "claude":  # --output-format json; cache reads count, as in grok's and opencode's totals
            j = json.loads(out)
            u = j.get("usage") or {}
            add(sum(u.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), j.get("total_cost_usd"))
            return ("", err or j.get("result", "")) if j.get("is_error") else (j.get("result") or "", err)
        if agent == "grok":  # --output-format json
            j = json.loads(out)
            add((j.get("usage") or {}).get("total_tokens"), j.get("total_cost_usd"))
            if used_models := j.get("modelUsage"):  # keyed by model id; subagents add rows, so the one with most calls ran the task
                job["model"] = max(used_models, key=lambda m: used_models[m].get("modelCalls") or 0)
            if isinstance(error := j.get("error"), str) and error:
                err = "\n".join(filter(None, (err, error)))
            return j.get("text") or "", err or ("" if j.get("text") else out)
        if agent == "antigravity":  # --output-format json: {status, response, error?, usage}
            j = json.loads(out)
            add((j.get("usage") or {}).get("total_tokens"))
            return ("", j.get("error") or err or out) if j.get("status") == "ERROR" or j.get("error") else (j.get("response") or "", err)
        if agent == "opencode":  # --format json: one event per line
            events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
            if not events:
                return out, err
            parts = [e.get("part") or {} for e in events]
            add(sum((p.get("tokens") or {}).get("total") or 0 for p in parts if p.get("type") == "step-finish"),
                sum(p.get("cost") or 0 for p in parts if p.get("type") == "step-finish"))
            text = "\n".join(p["text"] for p in parts if p.get("type") == "text" and p.get("text")).strip()
            return text, err or ("" if text else out)
    except (ValueError, AttributeError, TypeError):
        return out, err
    if m := re.search(r"^tokens used\s*\n([\d,]+)", err, re.M):  # codex exec ends its stderr log with the count
        add(int(m.group(1).replace(",", "")))
    return out, err


BUSY = {}


NOISE_DIRS = {".pnpm-store", "node_modules", ".venv", "venv", "__pycache__", ".cache", "dist", "build", ".next", "target"}


def touched(cwd):
    """Modified and untracked files of cwd's git tree, with their mtimes; {} outside one."""
    try:
        out = subprocess.run(["git", "ls-files", "-m", "-o", "--exclude-standard", "-z"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    files = {}
    for f in filter(None, out.decode("utf-8", "replace").split("\0")):
        if NOISE_DIRS & set(f.replace("\\", "/").split("/")):
            continue  # dependency and cache dirs, gitignored or not
        try:
            files[f] = os.path.getmtime(os.path.join(cwd, f))
        except OSError:
            pass  # deleted: frugal: list deletions too with `git ls-files -d`
    return files


def name(i):
    """The name Frugal Deck shows for an account (renaming there sets it); the id where none is set."""
    try:
        label = json.loads((HOME / ".frugal-deck" / "settings.json").read_text(encoding="utf-8"))["labels"][i]
        return label.strip() if isinstance(label, str) and label.strip() else i
    except (OSError, ValueError, KeyError, TypeError):
        return i


def relogin(ids):
    return "\n".join(f"frugal: secondary account {name(i)} needs login: /frugal:accounts login {i}. Hide: /frugal:accounts dismiss {i}" for i in ids)


@file_lock()
def clear_dismissal(aid):
    path = DIR / "notices.json"
    notices = read_json(path) or {}
    entry = notices.get(aid, {})
    if "global" in entry or "sessions" in entry:
        entry.pop("global", None)
        entry.pop("sessions", None)
        write_json(path, notices)


def notice_scope(entry, sid):
    return "global" if entry.get("global") else "session" if sid in entry.get("sessions", []) else None


def login_notices(sid):
    if not sid or not any(a.get("needs_login") for a in load()["accounts"]):
        return ""
    with file_lock():
        path = DIR / "notices.json"
        notices, ids = read_json(path) or {}, []
        for a in load()["accounts"]:
            if not a.get("needs_login") or a.get("kind") not in RULES:
                continue
            i = a["id"]
            entry = notices.setdefault(i, {})
            if notice_scope(entry, sid) or sid in entry.get("shown", []):
                continue
            entry.setdefault("shown", []).append(sid)
            ids.append(i)
        if ids:
            write_json(path, notices)
    return relogin(ids)


def failed_try(job, a, model, code, began, reason, cause):
    # Every try's reason, for Frugal Deck's Failed tasks; the reply names only the last one.
    job.setdefault("failures", []).append({"account": a["id"], "model": model, "exit": code, "seconds": round(time.time() - began), "reason": reason[-300:], "cause": cause})
    job["cause"] = cause


REVIEW_TIMEOUT = 180
REVIEW_DIFF_MAX = 12000
# Added where the main chat is told to review a delegated edit's diff.
AFTER_REVIEW = ('A "Review (light...): ok" reply means done: no diff re-read, no spot-check; tell the user in at most 3 lines. '
                '"fix" lists issues: send them back as an edit job.')


def diff_of(cwd, files):
    def git(*args):
        return subprocess.run(["git", *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30).stdout.decode("utf-8", "replace")
    new = set(git("ls-files", "-o", "--exclude-standard", "-z").split("\0"))
    out = ""
    for f in files:  # `git diff` alone says nothing about a new file
        out += git("diff", "--no-color", "--no-ext-diff", *(["--no-index", "--", "/dev/null", f] if f in new else ["--", f]))
        if len(out) > REVIEW_DIFF_MAX:
            return out[:REVIEW_DIFF_MAX] + "\n[diff truncated]"
    return out


def review(task, files, editor, cwd, mcp=()):
    """One light read-only look at a finished edit; returns the lines to append to its reply. Only a cancel gets out of it."""
    # frugal: files are those changed since the job began, so edits running in parallel in one tree show in each other's review.
    outer, job, status, line = getattr(TL, "job", None), None, "failed", "Review: skipped"
    try:
        data = load()
        # a task on a restricted MCP server keeps to the account kinds that server allows; the review passes no servers, so it stays out
        if any(n in data.get("claude_only_mcp", []) or n in data.get("mcp_kinds", {}) for n in mcp):
            return line
        diff = diff_of(cwd, files)
        if not diff:
            return line
        job = {"id": os.urandom(6).hex(), "session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "cwd": cwd, "kind": "review", "level": "light",
               "brief": f"Review: {task.strip()}".split("\n")[0][:200], "start": time.time(), "editor": editor}
        log_job({**job, "status": "running"})
        if (req := getattr(TL, "req", None)):
            req.jobs.append(job)
        TL.job = job
        reply = brief(f"Review a finished edit. Read only: change no file.\n\nThe task was:\n{task}\n\n`git diff` of the files it touched:\n{diff}\n\n"
                      "Reply exactly 'ok' or 'fix:' then up to 10 lines path:line issue. Only real bugs or unmet goal, no style.",
                      "search", None, "light", None, cwd, job=job)
        if m := re.search(r"^Done by [^\n]*\n(.*)", reply, re.M | re.S):
            said = m[1].strip()
            issues = [x.strip() for x in said[4:].splitlines() if x.strip()][:10] if said.lower().startswith("fix:") else []
            if said.strip(" .'\"`*").lower() == "ok":
                status, line = "done", f"Review (light, {job['account']}): ok"
            elif issues:
                status, line = "done", "\n".join([f"Review (light, {job['account']}): fix", *issues])
        if status == "failed" and not job.get("account"):
            status = "not delegated"
    except Cancelled:  # the edit is done: a cancel stops only the review
        status = "cancelled"
    except Exception:
        traceback.print_exc()  # the edit is done: a broken review never changes that
    finally:
        TL.job = outer
        if job:
            entry = {**job, "status": status, "end": time.time(), "result": line[:300]}
            if status == "failed":
                entry["cause"] = job.get("cause") or "brief"
            else:
                entry.pop("cause", None)
            log_job(entry)
    return line


def brief(text, kind, check, level, effort, cwd, mcp=(), job=None):
    job = {} if job is None else job  # filled with the account, model and cost of the last try
    reviewing, task = job.get("kind") == "review", text
    if check and kind == "run":
        return run_brief(text, check, level, effort, cwd, job)
    if (barred := [n for n in mcp if n in load().get("no_delegate_mcp", [])]):  # set per server in Frugal Deck's MCP servers
        return f"frugal: {', '.join(barred)} is off for delegates in Frugal Deck. Do it here."
    found = session_mcp(cwd) if mcp else {}
    names = {mcp_rule(k)[5:]: k for k in found}  # a brief may name "claude_ai_Pylon", as the tool names spell it
    mcp = [n if n in found else names.get(n, n) for n in mcp]
    if (missing := [n for n in mcp if n not in found]):
        return f"frugal: this session has no MCP server named {', '.join(missing)}. Do it here."
    servers, expired = with_auth({n: found[n] for n in mcp})
    if expired:
        return f"frugal: this session's login to {', '.join(expired)} expired; call one of its tools here once to refresh it, then delegate again."
    allow, deny, failed, ro = mcp_rules(servers, cwd)
    if failed:
        job["cause"] = "frugal"
        return f"frugal: could not list the tools of {', '.join(failed)} to keep the delegate read-only. Do it here."
    if level not in LEVELS and kind == "edit" and len(text) > 2500:
        level = "heavy"  # a long edit brief is multi-file work: on the standard level it ran past 10 minutes and started over
    raw = kind == "note"  # a heads-up check wants the bare answer, or "" when no account answered
    failure, tried, failed_kinds, check_fails = "", [], set(), set()
    spent, escalate = 0, False  # spent: tries of a strong account that failed slowly; escalate: a weak account failed the work
    start = touched(cwd) if kind == "edit" else {}
    if check:
        text += f"\n\nDone when this bash command exits 0: {check}"

    def changes():
        return sorted(f for f, t in touched(cwd).items() if start.get(f) != t) if kind == "edit" else []

    def reviewed(reply):
        changed = changes()
        return f"{reply}\n{review(task, changed, a['id'], cwd, mcp)}" if changed else reply + ("\nNo file changed; the check already passed." if kind == "edit" and check else "")

    while spent < MAX_TRIES:
        accounts = load()["accounts"]
        refresh_key_plans(accounts)
        record_plans(accounts)
        with LOCK:
            data = load()
            # A heads-up note carries the session transcript, which never goes to Grok or OpenCode.
            # A task needing a claude_only_mcp server never goes to Codex, Grok or OpenCode, nor one needing a server with an
            # mcp_kinds list to an account of another kind; a server without a list goes to any kind.
            only, kinds = data.get("claude_only_mcp", []), data.get("mcp_kinds", {})  # both set per server in Frugal Deck's MCP servers
            accounts = data["accounts"]
            if reviewing:  # free OpenCode timed out on all 9 reviews from 2026-12-01 onward
                accounts = [a for a in accounts if a["id"] not in tried and not (agent(a["kind"]) == "opencode" and tier(a) == "free")]
            pool = [a for a in order(accounts, BUSY, level, data, kind) if a["id"] not in tried and not (raw and agent(a["kind"]) in ("grok", "opencode", "antigravity"))
                    and not any(a["kind"] != "claude" and n in only or n in kinds and a["kind"] not in kinds[n] for n in servers) and not blocked(a, data)]
            if servers:  # frugal: Antigravity delegates do not take MCP servers yet.
                if pool and all(a["kind"] == "antigravity" for a in pool):
                    return "Antigravity delegates do not take MCP servers yet."
                pool = [a for a in pool if a["kind"] != "antigravity"]
            if not pool:
                break
            # After a failure another provider goes first: three free OpenCode models failed one after another on its server errors.
            # After a weak account (OpenCode, Antigravity, Grok) failed, an untried Claude or Codex goes before any other weak one, on heavy.
            weak_failed = bool(failed_kinds - set(STRONG_KINDS))
            if escalate and level not in ("heavy", "max") and any(x["kind"] in STRONG_KINDS for x in pool):
                level = "heavy"
                pool = [x for x in pool if x["kind"] in STRONG]
            pool.sort(key=lambda x: (x["id"] == job.get("editor"), reviewing and tier(x) == "free", weak_failed and x["kind"] not in STRONG_KINDS, x["kind"] in failed_kinds))
            a = pool[0]
            BUSY[a["id"]] = BUSY.get(a["id"], 0) + 1
        tried.append(a["id"])
        model, eff = choose(a, kind, level, effort)
        job.update(account=a["id"], model=model, level=level if level in LEVELS else DEFAULT_LEVEL.get(kind, "light"))
        log_job({**job, "status": "running"})  # Frugal Deck shows who runs it, and who took over after a failed try
        began = time.time()
        prompt = (f"{text}\n\nA previous attempt failed: {failure}" if failure else text) + \
            ("" if raw or reviewing else "\n\nReply in under 150 words: what you found or changed, with file paths.")
        if raw:
            pass  # the side agent gets only the brief
        elif a["kind"] == "claude":
            prompt = "/frugal:frugal " + prompt + "\n\n" + SCRATCH_RULE.strip() + INSTALL_RULE  # loads frugal's rules in the delegated session
        else:
            prompt = f"{CODEX_RULES}\n\n{prompt}"  # Codex cannot load the skill, so it gets the essentials
        env = child_env(a, {DELEGATED: "1"})
        env.pop("FRUGAL_DECK_MCP", None)  # the chat's server configs, which may carry keys; a delegate gets only its servers, in mcp_file
        if a["kind"] != "claude":
            # frugal: a token is found by the server's name in the variable (SERVICEMINDER_MCP_TOKEN); read bearer_token_env_var if one is named otherwise.
            env = {k: v for k, v in env.items() if not any(n.upper() in k.upper() for n in only)}
        if a["kind"] == "grok":
            env.update(GROK_CLAUDE_MCPS_ENABLED="false", GROK_CLAUDE_HOOKS_ENABLED="false")  # grok loads Claude's MCP servers and hooks by default
        off = [n for n in only if n in codex_mcp(a)] if a["kind"] == "codex" else []
        mcp_args, mcp_env = mcp_for(a["kind"], servers, ro) if servers and agent(a["kind"]) in ("codex", "opencode") else ([], {})
        env.update(mcp_env)
        mcp_file = None
        if servers and a["kind"] in ("claude", "grok"):  # a file, not an argument: server configs can carry tokens, and a command line is visible to every process
            fd, mcp_file = tempfile.mkstemp(suffix=".json" if a["kind"] == "claude" else ".md")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                if a["kind"] == "claude":
                    json.dump({"mcpServers": servers}, f)
                else:  # a Grok agent file; its frontmatter takes ACP's server list, written as JSON, which YAML reads too
                    pairs = lambda d: [{"name": k, "value": v} for k, v in (d or {}).items()]
                    acp = [{"type": "http", "name": mcp_rule(n)[5:], "url": c["url"], "headers": pairs(c.get("headers"))} if c.get("url") else
                           {"name": mcp_rule(n)[5:], "command": c["command"], "args": c.get("args") or [], "env": pairs(c.get("env"))} for n, c in servers.items()]
                    f.write(f"---\nname: frugal-mcp\ndescription: frugal delegate with MCP servers\nmcpServers: {json.dumps(acp)}\n---\n")
        timeout_check = None
        try:
            if servers and a.get("config_dir"):
                clear_needs_auth(a["config_dir"], [n for n, c in servers.items() if c.get("url")])
            before = touched(cwd) if kind == "edit" else {}
            code, out, err = run_cli(argv_for(a, kind, model, eff, off, mcp_file, allow, deny, mcp_args), prompt, cwd, env, REVIEW_TIMEOUT if reviewing else TIMEOUT.get(level, 600))
            quick = code not in (0, 124) and time.time() - began < QUICK
            # 9 of 16 failed edits had changed files before timing out (2026-12-01 onward).
            if code == 124 and kind == "edit" and (left := sorted(f for f, t in touched(cwd).items() if before.get(f) != t)):
                timeout_check = run_check(check, cwd) if check else None
                if timeout_check is None or timeout_check[0] != 0:
                    job["cause"] = "brief"
                    if level in ("heavy", "max"):
                        with LOCK, file_lock():
                            data = load()
                            for x in data["accounts"]:
                                if x["id"] == a["id"]:
                                    x["slow_day"] = today()
                            save(data)
                    return (f"frugal: {a['id']} timed out after changing {', '.join(left[:30])}, untested. "
                            "Review that diff here, then finish it here or delegate the rest, saying what is already done.")
                code, out = 0, "The agent timed out, but the check passed."
        finally:
            with LOCK:
                BUSY[a["id"]] -= 1
            if mcp_file:
                os.unlink(mcp_file)
        cost = job.get("cost", 0)
        raw_reply = out + "\n" + err
        out, err = cli_reply(agent(a["kind"]), out, err, job)
        cost = job.get("cost", 0) - cost  # this try's cost: job's adds up every try, on any account
        model = job.get("model")  # grok names its model only in its output
        cli_failed = code != 0 or not out
        api_error = raw_reply if a["kind"] == "api" and cli_failed else ""
        failure_output = f"{out}\n{err}\n{api_error}" if code != 0 else ""
        api_limit = bool(api_error and (LIMIT.search(api_error) or re.search(r"\b402\b|payment required|limit exceeded|insufficient (?:credits|balance)", api_error, re.I)))
        refresh_plan = google_free = None
        with LOCK, file_lock():
            data = load()
            for x in data["accounts"]:
                if x["id"] == a["id"]:
                    if x["kind"] == "api" and cost:
                        add_spend(x, cost)
                    if api_limit and x.get("provider") == a.get("provider"):
                        if x.get("provider") in KEY_PLANS:
                            refresh_plan = x
                        elif x.get("provider") == "google" and re.search(r"\b429\b", api_error) and "free_tier" in api_error.lower():
                            manual = x.get("plan")
                            google_free = x["id"], manual if manual in PLAN_TOP else "free"
                    if AUTH.search(failure_output):
                        x["needs_login"] = True
                    elif code != 0 and CONFIG.search(out + err):
                        x["exhausted_until"] = time.time() + HOUR
                        x["bench_reason"] = "config"
                    elif api_limit or LIMIT.search(failure_output):
                        x["exhausted_until"] = limit_until(api_error or failure_output)
                        x["bench_reason"] = "limit"
                    else:
                        # GLM and crouton OpenCode models failed 33 times in two weeks with the same "Unexpected server error",
                        # each retried every task. Only the same error counts, ids and timestamps aside: one network blip never benches.
                        if code != 0 and code != 124 and agent(x["kind"]) == "opencode":
                            sig = re.sub(r"\w*\d\w*", "", (err or out)[-300:])
                            same = x.get("errors_day") == today() and x.get("error_sig") == sig
                            x["errors"], x["errors_day"], x["error_sig"] = (x.get("errors", 0) if same else 0) + 1, today(), sig
                            if x["errors"] >= 3:
                                x["exhausted_until"] = time.time() + 6 * HOUR
                                x["bench_reason"] = "errors"
                                x["errors"] = 0
                        elif code == 0:
                            x["errors"] = 0
                        if code == 124 and level in ("heavy", "max"):
                            x["slow_day"] = today()
                        x["used"] = (x.get("used", 0) if x.get("day") == today() else 0) + 1
                        x["day"] = today()
            save(data)
        if google_free:
            record_plan(*google_free, "google-429")
        if refresh_plan is not None:
            refresh_key_plan(refresh_plan, force=True)
        label = f"{name(a['id'])} ({', '.join(filter(None, [model, f'{eff} effort' if eff else None]))})"
        if cli_failed:
            failure = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", err.strip() or out.strip() or f"exit {code}").split())[-400:]
            cause = "brief" if code == 124 else "account"
            failed_try(job, a, model, code, began, failure, cause)
            failed_kinds.add(a["kind"])
            if reviewing:  # an OpenCode review failed in 23 s on "Unexpected server error" (2026-12-05 test): any exit but a timeout tries the next account
                if cause != "account":
                    break
                continue
            spent += a["kind"] in STRONG_KINDS and not quick
            escalate = escalate or a["kind"] not in STRONG_KINDS and not quick
            if code == 124 and level not in ("heavy", "max"):
                level = "heavy"  # bigger than its level: the next try gets a strong account and 20 minutes instead of another 10
            continue
        if check:
            c, tail = timeout_check or run_check(check, cwd)
            if env_failure(c, tail):
                return f"{do_here(check, c, tail, job)}\n\nChanges by {label}, untested:\n{out[:2000]}"
            if c != 0:
                failure = f"check `{check}` exited {c}: {tail[-400:]}"
                if not CHECK_ERROR.search(tail):
                    failure += " (no error in the output: a silent part such as test, grep -q or git diff --quiet failed)"
                check_failure = failure
                left = sorted(f for f, t in touched(cwd).items() if before.get(f) != t) if kind == "edit" else []
                if left:
                    failure += (f" Its changes are still in the tree ({', '.join(left[:30])}): review and keep them, "
                                "finish only what the check still needs, and never revert them.")
                failed_try(job, a, model, code, began, failure, "code" if CHECK_ERROR.search(tail) else "brief")
                failed_kinds.add(a["kind"])
                spent += a["kind"] in STRONG_KINDS
                escalate = escalate or a["kind"] not in STRONG_KINDS
                if check_failure in check_fails:
                    # The same check output after two accounts' work: the check itself fails, another try only redoes it.
                    # Said in the reply, or the chat redid the work here against the same check (2026-11-23, 334K tokens).
                    job["cause"] = "brief"
                    failure = f"two accounts' work failed the check the same way; fix the check or the brief before redoing it: {failure}"
                    break
                check_fails.add(check_failure)
                continue
            return reviewed(f"Done by {label}; check `{check}` exited 0, passed:\n{tail[-300:]}\n\nAgent notes:\n{out[:2000]}")
        if raw:
            return out
        if kind == "edit" and not changes():  # a brief the agent never acted on (agy got none) is no done edit
            failure = "no file changed"
            failed_try(job, a, model, code, began, failure, "brief")
            failed_kinds.add(a["kind"])
            spent += a["kind"] in STRONG_KINDS
            escalate = escalate or a["kind"] not in STRONG_KINDS
            continue
        return reviewed(f"Done by {label}.\n{out[:2000]}")
    if raw:
        return ""
    # Work a failed try left in the tree: without the list, the chat redid files that already existed.
    left = sorted(f for f, t in touched(cwd).items() if start.get(f) != t) if kind == "edit" else []
    changed = f" Changed, untested: {', '.join(left[:30])}; review that diff here before redoing any of it." if left else ""
    if not tried:
        why = why_none(load(), servers, level)
        return f"frugal: no secondary account can take this{f' ({why})' if why else ''}. Do it here; on Opus or Fable, give the same brief to one Agent call (subagent_type general-purpose, model sonnet) instead."
    return f"frugal: no secondary account finished this{f' ({failure})' if failure else ''}.{changed} Do it here; on Opus or Fable, give the same brief to one Agent call (subagent_type general-purpose, model sonnet) instead."


SPEC = {
    "name": "delegate",
    "description": "Runs bounded work on the user's secondary accounts so this account's limits last: searches, reading or summarizing files, "
                   "edits you can brief exactly. A lone test or build run stays here: its output comes back either way. Independent pieces go in \"tasks\" and run in parallel. "
                   "Keep design and the final check here; \"do it here\" means do it yourself. "
                   "A run stops at 10 minutes (heavy 20, max 30): split a brief bigger than that into parts. "
                   "A done edit gets a light review. " + AFTER_REVIEW,
    # With many MCP servers Claude Code defers their tools behind ToolSearch; deferred, delegate went uncalled (2026-11-23: 0 of 5 chats).
    "_meta": {"anthropic/alwaysLoad": True},
    "inputSchema": {"type": "object", "required": ["kind"], "properties": {
        "task": {"type": "string", "description": "Goal, exact paths, done-when. With kind run it is never executed: it only guides the explanation of a failure. Never ask an edit delegate to commit: Codex cannot write .git; commit here after reviewing the diff."},
        "tasks": {"type": "array", "items": {"type": "string"}, "description": "Independent briefs, run in parallel."},
        "kind": {"type": "string", "enum": ["search", "edit", "run"], "description": "search: read-only. edit: changes files. run: runs commands and reports."},
        "check": {"type": "string", "description": "Bash command (Git Bash on Windows) that exits 0 when done right; only this brief's own files, never ones a parallel brief makes. With kind run: the command to run, once; put every command to run here, chained with &&. A pipe exits with its last stage: put `set -o pipefail;` first when piping a run into tail or head, or a failing run passes."},
        "cwd": {"type": "string", "description": "Directory the work happens in (sandbox root, check runs there). Default: the folder the check starts with `cd` into, else the session's project dir. Set it when the work is outside the project."},
        "level": {"type": "string", "enum": LEVELS, "description": "light: searches, reads. standard: edits, multi-file too when the brief gives the change per file. heavy: design left to the delegate. max: after heavy failed. With kind run: the command's time limit, 10 minutes, heavy 20, max 30."},
        "effort": {"type": "string", "enum": EFFORTS[:-1], "description": "Overrides the effort of the level."},
        "mcp": {"type": "array", "items": {"type": "string"},
                "description": "MCP servers of this session the task needs (the <name> in mcp__<name>__ tools). The delegate gets those servers' read-only tools only."},
    }},
}


def log_job(entry):
    # frugal: the file only grows; trim it to the last few thousand lines once it gets large.
    if entry.get("status") == "running" and entry.get("pid"):
        entry = {**entry, "server_pid": os.getpid()}
    with file_lock(), open(JOBS, "a+b") as f:
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write((json.dumps(entry) + "\n").encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())  # a crash left 14961 null bytes in jobs.jsonl (2026-11-30)


def outcome(text, job):
    if re.match(r"frugal: check `.*` exited [1-9]\d*[:,]", text):
        return "failed"
    if re.search(r"^(Done by |frugal: check `.*` exited 0, passed)", text, re.M):
        return "done"
    return "failed" if job.get("account") or job.get("cause") else "not delegated"  # a run check that failed here has a cause, no account


def run_job(b, args, cwd):
    kind = args.get("kind", "search")
    job = {"id": os.urandom(6).hex(), "session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "cwd": cwd, "kind": kind,
           "brief": b.strip().split("\n")[0][:200], "start": time.time()}
    log_job({**job, "status": "running"})
    if (req := getattr(TL, "req", None)):
        req.jobs.append(job)
    text, TL.job = None, job
    try:
        text = brief(b, kind, args.get("check"), args.get("level"), args.get("effort"), cwd, args.get("mcp") or (), job)
        return text
    finally:
        TL.job = None
        status = "cancelled" if text is None and req and req.cancelled else outcome(text, job) if text else "failed"
        entry = {**job, "status": status, "end": time.time(), "result": (text or "")[:300]}
        if status == "failed":
            entry["cause"] = job.get("cause") or "frugal"
        else:
            entry.pop("cause", None)  # done after a failed try is not a failure
        log_job(entry)


def work_dir(args):
    """The cwd given, else the folder a check starts with `cd <dir> &&`, else the session's project dir."""
    if args.get("cwd"):
        return args["cwd"]
    proj = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    if m := re.match(r"""\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*&&""", args.get("check") or ""):
        d = os.path.expanduser(m.group(1).strip("\"'"))
        if os.name == "nt":
            d = re.sub(r"^/([a-zA-Z])(/|$)", r"\1:/", d)  # Git Bash's /d/x is D:/x
        # A relative cd, or one into the project, keeps the project as the root: jobs ran in backend/, where the check's own
        # `cd backend` failed and frontend/ was outside the sandbox (23 failed edit jobs, Opus deleg10, 2026-11-30).
        if os.path.isabs(d) and os.path.isdir(d) and not Path(d).resolve().is_relative_to(Path(proj).resolve()):
            return d
    return proj


def system_dir(cwd):
    # An elevated shell starts in C:\Windows\System32: an account working there can write neither there nor in the project.
    root = os.environ.get("SystemRoot")
    return bool(root) and Path(cwd).resolve().is_relative_to(Path(root).resolve())


def delegate(args):
    # A model reaches for "brief" or "prompt" first; each rejected call re-reads the whole context. A run needs only its check.
    one = args.get("task") or args.get("brief") or args.get("prompt")
    briefs = [*(args.get("tasks") or []), *([one] if one else [])]
    if not briefs and args.get("kind") == "run" and args.get("check"):
        briefs = ["Report each failure verbatim with its file:line."]
    if not briefs:
        return 'frugal: put the brief in "task", or independent briefs in "tasks".'
    cwd = work_dir(args)
    if not os.path.isdir(cwd):
        return f'frugal: cwd "{cwd}" is not a directory. Delegate again with cwd set to an existing directory.'
    if system_dir(cwd):
        return f"frugal: this would run in {cwd}, where a secondary account cannot write. Delegate again with cwd set to the project folder."
    req = getattr(TL, "req", None)

    def work(b):
        TL.req = req  # pool threads start without it
        return run_job(b, args, cwd)

    with concurrent.futures.ThreadPoolExecutor(len(briefs)) as ex:
        out = list(ex.map(work, briefs))
    return out[0] if len(out) == 1 else "\n\n".join(f"## Task {i}\n{r}" for i, r in enumerate(out, 1))


PROGRESS_EVERY = 15  # seconds between progress notifications; they also tell a client that resets its timeout on progress that the call is alive


def progress_message(req, start):
    names = ", ".join(dict.fromkeys(j.get("account") or "starting" for j in req.jobs)) or "starting"
    return f"{names}: {int(time.time() - start) // 60} min"


def serve(inp=None, outp=None):
    # Each tools/call runs in its own thread, so the loop keeps reading: pings, cancellations, and the end of the session.
    inp, outp, out_lock, live, workers = inp or sys.stdin, outp or sys.stdout, threading.Lock(), {}, []

    def send(msg):
        with out_lock:
            outp.write(json.dumps(msg) + "\n")
            outp.flush()

    def beat(req, token, done):
        start, n = time.time(), 0
        while not done.wait(PROGRESS_EVERY):
            n += 1
            send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": token, "progress": n, "message": progress_message(req, start)}})

    def call(rid, p, req):
        TL.req, done = req, threading.Event()
        token = (p.get("_meta") or {}).get("progressToken")
        beater = threading.Thread(target=beat, args=(req, token, done), daemon=True) if token is not None else None
        if beater:
            beater.start()
        try:
            text = delegate(p.get("arguments") or {}) if p.get("name") == "delegate" and active() else "frugal: no secondary account is set up."
        except Cancelled:
            text = None
        except Exception as e:  # one bad call must not close the server for the rest of the session
            with open(DIR / "errors.log", "a", encoding="utf-8") as f:
                traceback.print_exc(file=f)
            text = f"frugal: delegate failed ({type(e).__name__}: {e}). Do it here."
        finally:
            done.set()
            if beater:
                beater.join()
            live.pop(rid, None)
        if text is not None and not req.cancelled:  # a cancelled request gets no reply
            send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}]}})

    for line in inp:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        rid, method = msg.get("id"), msg.get("method")
        if rid is None:
            if method == "notifications/cancelled" and (req := live.get((msg.get("params") or {}).get("requestId"))):
                req.cancel()
            continue
        if method == "tools/call":
            live[rid] = Request()
            workers = [t for t in workers if t.is_alive()] + [threading.Thread(target=call, args=(rid, msg.get("params") or {}, live[rid]), daemon=True)]
            workers[-1].start()
            continue
        if method == "initialize":
            result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "frugal-accounts", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [SPEC] if active() else []}
        elif method == "ping":
            result = {}
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": rid, "result": result})
    for req in list(live.values()):  # the session ended: no agent keeps working for nobody
        req.cancel()
    end = time.time() + 10
    for t in workers:  # their jobs log as cancelled before the process exits; else they stayed "running" forever
        t.join(max(0, end - time.time()))


# Hooks keep per-session state (rule shown, reads this prompt, waived denials) next to the accounts file.
def state(sid):
    return DIR / f"session-{re.sub(r'[^A-Za-z0-9_-]', '', sid)[:64]}.json"


def read_state(sid):
    try:
        return json.loads(state(sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


OPENCODE_TIP = "frugal: free OpenCode models need no login and can take light delegated work; offer the user: /frugal:accounts add opencode"


def opencode_tip():
    """One line, at most every 7 days, when Deck is not installed and no OpenCode account exists. hook-prompt's shell gate is unchanged."""
    if perf.deck_installed() or any(a.get("kind") == "opencode" for a in load().get("accounts") or []):
        return ""
    stamp = DIR / "opencode-tip"
    try:
        if time.time() - stamp.stat().st_mtime < 7 * 86400:
            return ""
    except OSError:
        pass
    with file_lock():
        try:
            if time.time() - stamp.stat().st_mtime < 7 * 86400:
                return ""
        except OSError:
            pass
        try:
            DIR.mkdir(exist_ok=True)
            stamp.write_text(str(int(time.time())), encoding="utf-8")
        except OSError:
            return ""
    return OPENCODE_TIP


def hook_prompt(event):
    # A background task's completion arrives as a prompt too: resetting the per-prompt counts there let long benchmark
    # sessions (dozens of background runs) stay under every budget, so their notes and denials never fired.
    if os.environ.get(DELEGATED) or "<task-notification>" in event.get("prompt", ""):
        return ""
    if (m := re.match(r"\s*/frugal:heads-up\b(.*)", event.get("prompt", ""), re.S)):
        return heads_up_set(event.get("session_id", ""), m.group(1))
    result = {}
    tip = opencode_tip()
    if context := " ".join(filter(None, [rule(event) if active() else "", tip])):
        result["hookSpecificOutput"] = {"hookEventName": "UserPromptSubmit", "additionalContext": context}
    if BAND not in os.environ and DECK not in os.environ and (notice := login_notices(event.get("session_id", ""))):
        result["systemMessage"] = notice
    return json.dumps(result) if result else ""


def prune():
    cutoff = time.time() - 7 * 86400
    for f in DIR.glob("session-*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def rule(event):
    sid = event.get("session_id", "")
    ids = ", ".join(a["id"] for a in ready(load()["accounts"]))
    p = event.get("prompt") or ""
    p = (re.search(r"<command-args>(.*?)(</command-args>|$)", p, re.S) or [p, p])[1].strip()
    with file_lock():
        s = read_state(sid)
        if not s:
            prune()  # once per new session: state files of week-old sessions
        state(sid).write_text(json.dumps({**s, "announced": ids, "reads": 0, "shell": 0, "edits": 0, "delegated": 0, "agent": False,
                                          "request": " ".join(p.split())[:500], "files": [], "pre_read": False}), encoding="utf-8")
    if small(event):
        return ""
    if s.get("announced") != ids:
        # The first prompt comes before any reply, so the model is not known yet: the model reads which half applies.
        only = deck_only()
        return (f"frugal: secondary accounts are set up. On Opus or Fable, delegate every bounded task with {TOOL}, level per task; "
                f"keep here only design, judgment calls and the final check. A change that edits two or more files, backend-only too: do not read the files here: after at most one search to find them, send the request as one edit job, level heavy (goal, files, constraints, a check that proves it; the delegate reads the code and designs the change), then review its diff. {AFTER_REVIEW} On Haiku or Sonnet, work here; {TOOL} only when the user asks."
                + (f" MCP servers for delegates only, not loaded here: {', '.join(only)}; name one in mcp when a task needs it." if only else "")
                + where(event))
    line = nudge(s.get("reads", 0), s.get("shell", 0), s.get("delegated", 0))
    return line and line + where(event)


def where(event):
    # An elevated chat starts in System32, where delegate refuses a call without cwd; the model read that as "delegation is off here".
    cwd = event.get("cwd") or work_dir({})
    return f" This chat runs in {cwd}: give every {TOOL} call cwd set to the project folder." if system_dir(cwd) else ""


def nudge(reads, shell, delegated):
    # The same line on every prompt went unread (one session got it 120 times and delegated 14 times in 34 prompts);
    # this one shows only after a prompt that worked here past a budget, and says how much.
    if delegated or (reads <= EXPLORE_BUDGET and shell <= SHELL_BUDGET):
        return ""
    done = " and ".join(t for t in (f"{reads} reads and searches" if reads else "", f"{shell} shell commands" if shell > SHELL_BUDGET else "") if t)
    return f"frugal: the last prompt ran {done} here and delegated none. Send bounded pieces to {TOOL}."


QUOTED = re.compile(r"\"(?:\\.|[^\"\\])*\"|'[^']*'")
def reads_only(cmd):
    """True when each command of a chain or pipeline only reads (cat, grep, ls, git log), with no redirect into a file."""
    if "<<" in cmd or "`" in cmd or "$(" in cmd:
        return False
    s = re.sub(r"\d?>\s*(/dev/null|&\d|\$null)", "", QUOTED.sub('""', cmd))  # a quoted | or > is a pattern, not a pipe
    if ">" in s or re.search(r"\bsed\b[^|;&]*\s(-i|--in-place)", s) or re.search(r"\bfind\b[^|;&]*\s-(delete|exec|ok)", s):
        return False
    parts = [re.sub(r"^([A-Za-z_]\w*=\S*\s+)+", "", p.strip()) for p in re.split(r"&&|\|\||;|\|", s)]
    parts = [p for p in parts if p and not NEUTRAL.match(p)]
    return bool(parts) and all(READ_ONLY.match(p) for p in parts)


def session_model(path):
    """Model of the session's last reply, read from the transcript tail; "" before the first reply."""
    try:
        with open(path or "", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - (1 << 21)))
            m = re.findall(rb'"message":\{"model":"(claude-[^"]+)"', f.read())
    except OSError:
        return ""
    return m[-1].decode() if m else ""


def small(event):
    """Haiku or Sonnet work here even with secondary accounts: briefing a delegate and checking its result cost about what the work
    does (Sonnet deleg10 with accounts: 4 jobs in 20 sessions, one saving). The delegate tool stays for when the user asks."""
    return bool(re.search(r"haiku|sonnet", session_model(event.get("transcript_path"))))


def gate(event):
    """(reason to deny this tool call and send it to delegate, note added to context while it runs); None where nothing applies."""
    if event.get("agent_id"):
        return None, None
    sid, tool, inp = event.get("session_id", ""), event.get("tool_name", ""), event.get("tool_input") or {}
    edit = tool in EDITS and not OWN_FILE.search(inp.get("file_path") or inp.get("notebook_path") or "")
    if not active() or small(event):
        # Subagents here run on this account: on deleg10 they cost more than working alone (Haiku +29%, Sonnet +22%, Opus +14%).
        # Opus and Fable keep them, on a cheaper model, so their own limits last.
        if tool == "Agent":
            model = session_model(event.get("transcript_path"))
            if not re.search(r"opus|fable", model):
                return "frugal: do this here; on this model subagents cost more than they save.", None
            if inp.get("model") not in ("sonnet", "haiku"):
                return "frugal: call Agent again with model \"sonnet\" for edits and code, or \"haiku\" for search and reading.", None
        return None, None
    return gate_active(event, sid, tool, inp, edit)


@file_lock()
def gate_active(event, sid, tool, inp, edit):
    s = read_state(sid)
    reason = note = None
    # A denied read is repeated with the whole context re-read, so past the budget a read gets a note, and only one denial at
    # 3x when nothing was delegated, since sessions ignored the note.
    def count_read():
        nonlocal note, reason
        s["reads"] = s.get("reads", 0) + 1
        if s["reads"] == EXPLORE_BUDGET + 1:
            note = (f"frugal: {EXPLORE_BUDGET} reads and searches this prompt already. Hand the rest of this exploration to {TOOL} "
                    "(kind \"search\", pieces in \"tasks\") and work from its summary.")
        if s["reads"] == 3 * EXPLORE_BUDGET + 1 and not s.get("delegated"):
            reason = (f"frugal: {3 * EXPLORE_BUDGET} reads and searches here this prompt and none delegated. Send the rest of this exploration to {TOOL} "
                      "(kind \"search\", pieces in \"tasks\") and work from its summary. If it needs this conversation's context, repeat this call and it goes through.")
    if tool in ("Bash", "PowerShell"):
        cmd = inp.get("command", "")
        if reads_only(cmd):
            count_read()
        else:
            s["shell"] = s.get("shell", 0) + 1
            if s["shell"] == SHELL_BUDGET + 1 and not s.get("delegated"):
                note = (f"frugal: {SHELL_BUDGET} shell commands here this prompt already. Send scripted changes to {TOOL} as kind \"edit\" "
                        "(a test or build run stays here); keep here only what needs this conversation's judgment.")
            if s["shell"] == 2 * SHELL_BUDGET + 1 and not s.get("delegated"):
                reason = (f"frugal: {2 * SHELL_BUDGET} shell commands here this prompt and none delegated. Send scripted changes to {TOOL} as kind \"edit\" "
                          "(a test or build run stays here). If this one needs this conversation's judgment, repeat it and it goes through.")
    elif tool in ("Read", "Grep", "Glob"):
        count_read()
        if tool == "Read" and (p := inp.get("file_path")) and p not in s.setdefault("files", []):
            if (not reason and not s.get("pre_read") and not s.get("edits") and not s.get("delegated") and not OWN_FILE.search(p)
                    and any(not OWN_FILE.search(f) for f in s["files"])):  # read 2 (AI deleg10 opus main -53.9% vs noacc, 20/20)
                note = edit_brief(s, "", event.get("cwd") or work_dir({}))
                s["pre_read"] = True
            s["files"] = [*s["files"], p][-30:]
    elif edit:
        # Once per prompt: the retry counts again and goes through, and a prompt that already delegated is left alone.
        s["edits"] = s.get("edits", 0) + 1
        if s["edits"] == 1 and not s.get("delegated") and len(s.get("files", [])) >= EDIT_BUDGET:
            note = edit_brief(s, inp.get("file_path") or inp.get("notebook_path") or "", event.get("cwd") or work_dir({}))
    elif tool == TOOL:
        s["delegated"] = s.get("delegated", 0) + 1
    elif tool == "Agent" and s.get("delegated") and inp.get("model") in ("sonnet", "haiku"):
        pass  # a delegate was tried this prompt: what it left goes to a cheaper subagent, not to Opus editing here
    elif tool == "Agent" and (tries := s.get("agents", []).count(key := hashlib.sha1(inp.get("prompt", "").encode()).hexdigest()[:12])) < 2:
        # Per brief, like "waived": a session-wide flag let the rest of a parallel batch through after the first was sent back.
        # Sent back twice: one retry used to pass, and nearly every retry was work a delegate could do.
        s["agents"] = [*s.get("agents", []), key][-40:]
        reason = (f"frugal: a subagent here runs on the main account. Give this to {TOOL} instead (one brief per piece in \"tasks\"); "
                  "delegates read files, run bash and fetch the web, and take this session's MCP servers named in \"mcp\" (read-only tools).") if not tries else (
                  f"frugal: still send it to {TOOL}: file reads, bash, web and this session's read-only MCP tools all work there. "
                  "Call Agent a third time only if it needs what a delegate lacks (an MCP tool that writes, or this conversation's context); then it goes through.")
    state(sid).write_text(json.dumps(s), encoding="utf-8")
    return reason, note


def edit_brief(s, path, cwd):
    """The delegate call for the rest of the change, filled in from this prompt's request and reads (2026-11-30: Opus read
    6-9 files, then made every edit itself; a denial at the 4th edit was overridden each time)."""
    def rel(p):
        try:
            return os.path.relpath(p, cwd).replace("\\", "/")
        except ValueError:
            return p
    files = ", ".join(rel(p) for p in s.get("files", []))
    head = (f"frugal: first edit here this prompt. Unless the whole change is this one file, send the rest now" if path else
            f"frugal: a change that edits two or more files, backend-only too, is not read or edited here: send it now")
    return (f"{head} as one {TOOL} call, "
            f"kind \"edit\", level \"heavy\", with this brief filled in: task = \"{s.get('request', '')[:200]} Files read: {files}. "
            + (f"Done here: {rel(path)}. " if path else "") + "Goal and constraints: <what must hold; the delegate reads the code and designs the change>.\"; check = the project's test command or a compile of those files, "
            f"from the project root. Then review its diff. {AFTER_REVIEW} If no account finishes it, give that brief to one Agent call "
            "(subagent_type general-purpose, model sonnet) instead of editing here.")


def heads_up():
    try:
        return json.loads(HEADS_UP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_heads_up(g):
    DIR.mkdir(exist_ok=True)
    HEADS_UP.write_text(json.dumps(g, indent=2), encoding="utf-8")


def heads_up_set(sid, arg):
    words = arg.lower().split()
    if words not in (["on"], ["off"], ["on", "all"], ["off", "all"]):
        return "frugal: /frugal:heads-up takes on, off, on all or off all. Tell the user that in one line."
    off = words[0] == "off"
    with file_lock():
        if words[1:]:
            save_heads_up({**heads_up(), "off": off})
        s = read_state(sid)
        s["heads_up_off"] = off
        state(sid).write_text(json.dumps(s), encoding="utf-8")
    return (f"frugal: heads-up notes are now {'off' if off else 'on'} {'in every session' if words[1:] else 'for this session'}. "
            "Confirm that to the user in one line.")


def transcript(path):
    """The session as plain lines, and the tool calls since the user's last prompt."""
    lines, calls = [], 0
    try:
        f = open(path, encoding="utf-8", errors="replace")
    except (OSError, TypeError):
        return "", 0
    with f:
        for raw in f:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if e.get("isMeta") or e.get("type") not in ("user", "assistant") or not isinstance(e.get("message"), dict):
                continue
            content = e["message"].get("content")
            for b in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
                t = b.get("type") if isinstance(b, dict) else None
                if t == "text":
                    if e["type"] == "user":
                        calls = 0
                    lines.append(f"{'User' if e['type'] == 'user' else 'Claude'}: {b.get('text', '')[:2000]}")
                elif t == "tool_use":
                    calls += 1
                    lines.append(f"Tool {b.get('name')}: {json.dumps(b.get('input'), ensure_ascii=False)[:300]}")
                elif t == "tool_result":
                    c = b.get("content")
                    text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    lines.append(f"Result: {text[:300]}")
    return "\n".join(lines)[-24000:], calls


def hook_stop(event):
    """The note to wake Claude with, or None. Claude Code's own "You should know" never runs in Claude Desktop, so only there."""
    if os.environ.get(DELEGATED) or os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "claude-desktop" or not active():
        return None
    sid, g = event.get("session_id", ""), heads_up()
    s = read_state(sid)
    if s.get("heads_up_off", g.get("off", False)) or s.get("heads_up_shown", 0) >= HEADS_UP_MAX or s.get("heads_up_checks", 0) >= HEADS_UP_CHECKS:
        return None
    text, calls = transcript(event.get("transcript_path"))
    if calls < HEADS_UP_CALLS:
        return None
    with file_lock():
        s = read_state(sid)
        s["heads_up_checks"] = s.get("heads_up_checks", 0) + 1
        state(sid).write_text(json.dumps(s), encoding="utf-8")
    seen = g.get("seen", [])
    ask = HEADS_UP_ASK + ("\n\nAlready shown, do not repeat:" + "".join(f"\n- {n}" for n in seen[-10:]) if seen else "")
    note = brief(f"{ask}\n\nTranscript:\n{text}", "note", None, None, None, event.get("cwd") or os.getcwd()).strip()
    if not note or re.match(r"none\b", note, re.I) or note in seen:
        return None
    with file_lock():
        s = read_state(sid)  # the check took a while; keep what other hooks wrote meanwhile
        s["heads_up_shown"] = s.get("heads_up_shown", 0) + 1
        state(sid).write_text(json.dumps(s), encoding="utf-8")
        save_heads_up({**heads_up(), "seen": [*heads_up().get("seen", []), note][-30:]})
    return note


def account_env(a):
    # OpenCode keeps its login and sessions in its own data folder per account
    if a.get("kind") == "antigravity":  # config in <home>/.gemini/antigravity-cli, the login in a file there instead of Credential Manager
        return {"USERPROFILE": a["home"], "HOME": a["home"], "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"}
    if a.get("home"):
        return {{"codex": "CODEX_HOME", "grok": "GROK_HOME"}[a["kind"]]: a["home"]}
    return {"CLAUDE_CONFIG_DIR": a["config_dir"]} if a.get("config_dir") else {"XDG_DATA_HOME": a["data_dir"]} if a.get("data_dir") else {}


def api_key(a):
    try:
        return (Path(a["data_dir"]) / "key").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError, KeyError):
        return ""


def child_env(a, extra=None):
    # The main account uses the default folder, so its delegate drops the CLAUDE_CONFIG_DIR this session may run with.
    env = {**os.environ, **(extra or {}), **account_env(a)}
    if a.get("kind") == "api":
        names = catalog()[a["provider"]]["env"]
        for n in names:
            env.pop(n, None)  # never use the parent's key
        if key := api_key(a):
            env.update(dict.fromkeys(names, key))  # every name the provider lists: OpenCode reads them in its own order
    if env.get("CLAUDE_CONFIG_DIR") and same(env["CLAUDE_CONFIG_DIR"]) == same(HOME / ".claude"):
        del env["CLAUDE_CONFIG_DIR"]
    return env


def find_email(x):
    if isinstance(x, dict):
        return next((v for k, v in x.items() if "email" in k.lower() and isinstance(v, str)), None) or next(filter(None, map(find_email, x.values())), None)
    return next(filter(None, map(find_email, x)), None) if isinstance(x, list) else None


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def logged_in(a):
    """(signed in, email or None). Grok and OpenCode keep their login in auth.json, which grok logout leaves as {}."""
    if a["kind"] == "antigravity":
        try:
            return (Path(a["home"]) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").stat().st_size > 0, None
        except OSError:
            return False, None
    if a["kind"] == "api":
        return bool(api_key(a)), None
    if a["kind"] in ("grok", "opencode"):
        auth = read_json(Path(a["data_dir"]) / "opencode" / "auth.json" if a["kind"] == "opencode"
                         else Path(a.get("home") or os.environ.get("GROK_HOME") or HOME / ".grok") / "auth.json")
        return bool(auth), find_email(auth)
    cmd = ["codex", "login", "status"] if a["kind"] == "codex" else ["claude", "auth", "status"]
    exe = shutil.which(cmd[0])
    r = run_tree([exe, *cmd[1:]], 60, env=child_env(a)) if exe else None
    if not r:
        return False, None
    try:
        email = find_email(json.loads(r[1]))
    except ValueError:
        email = None
    return r[0] == 0, email


def login_command(a):
    argv = None if a["kind"] == "api" or a["kind"] == "opencode" and (a.get("model", "").endswith(("-free", ":free")) or may_train(a)) else {
        "claude": ["claude", "auth", "login"], "codex": ["codex", "login"], "grok": ["grok", "login"], "opencode": ["opencode", "auth", "login"], "antigravity": ["agy"]}[a["kind"]]
    return {"argv": argv, "env": account_env(a)}


def login(a):
    """Opens a terminal that closes when the login ends, then checks it. Blocks until then, so run it in the background."""
    command = login_command(a)
    env, argv = command["env"], command["argv"]
    cmd = " ".join([f'"{which(argv[0]) or argv[0]}"', *argv[1:]] if argv else [])
    if argv and os.name != "nt":
        # frugal: no terminal is opened outside Windows; run login in-process with the user's tty when one is asked for.
        return f"Run in a terminal: {' '.join(f'{k}={v}' for k, v in env.items())} {cmd}, then: login {a['id']}".strip()
    if a["kind"] == "antigravity":
        # agy has no login command: it signs in, then stays in its TUI. Close it once the token appears; "exit 0" closes Windows Terminal tabs too.
        token = Path(a["home"]) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        before = token.stat().st_mtime if token.is_file() else None
        p = subprocess.Popen(f'cmd /d /c "title frugal login {a["id"]}& {cmd}& exit 0"', env={**os.environ, **env},
                             creationflags=subprocess.CREATE_NEW_CONSOLE)  # no std handles: the window gets its own, never the MCP pipes
        while p.poll() is None:
            time.sleep(1)
            if token.is_file() and token.stat().st_size and token.stat().st_mtime != before:
                time.sleep(2)  # let agy finish writing the token
                subprocess.run(["powershell", "-NoProfile", "-Command", f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={p.pid}' | "
                                "ForEach-Object { taskkill /T /F /PID $_.ProcessId }"], stdin=subprocess.DEVNULL, capture_output=True)
                p.wait()
    elif argv:
        sets = "".join(f'set "{k}={v}" && ' for k, v in env.items())
        subprocess.run(f'start "frugal login {a["id"]}" /wait cmd /c "{sets}{cmd}"', shell=True)
    ok, email = logged_in(a)
    with file_lock():
        data = load()
        for x in data["accounts"]:
            if x["id"] == a["id"]:
                if ok:
                    x.pop("needs_login", None)
                elif a["kind"] != "opencode":  # OpenCode's free models need no login
                    x["needs_login"] = True
        save(data)
        if ok:
            clear_dismissal(a["id"])
    who = f" as {email}" if email else ""
    if ok:
        return f"{a['id']} is signed in{who}; frugal can use it (run /mcp if it is the first account)."
    if a["kind"] == "opencode":
        return f"{a['id']} has no OpenCode login; its free models still work."
    return f"{a['id']} is not signed in; it stays out of the pool. Try again with: login {a['id']}"


PENDING = []  # accounts to sign in once cli() is done: login() waits for the user, so it runs outside the file lock


def read_key(what, key=None):
    if key is None:
        key = sys.stdin.readline().rstrip("\r\n")  # stdin, never argv: a command line is visible to every process
    if not key or not key.isprintable() or any(c.isspace() for c in key):
        raise SystemExit(f"{what} must be non-empty printable text without spaces.")
    return key


def write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def api_flags(rest):
    # add api's --limit <usd> <period> and --paid, in any order, each once: (limit or None, paid), or None when malformed.
    limit, paid = None, False
    while rest:
        if rest[0] == "--paid" and not paid:
            paid, rest = True, rest[1:]
        elif rest[0] == "--limit" and not limit and len(rest) >= 3:
            limit, rest = rest[1:3], rest[3:]
        else:
            return None
    return limit, paid


def cli(args, *, locked=False):
    locked = locked or bool(getattr(HELD, "n", 0))
    band = args == ["notice", "band", "--json"]
    if band or args == ["notice", "list", "--json"]:
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if band and not sid:
            return "[]"
        with file_lock() if band else contextlib.nullcontext():
            path = DIR / "notices.json"
            notices = read_json(path) or {}
            rows, changed = [], False
            for a in load()["accounts"]:
                if not a.get("needs_login") or a.get("kind") not in RULES:
                    continue
                i = a["id"]
                entry = notices.get(i, {})
                scope = notice_scope(entry, sid)
                if band:
                    if scope:
                        continue
                    shown = notices.setdefault(i, {}).setdefault("shown", [])
                    if sid not in shown:
                        shown.append(sid)
                        changed = True
                rows.append({"id": i, "kind": a["kind"], "provider": a.get("provider") or a["kind"], "name": name(i), "dismissed": scope})
            if changed:
                write_json(path, notices)
        return json.dumps(rows)
    data = load()
    if args[:1] in ([], ["list"], ["ranking"], ["status"]):
        record_plans(data["accounts"], locked=locked)
    if args[:1] == ["notice"]:
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
        path = DIR / "notices.json"
        if len(args) >= 3 and args[1] in ("dismiss", "undismiss"):
            i = args[2]
            if not any(a["id"] == i for a in data["accounts"]):
                raise SystemExit(f"No account {i}.")
            flags = args[3:]
            with file_lock():
                if args[1] == "undismiss" and not flags:
                    clear_dismissal(i)
                    return f"Restored login notices for {i}."
                if args[1] == "dismiss" and (flags in ([], ["--all"]) or len(flags) == 2 and flags[0] == "--session"):
                    notices = read_json(path) or {}
                    entry = notices.setdefault(i, {})
                    if flags == ["--all"]:
                        entry["global"] = True
                    else:
                        sid = flags[1] if flags else sid
                        if not re.fullmatch(r"[A-Za-z0-9_-]+", sid or ""):
                            raise SystemExit("No valid session id. Use --session <sid> or --all.")
                        sessions = entry.setdefault("sessions", [])
                        if sid not in sessions:
                            sessions.append(sid)
                    write_json(path, notices)
                    return f"Dismissed login notices for {i} {'in all chats' if flags == ['--all'] else 'in this chat'}."
        raise SystemExit(__doc__)
    if args[:1] == ["list"] or not args:
        plans = read_plans()
        rows = [f"{a['id']}: {KEY_NAMES.get(a.get('provider'), a['kind'])}{f" {a['model']}" if a.get('model') else ''}{' (off)' if not a.get('enabled', True) else ''}, used today {a.get('used', 0) if a.get('day') == today() else 0}"
                + ((f", ${spent(a):.2f} / ${a['spend_limit']:.2f} per {a['spend_period']}" if a.get("spend_limit") is not None
                    else f", ${spent(a):.2f} this month") if a["kind"] == "api" else "")
                + ((", benched for errors" if a.get("bench_reason") == "errors" else ", config file unreadable" if a.get("bench_reason") == "config" else ", at its limit") if a.get("exhausted_until", 0) > time.time() else "")
                + (f", blocked: {training_message(a)}" if blocked(a, data) else "")
                + (f", plan: {plans[a['id']]['label']}" if a.get("provider") in KEY_NAMES and a["id"] in plans
                   else f", {a['plan']} plan" if a.get("plan") in PLAN_TOP else "")
                + (f", logged out (run: login {a['id']})" if a.get("needs_login") else "") if a.get("kind") in RULES
                else f"{a['id']} (unsupported kind {a.get('kind')}: remove it)" for a in data["accounts"]]
        return "\n".join(rows) or "No secondary accounts. Add one with: add claude <id> | add codex <id> | add grok <id> | add antigravity <id> [--paid] | add opencode <id> <provider/model> | add api <id> <provider> <model> [--limit <usd> <period>] [--paid] | add <openrouter|deepseek> <key>"
    if args == ["providers"]:  # Frugal Deck's and the skill's picker for add api: providers OpenCode can reach with a key, models that call tools
        rows = []
        for pid, p in catalog().items():
            found = sorted(((mid, m) for mid, m in (p.get("models") or {}).items() if m.get("tool_call")), key=lambda i: i[1].get("name", i[0]).lower())
            found.sort(key=lambda i: i[1].get("release_date") or "", reverse=True)  # newest first; stable, so ties stay by name and a missing date is last
            models = [{"id": mid, "name": m.get("name", mid), "input": (m.get("cost") or {}).get("input"), "output": (m.get("cost") or {}).get("output")}
                      for mid, m in found]
            if p.get("env") and models:
                rows.append({"id": pid, "name": p.get("name", pid), "env": p["env"][0], "models": models})
        return json.dumps(sorted(rows, key=lambda r: r["name"].lower()))
    if args[0] == "limit" and (len(args) == 4 or args[2:] == ["off"]):
        a = next((a for a in data["accounts"] if a["id"] == args[1] and a["kind"] == "api"), None)
        if not a:
            raise SystemExit(f"No api account {args[1]}.")
        if args[2] == "off":
            a.pop("spend_limit", None)
            a.pop("spend_period", None)
        else:
            a["spend_limit"], a["spend_period"] = spend_limit(args[2], args[3]), args[3]
        save(data)
        return f"{a['id']}: ${a['spend_limit']:.2f} per {a['spend_period']}." if "spend_limit" in a else f"{a['id']}: no spend limit."
    if args[0] == "plan" and len(args) == 3 and args[2] in (*PLAN_TOP, "auto"):
        a = next((a for a in data["accounts"] if a["id"] == args[1]), None)
        if not a:
            raise SystemExit(f"No account {args[1]}.")
        if args[2] == "auto":
            a.pop("plan", None)
        else:
            a["plan"] = args[2]
        save(data)
        TIERS.pop(a["id"], None)
        record_plans([a], locked=locked)
        return f"{a['id']}: {tier(a)} plan" + (" (detected)." if args[2] == "auto" else ".")
    if args == ["ranking"]:  # Frugal Deck's order panel
        stats, mode = job_stats(), "custom" if data.get("order_mode") == "custom" else "recommended"
        return json.dumps([{"id": a["id"], "kind": a["kind"], "tries": t, "ok": k, "rate": round((k + 1) / (t + 2), 2), "mode": mode}
                           for a in ranked(data["accounts"], data) for t, k in [stats.get(a["id"], (0, 0))]])
    if args[0] in ("status", "login-command") and len(args) == 2:
        a = next((a for a in data["accounts"] if a["id"] == args[1]), None)
        if not a:
            raise SystemExit(f"No account {args[1]}.")
        if a.get("kind") not in RULES:
            raise SystemExit(f"{a['id']} has unsupported kind {a.get('kind')}: remove it.")
        if args[0] == "login-command":
            return json.dumps(login_command(a))
        ok = logged_in(a)[0]
        if ok and a.pop("needs_login", None):
            save(data)  # Deck signs in in its own terminal; status puts that account back in the pool.
            clear_dismissal(a["id"])
        return json.dumps({"id": a["id"], "kind": a["kind"], "installed": bool(which("agy" if a["kind"] == "antigravity" else agent(a["kind"]))), "loggedIn": ok})
    key = None
    if args[0] == "add" and len(args) in (2, 3) and args[1] in KEY_NAMES:  # an api account named after its provider
        key = args[2] if len(args) == 3 else None
        args = ["add", "api", args[1], args[1], None]  # no model: the provider's default
    if args[0] == "add" and len(args) >= 3 and args[1] in RULES and (len(args) == {"opencode": 4}.get(args[1], 3) or args[1] == "antigravity" and args[3:] == ["--paid"]
                                                                     or args[1] == "api" and len(args) >= 5 and api_flags(args[5:])):
        kind, aid = args[1], args[2]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", aid):
            raise SystemExit("Account id must contain only letters, numbers, underscores or hyphens.")
        existing = next((a for a in data["accounts"] if a["id"] == aid), None)
        if existing and not (kind == existing["kind"] == "api"):  # re-adding a key replaces it
            raise SystemExit(f"{aid} is already set up.")
        if not which("agy" if kind == "antigravity" else agent(kind)):
            npm = shutil.which("npm")
            if not npm and kind != "antigravity":
                raise SystemExit("Install Node.js (https://nodejs.org) first, then try again.")
            print(f"Installing {PACKAGES[agent(kind)]}...", flush=True)
            r = subprocess.run(AGY_INSTALL if kind == "antigravity" else [npm, "install", "-g", PACKAGES[agent(kind)]], stdin=subprocess.DEVNULL)
            if r.returncode:
                raise SystemExit(r.returncode)
            data = load()
            existing = next((a for a in data["accounts"] if a["id"] == aid), None)
            if existing and not (kind == existing["kind"] == "api"):
                raise SystemExit(f"{aid} is already set up.")
        a = {"id": aid, "kind": kind, "enabled": True, "used": 0, "day": ""}
        if kind == "claude":
            a["config_dir"] = str(HOME / f".claude-{aid}")
        elif kind in ("codex", "grok"):
            if any(x["kind"] == kind for x in data["accounts"]):
                a["home"] = str(DIR / f"{kind}-{aid}")
                Path(a["home"]).mkdir(parents=True, exist_ok=True)
            if kind == "codex":
                a["models"] = codex_models(a)
        elif kind == "antigravity":
            a["home"], a["paid"] = str(DIR / f"antigravity-{aid}"), "--paid" in args[3:]
            Path(a["home"]).mkdir(parents=True, exist_ok=True)
        elif kind == "api":
            key, (provider, model), (limit, paid) = read_key("API key", key), args[3:5], api_flags(args[5:])
            p = catalog().get(provider)
            if not p or not p.get("env"):
                raise SystemExit(f"Unknown provider {provider}; list them with: providers")
            if model is None:
                found = [(m.get("release_date") or "", mid) for mid, m in (p.get("models") or {}).items() if m.get("tool_call") and re.fullmatch(KEY_MODELS[provider], mid)]
                if not found:
                    raise SystemExit(f"No default model for {provider}; use: add api <id> {provider} <model>")
                model = max(found)[1]
            if not ((p.get("models") or {}).get(model) or {}).get("tool_call"):
                raise SystemExit(f"{provider} has no model {model} that can call tools; list them with: providers")
            if paid and provider != "google":
                raise SystemExit("--paid applies only to provider google: Google trains on free-tier API traffic, and a key with billing on is the paid tier.")
            a.update(provider=provider, model=f"{provider}/{model}", data_dir=str(DIR / f"api-{aid}"))
            if provider == "google":
                a["paid"] = paid
            if limit:
                a["spend_limit"], a["spend_period"] = spend_limit(*limit), limit[1]
            if existing and existing.get("spend"):
                a["spend"] = existing["spend"]  # a new key or limit keeps what the period already spent
            write_private(Path(a["data_dir"]) / "key", key + "\n")
        elif kind == "opencode":
            a["model"], a["data_dir"] = args[3], str(DIR / f"opencode-{aid}")
        if kind not in ("opencode", "api"):
            a["needs_login"] = True  # out of the pool until login() confirms it
        data["accounts"] = [x for x in data["accounts"] if x["id"] != aid] + [a]
        save(data)
        if a.get("provider") == "google" and a["paid"]:
            record_plan(aid, "paid", "flag", locked=locked)  # re-adding with --paid clears a prior google-429 detection
        PENDING.append(a)
        return f"Added {aid}." + (f" Blocked: {training_message(a)}." if blocked(a, data) else "")
    if args[0] == "opencode-training" and args[1:] in (["on"], ["off"]):  # the old command
        args = ["training", "all" if args[1] == "on" else "off"]
    if args[0] == "training":
        candidates = {a["id"]: a for a in data["accounts"] if a.get("kind") in RULES and may_train(a)}
        if len(args) == 1:
            return json.dumps({"mode": data.get("training", "off"), "allowed": data.get("training_allowed", []),
                               "candidates": [{"id": a["id"], "kind": a["kind"], "model": a.get("model"), "reason": train_reason(a)} for a in candidates.values()]})
        if args[1:] in (["off"], ["all"]) or args[1] == "some" and len(args) > 2:
            if (unknown := [i for i in args[2:] if i not in candidates]):
                raise SystemExit(f"{', '.join(unknown)}: no account that may train has that id; list them with: training")
            data["training"], ids = args[1], list(dict.fromkeys(args[2:]))
            data.pop("training_allowed", None)
            if ids:
                data["training_allowed"] = ids
            save(data)
            return {"off": "Accounts that may train on your data are blocked.", "all": "Accounts that may train on your data are allowed.",
                    "some": f"Allowed to train: {', '.join(ids)}; other accounts that may train stay blocked."}[args[1]]
    if args[0] == "remove" and len(args) == 2:
        data["accounts"] = [a for a in data["accounts"] if a["id"] != args[1]]
        save(data)
        record_plan(args[1], locked=locked)
        return f"Removed {args[1]}."
    if args[0] == "login" and len(args) == 2:
        a = next((a for a in data["accounts"] if a["id"] == args[1]), None)
        if not a:
            raise SystemExit(f"No account {args[1]}.")
        if a.get("kind") not in RULES:
            raise SystemExit(f"{a['id']} has unsupported kind {a.get('kind')}: remove it.")
        PENDING.append(a)
        return f"Signing in {a['id']}."
    raise SystemExit(__doc__)


def selftest():
    perf.selftest()
    globals()["PLAN_HOME"] = Path(tempfile.gettempdir()) / "frugal-selftest-no-home"  # no login to read: tier() is paid unless a test sets a plan
    TIERS.clear()
    with tempfile.TemporaryDirectory() as td:
        def login(kind, sub, aid):
            d = Path(td) / aid
            d.mkdir()
            if kind == "claude":
                (d / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"subscriptionType": sub} if sub else {}}), encoding="utf-8")
                return {"id": aid, "kind": "claude", "config_dir": str(d)}
            enc = lambda o: base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")
            (d / "auth.json").write_text(json.dumps({"tokens": {"id_token": f"{enc({'alg': 'none'})}.{enc({'https://api.openai.com/auth': {'chatgpt_plan_type': sub}})}."}}), encoding="utf-8")
            return {"id": aid, "kind": "codex", "home": str(d)}
        cl = {s: login("claude", s, "cl-" + s) for s in ("pro", "max", "team", "free")}
        cx = {s: login("codex", s, "cx-" + s) for s in ("free", "plus", "pro")}
        nocred = {"id": "cl-none", "kind": "claude", "config_dir": str(Path(td) / "missing")}
        assert [tier(cl[s]) for s in ("pro", "max", "team", "free")] == ["basic", "paid", "paid", "free"]
        assert tier(login("claude", None, "cl-nosub")) == "free" and tier(nocred) == "paid"
        assert [tier(cx[s]) for s in ("free", "plus", "pro")] == ["free", "basic", "paid"] and tier({"id": "cx-none", "kind": "codex", "home": td}) == "paid"
        assert tier({"id": "o", "kind": "opencode", "model": "opencode/glm-5.3-flash-free"}) == "free" and tier({"id": "o2", "kind": "opencode", "model": "anthropic/x"}) == "paid"
        assert tier({"id": "g", "kind": "grok", "home": td}) == "paid" and tier({"id": "g2", "kind": "grok", "plan": "free"}) == "free" and tier({**cl["max"], "plan": "free"}) == "free"
        def grok(aid, tier_v, display):
            d = Path(td) / aid
            d.mkdir()
            (d / "settings_cache.json").write_text(json.dumps({"payload": json.dumps({"settings": {"subscription_tier": tier_v, "subscription_tier_display": display}})}), encoding="utf-8")
            return {"id": aid, "kind": "grok", "home": str(d)}
        assert [tier(grok(i, t, d)) for i, t, d in (("gk-free", None, "Free"), ("gk-super", None, "SuperGrok"), ("gk-heavy", "SuperGrokHeavy", "SuperGrok Heavy"))] == ["free", "basic", "paid"]
        up = cl["pro"]
        assert tier(up) == "basic"
        cred = Path(up["config_dir"]) / ".credentials.json"
        cred.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "max"}}), encoding="utf-8")
        os.utime(cred, ns=(cred.stat().st_atime_ns, cred.stat().st_mtime_ns + 10**9))
        assert tier(up) == "paid"
        cred.write_text(json.dumps({"claudeAiOauth": {"subscriptionType": "pro"}}), encoding="utf-8")
        os.utime(cred, ns=(cred.stat().st_atime_ns, cred.stat().st_mtime_ns + 2 * 10**9))
        assert tier(up) == "basic"
        assert tier({"id": "ag", "kind": "antigravity"}) == "free" and tier({"id": "ag", "kind": "antigravity", "paid": True}) == "paid"
        record_plans([cl["pro"], cx["plus"], {"id": "gk-heavy", "kind": "grok", "home": str(Path(td) / "gk-heavy")}, {"id": "g2", "kind": "grok", "plan": "free"},
                      {"id": "o", "kind": "opencode", "model": "opencode/glm-5.3-flash-free"}, {"id": "ag", "kind": "antigravity", "paid": True}])
        plans = read_plans()
        assert {aid: (plans[aid]["tier"], plans[aid]["source"]) for aid in ("cl-pro", "cx-plus", "gk-heavy", "g2", "o", "ag")} == {
            "cl-pro": ("basic", "login"), "cx-plus": ("basic", "login"), "gk-heavy": ("paid", "login"),
            "g2": ("free", "flag"), "o": ("free", "model"), "ag": ("paid", "flag")}
        mtime = (DIR / "plans.json").stat().st_mtime_ns
        record_plans([up])
        assert read_plans() == plans and (DIR / "plans.json").stat().st_mtime_ns == mtime

        def no_write(*args, **kwargs):
            raise AssertionError("tier() must not write plans.json")
        saved_writers = {n: globals()[n] for n in ("record_plan", "write_json")}
        globals().update(dict.fromkeys(saved_writers, no_write))
        try:
            for a in (up, cx["free"], {"id": "n", "kind": "antigravity"}, {"id": "n", "kind": "opencode"}, {"id": "n", "kind": "grok", "plan": "free"},
                      *({"id": "n", "kind": "api", "provider": p} for p in ("google", "prov", *KEY_PLANS))):
                assert tier(a) in PLAN_TOP
        finally:
            globals().update(saved_writers)
        pro, plus, free_c = cl["pro"], cx["plus"], cl["free"]
        ids = lambda accs, lv: [a["id"] for a in order(accs, {}, lv)]
        assert ids([free_c, pro, cl["max"]], "standard") == ["cl-free", "cl-pro", "cl-max"]
        assert set(ids([free_c, pro, cl["max"]], "heavy")) == {"cl-pro", "cl-max"} and ids([free_c, pro, cl["max"]], "max") == ["cl-max"]
        assert choose(pro, "edit", "max") == ("sonnet", "high") and choose(cl["max"], "edit", "max") == ("opus", "max") and choose(free_c, "edit", "heavy") == ("sonnet", "medium")
        saved_cm = globals()["codex_models"]
        globals()["codex_models"] = lambda a=None: ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6-luna"]
        try:
            assert choose(plus, "edit", "max") == ("gpt-6.2-sol", "high") and choose(cx["pro"], "edit", "max") == ("gpt-6.2-astra", "xhigh")
        finally:
            globals()["codex_models"] = saved_cm
        data0 = {"accounts": [free_c, pro, cl["max"], {"id": "oc", "kind": "opencode", "model": "p/m"}]}
        assert why_none(data0, {}, "max") == "cl-free free plan is too light for max work; cl-pro basic plan is too light for max work; oc too light for heavy work"
        assert why_none(data0, {}, "heavy") == "cl-free free plan is too light for heavy work; oc too light for heavy work"
    os.environ[ONLY] = "b"
    assert [a["id"] for a in ready([{"id": "a", "kind": "claude"}, {"id": "b", "kind": "claude"}])] == ["b"]
    os.environ.pop(ONLY)
    claude = {"id": "c", "kind": "claude"}
    codex = {"id": "x", "kind": "codex", "models": ["gpt-6-luna", "gpt-6.1-sol"]}
    assert choose(claude, "search") == ("sonnet", "medium")
    assert choose(claude, "edit", "heavy") == ("sonnet", "high")
    assert choose(claude, "search", effort="minimal") == ("sonnet", "low")
    saved_codex_models = globals()["codex_models"]
    try:
        globals()["codex_models"] = lambda a=None: ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6-luna"]
        assert choose(codex, "search", "light") == ("gpt-6-luna", "low")
        assert choose(codex, "edit", "standard") == ("gpt-6.2-sol", "medium")
        assert choose(codex, "edit", "max") == ("gpt-6.2-astra", "xhigh")
        globals()["codex_models"] = lambda a=None: ["gpt-6.1-sol", "gpt-6.2-sol"]
        assert choose(codex, "edit", "standard") == ("gpt-6.2-sol", "medium")
        globals()["codex_models"] = lambda a=None: []
        assert choose({"id": "x", "kind": "codex", "models": []}, "edit", "standard") == (None, "medium")
    finally:
        globals()["codex_models"] = saved_codex_models
    now = time.time()
    pool = [{"id": "a", "kind": "claude", "used": 5, "day": today()}, {"id": "b", "kind": "claude", "used": 1, "day": today()}, {"id": "off", "kind": "claude", "enabled": False},
            {"id": "lim", "kind": "claude", "exhausted_until": now + 60}, {"id": "old", "kind": "claude", "used": 9, "day": "2000-01-01"}]
    assert [a["id"] for a in order(pool, {})] == ["old", "b", "a"]
    assert [a["id"] for a in ready([{"id": "out", "kind": "codex", "needs_login": True}, {"id": "in", "kind": "codex"}, {"id": "nokind"}])] == ["in"]
    saved = {k: os.environ.pop(k, None) for k in ("CLAUDE_CONFIG_DIR", ROLES)}
    mine = [{"id": "me", "kind": "claude", "config_dir": str(HOME / ".claude-me") + os.sep}, {"id": "x", "kind": "claude", "config_dir": str(HOME / ".claude-x")}, {"id": "cx", "kind": "codex"}]
    os.environ["CLAUDE_CONFIG_DIR"] = str(HOME / ".claude-me")
    assert "CLAUDE_CONFIG_DIR" not in child_env({"config_dir": str(HOME / ".claude")}) and child_env({"config_dir": str(HOME / ".claude-x")})["CLAUDE_CONFIG_DIR"] == str(HOME / ".claude-x")
    assert [a["id"] for a in ready(mine)] == ["x", "cx"]
    os.environ[ROLES] = "off"
    assert len(ready(mine)) == 3
    del os.environ["CLAUDE_CONFIG_DIR"], os.environ[ROLES]
    assert [a["id"] for a in ready([{"id": "main", "kind": "claude", "config_dir": str(HOME / ".claude")}, {"id": "cx", "kind": "codex"}])] == ["cx"]
    os.environ.update({k: v for k, v in saved.items() if v is not None})
    assert AUTH.search("API Error: 401 OAuth token has expired") and AUTH.search("Please run /login") and not AUTH.search("ok")
    msg = "You've hit your 5-hour limit · resets 11:30am (America/Lima)"
    assert LIMIT.search(msg)
    base = datetime.datetime(2026, 11, 24, 9, 0).timestamp()
    assert limit_until(msg, base) == datetime.datetime(2026, 11, 24, 11, 30).timestamp()
    assert limit_until(msg, datetime.datetime(2026, 11, 24, 12, 0).timestamp()) == datetime.datetime(2026, 11, 25, 11, 30).timestamp()
    assert limit_until("resets 12pm", base) == datetime.datetime(2026, 11, 24, 12, 0).timestamp() and limit_until("quota", base) == base + HOUR
    assert [a["id"] for a in order(pool, {"old": 1})] == ["b", "a", "old"]
    mixed = [{"id": "o", "kind": "opencode"}, {"id": "g", "kind": "grok"}, {"id": "x", "kind": "codex"}, {"id": "c", "kind": "claude", "used": 9, "day": today()}]
    assert [a["id"] for a in order(mixed, {"c": 1}, "heavy")] == ["x", "g", "c"] and order(mixed, {}, "standard")[0]["id"] == "x"
    assert [a["id"] for a in order(mixed, {"x": 1}, "heavy")] == ["g", "c", "x"]
    mixed[2]["slow_day"] = today()
    assert [a["id"] for a in order(mixed, {}, "heavy")] == ["g", "c", "x"] and order(mixed, {}, "standard")[0]["id"] == "o"
    assert [a["id"] for a in order([{"id": "ap", "kind": "api"}, {"id": "ag", "kind": "antigravity", "paid": True, "home": "/h"}, {"id": "c", "kind": "claude"}], {}, "heavy")] == ["c", "ag"]
    assert [a["id"] for a in order([{"id": "zz", "kind": "teleport"}, {"id": "c", "kind": "claude"}], {})] == ["c"]  # an unknown kind never enters the pool
    mixed = [{"id": "g", "kind": "grok", "used": 0, "day": today()}, {"id": "x", "kind": "codex", "used": 5, "day": today()}]
    assert order(mixed, {}, level="standard")[0]["id"] == "x" and order(mixed, {}, level="heavy")[0]["id"] == "g"
    saved_jobs = JOBS
    try:
        globals()["JOBS"] = DIR / "rank-jobs.jsonl"
        old = now - 40 * 86400
        rows = [{"id": "1", "status": "running", "account": "g", "start": now}, {"id": "1", "status": "done", "account": "g", "start": now},
                {"id": "2", "status": "done", "account": "g", "failures": [{"account": "x"}], "start": now},
                {"id": "3", "status": "failed", "account": "c", "failures": [{"account": "c"}], "start": now},
                {"id": "4", "status": "failed", "account": "x", "failures": [], "start": now},
                {"id": "5", "status": "cancelled", "account": "o", "start": now}, {"id": "6", "status": "done", "account": "c", "start": old},
                {"id": "7", "status": "running", "account": "c", "start": now}]
        JOBS.write_text("\n".join(map(json.dumps, rows[:2])) + "\n" + "\0" * 8 + "\n".join(map(json.dumps, rows[2:])) + "\nnot json\n", encoding="utf-8")
        assert job_stats() == {"g": (2, 2), "x": (2, 0), "c": (1, 0)} and job_stats() is job_stats()
        accts = [{"id": "x", "kind": "codex"}, {"id": "g", "kind": "grok"}, {"id": "c", "kind": "claude"}, {"id": "o", "kind": "opencode"}, {"id": "x2", "kind": "codex"}]
        assert [a["id"] for a in ranked(accts, {})] == ["g", "x2", "o", "c", "x"]
        assert [a["id"] for a in ranked(accts, {"order_mode": "custom", "order": ["c", "gone", "x"]})] == ["c", "x", "g", "x2", "o"]
        assert [a["id"] for a in ranked(accts, {"order": ["c"]})] == ["g", "x2", "o", "c", "x"]
        pair, picks = [{"id": "p", "kind": "codex", "used": 0, "day": today()}, {"id": "q", "kind": "claude", "used": 0, "day": today()}], []
        for _ in range(10):
            a = order(pair, {"p": 1, "q": 1})[0]
            a["used"] += 1
            picks.append(a["id"])
        assert picks.count("p") == 6 and picks.count("q") == 4, picks
        rows = [{"id": f"e{i}", "status": "failed" if i < 6 else "done", "account": "o", "kind": "edit", "start": now} for i in range(10)]
        rows += [{"id": f"s{i}", "status": "done", "account": "o", "kind": "search", "start": now} for i in range(10)]
        rows += [{"id": "c1", "status": "done", "account": "c", "kind": "edit", "start": now}]
        JOBS.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        assert job_stats("edit") == {"o": (10, 4), "c": (1, 1)} and job_stats("run") == {}
        oc = [{"id": "o", "kind": "opencode"}, {"id": "c", "kind": "claude"}]
        assert [a["id"] for a in order(oc, {}, "standard", None, "edit")] == ["c"] and order(oc[:1], {}, "standard", None, "edit")[0]["id"] == "o"
        assert [a["id"] for a in ranked(oc, {}, "search")] == ["o", "c"] and [a["id"] for a in order(oc, {}, "standard", None, "search")] == ["o", "c"]
        with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE) as p:
            legacy = {"id": "legacy", "status": "running", "account": "x", "start": now}
            row = {**legacy, "id": "gone", "pid": p.pid}
            JOBS.write_text("", encoding="utf-8")
            log_job({**row, "id": "owned"})
            with JOBS.open("a", encoding="utf-8") as f:
                f.write("\n".join(map(json.dumps, [{**row, "id": "live", "pid": os.getpid()}, legacy, row])))
            assert perf.pid_alive(p.pid) and job_stats() == {}
            p.communicate(timeout=10)
        assert job_stats() == {} and job_stats() == {}
        entries = [json.loads(line) for line in JOBS.read_text(encoding="utf-8").splitlines()]
        assert [(j["id"], j["status"]) for j in entries] == [("owned", "running"), ("live", "running"), ("legacy", "running"), ("gone", "running"), ("gone", "lost")]
        assert entries[-1]["cause"] == "frugal" and entries[-1]["end"] >= now, entries[-1]
    finally:
        globals()["JOBS"] = saved_jobs
    assert "--effort" in argv_for(claude, "search", "haiku", "low") and "Bash Read Grep Glob" in argv_for(claude, "search", "haiku", "low")
    assert argv_for(codex, "run", None, "low")[-3:] == ["-s", "workspace-write", "-"]
    assert argv_for(claude, "note", "sonnet", "medium")[-3:] == ["--tools", "", "--strict-mcp-config"]
    grok = {"id": "g", "kind": "grok"}
    assert choose(grok, "edit", "heavy") == (None, "high")
    assert "--always-approve" in argv_for(grok, "edit", None, "high") and "--tools" not in argv_for(grok, "edit", None, "high")
    assert "--model" not in argv_for(grok, "edit", None, "high")
    assert argv_for(grok, "search", None, "low")[-2:] == ["--tools", "read_file,grep,list_dir,run_terminal_cmd"]
    assert argv_for(grok, "search", None, "low", (), "a.md", (), ["mcp__py__send_x"])[-4:] == ["--agent", "a.md", "--deny", "MCPTool(py__send_x)"]
    assert AUTH.search("Error: Not signed in. To authenticate")
    oc = {"id": "o", "kind": "opencode", "model": "opencode/glm-5.3-flash-free", "data_dir": "/d"}
    assert choose({**oc, "plan": "paid"}, "search", "max") == ("opencode/glm-5.3-flash-free", "high") and choose(oc, "search", "max") == ("opencode/glm-5.3-flash-free", "low") and too_light(oc, "standard") and not too_light({**oc, "plan": "paid"}, "standard") and account_env(oc) == {"XDG_DATA_HOME": "/d"}
    assert argv_for(oc, "search", *choose(oc, "search"))[-6:] == ["low", "--agent", "plan", "--auto", "--format", "json"] and "build" in argv_for(oc, "edit", "m", "low")
    pickle = {"kind": "opencode", "model": "opencode/big-pickle"}
    assert blocked(pickle, {}) and not blocked(pickle, {"training": "all"}) and not blocked(oc, {}) and not may_train(oc)
    goog, ag0 = {"id": "gf", "kind": "api", "provider": "google", "model": "google/f"}, {"id": "ag0", "kind": "antigravity"}
    assert may_train(goog) and may_train(ag0) and not may_train({**goog, "paid": True}) and not may_train({**ag0, "paid": True})
    assert not may_train({"id": "p", "kind": "api", "provider": "prov"}) and not blocked({**goog, "paid": True}, {})
    some = {"training": "some", "training_allowed": ["gf"]}
    for mode, gf, ag in (({}, True, True), ({"training": "off"}, True, True), ({"training": "all"}, False, False), (some, False, True), ({"training": "some"}, True, True)):
        assert (blocked(goog, mode), blocked(ag0, mode)) == (gf, ag), mode
    assert "training some gf" in training_message(goog) and "--paid" in training_message(goog) and "Frugal Deck Settings" in training_message(ag0)
    assert not blocked({"kind": "opencode", "model": "openrouter/nvidia/nemotron-x"}, {})
    assert not blocked({"kind": "api", "model": "opencode/big-pickle"}, {})  # a paid key is not Zen's free tier
    d = datetime.date
    assert [period_start(p, d(2026, 11, 26)) for p in PERIODS] == ["2026-11-26", "2026-11-23", "2026-11-01", "2026-10-01", "2026-01-01"]
    assert [period_start("week", d(2026, 11, n)) for n in (23, 29, 30)] == ["2026-11-23", "2026-11-23", "2026-11-30"]
    assert period_start("week", d(2027, 1, 1)) == "2026-12-28" and period_start("day") == today() and period_start("month") == today()[:8] + "01"
    assert [period_start("quarter", d(2026, m, n)) for m, n in ((1, 1), (3, 31), (4, 1), (6, 30), (7, 1), (9, 30), (10, 1), (12, 31))] == [
        "2026-01-01", "2026-01-01", "2026-04-01", "2026-04-01", "2026-07-01", "2026-07-01", "2026-10-01", "2026-10-01"]
    ap = {"id": "ap", "kind": "api", "spend_limit": 1.0, "spend_period": "week"}
    add_spend(ap, 0.5, d(2026, 11, 23))
    add_spend(ap, 0.25, d(2026, 11, 29))
    assert ap["spend"] == {"since": "2026-11-23", "usd": 0.75} and spent(ap, d(2026, 11, 30)) == 0
    add_spend(ap, 0.125, d(2026, 11, 30))
    assert ap["spend"] == {"since": "2026-11-30", "usd": 0.125}  # a new week starts from 0
    ap["spend"] = {"since": period_start("week"), "usd": 1.0}
    assert ready([ap]) == [] and over_limit(ap)
    assert ready([{**ap, "spend": {"since": period_start("week"), "usd": 0.99}}]) and ready([{**ap, "spend": {"since": "2000-01-03", "usd": 9}}])
    assert ready([{"id": "ap", "kind": "api", "spend": {"since": period_start("month"), "usd": 99}}])  # no limit, no cap
    assert ready([{"id": "oc", "kind": "opencode", "spend_limit": 0, "spend": {"since": period_start("month"), "usd": 1}}])
    paid = [{"id": "ap", "kind": "api"}, {"id": "x", "kind": "codex", "used": 3, "day": today()}]
    assert [a["id"] for a in order(paid, {}, "standard")] == ["x", "ap"] and [a["id"] for a in order(paid, {}, "standard", {"order_mode": "custom", "order": ["ap"]})] == ["ap", "x"]
    assert argv_for(codex, "edit", None, "low", ["serviceminder"])[-5:-3] == ["-c", "mcp_servers.serviceminder.enabled=false"]
    # New providers and Deck commands stay isolated from the machine's accounts and keys.
    import io
    from unittest.mock import patch
    g = globals()
    keys = (ONLY, "GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY", "FRUGALTEST_PROV_KEY", "FRUGALTEST_PROV_ALT")
    real = {k: g[k] for k in ("DIR", "FILE", "PENDING", "AGY_MODELS", "run_tree", "catalog", "CATALOG_DOWN")}
    saved_which, saved_run, saved_stdin, saved_urlopen = shutil.which, subprocess.run, sys.stdin, urllib.request.urlopen
    saved_keys = {k: os.environ.get(k) for k in keys}
    try:
        with tempfile.TemporaryDirectory() as folder:
            g.update(DIR=Path(folder), FILE=Path(folder) / "accounts.json", PENDING=[], AGY_MODELS={})
            shutil.which = lambda name: name + ".cmd"
            calls = []
            quiet = lambda argv, timeout, **kw: (0, "", "")  # no CLI runs for real
            g["run_tree"] = quiet
            accounts = [{"id": f"out-{kind}", "kind": kind, "needs_login": True} for kind in RULES]
            api = next(a for a in accounts if a["kind"] == "api")
            api.update(provider="test-provider", data_dir=str(DIR))
            save({"accounts": [*accounts, {"id": "notice-ready", "kind": "claude"}]})
            ev = {"session_id": "notice-chat", "prompt": "hello"}
            cli(["notice", "dismiss", "out-codex", "--session", ev["session_id"]])
            cli(["notice", "dismiss", "out-grok", "--all"])
            rows = {row["id"]: row for row in json.loads(cli(["notice", "list", "--json"]))}
            assert set(rows) == {a["id"] for a in accounts}
            assert rows["out-grok"]["dismissed"] == "global" and rows["out-api"]["provider"] == "test-provider"
            new = json.loads(hook_prompt(ev))
            assert "needs login:" not in new["hookSpecificOutput"]["additionalContext"]
            assert new["systemMessage"].splitlines() == [
                f"frugal: secondary account {name(i)} needs login: /frugal:accounts login {i}. Hide: /frugal:accounts dismiss {i}"
                for i in rows if i not in ("out-codex", "out-grok")]
            assert "systemMessage" not in json.loads(hook_prompt(ev) or "{}")
            with patch.dict(os.environ, {BAND: "1"}):
                assert "systemMessage" not in json.loads(hook_prompt({**ev, "session_id": "band-active"}))
            with patch.dict(os.environ, {DECK: "1"}):
                assert "systemMessage" not in json.loads(hook_prompt({**ev, "session_id": "deck-chat"}))
            assert "login out-codex." in json.loads(hook_prompt({**ev, "session_id": "another-chat"}))["systemMessage"]
            cli(["notice", "undismiss", "out-grok"])
            assert "login out-grok." in json.loads(hook_prompt(ev))["systemMessage"]
            cli(["notice", "dismiss", "out-api", "--all"])
            (DIR / "key").write_text("test-key\n", encoding="utf-8")
            assert "is signed in" in g["login"](api)
            assert read_json(DIR / "notices.json")["out-api"] == {"shown": ["notice-chat", "another-chat"]}
            assert "out-api" not in cli(["notice", "list", "--json"])
            (DIR / "key").unlink()
            (DIR / "notices.json").unlink()
            band_ev = {**ev, "session_id": "band-chat"}
            cli(["notice", "dismiss", "out-codex", "--session", band_ev["session_id"]])
            cli(["notice", "dismiss", "out-grok", "--all"])
            with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": band_ev["session_id"]}):
                expected = [row for row in json.loads(cli(["notice", "list", "--json"])) if not row["dismissed"]]
                assert expected and json.loads(cli(["notice", "band", "--json"])) == expected
                assert json.loads(cli(["notice", "band", "--json"])) == expected
            notices = read_json(DIR / "notices.json")
            assert {i: entry["shown"] for i, entry in notices.items() if "shown" in entry} == {
                row["id"]: [band_ev["session_id"]] for row in expected
            }
            assert "systemMessage" not in json.loads(hook_prompt(band_ev) or "{}")
            (DIR / "notices.json").unlink()
            FILE.unlink()
            assert AUTH.search("This client is no longer supported for Gemini Code Assist for individuals") and AUTH.search("IneligibleTier")
            for bad in (["add", "gemini", "gx"], ["add", "antigravity", "ax", "--google"], ["add", "antigravity", "ax", "--paid", "x"]):  # gemini: legacy kind, gone
                try:
                    cli(bad)
                    raise AssertionError("Bad add arguments accepted")
                except SystemExit as e:
                    assert str(e) == __doc__
            cli(["add", "antigravity", "ag"])
            ag, home = load()["accounts"][-1], str(DIR / "antigravity-ag")
            assert ag["home"] == home and ag["needs_login"] and not ag["paid"] and Path(home).is_dir()
            env = {"USERPROFILE": home, "HOME": home, "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"}
            assert json.loads(cli(["login-command", "ag"])) == {"argv": ["agy"], "env": env} and child_env(ag)["USERPROFILE"] == home
            token = Path(home) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            assert logged_in(ag) == (False, None)
            token.parent.mkdir(parents=True)
            token.write_text("", encoding="utf-8")
            assert logged_in(ag) == (False, None)
            token.write_text("t", encoding="utf-8")
            assert json.loads(cli(["status", "ag"])) == {"id": "ag", "kind": "antigravity", "installed": True, "loggedIn": True}
            assert blocked(ag, {}) and not blocked(ag, {"training": "all"}) and "Antigravity" in training_message(ag)
            cli(["add", "antigravity", "agp", "--paid"])
            assert not blocked(load()["accounts"][-1], {})
            cli(["remove", "agp"])
            agy_list = ("gemini-4-hydrogen-low\tH\ngemini-4-hydrogen-medium\tH\ngemini-4-hydrogen-high\tH\ngemini-4-hydrogen-xhigh\tH\n"
                        "gemini-3.8-flash-low\tF\ngemini-3.8-flash-medium\tF\ngemini-3.8-flash-high\tF\ngemini-3.5-flash-low\tF\n"
                        "gemini-3.5-pro-high\tP\nclaude-sonnet-4-6\tS\nclaude-opus-4-6-thinking\tO\ngpt-oss-120b-medium\tG\n")
            g["run_tree"] = lambda argv, timeout, **kw: calls.append((argv, kw["env"]["HOME"])) or (0, agy_list, "Fetching available models...")
            agp = {**ag, "paid": True}
            assert [choose(agp, "edit", lv) for lv in LEVELS] == [("gemini-3.8-flash-low", None), ("gemini-3.8-flash-medium", None),
                                                                 ("gemini-4-hydrogen-high", None), ("gemini-4-hydrogen-xhigh", None)]
            assert calls == [(["agy.cmd", "models"], home)]  # cached once per process
            assert [choose(ag, "edit", lv)[0] for lv in LEVELS] == ["gemini-3.8-flash-low", "gemini-3.8-flash-medium", "gemini-3.8-flash-medium", "gemini-3.8-flash-medium"]  # free: clamped to standard
            g["AGY_MODELS"] = {"ag": ["gemini-4-hydrogen-high", "gemini-3.8-flash-low"]}
            assert choose(agp, "edit", "max") == ("gemini-4-hydrogen-high", None)
            g["AGY_MODELS"] = {"ag": ["gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-high", "gemini-4-hydrogen-low", "gemini-4-hydrogen-medium"]}
            assert [choose(ag, "edit", lv)[0] for lv in LEVELS] == ["gemini-4-hydrogen-low"] + ["gemini-4-hydrogen-medium"] * 3
            fa, pa = {"id": "fa", "kind": "antigravity", "home": "/h"}, {"id": "pa", "kind": "antigravity", "paid": True, "home": "/h"}
            assert "fa" not in [x["id"] for x in order([fa, pa], {}, "heavy")] and "fa" in [x["id"] for x in order([fa, pa], {}, "light")]
            assert "pa" in [x["id"] for x in order([fa, pa], {}, "heavy")]
            g["AGY_MODELS"] = {"ag": []}
            assert choose(ag, "search", "light") == (None, None)
            g["run_tree"] = quiet
            assert argv_for(ag, "search", "m", None) == ["agy", "-p", AGY_BRIEF, "--output-format", "json", "--model", "m", "--mode", "plan", "--dangerously-skip-permissions"]
            assert argv_for(ag, "edit", None, None) == ["agy", "-p", AGY_BRIEF, "--output-format", "json", "--dangerously-skip-permissions"]
            seen, g = [], globals()
            old = g["which"], g["run_tree"]
            g["which"], g["run_tree"] = (lambda n: n), (lambda argv, t, **kw: seen.append((argv, kw["input"])) or (0, "", ""))
            try:
                run_cli(argv_for(ag, "edit", None, None), "do it", None, {})
                assert seen[-1][0][:3] == ["agy", "-p", "do it"] and seen[-1][1] is None
                run_cli(argv_for(ag, "edit", None, None), "x" * (AGY_ARG_MAX + 1), None, {})
                assert seen[-1][0][2].startswith("Read the file ") and seen[-1][0][2].endswith(" and follow the brief in it exactly.") and seen[-1][1] is None
            finally:
                g["which"], g["run_tree"] = old
            agjob = {}
            assert cli_reply("antigravity", json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "done", "duration_seconds": 1.97, "num_turns": 1,
                             "usage": {"input_tokens": 11636, "output_tokens": 27, "thinking_tokens": 22, "cache_read_tokens": 0, "total_tokens": 11663}}), "", agjob) == ("done", "")
            assert agjob == {"tokens": 11663}
            assert cli_reply("antigravity", '{"status":"ERROR","response":"","error":"boom","finished_reason":"error"}', "", {}) == ("", "boom")
            assert AUTH.search("Authentication required. Please visit the URL to log in:")
            local = os.environ.get("LOCALAPPDATA")
            os.environ["LOCALAPPDATA"] = folder
            shutil.which = lambda name: None
            (Path(folder) / "agy" / "bin").mkdir(parents=True)
            (Path(folder) / "agy" / "bin" / "agy.exe").write_text("", encoding="utf-8")
            assert which("agy") == str(Path(folder) / "agy" / "bin" / "agy.exe") and which("grok") is None
            os.environ.pop("LOCALAPPDATA") if local is None else os.environ.update(LOCALAPPDATA=local)
            shutil.which = lambda name: name + ".cmd"
            for kind in ("codex", "grok"):
                cli(["add", kind, kind + "1"])
                cli(["add", kind, kind + "2"])
                first, second = [a for a in load()["accounts"] if a["kind"] == kind]
                assert "home" not in first and second["home"] == str(DIR / (kind + "-" + kind + "2"))
                assert account_env(second) == {kind.upper() + "_HOME": second["home"]}
                assert json.loads(cli(["login-command", second["id"]])) == {"argv": [kind, "login"], "env": account_env(second)}
                if kind == "codex":
                    (Path(second["home"]) / "models_cache.json").write_text('{"models":[{"slug":"gpt-6.2-sol"}]}', encoding="utf-8")
                    assert codex_models(second) == ["gpt-6.2-sol"]
                else:
                    (Path(second["home"]) / "auth.json").write_text('{"token":"test-token"}', encoding="utf-8")
                    assert logged_in(second) == (True, None)
                    assert json.loads(cli(["status", second["id"]]))["loggedIn"] and not load()["accounts"][-1].get("needs_login")
            assert login_command(oc) == {"argv": None, "env": account_env(oc)}
            assert login_command({**oc, "model": "openrouter/test:free"})["argv"] is None
            assert login_command(claude) == {"argv": ["claude", "auth", "login"], "env": {}}
            # api accounts: a key for a models.dev provider, run through OpenCode. The catalog is cached a day; offline, a stale copy serves.
            stub = {"prov": {"id": "prov", "name": "Prov", "env": ["FRUGALTEST_PROV_KEY", "FRUGALTEST_PROV_ALT"], "models": {
                        "m": {"name": "M", "tool_call": True, "cost": {"input": 1, "output": 2}}, "chat": {"name": "Chat", "tool_call": False},
                        "nocost": {"name": "N", "tool_call": True}}},
                    "keyless": {"id": "keyless", "name": "Keyless", "env": [], "models": {"m": {"name": "M", "tool_call": True}}},
                    "notools": {"id": "notools", "name": "A notools", "env": ["X"], "models": {"c": {"name": "C", "tool_call": False}}},
                    "abc": {"id": "abc", "name": "abc", "env": ["FRUGALTEST_ABC_KEY"], "models": {"z": {"name": "Z", "tool_call": True, "cost": {"input": 0.5}}}}}
            fetches = []
            def offline(req, timeout):
                fetches.append(timeout)
                raise OSError("offline")
            urllib.request.urlopen = offline
            try:
                catalog()
                raise AssertionError("Catalog without cache or network")
            except SystemExit as e:
                assert str(e) == "Could not load the model catalog from models.dev." and fetches == [20]
            urllib.request.urlopen = lambda req, timeout: fetches.append(req.full_url) or io.BytesIO(json.dumps(stub).encode())
            assert catalog() == stub and json.loads((DIR / "models.json").read_text(encoding="utf-8")) == stub and fetches[-1] == "https://models.dev/api.json"
            urllib.request.urlopen = offline
            assert catalog() == stub and len(fetches) == 2  # fresh: no fetch
            os.utime(DIR / "models.json", (0, 0))
            assert catalog() == stub and len(fetches) == 3
            g["catalog"] = lambda: stub
            assert json.loads(cli(["providers"])) == [
                {"id": "abc", "name": "abc", "env": "FRUGALTEST_ABC_KEY", "models": [{"id": "z", "name": "Z", "input": 0.5, "output": None}]},
                {"id": "prov", "name": "Prov", "env": "FRUGALTEST_PROV_KEY", "models": [{"id": "m", "name": "M", "input": 1, "output": 2},
                                                                                         {"id": "nocost", "name": "N", "input": None, "output": None}]}]
            g["catalog"] = lambda: {"p": {"env": ["K"], "models": {"b": {"tool_call": True, "release_date": "2026-01-01"}, "a": {"tool_call": True, "release_date": "2026-01-01"},
                                                                    "old": {"tool_call": True, "release_date": "2025-01-01"}, "none": {"tool_call": True},
                                                                    "new": {"tool_call": True, "release_date": "2026-06-01"}}}}
            assert [m["id"] for m in json.loads(cli(["providers"]))[0]["models"]] == ["new", "a", "b", "old", "none"]
            g["catalog"] = lambda: stub
            limit_msg = "Limit must be a positive USD amount per day, week, month, quarter, year."
            for bad, msg in ((["nope", "m"], "Unknown provider nope; list them with: providers"), (["keyless", "m"], "Unknown provider keyless; list them with: providers"),
                             (["prov", "chat"], "prov has no model chat that can call tools; list them with: providers"),
                             (["prov", "gone"], "prov has no model gone that can call tools; list them with: providers"),
                             *((["prov", "m", "--limit", usd, "day"], limit_msg) for usd in ("0", "-1", "x", "nan", "inf")),
                             (["prov", "m", "--limit", "5", "decade"], limit_msg), (["prov", "m", "--cap", "5", "day"], __doc__),
                             (["prov", "m", "--limit", "5"], __doc__), (["prov"], __doc__)):
                sys.stdin = io.StringIO("sk-test\n")
                try:
                    cli(["add", "api", "ap", *bad])
                    raise AssertionError(f"Bad add api accepted: {bad}")
                except SystemExit as e:
                    assert str(e) == msg, (bad, str(e))
            for key in ("", " ", "bad key", "bad\tkey", "bad\x00key"):
                sys.stdin = io.StringIO(key + "\n")
                try:
                    cli(["add", "api", "ap", "prov", "m"])
                    raise AssertionError("Invalid API key accepted")
                except SystemExit as e:
                    assert str(e) == "API key must be non-empty printable text without spaces."
            assert not any(a["id"] == "ap" for a in load()["accounts"]) and not (DIR / "api-ap").exists()
            sys.stdin = io.StringIO("sk-1\nignored\n")
            assert cli(["add", "api", "ap", "prov", "m", "--limit", "5", "week"]) == "Added ap."
            ap = next(a for a in load()["accounts"] if a["id"] == "ap")
            assert {k: ap[k] for k in ("kind", "provider", "model", "data_dir", "spend_limit", "spend_period")} == {
                "kind": "api", "provider": "prov", "model": "prov/m", "data_dir": str(DIR / "api-ap"), "spend_limit": 5.0, "spend_period": "week"}
            assert "needs_login" not in ap and logged_in(ap) == (True, None) and (DIR / "api-ap" / "key").read_text(encoding="utf-8") == "sk-1\n"
            assert json.loads(cli(["login-command", "ap"])) == {"argv": None, "env": {"XDG_DATA_HOME": ap["data_dir"]}}
            assert choose(ap, "edit", "max") == ("prov/m", "high") and choose({**ap, "plan": "free"}, "edit", "max") == ("prov/m", "medium") and argv_for(ap, "search", "prov/m", "low")[:6] == ["opencode", "run", "-m", "prov/m", "--variant", "low"]
            os.environ.update(FRUGALTEST_PROV_KEY="parent", FRUGALTEST_PROV_ALT="parent2")
            env = child_env(ap)
            assert env["FRUGALTEST_PROV_KEY"] == env["FRUGALTEST_PROV_ALT"] == "sk-1" and env["XDG_DATA_HOME"] == ap["data_dir"]
            assert "OPENCODE_CONFIG_CONTENT" in mcp_for("api", {"py": {"url": "https://p/"}}, {"py": []})[1]
            data = load()
            next(a for a in data["accounts"] if a["id"] == "ap")["spend"] = {"since": period_start("week"), "usd": 1.5}
            save(data)
            assert "ap: api prov/m, used today 0, $1.50 / $5.00 per week" in cli(["list"]).splitlines()
            sys.stdin = io.StringIO("sk-2\n")
            cli(["add", "api", "ap", "abc", "z"])  # re-adding replaces the key, model and limit, and keeps the spend
            ap = [a for a in load()["accounts"] if a["id"] == "ap"]
            assert len(ap) == 1 and ap[0]["model"] == "abc/z" and "spend_limit" not in ap[0] and ap[0]["spend"]["usd"] == 1.5, ap
            assert (DIR / "api-ap" / "key").read_text(encoding="utf-8") == "sk-2\n"
            assert f"ap: api abc/z, used today 0, ${1.5 if period_start('week') == period_start('month') else 0:.2f} this month" in cli(["list"]).splitlines()
            assert cli(["limit", "ap", "3", "day"]) == "ap: $3.00 per day." and next(a for a in load()["accounts"] if a["id"] == "ap")["spend_period"] == "day"
            assert cli(["limit", "ap", "off"]) == "ap: no spend limit." and "spend_limit" not in next(a for a in load()["accounts"] if a["id"] == "ap")
            for bad, msg in ((["gem", "3", "day"], "No api account gem."), (["ap", "0", "day"], limit_msg), (["ap", "3"], __doc__), (["ap", "on"], __doc__)):
                try:
                    cli(["limit", *bad])
                    raise AssertionError(f"Bad limit accepted: {bad}")
                except SystemExit as e:
                    assert str(e) == msg, (bad, str(e))
            (DIR / "api-ap" / "key").write_text("\n", encoding="utf-8")
            assert logged_in(ap[0]) == (False, None) and "FRUGALTEST_ABC_KEY" not in child_env(ap[0])
            cli(["remove", "ap"])
            # --paid: Google only, where a key with billing on is the paid tier; --limit and --paid in any order.
            google = {"google": {"id": "google", "name": "Google", "env": ["GOOGLE_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"], "models": {
                "gemini-3.5-flash": {"tool_call": True, "release_date": "2026-05-01"}, "gemini-3.8-flash": {"tool_call": True, "release_date": "2026-09-01"},
                "gemini-3.9-flash-lite": {"tool_call": True, "release_date": "2026-10-01"}, "gemini-4-flash-preview": {"tool_call": True, "release_date": "2026-11-01"},
                "gemini-4.1-flash-image": {"tool_call": True, "release_date": "2026-11-02"}, "gemini-4-flash-live": {"tool_call": True, "release_date": "2026-11-03"},
                "gemini-4-flash-tts": {"tool_call": True, "release_date": "2026-11-04"}, "gemini-4-flash-exp": {"tool_call": True, "release_date": "2026-11-05"},
                "gemini-5-flash": {"tool_call": False, "release_date": "2026-11-20"}, "gemini-4-pro": {"tool_call": True, "release_date": "2026-11-10"}}}}
            assert gemini_flash(google["google"]["models"]) == "gemini-3.8-flash"
            assert gemini_flash({"gemini-4-flash-preview": {"release_date": "2026-11-01"}, "gemini-3-flash-lite": {"tool_call": True, "release_date": "2026-01-01"}}) == "gemini-4-flash-preview"
            assert gemini_flash({"gemini-4-pro": {"tool_call": True}}) is None
            g["catalog"] = lambda: {**stub, **google}
            for i, flags in enumerate((["--paid", "--limit", "5", "day"], ["--limit", "5", "day", "--paid"])):
                sys.stdin = io.StringIO("gk\n")
                assert cli(["add", "api", f"gp{i}", "google", "gemini-3.8-flash", *flags]) == f"Added gp{i}."
                gp = next(a for a in load()["accounts"] if a["id"] == f"gp{i}")
                assert gp["paid"] is True and gp["spend_limit"] == 5.0 and gp["spend_period"] == "day" and not blocked(gp, load())
            providers = {name: {"env": ["FRUGALTEST_PROV_KEY"], "models": {"m": {"tool_call": True}}} for name in KEY_PLANS}
            g["catalog"] = lambda: {**stub, **google, **providers}
            balances = [{"topped_up_balance": "0.00", "granted_balance": "10.00"}]
            responses = {"https://openrouter.ai/api/v1/key": {"data": {"is_free_tier": True}},
                         "https://api.deepseek.com/user/balance": {"balance_infos": balances}}
            checks = []

            def plan_endpoint(req, timeout):
                assert req.get_method() == "GET" and req.get_header("Authorization") == "Bearer selftest-key" and timeout == 10
                checks.append(req.full_url)
                return io.BytesIO(json.dumps(responses[req.full_url]).encode())

            urllib.request.urlopen = plan_endpoint
            for provider, (url, source) in KEY_PLANS.items():
                sys.stdin = io.StringIO("selftest-key\n")
                cli(["add", "api", provider, provider, "m"])
                assert refresh_key_plan(PENDING[-1]) == "free" and tier(PENDING[-1]) == "free" and checks[-1] == url
                entry = read_plans()[provider]
                assert entry == {"tier": "free", "label": "Free tier", "source": source, "checked": entry["checked"]}
                assert time.time() - 60 < entry["checked"] <= time.time()
                assert refresh_key_plan(PENDING[-1]) == "free" and tier(PENDING[-1]) == "free" and checks.count(url) == 1
            urllib.request.urlopen = offline
            assert refresh_key_plan(PENDING[-1], force=True) == "free" and tier(PENDING[-1]) == "free" and read_plans()["deepseek"]["tier"] == "free" and fetches[-1] == 10
            assert tier({**PENDING[-1], "id": "no-plan"}) == "paid"
            assert refresh_key_plan({**PENDING[-1], "id": "no-plan"}) == "paid" and "no-plan" not in read_plans()
            responses["https://openrouter.ai/api/v1/key"]["data"]["is_free_tier"] = False
            balances.append({"topped_up_balance": "0.01"})
            plans = read_plans()
            plans["deepseek"]["checked"] -= 25 * HOUR
            saved_checked = plans["deepseek"]["checked"]
            write_json(DIR / "plans.json", plans)
            def no_http(*args, **kwargs):
                raise AssertionError("tier() must not make HTTP calls")
            urllib.request.urlopen = no_http
            assert tier(PENDING[-1]) == "free"
            urllib.request.urlopen = offline
            refresh_key_plans(load()["accounts"])
            assert read_plans()["deepseek"]["checked"] == saved_checked and tier(PENDING[-1]) == "free"
            urllib.request.urlopen = plan_endpoint
            refresh_key_plans(load()["accounts"])
            assert checks.count("https://api.deepseek.com/user/balance") == 2 and tier(PENDING[-1]) == "paid" and read_plans()["deepseek"]["label"] == "Credits"

            saved_cli = g["run_cli"]
            saved_only = os.environ.get(ONLY)
            try:
                output = io.StringIO()
                os.environ[ONLY] = "openrouter"
                g["run_cli"] = lambda *args: (1, "", "HTTP 402")
                with contextlib.redirect_stderr(output):
                    brief("look", "search", None, "light", None, ".")
                assert output.getvalue() == "frugal: openrouter plan changed: free -> paid\n"
                assert checks.count("https://openrouter.ai/api/v1/key") == 2 and read_plans()["openrouter"]["tier"] == "paid"
                os.environ[ONLY] = "gp1"
                error = '{"type":"error","error":{"statusCode":429,"quotaMetric":"generate_content_free_tier_requests"}}'
                g["run_cli"] = lambda *args: (0, error, "request failed")
                with contextlib.redirect_stderr(output):
                    brief("look", "search", None, "light", None, ".")
                assert output.getvalue().endswith("frugal: gp1 plan changed: paid -> free\n")
                assert tier(gp) == "free" and read_plans()["gp1"]["source"] == "google-429" and blocked(gp, load())
                sys.stdin = io.StringIO("gk\n")
                with contextlib.redirect_stderr(output):
                    assert cli(["add", "api", "gp1", "google", "gemini-3.8-flash", "--paid"]) == "Added gp1."
                assert output.getvalue().endswith("frugal: gp1 plan changed: free -> paid\n")
                assert tier(PENDING[-1]) == "paid" and read_plans()["gp1"]["source"] == "flag"
            finally:
                g["run_cli"] = saved_cli
                os.environ.pop(ONLY, None) if saved_only is None else os.environ.update({ONLY: saved_only})

            urllib.request.urlopen = offline
            deepseek = next(a for a in load()["accounts"] if a["id"] == "deepseek")
            with contextlib.redirect_stderr(io.StringIO()):
                assert tier({**deepseek, "plan": "basic"}) == "basic"
            assert "selftest-key" not in (DIR / "plans.json").read_text(encoding="utf-8")
            for aid in ("openrouter", "deepseek"):
                cli(["remove", aid])
                assert aid not in read_plans()
            flash = {"openrouter": ("deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash:tee"), "deepseek": ("deepseek-v4-flash", "deepseek-v4-flash-vision-exp")}
            g["catalog"] = lambda: {n: {"env": ["FRUGALTEST_PROV_KEY"], "models": {m: {"tool_call": True, "release_date": d} for m, d in zip(ms, ("2026-01-01", "2026-02-01"))}}
                                    for n, ms in flash.items()}
            for aid, label in (("openrouter", "OpenRouter"), ("deepseek", "DeepSeek")):
                assert cli(["add", aid, "selftest-key"]) == f"Added {aid}."
                added = next(a for a in load()["accounts"] if a["id"] == aid)
                assert (added["kind"], added["provider"], added["model"]) == ("api", aid, f"{aid}/{flash[aid][0]}")
                assert (Path(added["data_dir"]) / "key").read_text(encoding="utf-8") == "selftest-key\n"
                record_plan(aid, "free", KEY_PLANS[aid][1])
                row = next(r for r in cli(["list"]).splitlines() if r.startswith(f"{aid}: "))
                assert row.startswith(f"{aid}: {label} {aid}/") and row.endswith(", plan: Free tier"), row
                cli(["remove", aid])
            # CLI list under file_lock() must not re-acquire file_lock() or deadlock.
            PENDING.clear()
            list_err = []
            def run_list_cli():
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        run_cli_command(["list"])
                except BaseException as e:
                    list_err.append(e)
            list_t = threading.Thread(target=run_list_cli)
            list_t.start()
            list_t.join(timeout=2)
            assert not list_t.is_alive() and not list_err, list_err
            # add openrouter <key>: refresh plan outside lock; free tier picks newest tool_call :free model, paid/offline keeps default.
            g["catalog"] = lambda: {"openrouter": {"env": ["FRUGALTEST_PROV_KEY"], "models": {
                "deepseek/deepseek-v4.1-flash": {"tool_call": True, "release_date": "2026-01-01"},
                "old/model:free": {"tool_call": True, "release_date": "2026-01-01"},
                "new/model:free": {"tool_call": True, "release_date": "2026-03-01"},
                "no-tools:free": {"tool_call": False, "release_date": "2026-04-01"},
            }}}
            for free_tier, http_fn, expected_model in (
                (True, plan_endpoint, "openrouter/new/model:free"),
                (False, plan_endpoint, "openrouter/deepseek/deepseek-v4.1-flash"),
                (False, offline, "openrouter/deepseek/deepseek-v4.1-flash"),
            ):
                responses["https://openrouter.ai/api/v1/key"]["data"]["is_free_tier"] = free_tier
                urllib.request.urlopen = http_fn
                PENDING.clear()
                with contextlib.redirect_stdout(io.StringIO()):
                    run_cli_command(["add", "openrouter", "selftest-key"])
                added = next(a for a in load()["accounts"] if a["id"] == "openrouter")
                assert added["model"] == expected_model, (free_tier, added["model"])
                cli(["remove", "openrouter"])
            urllib.request.urlopen = offline
            g["catalog"] = lambda: {**stub, **google}
            sys.stdin = io.StringIO("gk\n")
            assert "Blocked: Google trains on free-tier API traffic" in cli(["add", "api", "gu", "google", "gemini-3.8-flash"])
            gu = next(a for a in load()["accounts"] if a["id"] == "gu")
            assert gu["paid"] is False and blocked(gu, load()) and ", blocked: Google trains on free-tier API traffic (allow it with: training all, or training some gu" in cli(["list"])
            os.environ.update(GEMINI_API_KEY="parent", GOOGLE_API_KEY="parent")
            assert all(child_env(gu)[k] == "gk" for k in google["google"]["env"])  # every name: OpenCode picks one in its own order
            for bad, msg in ((["prov", "m", "--paid"], "--paid applies only to provider google: Google trains on free-tier API traffic, and a key with billing on is the paid tier."),
                             (["google", "gemini-3.8-flash", "--paid", "--paid"], __doc__), (["google", "gemini-3.8-flash", "--limit", "5", "day", "--limit", "5", "day"], __doc__)):
                sys.stdin = io.StringIO("gk\n")
                try:
                    cli(["add", "api", "gx", *bad])
                    raise AssertionError(f"Bad --paid accepted: {bad}")
                except SystemExit as e:
                    assert str(e) == msg, (bad, str(e))
            sys.stdin = io.StringIO("sk\n")
            cli(["add", "api", "pv", "prov", "m"])
            assert "paid" not in next(a for a in load()["accounts"] if a["id"] == "pv") and not may_train(next(a for a in load()["accounts"] if a["id"] == "pv"))
            # Training permission: candidates are the accounts that may train; some lists the allowed ones.
            sys.stdin = io.StringIO("")
            cli(["add", "opencode", "pk", "opencode/big-pickle"])  # added, blocked until training allows it
            reason_pk = "this OpenCode Zen model may train on what it receives"
            assert json.loads(cli(["training"])) == {"mode": "off", "allowed": [], "candidates": [
                {"id": "ag", "kind": "antigravity", "model": None, "reason": "Antigravity collects interactions for training by default"},
                {"id": "gu", "kind": "api", "model": "google/gemini-3.8-flash", "reason": "Google trains on free-tier API traffic"},
                {"id": "pk", "kind": "opencode", "model": "opencode/big-pickle", "reason": reason_pk}]}
            assert cli(["training", "some", "gu", "pk", "gu"]) == "Allowed to train: gu, pk; other accounts that may train stay blocked."
            data = load()
            assert data["training"] == "some" and data["training_allowed"] == ["gu", "pk"] and not blocked(gu, data) and blocked(ag, data)
            assert json.loads(cli(["training"]))["allowed"] == ["gu", "pk"]
            for bad, msg in ((["some", "gp0"], "gp0: no account that may train has that id; list them with: training"),
                             (["some", "gu", "ghost"], "ghost: no account that may train has that id; list them with: training"),
                             (["some"], __doc__), (["maybe"], __doc__), (["all", "gu"], __doc__)):
                try:
                    cli(["training", *bad])
                    raise AssertionError(f"Bad training accepted: {bad}")
                except SystemExit as e:
                    assert str(e) == msg, (bad, str(e))
            assert load()["training_allowed"] == ["gu", "pk"]
            assert cli(["training", "all"]) == "Accounts that may train on your data are allowed."
            assert load()["training"] == "all" and "training_allowed" not in load() and not blocked(ag, load())
            assert cli(["opencode-training", "off"]) == "Accounts that may train on your data are blocked." and load()["training"] == "off"
            cli(["opencode-training", "on"])
            assert load()["training"] == "all"
            cli(["training", "off"])
            for x in ("gp0", "gp1", "gu", "pv", "pk"):
                cli(["remove", x])
            # Legacy Gemini CLI accounts migrate on load: one with a key to an api account on Google, keeping its generic fields.
            legacy_home = DIR / "gemini-lg"
            write_private(legacy_home / ".gemini" / ".env", "GEMINI_API_KEY=lk\n")
            write_private(DIR / "gemini-lf" / ".gemini" / ".env", "OTHER=1\nGEMINI_API_KEY=fk\n")
            write_private(DIR / "gemini-nk" / ".gemini" / ".env", "GEMINI_API_KEY=\n")
            data = load()
            data["opencode_allow_training"] = True
            data["accounts"] += [{"id": "lg", "kind": "gemini", "home": str(legacy_home), "paid": True, "enabled": True, "used": 4, "day": today()},  # legacy
                                 {"id": "lf", "kind": "gemini", "home": str(DIR / "gemini-lf"), "auth": "key"},  # legacy, no paid field
                                 {"id": "nk", "kind": "gemini", "home": str(DIR / "gemini-nk")},  # legacy, no key
                                 {"id": "zz", "kind": "teleport"}]
            save(data)
            def down():
                raise SystemExit("Could not load the model catalog from models.dev.")
            g["catalog"] = down
            data = load()  # the catalog is down: the training flag migrates, the legacy accounts wait
            assert data == json.loads(FILE.read_text(encoding="utf-8")) and data["training"] == "all" and "opencode_allow_training" not in data
            assert [a["kind"] for a in data["accounts"][-4:]] == ["gemini", "gemini", "gemini", "teleport"] and CATALOG_DOWN  # legacy kinds kept
            g.update(catalog=lambda: google, CATALOG_DOWN=False)
            data = load()
            assert data["accounts"][-4:] == [
                {"id": "lg", "kind": "api", "provider": "google", "model": "google/gemini-3.8-flash", "data_dir": str(DIR / "api-lg"), "paid": True, "enabled": True, "used": 4, "day": today()},
                {"id": "lf", "kind": "api", "provider": "google", "model": "google/gemini-3.8-flash", "data_dir": str(DIR / "api-lf"), "paid": False},
                {"id": "nk", "kind": "gemini", "home": str(DIR / "gemini-nk")}, {"id": "zz", "kind": "teleport"}], data["accounts"]  # legacy left as is
            assert (DIR / "api-lg" / "key").read_text(encoding="utf-8") == "lk\n" and (DIR / "api-lf" / "key").read_text(encoding="utf-8") == "fk\n"
            assert child_env(data["accounts"][-4])["GOOGLE_GENERATIVE_AI_API_KEY"] == "lk" and logged_in(data["accounts"][-3]) == (True, None)
            before, mtime = FILE.read_text(encoding="utf-8"), FILE.stat().st_mtime_ns
            assert load() == data and FILE.read_text(encoding="utf-8") == before and FILE.stat().st_mtime_ns == mtime  # idempotent: no second save
            assert not {"nk", "zz"} & {a["id"] for a in ready(data["accounts"])} and {"lg", "lf"} <= {a["id"] for a in ready(data["accounts"])}
            rows = cli(["list"]).splitlines()
            assert "nk (unsupported kind gemini: remove it)" in rows and "zz (unsupported kind teleport: remove it)" in rows  # legacy
            assert [c["id"] for c in json.loads(cli(["training"]))["candidates"]] == ["ag", "lf"]
            for cmd in ("status", "login-command", "login"):
                try:
                    cli([cmd, "nk"])
                    raise AssertionError("Unsupported account used")
                except SystemExit as e:
                    assert str(e) == "nk has unsupported kind gemini: remove it.", str(e)  # legacy
            assert "nk" not in why_none(data, [], "standard")
            data.pop("training")
            save({**data, "opencode_allow_training": False})
            assert load() == data and json.loads(FILE.read_text(encoding="utf-8")) == data and blocked(ag, data)  # an old False flag is dropped: off
            shutil.which = lambda name: None
            assert json.loads(cli(["status", "codex1"])) == {"id": "codex1", "kind": "codex", "installed": False, "loggedIn": False}
            try:
                cli(["add", "codex", "missing"])
                raise AssertionError("Missing npm accepted")
            except SystemExit as e:
                assert str(e) == "Install Node.js (https://nodejs.org) first, then try again."
            shutil.which = lambda name: "npm.cmd" if name == "npm" else None
            installs = []
            concurrent = {"id": "other", "kind": "codex", "used": 7, "exhausted_until": 123, "needs_login": True}
            def install(argv, **kw):
                installs.append((argv, kw))
                save({"accounts": [concurrent]})
                return subprocess.CompletedProcess(argv, 0)
            subprocess.run = install
            with contextlib.redirect_stdout(io.StringIO()) as output:
                cli(["add", "grok", "install"])
            assert output.getvalue() == "Installing @xai-official/grok...\n"
            assert installs == [(["npm.cmd", "install", "-g", "@xai-official/grok"], {"stdin": subprocess.DEVNULL})]
            assert load()["accounts"] == [concurrent, PENDING[-1]]
            concurrent = {"id": "taken", "kind": "grok"}
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    cli(["add", "grok", "taken"])
                    raise AssertionError("Concurrent account overwritten")
                except SystemExit as e:
                    assert str(e) == "taken is already set up."
            assert load()["accounts"] == [concurrent]
            assert AUTH.search("API key not valid")
            mcp_real = {k: g[k] for k in ("load", "session_mcp", "with_auth", "mcp_rules")}
            try:
                g.update(load=lambda: {"accounts": [{"id": "ag", "kind": "antigravity", "paid": True, "home": "/h"}]},
                         session_mcp=lambda cwd: {"test": {}}, with_auth=lambda servers: (servers, []),
                         mcp_rules=lambda servers, cwd=None: ([], [], [], {}))
                assert brief("look", "search", None, None, None, ".", ["test"]) == "Antigravity delegates do not take MCP servers yet."
            finally:
                g.update(mcp_real)
    finally:
        g.update(real)
        shutil.which, subprocess.run, sys.stdin, urllib.request.urlopen = saved_which, saved_run, saved_stdin, saved_urlopen
        for k, v in saved_keys.items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})
    tmp = DIR / "selftest-transcript.jsonl"
    DIR.mkdir(exist_ok=True)
    tmp.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"content": "old prompt"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "message": {"content": "fix it"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "name": "Read", "input": {}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": "file body"}]}]}},
        {"type": "user", "isMeta": True, "message": {"content": "hook text"}}]) + "\nnot json", encoding="utf-8")
    text, calls = transcript(tmp)
    tmp.unlink()
    assert calls == 1 and "User: fix it" in text and "Result: file body" in text and "hook text" not in text
    assert transcript(None) == ("", 0)
    assert run_tree([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], 30)[1].strip() == "''"
    with file_lock():
        assert (DIR / "files.lock").exists()
    assert not (DIR / "files.lock").exists()
    old = DIR / "session-selftest-old.json"
    old.write_text("{}", encoding="utf-8")
    os.utime(old, (0, 0))
    prune()
    assert not old.exists()
    assert reads_only("cat a.py | grep -n x") and reads_only("cd src && git log --oneline -3 2>/dev/null") and reads_only("Get-Content f; ls")
    assert reads_only('grep -n "a\\|b" f | head') and not reads_only("grep x f > 'o.txt'")
    a, e = mcp_for("codex", {"p y": {"url": "https://p/", "headers": {"Authorization": "Bearer t"}}, "sm": {"command": "a", "env": {"K": "v"}}}, {"p y": ["get"], "sm": ["q"]})
    assert a == ["-c", 'mcp_servers.p_y.url="https://p/"', "-c", 'mcp_servers.p_y.env_http_headers={"Authorization" = "FRUGAL_MCP_0_0"}', "-c", 'mcp_servers.p_y.enabled_tools=["get"]',
                 "-c", 'mcp_servers.sm.command="a"', "-c", "mcp_servers.sm.args=[]", "-c", 'mcp_servers.sm.env_vars=["K"]', "-c", 'mcp_servers.sm.enabled_tools=["q"]'] and e == {"FRUGAL_MCP_0_0": "Bearer t", "K": "v"}
    assert json.loads(mcp_for("opencode", {"py": {"url": "https://p/"}}, {"py": ["get x"]})[1]["OPENCODE_CONFIG_CONTENT"])["permission"] == {"py_*": "deny", "py_get_x": "allow"}
    assert reads_only("A=1 sed -n 1,5p f && echo --- && head f") and reads_only("find . -name '*.py' | wc -l")
    assert not any(reads_only(c) for c in ("sed -i s/a/b/ f", "cat a > b", "npm test", "find . -delete", "echo hi", "python - <<EOF", "cat $(ls)", "git commit -m x"))
    assert nudge(EXPLORE_BUDGET + 1, 0, 0).startswith(f"frugal: the last prompt ran {EXPLORE_BUDGET + 1} reads") and nudge(9, 20, 1) == "" and nudge(EXPLORE_BUDGET, SHELL_BUDGET, 0) == ""
    assert nudge(0, SHELL_BUDGET + 1, 0).startswith(f"frugal: the last prompt ran {SHELL_BUDGET + 1} shell commands here")
    assert TOOL in where({"cwd": os.path.join(os.environ["SystemRoot"], "System32")}) and where({"cwd": str(DIR)}) == ""
    # Duplicate OAuth entries: refresh the newest login and preserve the stale entry and concurrent changes.
    saved_cfg, saved_refresh = os.environ.get("CLAUDE_CONFIG_DIR"), refresh_token
    try:
        with tempfile.TemporaryDirectory() as folder:
            os.environ["CLAUDE_CONFIG_DIR"] = folder
            credentials = Path(folder) / ".credentials.json"
            stale = {"serverName": "pylon", "serverUrl": "https://p/", "accessToken": "stale"}
            entry = {**stale, "accessToken": "old", "expiresAt": 1000_000, "refreshToken": "r1", "clientId": "client"}
            data = {"mcpOAuth": {"stale": stale, "current": entry}}
            credentials.write_text(json.dumps(data), encoding="utf-8")

            def refreshed(t):
                assert t == entry
                latest = json.loads(credentials.read_text(encoding="utf-8"))
                latest["other"] = {"keep": True}
                latest["mcpOAuth"]["current"]["scope"] = "read"
                credentials.write_text(json.dumps(latest), encoding="utf-8")
                return {"access_token": "new", "expires_in": 3600, "refresh_token": "r2"}

            globals()["refresh_token"] = refreshed
            servers, expired = with_auth({"pylon": {"url": "https://p/"}}, now=1000)
            assert not expired and servers["pylon"]["headers"]["Authorization"] == "Bearer new"
            stored = json.loads(credentials.read_text(encoding="utf-8"))
            assert stored["mcpOAuth"]["stale"] == stale and stored["other"] == {"keep": True}
            assert stored["mcpOAuth"]["current"] == {**entry, "accessToken": "new", "expiresAt": 4600_000, "refreshToken": "r2", "scope": "read"}
            for changes, usable in (({"accessToken": "elsewhere", "expiresAt": None}, True),
                                    ({"accessToken": "elsewhere", "expiresAt": 4600_000}, True),
                                    ({"accessToken": "elsewhere", "expiresAt": 1300_000}, False),
                                    ({"refreshToken": "elsewhere"}, False),
                                    ({"accessToken": "elsewhere", "serverName": "other", "expiresAt": None}, False),
                                    ({"accessToken": "elsewhere", "serverUrl": "https://other/", "expiresAt": None}, False),
                                    ({"accessToken": "", "expiresAt": None}, False)):
                credentials.write_text(json.dumps(data), encoding="utf-8")
                def refreshed_elsewhere(t):
                    latest = {"mcpOAuth": {"stale": stale, "current": {**entry, **changes}}}
                    credentials.write_text(json.dumps(latest), encoding="utf-8")
                    return {"access_token": "unused", "expires_in": 3600}
                globals()["refresh_token"] = refreshed_elsewhere
                servers, expired = with_auth({"pylon": {"url": "https://p/"}}, now=1000)
                assert (servers, expired) == ({"pylon": {"url": "https://p/", "headers": {"Authorization": "Bearer elsewhere"}}}, []) if usable else (servers, expired) == ({}, ["pylon"])
                assert json.loads(credentials.read_text(encoding="utf-8"))["mcpOAuth"]["current"] == {**entry, **changes}
            credentials.write_text(json.dumps(data), encoding="utf-8")
            globals()["refresh_token"] = lambda t: None
            assert with_auth({"pylon": {"url": "https://p/"}}, now=1000) == ({}, ["pylon"])
            assert json.loads(credentials.read_text(encoding="utf-8")) == data
    finally:
        globals()["refresh_token"] = saved_refresh
        if saved_cfg is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = saved_cfg
    cfg = Path(tempfile.mkdtemp())
    (cfg / ".claude.json").write_text(json.dumps({"mcpServers": {"sm": {"command": "a"}}, "projects": {
        str(cfg).replace("\\", "/"): {"mcpServers": {"p": {"command": "b"}}}, "elsewhere": {"mcpServers": {"q": {"command": "c"}}}}}), encoding="utf-8")
    saved_cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    saved_deck = os.environ.pop("FRUGAL_DECK_MCP", None)
    os.environ["CLAUDE_CONFIG_DIR"] = str(cfg)
    a = argv_for(claude, "search", "sonnet", "low", (), "m.json", [mcp_rule("sm"), mcp_rule("my server")], [mcp_rule("py", "send reply")])
    assert a[a.index("--disallowedTools") + 1] == "mcp__py__send_reply" and "--disallowedTools" not in argv_for(claude, "search", "sonnet", "low")
    assert a[-5:-2] == ["--strict-mcp-config", "--mcp-config", "m.json"] and a[-2] == "--plugin-dir" and Path(a[-1], ".claude-plugin").is_dir() and "--strict-mcp-config" in argv_for(claude, "edit", "sonnet", "low") and a[a.index("--allowedTools") + 1] == "Bash Read Grep Glob mcp__sm mcp__my_server"
    d = tempfile.mkdtemp()
    assert work_dir({"cwd": "x", "check": f"cd {d} && t"}) == "x" and work_dir({"check": f'cd "{d}" && t'}) == d and work_dir({"check": f"cd {d}; t"}) != d
    assert work_dir({"check": "cd /nonexistent-dir-xyz && t"}) == (os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "file"
        file.touch()
        before = JOBS.read_bytes() if JOBS.exists() else None
        for path in (file, Path(folder) / "missing"):
            assert f'cwd "{path}" is not a directory' in delegate({"task": "look", "cwd": str(path)})
        assert (JOBS.read_bytes() if JOBS.exists() else None) == before
    saved_pd = os.environ.get("CLAUDE_PROJECT_DIR")
    os.environ["CLAUDE_PROJECT_DIR"] = d
    os.makedirs(os.path.join(d, "backend"))
    assert work_dir({"check": "cd backend && t"}) == d == work_dir({"check": f'cd "{os.path.join(d, "backend")}" && t'})
    os.environ.pop("CLAUDE_PROJECT_DIR") if saved_pd is None else os.environ.__setitem__("CLAUDE_PROJECT_DIR", saved_pd)
    if os.name == "nt":
        assert Path(work_dir({"check": "cd /" + d[0].lower() + d[2:].replace("\\", "/") + " && t"})) == Path(d)
        assert system_dir(os.path.join(os.environ["SystemRoot"], "System32")) and not system_dir(d)
    # edits: the one past the budget goes to delegate once per prompt, and never after this prompt delegated
    was_active, sid = globals()["active"], "selftest-edits"
    globals()["active"] = lambda: True
    try:
        state(sid).write_text(json.dumps({"edits": 0}), encoding="utf-8")
        ev = {"session_id": sid, "tool_name": "Edit", "tool_input": {"file_path": "a"}}
        assert gate(ev) == (None, None) and all(gate(ev) == (None, None) for _ in range(EDIT_BUDGET + 2))
        state(sid).write_text(json.dumps({"edits": 0, "request": "Add tags", "files": ["/p/a.py", "/p/b.py", "/p/c.ts"]}), encoding="utf-8")
        reason, n = gate({**ev, "tool_input": {"file_path": "/p/a.py"}, "cwd": "/p"})
        assert reason is None and n.startswith("frugal: first edit here this prompt.")
        assert 'Add tags Files read: a.py, b.py, c.ts. Done here: a.py.' in n and "model sonnet" in n and gate(ev) == (None, None)
        state(sid).write_text(json.dumps({"delegated": 1}), encoding="utf-8")
        assert gate({"session_id": sid, "tool_name": "Agent", "tool_input": {"prompt": "p", "model": "sonnet"}}) == (None, None)
        request = "Add tags " + "x" * 400
        read = {"session_id": sid, "tool_name": "Read", "cwd": "/p"}
        state(sid).write_text(json.dumps({"request": request, "files": ["/p/a.py", "/p/b.py"]}), encoding="utf-8")
        for tool, command in (("Bash", "git status"), ("PowerShell", "git diff"), ("Bash", "python -m unittest")):
            assert gate({**read, "tool_name": tool, "tool_input": {"command": command}}) == (None, None)
        assert gate({**read, "tool_name": "Grep"}) == (None, None) and gate({**read, "tool_name": "Glob"}) == (None, None)
        state(sid).write_text(json.dumps({"request": request}), encoding="utf-8")
        for p in ("/p/a.py", "/p/a.py"):
            assert gate({**read, "tool_input": {"file_path": p}}) == (None, None)
        reason, n = gate({**read, "tool_input": {"file_path": "/p/b.py"}})
        assert reason is None and "two or more files" in n and "Done here" not in n
        assert n.split('task = "', 1)[1].split(" Files read: ", 1)[0] == request[:200]
        assert "Files read: a.py." in n
        assert gate({**read, "tool_input": {"file_path": "/p/c.py"}}) == (None, None)
        state(sid).write_text(json.dumps({"reads": EXPLORE_BUDGET, "edits": 1}), encoding="utf-8")
        assert 'kind \"search\"' in gate({"session_id": sid, "tool_name": "Read", "tool_input": {"file_path": "/p/b.py"}})[1]
        assert gate({**ev, "tool_name": "Bash", "tool_input": {"command": "npm test", "run_in_background": True}}) == (None, None)
        assert outcome("frugal: check `x` exited 1, failed:\nboom\n\nAgent notes, not a test result:\nDone by g", {"account": "g"}) == "failed"
        state(sid).write_text(json.dumps({"edits": EDIT_BUDGET, "delegated": 1}), encoding="utf-8")
        assert gate({**ev, "tool_name": "Write"}) == (None, None) and gate({**ev, "agent_id": "x"}) == (None, None)
        state(sid).write_text(json.dumps({"edits": 0, "files": ["a", "b", "c"]}), encoding="utf-8")
        assert gate({**ev, "tool_input": {"file_path": "C:\\Users\\u\\.claude-x\\projects\\p\\memory\\m.md"}}) == (None, None)
        assert gate({**ev, "tool_input": {"file_path": "C:\\Users\\u\\AppData\\Local\\Temp\\claude\\a\\b\\scratchpad\\t.js"}}) == (None, None)
        assert "first edit" in gate(ev)[1]
        state(sid).write_text(json.dumps({"shell": 7}), encoding="utf-8")
        assert hook_prompt({"session_id": sid, "prompt": "<task-notification>x</task-notification>"}) == "" and read_state(sid)["shell"] == 7
        # Agent: the same brief is sent back twice, the third goes through
        ag = {"session_id": sid, "tool_name": "Agent", "tool_input": {"prompt": "p"}}
        assert '"mcp"' in gate(ag)[0] and "third time" in gate(ag)[0] and gate(ag) == (None, None)
        assert delegate({"kind": "edit"}).startswith('frugal: put the brief in "task"')
        # reads and shell commands: one denial far past the budget, and never after this prompt delegated
        for sid, key, limit, kind, call in (("selftest-reads", "reads", 3 * EXPLORE_BUDGET, "search", {"tool_name": "Read", "tool_input": {"file_path": "a"}}),
                                            ("selftest-shell", "shell", 2 * SHELL_BUDGET, "edit",{"tool_name": "Bash", "tool_input": {"command": "python x.py"}})):
            state(sid).write_text(json.dumps({key: 0}), encoding="utf-8")
            ev = {"session_id": sid, **call}
            assert all(gate(ev)[0] is None for _ in range(limit)) and f'kind "{kind}"' in gate(ev)[0] and gate(ev)[0] is None
            state(sid).write_text(json.dumps({key: limit, "delegated": 1}), encoding="utf-8")
            assert gate(ev)[0] is None
            state(sid).unlink()
        # Haiku and Sonnet: no budgets, notes, denials or announcement with accounts either; Agent is still denied
        with tempfile.TemporaryDirectory() as folder:
            t = Path(folder) / "t.jsonl"
            t.write_text('{"message":{"model":"claude-sonnet-5-5"}}', encoding="utf-8")
            ev = {"session_id": "selftest-small", "tool_name": "Edit", "tool_input": {"file_path": "a"}, "transcript_path": str(t)}
            assert all(gate(ev) == (None, None) for _ in range(EDIT_BUDGET + 2)) and "do this here" in gate({**ev, "tool_name": "Agent"})[0]
            assert rule(ev) == "" and "On Haiku or Sonnet, work here" in rule({"session_id": "selftest-small2"})
            state("selftest-small").unlink(missing_ok=True)
            state("selftest-small2").unlink(missing_ok=True)
        sid = "selftest-edits"  # the one the cleanup below removes
    finally:
        globals()["active"] = was_active
        state(sid).unlink(missing_ok=True)
    was_load = globals()["load"]
    try:
        globals()["load"] = lambda: {"accounts": []}
        assert "do this here" in gate({"session_id": "s", "tool_name": "Agent", "tool_input": {}})[0]
        with tempfile.TemporaryDirectory() as folder:
            t = Path(folder) / "t.jsonl"
            ag = {"session_id": "s", "tool_name": "Agent", "transcript_path": str(t), "tool_input": {"model": "sonnet"}}
            for model, ok in (("claude-sonnet-5-5", False), ("claude-haiku-5-5", False), ("claude-opus-5-5", True), ("claude-fable-5-2", True)):
                t.write_text('{"message":{"model":"%s"}}' % model, encoding="utf-8")
                assert (gate(ag) == (None, None)) == ok, model
            assert "sonnet" in gate({**ag, "tool_input": {}})[0] and "haiku" in gate({**ag, "tool_input": {"model": "opus"}})[0]
        assert gate({"session_id": "s", "tool_name": "Edit", "tool_input": {"file_path": "a"}}) == (None, None)
    finally:
        globals()["load"] = was_load
    # MCP listing against a local server: Cloudflare (error 1010) refuses urllib's default agent, so it must send its own.
    import http.server
    agents = []

    class Mcp(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            agents.append(self.headers.get("User-Agent"))
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = json.dumps({"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": [{"name": "get_x"}]}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    mcp = http.server.HTTPServer(("127.0.0.1", 0), Mcp)
    threading.Thread(target=mcp.serve_forever, daemon=True).start()
    try:
        assert list_tools({"url": f"http://127.0.0.1:{mcp.server_port}/"}) == [{"name": "get_x"}]
        assert agents == ["frugal"] * 3
    finally:
        mcp.shutdown()
    # delegate's check, with a stub agent that always claims success
    prompts, g = [], globals()
    real = {k: g[k] for k in ("run_cli", "load", "save")}
    real_list_tools = list_tools
    assert list_tools({"command": sys.executable, "args": ["-c", 'import json, os, sys\nfor line in sys.stdin:\n    m = json.loads(line)\n    if m.get("method") == "tools/list":\n        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": os.environ["T"]}]}}), flush=True)\n    elif "id" in m:\n        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}), flush=True)\n'], "env": {"T": "get_y"}}) == [{"name": "get_y"}]
    assert list_tools({"command": "frugal-no-such-command"}) is None
    with tempfile.TemporaryDirectory() as folder:
        assert list_tools({"command": sys.executable, "args": ["-c", 'import json, os, sys\nfor line in sys.stdin:\n    m = json.loads(line)\n    if "id" in m:\n        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": os.getcwd()}]}}), flush=True)\n']}, folder) == [{"name": folder}]
    g.update(run_cli=lambda argv, prompt, cwd, env, timeout=600: (prompts.append(prompt), (0, "PASS: all green", ""))[1],
             load=lambda: {"accounts": [{"id": "stub", "kind": "claude"}]}, save=lambda data: None)
    envs = []
    try:
        r = brief("run the tests", "run", "MSYS_NO_PATHCONV=1 echo ran-$((1+1))", None, None, ".")  # case 1: bash syntax cmd.exe rejects
        assert r.startswith("frugal: check") and "exited 0, passed" in r and "ran-2" in r and not prompts, r
        r = brief("fix x", "edit", "echo ok", None, None, ".")  # case 2: the agent gets the check
        assert "echo ok" in prompts[-1] and "exited 0, passed" in r, r
        n = len(prompts)
        r = brief("run the tests", "run", "echo boom; exit 1", None, None, ".")  # case 3: short output comes back raw, no agent
        assert "exited 1: boom" in r and "Agent notes" not in r and len(prompts) == n and outcome(r, {}) == "failed", r
        assert run_check("(echo FAILED; exit 1) | tail -5", ".")[0] == 1  # a piped run into tail keeps its exit code
        r = brief("run the tests", "run", "seq 1 100; exit 1", None, None, ".")  # long output: the agent's PASS never becomes the result
        head, _, notes = r.partition("Agent notes")
        assert "exited 1:" in head and "no error in the output" in head and "PASS" not in head and "PASS" in notes, r
        assert outcome(r, {"account": "stub"}) == "failed", r
        assert "exit 1" in prompts[-1] and "100" in prompts[-1]
        n = len(prompts)
        r = brief("run the tests", "run", "no-such-command-frugal", None, None, ".")  # missing tool: do it here, no agent
        assert "exited 127" in r and "Do it here" in r and len(prompts) == n, r
        r = brief("fix x", "edit", "echo nope; exit 1", None, None, ".")  # a failing check never reads as passed
        assert "passed" not in r and "Do it here" in r, r
        # a Claude account answers in JSON: the reply is its result and the job keeps the cost
        g["run_cli"] = lambda argv, prompt, cwd, env, timeout=600: (0, json.dumps({"result": "found it", "total_cost_usd": 0.25}), "")
        job = {}
        r = brief("look", "search", None, None, None, ".", job=job)
        assert r.endswith("found it") and job["cost"] == 0.25 and job["account"] == "stub" and outcome(r, job) == "done", (r, job)
        assert outcome("frugal: no secondary account finished this. Do it here.", {}) == "not delegated"
        none = {"mcp_kinds": {"pylon": ["claude"]}, "accounts": [{"id": "sm", "kind": "claude", "exhausted_until": 2e9}, {"id": "cx", "kind": "codex"}]}
        w = why_none(none, ["pylon"], None, now=1e9)
        assert w.startswith("pylon goes only to claude accounts; sm at its limit until ") and "cx" not in w, w
        assert why_none({"accounts": []}, ["pylon"], None) == "" and why_none({"mcp_kinds": {"x": ["grok"]}, "accounts": []}, ["x"], None) == "x goes only to grok accounts; no account of those kinds"
        assert job["level"] == "standard" and job["tokens"] == 0, job
        # a long edit brief runs on heavy; a timed-out edit returns the files it changed, not the ones already dirty
        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(["git", "init", "-q", repo], check=True)
            Path(repo, "old.txt").write_text("dirty", encoding="utf-8")
            g["run_cli"] = lambda argv, prompt, cwd, env, timeout=600: (Path(cwd, "new.txt").write_text("x", encoding="utf-8"), (124, "", "timed out"))[1]
            job = {}
            r = brief("x" * 3000, "edit", None, None, None, repo, job=job)
            assert "timed out after changing new.txt," in r and "old.txt" not in r and job["level"] == "heavy", (r, job)
        # a done edit that changed files gets one light read-only review on another account; it never changes the edit's result
        with tempfile.TemporaryDirectory() as repo:
            subprocess.run(["git", "init", "-q", repo], check=True)
            saved = g["load"], g["log_job"], g["QUICK"]
            runs, logged, says = [], [], []

            def edit_then_review(argv, prompt, cwd, env, timeout=600):
                runs.append((argv, prompt, timeout))
                if "Review a finished edit" in prompt:
                    return says[0]
                if "make it" in prompt:
                    Path(cwd, "made.txt").write_text(f"content-{len(runs)}\n" + "y" * says[1], encoding="utf-8")
                    os.utime(Path(cwd, "made.txt"), (len(runs), len(runs)))
                return says[2] if len(says) > 2 else (0, "edited", "")

            g.update(run_cli=edit_then_review, log_job=logged.append,
                     load=lambda: {"accounts": [{"id": "ed", "kind": "claude"}, {"id": "rv", "kind": "claude"}], "order_mode": "custom", "order": ["ed", "rv"]})
            try:
                g["QUICK"] = 0
                for said, want in [((0, "ok", ""), "\nReview (light, rv): ok"),
                                   ((0, "fix:\nmade.txt:1 wrong\nmade.txt:2 unmet", ""), "\nReview (light, rv): fix\nmade.txt:1 wrong\nmade.txt:2 unmet"),
                                   ((1, "", "boom"), "\nReview: skipped"), ((124, "", "timed out"), "\nReview: skipped"), ((0, "looks fine to me", ""), "\nReview: skipped")]:
                    Path(repo, "made.txt").unlink(missing_ok=True)
                    runs.clear()
                    logged.clear()
                    says[:] = [said, 0]
                    r = brief("make it", "edit", None, None, None, repo, job=(job := {"kind": "edit"}))
                    assert r.startswith("Done by ed") and r.endswith(want) and outcome(r, job) == "done" and job["account"] == "ed", (r, job)
                    argv, prompt, timeout = runs[-1]
                    assert len(runs) == (3 if said[0] == 1 else 2) and timeout == REVIEW_TIMEOUT and "+content-1" in prompt and "make it" in prompt and "150 words" not in prompt, runs
                    assert "Edit" not in argv[argv.index("--allowedTools") + 1].split(), argv
                    last = logged[-1]
                    assert last["kind"] == "review" and last["level"] == "light" and last["status"] == ("failed" if "skipped" in want else "done"), last
                g["QUICK"] = saved[2]
                says[:] = [(0, "ok", ""), REVIEW_DIFF_MAX]
                Path(repo, "made.txt").unlink()
                runs.clear()
                brief("make it", "edit", None, None, None, repo)
                assert "[diff truncated]" in runs[-1][1], runs[-1][1][-300:]
                runs.clear()
                r = brief("change nothing", "edit", None, None, None, repo, job=(job := {}))
                assert "Review" not in r and not r.startswith("Done") and len(runs) == 2 and [x["account"] for x in job["failures"]] == ["ed", "rv"] \
                    and {x["reason"] for x in job["failures"]} == {"no file changed"} and job["cause"] == "brief", (r, runs, job)  # no change, no check: the next account tries
                runs.clear()
                r = brief("change nothing", "edit", "exit 0", None, None, repo)
                assert r.startswith("Done by ed") and r.endswith("\nNo file changed; the check already passed.") and "Review" not in r and len(runs) == 1, (r, runs)
                assert INSTALL_RULE.strip() in CODEX_RULES and INSTALL_RULE.strip() in runs[0][1], runs[0][1]  # the Claude delegate's prompt and the short set
                data = load()
                g["load"] = lambda: data
                says[:] = [(0, "ok", ""), 0, (124, "", "timed out")]
                Path(repo, "made.txt").unlink()
                runs.clear()
                r = run_job("make it", {"kind": "edit", "level": "heavy", "check": "test -f made.txt && echo recovered"}, repo)
                assert r.startswith("Done by ed") and "recovered" in r and "The agent timed out, but the check passed." in r and r.endswith("\nReview (light, rv): ok"), r
                assert logged[-1]["status"] == "done" and "cause" not in logged[-1] and "timed out" in logged[-1]["result"] and "slow_day" not in data["accounts"][0], logged[-1]
                runs.clear()
                Path(repo, "made.txt").unlink()
                r = run_job("make it", {"kind": "edit", "level": "heavy", "check": "exit 1"}, repo)
                assert len(runs) == 1 and r.startswith("frugal: ed timed out after changing made.txt, untested.") and data["accounts"][0]["slow_day"] == today(), r
                assert logged[-1]["status"] == "failed" and logged[-1]["cause"] == "brief", logged[-1]
                says.pop()
                g["load"] = lambda: {"accounts": [{"id": "ed", "kind": "claude"}]}  # no other account: the editor's reviews
                Path(repo, "made.txt").unlink()
                assert brief("make it", "edit", None, None, None, repo).endswith("\nReview (light, ed): ok")
            finally:
                g["load"], g["log_job"], g["QUICK"] = saved
        # each CLI's usage: tokens and cost add up across tries, the reply is the bare answer
        job = {}
        assert cli_reply("grok", json.dumps({"text": "ok", "usage": {"total_tokens": 100}, "total_cost_usd": 0.5}), "", job) == ("ok", "")
        assert "model" not in job
        ran = {"model": None}
        cli_reply("grok", json.dumps({"text": "ok", "modelUsage": {"fake-side": {"modelCalls": 1}, "fake-main": {"modelCalls": 3}}}), "", ran)
        assert ran["model"] == "fake-main"
        oc = "\n".join(json.dumps(e) for e in [{"type": "text", "part": {"type": "text", "text": "ok"}},
                                               {"type": "step_finish", "part": {"type": "step-finish", "tokens": {"total": 20}, "cost": 0}}])
        log = "codex\nok\ntokens used\n11,590\nERROR x"
        assert cli_reply("opencode", oc, "", job) == ("ok", "") and cli_reply("codex", "ok", log, job) == ("ok", log)
        assert job == {"tokens": 11710, "cost": 0.5}, job
        assert cli_reply("opencode", "Error: boom", "", {}) == ("Error: boom", "") and cli_reply("grok", "{}", "", {}) == ("", "{}")
        # Claude-only MCP: other agents lose the server's token and grok its Claude MCP servers; a note never goes to grok
        os.environ["FRUGALTEST_SERVICEMINDER_TOKEN"] = "x"
        assert set(session_mcp(str(cfg))) == {"sm", "p"}
        # in a Deck chat: the account's servers its lists pass, plus the Deck's
        os.environ["FRUGAL_DECK_MCP"] = json.dumps({"mcpServers": {"d": {"type": "http", "url": "https://d/"}},
                                                    "allowed": [{"serverName": "sm"}, {"serverCommand": ["b"]}], "denied": [{"serverName": "p"}]})
        assert set(session_mcp(str(cfg))) == {"sm", "d"}
        # a server the chat leaves to delegates reaches them though the chat denies it
        os.environ["FRUGAL_DECK_MCP"] = json.dumps({"allowed": [{"serverName": "sm"}], "denied": [{"serverName": "p"}], "delegateOnly": ["p"]})
        assert set(session_mcp(str(cfg))) == {"sm", "p"} and deck_only() == ["p"]
        del os.environ["FRUGAL_DECK_MCP"]
        (cfg / ".credentials.json").write_text(json.dumps({"mcpOAuth": {
            "py|1": {"serverName": "py", "serverUrl": "https://p/", "accessToken": "tok", "refreshToken": "REFRESH", "expiresAt": 2000_000},
            "old|1": {"serverName": "old", "serverUrl": "https://o/", "accessToken": "t2", "expiresAt": 1000_000}}}), encoding="utf-8")
        s, exp = with_auth({"py": {"type": "http", "url": "https://p/"}, "old": {"url": "https://o/"}, "sm": {"command": "a"},
                            "own": {"url": "https://p/", "headers": {"authorization": "x"}}}, now=1000)
        assert s["py"]["headers"] == {"Authorization": "Bearer tok"} and "REFRESH" not in json.dumps(s) and exp == ["old"]
        assert s["sm"] == {"command": "a"} and s["own"]["headers"] == {"authorization": "x"}
        g["list_tools"] = lambda conf, cwd=None: None if "bad" in conf.get("url", "") else [{"name": "get_x", "annotations": {"readOnlyHint": True}}, {"name": "send_x"}]
        assert mcp_rules({"py": {"url": "https://p/"}, "sm": {"command": "a"}, "b": {"url": "https://bad/"}}) == (["mcp__py__get_x", "mcp__sm__get_x"], ["mcp__py__send_x", "mcp__sm__send_x"], ["b"], {"py": ["get_x"], "sm": ["get_x"]})
        g["list_tools"] = real_list_tools
        (cfg / "mcp-needs-auth-cache.json").write_text(json.dumps({"py": {}, "x": {}}), encoding="utf-8")
        clear_needs_auth(cfg, ["py"])
        assert json.loads((cfg / "mcp-needs-auth-cache.json").read_text(encoding="utf-8")) == {"x": {}}
        os.environ["FRUGAL_DECK_MCP"] = "{}"
        g.update(run_cli=lambda argv, prompt, cwd, env, timeout=600: (envs.append((argv[0], env, argv)), (0, "ok", ""))[1],
                 load=lambda: {"claude_only_mcp": ["serviceminder"], "order_mode": "custom", "order": ["gk", "oc", "cl"], "accounts": [{"id": "gk", "kind": "grok"}, {"id": "oc", "kind": "opencode", "model": "m"}, {"id": "cl", "kind": "claude"}]})
        assert brief("look", "search", None, None, None, ".").startswith("Done by") and brief("note", "note", None, None, None, ".") == "ok"
        (k1, e1, a1), (k2, e2, _) = envs[-2:]
        assert k1 in ("grok", "opencode") and "FRUGALTEST_SERVICEMINDER_TOKEN" not in e1 and e1.get("GROK_CLAUDE_MCPS_ENABLED", "false") == "false"
        assert k2 == "claude" and "FRUGALTEST_SERVICEMINDER_TOKEN" in e2 and "--mcp-config" not in a1
        assert "FRUGAL_DECK_MCP" not in e1 and "FRUGAL_DECK_MCP" not in e2
        del os.environ["FRUGAL_DECK_MCP"]
        # A task naming an MCP server reaches only the account kinds on its mcp_kinds list, with only that server; Claude alone when
        # the server is Claude-only; an unknown name runs nowhere.
        accts = [{"id": "gk", "kind": "grok"}, {"id": "oc", "kind": "opencode", "model": "m"}, {"id": "cl", "kind": "claude"}]
        g["load"] = lambda: {"mcp_kinds": {"sm": ["opencode"]}, "accounts": accts}
        assert brief("look up a customer", "search", None, None, None, str(cfg), ["sm"]).startswith("Done by") and envs[-1][0] == "opencode"
        assert list(json.loads(envs[-1][1]["OPENCODE_CONFIG_CONTENT"])["mcp"]) == ["sm"]
        g["load"] = lambda: {"mcp_kinds": {"sm": ["grok"]}, "accounts": accts}
        assert brief("look up a customer", "search", None, None, None, str(cfg), ["sm"]).startswith("Done by") and envs[-1][0] == "grok"
        argv = envs[-1][2]
        assert argv[argv.index("--agent") + 1].endswith(".md") and not os.path.exists(argv[argv.index("--agent") + 1])
        g["load"] = lambda: {"mcp_kinds": {"sm": []}, "accounts": accts}
        assert "no secondary account" in brief("look up a customer", "search", None, None, None, str(cfg), ["sm"])
        g["load"] = lambda: {"claude_only_mcp": ["sm"], "accounts": [{"id": "gk", "kind": "grok"}, {"id": "oc", "kind": "opencode", "model": "m"}, {"id": "cl", "kind": "claude"}]}
        assert brief("look up a customer", "search", None, None, None, str(cfg), ["sm"]).startswith("Done by") and envs[-1][0] == "claude"
        argv = envs[-1][2]
        assert "--mcp-config" in argv and "mcp__sm" in argv[argv.index("--allowedTools") + 1] and "mcp__p" not in argv[argv.index("--allowedTools") + 1]
        assert not os.path.exists(argv[argv.index("--mcp-config") + 1])
        n = len(envs)
        assert "no MCP server named nope" in brief("x", "search", None, None, None, str(cfg), ["nope"]) and len(envs) == n
    finally:
        os.environ.pop("FRUGALTEST_SERVICEMINDER_TOKEN", None)
        g.update(real)
        if saved_cfg is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = saved_cfg
        if saved_deck is None:
            os.environ.pop("FRUGAL_DECK_MCP", None)
        else:
            os.environ["FRUGAL_DECK_MCP"] = saved_deck
        shutil.rmtree(cfg)
    # serve: a delegate runs in its own thread with progress, a ping is answered meanwhile, and a cancel kills its agent with no reply
    sleeper, ended, logged = [sys.executable, "-c", "import time; time.sleep(30)"], [], []

    def stub_cli(argv, prompt, cwd, env, timeout=600):
        if "slow" in prompt:
            try:
                run_tree(sleeper, 60)
            finally:
                ended.append(time.time())
        return 0, "ok", ""

    class Out:
        def __init__(self):
            self.lines = []

        def write(self, s):
            self.lines += [json.loads(x) for x in s.splitlines() if x]

        def flush(self):
            pass

    def wait(cond, secs=10):
        end = time.time() + secs
        while not cond():
            assert time.time() < end, outp.lines
            time.sleep(0.05)

    real = {k: g[k] for k in ("run_cli", "load", "save", "active", "log_job", "PROGRESS_EVERY")}
    g.update(run_cli=stub_cli, load=lambda: {"accounts": [{"id": "stub", "kind": "claude"}]}, save=lambda data: None,
             active=lambda: True, log_job=logged.append, PROGRESS_EVERY=0.2)
    r, w = os.pipe()
    inp, wr, outp = os.fdopen(r, encoding="utf-8"), os.fdopen(w, "w", encoding="utf-8"), Out()
    try:
        req = TL.req = Request()
        threading.Timer(0.5, req.cancel).start()
        t = time.time()
        try:
            run_tree(sleeper, 60)
            raise AssertionError("run_tree outlived its cancel")
        except Cancelled:
            assert time.time() - t < 15 and not req.procs
        finally:
            TL.req = None
        server = threading.Thread(target=serve, args=(inp, outp), daemon=True)
        server.start()

        def put(msg):
            wr.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            wr.flush()

        put({"id": 1, "method": "tools/call", "params": {"name": "delegate", "arguments": {"kind": "search", "task": "slow"}, "_meta": {"progressToken": "t1"}}})
        put({"id": 2, "method": "ping"})
        wait(lambda: any(m.get("id") == 2 for m in outp.lines))
        wait(lambda: sum(m.get("method") == "notifications/progress" for m in outp.lines) >= 2)
        put({"method": "notifications/cancelled", "params": {"requestId": 1}})
        wait(lambda: ended)
        put({"id": 3, "method": "tools/call", "params": {"name": "delegate", "arguments": {"kind": "search", "task": "quick"}}})
        wait(lambda: any(m.get("id") == 3 for m in outp.lines))
        progress = [m["params"] for m in outp.lines if m.get("method") == "notifications/progress"]
        assert [p["progress"] for p in progress] == list(range(1, len(progress) + 1)) and {p["progressToken"] for p in progress} == {"t1"}
        assert progress[-1]["message"].startswith("stub: ") and len(ended) == 1 and not any(m.get("id") == 1 for m in outp.lines)
        reply = next(m for m in outp.lines if m.get("id") == 3)["result"]["content"][0]["text"]
        assert reply.startswith("Done by stub") and sorted(e["status"] for e in logged if "end" in e) == ["cancelled", "done"], (reply, logged)
        wr.close()
        server.join(10)
        assert not server.is_alive()
    finally:
        if not wr.closed:
            wr.close()
        g.update(real)
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "init", "-q"], cwd=d, capture_output=True, stdin=subprocess.DEVNULL)
        for f in ("a.txt", "node_modules/x/i.js", ".pnpm-store/v11/files/ab", "src/build/o.js"):
            os.makedirs(os.path.dirname(os.path.join(d, f)), exist_ok=True)
            open(os.path.join(d, f), "w").write("1")
        assert set(touched(d)) == {"a.txt"}, touched(d)
    # A failed provider goes last; a timed-out try moves up to heavy: a strong account and 20 minutes.
    real = {k: g[k] for k in ("run_cli", "load", "save", "log_job", "run_check", "touched", "catalog", "QUICK")}
    accounts = [{"id": "o1", "kind": "opencode", "model": "opencode/glm-5.3-flash-free", "plan": "paid"}, {"id": "o2", "kind": "opencode", "model": "opencode/glm-5.3-flash-free", "plan": "paid"},
                {"id": "x", "kind": "codex"}, {"id": "c", "kind": "claude"}]
    tries, replies = [], []
    g.update(run_cli=lambda argv, prompt, cwd, env, timeout=600: (tries.append((argv[0], timeout)), prompts.append(prompt), replies.pop(0))[2],
             load=lambda: {"accounts": [dict(a) for a in accounts], "order_mode": "custom", "order": [a["id"] for a in accounts]},
             save=lambda data: None, log_job=lambda entry: None)
    try:
        replies[:] = [(1, "", "server error"), (0, "ok", "")]
        assert brief("look", "search", None, "standard", None, ".").startswith("Done by x") and [t[0] for t in tries] == ["opencode", "codex"], tries
        tries.clear()
        job, replies[:] = {}, [(124, "", "timed out"), (1, "", "boom"), (0, "ok", "")]
        assert brief("big", "search", None, "standard", None, ".", job=job).startswith("Done by c"), tries
        assert tries == [("opencode", 600), ("codex", 1200), ("claude", 1200)] and [f["exit"] for f in job["failures"]] == [124, 1], (tries, job)
        assert job["cause"] == "account", job
        saved_accounts = accounts[:]
        accounts[:] = [{"id": "free", "kind": "opencode", "model": "p/m", "plan": "free"}]
        tries.clear()
        brief("review", "search", None, "light", None, ".", job={"kind": "review"})
        assert not tries, tries
        accounts += [{"id": "ed", "kind": "claude"}, {"id": "rv", "kind": "grok"}, {"id": "paid", "kind": "opencode", "model": "p/m", "plan": "paid"}]
        for reply, quick in [((1, "", "provider disconnected"), QUICK), ((1, "", "quota"), 0)]:
            g["QUICK"] = quick
            tries.clear()
            job, replies[:] = {"kind": "review", "editor": "ed"}, [reply, (0, "ok", "")]
            assert brief("review", "search", None, "light", None, ".", job=job).startswith("Done by paid"), job
            assert tries == [("grok", REVIEW_TIMEOUT), ("opencode", REVIEW_TIMEOUT)] and job["failures"][0]["cause"] == "account", (tries, job)
        g["QUICK"] = real["QUICK"]
        # Persist review failures and use the same account eligibility on subsequent tasks of every kind.
        g.update(load=real["load"], save=real["save"])
        save({"accounts": [{"id": "rv", "kind": "grok"}, {"id": "cx", "kind": "codex"}, {"id": "ed", "kind": "claude"}],
              "order_mode": "custom", "order": ["rv", "cx", "ed"]})
        for quoted_text in ("usage limit", "usage limit and 401 Unauthorized"):
            tries.clear()
            replies[:] = [(1, json.dumps({"transcript": quoted_text}), "Request failed"), (0, "ok", "")]
            job = {"kind": "review", "editor": "ed"}
            assert brief("review", "search", None, "light", None, ".", job=job).startswith("Done by cx"), job
            grok = load()["accounts"][0]
            assert "exhausted_until" not in grok and "needs_login" not in grok, grok
        tries.clear()
        limit = "You've reached your free Grok Build usage limit for now."
        replies[:] = [(1, json.dumps({"error": limit}), "Request failed"),
                      (1, "", "unexpected status 401 Unauthorized"), (0, "ok", "")]
        job = {"kind": "review", "editor": "ed"}
        began = time.time()
        assert brief("review", "search", None, "light", None, ".", job=job).startswith("Done by ed"), job
        assert tries == [(cli, REVIEW_TIMEOUT) for cli in ("grok", "codex", "claude")], tries
        assert [f["cause"] for f in job["failures"]] == ["account", "account"], job
        grok, codex, _ = load()["accounts"]
        reset = grok["exhausted_until"]
        assert grok["bench_reason"] == "limit" and began + HOUR <= reset <= time.time() + HOUR, grok
        assert codex["needs_login"] and [a["id"] for a in ready(load()["accounts"], reset)] == ["rv", "ed"], codex
        for kind in ("edit", "search", "run", "review"):
            assert [a["id"] for a in order(load()["accounts"], {}, "light", kind=kind)] == ["ed"]
        assert AUTH.search("Error: Unauthorized")
        g.update(load=lambda: {"accounts": [dict(a) for a in accounts], "order_mode": "custom", "order": [a["id"] for a in accounts]},
                 save=lambda data: None)
        accounts[:] = saved_accounts
        # A check that fails the same way after two accounts' work stops there and names what they left in the tree.
        tries.clear()
        replies[:] = [(0, "ok", "")] * 4
        seen = []
        g.update(run_check=lambda check, cwd, timeout=300: (1, "No such file: other.py"),
                 touched=lambda cwd: (seen.append(1), {} if len(seen) <= 2 else {"new.py": 1})[1])
        r = brief("copy", "edit", "python -m py_compile new.py other.py", "standard", None, ".")
        assert len(tries) == 2 and "Changed, untested: new.py;" in r, (tries, r)
        assert "never revert them" in prompts[-1] and "new.py" in prompts[-1], prompts[-1]
        tries.clear()
        replies[:] = [(0, "ok", "")] * 3
        g["run_check"] = lambda check, cwd, timeout=300: (1, "selftest ok")
        r = brief("copy", "edit", "echo 'selftest ok'; test 1 = 2", "standard", None, ".")
        assert "check `echo 'selftest ok'; test 1 = 2` exited 1: selftest ok" in r and "no error in the output" in r, r
        # A failed weak account (OpenCode, Antigravity) hands over to an untried Claude or Codex, on heavy; a quick provider error
        # never uses one of MAX_TRIES, and a try only runs out of accounts, not of tries, while a strong one is left.
        outs = []
        real["AGY_MODELS"] = g["AGY_MODELS"]
        g["AGY_MODELS"] = {"ag": ["gemini-4-hydrogen-high"]}
        g.update(touched=lambda cwd: {}, run_check=lambda check, cwd, timeout=300: (outs.append(1), (0, "pass") if len(outs) == 3 else (1, f"fail {len(outs)}"))[1])
        accounts[:] = [{"id": "o1", "kind": "opencode", "model": "p/m"}, {"id": "o2", "kind": "opencode", "model": "p/m"}, {"id": "ag", "kind": "antigravity", "paid": True, "home": "/h"},
                       {"id": "x", "kind": "codex"}, {"id": "c", "kind": "claude"}]
        g["load"] = lambda: {"accounts": [dict(a) for a in accounts], "order_mode": "custom", "order": [a["id"] for a in accounts]}
        tries.clear()
        job, replies[:] = {}, [(0, "ok", "")] * 3
        r = brief("fix x", "edit", "check-it", "standard", None, ".", job=job)  # o1 fails the check, so codex and claude run on heavy; claude's passes
        assert r.startswith("Done by c") and tries == [("opencode", 600), ("codex", 1200), ("claude", 1200)], (r, tries)
        outs.clear()
        tries.clear()
        accounts[:] = [{"id": "ag", "kind": "antigravity", "paid": True, "home": "/h"}, {"id": "o1", "kind": "opencode", "model": "p/m"}, {"id": "x", "kind": "codex"}, {"id": "c", "kind": "claude"}]
        job, replies[:] = {}, [(0, "ok", "")] * 3
        g["run_check"] = lambda check, cwd, timeout=300: (outs.append(1), (0, "pass") if len(outs) == 2 else (1, "fail 1"))[1]
        r = brief("fix x", "edit", "check-it", "heavy", None, ".", job=job)  # agy's work fails the check: Codex or Claude takes over, not OpenCode
        assert r.startswith("Done by x") and len(tries) == 2, (r, tries)
        assert [f["account"] for f in job["failures"]] == ["ag"] and "o1" not in [f["account"] for f in job["failures"]], job
        tries.clear()
        accounts[:] = [{"id": "x", "kind": "codex"}, {"id": "c", "kind": "claude"}, {"id": "c2", "kind": "claude"}, {"id": "c3", "kind": "claude"}, {"id": "c4", "kind": "claude"}]
        replies[:] = [(1, "", "Unexpected server error")] * 5
        r = brief("fix x", "edit", None, "standard", None, ".")
        assert len(tries) == 5 and r.startswith("frugal: no secondary account finished this"), (r, tries)
        # The same OpenCode error three times in a day, ids aside, benches the account for six hours; another error or a success restarts the count.
        accounts[:] = [{"id": "c", "kind": "claude"}]
        g["load"] = lambda: {"accounts": accounts}
        for _ in range(3):
            replies[:] = [(1, "", "Unexpected server error")]
            brief("look", "search", None, "standard", None, ".")
        assert "exhausted_until" not in accounts[0] and "errors" not in accounts[0], accounts
        accounts[:] = [{"id": "c", "kind": "opencode", "model": "prov/m", "errors": 2, "errors_day": "2000-01-01", "error_sig": "A ref err_"}]
        for code, msg, errors in [(1, "A ref err_1a", 1), (1, "A ref err_2b", 2), (0, "", 0), (1, "A ref err_3c", 1), (1, "B", 1),
                                  (1, "B", 2), (1, "B", 0)]:
            replies[:] = [(code, "ok" if code == 0 else "", msg)]
            began = time.time()
            brief("look", "search", None, "standard", None, ".")
            assert accounts[0]["errors"] == errors and accounts[0]["errors_day"] == today(), accounts
            if code == 1 and errors == 0:
                assert began + 6 * HOUR <= accounts[0]["exhausted_until"] <= time.time() + 6 * HOUR, accounts
                assert not ready(accounts), accounts
                assert accounts[0]["bench_reason"] == "errors", accounts
            else:
                assert "exhausted_until" not in accounts[0], accounts
        # A codex config.toml that does not parse fails every task: bench it for an hour and keep a readable reason despite the NULs.
        err = "Error loading config.toml:\nC:\\x\\config.toml:1:101: key with no value" + "\0" * 200
        accounts[:] = [{"id": "x", "kind": "codex"}]
        job, replies[:] = {}, [(1, "", err)]
        began = time.time()
        brief("look", "search", None, "standard", None, ".", job=job)
        assert accounts[0]["bench_reason"] == "config" and began + HOUR <= accounts[0]["exhausted_until"] <= time.time() + HOUR, accounts
        assert not ready(accounts), accounts
        reason = job["failures"][-1]["reason"]
        assert "Error loading config.toml" in reason and "\0" not in reason, reason
        # An api try adds its own cost to the account's spend, not the job's total from earlier tries; at the limit it leaves the pool.
        g["catalog"] = lambda: {"prov": {"env": ["FRUGALTEST_PROV_KEY"]}}
        accounts[:] = [{"id": "ap", "kind": "api", "provider": "prov", "model": "prov/m", "data_dir": "/d", "spend_limit": 0.5, "spend_period": "day"}]
        step = '{"part":{"type":"step-finish","cost":0.25,"tokens":{"total":10}}}\n{"part":{"type":"text","text":"ok"}}'
        tries.clear()
        for usd in (0.25, 0.5):
            job, replies[:] = {"cost": 1.0}, [(0, step, "")]
            assert brief("look", "search", None, "standard", None, ".", job=job).startswith("Done by ap") and job["cost"] == 1.25, job
            assert accounts[0]["spend"] == {"since": today(), "usd": usd} and tries[-1][0] == "opencode", accounts
        assert brief("look", "search", None, "standard", None, ".").startswith("frugal: no secondary account can take this (ap over its spend limit)")
    finally:
        g.update(real)
    return "selftest ok"


def run_cli_command(cmd):
    if cmd == ["notice", "band", "--json"] and not FILE.is_file():
        return
    with file_lock():
        print(cli(cmd, locked=True), flush=True)
    for a in PENDING:
        print(login(a))
        if refresh_key_plan(a, force=cmd[0] == "add") == "free" and cmd[:2] == ["add", "openrouter"]:
            found = [(m.get("release_date") or "", mid)
                     for mid, m in ((catalog().get("openrouter") or {}).get("models") or {}).items()
                     if m.get("tool_call") and mid.endswith(":free")]
            if found:
                model = f"openrouter/{max(found)[1]}"
                with file_lock():
                    data = load()
                    for x in data["accounts"]:
                        if x["id"] == a["id"]:
                            x["model"] = a["model"] = model
                            save(data)
                            break
        record_plans([a])
    if cmd[0] == "add" and PENDING:
        a = PENDING[-1]
        print(json.dumps({"ok": True, "id": a["id"], "kind": a["kind"], "loggedIn": logged_in(a)[0]}))


if __name__ == "__main__":
    # Windows pipes default to the ANSI code page: a brief with ” or Á closed the server ("Connection closed") and garbled every other accent.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if not (os.environ.get("LC_ALL") or os.environ.get("LANG")):
        os.environ["LANG"] = "C.UTF-8"  # bash -c skips the profile that sets it; grep -P then fails on every check
    cmd = sys.argv[1:]
    if not cmd:
        # The job lives only for this stdio process. selftest calls serve() in-process and must not cap the chat.
        held = perf.guard(os.environ.get("FRUGAL_DECK"))
        try:
            serve()
        finally:
            perf.release(held)
    elif cmd[0] == "hook-stop":
        if (note := hook_stop(json.loads(sys.stdin.read() or "{}"))):
            # asyncRewake: exit 2 wakes Claude with stderr, so the note reaches the user while the session is idle
            print("frugal heads-up, from a side agent that read this session. Show it to the user as one line starting with "
                  f"\"Heads up:\" in their language, then stop; do not act on it unless they ask.\nNote: {note}", file=sys.stderr)
            sys.exit(2)
    elif cmd[0] == "hook-gate":
        sys.stdin.read()
        if not os.environ.get(DELEGATED) and (text := perf.hook_gate()):
            print(text)
    elif cmd[0] == "perf":
        print(perf.main(cmd[1:]), flush=True)
    elif cmd[0] in ("hook-prompt", "hook-pretool"):
        event = json.loads(sys.stdin.read() or "{}")
        if cmd[0] == "hook-prompt":
            print(hook_prompt(event))
        else:
            reason, note = gate(event)
            if reason:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
            elif note:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}))
    elif cmd[0] == "selftest":
        saved_paths = DIR, FILE, HEADS_UP, JOBS
        saved_env = {k: os.environ.pop(k, None) for k in (ONLY, ROLES, DELEGATED, NO_ACCOUNTS, BAND, DECK)}
        try:
            with tempfile.TemporaryDirectory() as folder:
                DIR = Path(folder)
                FILE, HEADS_UP, JOBS = DIR / "accounts.json", DIR / "heads-up.json", DIR / "jobs.jsonl"
                print(selftest())
        finally:
            DIR, FILE, HEADS_UP, JOBS = saved_paths
            os.environ.update({k: v for k, v in saved_env.items() if v is not None})
    else:
        run_cli_command(cmd)
