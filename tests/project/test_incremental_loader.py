"""Focused integration tests for incremental parser AST reuse in project loads."""

from __future__ import annotations

import pickle
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import TracebackType

import pytest

from sattline_parser import parse_source_text, semantic_fingerprint, source_io
from sattline_parser.models.ast_model import BasePicture, CodeComment, ModuleSection, SourceSpan
from sattline_parser.models.walk import walk
from sattline_parser.project import (
    ArtifactLoadError,
    FileASTCache,
    FileLookupCache,
    FragmentASTCache,
    IncrementalParseResult,
    LoadMode,
    ProjectLoadSession,
    ProjectQuerySession,
    SattLineProject,
    build_fragment_state,
)
from sattline_parser.project import executor as executor_module
from sattline_parser.project import fragment_cache as fc
from sattline_parser.project import load_session as load_session_module
from sattline_parser.project import parallel as parallel_module
from sattline_parser.project.executor import ParseExecutor, ParseOutcome, ParseTask, parse_code_file
from sattline_parser.project.models import SidecarState
from sattline_parser.project.plan import Plan, ResolvedArtifact
from sattline_parser.project.source_proof import source_snapshot
from sattline_parser.serialization import to_jsonable
from sattline_parser.source_io import parse_source_bytes

from .._typing_support import invalid_value
from ._support import write_file


def _source(
    *,
    name: str = "Main",
    header_version: str = "2.23",
    rec_a_datecode: int | None = 2,
    rec_a_extra_field: bool = False,
    extra_record: bool = False,
    conflict_rec_a: bool = False,
    rec_b_datecode: int | None = 3,
) -> str:
    rec_a_dc = "" if rec_a_datecode is None else f" DateCode_ {rec_a_datecode}"
    rec_b_dc = "" if rec_b_datecode is None else f" DateCode_ {rec_b_datecode}"
    lines = [
        f'"Syntax version {header_version}"',
        '"Original file date: ---"',
        f'"Program date: ---, name: {name}"',
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
        "TYPEDEFINITIONS",
        f"   RecA = RECORD{rec_a_dc}",
        "      Field: integer;",
    ]
    if rec_a_extra_field:
        lines.append("      Extra: integer;")
    lines.extend(
        [
            "   ENDDEF (* rec A comment *);",
        ]
    )
    if conflict_rec_a:
        lines.extend(
            [
                "   RecA = RECORD DateCode_ 10",
                "      Field: integer;",
                "   ENDDEF (* rec A conflict *);",
            ]
        )
    lines.extend(
        [
            f"   RecB = RECORD{rec_b_dc}",
            "      Other: integer;",
            "   ENDDEF (* rec B comment *);",
        ]
    )
    if extra_record:
        lines.extend(
            [
                "   RecC = RECORD DateCode_ 11",
                "      Added: integer;",
                "   ENDDEF (* rec C comment *);",
            ]
        )
    lines.extend(
        [
            "MODULEDEF",
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            "ENDDEF (* BasePicture *);",
        ]
    )
    return "\n".join(lines) + "\n"


def _write(root: Path, source: str, name: str = "Main.s") -> Path:
    return write_file(root, name, source)


def _load(
    root: Path,
    *,
    cache_dir: Path | None = None,
    workers: int = 1,
    targets: tuple[str, ...] = ("Main",),
) -> SattLineProject:
    return SattLineProject.load([root], LoadMode.DRAFT, list(targets), cache_dir=cache_dir, workers=workers)


def _walk_signature(picture: BasePicture) -> list[tuple[object, ...]]:
    signature: list[tuple[object, ...]] = []
    for event in walk(picture):
        node = event.node
        comment_text = node.text if isinstance(node, CodeComment) else None
        section_kind = (node.kind, node.definitions_kind, node.span) if isinstance(node, ModuleSection) else None
        span = next(
            (
                value
                for attribute in ("span", "declaration_span", "full_range")
                if isinstance((value := getattr(node, attribute, None)), SourceSpan)
            ),
            None,
        )
        signature.append(
            (
                type(node).__name__,
                event.relation,
                event.field,
                event.indices,
                None if span is None else (span.start, span.end, span.line, span.column),
                comment_text,
                section_kind,
            )
        )
    return signature


