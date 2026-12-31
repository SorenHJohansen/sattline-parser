"""Fail on new dynamic typing escape hatches and suppressions.

The scan covers ``src``, ``tests``, ``benchmarks``, ``fuzzing``, and ``scripts``
Python files. An AST pass counts ``Any`` references and calls to ``cast``,
``getattr``, ``hasattr``, and builtin ``setattr``, resolving import aliases and
qualified calls on ``typing``, ``typing_extensions``, ``builtins``, and
``ctypes``. A comment-token pass counts inline pyright or type ignores,
file-level pyright headers, ``noqa`` comments, and ``pragma: no cover`` or
``pragma: no branch`` comments.

Each occurrence lives in the explicit allowlist below with the reason from the
typing allowlist policy. The allowlist is exact: every observed count must match
its entry, so removing an escape hatch requires lowering or removing its entry
and a stale entry fails the check. Any new file or category, or a count above
the entry, fails the check.

Usage: ``python scripts/check_typing_ratchet.py``
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import sys
import tokenize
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
_TRACKED_BUILTINS = frozenset({"getattr", "hasattr", "setattr"})
_CANONICAL_MODULES = frozenset({"typing", "typing_extensions", "builtins", "ctypes"})
_INLINE_IGNORE_RE = re.compile(r"#\s*(?:pyright|type)\s*:\s*ignore\b", re.IGNORECASE)
_PYRIGHT_COMMENT_RE = re.compile(r"#\s*pyright\s*:\s*(\S+)", re.IGNORECASE)
_NOQA_RE = re.compile(r"#\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\b", re.IGNORECASE)
_PRAGMA_RE = re.compile(r"#\s*pragma\s*:\s*no\s*(?:cover|branch)\b", re.IGNORECASE)

#: Allowed per-file counts. Every entry names the boundary that justifies the
#: remaining occurrences, following the typing allowlist policy in
#: docs/development.md: central reflection, JSON, and Lark boundaries; the Lark
#: dynamic rule contract; platform ctypes and os attribute availability; lazy
#: imports; broad cache and CLI exception boundaries; platform coverage
#: pragmas; and the central test negative-input helper. Counts are exact per
#: file and category, so removing an occurrence must lower its entry and code
#: review still checks that the occurrences are the justified symbols named in
#: the comments.
ALLOWLIST: dict[str, dict[str, int]] = {
    # Central reflection, JSON validation, and Lark error boundaries.
    "src/sattline_parser/models/_reflection.py": {
        "getattr": 1,  # dataclass field value read
    },
    "src/sattline_parser/models/_schema.py": {
        "cast": 3,  # canonical field map and public view adapters for mutable and optional views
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
    "src/sattline_parser/incremental/fragment.py": {
        "cast": 3,  # Lark parser protocol adapter and runtime collection traversal
    },
    "src/sattline_parser/incremental/rebase.py": {
        "cast": 25,  # typed reflection, container traversal, and constructor coercion for AST cloning
    },
    "src/sattline_parser/grammar/sattline_lexer.py": {
        "cast": 1,  # lexer state narrowing in the custom lexer
    },
    "src/sattline_parser/project/project.py": {
        "cast": 1,  # parsed unit already validated as a BasePicture
    },
    "src/sattline_parser/source_io.py": {
        "cast": 8,  # Lark cache, scanner-warming, and tree remap adapters
        "getattr": 4,  # optional Lark parser, lexer, and scanner attributes
        "noqa": 3,  # broad cache read, cache write, and scanner-warming exception boundaries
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
        "noqa": 6,  # broad fail-closed Win32 security query and close boundaries
        "pragma": 15,  # Windows-only security code, structures, and handle queries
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
    "src/sattline_parser/cli/__init__.py": {
        "noqa": 1,  # CLI top-level exception boundary
    },
    "src/sattline_parser/project/ast_cache.py": {
        "noqa": 3,  # cache read, stale-entry verification, and write failures treated as miss or no-op
    },
    "src/sattline_parser/project/fragment_cache.py": {
        "cast": 8,  # signed cache record parsing, identity narrowing, and declaration fragment recovery
        "noqa": 4,  # cache header, payload, load, and write failures treated as miss or non-fatal
        "pyright_header": 2,  # test seams for key-installation failure branches and payload encoding
    },
    "src/sattline_parser/project/semantic_cache.py": {
        "noqa": 3,  # cache load, write, and maintenance failures treated as miss or non-fatal
    },
    "src/sattline_parser/project/revision_reuse.py": {
        "noqa": 1,  # derivation failure skips semantic work for one unit, never fails the load
    },
    "src/sattline_parser/project/incremental.py": {
        "cast": 13,  # typed AST union narrowing and recursive declaration traversal
        "noqa": 4,  # decode, preprocess, fallback, and state-build exception boundaries
    },
    "src/sattline_parser/project/executor.py": {
        "cast": 2,  # private pool worker process map and protocol adapters
        "getattr": 1,  # optional ProcessPoolExecutor worker map probe
        "noqa": 1,  # fragment cache write failure must not fail a load
    },
    "src/sattline_parser/project/discovery.py": {
        "getattr": 1,  # optional Win32 error number probe on stat failures
    },
    "src/sattline_parser/project/formats.py": {
        "getattr": 2,  # optional os open flags on the companion descriptor boundary
    },
    # Central negative-input helper for tests.
    "tests/_typing_support.py": {
        "any": 2,  # invalid_value return annotation and cast target
        "cast": 1,  # invalid_value returns Any for deliberate invalid calls
    },
    "tests/parser/test_incremental_fragment.py": {
        "cast": 7,  # recursive AST comparison and serializer shape assertions
    },
    "tests/project/test_fragment_cache.py": {
        "cast": 6,  # decoded cache record and reference inspection
    },
    "tests/project/test_incremental_assembly.py": {
        "getattr": 1,  # recursive span collection over arbitrary AST nodes
    },
    "tests/project/test_incremental_loader.py": {
        "getattr": 1,  # recursive span collection over arbitrary AST nodes
    },
    # Tooling, fuzzing, and platform script boundaries.
    "scripts/gen_builtin_catalogue.py": {
        "noqa": 2,  # checkout src path bootstrap precedes package imports
    },
    "scripts/export_validation_expectations.py": {
        "noqa": 2,  # checkout src path bootstrap precedes package imports
    },
    "scripts/gen_rule_table.py": {
        "noqa": 1,  # checkout src path bootstrap precedes package imports
    },
    "scripts/profile_cache.py": {
        "noqa": 1,  # checkout src path bootstrap precedes package import
    },
    "scripts/profile_parse.py": {
        "noqa": 5,  # checkout src path bootstrap precedes package imports
    },
    "scripts/windows_pytest.py": {
        "cast": 1,  # ctypes pointer conversion for Win32 token owner
    },
    "fuzzing/fuzz_harness.py": {
        "getattr": 1,  # dynamic reconstruction of a serialized exception class
    },
}


def _collect_aliases(tree: ast.AST) -> tuple[set[str], dict[str, str], dict[str, str]]:
    """Collect imported ``Any`` names, tracked call aliases, and module aliases."""
    any_names: set[str] = set()
    call_names: dict[str, str] = {}
    module_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in _CANONICAL_MODULES:
                    continue
                local = alias.asname or alias.name
                module_aliases[local] = alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in _CANONICAL_MODULES:
                continue
            module = node.module
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                if module in {"typing", "typing_extensions"} and alias.name == "Any":
                    any_names.add(local)
                if module in {"typing", "typing_extensions", "ctypes"} and alias.name == "cast":
                    call_names[local] = "cast"
                if module == "builtins" and alias.name in _TRACKED_BUILTINS:
                    call_names[local] = alias.name
    return any_names, call_names, module_aliases


def _call_category(node: ast.Call, call_names: Mapping[str, str], module_aliases: Mapping[str, str]) -> str | None:
    """Return the tracked builtin or cast-boundary category for one call."""
    func = node.func
    if isinstance(func, ast.Name):
        if func.id in call_names:
            return call_names[func.id]
        if func.id in _TRACKED_CALLS:
            return func.id
        return None
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        canonical = module_aliases.get(func.value.id, func.value.id)
        if canonical == "builtins" and func.attr in _TRACKED_BUILTINS:
            return func.attr
        if canonical in {"typing", "typing_extensions", "ctypes"} and func.attr == "cast":
            return "cast"
    return None


def _is_any_reference(
    node: ast.AST, any_names: Mapping[str, object] | set[str], module_aliases: Mapping[str, str]
) -> bool:
    """Return whether one AST node references ``Any`` or an imported typing alias."""
    if isinstance(node, ast.Name):
        return node.id == "Any" or node.id in any_names
    if isinstance(node, ast.Attribute) and node.attr == "Any" and isinstance(node.value, ast.Name):
        canonical = module_aliases.get(node.value.id, node.value.id)
        return canonical in {"typing", "typing_extensions"}
    return False


def _is_pyright_header(line: str) -> bool:
    """Return whether a comment carries a file-level pyright directive."""
    match = _PYRIGHT_COMMENT_RE.search(line)
    if match is None:
        return False
    return not match.group(1).lower().startswith("ignore")


def _comment_tokens(text: str) -> list[str]:
    """Return only real comment tokens, excluding text inside string literals."""
    return [
        token.string for token in tokenize.generate_tokens(io.StringIO(text).readline) if token.type == tokenize.COMMENT
    ]


def scan_file(path: Path) -> dict[str, int]:
    """Return the nonzero typing-ratchet counts for one Python file."""
    text = path.read_text(encoding="utf-8")
    counts = dict.fromkeys(CATEGORIES, 0)

    tree = ast.parse(text, filename=str(path))
    any_names, call_names, module_aliases = _collect_aliases(tree)
    for node in ast.walk(tree):
        if _is_any_reference(node, any_names, module_aliases):
            counts["any"] += 1
        if isinstance(node, ast.Call):
            category = _call_category(node, call_names, module_aliases)
            if category is not None:
                counts[category] += 1

    for comment in _comment_tokens(text):
        if _INLINE_IGNORE_RE.search(comment):
            counts["inline_ignore"] += 1
        if _is_pyright_header(comment):
            counts["pyright_header"] += 1
        if _NOQA_RE.search(comment):
            counts["noqa"] += 1
        if _PRAGMA_RE.search(comment):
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


def _missing_roots(root: Path) -> list[str]:
    """Return the scanned roots that do not exist under *root*."""
    return [area for area in SCANNED_ROOTS if not (root / area).is_dir()]


def scan_repository(root: Path) -> dict[str, dict[str, int]]:
    """Scan every scanned root and key counts by relative POSIX path."""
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
    """Compare observed counts with the exact allowlist and return clear failures."""
    violations: list[str] = []
    for path in sorted(set(observed) | set(allowlist)):
        counts = observed.get(path, {})
        allowed = allowlist.get(path, {})
        for category in sorted(set(counts) | set(allowed)):
            count = counts.get(category, 0)
            maximum = allowed.get(category, 0)
            if count > maximum:
                violations.append(f"{path}: {category}={count} exceeds allowlist maximum {maximum}")
            elif count < maximum:
                violations.append(
                    f"{path}: allowlist {category}={maximum} exceeds observed {count}; lower or remove it"
                )
    return violations


def run_ratchet(root: Path) -> list[str]:
    """Scan *root* and return every violation of the repository allowlist."""
    violations = [f"{area}: scanned root is missing" for area in _missing_roots(root)]
    files = _python_files(root)
    if not files and not violations:
        violations.append(f"{root}: no Python files found under scanned roots")
    observed = scan_repository(root)
    violations.extend(find_violations(observed, ALLOWLIST))
    return violations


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
            "Remove the occurrence, use a typed helper, or update the exact allowlist entry with its "
            "justified boundary in scripts/check_typing_ratchet.py.",
            file=sys.stderr,
        )
        return 1
    print("typing ratchet OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
