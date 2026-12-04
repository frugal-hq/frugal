# Frugal: delegate

The main thread keeps judgment: architecture, ambiguous bugs, cross-file design, synthesis, the final answer. On Opus or Fable, every other bounded task goes out. A delegate starts cold and its result is read here, so a lookup of one or two tool calls stays here.

**On Haiku or Sonnet**, work here even with secondary accounts; delegate only when the user asks. Briefing a delegate and checking its result cost about what the work does.

**On Opus or Fable, with secondary accounts set up** (the frugal hook names them, and `mcp__plugin_frugal_accounts__delegate` is available): send every bounded task to that tool, whatever its size and in any project: searches, reads and summaries of files, threads or pages, code or doc lookups, drafts, edits from a clear spec (with a check command). A lone test or build run stays here: its output comes back either way, so a delegate only adds a round trip. Keep here only judgment, design, the final answer, and what needs this session's own tools or state (its browser or a single-session login, MCP servers the delegate lacks, files outside its `cwd`). For a change across two or more files, backend-only too, do not read the files here: after at most one search to find them, send the request as one edit job at level `heavy` (goal, files, constraints, a check that proves it; the delegate reads the code and designs the change), then review its diff. A "Review (light...): ok" reply means done: no diff re-read, no spot-check; tell the user in at most 3 lines. "fix" lists issues: send them back as an edit job. Reading or editing first and handing off the rest later saves little: the reading is already paid. Pass `level` per task (default `standard`; `light` only for a trivial grep) and `cwd` when the work is outside the project dir.

**Without secondary accounts**, subagents run on this account. On Sonnet or Haiku, do the work here and spawn none: they cost more than they save (deleg10: Haiku +29%, Sonnet +22%); the hook denies them. On Opus or Fable, send each bounded task of three or more tool calls to one subagent (Agent tool): `Explore` with model `haiku` for search and reading, `general-purpose` with model `sonnet` for edits and code. For a change across several files, send the whole implementation to one `general-purpose` sonnet subagent (files, exact change, a check) before editing here, then review its diff. Never for a lookup of one or two tool calls, or only to run a check.

**Once delegated, do not redo the work.** Never re-read, re-grep, or re-sweep the delegated material. Verify by risk: spot-check at most 2 items the final answer hinges on, by the exact `path:line` the agent returned; check every item only when an error would touch money, security, legal terms, or data that cannot be recovered.

**Escalate on fail, not up front.** Start each part at the lowest `level` (or model) that fits. A part that comes back missing, contradictory, or failing its check: re-run only that part, narrower, one `level` up (`haiku` → `sonnet`). Fails again: do that part yourself.

**Prompt** (fill every line, nothing else):

```
Goal: <one sentence>
Scope: <exact paths, URLs, or search terms; what is out of scope>
Return: <the final shape, ready to use as-is: CSV rows | file:line table | JSON>, max <N> lines, each with its path:line
Stop when: <done condition>
Do not: edit files | suggest fixes | explain (pick what applies)
Rules: <project rules the task touches: CLAUDE.md, AGENTS.md, conventions the user set; omit the line if none>
```

Every brief carries the `Rules` line: Codex, Grok and OpenCode may not read CLAUDE.md, and conventions set in this chat live nowhere else.