def _assert_projects_match(loaded: SattLineProject, fresh: SattLineProject) -> None:
    assert tuple(loaded.programs()) == tuple(fresh.programs())
    assert loaded.diagnostics() == fresh.diagnostics()
    for name in fresh.programs():
        loaded_program = loaded.get(name)
        fresh_program = fresh.get(name)
        assert to_jsonable(loaded_program.code) == to_jsonable(fresh_program.code)
        assert semantic_fingerprint(loaded_program.code) == semantic_fingerprint(fresh_program.code)
        assert _walk_signature(loaded_program.code) == _walk_signature(fresh_program.code)
        assert loaded_program.diagnostics == fresh_program.diagnostics
    request: dict[str, object] = {"what": "definitions", "target": "Main"}
    assert ProjectQuerySession(loaded).query(request) == ProjectQuerySession(fresh).query(request)


def _spy_incremental(monkeypatch: pytest.MonkeyPatch) -> list[IncrementalParseResult]:
    original = executor_module.parse_source_bytes_incremental
    results: list[IncrementalParseResult] = []

    def spy(
        raw_bytes: bytes,
        *,
        source_path: Path,
        mode: LoadMode | str,
        cache: FragmentASTCache | None,
        log_failures: bool = True,
        debug: Callable[[str], None] | None = None,
    ) -> IncrementalParseResult:
        result = original(
            raw_bytes,
            source_path=source_path,
            mode=mode,
            cache=cache,
            log_failures=log_failures,
            debug=debug,
        )
        results.append(result)
        return result

    monkeypatch.setattr(executor_module, "parse_source_bytes_incremental", spy)
    return results


class _InlinePool:
    def __init__(self) -> None:
        self.tasks: list[ParseTask] = []

    def __enter__(self) -> _InlinePool:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, exc_tb

    def map(
        self,
        function: Callable[[ParseTask], ParseOutcome],
        iterable: Iterable[ParseTask],
        chunksize: int = 1,
    ) -> list[ParseOutcome]:
        del chunksize
        self.tasks = list(iterable)
        return [function(task) for task in self.tasks]

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        del wait, cancel_futures


def _inline_factory(pool: _InlinePool) -> Callable[[int], ProcessPoolExecutor]:
    def _factory(workers: int) -> ProcessPoolExecutor:
        del workers
        return invalid_value(pool)

    return _factory


def _tree_snapshot(root: Path) -> dict[str, tuple[bytes | None, int]]:
    snapshot: dict[str, tuple[bytes | None, int]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            snapshot[relative] = (path.read_bytes(), path.stat().st_mtime_ns)
        else:
            snapshot[relative] = (None, path.stat().st_mtime_ns)
    return snapshot


@pytest.mark.parametrize("workers", [1, 2])
def test_load_reuses_fragments_after_edit_and_matches_fresh_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    workers: int,
) -> None:
    _write(tmp_path, _source())
    _write(tmp_path, _source(name="Lib"), name="Lib.s")
    _write(tmp_path, "Lib\n", name="Main.l")
    cache_dir = tmp_path / "cache"
    results = _spy_incremental(monkeypatch)
    if workers > 1:
        monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
        pool = _InlinePool()
        monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    else:
        pool = None

    first = _load(tmp_path, cache_dir=cache_dir, workers=workers)
    assert first.cache_info.ast_misses == 2
    assert results and all(result.used_incremental is False for result in results)
    fragments = cache_dir / "fragments"
    assert list(fragments.glob("*.pickle"))
    reader = FragmentASTCache(cache_dir, read_only=True)
    assert reader.load_state(tmp_path / "Main.s", LoadMode.DRAFT.value) is not None
    reader.close()

    _write(tmp_path, _source(rec_a_datecode=20, rec_a_extra_field=True))
    results.clear()
    second = _load(tmp_path, cache_dir=cache_dir, workers=workers)
    fresh = _load(tmp_path, workers=1)

    assert results
    assert results[-1].used_incremental is True
    assert results[-1].reparsed_count == 1
    assert results[-1].reused_count >= 1
    assert any(decision.name == "RecA" and decision.outcome == "reparsed" for decision in results[-1].decisions)
    assert any(decision.name == "RecB" and decision.outcome == "reused" for decision in results[-1].decisions)
    if pool is not None:
        assert [Path(task[0]).name for task in pool.tasks] == ["Main.s"]
        assert all(task[6] is True for task in pool.tasks)
    _assert_projects_match(second, fresh)
    assert second.cache_info.ast_hits == 1
    assert second.cache_info.ast_misses == 1

    reader = FragmentASTCache(cache_dir, read_only=True)
    state = reader.load_state(tmp_path / "Main.s", LoadMode.DRAFT.value)
    reader.close()
    assert state is not None


