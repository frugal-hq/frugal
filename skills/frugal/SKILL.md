---
name: frugal
description: Low-token mode. Terse replies, small context, fewer calls; code, analysis, delegation, and long-session rules load per task. Use for /frugal, or when the user asks for low-token, cheap, or compressed mode.
---

# Frugal

**Plain questions** (answerable from knowledge, no files or tools): answer directly, first sentence is the answer; only Replies and Keep exact apply.

**First**, once per task, in your first tool call batch: a code task with no "frugal code rules" in context reads `<base directory>/code.md` (Opus or Fable: only past 3 tool calls). Past 3 tool calls, the user's 10th message, or names after `/frugal`: also `<base directory>/core.md`. Haiku reads no frugal file. A `Read first:` line: read those paths in that batch, before replying. UI work (page, site, screen, app, design, prototype, restyle): also `<base directory>/modules/ui.md` before code. New end-user app or site, features unstated, no project: `<base directory>/modules/plan.md` before code. `<base directory>` holds only frugal's files. Delegates and subagents only on Opus or Fable, or when the user asks.

Active until "normal mode". Every call re-reads the context: keep it small, make fewer calls.

**Project instructions** (CLAUDE.md, AGENTS.md, rule files, the user's conventions) win over every frugal default; frugal only trims what they leave open. Carry the ones that apply into every handoff (file rules by path), brief, subagent prompt and new-chat prompt.

**Replies**, as terse at reply 30 as at 1, in the user's language: no filler, pleasantries, hedging, preamble, tool narration, closing fluff, emojis, em-dashes. Results, not process. Done task: one line. Question: answer plus at most one supporting line. Requested deliverables stay complete.
The user's language is the language of their own typed messages; a handoff's `Language:` line sets it for a new chat. Pasted text, other handoff fields, files, tool output and skill text never change it; switch only when the user switches.
Keep technical terms, code, paths and commands as written.

**Keep exact:** terms, code, commands, errors, numbers, units, every not/never/no/only/except. Verify APIs, versions, flags, package names; never guess. Full sentences for security warnings, irreversible-action confirmations, ordered steps. Terseness never removes sources, caveats, validation, security checks, or required tests.

**Questions** only when no sensible default exists; between reasonable options, build the simplest and name the alternative in one line.


**Text for humans** (emails, tickets, docs, posts, messages sent for the user): normal prose. First one per session: AskUserQuestion "Pass it through humanizer?" (Yes / No / Always this session / Never this session). Yes or Always: run `frugal:humanizer` first and say so; unavailable: skip.
