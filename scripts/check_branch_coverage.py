"""Enforce line AND branch coverage gates for the whole test suite.

Coverage's config file cannot express separate line/branch fail gates, so this
script is the authoritative branch gate used by CI. It runs the complete test
suite with branch measurement and asserts:

- line coverage >= 100 (the project's documented guarantee)
- branch coverage >= 100 (the project's documented guarantee)

Usage: ``python scripts/check_branch_coverage.py``
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import NotRequired, TypedDict


class _Totals(TypedDict):
    num_statements: int
    covered_lines: int
    excluded_lines: NotRequired[int]
    num_branches: int
    covered_branches: int


class _FileCoverage(TypedDict, total=False):
    missing_lines: list[int]
    missing_branches: list[list[int]]


class _CoverageReport(TypedDict):
    totals: _Totals
    files: dict[str, _FileCoverage]


LINE_MIN = 100.0
# Branch coverage is measured as a depth complement to line coverage. The gate
# is at 100 percent; a purely defensive branch is either exercised by a focused
# test or excluded with a documented pragma.
BRANCH_MIN = 100.0

_REPO_ROOT = Path(__file__).resolve().parents[1]
_JSON_REPORT = _REPO_ROOT / "coverage-branch.json"
_XML_REPORT = _REPO_ROOT / "coverage.xml"

#: Variables that can silently narrow or rewrite the run. An exported
#: ``PYTEST_ADDOPTS="-k foo"`` would let the gate pass on a subset of the suite,
#: and coverage environment variables can replace the measured paths or config.
_SCRUBBED_ENV = (
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "COVERAGE_RCFILE",
    "COVERAGE_PROCESS_START",
    "COVERAGE_FILE",
)
_SCRUBBED_PREFIXES = ("COV_CORE_",)


def _scrubbed_env() -> dict[str, str]:
    """The process environment without pytest or coverage ambient overrides."""
    return {
        name: value
        for name, value in os.environ.items()
        if name not in _SCRUBBED_ENV and not name.startswith(_SCRUBBED_PREFIXES)
    }


def _remove_stale_reports() -> None:
    """Delete reports from an earlier run before measuring the suite again."""
    for report in (_JSON_REPORT, _XML_REPORT):
        report.unlink(missing_ok=True)


def _gate_failures(statements: int, covered_lines: int, branches: int, covered_branches: int) -> list[str]:
    """Return the line and branch gate failures for one coverage total."""
    failures: list[str] = []
    if statements <= 0:
        failures.append("line coverage has zero measured statements")
    else:
        line_pct = covered_lines / statements * 100
        if line_pct < LINE_MIN:
            failures.append(f"line coverage {line_pct:.2f}% < {LINE_MIN:.2f}%")
    if branches <= 0:
        failures.append("branch coverage has zero measured branches")
    else:
        branch_pct = covered_branches / branches * 100
        if branch_pct < BRANCH_MIN:
            failures.append(f"branch coverage {branch_pct:.2f}% < {BRANCH_MIN:.2f}%")
    return failures


def main() -> int:
    _remove_stale_reports()
    started_at = time.time_ns()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--cov=src",
            "--cov-branch",
            "--cov-fail-under=0",
            f"--cov-report=json:{_JSON_REPORT}",
            # CI checks that this file was produced, and it is the report a
            # consumer of the artifact opens, so the suite writes it here
            # rather than relying on an addopts default.
            f"--cov-report=xml:{_XML_REPORT}",
            "-q",
            "--no-cov-on-fail",
        ],
        cwd=_REPO_ROOT,
        env=_scrubbed_env(),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        if result.stdout:
            sys.stderr.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        print("branch-coverage run failed (tests errored)", file=sys.stderr)
        return result.returncode

    for report_path in (_JSON_REPORT, _XML_REPORT):
        if not report_path.is_file() or report_path.stat().st_mtime_ns < started_at:
            print(f"branch-coverage run did not produce a fresh {report_path.name}", file=sys.stderr)
            return 1

    with _JSON_REPORT.open(encoding="utf-8") as handle:
        report: _CoverageReport = json.load(handle)
    totals = report["totals"]

    statements = int(totals["num_statements"])
    covered_lines = int(totals["covered_lines"])
    excluded_lines = int(totals.get("excluded_lines", 0))
    branches = int(totals["num_branches"])
    covered_branches = int(totals["covered_branches"])

    line_pct = (covered_lines / statements * 100) if statements else 0.0
    branch_pct = (covered_branches / branches * 100) if branches else 0.0
    executable_lines = statements + excluded_lines
    excluded_pct = (excluded_lines / executable_lines * 100) if executable_lines else 0.0

    print(f"line coverage:   {line_pct:.2f}% (min {LINE_MIN:.2f}%)")
    print(f"branch coverage: {branch_pct:.2f}% (min {BRANCH_MIN:.2f}%)")
    print(
        f"excluded lines:  {excluded_lines} of {executable_lines} executable lines "
        f"({excluded_pct:.2f}%) are outside the line gate"
    )

    failures = _gate_failures(statements, covered_lines, branches, covered_branches)
    if failures:
        print("coverage gates failed: " + "; ".join(failures), file=sys.stderr)
        for filename in sorted(report["files"]):
            info = report["files"][filename]
            missing_lines = info.get("missing_lines") or []
            missing_branches = info.get("missing_branches") or []
            if missing_lines:
                print(f"  {filename}: uncovered lines {missing_lines}", file=sys.stderr)
            if missing_branches:
                arcs = ", ".join(f"{branch[0]}->{branch[1]}" for branch in missing_branches)
                print(f"  {filename}: uncovered branches {arcs}", file=sys.stderr)
        return 1
    print("coverage gates OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
