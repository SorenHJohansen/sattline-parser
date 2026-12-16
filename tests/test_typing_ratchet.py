"""Tests for the typing ratchet scanner and allowlist checks."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

import pytest

from ._typing_support import assert_isinstance

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "check_typing_ratchet.py"


@runtime_checkable
class _TypingRatchetModule(Protocol):
    def scan_file(self, path: Path) -> dict[str, int]: ...

    def scan_repository(self, root: Path) -> dict[str, dict[str, int]]: ...

    def find_violations(
        self,
        observed: Mapping[str, Mapping[str, int]],
        allowlist: Mapping[str, Mapping[str, int]],
    ) -> list[str]: ...

    def run_ratchet(self, root: Path) -> list[str]: ...

    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_module() -> _TypingRatchetModule:
    spec = importlib.util.spec_from_file_location("check_typing_ratchet", _SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return assert_isinstance(module, _TypingRatchetModule)


def _comment(body: str) -> str:
    return "# " + body


ratchet = _load_module()


def test_scan_file_counts_ast_and_directives(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    source = (
        "\n".join(
            [
                "from __future__ import annotations",
                "from typing import Any, cast",
                "import ctypes",
                "class Box:",
                "    value: Any",
                "    def read(self, obj: object, loader: object) -> int:",
                "        cast(int, obj)",
                "        getattr(obj, 'value', None)",
                "        hasattr(obj, 'value')",
                "        setattr(obj, 'value', 1)",
                "        obj.setattr(obj, 'value', 1)",
                "        ctypes.cast(obj, ctypes.c_void_p)",
                "        return 1",
                _comment("noqa: PLC0415"),
                _comment("type: ignore[attr-defined]"),
                _comment("ruff: noqa: N802"),
                _comment("pyright: ignore[reportUnknownVariableType]"),
                _comment("pyright: reportUnusedClass=false"),
                _comment("pragma: no cover"),
            ]
        )
        + "\n"
    )
    sample.write_text(source, encoding="utf-8")

    assert ratchet.scan_file(sample) == {
        "any": 1,
        "cast": 2,
        "getattr": 1,
        "hasattr": 1,
        "setattr": 1,
        "inline_ignore": 2,
        "pyright_header": 1,
        "noqa": 2,
        "pragma": 1,
    }


def test_scan_repository_keys_paths_relative_to_the_root(tmp_path: Path) -> None:
    module = tmp_path / "src" / "package" / "module.py"
    module.parent.mkdir(parents=True)
    module.write_text("value = getattr(object(), 'name', None)\n", encoding="utf-8")

    assert ratchet.scan_repository(tmp_path) == {
        "src/package/module.py": {"getattr": 1},
    }


def test_scan_repository_includes_all_strict_roots(tmp_path: Path) -> None:
    observed: dict[str, dict[str, int]] = {}
    for area in ("src", "tests", "benchmarks", "fuzzing", "scripts"):
        module = tmp_path / area / "sample.py"
        module.parent.mkdir(parents=True)
        module.write_text("value: Any = 1\n", encoding="utf-8")
        observed[f"{area}/sample.py"] = {"any": 1}

    assert ratchet.scan_repository(tmp_path) == observed


def test_find_violations_requires_exact_allowlist_counts() -> None:
    observed: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 1}}
    allowlist: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 3}}

    assert ratchet.find_violations(observed, allowlist) == [
        "src/sample.py: allowlist cast=3 exceeds observed 1; lower or remove it"
    ]


def test_find_violations_reports_stale_unused_entries() -> None:
    observed: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 1}}
    allowlist: dict[str, dict[str, int]] = {
        "src/sample.py": {"cast": 1, "getattr": 1},
        "src/deleted.py": {"any": 1},
    }

    assert ratchet.find_violations(observed, allowlist) == [
        "src/deleted.py: allowlist any=1 exceeds observed 0; lower or remove it",
        "src/sample.py: allowlist getattr=1 exceeds observed 0; lower or remove it",
    ]


def test_find_violations_reports_new_category_and_new_file() -> None:
    observed: dict[str, dict[str, int]] = {
        "src/sample.py": {"cast": 2, "getattr": 1},
        "tests/new.py": {"any": 1},
    }
    allowlist: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 1}}

    assert ratchet.find_violations(observed, allowlist) == [
        "src/sample.py: cast=2 exceeds allowlist maximum 1",
        "src/sample.py: getattr=1 exceeds allowlist maximum 0",
        "tests/new.py: any=1 exceeds allowlist maximum 0",
    ]


def test_current_repository_passes_the_ratchet() -> None:
    assert ratchet.run_ratchet(_REPO_ROOT) == []


def test_main_reports_clean_repository(capsys: pytest.CaptureFixture[str]) -> None:
    assert ratchet.main(["--root", str(_REPO_ROOT)]) == 0
    assert "typing ratchet OK" in capsys.readouterr().out


def _make_scanned_roots(tmp_path: Path) -> None:
    for area in ("src", "tests", "benchmarks", "fuzzing", "scripts"):
        (tmp_path / area).mkdir(exist_ok=True)


def test_main_reports_injected_violation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _make_scanned_roots(tmp_path)
    file = tmp_path / "tests" / "new.py"
    file.write_text("value: Any = 1\n", encoding="utf-8")

    assert ratchet.main(["--root", str(tmp_path)]) == 1
    assert "tests/new.py: any=1 exceeds allowlist maximum 0" in capsys.readouterr().err


def test_scan_file_resolves_import_aliases_and_qualified_calls(tmp_path: Path) -> None:
    sample = tmp_path / "aliases.py"
    sample.write_text(
        "\n".join(
            [
                "import typing as t",
                "from typing import Any as A, cast as c",
                "import builtins",
                "import builtins as b",
                "from builtins import getattr as g, hasattr as h, setattr as s",
                "import ctypes as ct",
                "from ctypes import cast as ccast",
                "x: A",
                "y: t.Any",
                "c(int, x)",
                "t.cast(int, x)",
                "ct.cast(x, ct.c_void_p)",
                "ccast(x, ct.c_void_p)",
                "b.getattr(x, 'a', None)",
                "builtins.setattr(x, 'a', 1)",
                "g(x, 'a', None)",
                "h(x, 'a')",
                "s(x, 'a', 1)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert ratchet.scan_file(sample) == {
        "any": 2,
        "cast": 4,
        "getattr": 2,
        "hasattr": 1,
        "setattr": 2,
    }


def test_scan_file_ignores_directive_text_inside_strings_and_counts_no_branch(tmp_path: Path) -> None:
    sample = tmp_path / "directives.py"
    sample.write_text(
        "\n".join(
            [
                'text = "# noqa # pragma: no cover # type: ignore"',
                _comment("pragma: no branch"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert ratchet.scan_file(sample) == {"pragma": 1}


def test_run_ratchet_fails_closed_on_missing_roots_and_empty_trees(tmp_path: Path) -> None:
    violations = ratchet.run_ratchet(tmp_path)
    assert [violation for violation in violations if "scanned root is missing" in violation] == [
        "src: scanned root is missing",
        "tests: scanned root is missing",
        "benchmarks: scanned root is missing",
        "fuzzing: scanned root is missing",
        "scripts: scanned root is missing",
    ]

    _make_scanned_roots(tmp_path)
    assert f"{tmp_path.resolve()}: no Python files found under scanned roots" in ratchet.run_ratchet(tmp_path)
