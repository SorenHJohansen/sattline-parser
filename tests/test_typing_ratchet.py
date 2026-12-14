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


def test_find_violations_allows_counts_below_the_maximum() -> None:
    observed: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 1}}
    allowlist: dict[str, dict[str, int]] = {"src/sample.py": {"cast": 3}}

    assert ratchet.find_violations(observed, allowlist) == []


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


def test_main_reports_injected_violation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "tests" / "new.py"
    file.parent.mkdir()
    file.write_text("value: Any = 1\n", encoding="utf-8")

    assert ratchet.main(["--root", str(tmp_path)]) == 1
    assert "tests/new.py: any=1 exceeds allowlist maximum 0" in capsys.readouterr().err
