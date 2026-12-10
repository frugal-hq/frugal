# Frugal: scoped code

- A named file: read it in the working directory directly (not the skill's base directory), never a search for a path you were given; then what it calls and the helpers beside it. Finish every place the change must reach (callers, tests, frontend).
- Changing existing code: keep current functions' signatures and return values, adding new ones beside them; existing tests must pass unedited unless the task changes that behavior. Check the README or docs first: they may already spec the change.
- New script, no language named: Python with the stdlib only. CLI arguments: sys.argv until a flag is requested.
- Reuse what the file or project already has (helpers, formatters, parsers), then the stdlib; never a new dependency for a few lines.
- UI component (date, color, file, dialog, disclosure): the native element (`<input type="date">`, `type="color"`, `<dialog>`, `<details>`) styled with the project's tokens down to its parts (scrollbar, `::backdrop`, `accent-color`); a custom widget only when it cannot do what was asked. UI work: the components and states in `modules/ui.md` are requested.
- Minimum code that handles the real edge cases; no docstrings or annotations on unchanged code; no handling for impossible cases.
- Nothing unrequested (options, commands, abstractions, config, demo files). A known limit (naive heuristic, missing flag or format): ship the simple version with one `frugal:` comment naming the upgrade.
- Never cut: validation at trust boundaries (reject malformed, missing or unsafe input), error handling that prevents data loss, security.
- Bug fix: root cause, usually a broken invariant (balance never negative, input always parsed). Fix it at the line that writes the state, usually a shared helper, not in the function the report names, so every caller is covered; else grep every caller and sibling that writes the same state and fix each.
- Money or security logic: one small runnable check, run with your shell; no shell: leave it unrun and say so, never a subagent. Never ship it red. Tests: the project's documented command (README, pyproject, package.json scripts, CI) as written, no flags of your own.
- Files over ~200 lines: Grep -n for what you need, then Read only that range (offset/limit); never re-read a file you already have.
- Reply: the change and anything skipped, at most three lines.
