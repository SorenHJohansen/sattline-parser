"""Fail on new dynamic typing escape hatches and suppressions.

The scan covers ``src``, ``tests``, ``benchmarks``, ``fuzzing``, and ``scripts``
Python files. An AST pass counts ``Any`` references and calls to ``cast``,
``getattr``, ``hasattr``, and builtin ``setattr``. A text pass counts inline
pyright or type ignores, file-level pyright headers, ``noqa`` comments, and
``pragma: no cover`` comments.

Each remaining occurrence lives in the explicit allowlist below with the reason
from the typing allowlist policy. Counts below an allowlisted maximum pass, so
removing an escape hatch never requires editing this file. Any new file or
category, or a count above the maximum, fails the check.

Usage: ``python scripts/check_typing_ratchet.py``
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCANNED_ROOTS = ("src", "tests", "benchmarks", "fuzzing", "scripts")

CATEGORIES: tuple[str, ...] = (
    "any",
    "cast",
    "getattr",
    "hasattr",
    "setattr",
    "inline_ignore",
    "pyright_header",
    "noqa",
    "pragma",
)

_TRACKED_CALLS = frozenset({"cast", "getattr", "hasattr", "setattr"})
_INLINE_IGNORE_RE = re.compile(r"#\s*(?:pyright|type)\s*:\s*ignore\b", re.IGNORECASE)
_PYRIGHT_COMMENT_RE = re.compile(r"#\s*pyright\s*:\s*(\S+)", re.IGNORECASE)
_NOQA_RE = re.compile(r"#\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\b", re.IGNORECASE)
_PRAGMA_RE = re.compile(r"#\s*pragma\s*:\s*no\s*cover\b", re.IGNORECASE)

#: Allowed per-file counts. Every entry names the boundary that justifies the
#: remaining occurrences, following the typing allowlist policy in
#: docs/development.md: central reflection, JSON, and Lark boundaries; the Lark
#: dynamic rule contract; platform ctypes and os attribute availability; lazy
#: imports; broad cache and CLI exception boundaries; platform coverage
#: pragmas; and the central test negative-input helper. Counts are per file and
#: category, so code review still checks that replacement occurrences are the
#: justified symbols named in the comments.
ALLOWLIST: dict[str, dict[str, int]] = {
    # Central reflection, JSON validation, and Lark error boundaries.
    "src/sattline_parser/models/_reflection.py": {
        "getattr": 1,  # dataclass field value read
    },
    "src/sattline_parser/_json_types.py": {
        "cast": 4,  # runtime-checked list and dict shapes
    },
    "src/sattline_parser/_lark_errors.py": {
        "cast": 2,  # typed Lark exception position and collection adapters
        "getattr": 1,  # one optional attribute probe across Lark errors
    },
    # Lark's dynamic transformer boundary and typed container narrowing.
    "src/sattline_parser/models/walk.py": {
        "cast": 2,  # checked graph and interactor property traversal
        "getattr": 2,  # visitor dispatch by node class name
    },
    "src/sattline_parser/formatting/source.py": {
        "cast": 1,  # container item tuple after runtime check
    },
    "src/sattline_parser/grammar/sattline_lexer.py": {
        "cast": 1,  # lexer state narrowing in the custom lexer
    },
    "src/sattline_parser/project/project.py": {
        "cast": 1,  # parsed unit already validated as a BasePicture
    },
    "src/sattline_parser/source_io.py": {
        "cast": 6,  # Lark cache adapters and tree remap boundary
        "noqa": 2,  # broad cache read and write exception boundaries
    },
    "src/sattline_parser/transformer/_expressions_mixin.py": {
        "cast": 1,  # grammar guarantees CodeItem; synthetic tests pass raw strings
    },
    "src/sattline_parser/transformer/_module_assembly_mixin.py": {
        "cast": 1,  # init payload narrowed by identity sentinel
    },
    "src/sattline_parser/transformer/_module_shared.py": {
        "cast": 1,  # Lark v_args decorator typing gap
        "getattr": 1,  # lazily populated Lark Meta field probe
        "inline_ignore": 1,  # Lark v_args import variable type
    },
    # Platform-specific ctypes and os attribute availability.
    "src/sattline_parser/_cache_security.py": {
        "cast": 5,  # ctypes pointer casts in Win32 security calls
        "getattr": 1,  # optional os stat attribute on the platform boundary
        "pragma": 12,  # Windows-only security code and structures
    },
    "src/sattline_parser/project/_atomic.py": {
        "pragma": 3,  # Windows opens no directory descriptor
    },
    "tests/conftest.py": {
        "getattr": 1,  # Windows winerror attribute probe
        "pragma": 1,  # Windows directory-link branch
    },
    # Lazy imports and broad cache or CLI exception boundaries.
    "src/sattline_parser/__init__.py": {
        "noqa": 1,  # lazy project export
    },
    "src/sattline_parser/errors.py": {
        "noqa": 1,  # lazy resolved grammar load
    },
    "src/sattline_parser/models/_ast_model_support.py": {
        "noqa": 1,  # lazy formatter import inside model renderers
    },
    "tests/parser/test_coverage_edge_cases.py": {
        "noqa": 2,  # lazy fuzzing imports
    },
    "src/sattline_parser/cli/__init__.py": {
        "noqa": 1,  # CLI top-level exception boundary
    },
    "src/sattline_parser/project/ast_cache.py": {
        "noqa": 2,  # cache read and write failures treated as miss or no-op
    },
    # Central negative-input helper for tests.
    "tests/_typing_support.py": {
        "any": 2,  # invalid_value return annotation and cast target
        "cast": 1,  # invalid_value returns Any for deliberate invalid calls
    },
    # Tooling, fuzzing, and platform script boundaries.
    "scripts/windows_pytest.py": {
        "cast": 1,  # ctypes pointer conversion for Win32 token owner
    },
    "fuzzing/fuzz_harness.py": {
        "getattr": 1,  # dynamic reconstruction of a serialized exception class
    },
}


def _call_category(node: ast.Call) -> str | None:
    """Return the tracked builtin or cast-boundary category for one call."""
    func = node.func
    if isinstance(func, ast.Name) and func.id in _TRACKED_CALLS:
        return func.id
    # Attribute calls named cast are platform `ctypes.cast` or `typing.cast`
    # calls. `monkeypatch.setattr` and similar test helpers stay out of scope.
    if isinstance(func, ast.Attribute) and func.attr == "cast":
        return "cast"
    return None


def _is_any_reference(node: ast.AST) -> bool:
    """Return whether one AST node references ``Any`` or ``typing.Any``."""
    if isinstance(node, ast.Name) and node.id == "Any":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "Any":
        value = node.value
        return isinstance(value, ast.Name) and value.id in {"typing", "typing_extensions"}
    return False


def _is_pyright_header(line: str) -> bool:
    """Return whether a line carries a file-level pyright directive."""
    match = _PYRIGHT_COMMENT_RE.search(line)
    if match is None:
        return False
    return not match.group(1).lower().startswith("ignore")


def scan_file(path: Path) -> dict[str, int]:
    """Return the nonzero typing-ratchet counts for one Python file."""
    text = path.read_text(encoding="utf-8")
    counts = dict.fromkeys(CATEGORIES, 0)

    tree = ast.parse(text, filename=str(path))
    for node in ast.walk(tree):
        if _is_any_reference(node):
            counts["any"] += 1
        if isinstance(node, ast.Call):
            category = _call_category(node)
            if category is not None:
                counts[category] += 1

    for line in text.splitlines():
        if _INLINE_IGNORE_RE.search(line):
            counts["inline_ignore"] += 1
        if _is_pyright_header(line):
            counts["pyright_header"] += 1
        if _NOQA_RE.search(line):
            counts["noqa"] += 1
        if _PRAGMA_RE.search(line):
            counts["pragma"] += 1

    return {category: count for category, count in counts.items() if count}


def _python_files(root: Path) -> list[Path]:
    """Return every Python file under the scanned roots in stable order."""
    files: list[Path] = []
    for area in SCANNED_ROOTS:
        base = root / area
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    return files


def scan_repository(root: Path) -> dict[str, dict[str, int]]:
    """Scan ``src`` and ``tests`` and key counts by relative POSIX path."""
    observed: dict[str, dict[str, int]] = {}
    for path in _python_files(root):
        counts = scan_file(path)
        if counts:
            observed[path.relative_to(root).as_posix()] = counts
    return observed


def find_violations(
    observed: Mapping[str, Mapping[str, int]],
    allowlist: Mapping[str, Mapping[str, int]],
) -> list[str]:
    """Compare observed counts with the allowlist and return clear failures."""
    violations: list[str] = []
    for path in sorted(observed):
        allowed = allowlist.get(path, {})
        counts = observed[path]
        for category in sorted(counts):
            count = counts[category]
            if count <= 0:
                continue
            maximum = allowed.get(category, 0)
            if count > maximum:
                violations.append(f"{path}: {category}={count} exceeds allowlist maximum {maximum}")
    return violations


def run_ratchet(root: Path) -> list[str]:
    """Scan *root* and return every violation of the repository allowlist."""
    return find_violations(scan_repository(root), ALLOWLIST)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the typing ratchet CLI and return a process exit code."""
    parser = argparse.ArgumentParser(
        description="Fail on new dynamic typing escape hatches, ignores, or coverage pragmas.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (default: the checkout containing this script)",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    violations = run_ratchet(root)
    if violations:
        print("typing ratchet failed:", file=sys.stderr)
        for violation in violations:
            print(f"  {violation}", file=sys.stderr)
        print(
            "Remove the new occurrence, use a typed helper, or add a justified allowlist entry "
            "in scripts/check_typing_ratchet.py.",
            file=sys.stderr,
        )
        return 1
    print("typing ratchet OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
