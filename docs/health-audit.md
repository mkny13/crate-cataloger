# Health audit (#53)

Second health pass over `crate.py`. `tests/test_health.py` locks in the thresholds
(McCabe CC ≤ 10, ≤ 60 lines per function, every module-level function referenced).

| Finding | Before | After | Fix |
|---|---|---|---|
| DB connections | none (no sqlite/db module) | none | nothing to fix |
| Dead code | none found | none | guarded by `test_no_orphaned_module_functions` |
| `AddLog` file handle | not a context manager; `close()` not idempotent (second close reprinted "Log written") | `__enter__`/`__exit__`; `close()` resets `_f` | `cmd_quick`, `cmd_serve`, `cmd_add` use `with AddLog(...) as log`; tests in `test_resources.py` |
| `cmd_match` | CC 15 | CC 8 | `_match_status` |
| `_search` | CC 14 | CC 8 | `_first_hit`, shared `_cand` |
| `find_hinted` | CC 12 | CC 10 | shared `_cand` |
| `cmd_add` | CC 12 | CC 9 | `_plan_from_rows` |
| `Discogs.call` | CC 11 | CC 9 | `Discogs._retry_http_error` (still closes the `HTTPError`) |
| `cmd_serve` | 95 lines | ~20 lines | module-level `_Handler` class + `_make_handler` factory |
