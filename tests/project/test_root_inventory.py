"""Root inventory and workspace sidecar enumeration from the source index."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sattline_parser.project import (
    ArtifactKind,
    FileMetadata,
    LoadMode,
    NameCollision,
    ProjectLoadError,
    ProjectLoadSession,
    ProjectLookup,
    RootInventory,
    SattLineProject,
    SourceIndex,
    UnitIdentity,
    classify_extension,
)

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: Prog\"
"""

_CODE = (
    _HEADER
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)


def _load_error_fields(error: ProjectLoadError) -> tuple[object, ...]:
    return (type(error), error.program, error.message, error.dependency, error.path, error.source_line)


def _write_inventory_tree(tmp_path: Path) -> tuple[Path, Path, RootInventory]:
    root_a = (tmp_path / "a" / "Lib").resolve()
    root_b = (tmp_path / "b" / "Other").resolve()
    write_file(root_a, "Alpha.s", "a")
    write_file(root_a, "beta.X", "bb")
    write_file(root_a, "Gamma.l", "c")
    write_file(root_a, "Delta.z", "dd")
    write_file(root_a, "Eps.g", "e")
    write_file(root_a, "Eta.y", "f")
    write_file(root_a, "Iota.p", "g")
    write_file(root_a, "Kappa.q", "h")
    write_file(root_a, "Notes.txt", "notes")
    write_file(root_a, "Pump.v2.s", "p")
    write_file(root_a, "Util.s", "util")
    write_file(root_a, "UTIL.s", "UTIL")
    (root_a / "Folder.s").mkdir()
    write_file(root_b, "Other.s", "other")
    write_file(root_b, "Other.l", "Alpha\n")
    return root_a, root_b, SourceIndex([root_a, root_b]).inventory()


def test_source_index_inventory_classifies_regular_files_in_order(
    tmp_path: Path,
    case_sensitive_fs: None,
) -> None:
    del case_sensitive_fs
    root_a, root_b, inventory = _write_inventory_tree(tmp_path)

    assert isinstance(inventory, RootInventory)
    assert inventory.roots == (root_a, root_b)
    assert [file.path.relative_to(file.root).as_posix() for file in inventory.files] == [
        "Alpha.s",
        "Delta.z",
        "Eps.g",
        "Eta.y",
        "Gamma.l",
        "Iota.p",
        "Kappa.q",
        "Notes.txt",
        "Pump.v2.s",
        "UTIL.s",
        "Util.s",
        "beta.X",
        "Other.l",
        "Other.s",
    ]
    by_rel = {file.path.relative_to(file.root).as_posix(): file for file in inventory.files}
    kinds = {
        "Alpha.s": (ArtifactKind.CODE, LoadMode.DRAFT),
        "beta.X": (ArtifactKind.CODE, LoadMode.OFFICIAL),
        "Gamma.l": (ArtifactKind.DEPS, LoadMode.DRAFT),
        "Delta.z": (ArtifactKind.DEPS, LoadMode.OFFICIAL),
        "Eps.g": (ArtifactKind.GRAPHICS, LoadMode.DRAFT),
        "Eta.y": (ArtifactKind.GRAPHICS, LoadMode.OFFICIAL),
        "Iota.p": (ArtifactKind.DISTRIBUTION, LoadMode.DRAFT),
        "Kappa.q": (ArtifactKind.DISTRIBUTION, LoadMode.OFFICIAL),
        "Notes.txt": (None, None),
    }
    for name, (kind, family) in kinds.items():
        assert by_rel[name].artifact_kind is kind
        assert by_rel[name].family is family
    assert by_rel["beta.X"].extension == ".x"
    assert by_rel["Alpha.s"].unit_identity == UnitIdentity.of("alpha")
    assert by_rel["Alpha.s"].unit_name_valid is True
    assert by_rel["Pump.v2.s"].unit_identity == UnitIdentity.of("Pump.v2")
    assert by_rel["Pump.v2.s"].unit_name_valid is False


def test_inventory_exposes_metadata_sidecars_and_collisions(
    tmp_path: Path,
    case_sensitive_fs: None,
) -> None:
    del case_sensitive_fs
    root_a, _root_b, inventory = _write_inventory_tree(tmp_path)
    for file in inventory.files:
        assert file.size == file.metadata.size
        assert file.metadata == FileMetadata.from_stat(file.path.stat())

    assert [file.name for file in inventory.sidecar_files] == ["Delta.z", "Gamma.l", "Other.l"]
    assert [file.name for file in inventory.code_files] == [
        "Alpha.s",
        "Pump.v2.s",
        "UTIL.s",
        "Util.s",
        "beta.X",
        "Other.s",
    ]
    assert len(inventory.collisions) == 1
    collision = inventory.collisions[0]
    assert isinstance(collision, NameCollision)
    assert collision.base == root_a
    assert collision.folded == UnitIdentity.of("util").key
    assert collision.extension == ".s"
    assert [path.name for path in collision.paths] == ["UTIL.s", "Util.s"]
    assert collision.winner.name == "UTIL.s"
    assert classify_extension(".S") == (ArtifactKind.CODE, LoadMode.DRAFT)
    assert classify_extension(".txt") == (None, None)


def test_inventory_never_reads_file_bodies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", "body")
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Main.g", "graphics")

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("inventory must not read a file body")

    with monkeypatch.context() as context:
        context.setattr(Path, "read_bytes", refuse)
        context.setattr(Path, "read_text", refuse)
        context.setattr(Path, "open", refuse)
        context.setattr(os, "open", refuse)
        inventory = SourceIndex([root.resolve()]).inventory()
        lookup_inventory = ProjectLookup([root], LoadMode.DRAFT).inventory()
        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            session_inventory = session.inventory()
        finally:
            session.close()

    assert [file.name for file in inventory.files] == ["Main.g", "Main.l", "Main.s"]
    assert lookup_inventory == inventory
    assert session_inventory == inventory


