"""Metadata-validated sidecar declaration cache and session reuse."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from sattline_parser.project import (
    DependencyDeclarations,
    LoadMode,
    LoadStatsTracker,
    ProjectLoadSession,
    SattLineProject,
    SidecarDeclarationCache,
    SourceIndex,
    UnitIdentity,
)

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: {name}\"
"""

_CODE = (
    _HEADER.format(name="Prog")
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)


def test_sidecar_cache_validates_metadata_and_invalidates(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    sidecar = write_file(root, "Main.l", "Lib\n")
    cache = SidecarDeclarationCache(SourceIndex([root.resolve()]))
    stats = LoadStatsTracker()
    cache.bind_stats(stats)

    first = cache.read(sidecar)
    assert first.spellings == ("Lib",)
    assert (cache.hits, cache.misses) == (0, 1)
    assert stats.files_stat_ed == 1
    assert stats.sidecar_reads == 1
    assert stats.bytes_read == len("Lib\n")

    second = cache.read(sidecar)
    assert second == first
    assert (cache.hits, cache.misses) == (1, 1)
    assert stats.files_stat_ed == 2
    assert stats.sidecar_reads == 1
    assert stats.bytes_read == len("Lib\n")

    before = sidecar.stat()
    sidecar.write_bytes(b"Dep\n")
    os.utime(sidecar, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    third = cache.read(sidecar)
    assert third.spellings == ("Dep",)
    assert (cache.hits, cache.misses) == (1, 2)
    assert stats.sidecar_reads == 2
    assert stats.bytes_read == 2 * len("Lib\n")

    cache.invalidate()
    fourth = cache.read(sidecar)
    assert fourth.spellings == ("Dep",)
    assert (cache.hits, cache.misses) == (1, 3)
    assert stats.sidecar_reads == 3


def test_sidecar_cache_failure_and_stale_misses(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    sidecar = write_file(root, "Main.l", "Lib\n")
    cache = SidecarDeclarationCache(SourceIndex([root.resolve()]))

    def reject(_raw_bytes: bytes) -> DependencyDeclarations:
        raise UnicodeError("bad encoding")

    with pytest.raises(UnicodeError, match="bad encoding"):
        cache.read(sidecar, reader=reject)
    assert (cache.hits, cache.misses) == (0, 1)

    assert cache.read(sidecar).spellings == ("Lib",)
    assert cache.read(sidecar).spellings == ("Lib",)
    assert (cache.hits, cache.misses) == (1, 2)

    sidecar.write_text("Changed\n", encoding="cp1252")

    def reject_oserror(_raw_bytes: bytes) -> DependencyDeclarations:
        raise OSError("cannot read")

    with pytest.raises(OSError, match="cannot read"):
        cache.read(sidecar, reader=reject_oserror)
    assert (cache.hits, cache.misses) == (1, 3)
    assert cache.read(sidecar).spellings == ("Changed",)
    assert (cache.hits, cache.misses) == (1, 4)

    sidecar.unlink()
    with pytest.raises(FileNotFoundError):
        cache.read(sidecar)
    assert (cache.hits, cache.misses) == (1, 5)
    sidecar.write_text("Again\n", encoding="cp1252")
    assert cache.read(sidecar).spellings == ("Again",)
    assert (cache.hits, cache.misses) == (1, 6)


def test_workspace_sidecars_use_cached_inventory_without_extra_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = (tmp_path / "Lib").resolve()
    write_file(root, "Main.s", "body")
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Other.z", "Main\n")
    write_file(root, "Notes.txt", "notes")
    (root / "Folder.l").mkdir()
    listings: list[Path] = []
    original = Path.iterdir

    def counting(self: Path) -> Iterator[Path]:
        listings.append(self)
        return original(self)

    monkeypatch.setattr(Path, "iterdir", counting)
    index = SourceIndex([root])
    cache = SidecarDeclarationCache(index)

    first = cache.workspace_sidecars()
    assert [file.name for file in first] == ["Main.l", "Other.z"]
    assert all(file.root == root for file in first)
    assert first[0].unit_identity == UnitIdentity.of("Main")
    assert first[0].family is LoadMode.DRAFT
    assert first[1].family is LoadMode.OFFICIAL
    assert cache.workspace_sidecars() == first
    assert index.inventory().sidecar_files == first
    assert listings == [root]


def test_session_load_reuses_sidecar_cache_and_invalidate_clears(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _CODE)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        first = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert first.load_stats.sidecar_reads == 1
        cache = session.sidecar_cache
        assert cache.misses == 1
        assert cache.hits == 0

        second = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert second.load_stats.sidecar_reads == 0
        assert cache.hits == 1
        assert cache.misses == 1

        write_file(root, "Other.s", _CODE)
        (root / "Main.l").write_text("Other\n", encoding="cp1252")
        third = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert set(third.programs()) == {"main", "other"}
        assert third.load_stats.sidecar_reads == 1
        assert cache.hits == 1
        assert cache.misses == 2

        session.invalidate()
        fourth = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert set(fourth.programs()) == {"main", "other"}
        assert fourth.load_stats.sidecar_reads == 1
        assert cache.hits == 1
        assert cache.misses == 3
    finally:
        session.close()
