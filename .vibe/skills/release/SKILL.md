---
name: release
description: "Prepare a sattline-parser release"
user-invocable: true
---

Prepare the release named in the user's message after the command name for
`sattline-parser`. Treat that text as the calendar version (`YYYY.M.N`). If it
is empty, derive the next version from `src/sattline_parser/__version__.py` and
`CHANGELOG.md`, then propose it before changing files.

Checklist:

1. Read `AGENTS.md`, `docs/development.md`, `changelog.d/README.md`, and the
   current `CHANGELOG.md`.
2. Confirm the version is not already released. The year and month must be the
   month of the release date: a November release is `YYYY.11.N`, never the next
   month, and a breaking change does not move it.
3. Update `src/sattline_parser/__version__.py`.
4. Confirm every user-visible change has a `changelog.d/<slug>.<type>.md`
   fragment, and run `python scripts/build_changelog.py --check`.
5. Cut the dated release from the fragments with
   `python scripts/build_changelog.py --release <version> --date <YYYY-MM-DD>`.
   Do not move `[Unreleased]` entries by hand; the script assembles the
   fragments into the release heading and leaves `[Unreleased]` empty.
6. Regenerate `uv.lock` with `uv lock` only if dependencies changed. CI installs
   with `--frozen`.
7. Run the full verification ladder from `/verify`. Confirm it covers
   `scripts/check_typing_ratchet.py`, `scripts/build_changelog.py --check`,
   `scripts/gen_builtin_catalogue.py --check`, `scripts/gen_rule_table.py --check`,
   `scripts/check_docs.py`, the coverage gates, and the benchmarks.
8. Build the artifacts with `python -m build`.
9. Run `python -m twine check dist/*`.
10. Smoke the built artifacts in clean virtualenvs: install `dist/*.whl` in one
    clean venv and `dist/*.tar.gz` in another, then run
    `scripts/smoke_installed.py` from the checkout with that venv's Python. The
    script takes no artifact argument and requires the package to be installed
    in the running interpreter. The CI `build-package` job runs the same checks;
    if relying on CI, confirm that job passed for the release commit.

Feature-branch commits, pushes, and the pull request follow the repository
workflow. Do not create the release tag or publish until the release version
and artifacts are verified.
