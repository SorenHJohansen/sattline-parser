"""Tests for default target discovery (``project/targets.py``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import (
    LoadMode,
    TargetDiscoveryError,
    UnitIdentity,
    discover_targets,
)
from sattline_parser.project.targets import SourceDiscoveryScope, source_discovery_scope

from ._support import write_file


def test_discover_targets_collects_direct_code_units_sorted_and_unique(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Beta.s")
    write_file(root, "Alpha.s")
    write_file(root, "Alpha.x")
    write_file(root, "Nested/Gamma.s")
    write_file(root, "Pump.v2.s")
    write_file(root, "Notes.txt")
    (root / "Folder.s").mkdir(parents=True)

    assert discover_targets([root], mode=LoadMode.DRAFT) == ("Alpha", "Beta")


def test_discover_targets_respects_mode_and_strict(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "DraftOnly.s")
    write_file(root, "OfficialOnly.x")
    write_file(root, "Both.s")
    write_file(root, "Both.x")

    assert discover_targets([root], mode=LoadMode.DRAFT) == ("Both", "DraftOnly", "OfficialOnly")
    assert discover_targets([root], mode=LoadMode.OFFICIAL) == ("Both", "OfficialOnly")
    assert discover_targets([root], mode=LoadMode.OFFICIAL, strict=False) == ("Both", "DraftOnly", "OfficialOnly")


def test_discover_targets_uses_ordered_lookup_bases(tmp_path: Path) -> None:
    first = tmp_path / "a" / "Lib"
    second = tmp_path / "b" / "Lib"
    write_file(first, "First.s")
    write_file(second, "Second.s")

    assert discover_targets([first, second], mode=LoadMode.DRAFT) == ("First",)
    assert discover_targets([], mode=LoadMode.DRAFT) == ()


def test_discover_targets_empty_root_returns_empty(tmp_path: Path) -> None:
    assert discover_targets([tmp_path], mode=LoadMode.DRAFT) == ()


def test_discover_targets_missing_root_raises_with_path(tmp_path: Path) -> None:
    missing = tmp_path / "Absent"

    with pytest.raises(TargetDiscoveryError) as excinfo:
        discover_targets([missing], mode=LoadMode.DRAFT)

    error = excinfo.value
    assert isinstance(error, ValueError)
    assert error.root == missing
    assert error.detail == "no such file or directory"
    assert str(error) == f"cannot read {missing}: no such file or directory"


def test_discover_targets_file_root_is_not_a_directory(tmp_path: Path) -> None:
    root = write_file(tmp_path, "notes.txt", "not a library")

    with pytest.raises(TargetDiscoveryError) as excinfo:
        discover_targets([root], mode=LoadMode.DRAFT)

    assert excinfo.value.root == root
    assert excinfo.value.detail == "not a directory"


def test_discover_targets_reports_probe_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "probe"
    root.mkdir()
    real_exists = Path.exists

    def failing_exists(self: Path) -> bool:
        if self == root:
            raise OSError("probe failed")
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", failing_exists)

    with pytest.raises(TargetDiscoveryError) as excinfo:
        discover_targets([root], mode=LoadMode.DRAFT)

    assert excinfo.value.root == root
    assert excinfo.value.detail == "probe failed"


def test_discover_targets_reports_iterdir_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = (tmp_path / "walk").resolve()
    root.mkdir()
    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> object:
        if self == root:
            raise OSError(13, "Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    with pytest.raises(TargetDiscoveryError) as excinfo:
        discover_targets([root], mode=LoadMode.DRAFT)

    assert excinfo.value.root == root
    assert excinfo.value.detail == "Permission denied"
    assert str(excinfo.value) == f"cannot read {root}: Permission denied"


def test_scope_added_units_tolerates_a_missing_root(tmp_path: Path) -> None:
    scope = SourceDiscoveryScope(
        roots=(tmp_path / "Absent",),
        mode=LoadMode.DRAFT,
        strict=True,
        target_identities=None,
        baseline=frozenset(),
    )

    assert scope.added_units() == ()


def test_explicit_scope_with_missing_root_keeps_targets_and_recovers_later(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    scope = source_discovery_scope(
        [root],
        mode=LoadMode.DRAFT,
        strict=True,
        targets=("Main",),
        default_targets=False,
    )

    assert scope.target_identities == frozenset({UnitIdentity.of("Main").key})
    assert scope.baseline == frozenset()

    write_file(root, "Main.s")
    write_file(root, "Other.s")

    assert scope.added_units() == ("Main",)