def test_process_restart_reuses_persisted_fragments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=30, rec_a_extra_field=True))
    results = _spy_incremental(monkeypatch)

    restarted = SattLineProject.load(
        [tmp_path],
        LoadMode.DRAFT,
        ["Main"],
        cache_dir=cache_dir,
        workers=1,
    )
    assert results and results[-1].used_incremental is True
    _assert_projects_match(restarted, _load(tmp_path, workers=1))


def test_parent_whole_file_hit_does_not_write_fragment_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    fragments = cache_dir / "fragments"
    before = _tree_snapshot(fragments)
    results = _spy_incremental(monkeypatch)

    def forbidden_pool(workers: int) -> ProcessPoolExecutor:
        raise AssertionError(f"an all-hit load must not start a pool for {workers} workers")

    monkeypatch.setattr(parallel_module, "process_pool", forbidden_pool)
    for workers in (1, 2):
        warm = _load(tmp_path, cache_dir=cache_dir, workers=workers)
        assert warm.cache_info.ast_hits == 1
        assert warm.cache_info.ast_misses == 0
        assert _tree_snapshot(fragments) == before
    assert results == []


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda: _source(header_version="2.24"), id="structural-header"),
        pytest.param(lambda: _source(extra_record=True), id="structural-added"),
    ],
)
def test_structural_fallbacks_use_full_parse_and_keep_whole_file_cache_behavior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    edit: Callable[[], str],
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    new_source = edit()
    _write(tmp_path, new_source)
    results = _spy_incremental(monkeypatch)

    fallback = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert results and results[-1].used_incremental is False
    assert results[-1].fallback_reason is not None
    assert results[-1].state is not None
    _assert_projects_match(fallback, _load(tmp_path, workers=1))
    assert fallback.cache_info.ast_misses == 1
    assert fallback.cache_info.ast_hits == 0

    results.clear()
    warm = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert warm.cache_info.ast_hits == 1
    assert warm.cache_info.ast_misses == 0
    assert results == []


def test_missing_datecode_fallback_does_not_replace_fragment_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=None))
    results = _spy_incremental(monkeypatch)

    fallback = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert results and results[-1].used_incremental is False
    assert results[-1].state is None
    assert fallback.cache_info.ast_misses == 1
    reader = FragmentASTCache(cache_dir, read_only=True)
    assert reader.load_state(tmp_path / "Main.s", LoadMode.DRAFT.value) is None
    reader.close()


def test_conflict_fallback_does_not_replace_fragment_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(conflict_rec_a=True))
    results = _spy_incremental(monkeypatch)

    fallback = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert results and results[-1].used_incremental is False
    assert results[-1].state is None
    assert results[-1].fallback_reason is not None
    _assert_projects_match(fallback, _load(tmp_path, workers=1))


def test_corrupt_fragment_falls_back_and_recovers_fresh_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    writer = FragmentASTCache(cache_dir)
    state = writer.load_state(source_path, LoadMode.DRAFT.value)
    assert state is not None
    refs = fc._build_refs(writer, source_path, LoadMode.DRAFT.value, state)
    writer.close()
    corrupted = cache_dir / "fragments" / refs[0].name
    corrupted.write_bytes(b"corrupt")

    _write(tmp_path, _source(rec_a_datecode=21))
    results = _spy_incremental(monkeypatch)
    fallback = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert results and results[-1].used_incremental is False
    assert results[-1].fallback_reason is not None
    _assert_projects_match(fallback, _load(tmp_path, workers=1))
    assert fallback.cache_info.ast_misses == 1
    reader = FragmentASTCache(cache_dir, read_only=True)
    assert reader.load_state(source_path, LoadMode.DRAFT.value) is not None
    reader.close()

    _write(tmp_path, _source(rec_a_datecode=22))
    results.clear()
    recovered = _load(tmp_path, cache_dir=cache_dir, workers=1)
    assert results and results[-1].used_incremental is True
    _assert_projects_match(recovered, _load(tmp_path, workers=1))


