<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/frugal-mark-amber.svg">
    <img src="docs/brand/frugal-mark.svg" alt="frugal logo" width="96">
  </picture>
</p>

<h1 align="center">frugal</h1>

<p align="center">A low-token working mode for Claude Code.</p>

<p align="center">
  <a href="#versions"><img src="https://img.shields.io/badge/version-1.1.7-blue" alt="Version 1.1.7"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/frugal-hq/frugal" alt="License: MIT"></a>
  <a href="#install"><img src="https://img.shields.io/badge/Claude%20Code-plugin-D97757" alt="Claude Code plugin"></a>
</p>

frugal makes Claude Code spend fewer tokens on the same work. Type `/frugal` once and it stays on for the rest of the session.

Most of what a session costs is input: every call re-reads the system prompt, the history, and every file and tool result so far. frugal keeps that context small, makes fewer calls and keeps replies short. On Opus it can also hand larger changes to other accounts you own, so your main account's limits last longer.

## Install

In Claude Code:

```
/plugin marketplace add frugal-hq/frugal
/plugin install frugal@frugal
```

Open a new session and type `/frugal`. Say `normal mode` to turn it off.

<details>
<summary>Let another agent install it (Codex, Cursor, Cowork, ...)</summary>

Paste this into the agent:

```text
Install the frugal plugin from https://github.com/frugal-hq/frugal for me.

1. If you are Claude Code: run `claude plugin marketplace add frugal-hq/frugal`, then `claude plugin install frugal@frugal`. Tell me to start a new session and type /frugal.
2. Otherwise, if you support Agent Skills (folders containing a SKILL.md): clone the repo to a temporary folder and copy every folder under skills/ into your user skills directory. Tell me how to invoke the frugal skill.
3. Otherwise: add the text of skills/frugal/SKILL.md without its front matter, then skills/frugal/core.md and skills/frugal/code.md, to your persistent instructions file (for example AGENTS.md) and tell me which file you changed.

Change nothing else. If the caveman or ponytail plugins are enabled, tell me, but do not disable them yourself.
```

Outside Claude Code only the rules install: no subagents, hooks, or secondary accounts.

</details>

frugal covers what caveman and ponytail do. If they are enabled, disable them: their rules are added to every call.

## What it does

