"""Semantic cache ownership, bypass, forwarding, and per-load counters.

A full single-target resolve has a real semantic cache consumer
(:mod:`sattline_parser.project.revision_reuse`, covered in
``test_revision_reuse.py``). These tests cover the plumbing around it:
owned creation under a validated ``cache_dir``, borrowed injected handles,
close ownership, bypass and disabled handles, privacy refusal, forwarding
through every public entry point that accepts a semantic cache handle, and
counter reset plus baseline deltas isolated from the real consumer.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

import pytest

from sattline_parser import source_io
from sattline_parser.project import (
    CacheDisabledReason,
    CompanionIndex,
    FileASTCache,
    FileLookupCache,
    LoadMode,
    LoadStats,
    LoadValidation,
    ProjectLoader,
    ProjectLoadSession,
    ProjectLookup,
    SattLineProject,
    UnitSemanticCache,
    plan_project,
)
from sattline_parser.project import load_session as load_session_module
from sattline_parser.project import loader as loader_module
from sattline_parser.project import project as project_module
from sattline_parser.project.load_stats import LoadStatsTracker
from sattline_parser.project.planner import ProjectPlanner
from sattline_parser.revisions import DeclarationRevisionInventory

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


def _write_tree(root: Path) -> None:
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _CODE)


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    return root


def _semantic_counts(stats: LoadStats) -> tuple[int, int, int, int, int, int]:
    return (
        stats.semantic_hits,
        stats.semantic_misses,
        stats.semantic_saves,
        stats.semantic_corrupt_records,
        stats.semantic_version_mismatches,
        stats.semantic_stale_candidates,
    )


def _drive_handle(handle: UnitSemanticCache) -> None:
    """Simulate an analysis consumer driving the shared handle mid-load."""
    handle._hits += 2
    handle._misses += 3
    handle._saves += 1
    handle._corrupt_records += 1
    handle._version_mismatches += 1
    handle._stale_candidates += 4


def _resolve_and_drive(handle: UnitSemanticCache) -> Callable[[ProjectPlanner, Sequence[str]], None]:
    """A ``ProjectPlanner.resolve`` stand-in that drives the handle mid-planning."""
    original_resolve = ProjectPlanner.resolve

    def resolve_and_drive(planner: ProjectPlanner, targets: Sequence[str]) -> None:
        original_resolve(planner, targets)
        _drive_handle(handle)

    return resolve_and_drive


def _no_op_revision_reuse(**kwargs: object) -> Mapping[str, DeclarationRevisionInventory]:
    """No-op stand-in for the full-resolve revision consumer.

    Real consumer behavior is covered in ``test_revision_reuse.py``; this
    isolates the manual baseline-delta simulation from real cache activity.
    """
    del kwargs
    empty: dict[str, DeclarationRevisionInventory] = {}
    return MappingProxyType(empty)


# ---------------------------------------------------------------------------
# Owned creation, exclusion, and close ownership
# ---------------------------------------------------------------------------


def test_cache_dir_creates_and_owns_semantic_cache_independently_of_ast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path)
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache")
    try:
        handle = session.semantic_cache
        assert handle is not None
        assert handle.enabled is True
        assert session.owns_semantic_cache is True
        assert session.owns_lookup_cache is True
        assert session.owns_ast_cache is True
    finally:
        session.close()
    # Closing an owned session closes the owned semantic handle, idempotently.
    assert handle.enabled is False
    session.close()
    assert handle.enabled is False

    # The semantic cache is created even when the AST cache cannot be.
    def reject_ast(_path: Path) -> FileASTCache:
        raise OSError("ast")

    with monkeypatch.context() as context:
        context.setattr(load_session_module, "FileASTCache", reject_ast)
        broken = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache2")
    try:
        assert broken.ast_cache is None
        assert broken.fragment_cache is None
        assert broken.semantic_cache is not None
        assert broken.semantic_cache.enabled is True
        assert broken.owns_semantic_cache is True
        assert broken.owns_ast_cache is False
    finally:
        broken.close()


def test_cache_dir_rejects_an_injected_semantic_cache_handle(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "injected")
    try:
        with pytest.raises(ValueError, match="cache_dir cannot be combined"):
            ProjectLoadSession(
                [root],
                LoadMode.DRAFT,
                cache_dir=tmp_path / "cache",
                semantic_cache=handle,
            )
    finally:
        handle.close()


def test_injected_semantic_cache_is_borrowed_and_stays_open(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    session = ProjectLoadSession([root], LoadMode.DRAFT, semantic_cache=handle)
    try:
        assert session.semantic_cache is handle
        assert session.owns_semantic_cache is False
        project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert set(project.programs()) == {"lib", "main"}
        # The full-resolve consumer cold-loads both units: two misses and two
        # saves, with no hits, corruption, version mismatches, or stale candidates.
        assert _semantic_counts(project.load_stats) == (0, 2, 2, 0, 0, 0)
        assert (handle.hits, handle.misses, handle.saves) == (0, 2, 2)
        assert (handle.corrupt_records, handle.version_mismatches, handle.stale_candidates) == (0, 0, 0)
        session.close()
        # A borrowed handle is not closed by the session.
        assert handle.enabled is True
        session.close()
        assert handle.enabled is True
    finally:
        session.close()
        handle.close()
    assert handle.enabled is False


def test_loader_owned_session_closes_its_semantic_cache(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    loader = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=tmp_path / "cache",
    )
    handle = loader.semantic_cache
    assert handle is not None
    assert loader.session.owns_semantic_cache is True
    loader.close()
    assert handle.enabled is False
    loader.close()
    assert handle.enabled is False


# ---------------------------------------------------------------------------
# Bypass, disabled handles, and privacy refusal
# ---------------------------------------------------------------------------


def test_no_cache_dir_and_no_handle_bypasses_the_semantic_cache(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        assert session.semantic_cache is None
        assert session.owns_semantic_cache is False
        project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert _semantic_counts(project.load_stats) == (0, 0, 0, 0, 0, 0)
        loader = ProjectLoader(
            roots=[root],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=None,
            session=session,
        )
        assert loader.semantic_cache is None
        loader.resolve(["Main"])
        assert _semantic_counts(loader.load_stats) == (0, 0, 0, 0, 0, 0)
        loader.close()
    finally:
        session.close()


def test_injected_disabled_handle_is_an_explicit_bypass_that_never_touches_disk(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    cache_dir = tmp_path / "cache"
    handle = UnitSemanticCache(cache_dir, enabled=False)
    assert handle.enabled is False
    assert not cache_dir.exists()
    session = ProjectLoadSession([root], LoadMode.DRAFT, semantic_cache=handle)
    try:
        assert session.semantic_cache is handle
        assert session.owns_semantic_cache is False
        project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert set(project.programs()) == {"lib", "main"}
        assert _semantic_counts(project.load_stats) == (0, 0, 0, 0, 0, 0)
        assert (handle.hits, handle.misses, handle.saves) == (0, 0, 0)
        # The disabled handle never created its directory or key.
        assert not cache_dir.exists()
    finally:
        session.close()
        handle.close()
    assert not cache_dir.exists()


def test_privacy_refusal_leaves_no_semantic_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)

    def reject_private(_path: Path) -> Path | None:
        del _path
        raise OSError("denied")

    with monkeypatch.context() as context:
        context.setattr(load_session_module, "private_cache_dir", reject_private)
        session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache")
    try:
        assert session.semantic_cache is None
        assert session.owns_semantic_cache is False
        assert session.secure_cache_dir is None
    finally:
        session.close()

    # A loose directory is refused fail-closed by the handle itself, and the
    # session reports the privacy reason without creating a semantic cache.
    loose = tmp_path / "loose"
    loose.mkdir()
    os.chmod(loose, 0o755)
    # Windows ignores POSIX mode bits, so chmod cannot loosen a directory
    # there. Refuse the loose path in the Windows privacy check, which stays
    # inert on POSIX where the mode bits drive the same refusal.
    loose_resolved = loose.resolve()
    real_windows_check = source_io.windows_directory_is_private

    def _refuse_loose(path: Path) -> bool:
        try:
            if path.expanduser().resolve() == loose_resolved:
                return False
        except (OSError, RuntimeError):
            return False
        return real_windows_check(path)

    monkeypatch.setattr(source_io, "windows_directory_is_private", _refuse_loose)

    handle = UnitSemanticCache(loose)
    assert handle.enabled is False
    if os.name == "posix":
        # Windows has no POSIX permission bits; chmod only toggles the
        # read-only attribute there, so the mode is not asserted.
        assert stat.S_IMODE(loose.stat().st_mode) == 0o755
    refused = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=loose)
    try:
        assert refused.semantic_cache is None
        assert refused.owns_semantic_cache is False
        assert refused.disabled_cache_reason() is CacheDisabledReason.PRIVACY
    finally:
        refused.close()


def test_invalidate_never_clears_persistent_semantic_entries(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        semantic_dir = cache_dir / "semantic"
        assert semantic_dir.is_dir()
        entry = semantic_dir / "dummy.json"
        entry.write_text("{}", encoding="utf-8")
        session.invalidate()
        assert entry.exists()
        project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert set(project.programs()) == {"lib", "main"}
        assert entry.exists()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Counter reset, snapshot, and per-load baseline deltas
# ---------------------------------------------------------------------------


def test_load_stats_tracker_resets_snapshots_and_accumulates_semantic_counters() -> None:
    tracker = LoadStatsTracker()
    tracker.semantic_hits = 1
    tracker.semantic_misses = 2
    tracker.semantic_saves = 3
    tracker.semantic_corrupt_records = 4
    tracker.semantic_version_mismatches = 5
    tracker.semantic_stale_candidates = 6
    snapshot = tracker.snapshot()
    assert _semantic_counts(snapshot) == (1, 2, 3, 4, 5, 6)

    tracker.reset()
    assert tracker.snapshot() == LoadStats()
    assert _semantic_counts(tracker.snapshot()) == (0, 0, 0, 0, 0, 0)

    tracker.add_stats(snapshot)
    tracker.add_stats(snapshot)
    assert _semantic_counts(tracker.snapshot()) == (2, 4, 6, 8, 10, 12)


def test_load_stats_positional_prefix_keeps_original_field_meaning() -> None:
    """Existing positional construction prefixes keep their original meaning.

    ``LoadStats`` is a public frozen dataclass, so the semantic fields are
    declared after every pre-existing field: a caller that constructed the
    original fields positionally still maps each argument to the same field,
    and the semantic counters default to zero.
    """
    stats = LoadStats(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
    assert (
        stats.root_listings,
        stats.files_stat_ed,
        stats.sidecar_reads,
        stats.bytes_read,
        stats.bytes_hashed,
        stats.ast_hits,
        stats.ast_misses,
        stats.ast_saves,
        stats.lookup_hits,
        stats.lookup_misses,
        stats.lookup_queries,
        stats.lookup_remembered,
        stats.discovery_seconds,
        stats.parse_seconds,
        stats.ast_read_seconds,
        stats.ast_signature_seconds,
        stats.decode_seconds,
        stats.ast_save_seconds,
        stats.freeze_seconds,
        stats.copy_freeze_seconds,
        stats.assembly_seconds,
        stats.validation_seconds,
    ) == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)
    assert _semantic_counts(stats) == (0, 0, 0, 0, 0, 0)

    prefix = LoadStats(7, 8, 9)
    assert (prefix.root_listings, prefix.files_stat_ed, prefix.sidecar_reads) == (7, 8, 9)
    assert prefix == LoadStats(root_listings=7, files_stat_ed=8, sidecar_reads=9)

    # The five earlier semantic fields also keep their positional meaning, and
    # the stale counter is appended after them and defaults to zero.
    semantic_prefix = LoadStats(
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 13, 14, 15, 16, 17
    )
    assert _semantic_counts(semantic_prefix) == (13, 14, 15, 16, 17, 0)


def test_shared_handle_reports_per_load_semantic_deltas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate this manual baseline-delta simulation from the real full-resolve
    # consumer; real consumer behavior is covered in test_revision_reuse.py.
    monkeypatch.setattr(loader_module, "reuse_declaration_revisions", _no_op_revision_reuse)
    root = _tree(tmp_path)
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache")
    handle = session.semantic_cache
    assert handle is not None
    try:
        # A load with the consumer isolated reports honest zeros.
        first = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert _semantic_counts(first.load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity between loads is outside the next load's baseline deltas.
        _drive_handle(handle)
        second = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert _semantic_counts(second.load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity during a load, after its baseline, is reported per load.
        original_begin_load = ProjectLoader._begin_load

        def begin_load_and_drive(loader: ProjectLoader) -> None:
            original_begin_load(loader)
            _drive_handle(handle)

        with monkeypatch.context() as context:
            context.setattr(ProjectLoader, "_begin_load", begin_load_and_drive)
            third = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert _semantic_counts(third.load_stats) == (2, 3, 1, 1, 1, 4)

        # The next load resets: the same shared handle reports zeros again.
        fourth = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert _semantic_counts(fourth.load_stats) == (0, 0, 0, 0, 0, 0)
        # The handle keeps its lifetime counters across all four loads.
        assert (handle.hits, handle.misses, handle.saves) == (4, 6, 2)
        assert (handle.corrupt_records, handle.version_mismatches) == (2, 2)
        assert handle.stale_candidates == 8
    finally:
        session.close()


def test_loader_semantic_counters_are_zero_before_any_load(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    try:
        loader = ProjectLoader(
            roots=[root],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=None,
            semantic_cache=handle,
        )
        assert loader.semantic_cache is handle
        assert loader.load_stats == LoadStats()
        loader.close()
        # A borrowed handle stays open when the loader is closed.
        assert handle.enabled is True
    finally:
        handle.close()


# ---------------------------------------------------------------------------
# Forwarding through every public entry point
# ---------------------------------------------------------------------------


def test_loader_forwards_semantic_cache_to_its_session(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    try:
        loader = ProjectLoader(
            roots=[root],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=None,
            semantic_cache=handle,
        )
        assert loader.semantic_cache is handle
        assert loader.session.semantic_cache is handle
        assert loader.session.owns_semantic_cache is False
        loader.close()

        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            with pytest.raises(ValueError, match="session cannot be combined"):
                ProjectLoader(
                    roots=[root],
                    mode=LoadMode.DRAFT,
                    debug=None,
                    cache_dir=None,
                    session=session,
                    semantic_cache=handle,
                )
        finally:
            session.close()
    finally:
        handle.close()


def _loader_spy(captured: dict[str, UnitSemanticCache | None]) -> Callable[..., ProjectLoader]:
    """A typed stand-in for ``project_module.ProjectLoader`` that records the handle."""
    real_loader = project_module.ProjectLoader

    def spy(
        *,
        roots: Sequence[Path],
        mode: LoadMode,
        debug: Callable[[str], None] | None,
        cache_dir: Path | None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        defer_validation: bool = False,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
        session: ProjectLoadSession | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
    ) -> ProjectLoader:
        captured["semantic_cache"] = semantic_cache
        return real_loader(
            roots=roots,
            mode=mode,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate,
            workers=workers,
            defer_validation=defer_validation,
            strict=strict,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
            session=session,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
            semantic_cache=semantic_cache,
        )

    return spy


def test_project_load_forwards_semantic_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    captured: dict[str, UnitSemanticCache | None] = {}
    try:
        with monkeypatch.context() as context:
            context.setattr(project_module, "ProjectLoader", _loader_spy(captured))
            project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], semantic_cache=handle)
        assert captured["semantic_cache"] is handle
        assert set(project.programs()) == {"lib", "main"}
        # The forwarded handle sees the real consumer's cold load: two misses
        # and two saves, with no hits, corruption, version mismatches, or stale.
        assert _semantic_counts(project.load_stats) == (0, 2, 2, 0, 0, 0)
        assert (handle.hits, handle.misses, handle.saves) == (0, 2, 2)
        assert (handle.corrupt_records, handle.version_mismatches, handle.stale_candidates) == (0, 0, 0)

        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            with pytest.raises(ValueError, match="session cannot be combined"):
                SattLineProject.load(
                    [root],
                    LoadMode.DRAFT,
                    ["Main"],
                    session=session,
                    semantic_cache=handle,
                )
        finally:
            session.close()
    finally:
        handle.close()


def test_project_load_shallow_forwards_semantic_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    captured: dict[str, UnitSemanticCache | None] = {}
    try:
        with monkeypatch.context() as context:
            context.setattr(project_module, "ProjectLoader", _loader_spy(captured))
            shallow = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", semantic_cache=handle)
        assert captured["semantic_cache"] is handle
        assert set(shallow.project.programs()) == {"lib", "main"}
        assert _semantic_counts(shallow.load_stats) == (0, 0, 0, 0, 0, 0)

        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            with pytest.raises(ValueError, match="session cannot be combined"):
                SattLineProject.load_shallow(
                    [root],
                    LoadMode.DRAFT,
                    "Main",
                    session=session,
                    semantic_cache=handle,
                )
        finally:
            session.close()
    finally:
        handle.close()


def test_project_load_many_forwards_semantic_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    captured: dict[str, UnitSemanticCache | None] = {}
    try:
        with monkeypatch.context() as context:
            context.setattr(project_module, "ProjectLoader", _loader_spy(captured))
            results = SattLineProject.load_many([root], LoadMode.DRAFT, ["Main", "Lib"], semantic_cache=handle)
        assert captured["semantic_cache"] is handle
        assert results["Main"].ok and results["Lib"].ok
        main_project = results["Main"].project
        assert main_project is not None
        # The forwarded handle sees the real consumer's cold batch load: two
        # misses and two saves across the union registry, with no hits,
        # corruption, version mismatches, or stale candidates.
        assert _semantic_counts(main_project.load_stats) == (0, 2, 2, 0, 0, 0)
        assert (handle.hits, handle.misses, handle.saves) == (0, 2, 2)

        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            with pytest.raises(ValueError, match="session cannot be combined"):
                SattLineProject.load_many(
                    [root],
                    LoadMode.DRAFT,
                    ["Main"],
                    session=session,
                    semantic_cache=handle,
                )
        finally:
            session.close()
    finally:
        handle.close()


def test_plan_project_forwards_semantic_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    captured: dict[str, UnitSemanticCache | None] = {}
    real_session = load_session_module.ProjectLoadSession

    def spy_session(
        roots: Sequence[Path],
        mode: LoadMode,
        *,
        strict: bool = True,
        cache_dir: Path | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
        debug: Callable[[str], None] | None = None,
    ) -> ProjectLoadSession:
        captured["semantic_cache"] = semantic_cache
        return real_session(
            roots,
            mode,
            strict=strict,
            cache_dir=cache_dir,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
            semantic_cache=semantic_cache,
            debug=debug,
        )

    try:
        with monkeypatch.context() as context:
            context.setattr(load_session_module, "ProjectLoadSession", spy_session)
            plan = plan_project([root], LoadMode.DRAFT, ["Main"], semantic_cache=handle)
        assert captured["semantic_cache"] is handle
        assert [artifact.name for artifact in plan.artifacts] == ["Lib", "Main"]
        assert _semantic_counts(plan.load_stats) == (0, 0, 0, 0, 0, 0)
        # The temporary session is closed while the injected handle stays open.
        assert handle.enabled is True

        session = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            with pytest.raises(ValueError, match="session cannot be combined"):
                plan_project([root], LoadMode.DRAFT, ["Main"], session=session, semantic_cache=handle)
        finally:
            session.close()
    finally:
        handle.close()


def test_session_plan_project_shares_the_session_semantic_cache(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache")
    try:
        handle = session.semantic_cache
        assert handle is not None
        plan = session.plan_project(["Main"])
        assert [artifact.name for artifact in plan.artifacts] == ["Lib", "Main"]
        assert _semantic_counts(plan.load_stats) == (0, 0, 0, 0, 0, 0)
        assert (handle.hits, handle.misses, handle.saves) == (0, 0, 0)
        assert session.closed is False
    finally:
        session.close()


def test_session_plan_project_reports_per_plan_semantic_deltas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=tmp_path / "cache")
    handle = session.semantic_cache
    assert handle is not None
    try:
        # Planning itself performs no semantic reads or writes: honest zeros.
        assert _semantic_counts(session.plan_project(["Main"]).load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity between plans is outside the next plan's baseline deltas.
        _drive_handle(handle)
        assert _semantic_counts(session.plan_project(["Main"]).load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity during planning, after the baseline, is reported per plan.
        with monkeypatch.context() as context:
            context.setattr(ProjectPlanner, "resolve", _resolve_and_drive(handle))
            driven = session.plan_project(["Main"])
        assert _semantic_counts(driven.load_stats) == (2, 3, 1, 1, 1, 4)

        # The next plan resets over the same shared handle.
        assert _semantic_counts(session.plan_project(["Main"]).load_stats) == (0, 0, 0, 0, 0, 0)
    finally:
        session.close()


def test_module_level_plan_project_reports_per_plan_semantic_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path)
    handle = UnitSemanticCache(tmp_path / "cache")
    try:
        # A temporary session borrowing the injected handle: honest zeros first.
        plan = plan_project([root], LoadMode.DRAFT, ["Main"], semantic_cache=handle)
        assert _semantic_counts(plan.load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity between plans is excluded from the next plan's deltas.
        _drive_handle(handle)
        between = plan_project([root], LoadMode.DRAFT, ["Main"], semantic_cache=handle)
        assert _semantic_counts(between.load_stats) == (0, 0, 0, 0, 0, 0)

        # Activity during planning is reported for the temporary session too.
        with monkeypatch.context() as context:
            context.setattr(ProjectPlanner, "resolve", _resolve_and_drive(handle))
            driven = plan_project([root], LoadMode.DRAFT, ["Main"], semantic_cache=handle)
        assert _semantic_counts(driven.load_stats) == (2, 3, 1, 1, 1, 4)

        # The module-level form over a supplied session behaves the same.
        session = ProjectLoadSession([root], LoadMode.DRAFT, semantic_cache=handle)
        try:
            with monkeypatch.context() as context:
                context.setattr(ProjectPlanner, "resolve", _resolve_and_drive(handle))
                driven = plan_project([root], LoadMode.DRAFT, ["Main"], session=session)
            assert _semantic_counts(driven.load_stats) == (2, 3, 1, 1, 1, 4)
        finally:
            session.close()
    finally:
        handle.close()
