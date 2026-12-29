#!/usr/bin/env python3
import json
import os
import shlex
import subprocess
import sys

ALLOWED_YIELD_GIT_SUBCOMMANDS = frozenset({"add", "commit", "push", "status"})
BLOCKED_SHELL_TOKENS = frozenset({";", "|", "||", "&", "<", ">", ">>", "<<", "(", ")", "\n", "\r"})


def _is_yield_allowed_command(tool_name: str, command: str) -> bool:
    """Return True only when the tool call is a Bash command of allowed git subcommands."""
    if tool_name and tool_name != "Bash":
        return False
    if not command or not command.strip():
        return False

    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace = " \t"
        tokens = list(lexer)
    except ValueError:
        return False

    if not tokens:
        return False

    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok == "&&":
            if not current:
                return False
            segments.append(current)
            current = []
        elif tok in BLOCKED_SHELL_TOKENS or tok[0] in ";|&<>()\n\r":
            return False
        else:
            current.append(tok)

    if not current:
        return False
    segments.append(current)

    for seg in segments:
        if len(seg) < 2 or seg[0] != "git" or seg[1] not in ALLOWED_YIELD_GIT_SUBCOMMANDS:
            return False
        if any("$(" in tok or "`" in tok for tok in seg):
            return False

    return True


def main():
    run_id = os.environ.get("MAHLER_RUN_ID")

    tool_args = {}
    if not sys.stdin.isatty():
        try:
            parsed = json.load(sys.stdin)
            if isinstance(parsed, dict):
                tool_args = parsed
        except Exception:
            pass

    tool_name = tool_args.get("tool_name", "")
    if not isinstance(tool_name, str):
        tool_name = ""

    tool_input = tool_args.get("tool_input")
    command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if not isinstance(command, str):
        command = ""

    if run_id:
        # MAHLER_RUNS_DIR lets tests redirect the runs dir; production
        # leaves it unset and gets the real state dir (mahler#93).
        runs_dir = os.environ.get("MAHLER_RUNS_DIR") or os.path.expanduser("~/.mahler/runs")
        yield_file = os.path.join(runs_dir, str(run_id), "yield")
        if os.path.lexists(yield_file) and not _is_yield_allowed_command(tool_name, command):
            print(
                "yield delivered: commit your work, push the branch, and end with STATUS: YIELDED",
                file=sys.stderr,
            )
            sys.exit(2)

        # D6: fence outward-facing steps — `gh pr create|merge` — on the epoch.
        if command and ("gh pr merge" in command or "gh pr create" in command):
            try:
                res = subprocess.run(["mahler", "lease-check"], capture_output=True, text=True)
            except OSError as exc:
                print(f"mahler lease-check failed to start: {exc}", file=sys.stderr)
                sys.exit(2)
            if res.returncode != 0:
                msg = (
                    res.stderr.strip()
                    or res.stdout.strip()
                    or f"mahler lease-check failed with exit code {res.returncode}"
                )
                print(msg, file=sys.stderr)
                sys.exit(2)


if __name__ == "__main__":
    main()
