"""Load-time source proof, public snapshot helpers, and cached identifier fold."""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from pathlib import Path

import pytest

import sattline_parser
from sattline_parser import fold_identifier
from sattline_parser.project import (
    DependencyDeclarations,
    LoadedShallowTarget,
    LoadedTarget,
    LoadMode,
    ProjectLoader,
    ProjectLoadSession,
    ProjectSession,
    SattLineProject,
    SidecarDeclarationCache,
    SourceIndex,
    SourceSnapshot,
    TargetLoadResult,
    source_snapshot,
)
from sattline_parser.project import executor as executor_module
from sattline_parser.project import session as session_module
from sattline_parser.project.dependencies import parse_dependency_text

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

_GRAPHICS = " 5\n 0\n"
_DISTRIBUTION = (
    'DistributionData\n ( Version "Distributiondata version 1.0" )\nSourceCodeSystems\n (  )\nExecutingSystems\n (  )\n'
)


def _write_tree(root: Path) -> dict[str, Path]:
    return {
        "main": write_file(root, "Main.s", _CODE),
        "main_sidecar": write_file(root, "Main.l", "Lib\n"),
        "lib": write_file(root, "Lib.s", _CODE),
        "graphics": write_file(root, "Main.g", _GRAPHICS),
        "distribution": write_file(root, "Main.p", _DISTRIBUTION),
    }


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_source_snapshot_exposes_path_metadata_and_exact_digest(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", _CODE)
    status = path.stat()

    snapshot = source_snapshot(path)

    assert snapshot == SourceSnapshot(
        path=path,
        size=len(_CODE.encode("utf-8")),
        mtime_ns=status.st_mtime_ns,
        ctime_ns=status.st_ctime_ns,
        sha256=_digest(path),
    )


def test_source_snapshot_hashes_supplied_bytes_and_never_re_resolves_from_disk(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", "changed on disk")

    snapshot = source_snapshot(path, b"exact bytes")

    assert snapshot is not None
    assert snapshot.size == len(b"exact bytes")
    assert snapshot.sha256 == hashlib.sha256(b"exact bytes").hexdigest()


def test_source_snapshot_changed_bytes_change_the_proof(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", "alpha")
    first = source_snapshot(path)
    assert first is not None

    path.write_bytes(b"bravo")

    second = source_snapshot(path)
    assert second is not None
    assert second != first
    assert second.sha256 == hashlib.sha256(b"bravo").hexdigest()
    assert second.size == 5


@pytest.mark.skipif(os.name != "posix", reason="POSIX modification and status-change metadata")
def test_source_snapshot_detects_a_same_size_restored_mtime_edit_on_posix(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", "alpha")
    original = source_snapshot(path)
    assert original is not None
    status = path.stat()

    path.write_bytes(b"bravo")
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))

    edited = source_snapshot(path)
    assert edited is not None
    assert (edited.mtime_ns, edited.size) == (original.mtime_ns, original.size)
    assert edited.ctime_ns != original.ctime_ns
    assert edited.sha256 == hashlib.sha256(b"bravo").hexdigest()
    assert edited.sha256 != original.sha256


def test_source_snapshot_windows_fallback_hashes_even_with_an_unchanged_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows metadata cannot prove content unchanged, so the bytes always decide."""
    path = write_file(tmp_path, "Main.s", "alpha")
    original = source_snapshot(path)
    assert original is not None
    status = path.stat()
    path.write_bytes(b"bravo")

    def unchanged_stat(self: Path, *_args: object, **_kwargs: object) -> os.stat_result:
        del self
        return status

    monkeypatch.setattr(Path, "stat", unchanged_stat)

    edited = source_snapshot(path)

    assert edited is not None
    assert replace(edited, sha256=original.sha256) == original
    assert edited.sha256 == hashlib.sha256(b"bravo").hexdigest()
    assert edited.sha256 != original.sha256


def test_source_snapshot_returns_none_for_missing_and_unreadable_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert source_snapshot(tmp_path / "Missing.s") is None
    assert source_snapshot(tmp_path) is None
    assert source_snapshot(tmp_path, b"bytes for a directory") is None

    path = write_file(tmp_path, "Main.s", _CODE)

    def refuse_read(self: Path) -> bytes:
        del self
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_bytes", refuse_read)
    assert source_snapshot(path) is None


def test_source_snapshot_is_public_through_the_documented_project_surface() -> None:
    assert "SourceSnapshot" in sattline_parser.project.__all__
    assert "source_snapshot" in sattline_parser.project.__all__
    assert sattline_parser.SourceSnapshot is SourceSnapshot
    assert sattline_parser.source_snapshot is source_snapshot


def test_fold_identifier_is_the_public_cached_identifier_key() -> None:
    assert "fold_identifier" in sattline_parser.__all__
    assert fold_identifier("Library") == fold_identifier("library")
    assert fold_identifier("Straße") == fold_identifier("STRAßE")
    assert fold_identifier("Straße") != fold_identifier("STRASSE")
    assert fold_identifier.cache_info().maxsize == 65536


def test_target_load_proves_every_artifact_it_read(tmp_path: Path) -> None:
    files = _write_tree(tmp_path)

    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"])

    assert set(project.source_snapshots) == set(files.values())
    for path in files.values():
        snapshot = project.source_snapshots[path]
        fresh = source_snapshot(path)
        assert fresh is not None
        if os.name == "nt":
            snapshot = replace(snapshot, ctime_ns=0)
            fresh = replace(fresh, ctime_ns=0)
        assert snapshot == fresh
        assert snapshot.path == path
        assert snapshot.sha256 == _digest(path)
    assert project.load_stats.bytes_hashed >= sum(path.stat().st_size for path in files.values())


def test_warm_load_keeps_the_same_proof_without_rewriting_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        cold = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session)
        warm = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session)
    finally:
        session.close()

    assert warm.source_snapshots == cold.source_snapshots
    assert warm.cache_info.ast_hits == 2
    assert warm.cache_info.ast_misses == 0
    assert set(warm.source_snapshots) == set(files.values())
    assert all(snapshot.sha256 == _digest(snapshot.path) for snapshot in warm.source_snapshots.values())


def test_a_same_size_restored_mtime_edit_changes_the_loaded_proof(tmp_path: Path) -> None:
    main = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
    status = main.stat()
    edited = _CODE.replace("name: Prog", "name: Proq")
    assert len(edited) == len(_CODE)
    main.write_bytes(edited.encode("utf-8"))
    os.utime(main, ns=(status.st_atime_ns, status.st_mtime_ns))

    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)

    assert project.get("Main").code.program_name == "Proq"
    assert project.source_snapshots[main].sha256 == hashlib.sha256(edited.encode("utf-8")).hexdigest()


def test_disabling_companions_omits_their_proof(tmp_path: Path) -> None:
    files = _write_tree(tmp_path)

    no_graphics = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], load_graphics=False)
    assert set(no_graphics.source_snapshots) == set(files.values()) - {files["graphics"]}

    no_distribution = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], load_distribution=False)
    assert set(no_distribution.source_snapshots) == set(files.values()) - {files["distribution"]}

    neither = SattLineProject.load(
        [tmp_path],
        LoadMode.DRAFT,
        ["Main"],
        load_graphics=False,
        load_distribution=False,
    )
    assert set(neither.source_snapshots) == set(files.values()) - {files["graphics"], files["distribution"]}


def test_loader_results_expose_source_snapshot_proof(tmp_path: Path) -> None:
    files = _write_tree(tmp_path)

    loader = ProjectLoader(roots=[tmp_path], mode=LoadMode.DRAFT, debug=None, cache_dir=None)
    loader.resolve(["Main"])
    try:
        assert set(loader.source_snapshots) == set(files.values())
        assert loader.source_snapshots[files["main"]] == source_snapshot(files["main"])
    finally:
        loader.close()

    many = ProjectLoader(roots=[tmp_path], mode=LoadMode.DRAFT, debug=None, cache_dir=None, defer_validation=True)
    loaded, failures = many.resolve_many(["Main"])
    try:
        assert failures == {}
        target = loaded["Main"]
        assert isinstance(target, LoadedTarget)
        assert set(target.source_snapshots) == set(files.values())
        assert target.source_snapshots[files["main"]].sha256 == _digest(files["main"])
    finally:
        many.close()

    shallow_loader = ProjectLoader(roots=[tmp_path], mode=LoadMode.DRAFT, debug=None, cache_dir=None)
    shallow = shallow_loader.resolve_shallow("Main")
    try:
        assert isinstance(shallow, LoadedShallowTarget)
        assert set(shallow.source_snapshots) == set(files.values())
        assert shallow.source_snapshots[files["main"]].sha256 == _digest(files["main"])
    finally:
        shallow_loader.close()


def test_windows_fallback_loader_hashes_edited_bytes_with_unchanged_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
    old_status = main.stat()
    edited = _CODE.replace("name: Prog", "name: Proq")
    assert len(edited) == len(_CODE)
    main.write_bytes(edited.encode("utf-8"))
    os.utime(main, ns=(old_status.st_atime_ns, old_status.st_mtime_ns))
    original_stat = Path.stat

    def unchanged_stat(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self == main:
            return old_status
        return original_stat(self, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(Path, "stat", unchanged_stat)
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
        proof = project.source_snapshots[main]

    assert project.get("Main").code.program_name == "Proq"
    assert (proof.mtime_ns, proof.ctime_ns) == (old_status.st_mtime_ns, old_status.st_ctime_ns)
    assert proof.sha256 == hashlib.sha256(edited.encode("utf-8")).hexdigest()


def test_shallow_load_many_and_shallow_result_expose_target_proof(tmp_path: Path) -> None:
    files = _write_tree(tmp_path)

    shallow = SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert set(shallow.source_snapshots) == set(files.values())
    assert shallow.source_snapshots == shallow.project.source_snapshots
    assert shallow.load_stats.bytes_hashed >= sum(path.stat().st_size for path in files.values())

    other = write_file(tmp_path, "Other.s", _CODE)
    results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Main", "Other", "Missing"])
    assert results["Main"].ok
    assert results["Main"].source_snapshots is not None
    assert set(results["Main"].source_snapshots) == set(files.values())
    assert other not in results["Main"].source_snapshots
    assert set(results["Other"].source_snapshots) == {other}
    assert results["Missing"].ok is False
    assert results["Missing"].source_snapshots == {}
    assert TargetLoadResult(target="Ghost").source_snapshots == {}

    combined = SattLineProject.combine([shallow.project])
    assert combined.source_snapshots == shallow.source_snapshots
    assert SattLineProject.from_programs(dict(shallow.programs)).source_snapshots == {}


def test_a_missing_source_snapshot_is_not_fabricated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_file(tmp_path, "Main.s", _CODE)

    def missing_snapshot(_path: Path, _raw_bytes: bytes | None = None) -> None:
        del _raw_bytes
        return None

    monkeypatch.setattr(executor_module, "source_snapshot", missing_snapshot)
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"])

    assert "Main" in project
    assert project.source_snapshots == {}


def test_project_session_uses_load_proof_and_exposes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_tree(tmp_path)
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"])

    def refuse(_path: Path, _raw_bytes: bytes | None = None) -> SourceSnapshot | None:
        raise AssertionError("building a session must not re-read the loaded sources")

    monkeypatch.setattr(session_module, "source_snapshot", refuse)
    session = ProjectSession(project)
    monkeypatch.undo()

    assert session.source_snapshots == project.source_snapshots
    assert session.freshness().fresh
    assert session.source_snapshots[tmp_path / "Main.s"] == source_snapshot(tmp_path / "Main.s")


def test_sidecar_cache_read_with_snapshot_handles_bom_hits_and_custom_readers(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    sidecar = root / "Main.l"
    root.mkdir()
    raw = b"\xef\xbb\xbf" + "Lib\n".encode("cp1252")
    sidecar.write_bytes(raw)
    cache = SidecarDeclarationCache(SourceIndex([root.resolve()]))

    declarations, snapshot = cache.read_with_snapshot(sidecar)

    assert declarations.spellings == ("Lib",)
    assert snapshot == source_snapshot(sidecar)
    assert snapshot.sha256 == hashlib.sha256(raw).hexdigest()
    second, second_snapshot = cache.read_with_snapshot(sidecar)
    assert second == declarations
    assert second_snapshot == snapshot
    assert (cache.hits, cache.misses) == (1, 1)

    custom = write_file(root, "Other.l", "Original\n")
    seen: list[bytes] = []

    def custom_reader(raw_bytes: bytes) -> DependencyDeclarations:
        seen.append(raw_bytes)
        return parse_dependency_text("Custom\n")

    _declarations, custom_snapshot = cache.read_with_snapshot(custom, reader=custom_reader)
    assert seen == [b"Original\n"]
    assert custom_snapshot == source_snapshot(custom)
    assert custom_snapshot.sha256 == hashlib.sha256(b"Original\n").hexdigest()
