# Runs on every user prompt; correction and memory notices also work without /frugal.
# - First code-looking prompt (clear signals only; a miss costs one Read, since SKILL.md has the model read code.md): injects code.md, so the model has the code rules without spending a turn on Read.
# - 10th prompt, every 15th after it, and the prompt after a compaction: injects core.md and session.md unless already
#   in context (a skill cannot count messages reliably; a hook can); with both loaded, a round gets one reminder line.
# - Context past 150k tokens, then every 50k: the handoff notice, with the handoff rule the first time (message count is a poor proxy for what each message re-sends).
# - Pasted handoff: a /frugal line inside pasted text is not run as a command, so tell the model to load the skill until it does.
# Keeps small per-session marker files in CLAUDE_PLUGIN_DATA; prune by age if that ever matters.
import json
import os
import re
import sys
import tempfile

import codemap

CODE = re.compile(
    r'/frugal(:frugal)? [^\\"\x00-\x1f]*\bcod(e|ing)\b'
    r'|\b(implement\w*|refactor\w*|endpoints?|tracebacks?|exceptions?|stack ?traces?|compil\w*|migrat\w*|bugs?|crash\w*'
    r'|regex\w*|functions?|unit tests?|failing tests?|tests? fail\w*|pull requests?|c(o|ó)digo|funci(o|ó)n\w*'
    r'|python|javascript|typescript|node|nodejs|react|vue|svelte|angular|nextjs|django|flask|fastapi|rust|golang|kotlin'
    r'|swift|java|php|ruby|bash|powershell|sql|html|css|scripts?|components?|frontend|backend|api|apis|rest api|cli'
    r'|command-line|class|classes|dataclass\w*|decorators?|modules?|library|parser|scraper|websockets?|database|schema'
    r'|componente\w*|aplicaci(o|ó)n web)\b|\bc(\+\+|#)(?!\w)|```'
    r'|\.(py|ts|tsx|js|jsx|go|rs|java|kt|cs|rb|php|cpp|c|h|sql|css|html|sh)\b', re.I)
VERB = re.compile(r'(/frugal(:frugal)? )?(add|implement|build|create|make|write|fix|refactor|change|update|remove|rename'
                  r'|agrega|crea|implementa|arregla|corrige|cambia)\b', re.I)
UI = re.compile(
    r'\b(ui|ux|landing pages?|web ?pages?|web ?sites?|dashboards?|prototypes?|front-?end|restyl\w*|mock-?ups?|wireframes?|design system'
    r'|(app|mobile|web|screen|page|site|interface) design|design (an? |the |me an? )?(web|app|mobile|site|page|landing|dashboard|screen|interface)\w*'
    r'|app screens?|p(a|á)gina web|sitio web|pantallas?|interfaz|prototipos?|redise(n|ñ)\w*|dise(n|ñ)o (web|de (la |el |una? )?(app|p(a|á)gina|sitio|pantalla|interfaz))'
    r'|dise(n|ñ)a (una? |la |el |me )?(p(a|á)gina|sitio|app|pantalla|interfaz|landing|dashboard))\b', re.I)
PROJECT = {"package.json", "pyproject.toml", "requirements.txt", "setup.py", "go.mod", "Cargo.toml", "pom.xml",
           "build.gradle", "Gemfile", "composer.json"}
