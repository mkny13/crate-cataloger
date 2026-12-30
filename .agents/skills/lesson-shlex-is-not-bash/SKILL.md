---
name: lesson-shlex-is-not-bash
description: Use when a hook or guard decides whether a shell command is safe by tokenising it with Python shlex.
metadata:
  mahler-id: crate-cataloger-114
  created: 2026-12-30
  updated: 2026-12-30
  source: crate-cataloger#114
---

`shlex` is not a Bash parser. Any difference can hide a command inside what `shlex` reads as a comment or a quoted string.

- Known differences: mid-word `#`, `$'...'`, backslash-newline, quotes nested in `${...}`, CRLF heredoc delimiters.
- Pre-processing the raw text (e.g. cutting out heredocs) must track quote state first.
- Fail closed: reject constructs you do not model, and test each as `<allowed command> <trick>; <side effect>`.
