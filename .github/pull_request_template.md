## Summary

<!-- What changes and why, in a few lines. -->

## Linked issue

<!-- Closes #123, or "none". -->

## Type

- [ ] Fix
- [ ] Feature
- [ ] Docs
- [ ] Benchmark or test
- [ ] Release (version bump)

## Checklist

- [ ] Commits follow the repo format: Conventional Commits (`feat`, `fix`, `docs`, `chore`, `test`, ...) with an optional scope, one line of about 3 to 6 words after the prefix, imperative, no body, no `Co-Authored-By` or other trailers.
- [ ] One change per commit.
- [ ] Version bump and CHANGELOG entry only if this is a release, in release order: `chore: bump version to X.Y.Z`, then `docs: describe X.Y.Z`, then the features and fixes. The CHANGELOG is `docs/CHANGELOG.md`.
- [ ] Tests run: `python accounts/server.py selftest` for accounts, delegate or hooks changes, and `python bench/hook_test.py` for `hooks/session_count.py`. Bench scorer changes: `python bench/ponytail_agentic/run.py --selftest`.
- [ ] README, `docs/ACCOUNTS.md` or the skill files updated when behavior changes.
- [ ] Benchmark numbers attached (batch id, arms, runs, command) if this PR claims a token or cost change.
- [ ] No secrets: no emails, API keys, tokens, account names or local usernames in code, logs or text.
