"""Load project instructions when a tool targets a project outside the session cwd."""

import json
import os
import re
import shlex
import sys
from contextlib import closing


RULE_FILES = ("CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md")
LIMIT = 8000
SEPARATORS = "\r\n;&|"
# Keep quoted text and escaped separators in their shell words.
BASH_WORDS = re.compile(r"""[\r\n;&|]+|#[^\r\n]*|(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s;&|'"\\])+""")
PS_WORDS = re.compile(r"""[\r\n;&|]+|#[^\r\n]*|(?:'(?:''|[^'])*'|"(?:`.|""|[^"`])*"|`.|[^\s;&|'"`])+""")


def location_argument(words, powershell):
    if not words:
        return None
    command, *args = words
    if powershell:
        command = command.lower()
    if command == "git":
        if args[:1] != ["-C"]:
            return None
        args = args[1:]
    elif command in (("cd", "pushd", "set-location", "sl") if powershell else ("cd", "pushd")):
        options = ("-path", "-literalpath", "-lp") if powershell else ("--", "-L", "-P")
        while args and (args[0].lower() if powershell else args[0]) in options:
            args = args[1:]
    else:
        return None
    if not args or args[0].startswith("-"):
        return None
    word = args[0]
    if not powershell:
        return shlex.split(word)[0]
    if word.startswith("'"):
        return word[1:-1].replace("''", "'")
    if word.startswith('"'):
        word = word[1:-1].replace('""', '"')
    return re.sub(r"`(.)", r"\1", word)


def shell_target(command, powershell):
    words = []
    pattern = PS_WORDS if powershell else BASH_WORDS
    for match in pattern.finditer(command):
        word = match[0]
        if word[0] in SEPARATORS:
            if target := location_argument(words, powershell):
                return target
            words.clear()
        elif not word.startswith("#"):
            words.append(word)
    return location_argument(words, powershell)


def native_path(path):
    if os.name == "nt":
        path = re.sub(r"^/([A-Za-z])(?:/|$)", r"\1:/", path)
    return os.path.expanduser(path)


def target_directory(event, cwd):
    tool = event.get("tool_name")
    inputs = event.get("tool_input", {})
    if tool in ("Bash", "PowerShell"):
        raw = shell_target(inputs.get("command", ""), tool == "PowerShell")
        file_target = False
    else:
        raw = inputs.get("file_path") or inputs.get("notebook_path")
        file_target = bool(raw)
        raw = raw or inputs.get("path")
    if not raw:
        return None
    target = os.path.join(cwd, native_path(raw))
    return os.path.dirname(target) if file_target or os.path.isfile(target) else target


def excluded(path, cwd, home):
    path = os.path.normcase(path)
    cwd = os.path.normcase(cwd)
    home = os.path.normcase(home)
    return path == cwd or path.startswith(cwd.rstrip(os.sep) + os.sep) or path.startswith(os.path.join(home, ".claude"))


def project_rules(event, home):
    session = event.get("session_id", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session):
        return None
    home = os.path.realpath(home)
    state_dir = os.path.join(home, ".frugal")
    state = os.path.join(state_dir, f"rules-{session}.sqlite3")
    compact = event.get("source") == "compact"
    candidates = []
    if compact:
        if not os.path.isfile(state):
            return None
    else:
        cwd = os.path.realpath(native_path(event["cwd"]))
        directory = target_directory(event, cwd)
        if directory is None or excluded(os.path.abspath(directory), cwd, home):
            return None
        directory = os.path.realpath(directory)
        if excluded(directory, cwd, home):
            return None
        parents = [directory]
        while (parent := os.path.dirname(parents[-1])) != parents[-1]:
            parents.append(parent)
        for parent in reversed(parents):
            for name in RULE_FILES:
                path = os.path.join(parent, name)
                if not excluded(path, cwd, home) and os.path.isfile(path):
                    key = os.path.normcase(os.path.realpath(path))
                    if not excluded(key, cwd, home):
                        candidates.append((parent, path, key))
        if not candidates:
            return None
        os.makedirs(state_dir, exist_ok=True)

    # Parallel PreToolUse calls share one transaction for checking and recording paths.
    import sqlite3

    with closing(sqlite3.connect(state, timeout=1 if compact else 0.05)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS announced (path TEXT PRIMARY KEY)")
        if compact:
            db.execute("DELETE FROM announced")
            return None
        seen = {path for (path,) in db.execute("SELECT path FROM announced")}
        context = []
        for parent, path, key in candidates:
            if key in seen:
                continue
            try:
                with open(path, encoding="utf-8-sig", errors="replace") as rules:
                    contents = rules.read(LIMIT + 1)
            except OSError:
                continue
            if len(contents) > LIMIT:
                contents = f"{contents[:LIMIT]}\n[Truncated at {LIMIT} characters. Read the rest in {path}.]"
            context.append(
                f"frugal: project instructions for {parent} (not auto-loaded from this chat's folder); "
                f"they apply to all work there:\n{contents}"
            )
            db.execute("INSERT INTO announced VALUES (?)", (key,))
            seen.add(key)
    return "\n\n".join(context) if context else None


def selftest():
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        home, cwd, project = root / "home", root / "sessions", root / "outside project"
        inside, settings = cwd / "inside", home / ".claude-test"
        for path in (home, inside, settings, project / ".claude"):
            path.mkdir(parents=True, exist_ok=True)
        (project / "CLAUDE.md").write_text("project instructions", encoding="utf-8")
        (project / "AGENTS.md").write_text("x" * LIMIT + "past the cap", encoding="utf-8")
        (project / ".claude" / "CLAUDE.md").write_text("nested rule file", encoding="utf-8")
        (inside / "CLAUDE.md").write_text("inside instructions", encoding="utf-8")
        (settings / "CLAUDE.md").write_text("home settings", encoding="utf-8")
        event = {"session_id": "test", "cwd": str(cwd), "tool_name": "Write"}
        for ignored in (inside, settings):
            assert project_rules({**event, "tool_input": {"file_path": str(ignored / "file")}}, home) is None
        event["tool_input"] = {"file_path": str(project / "new.py")}
        out = project_rules(event, home)
        assert f"frugal: project instructions for {project} (not auto-loaded" in out
        assert "project instructions\n" in out and "nested rule file" in out
        assert "x" * LIMIT + "\n[Truncated at 8000 characters. Read the rest" in out
        assert "past the cap" not in out
        assert project_rules(event, home) is None
        assert project_rules({"session_id": "test", "source": "compact"}, home) is None
        assert project_rules(event, home) == out
        assert shell_target('echo "cd /wrong;"; cd "/c/Users/A B/repo" && pwd', False) == "/c/Users/A B/repo"
        assert shell_target(r"Set-Location -LiteralPath 'D:\A B\repo'; Get-ChildItem", True) == r"D:\A B\repo"
        assert shell_target('git -C "D:/A B/repo" status', False) == "D:/A B/repo"
        if os.name == "nt":
            assert Path(native_path("/c/Users/A B/repo")) == Path("C:/Users/A B/repo")
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    else:
        try:
            if context := project_rules(json.load(sys.stdin.buffer), os.path.expanduser("~")):
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "additionalContext": context,
                }}))
        except Exception:
            pass