def test_session_owns_fragment_cache_with_cache_dir(tmp_path: Path) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    fragment_cache = session.fragment_cache
    try:
        assert fragment_cache is not None
        assert fragment_cache.enabled is True
        assert session.owns_fragment_cache is True
        assert fragment_cache.cache_dir == cache_dir / "fragments"
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session)
        assert set(project.programs()) == {"main"}
        assert list(fragment_cache.cache_dir.glob("*.pickle"))
    finally:
        session.close()
    assert session.closed is True
    assert fragment_cache.enabled is False


def test_session_privacy_refusal_disables_fragment_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()

    def reject_private(path: Path, *, create: bool = True) -> Path | None:
        del path, create
        return None

    monkeypatch.setattr(load_session_module, "private_cache_dir", reject_private)
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        assert session.fragment_cache is None
        assert session.owns_fragment_cache is False
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session)
        assert set(project.programs()) == {"main"}
        assert not (cache_dir / "fragments").exists()
    finally:
        session.close()


def test_session_suppresses_fragment_cache_close_and_reports_construction_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    fragment_cache = session.fragment_cache
    assert fragment_cache is not None
    calls: list[str] = []

    def fail_close() -> None:
        calls.append("fragment-close")
        raise RuntimeError("fragment close failed")

    with monkeypatch.context() as context:
        context.setattr(fragment_cache, "close", fail_close)
        session.close()
    assert calls == ["fragment-close"]
    assert session.closed is True

    def reject_fragment(path: Path) -> FragmentASTCache:
        del path
        raise OSError("fragment unavailable")

    with monkeypatch.context() as context:
        context.setattr(load_session_module, "FragmentASTCache", reject_fragment)
        broken = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        assert broken.fragment_cache is None
        assert broken.owns_fragment_cache is False
        assert broken.ast_cache is not None
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=broken)
        assert set(project.programs()) == {"main"}
        assert project.cache_info.enabled is True
    finally:
        broken.close()


def test_injected_ast_cache_leaves_fragment_cache_unset(tmp_path: Path) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=ast_cache)
    try:
        assert session.fragment_cache is None
        assert session.owns_fragment_cache is False
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session, workers=2)
        assert set(project.programs()) == {"main"}
        assert project.cache_info.enabled is True
        assert not (cache_dir / "fragments").exists()
    finally:
        session.close()
        ast_cache.close()
        lookup_cache.close()


def test_worker_fragment_cache_is_read_only_and_does_not_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    fragments = cache_dir / "fragments"
    before = _tree_snapshot(fragments)
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})

    handle = executor_module._worker_fragment_cache(str(cache_dir))

    assert handle.enabled is True
    assert handle.read_only is True
    assert executor_module._WORKER_FRAGMENT_CACHES[str(cache_dir)] is handle
    assert _tree_snapshot(fragments) == before


def test_worker_fragment_cache_retries_disabled_and_bounds_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    monkeypatch.setattr(executor_module, "_MAX_WORKER_CACHES", 2)
    roots = [tmp_path / f"cache{index}" for index in range(3)]
    for root in roots:
        root.mkdir(mode=0o700)
        child = root / "fragments"
        child.mkdir(mode=0o700)
        FragmentASTCache(root).close()
    loose = roots[0]
    loose.chmod(0o755)
    # Windows ignores POSIX mode bits, so chmod cannot loosen a directory
    # there. Mirror the loose state in the Windows privacy check, which stays
    # inert on POSIX where the mode bits drive the same refusal, and clear it
    # when the directory is tightened again.
    loose_resolved = loose.resolve()
    real_windows_check = source_io.windows_directory_is_private
    loose_refused = True

    def _windows_privacy(path: Path) -> bool:
        if loose_refused:
            try:
                if path.expanduser().resolve() == loose_resolved:
                    return False
            except (OSError, RuntimeError):
                return False
        return real_windows_check(path)

    monkeypatch.setattr(source_io, "windows_directory_is_private", _windows_privacy)

    disabled = executor_module._worker_fragment_cache(str(loose))
    assert disabled.enabled is False
    assert str(loose) not in executor_module._WORKER_FRAGMENT_CACHES
    loose.chmod(0o700)
    loose_refused = False
    assert executor_module._worker_fragment_cache(str(loose)).enabled is True
    for root in roots[1:]:
        assert executor_module._worker_fragment_cache(str(root)).enabled is True
    assert len(executor_module._WORKER_FRAGMENT_CACHES) == 2


