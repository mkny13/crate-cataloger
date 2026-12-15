# Test suite health audit (#58)

Scope: isolation, false-green assertions, runtime creep, `ResourceWarning` leaks.

## Runs

| Run | Result |
|---|---|
| `python3 -m unittest discover -s tests` (normal order) | 94 tests OK, ~2.4–3.0 s |
| each module alone (`python3 -m unittest tests.<module>`) | all 10 pass |
| `python3 -W error::ResourceWarning -m unittest discover -s tests` | OK, no leaks found; now 95 tests incl. the guard, ~5.7 s |

## Per-module table

| Module | Runtime alone (s) | Passes alone | Findings and fixes |
|---|---|---|---|
| test_collection | 0.23 | y | `sys.path.insert` at import (idempotent, needed to import `crate`; left as is). No other findings. |
| test_commands | 0.17 | y | Same `sys.path.insert`. No stray stdout. |
| test_docs | 0.18 | y | Same `sys.path.insert`. |
| test_health | 0.14 | y | None. |
| test_hooks | 1.89 | y | Slow because it starts subprocesses; no real-home writes. |
| test_layout | 0.07 | y | None. |
| test_pre_tool_use | 1.18 | y | Subprocesses. Uses `os.environ.copy()` for the child only and a fake `HOME` in a temp dir; the parent's environ is never mutated. |
| test_resources | 0.23 | y | **False-green fixed** (3 assertions, below). `os.chdir` is always restored in `finally`, and runs inside a `TemporaryDirectory`. |
| test_security | 0.28 | y | **Stray stdout fixed** in `SetupPerms.test_token_file_mode`. |
| test_suite_health (new) | 3.2 | y | New runtime and `ResourceWarning` guard. |

## Isolation grep results

- No writes to the real home or config dir: `TOKEN_FILE` is patched to a temp dir, and the hook tests use a fake `HOME`.
- No `os.environ` mutation in the test process (only `.copy()` for subprocess envs).
- `sys.path.insert` is at import time only and idempotent. `os.chdir` is restored via `try/finally`.

## False-green fixes

1. `LanIpResourceTests` (both tests): `assertTrue(close.called or __exit__.called)` became `mock_sock.__exit__.assert_called_once()`. The `or` could never fail, because `with` always calls `__exit__` on the mock. Check: replacing `with socket.socket(...)` in `crate.lan_ip` with a bare socket makes both tests fail.
2. `CmdServeResourceTests`: `server_close.called or __exit__.called` became `mock_server.__exit__.assert_called_once()`. Check: replacing the `with ThreadingHTTPServer(...)` in `cmd_serve` with a bare server makes the test fail.

The remaining `.close.called` assertions in `test_resources.py` are single-condition and can fail. No `assertTrue(mock)` or empty-loop assertions were found.

## Stray stdout

`SetupPerms.test_token_file_mode` now captures output with `redirect_stdout` and asserts on the prompt text and "authenticated as someone". It also asserts that the token itself is not printed. The suite now prints nothing to stdout.

## Guard

`tests/test_suite_health.py` runs the full suite in a subprocess under `-W error::ResourceWarning`. It fails on a wall time over 30 s (6x baseline) or a non-zero exit. It is skipped when `CRATE_SUITE_HEALTH_CHILD` is set, which prevents recursion. With the budget temporarily set to 1 s, the guard fails as expected.

## CI

`.github/workflows/ci.yml` and `AGENTS.md` now run `python3 -W error::ResourceWarning -m unittest discover -s tests`.
