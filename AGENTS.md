# crate-cataloger

## Verify

Before every push, run the same two commands as PR CI:

```sh
python3 -m py_compile crate.py
python3 -W error::ResourceWarning -m unittest discover -s tests
```

## Working with Mahler

Mahler conducts coding agents through this repo's GitHub-issue backlog.

- **Interactive sessions:**
  - Start from an issue, then run `mahler claim crate-cataloger#N` before writing code.
  - Run `mahler heartbeat crate-cataloger#N` during long runs so the claim stays live.
  - Once the branch is pushed and verified, run `mahler ship crate-cataloger#N`. The conductor opens the PR, reviews it, watches CI and merges on green. Do not leave a PR open.
  - To abandon work, run `mahler release crate-cataloger#N`.
- **Both interactive and autonomous runs:**
  - Work on branch `mahler/<N>-short-slug` in your own worktree; never switch branches in the primary checkout.
  - Run the verify command above, then commit and push the branch at each checkpoint.
  - Put `Fixes #N` in any PR.
- **Autonomous runs (`MAHLER_RUN_ID` set):**
  - The conductor holds the lease (`claim`, `heartbeat`, `release`, and `ship` are handled by the conductor).
  - End your final message with a `STATUS:` line (`DONE`, `NEEDS-YOU`, `BLOCKED` or `YIELDED`).

## Branch protection

The default branch `main` is protected:
- Required status check: `test` (defined in `.github/workflows/ci.yml`).
- Squash merging is enabled for pull requests.
- Pull request reviews are not required (`required_pull_request_reviews: null`) so automated Mahler conductor merges remain unblocked per D18.

Branch protection settings can be applied or previewed using `scripts/apply-branch-protection.sh` (supports `--dry-run`).
