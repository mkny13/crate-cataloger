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
        """6. Yield behavior in autonomous mode exits with status 2 and prints yield instructions to stderr."""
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
        self.assertEqual(res.stdout, "")
        self.assertIn(
            "yield delivered: commit your work, push the branch, and end with STATUS: YIELDED",
            res.stderr,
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
        self.assertEqual(res.stdout, "")
        self.assertIn("yield delivered", res.stderr)

    def test_yield_allows_git_commit_and_blocks_other_commands(self):
        """During a yield, git add/commit/push/status exit 0 while other commands exit 2 on stderr."""
        import json

        runs_dir = self.test_dir / "runs"
        run_id = "run-yield-git"
        yield_file = runs_dir / run_id / "yield"
        yield_file.parent.mkdir(parents=True, exist_ok=True)
        yield_file.write_text("stop requested")

        env = {
            "MAHLER_RUN_ID": run_id,
            "MAHLER_RUNS_DIR": str(runs_dir),
        }

        for cmd in (
            "git status",
            "git add -A",
            "git commit -am wip",
            "git push",
            "git add . && git commit -m 'wip' && git push",
        ):
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 0, f"Expected {cmd!r} to be allowed, stderr={res.stderr!r}")

        for cmd in ("ls", "git status && ls", "git checkout main", "rm -f foo"):
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 2, f"Expected {cmd!r} to be blocked")
            self.assertEqual(res.stdout, "")
            self.assertIn("yield delivered", res.stderr)

        edit_payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "crate.py"}})
        res = self.run_hook(env, stdin_data=edit_payload)
        self.assertEqual(res.returncode, 2)
        self.assertEqual(res.stdout, "")
        self.assertIn("yield delivered", res.stderr)

    def test_yield_allows_safe_git_forms_and_blocks_unsafe_variants(self):
        """During a yield, 2>&1, single-quoted heredoc commits, cd && git, and quoted parens are allowed; unsafe variants are blocked."""
        import json

        runs_dir = self.test_dir / "runs"
        run_id = "run-yield-forms"
        yield_file = runs_dir / run_id / "yield"
        yield_file.parent.mkdir(parents=True, exist_ok=True)
        yield_file.write_text("stop requested")

        env = {
            "MAHLER_RUN_ID": run_id,
            "MAHLER_RUNS_DIR": str(runs_dir),
        }

        allowed_commands = (
            "git push -u origin HEAD 2>&1",
            "git status 2>&1 && git push -u origin HEAD 2>&1",
            "git commit -m \"$(cat <<'EOF'\nfeat: add feature\n\nWith \"quotes\" and (parens).\nEOF\n)\"",
            "git commit -m \"$(cat <<-'EOM'\n\tindented body\n\tEOM\n)\"",
            'cd /tmp/wt && git commit -m "msg"',
            'cd /tmp/wt && git add -A && git commit -m "msg" && git push -u origin HEAD 2>&1',
            'git commit -m "(x) y"',
            'git commit -m ""',
            'git commit -m "fix #12"',
            "git commit -m 'literal ${x} #1'",
            "git commit -m 'line1\nline2'",
            "git commit -m 'msg # note'",
        )
        for cmd in allowed_commands:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 0, f"Expected {cmd!r} to be allowed, stderr={res.stderr!r}")

        blocked_commands = (
            "git push > out.txt",
            "git push 2> err.txt",
            "git status >> out.txt",
            "git status < in.txt",
            "git push 2>&2",
            "git push >&1",
            'git commit -m "$(id)"',
            'git commit -m "$(rm -rf /)"',
            'git commit -m "`id`"',
            'git commit -m "$(cat <<EOF\n$(id)\nEOF\n)"',
            "git commit -m \"$(cat <<'EOF'\nhi\nEOF\n; id)\"",
            "git commit -m \"$(cat <<'EOF'\nhi\nEOF\nprintf SIDE_EFFECT >&2\ncat <<'EOF'\nmore\nEOF\n)\"",
            "git commit -m \"$(cat <<-'EOM'\n\thi\n\tEOM\nprintf SIDE_EFFECT >&2\ncat <<-'EOM'\n\tmore\n\tEOM\n)\"",
            "git push \"$(cat <<'EOF'\nhi\nEOF\n)\"",
            "cd /tmp/wt",
            "cd /tmp/wt && ls",
            "cd /tmp/wt /extra && git status",
            'cd "$(pwd)" && git status',
            "cd `pwd` && git status",
            "git status (foo)",
            "git status ; ls",
            "git status | cat",
            "git status\nls",
            "git status\nrm -rf foo",
            "git status # c\nrm -rf foo",
            # shlex/Bash parsing differences that would run a hidden command
            "git status 2>&1#note; printf SIDE_EFFECT",
            "git status x#y; printf SIDE_EFFECT",
            "git status # \"\nprintf SIDE_EFFECT\n# \"",
            "git status $'a\\'' ; printf SIDE_EFFECT #'",
            'git commit -m "$\\\n(printf SIDE_EFFECT)"',
            "git status \"${x#'\"'}\"; printf SIDE_EFFECT; : '\"'",
            "git commit -m ' $(cat <<'EOF'\n'; printf SIDE_EFFECT; : '\nEOF\n) '",
            "git commit -m \"$(cat <<'EOF'\r\nhi\nEOF\n)\" '\nEOF\r\n)\"; printf SIDE_EFFECT; : '",
        )
        for cmd in blocked_commands:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 2, f"Expected {cmd!r} to be blocked")
            self.assertEqual(res.stdout, "")
            self.assertIn("yield delivered", res.stderr)

    def test_yield_blocks_git_push_exec_and_receive_pack_options(self):
        """During a yield, git push --receive-pack/--exec (and abbreviations) are blocked while plain push passes."""
        import json

        runs_dir = self.test_dir / "runs"
        run_id = "run-yield-push-opts"
        yield_file = runs_dir / run_id / "yield"
        yield_file.parent.mkdir(parents=True, exist_ok=True)
        yield_file.write_text("stop requested")

        env = {
            "MAHLER_RUN_ID": run_id,
            "MAHLER_RUNS_DIR": str(runs_dir),
        }

        blocked_push_commands = (
            "git push --receive-pack=evil /tmp/repo",
            "git push --receive-pack evil /tmp/repo",
            "git push --exec=evil /tmp/repo",
            "git push --exec evil /tmp/repo",
            "git push --e=evil /tmp/repo",
            "git push --e evil /tmp/repo",
            "git push --ex=evil /tmp/repo",
            "git push --exe=evil /tmp/repo",
            "git push --rece=evil /tmp/repo",
            "git push --rece evil /tmp/repo",
            "git push --receive=evil /tmp/repo",
            "git push --receive-p=evil /tmp/repo",
            "git status && git push --receive-pack=evil /tmp/repo",
        )
        for cmd in blocked_push_commands:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 2, f"Expected {cmd!r} to be blocked")
            self.assertEqual(res.stdout, "")
            self.assertIn("yield delivered", res.stderr)

        allowed_push_commands = (
            "git push -u origin HEAD",
            "git push -u origin HEAD 2>&1",
            "git push origin -- --exec=not-an-option",
            "git push origin -- --receive-pack=not-an-option",
        )
        for cmd in allowed_push_commands:
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook(env, stdin_data=payload)
            self.assertEqual(res.returncode, 0, f"Expected {cmd!r} to be allowed, stderr={res.stderr!r}")

    def test_lease_check_good_lease_exits_zero(self):
        """Good lease on gh pr create/merge exits 0 using real tool_input.command payload."""
        import json

        self.stub_mahler.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "if sys.argv[1:] == ['lease-check']:\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n"
        )
        self.stub_mahler.chmod(0o755)

        for cmd in ("gh pr create --fill", "gh pr merge 71 --squash"):
            payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
            res = self.run_hook({"MAHLER_RUN_ID": "run-good"}, stdin_data=payload)
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr!r}")

    def test_lease_check_lost_lease_exits_two_on_stderr(self):
        """Lost lease on gh pr create/merge exits 2 with the reason on stderr."""
        import json

        self.stub_mahler.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "if sys.argv[1:] == ['lease-check']:\n"
            "    sys.stderr.write('lease lost: epoch 3 superseded\\n')\n"
            "    sys.exit(1)\n"
            "sys.exit(0)\n"
        )
        self.stub_mahler.chmod(0o755)

        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr create --fill"}})
        res = self.run_hook({"MAHLER_RUN_ID": "run-lost"}, stdin_data=payload)
        self.assertEqual(res.returncode, 2)
        self.assertEqual(res.stdout, "")
        self.assertIn("lease lost: epoch 3 superseded", res.stderr)

    def test_lease_check_missing_mahler_exits_two_on_stderr(self):
        """Missing mahler binary during lease check exits 2 with an error on stderr."""
        import json

        self.stub_mahler.unlink()
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 71 --squash"}})
        res = self.run_hook(
            {"MAHLER_RUN_ID": "run-missing", "PATH": str(self.bin_dir)},
            stdin_data=payload,
        )
        self.assertEqual(res.returncode, 2)
        self.assertEqual(res.stdout, "")
        self.assertTrue(res.stderr.strip())

    def test_yield_check_uses_lexists(self):
        """Static check: the autonomous yield-file existence check uses os.path.lexists."""
        source = HOOK_SCRIPT.read_text(encoding="utf-8")
        # The yield check must use lexists (symlink-safe).
        self.assertIn("os.path.lexists(yield_file)", source)
        # The old exists()-based yield check must not be present.
        self.assertNotIn("os.path.exists(yield_file)", source)


if __name__ == "__main__":
    unittest.main()
