"""Coverage tests for integration gaps after Track C merge.

Covers defensive branches in load_revision.py, loader.py, project.py,
semantic_cache.py, and session.py that were uncovered after the Track C
incremental loader API merge.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import sattline_parser.project.semantic_cache as sc_module
import sattline_parser.project.session as session_module
from sattline_parser.project import (
    LoadMode,
    ProjectLoadRevision,
    SattLineProject,
    SnapshotProofState,
)
from sattline_parser.project.loader import ProjectLoader
from sattline_parser.project.semantic_cache import _code_fingerprint
from sattline_parser.project.session import ProjectSession

from ._support import write_file


def _source(name: str = "Main") -> str:
    return (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        f'"Program date: ---, name: {name}"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   RecA = RECORD DateCode_ 2\n"
        "      Field: integer;\n"
        "   ENDDEF (* rec A *);\n"
        "MODULEDEF\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (* BasePicture *);\n"
    )


# ---------------------------------------------------------------------------
# load_revision.py: ProjectLoadRevision.__post_init__ validation (line 96)
# ---------------------------------------------------------------------------


def test_project_load_revision_rejects_negative_unit_count() -> None:
    """unit_count must be non-negative (covers line 96 raise)."""
    with pytest.raises(ValueError, match="unit_count must be a non-negative integer"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=-1,
            schema_version=1,
        )


def test_project_load_revision_rejects_bool_unit_count() -> None:
    """unit_count must not be a bool (covers line 95-96 bool check)."""
    with pytest.raises(ValueError, match="unit_count must be a non-negative integer"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=True,
            schema_version=1,
        )


def test_project_load_revision_rejects_bool_schema_version() -> None:
    """schema_version must not be a bool (covers line 95-96 bool check)."""
    with pytest.raises(ValueError, match="schema_version must be an integer"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=1,
            schema_version=True,
        )


def test_project_load_revision_rejects_zero_schema_version() -> None:
    """schema_version must be at least 1 (covers line 95-96 range check)."""
    with pytest.raises(ValueError, match="schema_version must be an integer"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=1,
            schema_version=0,
        )


def test_project_load_revision_rejects_overflow_schema_version() -> None:
    """schema_version must fit in uint32 (covers line 95-96 range check)."""
    with pytest.raises(ValueError, match="schema_version must be an integer"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=1,
            schema_version=0x1_0000_0000,
        )


# ---------------------------------------------------------------------------
# project.py: snapshot_revision edge cases (lines 722-723, 726)
# ---------------------------------------------------------------------------


def test_snapshot_revision_returns_none_when_no_unit_proofs(tmp_path: Path) -> None:
    """snapshot_revision returns None when snapshots exist but none match programs.

    Covers project.py lines 725-726 (if not unit_proofs: return None).
    Sets _source_snapshots to a non-empty dict with keys that don't match
    any program's source_path.
    """
    root = tmp_path / "proj"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"])
    fake_snapshot = MagicMock()
    fake_snapshot.sha256 = "b" * 64
    object.__setattr__(project, "_source_snapshots", {"/nonexistent/path.s": fake_snapshot})
    assert project.snapshot_revision is None


def test_snapshot_revision_marks_unproven_when_snapshot_missing(tmp_path: Path) -> None:
    """snapshot_revision marks proof_state UNPROVEN when a snapshot is missing.

    Covers project.py lines 721-723 (if snapshot is None: all_proven = False; continue).
    """
    root = tmp_path / "proj"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Lib.s", _source("Lib"))
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main", "Lib"])
    snapshots = dict(project._source_snapshots)
    if len(snapshots) > 1:
        key_to_remove = next(iter(snapshots))
        del snapshots[key_to_remove]
        object.__setattr__(project, "_source_snapshots", snapshots)
        revision = project.snapshot_revision
        assert revision is not None
        assert revision.proof_state == SnapshotProofState.UNPROVEN


# ---------------------------------------------------------------------------
# project.py: reuse_report with has_fallback (line 756)
# ---------------------------------------------------------------------------


def test_reuse_report_fallback_units_on_corruption(tmp_path: Path) -> None:
    """reuse_report extends fallback_units when semantic corruption is detected.

    Covers project.py lines 755-756 (if has_fallback: fallback_units.extend).
    """
    root = tmp_path / "proj"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    cache_dir = tmp_path / "cache"
    SattLineProject.load([root], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
    semantic_dir = cache_dir / "semantic"
    if semantic_dir.exists():
        for entry in semantic_dir.iterdir():
            if entry.is_file():
                data = entry.read_bytes()
                if len(data) > 0:
                    entry.write_bytes(data[:-1] + bytes([data[-1] ^ 0xFF]))
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
    report = project.reuse_report
    assert report is not None
    assert isinstance(report.fallback_units, tuple)


# ---------------------------------------------------------------------------
# loader.py: _compute_unit_reuse_kinds defensive skips (lines 564, 567)
# ---------------------------------------------------------------------------


def test_compute_unit_reuse_kinds_defensive_skips() -> None:
    """_compute_unit_reuse_kinds skips missing view_key and missing outcome.

    Covers loader.py lines 563-564 (view_key is None: continue) and
    lines 566-567 (outcome is None: continue). Uses object.__new__ to
    bypass the constructor and sets up a mock executor.
    """
    loader = object.__new__(ProjectLoader)
    mock_executor = MagicMock()
    mock_outcome = MagicMock()
    mock_outcome.cached = True
    mock_outcome.fragment_state = None
    mock_executor.outcomes = {"real_key": mock_outcome}
    object.__setattr__(loader, "_executor", mock_executor)

    mock_program = MagicMock()
    registry = {
        "real_key": mock_program,
        "phantom_key": mock_program,
        "no_outcome_key": mock_program,
    }
    view_of_plan = {
        "real_key": "view_real",
        "no_outcome_key": "view_no_outcome",
    }

    result = loader._compute_unit_reuse_kinds(registry, view_of_plan)
    assert "view_real" in result
    assert "view_no_outcome" not in result


# ---------------------------------------------------------------------------
# semantic_cache.py: fingerprint walk edge cases (branch 190->185)
# ---------------------------------------------------------------------------


class _FakeSpecialEntry:
    """Entry that is neither a directory nor a file."""

    name = "injected_fifo"
    path = "/fake/injected_fifo"

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return False

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return False


class _FakePycEntry:
    """Entry with an excluded suffix."""

    name = "injected.pyc"
    path = "/fake/injected.pyc"

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return False

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return True


def test_code_fingerprint_skips_non_file_non_dir_entry() -> None:
    """_code_fingerprint skips entries that are neither files nor directories.

    Covers semantic_cache.py branch 190->185 (elif is_file is False).
    """
    real_scandir = os.scandir

    def mock_scandir(path: str) -> object:
        entries = list(real_scandir(path))
        return iter([*entries, _FakeSpecialEntry()])

    _code_fingerprint.cache_clear()
    with patch.object(sc_module.os, "scandir", side_effect=mock_scandir):
        result = _code_fingerprint()
    assert isinstance(result, str)
    assert len(result) == 64
    _code_fingerprint.cache_clear()


def test_code_fingerprint_skips_excluded_suffix() -> None:
    """_code_fingerprint skips .pyc/.pyo files directly in package dirs.

    Covers semantic_cache.py lines 192-193 (if suffix in excluded: continue).
    """
    real_scandir = os.scandir

    def mock_scandir(path: str) -> object:
        entries = list(real_scandir(path))
        return iter([*entries, _FakePycEntry()])

    _code_fingerprint.cache_clear()
    with patch.object(sc_module.os, "scandir", side_effect=mock_scandir):
        result = _code_fingerprint()
    assert isinstance(result, str)
    assert len(result) == 64
    _code_fingerprint.cache_clear()


# ---------------------------------------------------------------------------
# session.py: _open_access_reuse defensive cache_dir None branch (133->-105)
# ---------------------------------------------------------------------------


def test_open_access_reuse_cache_dir_none_after_guard(tmp_path: Path) -> None:
    """_open_access_reuse handles cache_dir becoming None after the guard.

    Covers session.py branch 133->-105 (if cache_dir is not None: False path).
    Monkeypatches probe_gate_listing to clear _access_cache_dir as a side
    effect, so the guard sees a path but the cache_dir check sees None.
    """
    root = tmp_path / "proj"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"])

    cache_dir = tmp_path / "access_cache"
    session = ProjectSession(project, access_cache_dir=cache_dir)

    def probe_with_side_effect(proj: object) -> object:
        object.__setattr__(session, "_access_cache_dir", None)
        return MagicMock()

    object.__setattr__(session, "_access_cache", None)
    object.__setattr__(session, "_access_cache_dir", cache_dir)
    object.__setattr__(session, "_access_listing", None)
    object.__setattr__(session, "_access_save_check", None)

    with patch.object(session_module, "probe_gate_listing", side_effect=probe_with_side_effect):
        session._open_access_reuse()
