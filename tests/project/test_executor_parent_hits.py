"""Focused guards for parent-side AST cache hits before worker pools."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from types import TracebackType

import pytest

from sattline_parser.api import parse_source_file
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import (
    ArtifactLoadError,
    FileASTCache,
    LoadMode,
    ProjectLoader,
    ProjectLoadError,
    SattLineProject,
)
from sattline_parser.project import executor as executor_module
from sattline_parser.project import parallel as parallel_module
from sattline_parser.project.executor import (
    ParseExecutor,
    ParseOutcome,
    ParseTask,
    parse_code_file,
)
from sattline_parser.project.models import SidecarState
from sattline_parser.project.plan import Plan, ResolvedArtifact
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot

from .._typing_support import invalid_value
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
_BROKEN = "this is not a SattLine program at all $$$"


def _plan(code_path: Path, name: str = "Main") -> Plan:
    return Plan(
        key=f"plan-{name}",
        name=name,
        declared_by=None,
        artifact=ResolvedArtifact(
            code_path=code_path,
            resolved_base=code_path.parent,
            library=code_path.parent.name,
            deps_path=None,
            sidecar=SidecarState.ABSENT,
            dependencies=(),
        ),
    )


def _write_tree(root: Path) -> None:
    write_file(root, "Lib.s", _CODE)
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "Lib\n")


def _prime(cache_dir: Path, code_path: Path) -> None:
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    cache = FileASTCache(cache_dir)
    assert cache.enabled
    cache.save(code_path, LoadMode.DRAFT.value, parse_source_file(code_path), snapshot=snapshot)
    cache.close()


class _InlinePool:
    """Run worker tasks in this process and record exactly what was dispatched."""

    def __init__(self, *, before_map: Callable[[], None] | None = None, fail: BaseException | None = None) -> None:
        self.tasks: list[ParseTask] = []
        self.function: Callable[[ParseTask], ParseOutcome] | None = None
        self.before_map = before_map
        self.fail = fail
        self.shutdowns: list[tuple[bool, bool]] = []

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
        self.function = function
        self.tasks = list(iterable)
        if self.before_map is not None:
            self.before_map()
        if self.fail is not None:
            raise self.fail
        return [function(task) for task in self.tasks]

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.shutdowns.append((wait, cancel_futures))


def _inline_factory(pool: _InlinePool) -> Callable[[int], ProcessPoolExecutor]:
    def _factory(workers: int) -> ProcessPoolExecutor:
        del workers
        return invalid_value(pool)

    return _factory


def _executor(
    *,
    workers: int = 2,
    ast_cache: FileASTCache | None,
    secure_cache_dir: Path | None = None,
    debug: Callable[[str], None] | None = None,
    pool_factory: Callable[[int], ProcessPoolExecutor],
) -> ParseExecutor:
    return ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=workers,
        log_failures=False,
        debug=debug,
        ast_cache=ast_cache,
        secure_cache_dir=secure_cache_dir,
        pool_factory=pool_factory,
    )


def test_an_all_hit_parallel_load_starts_no_pool_and_matches_serial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=1)
    warm_serial = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=1)
    assert warm_serial.cache_info.ast_hits == 2

    def forbidden_pool(workers: int) -> ProcessPoolExecutor:
        raise AssertionError(f"an all-hit load must not start a pool for {workers} workers")

    def forbidden_warm() -> None:
        raise AssertionError("an all-hit load must not warm a parser for workers")

    monkeypatch.setattr(parallel_module, "process_pool", forbidden_pool)
    monkeypatch.setattr(executor_module, "warm_default_parser", forbidden_warm)
    warm_parallel = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert warm_parallel.programs() == warm_serial.programs()
    assert warm_parallel.cache_info == warm_serial.cache_info
    assert warm_parallel.cache_info.ast_hits == 2
    assert warm_parallel.cache_info.ast_misses == 0


def test_worker_receives_only_misses_and_skips_a_duplicate_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    main = tmp_path / "Main.s"
    lib = tmp_path / "Lib.s"
    _prime(cache_dir, main)

    load_calls: list[Path] = []
    read_only_calls: list[Path] = []
    real_load = FileASTCache.load_with_snapshot
    real_load_read_only = FileASTCache.load_read_only_with_snapshot

    def recording_load(self: FileASTCache, code_path: Path, mode: str) -> tuple[BasePicture, SourceSnapshot] | None:
        load_calls.append(code_path)
        return real_load(self, code_path, mode)

    def recording_load_read_only(
        self: FileASTCache, code_path: Path, mode: str
    ) -> tuple[BasePicture, SourceSnapshot] | None:
        read_only_calls.append(code_path)
        return real_load_read_only(self, code_path, mode)

    monkeypatch.setattr(FileASTCache, "load_with_snapshot", recording_load)
    monkeypatch.setattr(FileASTCache, "load_read_only_with_snapshot", recording_load_read_only)
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))

    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert tuple(project.programs()) == ("lib", "main")
    assert [Path(task[0]) for task in pool.tasks] == [lib]
    assert [task[2] for task in pool.tasks] == [str(cache_dir)]
    assert len(pool.tasks[0]) == 7 and pool.tasks[0][5] is False and pool.tasks[0][6] is True
    assert [path.name for path in read_only_calls] == ["Lib.s", "Main.s"]
    assert load_calls == []
    assert project.cache_info.ast_hits == 1
    assert project.cache_info.ast_misses == 1
    # The worker still hashed its parsed bytes, so the parent stored the miss.
    reader = FileASTCache(cache_dir, read_only=True)
    assert reader.load(lib, LoadMode.DRAFT.value) is not None
    assert reader.load(main, LoadMode.DRAFT.value) is not None
    reader.close()


def test_a_worker_skipping_the_lookup_still_snapshots_parsed_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    FileASTCache(cache_dir).close()

    def forbidden_load(self: FileASTCache, code_path: Path, mode: str) -> object:
        del self, code_path, mode
        raise AssertionError("a parent-missed plan must not be looked up again by a worker")

    monkeypatch.setattr(executor_module, "_WORKER_CACHES", {})
    monkeypatch.setattr(FileASTCache, "load", forbidden_load)
    task: ParseTask = (str(code), LoadMode.DRAFT.value, str(cache_dir), False, False, False, True)
    outcome = parse_code_file(task)

    assert outcome.ast is not None
    assert not outcome.cached
    assert outcome.cache_attempted is False
    assert outcome.snapshot == source_snapshot(code)


def test_a_parallel_cache_write_failure_is_reported_without_failing_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    events: list[str] = []

    def failing_save(
        self: FileASTCache,
        code_path: Path,
        mode: str,
        ast: BasePicture,
        *,
        snapshot: SourceSnapshot | None = None,
    ) -> None:
        del self, code_path, mode, ast, snapshot
        raise OSError("disk full")

    monkeypatch.setattr(FileASTCache, "save", failing_save)
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    project = SattLineProject.load(
        [tmp_path],
        LoadMode.DRAFT,
        ("Main",),
        cache_dir=cache_dir,
        workers=2,
        debug=events.append,
    )

    assert tuple(project.programs()) == ("lib", "main")
    assert any("Cache write failed" in event for event in events)
    assert project.cache_info.ast_misses == 2


def test_a_source_change_after_a_parent_miss_reparses_and_caches_the_new_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = write_file(tmp_path, "Main.s", _CODE)
    write_file(tmp_path, "Lib.s", _CODE)
    write_file(tmp_path, "Main.l", "Lib\n")
    cache_dir = tmp_path / "cache"
    edited = _CODE.replace("name: Prog", "name: Proq")

    def change_source() -> None:
        main.write_text(edited, encoding="utf-8")

    pool = _InlinePool(before_map=change_source)
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert project.cache_info.ast_hits == 0
    assert project.cache_info.ast_misses == 2
    assert project.get("Main").code.program_name == "Proq"
    reader = FileASTCache(cache_dir, read_only=True)
    cached = reader.load(main, LoadMode.DRAFT.value)
    assert cached is not None
    assert cached.program_name == "Proq"


def test_a_same_size_edit_rejects_a_parent_hit_and_reparses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main = write_file(tmp_path, "Main.s", _CODE)
    write_file(tmp_path, "Lib.s", _CODE)
    write_file(tmp_path, "Main.l", "Lib\n")
    cache_dir = tmp_path / "cache"
    _prime(cache_dir, main)
    stat_result = main.stat()
    edited = _CODE.replace("name: Prog", "name: Proq")
    main.write_text(edited, encoding="utf-8")
    os.utime(main, ns=(stat_result.st_atime_ns, stat_result.st_mtime_ns))

    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert [Path(task[0]).name for task in pool.tasks] == ["Lib.s", "Main.s"]
    assert project.cache_info.ast_hits == 0
    assert project.cache_info.ast_misses == 2
    assert project.get("Main").code.program_name == "Proq"


def test_pool_creation_failure_parses_misses_in_process_without_double_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"

    def unavailable(workers: int) -> ProcessPoolExecutor:
        raise OSError(f"cannot start {workers} workers here")

    monkeypatch.setattr(parallel_module, "process_pool", unavailable)
    with caplog.at_level(logging.WARNING, logger="sattline_parser.project.executor"):
        project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert tuple(project.programs()) == ("lib", "main")
    assert project.cache_info.ast_hits == 0
    assert project.cache_info.ast_misses == 2
    assert any("worker pool unavailable" in record.message for record in caplog.records)


def test_pool_failure_keeps_parent_hits_and_does_not_recount_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    _prime(cache_dir, tmp_path / "Main.s")
    pool = _InlinePool(fail=BrokenProcessPool("a worker died"))
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))

    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2)

    assert tuple(project.programs()) == ("lib", "main")
    assert project.cache_info.ast_hits == 1
    assert project.cache_info.ast_misses == 1
    assert pool.shutdowns == [(True, True)]
    assert FileASTCache(cache_dir, read_only=True).load(tmp_path / "Lib.s", LoadMode.DRAFT.value) is not None


def test_debug_replay_follows_plan_order_for_parent_hits_and_worker_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"
    main = tmp_path / "Main.s"
    lib = tmp_path / "Lib.s"
    _prime(cache_dir, main)
    events: list[str] = []
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))

    SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Main",), cache_dir=cache_dir, workers=2, debug=events.append)

    ordered = [event for event in events if event.startswith(("Parsing: ", "Using cached AST for: "))]
    assert ordered == [f"Parsing: {lib}", f"Using cached AST for: {main}"]


def test_failure_reconstruction_matches_serial_in_a_mixed_parallel_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = write_file(tmp_path, "Good.s", _CODE)
    write_file(tmp_path, "Broken.s", _BROKEN)
    with pytest.raises(ArtifactLoadError) as serial_info:
        SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Good", "Broken"), workers=1)

    cache_dir = tmp_path / "cache"
    _prime(cache_dir, good)
    pool = _InlinePool()
    monkeypatch.setattr(parallel_module, "process_pool", _inline_factory(pool))
    with pytest.raises(ArtifactLoadError) as parallel_info:
        SattLineProject.load([tmp_path], LoadMode.DRAFT, ("Good", "Broken"), cache_dir=cache_dir, workers=2)

    serial_error: ProjectLoadError = serial_info.value
    parallel_error: ProjectLoadError = parallel_info.value
    assert type(parallel_error) is type(serial_error)
    assert str(parallel_error) == str(serial_error)
    assert type(parallel_error.__cause__) is type(serial_error.__cause__)
    assert parallel_error.source_line == serial_error.source_line
    assert [Path(task[0]).name for task in pool.tasks] == ["Broken.s"]


def test_nested_or_disabled_pool_load_still_counts_cache_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_tree(tmp_path)
    cache_dir = tmp_path / "cache"

    def forbidden(workers: int) -> ProcessPoolExecutor:
        raise AssertionError(f"a nested load must not start a pool for {workers} workers")

    monkeypatch.setattr(parallel_module, "process_pool", forbidden)
    loader = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=cache_dir,
        workers=4,
    )
    with parallel_module.load_in_progress():
        loader.resolve(("Main",))
    assert loader.cache_info.ast_hits == 0
    assert loader.cache_info.ast_misses == 2

    warm = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=cache_dir,
        workers=4,
    )
    with parallel_module.load_in_progress():
        warm.resolve(("Main",))
    assert warm.cache_info.ast_hits == 2
    assert warm.cache_info.ast_misses == 0


def test_disabled_parent_cache_sends_tasks_without_cache_text(tmp_path: Path) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    pool = _InlinePool()
    cache = FileASTCache(tmp_path / "cache")
    cache._disable()
    executor = _executor(
        ast_cache=cache,
        secure_cache_dir=tmp_path / "cache",
        pool_factory=_inline_factory(pool),
    )

    outcomes = executor.parse([_plan(code, "A"), _plan(code, "B")])

    assert len(outcomes) == 2
    assert all(outcome.ast is not None for outcome in outcomes.values())
    assert [task[2] for task in pool.tasks] == [None, None]
    assert executor.ast_hits == 0
    assert executor.ast_misses == 0


def test_a_read_only_parent_cache_serves_hits_without_touching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = write_file(tmp_path, "A.s", _CODE)
    second = write_file(tmp_path, "B.s", _CODE)
    cache_dir = tmp_path / "cache"
    _prime(cache_dir, first)
    _prime(cache_dir, second)
    reader = FileASTCache(cache_dir, read_only=True)
    entries = sorted((cache_dir / "file_ast").glob("*.pickle"))
    stamps = [entry.stat().st_mtime_ns for entry in entries]

    def forbidden(workers: int) -> ProcessPoolExecutor:
        raise AssertionError(f"read-only all-hit load must not start {workers} workers")

    executor = _executor(
        ast_cache=reader,
        secure_cache_dir=cache_dir,
        pool_factory=forbidden,
    )
    outcomes = executor.parse([_plan(first, "A"), _plan(second, "B")])

    assert all(outcome.cached and outcome.ast is not None for outcome in outcomes.values())
    assert executor.ast_hits == 2
    assert executor.ast_misses == 0
    assert [entry.stat().st_mtime_ns for entry in entries] == stamps


def test_load_read_only_validates_without_touching_or_writing(tmp_path: Path) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    _prime(cache_dir, code)
    entry = next((cache_dir / "file_ast").glob("*.pickle"))
    stamp = entry.stat().st_mtime_ns

    cache = FileASTCache(cache_dir)
    assert cache.load_read_only(code, LoadMode.DRAFT.value) is not None
    assert entry.stat().st_mtime_ns == stamp
    assert (cache.hits, cache.misses) == (1, 0)

    missing = tmp_path / "Missing.s"
    assert cache.load_read_only(missing, LoadMode.DRAFT.value) is None
    assert (cache.hits, cache.misses) == (1, 1)
    assert entry.stat().st_mtime_ns == stamp

    cache.close()
    assert cache.load_read_only(code, LoadMode.DRAFT.value) is None


def test_worker_failure_with_a_skipped_lookup_reports_no_cache_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = tmp_path / "Unreadable.s"
    cache_dir = tmp_path / "cache"
    FileASTCache(cache_dir).close()

    def forbid_hash(path: Path, raw_bytes: bytes | None = None) -> SourceSnapshot | None:
        del path, raw_bytes
        raise AssertionError("a failed parse must not hash the source")

    monkeypatch.setattr(executor_module, "source_snapshot", forbid_hash)
    task: ParseTask = (str(code), LoadMode.DRAFT.value, str(cache_dir), False, False, False, True)
    outcome = parse_code_file(task)

    assert outcome.failure is not None
    assert outcome.failure_record is not None
    assert outcome.cache_attempted is False


def test_executor_clears_parent_misses_between_parse_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    cache = FileASTCache(cache_dir)
    assert cache.enabled
    monkeypatch.setattr(executor_module, "warm_default_parser", lambda: None)
    pool = _InlinePool()
    first_plan = _plan(code, "A")
    second_plan = _plan(code, "B")
    executor = _executor(
        ast_cache=cache,
        secure_cache_dir=cache_dir,
        pool_factory=_inline_factory(pool),
    )
    executor.parse([first_plan, second_plan])
    assert executor.ast_misses == 2
    assert executor.ast_hits == 0

    executor.parse([first_plan])

    assert executor.ast_hits == 1
    assert executor.ast_misses == 2
    assert executor.outcomes[first_plan.key].ast is not None


def test_executor_handles_a_plan_sequence_with_a_single_plan(tmp_path: Path) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    cache_dir = tmp_path / "cache"
    _prime(cache_dir, code)
    cache = FileASTCache(cache_dir)
    executor = _executor(ast_cache=cache, secure_cache_dir=cache_dir, pool_factory=_inline_factory(_InlinePool()))
    executor.parse([_plan(code, "Main")])

    assert executor.ast_hits == 1
    assert executor.ast_misses == 0
    outcome = executor.outcomes[_plan(code, "Main").key]
    assert outcome.ast is not None


def test_worker_debug_messages_are_returned_only_when_requested(tmp_path: Path) -> None:
    code = write_file(tmp_path, "Main.s", _CODE)
    quiet = parse_code_file((str(code), LoadMode.DRAFT.value, None, False, False, True, False))
    loud = parse_code_file((str(code), LoadMode.DRAFT.value, None, False, True, True, False))

    assert quiet.debug == ()
    assert loud.debug[0] == f"Parsing: {code}"