SRC = r'\.(?:py|ts|tsx|js|jsx|go|rs|java|cs|rb|php|kt|cpp|c|h|sql|sh|css|html)'
SCOPED = re.compile(r'`[A-Za-z_][\w.]*\([^`]*\)`|\bin (the existing )?`[\w./-]+' + SRC + r'`|\bin the existing [\w./-]+' + SRC + r'\b')
EXTS = (".csproj", ".sln", ".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".cs", ".rb", ".php")
PASTED = re.compile(
    r'<pasted_content\b[^>]*>[\s\S]*?(?:</pasted_content>|\Z)'
    r'|^ {0,3}(?P<fence>(?P<marker>[`~])(?P=marker){2,})[^\r\n]*\r?\n'
    r'[\s\S]*?(?:^ {0,3}(?P=fence)(?P=marker)*[ \t]*(?=\r?$)|\Z)'
    r'|^/frugal(?=[: \t\r\n]|$)[^\r\n]*\r?\n(?=(?:Goal|Language):)[\s\S]*?(?:^Usage:[^\r\n]*|\Z)'
    r'|^(?: {4}|\t)[^\r\n]*|`[^`\r\n]+`', re.I | re.M)
CORRECTION = re.compile(
    r'(?:^|[.!?][ \t]+) {0,3}[¿¡]?(?:no,[ \t]+)?(?:'
    r'(?:ya )?te (?:lo )?dije|otra vez lo mismo|no vuelvas a|deja de|nunca m[aá]s'
    r'|cu[aá]ntas veces (?:te (?:lo )?(?:he dicho|dije)|(?:tengo que|debo) (?:decirte|pedirte|repetirte))'
    r'|de ahora en adelante|a partir de ahora|recuerda que (?:prefiero|(?:no )?quiero que|(?:no )?debes|tienes que)'
    r'|siempre que (?:te pida|me respondas|me contestes)'
    r'|I (?:already )?told you|I already said|stop doing|don[\'’]t ever'
    r'|how many times (?:do I have to|must I|have I) (?:tell|told|ask|asked|remind|reminded) you'
    r"|from now on|remember that (?:I (?:prefer|want you to|don['’]t (?:like|want))|you (?:should|must|need to))"
    r'|next time(?=,| (?:please|use|ask|keep|include|check|don[\'’]t|reply|answer)\b))\b', re.I | re.M)

raw = sys.stdin.buffer.read().decode("utf-8")
data = json.loads(raw)
sid = data.get("session_id")
# Background-task notifications arrive as prompts too; only count what the user typed.
if not sid or "<task-notification>" in raw:
    sys.exit(0)
prompt = data.get("prompt") or ""
d = os.environ.get("CLAUDE_PLUGIN_DATA") or tempfile.gettempdir()
os.makedirs(d, exist_ok=True)
try:
    with open(data.get("transcript_path") or "", encoding="utf-8", errors="replace") as f:
        text = f.read()
except OSError:
    text = ""
out = sys.stdout.buffer
skill = os.environ.get("CLAUDE_PLUGIN_ROOT", "").replace("\\", "/") + "/skills/frugal"
LITE = ("haiku",)  # models that get no core.md (and no Agent: server.py)
# Hooks get no model field; the transcript has it once the session has replied.
mm = re.findall(r'"message":\{"model":"(claude-[^"]+)"', text)
model = mm[-1] if mm else ""
lite = any(x in model for x in LITE)


def cat(p):
    with open(p, "rb") as f:
        return f.read()


def code_rules(scoped):
    if scoped:
        return b"frugal code rules (loaded by a hook, short version; do not Read code.md):\n" + cat(skill + "/code-lite.md")
    return b"frugal code rules (loaded by a hook; do not Read code.md):\n" + cat(skill + "/code.md")




# A plugin reinstall wipes CLAUDE_PLUGIN_DATA, so never count below the typed prompts in the transcript.
cmd = re.compile(r'"(content|text)":"<(command-name|local-command)')
typed = sum(1 for l in text.split("\n") if '"type":"user"' in l and '"origin":{"kind":"human"}' in l
            and '"isMeta":true' not in l and not cmd.search(l))
cf = os.path.join(d, "count-" + sid)
try:
    with open(cf) as f:
        n = int(f.read() or 0) + 1
except OSError:
    n = 1
n = max(n, typed)
with open(cf, "w") as f:
    f.write(str(n))
if "FRUGAL_DELEGATED" not in os.environ and CORRECTION.search(PASTED.sub("\n", prompt)):
    out.write(b"frugal: this message may correct how you work. If it states a lasting preference, save or update one short feedback memory (one fact, with why) before replying. If one already covers it, sharpen it.\n")
cwd = data.get("cwd") or ""
if n == 1 and cwd:
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    index = os.path.join(config, "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd), "memory", "MEMORY.md")
    try:
        with open(index, encoding="utf-8", errors="replace", newline="") as f:
            memory = f.read(5001)
    except OSError:
        memory = ""
    if len(memory) > 5000 or len(memory.splitlines()) > 40:
        out.write(b"frugal: after the current task, tidy MEMORY.md: merge duplicates, delete stale entries, and keep one line per memory under about 150 chars.\n")
loaded = bool(re.search(r'command-name>/frugal|"skill":"frugal', text))
# A pasted handoff counts too: "/frugal" starting a line in the prompt or (JSON-escaped) in the transcript.
pasted = "\n/frugal" in prompt or "\\n/frugal" in text
active = "/frugal" in prompt or loaded or pasted
if pasted and not loaded:
    a = re.findall(r'\n/frugal([^\\"\x00-\x1f]*)', prompt)
    m = re.search(r'(?m)^.*\\n/frugal([^\\"\n]*)', text)
    a = a[-1] if a else m.group(1) if m else ""
    if a.startswith(":frugal"):
        a = a[7:]
    out.write(f'frugal: the pasted text has a /frugal line, which does not run as a command. Before anything else, call Skill frugal:frugal with args "{a.strip(" ")}", then answer the user.\n'.encode())
language = re.search(r'(?m)^/frugal(?=[: \t\r\n]|$)[^\r\n]*\r?\n(?:Goal:[^\r\n]*\r?\n)?'
                     r'Language:[ \t]*([A-Za-z]+(?:-[A-Za-z0-9]+)*)[ \t]*\r?$', prompt)
if language:
    out.write(f"frugal: reply in {language.group(1)} unless the user writes in another language.\n".encode())
rnd = n in (10, 25, 40, 55, 70, 85, 100)
# A rules file counts as loaded when its header (from a Read or an earlier injection) follows the last compaction.
cb = text.rfind('"subtype":"compact_boundary"')


def seen(name):
    return text.rfind("# Frugal: " + name) > cb


session = skill + "/modules/session.md"
missing = [p for name, p in (("core", skill + "/core.md"), ("session", session)) if not seen(name) and not (lite and name == "core")]
# Rounds and the prompts after a compaction load what is missing; a pasted copy is re-sent on every later
# message, so a round with both loaded gets one line.
load = missing if rnd or cb >= 0 else []
# Context of the last reply: input plus cached tokens from its usage record.
u = re.findall(r'"usage":\{"input_tokens":(\d+),"cache_creation_input_tokens":(\d+),"cache_read_input_tokens":(\d+)', text)
ctx = sum(map(int, u[-1])) if u else 0
# Notice levels: 1 at 150k, then one more every 50k.
level = 0 if ctx < 150000 else (ctx - 150000) // 50000 + 1
# Last level whose notice reached the model, read from the transcript: a marker file is spent even when
# Claude Code drops that run's output. A compaction boundary re-arms it.
k = 0
for m in re.finditer(r'"subtype":"compact_boundary"|"hookEvent":"UserPromptSubmit","content":"[^"\\\n]*frugal: the context is about (\d+)k', text):
    k = int(m.group(1) or 0)
fired = 0 if k < 150 else (k - 150) // 50 + 1
if level > fired and active:
    if fired == 0:
        out.write(f"frugal: the context is about {ctx // 1000}k tokens, re-sent on every message. If work remains, end this reply or the next at a natural breakpoint with the handoff block below.\n".encode())
        if session not in load:
            s = cat(session)
            m = re.search(rb"(?m)^\*\*Handoff\.\*\*", s)
            if m:
                out.write(s[m.start():])
    else:
        out.write(f"frugal: the context is about {ctx // 1000}k tokens, re-sent on every message. If work remains, end this reply or the next at a natural breakpoint with the frugal handoff block.\n".encode())
if (load or rnd) and active:
    if load:
        out.write(f"frugal: this is the user's message {n}. The session rules below are loaded; apply them.\n".encode())
        for p in load:
            out.write(cat(p))
    else:
        out.write(f"frugal: this is the user's message {n}. The frugal core and session rules loaded earlier in this chat still apply: terse replies, fewer calls, a handoff when the context grows.\n".encode())
rules = b""
# Scoped change to a named function or file: the short code-lite.md instead of code.md.
scoped = bool(SCOPED.search(prompt))
fresh = active and not seen("code") and not seen("scoped code")
proj = os.path.isdir(cwd) and any(f == ".git" or f in PROJECT or f.endswith(EXTS) for f in os.listdir(cwd))
# First message in a project: code rules and map whatever the wording ("Let users tag items" names no code).
cmap = codemap.build(cwd) if fresh and n == 1 and proj else ""
want = fresh and (cmap or scoped or CODE.search(prompt) or VERB.match(prompt) and proj)
if want:
    rules = code_rules(scoped)
elif active and not seen("code") and not seen("scoped code") and text.rfind("frugal: until the code rules load") <= cb:
    out.write(b"frugal: until the code rules load, writing code: reuse the codebase, then stdlib, then installed dependencies; minimum code, nothing unrequested; code in a working-directory file, not only the reply; no shell: checks unrun, say so; bug fix: the shared cause.\n")
if active and not seen("UI") and UI.search(PASTED.sub("\n", prompt)):
    out.write(b"frugal UI rules (loaded by a hook; do not Read ui.md):\n" + cat(skill + "/modules/ui.md"))
if rules:
    out.write(rules)
    if n == 1 and proj and not os.environ.get("FRUGAL_DELEGATED") and (os.environ.get("FRUGAL_NO_ACCOUNTS") or not os.path.isfile(os.path.expanduser("~/.frugal/accounts.json"))):
        out.write(b"frugal: no secondary accounts. On Opus or Fable, a change across several files: read only what the brief needs, then send the whole implementation to one Agent call (subagent_type general-purpose, model sonnet) with the files, the exact change and a check that proves it, before editing here; then review its diff. On Haiku or Sonnet, spawn no subagents.\n")
    # With the code rules, once per context: what already exists, so reuse costs no search.
    if os.path.isdir(cwd) and text.rfind("Codebase map (") <= cb:
        out.write((cmap or codemap.build(cwd)).encode())
