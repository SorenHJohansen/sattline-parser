"""Shared load sessions, injectable handles, cache lifecycle, and load stats."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import (
    FILE_AST_CACHE_VERSION,
    LOOKUP_CACHE_VERSION,
    CacheDisabledReason,
    CompanionIndex,
    FileASTCache,
    FileLookupCache,
    LoadMode,
    LoadStats,
    ProjectLoader,
    ProjectLoadError,
    ProjectLoadSession,
    ProjectLookup,
    SattLineProject,
    SourceIndex,
)
from sattline_parser.project import load_session as load_session_module
from sattline_parser.project.ast_codec import AST_CODEC_VERSION
from sattline_parser.project.executor import parse_code_file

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


def _load(
    root: Path,
    *,
    session: ProjectLoadSession | None = None,
    cache_dir: Path | None = None,
    targets: tuple[str, ...] = ("Main",),
    workers: int = 1,
    lookup: ProjectLookup | None = None,
    companions: CompanionIndex | None = None,
    lookup_cache: FileLookupCache | None = None,
    ast_cache: FileASTCache | None = None,
) -> SattLineProject:
    return SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        list(targets),
        cache_dir=cache_dir,
        workers=workers,
        session=session,
        lookup=lookup,
        companions=companions,
        lookup_cache=lookup_cache,
        ast_cache=ast_cache,
    )


def _session(root: Path, cache_dir: Path) -> ProjectLoadSession:
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    assert session.roots == (root.resolve(),)
    assert session.mode is LoadMode.DRAFT
    assert session.strict is True
    assert session.owns_lookup_cache is True
    assert session.owns_ast_cache is True
    assert session.lookup_cache is not None
    assert session.ast_cache is not None
    assert session.closed is False
    return session


def test_session_cold_load_reports_work_counters(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    session = _session(root, tmp_path / "cache")
    try:
        cold = _load(root, session=session)
        info = cold.cache_info
        stats = cold.load_stats
        assert info.enabled is True
        assert (info.ast_hits, info.ast_misses) == (0, 2)
        assert stats.root_listings >= 1
        assert stats.files_stat_ed > 0
        assert stats.sidecar_reads == 1
        assert stats.bytes_read >= 2 * len(_CODE)
        assert stats.bytes_hashed >= 2 * len(_CODE)
        assert (stats.ast_hits, stats.ast_misses) == (0, 2)
        assert stats.lookup_queries > 0
        assert stats.lookup_remembered > 0
        assert stats.discovery_seconds >= 0.0
        assert stats.parse_seconds > 0.0
        assert stats.freeze_seconds > 0.0
        assert stats.assembly_seconds >= 0.0
        assert stats.validation_seconds >= 0.0
    finally:
        session.close()
    assert session.closed is True


def test_session_warm_load_reuses_shared_lookup_companions_and_caches(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    session = _session(root, tmp_path / "cache")
    try:
        lookup = session.lookup
        companions = session.companions
        _load(root, session=session)
        warm = _load(root, session=session)
        info = warm.cache_info
        stats = warm.load_stats
        assert session.lookup is lookup
        assert session.companions is companions
        assert (info.ast_hits, info.ast_misses) == (2, 0)
        assert stats.root_listings == 0
        assert (stats.ast_hits, stats.ast_misses) == (2, 0)
        assert stats.lookup_hits == info.lookup_hits
        assert stats.lookup_misses == info.lookup_misses
        assert stats.lookup_hits >= 1
        assert stats.bytes_read > 0
        assert stats.bytes_hashed > 0
        assert stats.decode_seconds >= 0.0
        assert stats.freeze_seconds >= 0.0
    finally:
        session.close()


def test_load_many_shallow_and_loader_accept_one_session(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        results = SattLineProject.load_many(
            [root],
            LoadMode.DRAFT,
            ["Main", "Lib"],
            session=session,
        )
        assert results["Main"].ok and results["Lib"].ok
        main_project = results["Main"].project
        lib_project = results["Lib"].project
        assert main_project is not None and lib_project is not None
        assert main_project.load_stats.ast_hits == 0
        assert main_project.load_stats.ast_misses == 2
        assert main_project.load_stats.lookup_queries > 0
        assert lib_project.load_stats.root_listings == 2

        shallow = SattLineProject.load_shallow(
            [root],
            LoadMode.DRAFT,
            "Main",
            session=session,
        )
        assert shallow.cache_info.ast_hits >= 2
        assert shallow.load_stats is shallow.project.load_stats
        assert shallow.load_stats.root_listings == 0

        loader = ProjectLoader(
            roots=[root],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=None,
            session=session,
        )
        assert loader.session is session
        assert loader.cache_info.enabled is True
        assert loader.load_stats == LoadStats()
        programs = loader.resolve(["Main"])
        assert set(programs) == {"main", "lib"}
        assert loader.load_stats.ast_hits == 2
        assert loader.cache_info.ast_hits == 2
        loader.close()
        assert session.closed is False
    finally:
        session.close()


def test_load_accepts_direct_lookup_companion_and_cache_handles(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup = ProjectLookup([root], LoadMode.DRAFT)
    companions = CompanionIndex()
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    try:
        first = _load(
            root,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
        )
        assert first.cache_info.ast_misses == 2
        assert first.load_stats.root_listings == 2
        second = _load(
            root,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
        )
        assert second.cache_info.ast_hits == 2
        assert second.cache_info.ast_misses == 0
        assert second.load_stats.root_listings == 0
        assert ast_cache.enabled is True
        assert lookup_cache.enabled is True
    finally:
        ast_cache.close()
        lookup_cache.close()


def test_session_lifecycle_flush_close_and_borrowed_handles(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    session = ProjectLoadSession(
        [root],
        LoadMode.DRAFT,
        lookup_cache=lookup_cache,
        ast_cache=ast_cache,
    )
    try:
        assert session.owns_lookup_cache is False
        assert session.owns_ast_cache is False
        assert session.lookup_cache is lookup_cache
        assert session.ast_cache is ast_cache
        project = _load(root, session=session)
        assert project.cache_info.enabled is True
        session.flush()
        session.close()
        assert session.closed is True
        assert ast_cache.enabled is True
        assert lookup_cache.enabled is True
        session.close()
    finally:
        ast_cache.close()
        lookup_cache.close()

    with ProjectLoadSession([root], LoadMode.DRAFT) as empty_session:
        assert empty_session.lookup_cache is None
        assert empty_session.ast_cache is None
        info = _load(root, session=empty_session).cache_info
        assert info.enabled is False
        assert info.disabled_reason is CacheDisabledReason.NOT_CONFIGURED
        empty_session.flush()
    assert empty_session.closed is True
    with pytest.raises(RuntimeError, match="closed"):
        empty_session.flush()
    with pytest.raises(RuntimeError, match="closed"):
        empty_session.invalidate()
    with pytest.raises(RuntimeError, match="closed"), empty_session:
        pass


def test_session_closed_guard_and_borrowed_handles_branches(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup_cache = FileLookupCache(cache_dir)
    session = ProjectLoadSession([root], LoadMode.DRAFT, lookup_cache=lookup_cache)
    try:
        assert session.ast_cache is None
        assert _load(root, session=session).cache_info.enabled is False
        assert session.lookup_cache is lookup_cache
    finally:
        session.close()
        lookup_cache.close()
    lookup_cache.close()

    disabled_ast = FileASTCache(tmp_path / "disabled")
    disabled_ast.close()
    partial = ProjectLoadSession([root], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=disabled_ast)
    assert partial.lookup_cache is lookup_cache
    assert partial.ast_cache is disabled_ast
    partial.close()
    lookup_cache.close()


def test_project_loader_session_conflicts_and_closed_session(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup = ProjectLookup([root], LoadMode.DRAFT)
    companions = CompanionIndex()
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        with pytest.raises(ValueError, match="session cannot be combined"):
            ProjectLoader(
                roots=[root],
                mode=LoadMode.DRAFT,
                debug=None,
                cache_dir=cache_dir,
                session=session,
            )
        with pytest.raises(ValueError, match="session cannot be combined"):
            ProjectLoader(
                roots=[root],
                mode=LoadMode.DRAFT,
                debug=None,
                cache_dir=None,
                session=session,
                lookup=lookup,
            )
        with pytest.raises(ValueError, match="session cannot be combined"):
            ProjectLoader(
                roots=[root],
                mode=LoadMode.DRAFT,
                debug=None,
                cache_dir=None,
                session=session,
                companions=companions,
            )
        with pytest.raises(ValueError, match="session configuration"):
            ProjectLoader(
                roots=[root],
                mode=LoadMode.OFFICIAL,
                debug=None,
                cache_dir=None,
                session=session,
            )
        session.close()
        with pytest.raises(RuntimeError, match="closed"):
            ProjectLoader(
                roots=[root],
                mode=LoadMode.DRAFT,
                debug=None,
                cache_dir=None,
                session=session,
            )
    finally:
        session.close()

    loader = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=cache_dir,
    )
    assert loader.cache_info.enabled is True
    loader.close()
    assert loader._ast_cache is not None
    assert loader._ast_cache.enabled is False


def test_session_configuration_validation_and_lookup_reuse(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    lookup = ProjectLookup([root], LoadMode.DRAFT)
    with pytest.raises(ValueError, match="lookup configuration"):
        ProjectLoadSession([root], LoadMode.OFFICIAL, lookup=lookup)
    with pytest.raises(ValueError, match="lookup configuration"):
        ProjectLoadSession([root], LoadMode.DRAFT, strict=False, lookup=lookup)
    other_root = tmp_path / "Other"
    other_root.mkdir()
    with pytest.raises(ValueError, match="lookup configuration"):
        ProjectLoadSession([other_root], LoadMode.DRAFT, lookup=lookup)

    cache_dir = tmp_path / "cache"
    borrowed_lookup_cache = FileLookupCache(cache_dir)
    with pytest.raises(ValueError, match="cache_dir cannot be combined"):
        ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir, lookup_cache=borrowed_lookup_cache)

    session = ProjectLoadSession([root], LoadMode.DRAFT, lookup=lookup)
    try:
        assert session.lookup is lookup
        project = _load(root, session=session)
        assert set(project.programs()) == {"lib", "main"}
        assert session.lookup.find_code("Main") == root / "Main.s"
        assert session.lookup.find_deps_beside(root / "Main.s", "Main") == root / "Main.l"
        assert session.lookup.find_code_with_base("Lib") == (root / "Lib.s", root.resolve())
        assert session.lookup.find_deps("Lib") is None
        assert session.lookup.invalidate() is None
    finally:
        session.close()

    prebuilt_with_cache = ProjectLookup([root], LoadMode.DRAFT, cache=borrowed_lookup_cache)
    with_cache = ProjectLoadSession([root], LoadMode.DRAFT, lookup=prebuilt_with_cache)
    try:
        assert with_cache.lookup_cache is borrowed_lookup_cache
    finally:
        with_cache.close()

    bound = ProjectLookup([root], LoadMode.DRAFT)
    explicit = ProjectLoadSession(
        [root],
        LoadMode.DRAFT,
        lookup=bound,
        lookup_cache=borrowed_lookup_cache,
    )
    try:
        assert bound.cache is borrowed_lookup_cache
        assert explicit.lookup_cache is borrowed_lookup_cache
    finally:
        explicit.close()
        borrowed_lookup_cache.close()


def test_session_cache_disabled_reports_injected_handles(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    lookup_cache = FileLookupCache(tmp_path / "lookup-cache")
    ast_cache = FileASTCache(tmp_path / "ast-cache")
    try:
        session = ProjectLoadSession([root], LoadMode.DRAFT, ast_cache=ast_cache)
        info = _load(root, session=session).cache_info
        assert info.enabled is False
        assert info.disabled_reason is CacheDisabledReason.UNAVAILABLE
        session.close()

        both = ProjectLoadSession([root], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=ast_cache)
        info = _load(root, session=both).cache_info
        assert info.enabled is True
        both.close()
    finally:
        ast_cache.close()
        lookup_cache.close()


def test_cache_close_reopen_and_lookup_cache_closed_behavior(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    cold = _load(root, session=session)
    assert cold.cache_info.ast_misses == 2
    session.close()
    assert (cache_dir / "file_lookup_cache.json").exists()

    reopened = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    warm = _load(root, session=reopened)
    assert warm.cache_info.ast_hits == 2
    assert warm.cache_info.ast_misses == 0
    assert warm.cache_info.lookup_hits >= 1
    reopened.close()

    cache = FileLookupCache(tmp_path / "lookup")
    cache.set("code", "A", "draft", base_dir=root, ext=".s")
    cache.close()
    assert cache.enabled is False
    assert cache.get("code", "A", "draft") is None
    cache.set("code", "A", "draft", base_dir=root, ext=".s")
    cache.forget("code", "A", "draft")
    cache.flush()
    cache.close()
    assert (tmp_path / "lookup" / "file_lookup_cache.json").exists()
    reader = FileLookupCache(tmp_path / "lookup")
    try:
        assert reader.get("code", "A", "draft") is not None
    finally:
        reader.close()


def test_invalidate_root_index_after_workspace_edit_between_loads(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        first = _load(root, session=session)
        assert not [d for d in first.diagnostics() if d.kind.value == "skipped-file"]
        assert session.lookup is not None
        assert isinstance(session.lookup._index, SourceIndex)

        write_file(root, "Pump.v2.s", _CODE)
        stale = _load(root, session=session)
        assert not [d for d in stale.diagnostics() if d.kind.value == "skipped-file"]
        assert stale.load_stats.root_listings == 0

        fresh = ProjectLoadSession([root], LoadMode.DRAFT)
        try:
            fresh_project = _load(root, session=fresh)
            fresh_skipped = [d for d in fresh_project.diagnostics() if d.kind.value == "skipped-file"]
            assert [d.program for d in fresh_skipped] == ["Pump.v2"]
        finally:
            fresh.close()

        session.invalidate()
        refreshed = _load(root, session=session)
        skipped = [d for d in refreshed.diagnostics() if d.kind.value == "skipped-file"]
        assert [d.program for d in skipped] == ["Pump.v2"]
        assert refreshed.load_stats.root_listings >= 1
    finally:
        session.close()


def test_cache_format_versions_are_pinned() -> None:
    assert AST_CODEC_VERSION == 3
    assert FILE_AST_CACHE_VERSION == 20
    assert LOOKUP_CACHE_VERSION == 3


def test_cache_construction_failures_disable_session_handles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"

    def reject_private(_path: Path) -> Path | None:
        del _path
        raise OSError("denied")

    with monkeypatch.context() as context:
        context.setattr(load_session_module, "private_cache_dir", reject_private)
        session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    assert session.lookup_cache is None
    assert session.ast_cache is None
    assert session.owns_lookup_cache is False
    assert session.owns_ast_cache is False
    info = _load(root, session=session).cache_info
    assert info.enabled is False
    assert info.disabled_reason is CacheDisabledReason.UNAVAILABLE
    session.close()

    def reject_lookup(_path: Path) -> FileLookupCache:
        raise OSError("lookup")

    def reject_ast(_path: Path) -> FileASTCache:
        raise OSError("ast")

    with monkeypatch.context() as context:
        context.setattr(load_session_module, "FileLookupCache", reject_lookup)
        context.setattr(load_session_module, "FileASTCache", reject_ast)
        broken = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    assert broken.lookup_cache is None
    assert broken.ast_cache is None
    assert broken.owns_lookup_cache is False
    assert broken.owns_ast_cache is False
    broken.close()


def test_failed_load_records_elapsed_phase_timing(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    write_file(root, "Broken.s", "this is not a SattLine program")
    loader = ProjectLoader(roots=[root], mode=LoadMode.DRAFT, debug=None, cache_dir=None)
    try:
        with pytest.raises(ProjectLoadError):
            loader.resolve(["Broken"])
        stats = loader.load_stats
        assert stats.discovery_seconds > 0.0
        assert stats.parse_seconds > 0.0
        assert stats.assembly_seconds > 0.0
        assert stats.validation_seconds == 0.0
    finally:
        loader.close()


def test_from_programs_reports_zero_load_stats(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"])
    rebuilt = SattLineProject.from_programs(dict(project.programs()))
    assert rebuilt.load_stats == LoadStats()


def test_parallel_cold_load_reports_worker_source_stats(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)

    project = _load(root, cache_dir=tmp_path / "cache", workers=2)

    stats = project.load_stats
    assert (stats.ast_hits, stats.ast_misses) == (0, 2)
    assert stats.bytes_read >= 2 * len(_CODE)
    assert stats.bytes_hashed >= 2 * len(_CODE)
    assert stats.files_stat_ed >= 1


def test_parse_code_file_keeps_stats_on_success_and_parse_failure(tmp_path: Path) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    FileASTCache(cache_dir).close()
    parsed = parse_code_file((str(code), LoadMode.DRAFT.value, str(cache_dir), False, False, True, True))

    assert parsed.ast is not None
    assert parsed.snapshot is not None
    assert parsed.stats.bytes_read == len(_CODE)
    assert parsed.stats.bytes_hashed == len(_CODE)
    assert parsed.stats.files_stat_ed >= 1

    broken_text = "this is not a SattLine program"
    broken = write_file(tmp_path, "Broken.s", broken_text)
    failed = parse_code_file((str(broken), LoadMode.DRAFT.value, None, False, False, True, False))

    assert failed.failure is not None
    assert failed.stats.bytes_read == len(broken_text)
    assert failed.stats.bytes_hashed == 0


def test_injected_ast_cache_is_populated_by_a_parallel_cold_load(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    session = ProjectLoadSession([root], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=ast_cache)
    try:
        cold = _load(root, session=session, workers=2)
        assert cold.cache_info.enabled is True
        assert (cold.cache_info.ast_hits, cold.cache_info.ast_misses) == (0, 2)
        assert len(list(ast_cache.cache_dir.glob("*.pickle"))) == 2

        warm = _load(root, session=session, workers=2)
        assert (warm.cache_info.ast_hits, warm.cache_info.ast_misses) == (2, 0)
        assert warm.load_stats.ast_hits == 2
        session.close()
        assert ast_cache.enabled is True
        assert lookup_cache.enabled is True
    finally:
        session.close()
        ast_cache.close()
        lookup_cache.close()


def test_session_close_suppresses_handle_failures_and_attempts_all_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    session = _session(root, tmp_path / "cache")
    lookup_cache = session.lookup_cache
    ast_cache = session.ast_cache
    assert lookup_cache is not None and ast_cache is not None
    calls: list[str] = []

    def fail_lookup_flush() -> None:
        calls.append("lookup-flush")
        raise OSError("flush failed")

    def fail_lookup_close() -> None:
        calls.append("lookup-close")
        raise OSError("lookup close failed")

    def fail_ast_close() -> None:
        calls.append("ast-close")
        raise RuntimeError("ast close failed")

    with monkeypatch.context() as context:
        context.setattr(lookup_cache, "flush", fail_lookup_flush)
        context.setattr(lookup_cache, "close", fail_lookup_close)
        context.setattr(ast_cache, "close", fail_ast_close)
        session.close()

    assert calls == ["lookup-flush", "lookup-close", "ast-close"]
    assert session.closed is True
    lookup_cache.close()
    ast_cache.close()


def test_load_suppresses_borrowed_lookup_cache_flush_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    session = ProjectLoadSession([root], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=ast_cache)
    calls: list[str] = []

    def fail_flush() -> None:
        calls.append("flush")
        raise OSError("flush failed")

    try:
        with monkeypatch.context() as context:
            context.setattr(lookup_cache, "flush", fail_flush)
            project = _load(root, session=session)
            assert set(project.programs()) == {"lib", "main"}
            loader = ProjectLoader(
                roots=[root],
                mode=LoadMode.DRAFT,
                debug=None,
                cache_dir=None,
                session=session,
            )
            loader.close()
        assert calls == ["flush", "flush"]
    finally:
        session.close()
        lookup_cache.close()
        ast_cache.close()


def test_loader_suppresses_owned_session_close_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    loader = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=tmp_path / "cache",
    )
    session = loader.session
    calls: list[str] = []

    def fail_close() -> None:
        calls.append("close")
        raise RuntimeError("close failed")

    try:
        with monkeypatch.context() as context:
            context.setattr(session, "close", fail_close)
            registry = loader.resolve(("Main",))
            loader.close()
        assert set(registry) == {"main", "lib"}
        assert calls == ["close", "close"]
    finally:
        session.close()