- **Loads only what a task needs.** It starts with a 3KB skill. Rules for code, reviews, delegation and long sessions load when a task calls for them.
- **Short replies, exact facts.** No filler. Names, numbers and versions stay exact and get checked instead of guessed.
- **Small code that keeps quality.** It reuses what the project has, fixes the root cause and adds one runnable check. Validation, security, accessibility and error handling that prevents data loss are never cut.
- **Other accounts for larger changes.** On Opus with [secondary accounts](#secondary-accounts), a delegate reads the code and writes a multi-file change, and the main thread reviews the diff.
- **Session handoffs.** Past 150k tokens of context it stops at a natural break and gives you a block to paste into a new chat.
- **Project instructions.** A hook loads project `CLAUDE.md`, `AGENTS.md`, and `.claude/CLAUDE.md` when tools target projects outside the session folder, and reloads them after compaction.
- **Extras.** A humanizer for text people read, and a `commits` skill that follows your repo's commit style.

## Results

All charts put plain Claude Code at 100%, so lower is better.

### Against Claude Code, caveman and ponytail

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/tools-1.0.0-dark.svg">
  <img src="docs/charts/tools-1.0.0-light.svg" alt="Cost per run, plain Claude Code = 100%. Haiku 5.5: caveman 106% (estimate), ponytail 76%, frugal 76%. Sonnet 5.5: caveman 124%, ponytail 90%, frugal 89%. Opus 5.5: caveman 115% (estimate), ponytail 62%, frugal 58%" width="720">
</picture>

On ponytail's own benchmark, frugal cost less per run than plain Claude Code on every model: 24% less on Haiku, 11% less on Sonnet and 42% less on Opus. It also wrote about half the code and finished sooner. caveman cost more; it never ran on Haiku 5.5 or Opus, so those columns are estimates.

<details>
<summary><b>📊 See each model: cost, output tokens, lines of code and time</b></summary>

#### Haiku 5.5

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/tools-haiku-1.0.0-dark.svg">
  <img src="docs/charts/tools-haiku-1.0.0-light.svg" alt="Haiku 5.5, plain Claude Code = 100%. Cost: caveman 106% (estimate), ponytail 76%, frugal 76%. Output tokens: 86%, 63%, 60%. Lines of code: 86%, 48%, 49%. Time: 89%, 69%, 68%" width="720">
</picture>

On Haiku 5.5, frugal cost 24% less than plain Claude Code, used 40% fewer output tokens, wrote 49% of the code and took 68% of the time.

#### Sonnet 5.5

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/tools-sonnet-1.0.0-dark.svg">
  <img src="docs/charts/tools-sonnet-1.0.0-light.svg" alt="Sonnet 5.5, plain Claude Code = 100%. Cost: caveman 124%, ponytail 90%, frugal 89%. Output tokens: 99%, 66%, 53%. Lines of code: 94%, 54%, 58%. Time: 97%, 72%, 67%" width="720">
</picture>

On Sonnet 5.5, frugal cost 11% less, used 47% fewer output tokens, wrote 58% of the code and took 67% of the time. This is the 1.0.0 release, measured in a later batch than the other three tools.

#### Opus 5.5

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/tools-opus-1.0.0-dark.svg">
  <img src="docs/charts/tools-opus-1.0.0-light.svg" alt="Opus 5.5, 8 tasks, plain Claude Code = 100%. Cost: caveman 115% (estimate), ponytail 62%, frugal 58%. Output tokens: 92%, 46%, 37%. Lines of code: 90%, 41%, 41%. Time: 93%, 54%, 46%" width="720">
</picture>

On Opus, measured on 8 of the 39 tasks, frugal cut cost by 42%, output tokens by 63%, lines by 59% and time by 54%.

</details>

### Opus with and without secondary accounts

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/accounts-1.0.0-dark.svg">
  <img src="docs/charts/accounts-1.0.0-light.svg" alt="Opus 5.5, 10 larger tasks, cost per run, plain Claude Code = 100%. ponytail 83%, frugal alone 82%, frugal with secondary accounts: main account 46%, plus 38% on the secondary account, 84% total" width="720">
</picture>

On ten larger tasks that touch several files, frugal passed every run. On its own it saves about what ponytail saves. When secondary accounts do the reading and writing, the main account pays 54% less than plain Claude Code. The striped part of that column is what the secondary account paid. Both accounts together came to 84%, close to frugal alone, so what you gain is room in the main account's limits.

Short one-off tasks cost 7 to 10% more with frugal: loading it adds tokens that a 3-call task cannot win back. [BENCHMARKS.md](BENCHMARKS.md#the-readme-charts) explains how each chart was measured, with every batch and per-task table.

## Secondary accounts

Other logins you own (Claude, Codex, Grok, Antigravity, OpenCode) and pay-per-token API keys can take frugal's bounded work, so your main account's limits last longer. Add them with `/frugal:accounts`, for example `add codex <id>` or `add claude <id>`.

Heavy work goes to Codex, Grok, Claude or paid Antigravity accounts; OpenCode models and API keys take only lighter work. Each account gets only the levels its plan can carry: free plans take light and standard work, and Claude Pro or ChatGPT Plus take everything but max. Accounts that may train on your data stay blocked until you allow them. [docs/ACCOUNTS.md](docs/ACCOUNTS.md) lists every command, how accounts are picked and the training settings. Needs `python` on the PATH; [Frugal Deck](https://github.com/frugal-hq/deck) shows each chat's delegated tasks.

## Versions

### 1.1.7

The sign-in notice for secondary accounts is easier to read and stays out of Frugal Deck.

- The band above the prompt is in the warning color with the account name in bold. Its options sit on a second line: `1: Sign in`, `2: Hide in this chat` and `3: Hide everywhere`.
- Inside Frugal Deck neither the band nor the chat message shows: the Deck has its own notice beside New chat.

### 1.1.6

Designs come with the whole component kit, not only the page.

- New `modules/ui.md`: buttons with every state, form controls, tooltips, menus, modals, toasts, tabs, styled scrollbars and loading, empty and error states are part of a UI request, not extras. Native elements are styled with the design tokens down to their parts.
- The code rules no longer read "native element" as "unstyled": `code.md` and `code-lite.md` point UI work to the new module, and a hook loads it on UI or design prompts in English and Spanish.

### 1.1.5

Less waiting and fewer tokens in every chat, and corrections that carry over to later chats.

- Shell commands no longer wait 2 s on an idle PC. The performance gate counted frugal's own hooks, which run in parallel, as busy shells; in one chat 8 of 11 Bash commands waited.
- The prompt to hand a multi-file change to a delegate no longer appears on shell commands or the first file read. It comes on the second source file read and quotes at most 200 characters of the request.
- A secondary account that needs login is shown to you, not the model, once per chat. `/frugal:accounts dismiss <id>` hides it in this chat or in all chats, and `notice list --json` lists them for Frugal Deck.
- The band above the prompt follows the chat language (English or Spanish). Click or press 1-3 to sign in, hide in this chat, or hide everywhere. Without mods, `systemMessage` is the fallback.
- A model does not learn from corrections; only what stays in its context holds. When your message corrects how it works ("I told you", "from now on", "te dije"), it is asked to save that as one short feedback memory, so later chats keep it.
- `MEMORY.md` loads into every chat. On the first message, an index over 40 lines or 5000 characters gets a reminder to merge duplicates and drop stale entries.
- The plan module researches 3-5 similar products on the web before the interview and asks for 1-3 examples you like.
- `python accounts/server.py selftest` passes with `FRUGAL_ONLY` or `FRUGAL_ROLES` set.

<details>
<summary>Older versions</summary>

**1.1.4**: Chats keep the user's language and the project's rules, also after a handoff. Measured on 268 chats since December 5: 46 of 76 handoffs were written in English, even though 80 of the chats were in Spanish, and chats that started from them switched to English.
- Replies follow the language of the user's own messages. Pasted text, files and tool output in another language no longer change it.
- Handoff blocks write their contents in the chat's language and carry a `Language:` line. A new chat started from one replies in that language.
- A handoff names the project's `CLAUDE.md` and `AGENTS.md` by path instead of copying their rules. Handoffs had a median of 429 words.
- A new hook loads a project's `CLAUDE.md`, `AGENTS.md` and `.claude/CLAUDE.md` the first time a tool works in that project from a chat opened in another folder, and again after compaction. Claude Code only loads them from the chat's own folder.
- A delegate whose usage limit is reached, or whose login expired (`401`), is set aside for every kind of job instead of being picked again.
- A delegate call with a folder that does not exist returns an error naming it instead of crashing.
- Three short rules for Monitor, background and Windows shell commands, from the tool errors seen most often.

**1.1.3**: Frugal detects more account plans by itself and adds OpenRouter and DeepSeek keys with one command. It also fixes three ways delegated jobs failed.
- Grok's plan comes from `~/.grok/settings_cache.json`. Claude, Codex and Grok plans update when you sign in again.
- Frugal checks whether an OpenRouter key is on the free tier and whether a DeepSeek key has a topped-up balance, once a day and after a quota or credit error. A failed check keeps the last known plan.
- A Google key that hits a free-tier `429` counts as free until you add it again with `--paid`.
- `add openrouter` and `add deepseek` add a key under the provider's name on the newest DeepSeek Flash. A free OpenRouter key gets a free model.
- Frugal Deck shows the plans, which frugal writes to `~/.frugal/plans.json`.
- Reviews skip free OpenCode models, which timed out on all 9 of their reviews since December 1. A review that fails with an error, rather than a timeout, goes to the next account.
- An edit that runs out of time after changing files now runs its check. If the check passes, the edit is done and gets its review instead of coming back untested.
- A job whose process exited while it was still marked running is logged as `lost`. It no longer shows as running or counts toward an account's success rate.

**1.1.2**: Delegated edits take fewer turns, and a delegate that changed nothing is no longer marked done.
- `Review (light, <id>): ok` closes the job. The chat skips the spot-check of the diff and answers in at most 3 lines.
- An edit job without a check that changes no file counts as a failed try, and the next account takes it. If it has a passing check, the reply says no file changed and no review runs.
- Delegates are told not to install packages unless the task asks, and to say so when a check needs missing dependencies.
- Free accounts get reviews last, after a free OpenCode model ran out its 180 seconds reviewing a large edit.
- If the chat cancels a call during its review, the finished edit still counts as done.
- On ten larger tasks with Opus and every delegate on one Max account, 1.1.2 passed 20/20 and cost the main account 0.144 USD per run, against 0.177 for 1.1.0. That is 17% less, and it was cheaper on 9 of the 10 tasks.
- Correction to 1.1.1: its figures included runs where Claude Code moved a delegate call to the background after 120 seconds, so the run ended before the review. Without those runs, 1.1.1 saved 7.5% on nine of the ten tasks, and the three multi-file tasks showed no saving.

**1.1.1**: Each finished delegated edit gets a cheap second look, so Opus re-reads fewer diffs.
- After a delegated edit passes its check, a read-only `light` job reviews its diff within 180 seconds, on another account when one is ready. The reply ends with `Review (light, <id>): ok`, or `fix` and up to 10 issues. A review that fails says `Review: skipped` and never changes the edit's result.
- Free OpenCode models take only light work: since 2026-12-01 they finished 0 of 7 real edits.
- On ten larger tasks with Opus and every delegate on one Max account, a build with the review passed 20/20 and cost the main account 0.159 USD per run, against 0.177 for 1.1.0 and 0.184 for 1.0.0. On three multi-file tasks it passed 6/6 at 0.188 USD, against 0.206 (corrected under 1.1.2).

**1.1.0**: Delegated work lands on an account that can finish it more often, and each account gets only the work its plan can carry.
- A failed delegate tries the other accounts before it hands the task back to the chat. A quick provider error, or a failure on a free or weaker account, does not use up one of the three tries.
- Each account has a plan, free, basic or paid, read from its login or set with `plan <id> free|basic|paid|auto`. Free plans take light and standard work; basic plans (Claude Pro, ChatGPT Plus) take everything but max.
- Antigravity gets the brief as an argument. agy 1.5.21 ignored it on stdin, so its jobs ran with no task.
- A timed-out job's list of changed files skips dependency folders such as `node_modules` and `.pnpm-store`.
- On ten larger tasks with Opus and every delegate on one Max account, a build with the retry and Antigravity fixes passed 20/20 and cost the main account 0.177 USD per run, against 0.184 for 1.0.0.

**1.0.0**: Larger changes on Opus go to another account, and every model starts with a map of the project.
- The first message in a project gets the code rules and a map of the codebase, so reusing code costs no search.
- On Opus with secondary accounts, a change across two or more files goes to a delegate, which reads the code and writes the change; the main thread reviews the diff.
- Haiku and Sonnet work alone: subagents on the same account cost them 14 to 29% more.
- Shorter rules, with a new `plan` module for new apps whose features are unstated.
- On ten larger tasks frugal passed every Haiku and Opus run, and with secondary accounts Opus cost the main account 54% less than plain Claude Code.

**0.32.0**: You can now delegate work to pay-per-token API keys, with optional spending limits.
- `add api <id> <provider> <model>` adds a key for any provider in the models.dev catalog, run through OpenCode.
- An optional `--limit <usd> <day|week|month|quarter|year>` stops delegation to a key once its spend reaches it.
- Existing Gemini accounts become API key accounts on provider `google`, since the Gemini CLI kind is gone.
- Model training is now allowed per account with `training off|all|some <id>...`.

**0.31.2**: Accounts are now chosen by rank, and you can set your own order.
- The recommended rank sorts accounts by success over the last 30 days, then by account kind.
- A custom rank set in Frugal Deck puts your order first.
- Work still spreads across idle accounts, with higher-ranked ones taking more of it.
- `ranking` prints the order with each account's tries and success rate.

**0.31.1**: Google's Antigravity CLI is now a supported account kind.
- `add antigravity <id> [--paid]` signs each account in with Google, in its own home folder.
- These accounts stay blocked until `opencode-training on` or `--paid`, since Antigravity collects interactions for training by default.
- `add gemini --google` is gone and now points you to `add antigravity`.

**0.31.0**: A new performance command limits how heavily a chat uses your computer.
- `/frugal:performance` offers light, balanced (the default) and performance modes.
- Light and balanced limits can make the next shell command wait its turn, at most 10 minutes.
- `perf reap` lists processes left by closed chats and ends them only with `--kill`.
- A chat that ignores the delegation note gets stopped once per prompt; repeating the call goes through.

**0.30.4**: Failed or slow delegate jobs now explain more clearly what went wrong.
- Each failed job in `jobs.jsonl` names its cause: `account`, `env`, `brief`, `code` or `frugal`.
- A `run` check past its time limit is reported as stopped unfinished, with a hint on what to do.
- Delegate commands longer than cmd.exe's 8,191 characters no longer fail with "The command line is too long."

**0.30.3**: Heavy delegated work now reaches idle accounts first.
- Heavy and max work tries Codex, then Grok, then Claude among idle accounts.
- A Claude account at its 5-hour limit now sits out until the reset time its message gives.
- Gemini accounts can sign in with Google using `add gemini <id> --google` instead of an API key.

**0.30.2**: Chats now get clearer advice when delegation is skipped or keeps failing.
- Running more than 8 shell commands in a prompt without delegating now shows a one-line note.
- Chats in C:\Windows\System32 are told to pass `cwd` on every `delegate` call.
- When two accounts fail a check the same way, the reply says to fix the check or the brief.

**0.30.1**: Delegation stays available even when you have many MCP servers.
- `delegate` is always loaded, so tool search no longer hides it.
- When no account can try a task, the reply explains why, including each fitting account's state.

**0.30.0**: Delegates can now use your session's MCP servers with read-only tools.
- Every account kind except Gemini reaches these servers, and `mcp_kinds` can limit a server to certain kinds.
- Servers marked "Delegates only" in Frugal Deck stay out of chats, saving context there.
- `add` installs a missing CLI with npm, and new Gemini accounts take the API key on stdin.
- When a check fails, the next account keeps the previous changes instead of redoing them.

**0.29.0**: Delegated tasks get more time and recover more sensibly from failures.
- A delegated `run` check now gets 10, 20 or 30 minutes by level instead of 5.
- After a failure another provider goes first, and a timeout moves the next try up to heavy.
- Stopped Docker Desktop is reported as a machine problem, so you don't mistake it for a failed test.
- The context notice repeats every 50k tokens past 150k.

**0.28.6**: Every failed try of a delegated job is now recorded.
- `jobs.jsonl` lists each failure under `failures` with its account, model, exit code, seconds and reason.
- Frugal Deck shows all of them, while the reply still names only the last one.

**0.28.5**: Edit delegates on Windows no longer hang before they start.
- An `edit` delegate stayed blocked until the next request from Claude Code arrived, and this is fixed.

**0.28.4**: Hung delegate jobs are now easier to find and diagnose.
- Running jobs log their process id in `jobs.jsonl`.
- When a job times out or is cancelled, the end of its stderr is logged.

**0.28.3**: A lost handoff notice is now sent again.
- If Claude Code drops the notice sent every 150k tokens of context, it returns on your next message.

**0.28.2**: Failed checks and background commands are now handled correctly.
- A `run` delegate with a failing check is logged as failed, even if its agent says it is done.
- The tool description now says a `run` executes only `check`, never the task.
- Background Bash commands are no longer sent to `delegate`, which would end them at its timeout.

**0.28.1**: Frugal Deck now shows who is running each task while it runs.
- `delegate` logs the account and model as soon as one takes a task.
- If another account takes over after a failed try, that is logged too.

**0.28.0**: A new commit skill arrives, and delegates get better access to Frugal Deck tools.
- The `commits` skill follows your repo's convention first, otherwise it asks to opt into frugal's style.
- It shows a plan before each commit and push.
- In a Frugal Deck chat, `delegate` hands tasks the MCP servers that chat has, within account allow and deny lists.
- Long edit briefs over 2,500 characters with no level now run on heavy.

**0.27.11**: Delegate jobs now record token use for Frugal Deck's tasks panel.
- Each job in `~/.frugal/jobs.jsonl` logs its level and reported tokens, including cache reads.
- Grok and OpenCode now answer in JSON, so their tokens and cost can be read.

**0.27.10**: Handoff sessions now read their listed files before doing anything else.
- Files on the `Read first:` line are read in the first batch of tool calls, before any reply.

**0.27.9**: Cancelling a delegated task now actually stops it, and calls run in parallel.
- A cancelled call kills its agents instead of retrying on other accounts.
- Pings, cancels and parallel calls no longer wait for the call already running.
- Progress updates are sent while `delegate` runs.

**0.27.8**: Heavy delegated work now goes to Claude secondary accounts first.
- Heavy and max work goes to Claude secondaries first, then Codex, then Grok.
- Free OpenCode models now take only light and standard work.

**0.27.7**: Delegation is more forgiving about how requests are written.
- `delegate` accepts the brief as `task`, `brief` or `prompt`, and a `run` needs only its `check`.
- The heavy-command note no longer asks for "a brief".
- Edits to session memory, plans, settings and scratchpad no longer count toward the edit budget.

**0.27.6**: frugal now nudges chats to delegate after several edits.
- The fourth edit in a prompt without delegation is sent to `delegate` once, as kind `edit`.
- Calling it again lets the edit through.

**0.27.5**: Fewer harmless commands are mistaken for heavy runs.
- Quoted text, Gradle file and folder names, and lookups like `which tsc` no longer count as runs.
- On 4,874 real commands, it cut 29 false positives and lost no real run.
- A piped check now notes that its exit code is the last stage's.

**0.27.4**: MCP servers behind Cloudflare's browser check no longer block delegates.
- MCP tools are now listed with a `frugal` user agent, which avoids error 1010 refusals.

**0.27.3**: Delegation now picks safer working folders and copes better with slow MCP servers.
- Without `cwd`, `delegate` runs in the folder its check starts with `cd` into.
- It refuses to run under `C:\Windows`, where no secondary account can write.
- A server that cannot list tools is asked twice, then its last listed tools are used.

**0.27.2**: You can now follow each delegated task in Frugal Deck.
- Every delegated brief adds lines to `~/.frugal/jobs.jsonl` when it starts and ends.
- Each record covers session, account, model, outcome, and cost for Claude accounts.
- Frugal Deck shows them in the chat's details panel.

**0.27.1**: All subagents in a parallel batch now get the same delegation advice.
- With secondary accounts, each subagent brief goes to `delegate` once.
- A second call with the same brief goes through.

**0.27.0**: Delegation now covers more tasks, with or without secondary accounts.
- Without secondary accounts, bounded tasks of three or more tool calls go to the cheapest fitting subagent.
- With them, a sixth read or search in a prompt runs, with a note to delegate the rest.
- Delegates get this session's MCP login and only read-only tools, so no account logs in twice.

**0.26.1**: Handoffs now carry more of your project's context and rules.
- The handoff block has a `Read first:` line with up to 3 paths.
- A `Project:` line keeps important details about the project, even past the word limit.
- Your project instructions, such as CLAUDE.md, win over frugal's defaults and carry into delegated briefs.

**0.26.0**: Grok and OpenCode accounts can now take delegated work.
- OpenCode models that may train are blocked unless `opencode-training` is on.
- Adding or logging in an account verifies its email before it joins the pool.
- With `claude_only_mcp`, chosen MCP servers stay with Claude.

**0.25.3**: Delegate checks now run in bash and report real results.
- The `check` runs in bash (Git Bash on Windows) instead of cmd.exe.
- With kind `run`, it runs once before any agent, and you get its real exit code and output.
- A check that cannot run answers "Do it here".

**0.25.2**: Parallel sessions and delegated commands are now safer.
- Delegated commands no longer inherit the MCP server's stdin.
- Frugal's files are locked before parallel sessions write them.
- Session state older than a week is removed.

**0.25.1**: Heads-up checks now use less of your accounts' capacity.
- They use the light level and stop after 8 per session.

**0.25.0**: Claude Desktop now shows heads-up notes from a side agent.
- The side agent runs on a secondary account.
- Use `/frugal:heads-up` to turn the notes off.

**0.24.1**: Timed-out delegate runs no longer hang on Windows.
- A delegated run or check that times out now has its whole process tree killed.

**0.24.0**: Handoffs now depend on context size.
- A handoff comes every 150k tokens, replacing the message count.
- Pasting a handoff loads frugal.
- The session hook now reads the whole prompt and survives a plugin reinstall.

**0.23.0**: Delegated runs now follow frugal's guidance.
- Delegated Claude runs load frugal, and Codex runs get its core rules.

**0.22.2**: The main session can now read what an edit needs.
- Explorations are handed off after three reads.

**0.22.1**: Logged-out secondary accounts are now easy to spot and fix.
- A logged-out account leaves the pool.
- Every prompt names the command to sign it in again.

**0.22.0**: Secondary accounts now take on every bounded task.
- Delegated work uses the standard level by default.
- Explorations are handed off after two reads.
- Delegated Claude edits can now run commands, and `delegate` takes a working directory.

**0.21.0 to 0.21.1**: Secondary Claude and Codex accounts can now take delegated work.
- The plugin handles this with its own MCP server, hooks and `/frugal:accounts`.
- Commands for frugal-mod have left the plugin.

**0.20.0**: Commands for the experimental frugal-mod were added.
- These frugal-mod commands were later removed in 0.21.1.

**0.18.5**: The worker subagent now uses your session's model by default.
- `frugal-worker` runs on the session model unless a cheaper one is passed.

**0.18.4**: frugal writes leaner code that sticks to what you asked for.
- Unrequested features, commands, options and limits stay out of new code.
- Bad input is rejected at trust boundaries, with size or rate limits only when asked.
- On 25 tasks, it wrote 8% fewer lines on Sonnet than 0.18.3.
- Cost fell 2.8% on Sonnet and 4.4% on Haiku, with every safety check passed.

**0.18.3**: frugal now writes code into files, not only into its reply.
- Code goes in through edit tools, and a file counts as written only after that call succeeds.
- On Sonnet (39 tasks), it cost 3.4% less than ponytail with every check passed.

**0.18.2**: Bug fixes now address shared code and related copies of the same bug.
- A guard goes in the shared helper, even if the report names another function.
- A sibling with the same bug gets fixed instead of only mentioned.
- On Haiku, `trace-transfer` passed 14 of 18 runs against 9 of 18 for 0.17.0.

**0.18.1**: Two code rules were narrowed in scope.
- The ceiling rule now covers only new code, so bug fixes are excluded.
- The error rule covers only CLI scripts, after one Haiku run left a `null` body unguarded.

**0.18.0**: frugal now ships simpler versions and notes their limits in the code.
- A known limit ships as the simple version, with a `frugal:` comment naming the upgrade.
- CLI input stays on `sys.argv` until you ask for a flag.
- On ponytail's harness, it wrote 17% fewer lines on Sonnet and Opus, with safety unchanged.

**0.17.0**: Requested code and new scripts now follow clearer defaults.
- Code you ask for goes in a file in the working directory.
- New scripts with no language named are Python using the stdlib.
- On ponytail's harness (Haiku 4.5, 39 tasks), it cost 13% less than ponytail and passed all correctness checks.

**0.16.0**: Plain questions now get a direct answer.
- This cut Opus's output on caveman's eval by a third.

**0.15.0**: frugal now suggests which model and effort fit each task.
- It suggests a subagent for bounded work, or a prompt for a new chat otherwise.
- New `review` and `compress` modules were added.
- Usage totals are now shown in the CLI.
- The session hook ignores background-task notifications.

**0.14.0**: frugal now loads its session rules later and stops asking so often.
- A hook loads the session rules at the 10th message.
- Instead of stopping to ask, frugal builds the default.
- Benchmarks showed it 6% cheaper than plain Claude Code on Opus 5.5, with the same pass rate.

**0.13.0**: Code rules now load only for code tasks.
- The rules live in `code.md`, read with `core.md`.

**0.12.0**: The core rules now open with a direct read instruction.
- Haiku follows this instruction.
- Code essentials are always on.
- Delegated parts are checked based on risk and escalated only on failure.

**0.11.0, 0.11.1**: Frugal's always-on core became small.
- `core.md` and modules load only for tasks over 3 tool calls or from the 10th message.

**0.10.0**: Delegation is now more limited.
- Only large inputs are delegated, and delegated work is never redone.

**0.9.0**: Writing now avoids telltale AI patterns.
- A rule against AI tells is always on.
- The humanizer gained patterns 26 to 30 and a scoring step.

**0.8.0, 0.8.1**: Setup was simplified.
- The `tight` profile was removed.
- Modules are read by path instead of being listed as skills.

**0.7.0 to 0.7.2**: frugal became a plugin for the first time.
- It brought per-task modules and delegation to haiku and sonnet subagents.
- Session handoff arrived, plus an experimental `tight` profile.

**0.3.0 to 0.6.0**: frugal started working on its own, with modular skills.
- Neither caveman nor ponytail is needed anymore.
- The humanizer is opt-in.

**0.2.0**: Each message is now sorted into light or heavy work.
- The coding and analysis profiles were dropped.

**0.1.0, 0.1.1**: The first version was a single skill built on caveman and ponytail.
- It ran them at `ultra` with task profiles.
- In benchmarks, this was the most expensive setup.

</details>

Full notes for every version are in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## Contributing

Bug reports, feature requests, questions, benchmark results and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licenses

frugal is MIT (see `LICENSE`). `humanizer` keeps its own MIT `LICENSE` file in its folder. `bench/ponytail_agentic` is ponytail's benchmark, MIT (see `LICENSE.ponytail`).
