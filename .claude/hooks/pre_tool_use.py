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
    r'(?P<quote>"?)\$\(\s*cat[ \t]+<<'
    r"(?P<dash>-?)'(?P<delim>[A-Za-z_][A-Za-z0-9_]*)'[ \t]*\n",
)


def _find_heredoc_end(command: str, match: re.Match) -> int | None:
    """Return the offset just past the substitution's closing `)`, or None."""
    delim = match.group("delim")
    end_re = re.compile(rf"[ \t]*\){match.group('quote')}(?=$|[ \t\n])")
    idx = match.end()
    while (nl := command.find("\n", idx)) != -1:
        line = command[idx:nl]
        if match.group("dash"):
            line = line.lstrip("\t")
        # Bash ends the body at the first delimiter line, so only that one counts.
        if line == delim:
            end_match = end_re.match(command, nl + 1)
            return end_match.end() if end_match else None
        idx = nl + 1
    return None


def _normalize_command(command: str) -> tuple[str, set[str]] | None:
    """Vet Bash quoting and replace safe heredoc substitutions with placeholders.

    Return None for anything Bash would parse differently from shlex, since
    that could hide a command from the token checks.
    """
    if "\r" in command:
        return None

    heredoc_tokens: set[str] = set()
    prefix = "__MAHLER_HEREDOC_"
    while prefix in command:
        prefix += "_"

    parts: list[str] = []
    copied = 0
    i = 0
    quote = ""
    while i < len(command):
        char = command[i]
        following = command[i + 1 : i + 2]
        if quote == "'":
            if char == "'":
                quote = ""
        elif char == "\\":
            if following == "\n":  # Line continuation can rejoin a split `$(`.
                return None
            i += 1
        elif not quote and (i == 0 or command[i - 1] in " \t=") and (match := _HEREDOC_START_RE.match(command, i)):
            end = _find_heredoc_end(command, match)
            if end is None:
                return None
            token = f"{prefix}{len(heredoc_tokens)}__"
            heredoc_tokens.add(token)
            parts.extend((command[copied:i], token))
            copied = i = end
            continue
        elif char == "$" and following and following in ("({[" if quote else "({['"):
            return None  # Substitutions and expansions that nest their own quoting.
        elif char == '"':
            quote = "" if quote else '"'
        elif not quote and char == "'":
            quote = "'"
        elif not quote and char == "#":  # A comment to shlex, not always to Bash.
            return None
        i += 1

    parts.append(command[copied:])
    return "".join(parts), heredoc_tokens


def _has_blocked_push_option(args: list[str]) -> bool:
    """Return True if git push args contain --receive-pack or --exec (or abbreviations)."""
    for tok in args:
        if tok == "--":
            break
        if tok.startswith("--"):
            tok_name = tok.split("=", 1)[0]
            if (tok_name.startswith("--e") and "--exec".startswith(tok_name)) or (
                tok_name.startswith("--rece") and "--receive-pack".startswith(tok_name)
            ):
                return True
    return False


def _is_yield_allowed_command(tool_name: str, command: str) -> bool:
    """Return True only when the tool call is a Bash command of allowed git subcommands."""
    if tool_name and tool_name != "Bash":
        return False
    if not command or not command.strip():
        return False

    normalized = _normalize_command(command)
    if normalized is None:
        return False
    normalized_command, heredoc_tokens = normalized

    try:
        lexer = shlex.shlex(normalized_command, posix=True, punctuation_chars=True)
        lexer.whitespace = " \t"
        lexer.commenters = ""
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
            if seg[1] == "push" and _has_blocked_push_option(seg[2:]):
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
