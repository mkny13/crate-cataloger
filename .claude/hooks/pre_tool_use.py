#!/usr/bin/env python3
import json
import os
import re
import shlex
import subprocess
import sys

ALLOWED_YIELD_GIT_SUBCOMMANDS = frozenset({"add", "commit", "push", "status"})
SHELL_OPERATOR_CHARS = frozenset(";|&<>()\n\r")
BLOCKED_SHELL_TOKENS = frozenset({";", "|", "||", "&", "<", ">", ">>", "<<", "(", ")", "\n", "\r"})

_HEREDOC_START_RE = re.compile(
    r'(?P<lead>^|[ \t=])(?P<quote>"?)\$\(\s*cat[ \t]+<<'
    r"(?P<dash>-?)'(?P<delim>[A-Za-z_][A-Za-z0-9_]*)'[ \t]*\r?\n",
)


def _extract_commit_heredocs(command: str) -> tuple[str, set[str]]:
    """Replace single-quoted heredoc substitutions with unique placeholder tokens."""
    heredoc_tokens: set[str] = set()
    prefix = "__MAHLER_HEREDOC_"
    while prefix in command:
        prefix += "_"

    parts: list[str] = []
    pos = 0
    while pos < len(command):
        match = _HEREDOC_START_RE.search(command, pos)
        if match is None:
            parts.append(command[pos:])
            break

        quote = match.group("quote")
        dash = match.group("dash")
        delim = match.group("delim")
        end_re = re.compile(rf"[ \t]*\){re.escape(quote)}(?=$|[ \t\r\n])")

        idx = match.end()
        replaced = False
        while idx <= len(command):
            nl = command.find("\n", idx)
            if nl == -1:
                break
            line = command[idx:nl]
            if line.endswith("\r"):
                line = line[:-1]
            is_closing = (line.lstrip("\t") == delim) if dash else (line == delim)
            if is_closing:
                end_match = end_re.match(command, nl + 1)
                if end_match is not None:
                    token = f"{prefix}{len(heredoc_tokens)}__"
                    heredoc_tokens.add(token)
                    parts.append(command[pos : match.start("quote")])
                    parts.append(token)
                    pos = end_match.end()
                    replaced = True
                break
            idx = nl + 1

        if not replaced:
            parts.append(command[pos : match.end()])
            pos = match.end()

    return "".join(parts), heredoc_tokens


def _is_yield_allowed_command(tool_name: str, command: str) -> bool:
    """Return True only when the tool call is a Bash command of allowed git subcommands."""
    if tool_name and tool_name != "Bash":
        return False
    if not command or not command.strip():
        return False

    normalized_command, heredoc_tokens = _extract_commit_heredocs(command)

    try:
        lexer = shlex.shlex(normalized_command, posix=True, punctuation_chars=True)
        lexer.whitespace = " \t"
        tokens = list(lexer)
    except ValueError:
        return False

    if not tokens:
        return False

    segments: list[list[str]] = []
    current: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "&&":
            if not current:
                return False
            segments.append(current)
            current = []
            i += 1
        elif (
            tok == "2"
            and i + 2 < len(tokens)
            and tokens[i + 1] == ">&"
            and tokens[i + 2] == "1"
            and len(current) >= 2
            and current[0] == "git"
        ):
            i += 3
        elif tok in BLOCKED_SHELL_TOKENS or (tok and all(ch in SHELL_OPERATOR_CHARS for ch in tok)):
            return False
        else:
            current.append(tok)
            i += 1

    if not current:
        return False
    segments.append(current)

    git_segment_count = 0
    for seg in segments:
        if any("$(" in tok or "`" in tok for tok in seg):
            return False
        if len(seg) == 2 and seg[0] == "cd" and seg[1] not in heredoc_tokens:
            continue
        if len(seg) >= 2 and seg[0] == "git" and seg[1] in ALLOWED_YIELD_GIT_SUBCOMMANDS:
            if seg[1] != "commit" and any(tok in heredoc_tokens for tok in seg):
                return False
            git_segment_count += 1
            continue
        return False

    return git_segment_count >= 1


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
