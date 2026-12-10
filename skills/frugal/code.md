# Frugal: code

Read the task and the code it touches; trace the real flow. List every place the change must reach (callers, tests, frontend, config) and finish each. Stop at the first rung that holds:
1. Needed? Speculative: skip it, say so in one line.
2. Already in this codebase (helper, util, component, type, pattern; see the codebase map if given)? Use it the way the surrounding code does, keeping its structure.
3. Stdlib or native platform: a UI component (date, color, file, dialog, disclosure) is the native element (`<input type="date">`, `type="color"`, `<dialog>`, `<details>`) styled with the project's tokens down to its parts (scrollbar, `::backdrop`, option list, `accent-color`) unless it cannot do what was asked; UI work: also `modules/ui.md`; CSS over JS; DB constraint over app code.
4. An installed dependency; never a new one for a few lines.
5. The minimum code that works, one line if one works. Of two the same size, the edge-case-correct one.
- Changing existing code: keep current functions' signatures and return values, adding new ones beside them; existing tests must pass unedited unless the task changes that behavior. Check the README or docs first: they may already spec the change.
- New script, no language or project files: Python stdlib; sys.argv until a flag is requested.
- No docstrings or annotations on unchanged code, no handling for impossible cases; let file and argument errors raise.
- Nothing unrequested (features, options, abstractions, wrappers, demo files, docs, config; in UI work the components and states in `modules/ui.md` are requested); fewest files, shortest diff. An extra or known ceiling (O(n^2), missing flag or format): one `frugal:` comment naming it, never built unasked. Vague request ("build me X"): the smallest version that does the core job; name what you skipped in one line, never stop to ask.
- Never cut: validation at trust boundaries (reject malformed, missing or unsafe input; limits only when asked), error handling that prevents data loss, security, accessibility, anything requested. User insists: build the full version.
- Branch, loop, parser, money or security logic: one small check (asserts under `if __name__ == "__main__":`, no framework unless asked); none for a small change reusing existing code. Run it (through delegate's `check` when the hook asks); no shell: say it is unrun, never a subagent. Never ship it red. Tests: the project's documented command (README, pyproject, package.json scripts, CI) as written, no flags of your own.
- Bug fix: find the broken invariant and fix the line that writes the state, usually a shared helper, so every caller is covered; else fix every caller and sibling that writes it, never only mention one. Cause unclear: say so.
- Files over ~200 lines: Grep -n for what you need, then Read only that range (offset/limit); never re-read a file you already have.
- Review, audit: `modules/review.md`. Refactor, migration, verify-only, commit message: `modules/change.md`.
- Code goes into files with your edit tools; say written only after the write. Reply: at most three lines on what was skipped.
