# Contributing to frugal

frugal exists to keep Claude Code's context small, so changes that add tokens to every session need a reason and numbers. Issues and pull requests go to [frugal-hq/frugal](https://github.com/frugal-hq/frugal).

## Report a bug

[Open a bug report](https://github.com/frugal-hq/frugal/issues/new?template=bug_report.yml). Give the frugal version (`version` in the installed plugin's `.claude-plugin/plugin.json`), `claude --version`, the model, your OS, which part broke (skill, hooks, accounts-delegate, bench) and a minimal repro. Remove emails, keys, tokens, account names and local usernames. For secondary accounts, name the provider kind only.

## Request a feature

[Open a feature request](https://github.com/frugal-hq/frugal/issues/new?template=feature_request.yml). Say what is costly today, what you propose, and whether it adds tokens or context.

## Ask a question

[Open a question](https://github.com/frugal-hq/frugal/issues/new?template=question.yml) after checking the [README](README.md) and [docs/ACCOUNTS.md](docs/ACCOUNTS.md).

## Submit a benchmark

[Open a benchmark issue](https://github.com/frugal-hq/frugal/issues/new?template=benchmark.yml). The form mirrors what [BENCHMARKS.md](BENCHMARKS.md) reports: frugal version and commit, model, script (`bench/ponytail_agentic/run.py`, `bench/bench.py` or `bench/caveman_eval.py`), task set, arms, runs per arm, passed, cost per run against a baseline, output tokens, lines of code, time, the raw `results.json` and the exact command.

Arms are only compared within one batch. Do not rerun an arm that already has results for the same code, and do not run caveman.

## Open a pull request

1. Fork, then branch from `main`.
2. Make one change per commit, in the commit format below.
3. Run the tests that match what you touched:
   - `python accounts/server.py selftest` for `accounts/`
   - `python bench/hook_test.py` for `hooks/session_count.py`
   - `python bench/ponytail_agentic/run.py --selftest` for the scorers (no API, no spend)
4. Update the README, `docs/ACCOUNTS.md` or the skill files when behavior changes.
5. Open the PR. The template lists the checks. If you claim a token or cost change, attach the benchmark numbers.

## Commit format

Conventional Commits: `type(scope): subject`, with any fitting type (`feat`, `fix`, `docs`, `chore`, `refactor`, `perf`, `test`, `build`, `ci`, `style`, `revert`) and an optional scope. One line, about 3 to 6 words after the prefix, imperative, no body, no `Co-Authored-By` or other trailers. One change per commit.

```
fix(accounts): retry reviews after account failures
feat(accounts): add OpenRouter and DeepSeek
test(bench): keep delegate calls in turn
```

## Versioning

frugal uses semver (MAJOR.MINOR.PATCH). Maintainers choose the bump when they cut a release.

Version bumps are release work for maintainers. If your PR is a release, the version lives in:

- `.claude-plugin/plugin.json` (`version`)
- `README.md` (the badge and the `## Versions` section)
- `docs/CHANGELOG.md`

Commit in this order:

1. `chore: bump version to X.Y.Z`
2. `docs: describe X.Y.Z`
3. The features and fixes, one commit each.

`docs/CHANGELOG.md` has one bullet per version, newest first, in the form `- **X.Y.Z**: what changed, with the numbers that back it.` The README's `## Versions` section keeps a short summary of the same version.

## Let Claude file it for you

Paste one of these into Claude Code. Neither prompt files or pushes anything until you say yes. Both need the [GitHub CLI](https://cli.github.com/) signed in (`gh auth status`).

### File an issue

```text
I want to file an issue on frugal-hq/frugal.

1. If I have not said whether it is a bug, a feature request, a question or a benchmark result, ask me which.
2. Collect the versions yourself: the frugal version from `version` in the installed plugin's `.claude-plugin/plugin.json`, `claude --version`, and my OS. Do not ask me for these.
3. Read the matching template in .github/ISSUE_TEMPLATE/ of frugal-hq/frugal (bug_report.yml, feature_request.yml, question.yml or benchmark.yml; use `gh api repos/frugal-hq/frugal/contents/.github/ISSUE_TEMPLATE/<file>` or a clone). Fill every field as a markdown body, one heading per field label, in the template's order. Ask me only for what you cannot find.
4. Strip emails, tokens, API keys, account names and local usernames (including in file paths) from the whole body. For secondary accounts, give provider kinds only.
5. Show me the title, the label and the full draft, then stop and wait for my OK. Never file anything without my explicit OK.
6. After my OK, save the body to a file in the system temp folder and run:
   gh issue create --repo frugal-hq/frugal --title "<title>" --label "<bug|enhancement|question|benchmark>" --body-file <file>
   Then give me the issue URL.
```

### Open a pull request

```text
I want to open a pull request on frugal-hq/frugal.

1. Branch from an up-to-date main of my fork or clone of frugal-hq/frugal. Never work on main.
2. Commit in the repo format: Conventional Commits, one line of about 3 to 6 words after the prefix, imperative, no body, no Co-Authored-By or other trailers, one change per commit. Read CONTRIBUTING.md for the examples. Do not bump the version or edit docs/CHANGELOG.md unless this is a release, and then in this order: `chore: bump version to X.Y.Z`, `docs: describe X.Y.Z`, then the features and fixes.
3. Run the tests that match what changed: `python accounts/server.py selftest`, `python bench/hook_test.py`, `python bench/ponytail_agentic/run.py --selftest`. Show me any failure and do not open the PR while a test is red.
4. Fill .github/pull_request_template.md in full: summary, linked issue, type, and each checklist item checked or explained. If the PR claims a token or cost change, attach the benchmark numbers (batch, arms, runs, command).
5. Make sure nothing in the diff or the text holds emails, tokens, API keys, account names or local usernames.
6. Show me the branch, the commit list, the PR title and the full draft body, then stop and wait for my OK. Never push or open the PR without my explicit OK.
7. After my OK, push the branch and run:
   gh pr create --repo frugal-hq/frugal --base main --title "<title>" --body-file <file>
   Then give me the PR URL.
```
