import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = REPO_ROOT / ".claude" / "hooks" / "pre_tool_use.py"


class TestPreToolUseHook(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_dir = Path(self.temp_dir.name)

        self.bin_dir = self.test_dir / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)

        # Create stub mahler executable
        self.stub_mahler = self.bin_dir / "mahler"
        self.stub_mahler.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "if 'status' in sys.argv:\n"
            "    output = os.environ.get('STUB_MAHLER_STATUS_JSON', '{\"leases\": []}')\n"
            "    sys.stdout.write(output)\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        )
        self.stub_mahler.chmod(0o755)

    def run_hook(
        self,
        env_overrides: dict = None,
        stdin_data: str = "{}",
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        # Default to interactive mode by unsetting MAHLER_RUN_ID
        env.pop("MAHLER_RUN_ID", None)
        # Prepend stub mahler to PATH
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env.get('PATH', '')}"

        if env_overrides:
            for k, v in env_overrides.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = str(v)

        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=stdin_data,
            text=True,
            capture_output=True,
            env=env,
        )

    def test_yield_behavior_in_autonomous_mode(self):
        """6. Yield behavior in autonomous mode exits with status 2 and prints yield instructions."""
        runs_dir = self.test_dir / "runs"
        run_id = "run-999"
        yield_file = runs_dir / run_id / "yield"
        yield_file.parent.mkdir(parents=True, exist_ok=True)
        yield_file.write_text("stop requested")

        res = self.run_hook({
            "MAHLER_RUN_ID": run_id,
            "MAHLER_RUNS_DIR": str(runs_dir),
        })
        self.assertEqual(res.returncode, 2)
        self.assertIn(
            "yield delivered: commit your work, push the branch, and end with STATUS: YIELDED",
            res.stdout,
        )

    def test_yield_dangling_symlink_triggers_yield(self):
        """8. A dangling symlink at the yield file triggers yield (lexists vs exists semantics)."""
        runs_dir = self.test_dir / "runs"
        run_id = "run-dangling"
        yield_file = runs_dir / run_id / "yield"
        yield_file.parent.mkdir(parents=True, exist_ok=True)
        # os.path.exists() would return False for this; os.path.lexists() returns True.
        yield_file.symlink_to(runs_dir / run_id / "missing-target")

        res = self.run_hook({
            "MAHLER_RUN_ID": run_id,
            "MAHLER_RUNS_DIR": str(runs_dir),
        })
        self.assertEqual(res.returncode, 2)
        self.assertIn("yield delivered", res.stdout)

    def test_yield_check_uses_lexists(self):
        """Static check: the autonomous yield-file existence check uses os.path.lexists."""
        source = HOOK_SCRIPT.read_text(encoding="utf-8")
        # The yield check must use lexists (symlink-safe).
        self.assertIn("os.path.lexists(yield_file)", source)
        # The old exists()-based yield check must not be present.
        self.assertNotIn("os.path.exists(yield_file)", source)


if __name__ == "__main__":
    unittest.main()