def test_worker_returns_fragment_state_without_writing_and_parent_saves_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=40, rec_a_extra_field=True))
    fragments = cache_dir / "fragments"
    before = _tree_snapshot(fragments)
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    results = _spy_incremental(monkeypatch)

    outcome = parse_code_file((str(source_path), LoadMode.DRAFT.value, str(cache_dir), False, False, False, True))
    assert outcome.ast is not None
    assert outcome.fragment_state is not None
    assert results and results[-1].used_incremental is True
    assert _tree_snapshot(fragments) == before
    restored = pickle.loads(pickle.dumps(outcome))
    assert restored.fragment_state is not None
    assert restored.fragment_state.layout == outcome.fragment_state.layout

    plan = Plan(
        key="plan-Main",
        name="Main",
        declared_by=None,
        artifact=ResolvedArtifact(
            code_path=source_path,
            resolved_base=tmp_path,
            library=tmp_path.name,
            deps_path=None,
            sidecar=SidecarState.ABSENT,
            dependencies=(),
        ),
    )
    parent_cache = FragmentASTCache(cache_dir)
    try:
        executor = ParseExecutor(
            mode=LoadMode.DRAFT,
            workers=1,
            log_failures=False,
            debug=None,
            ast_cache=None,
            fragment_cache=parent_cache,
            secure_cache_dir=cache_dir,
            pool_factory=parallel_module.process_pool,
        )
        executor._save_cached(plan, outcome)
        assert parent_cache.load_state(source_path, LoadMode.DRAFT.value) == outcome.fragment_state
    finally:
        parent_cache.close()


def test_custom_parse_hook_bypasses_incremental_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=60))
    results = _spy_incremental(monkeypatch)

    def forbidden_fragment_cache(_cache_text: str) -> FragmentASTCache:
        raise AssertionError("a custom parser hook must not open the fragment cache")

    monkeypatch.setattr(executor_module, "_worker_fragment_cache", forbidden_fragment_cache)
    calls: list[int] = []

    def custom_parse(raw_bytes: bytes, **_: object) -> BasePicture:
        calls.append(len(raw_bytes))
        return parse_source_bytes(raw_bytes)

    outcome = parse_code_file(
        (str(source_path), LoadMode.DRAFT.value, str(cache_dir), False, False, False, True),
        parse_bytes=custom_parse,
    )
    assert calls
    assert outcome.ast is not None
    assert outcome.fragment_state is None
    assert results == []


def test_worker_failure_carries_no_fragment_state(tmp_path: Path) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, "this is not a SattLine program $$$")

    outcome = parse_code_file((str(source_path), LoadMode.DRAFT.value, str(cache_dir), False, False, True, True))

    assert outcome.ast is None
    assert outcome.failure is not None
    assert outcome.fragment_state is None


def test_parent_incremental_failure_matches_uncached_failure(tmp_path: Path) -> None:
    _write(tmp_path, "this is not a SattLine program $$$", name="Broken.s")
    cache_dir = tmp_path / "cache"
    with pytest.raises(ArtifactLoadError) as uncached:
        SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Broken"])
    with pytest.raises(ArtifactLoadError) as cached:
        SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Broken"], cache_dir=cache_dir)
    assert type(cached.value) is type(uncached.value)
    assert str(cached.value) == str(uncached.value)
    assert cached.value.source_line == uncached.value.source_line
    assert type(cached.value.__cause__) is type(uncached.value.__cause__)