def test_inventory_defers_late_files_until_invalidate_and_keeps_order(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Zulu.x", "x")
    index = SourceIndex([root])
    assert [file.name for file in index.inventory().files] == ["Zulu.x"]

    late_z = write_file(root, "Zulu.s", "z")
    assert index.find_in_index(base=root.resolve(), name="Zulu", extensions=(".s",)) == late_z
    late_a = write_file(root, "Alpha.s", "a")
    lookup = ProjectLookup([root], LoadMode.DRAFT, index=index)
    assert lookup.find_code("Alpha") == late_a
    assert [file.name for file in index.inventory().files] == ["Zulu.x"]

    index.invalidate()
    assert [file.name for file in index.inventory().files] == ["Alpha.s", "Zulu.s", "Zulu.x"]


def test_inventory_defers_late_collision_until_invalidate(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    root = tmp_path / "Lib"
    write_file(root, "Util.s", "util")
    index = SourceIndex([root])
    first = index.inventory()
    assert [file.name for file in first.files] == ["Util.s"]
    assert first.collisions == ()

    late = write_file(root, "UTIL.s", "UTIL")
    index.add(base=root.resolve(), name="UTIL", path=late)
    stale = index.inventory()
    assert [file.name for file in stale.files] == ["Util.s"]
    assert stale.collisions == ()

    index.invalidate()
    fresh = index.inventory()
    assert [file.name for file in fresh.files] == ["UTIL.s", "Util.s"]
    assert len(fresh.collisions) == 1
    assert [path.name for path in fresh.collisions[0].paths] == ["UTIL.s", "Util.s"]


def test_inventory_is_stale_until_session_invalidate_after_root_edits(tmp_path: Path) -> None:
    root_a = tmp_path / "one" / "Shared"
    root_b = tmp_path / "two" / "Shared"
    write_file(root_a, "Main.s", "body")
    write_file(root_b, "Other.s", "other")
    session = ProjectLoadSession([root_a, root_b], LoadMode.DRAFT)
    try:
        first = session.inventory()
        assert first.roots == (root_a.resolve(),)
        assert [file.name for file in first.files] == ["Main.s"]

        write_file(root_a, "Added.s", "added")
        write_file(root_a, "Added.l", "Main\n")
        stale = session.inventory()
        assert [file.name for file in stale.files] == ["Main.s"]

        session.invalidate()
        fresh = session.inventory()
        assert [file.name for file in fresh.files] == ["Added.l", "Added.s", "Main.s"]
        assert [file.name for file in session.sidecar_cache.workspace_sidecars()] == ["Added.l"]
    finally:
        session.close()

    with pytest.raises(RuntimeError, match="closed"):
        session.inventory()
    with pytest.raises(RuntimeError, match="closed"):
        session.plan_project()


def test_inventory_reports_unreadable_root_as_load_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    root.mkdir()

    def fail(_path: Path) -> object:
        raise OSError(13, "Permission denied")

    with monkeypatch.context() as context:
        context.setattr(Path, "iterdir", fail)
        with pytest.raises(ProjectLoadError, match="cannot read"):
            SourceIndex([root]).inventory()


def test_inventory_rejects_missing_and_non_directory_roots_like_load(tmp_path: Path) -> None:
    missing = tmp_path / "absent"
    file_root = write_file(tmp_path / "file-root", "notes.txt", "not a library")
    for invalid in (missing, file_root):
        with pytest.raises(ProjectLoadError) as load_info:
            SattLineProject.load([invalid], LoadMode.DRAFT, ["Main"])
        with pytest.raises(ProjectLoadError) as index_info:
            SourceIndex([invalid]).inventory()
        with pytest.raises(ProjectLoadError) as lookup_info:
            ProjectLookup([invalid], LoadMode.DRAFT).inventory()
        assert _load_error_fields(index_info.value) == _load_error_fields(load_info.value)
        assert _load_error_fields(lookup_info.value) == _load_error_fields(load_info.value)


def test_inventory_uses_effective_shadowed_roots(tmp_path: Path) -> None:
    first = tmp_path / "one" / "Shared"
    second = tmp_path / "two" / "Shared"
    write_file(first, "Alpha.s", "a")
    write_file(second, "Beta.s", "b")

    for inventory in (
        SourceIndex([first, second]).inventory(),
        ProjectLookup([first, second], LoadMode.DRAFT).inventory(),
    ):
        assert inventory.roots == (first.resolve(),)
        assert [file.name for file in inventory.files] == ["Alpha.s"]


def test_inventory_revalidates_removed_or_replaced_session_root(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        root.rename(tmp_path / "moved")
        with pytest.raises(ProjectLoadError) as load_missing:
            SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        with pytest.raises(ProjectLoadError) as inventory_missing:
            session.inventory()
        assert _load_error_fields(inventory_missing.value) == _load_error_fields(load_missing.value)
    finally:
        session.close()

    replaced = tmp_path / "Replaced"
    write_file(replaced, "Main.s", _CODE)
    replaced_session = ProjectLoadSession([replaced], LoadMode.DRAFT)
    try:
        replaced.rename(tmp_path / "old-replaced")
        replaced.write_text("regular file", encoding="utf-8")
        with pytest.raises(ProjectLoadError) as load_file:
            SattLineProject.load([replaced], LoadMode.DRAFT, ["Main"], session=replaced_session)
        with pytest.raises(ProjectLoadError) as inventory_file:
            replaced_session.inventory()
        assert _load_error_fields(inventory_file.value) == _load_error_fields(load_file.value)
    finally:
        replaced_session.close()
