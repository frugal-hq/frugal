# Secondary accounts

Other Claude logins, Codex, Grok, Antigravity, OpenCode, and pay-per-token API keys (Gemini among them) can take the bounded work, so the main account's limits last. Set them up with `/frugal:accounts`:

| Command | Needs |
|---|---|
| `add claude <id>` | Its own config in `~/.claude-<id>`, so it never touches the main login |
| `add codex <id>` | The Codex login on this machine |
| `add grok <id>` | A Grok login |
| `add antigravity <id> [--paid]` | A Google account, signed in through Antigravity's `agy` in the browser; `--paid` only on a paid Google plan, since Antigravity collects interactions for training by default |
| `add opencode <id> <provider/model>` | Free models need no login |
| `add api <id> <provider> <model> [--limit <usd> <period>] [--paid]` | An API key on stdin, never argv, for any models.dev provider, run through OpenCode; a Gemini key is provider `google`, and `--paid` (google only) marks a key with billing on, since Google trains on free-tier API traffic |
| `add openrouter <key>` | An OpenRouter key (omit `<key>` to pass it on stdin, out of the process list); id `openrouter`, newest DeepSeek Flash |
| `add deepseek <key>` | A DeepSeek key (stdin if `<key>` is omitted); id `deepseek`, newest DeepSeek Flash |

Accounts that may train on your data (unpaid google keys, unpaid Antigravity, OpenCode Zen models that train) are blocked until `training all` or `training some <id>...` allows them; `training` prints the setting and those accounts, `training off` blocks them again, and Frugal Deck's Settings set the same. Old Gemini CLI accounts with an API key become `google` api accounts on their own.

Frugal Deck reads free, basic and paid plans from `~/.frugal/plans.json`. Frugal checks OpenRouter's key tier and DeepSeek's topped-up balance on use after 24 hours and after quota or credit errors. On errors it keeps the last known plan or defaults to paid. Claude, Codex and Grok use their login (Claude Pro and Codex Plus are basic), OpenCode uses the model ID, and other API keys default to paid. Antigravity and Google keys use `--paid`. A Google key's `429` with `free_tier` overrides that flag until you re-run `add api <id> google <model> --paid`. Use `plan <id> free|basic|paid|auto` to override or restore detection. Free plans take up to `standard` (`light` for free OpenCode), basic up to `heavy`, and paid up to `max`.

`add` installs a missing CLI with `npm install -g` when Node.js is on the PATH (Antigravity with Google's installer), and a second Codex or Grok account gets its own home in `~/.frugal/<kind>-<id>`. `status <id>` and `login-command <id>` print JSON, which Frugal Deck uses to add and sign in every account kind.

With an account set up, the `delegate` tool sends each task to the least-used account, in parallel for independent pieces. Heavy work goes to Codex, then Grok, then Claude, then paid Antigravity, never to OpenCode or API keys. A failed try moves to another account before the task comes back to the chat: after a free or weaker account fails, an untried Claude or Codex account goes next on `heavy`, and an error within 10 seconds does not count as a try. A timed-out try moves up a level, and every try is logged in `~/.frugal/jobs.jsonl`. A task gets only the MCP servers it names, with their read-only tools, on every account kind except Antigravity; a server listed as Claude-only goes only to Claude, and one with a list of account kinds in Frugal Deck only to those kinds. Needs `python` on the PATH; [Frugal Deck](https://github.com/frugal-hq/deck) shows the tasks of each chat.