def test_read_only_disabled_and_failing_fragment_cache_never_fail_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    picture = parse_source_text(_source(), log_failures=False)
    state = build_fragment_state(picture, _source())
    assert state is not None
    snapshot = source_snapshot(source_path)
    assert snapshot is not None
    plan = Plan(
        key="plan-Main",
        name="Main",
        declared_by=None,
        artifact=ResolvedArtifact(
            code_path=source_path,
            resolved_base=tmp_path,
            library=tmp_path.name,
            deps_path=None,
            sidecar=SidecarState.ABSENT,
            dependencies=(),
        ),
    )

    read_only = FragmentASTCache(cache_dir, read_only=True)
    read_only_executor = ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=1,
        log_failures=False,
        debug=None,
        ast_cache=None,
        fragment_cache=read_only,
        secure_cache_dir=cache_dir,
        pool_factory=parallel_module.process_pool,
    )
    read_only_executor._save_cached(
        plan,
        ParseOutcome(ast=picture, snapshot=snapshot, fragment_state=state),
    )
    assert not (cache_dir / "fragments").exists()
    read_only.close()

    disabled = FragmentASTCache(cache_dir)
    disabled.close()
    disabled_executor = ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=1,
        log_failures=False,
        debug=None,
        ast_cache=None,
        fragment_cache=disabled,
        secure_cache_dir=cache_dir,
        pool_factory=parallel_module.process_pool,
    )
    disabled_executor._save_cached(
        plan,
        ParseOutcome(ast=picture, snapshot=snapshot, fragment_state=state),
    )

    events: list[str] = []
    writer = FragmentASTCache(cache_dir)
    assert writer.enabled

    def failing_save(*_: object, **__: object) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(FragmentASTCache, "save_state", failing_save)
    failing_executor = ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=1,
        log_failures=False,
        debug=events.append,
        ast_cache=None,
        fragment_cache=writer,
        secure_cache_dir=cache_dir,
        pool_factory=parallel_module.process_pool,
    )
    failing_executor._save_cached(
        plan,
        ParseOutcome(ast=picture, snapshot=snapshot, fragment_state=state),
    )
    assert any("Cache write failed" in event for event in events)
    writer.close()


def test_worker_parse_never_writes_fragment_cache_files(tmp_path: Path) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=50))
    fragments = cache_dir / "fragments"
    before = _tree_snapshot(fragments)
    outcome = parse_code_file((str(source_path), LoadMode.DRAFT.value, str(cache_dir), True, False, True, True))
    assert outcome.ast is not None
    assert outcome.fragment_state is not None
    assert _tree_snapshot(fragments) == before


def test_injected_ast_cache_without_fragment_cache_parses_normally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    ast_cache = FileASTCache(cache_dir)
    try:
        executor = ParseExecutor(
            mode=LoadMode.DRAFT,
            workers=1,
            log_failures=False,
            debug=None,
            ast_cache=ast_cache,
            secure_cache_dir=cache_dir,
            pool_factory=parallel_module.process_pool,
        )
        plan = Plan(
            key="plan-Main",
            name="Main",
            declared_by=None,
            artifact=ResolvedArtifact(
                code_path=source_path,
                resolved_base=tmp_path,
                library=tmp_path.name,
                deps_path=None,
                sidecar=SidecarState.ABSENT,
                dependencies=(),
            ),
        )
        outcomes = executor.parse([plan])
        assert outcomes[plan.key].ast is not None
        assert outcomes[plan.key].fragment_state is None
        assert not (cache_dir / "fragments").exists()
    finally:
        ast_cache.close()


def test_worker_fragment_cache_recreates_a_handle_after_directory_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    child = root / "fragments"
    child.mkdir(mode=0o700)
    root.chmod(0o700)
    child.chmod(0o700)
    first = executor_module._worker_fragment_cache(str(root))
    assert first.enabled is True

    child.rename(root / "fragments-old")
    child.mkdir(mode=0o700)
    child.chmod(0o700)
    second = executor_module._worker_fragment_cache(str(root))

    assert second is not first
    assert second.enabled is True
    assert first.enabled is False


def test_parent_fragment_save_skips_when_source_vanishes(tmp_path: Path) -> None:
    source = _source()
    source_path = _write(tmp_path, source)
    cache_dir = tmp_path / "cache"
    picture = parse_source_text(source, log_failures=False)
    state = build_fragment_state(picture, source)
    assert state is not None
    snapshot = source_snapshot(source_path)
    assert snapshot is not None
    plan = Plan(
        key="plan-Main",
        name="Main",
        declared_by=None,
        artifact=ResolvedArtifact(
            code_path=source_path,
            resolved_base=tmp_path,
            library=tmp_path.name,
            deps_path=None,
            sidecar=SidecarState.ABSENT,
            dependencies=(),
        ),
    )
    writer = FragmentASTCache(cache_dir)
    try:
        assert writer.enabled is True
        source_path.unlink()
        executor = ParseExecutor(
            mode=LoadMode.DRAFT,
            workers=1,
            log_failures=False,
            debug=None,
            ast_cache=None,
            fragment_cache=writer,
            secure_cache_dir=cache_dir,
            pool_factory=parallel_module.process_pool,
        )
        executor._save_cached(
            plan,
            ParseOutcome(ast=picture, snapshot=snapshot, fragment_state=state),
        )
        assert not list((cache_dir / "fragments").glob("*.pickle"))
    finally:
        writer.close()


