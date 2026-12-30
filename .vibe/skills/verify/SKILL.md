---
name: verify
description: "Run the sattline-parser verification ladder"
user-invocable: true
---

This is an integration gate, not a per-package worktree check. Redirect verbose command output under `/tmp/opencode/logs/` and report only the summary or result lines. Show full output only for failures that need diagnosis.

Verify the current change in `sattline-parser`. Treat the text after the command name in the user's message as an optional scope hint (a file, a test path, or a subsystem).

Run these checks in order. Use `uv run` when the virtual environment is absent or lacks the dev extras. If `.venv` exists, either use its tools or run `uv sync --frozen --all-extras` first so Ruff, Pyright, pytest, and the other dev tools are installed.

1. Run the smallest focused test that covers the change.
2. Run `ruff check src tests scripts benchmarks fuzzing`.
3. Run `ruff format --check src tests scripts benchmarks fuzzing`.
4. Run `pyright src tests benchmarks fuzzing scripts`.
5. Run `python scripts/check_typing_ratchet.py`.
6. Run `bandit -q -r src fuzzing -x tests -c pyproject.toml`.
7. Run `python scripts/build_changelog.py --check`.
8. Run `python scripts/gen_builtin_catalogue.py --check`.
9. Run `python scripts/gen_rule_table.py --check`.
10. Run `scripts/check_branch_coverage.py`. This runs the full suite and both coverage gates.
11. Run `pytest benchmarks --no-cov -q -n 0`.
12. If Markdown changed, run `scripts/check_docs.py`.

Report each command and its result. If a check fails, stop and report the failure with the exact command and output. Do not fix unrelated failures.
