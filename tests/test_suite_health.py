import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD_ENV = "CRATE_SUITE_HEALTH_CHILD"
BUDGET_SECONDS = 30  # ~6x the ~5 s local baseline, so slow CI runners don't trip it


@unittest.skipIf(os.environ.get(GUARD_ENV), "recursion guard: already inside the health-check child run")
class SuiteRuntimeBudget(unittest.TestCase):
    def test_full_suite_within_budget_and_no_resource_warnings(self):
        env = dict(os.environ, **{GUARD_ENV: "1"})
        start = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest", "discover", "-s", "tests"],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=BUDGET_SECONDS,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"full suite exceeded the {BUDGET_SECONDS}s wall-time budget")
        elapsed = time.monotonic() - start
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertLess(elapsed, BUDGET_SECONDS)
        self.assertNotIn("ResourceWarning", proc.stderr)


if __name__ == "__main__":
    unittest.main()