def test_session_without_enabled_ast_cache_leaves_fragment_cache_unset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    ast_cache = FileASTCache(cache_dir)
    assert ast_cache.enabled is True
    ast_cache.close()

    def disabled(_cache_dir: Path) -> FileASTCache:
        return ast_cache

    monkeypatch.setattr(load_session_module, "FileASTCache", disabled)
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        assert session.ast_cache is ast_cache
        assert session.fragment_cache is None
        assert session.owns_fragment_cache is False
        assert not (cache_dir / "fragments").exists()
    finally:
        session.close()


def test_fragment_cache_agrees_when_ast_cache_is_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    _write(tmp_path, _source(name="Lib"), name="Lib.s")
    _write(tmp_path, "Lib\n", name="Main.l")
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=30, rec_a_extra_field=True))
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, cache_dir=cache_dir)
    fragment_cache = session.fragment_cache
    ast_cache = session.ast_cache
    assert fragment_cache is not None and fragment_cache.enabled is True
    assert ast_cache is not None
    ast_cache.close()
    assert ast_cache.enabled is False
    results = _spy_incremental(monkeypatch)
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    try:
        parallel = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session, workers=2)
    finally:
        session.close()

    assert results and results[-1].used_incremental is True
    assert pool.tasks
    assert all(task[2] == str(cache_dir) for task in pool.tasks)
    assert all(task[6] is True for task in pool.tasks)
    _assert_projects_match(parallel, _load(tmp_path, workers=1))


def test_worker_disabled_fragment_flag_ignores_preexisting_fragment_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=41, rec_a_extra_field=True))
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})

    def forbidden(_cache_text: str) -> FragmentASTCache:
        raise AssertionError("a disabled parent fragment cache must not open a worker handle")

    monkeypatch.setattr(executor_module, "_worker_fragment_cache", forbidden)
    outcome = parse_code_file((str(source_path), LoadMode.DRAFT.value, str(cache_dir), False, False, False, False))
    assert outcome.ast is not None
    assert outcome.fragment_state is None


def test_injected_ast_cache_ignores_preexisting_fragment_store_in_workers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, _source())
    _write(tmp_path, _source(name="Lib"), name="Lib.s")
    _write(tmp_path, "Lib\n", name="Main.l")
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=42, rec_a_extra_field=True))
    lookup_cache = FileLookupCache(cache_dir)
    ast_cache = FileASTCache(cache_dir)
    session = ProjectLoadSession([tmp_path], LoadMode.DRAFT, lookup_cache=lookup_cache, ast_cache=ast_cache)
    assert session.fragment_cache is None
    fragments = cache_dir / "fragments"
    before = _tree_snapshot(fragments)
    results = _spy_incremental(monkeypatch)
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    try:
        loaded = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], session=session, workers=2)
    finally:
        session.close()
        ast_cache.close()
        lookup_cache.close()

    assert results == []
    assert pool.tasks
    assert all(task[6] is False for task in pool.tasks)
    assert _tree_snapshot(fragments) == before
    _assert_projects_match(loaded, _load(tmp_path, workers=1))


def test_six_field_worker_task_defaults_fragment_cache_from_cache_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = _write(tmp_path, _source())
    cache_dir = tmp_path / "cache"
    _load(tmp_path, cache_dir=cache_dir, workers=1)
    _write(tmp_path, _source(rec_a_datecode=43, rec_a_extra_field=True))
    monkeypatch.setattr(executor_module, "_WORKER_FRAGMENT_CACHES", {})
    outcome = parse_code_file((str(source_path), LoadMode.DRAFT.value, str(cache_dir), False, False, False))
    assert outcome.ast is not None
    assert outcome.fragment_state is not None
