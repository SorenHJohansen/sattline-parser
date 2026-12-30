"""Focused guards for worker cache handles, failure bounds, and pool teardown."""

from __future__ import annotations

import logging
import os
import pickle
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import pytest
from lark import Token
from lark.exceptions import UnexpectedToken

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import FileASTCache, LoadMode
from sattline_parser.project import executor as executor_module
from sattline_parser.project import parallel as parallel_module
from sattline_parser.project.executor import (
    MAX_FAILURE_MESSAGE,
    MAX_FAILURE_TOKEN_VALUE,
    ParseOutcome,
    parse_code_file,
    parse_failure_record,
)
from sattline_parser.project.models import SidecarState
from sattline_parser.project.plan import Plan, ResolvedArtifact
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot

from .._typing_support import invalid_value

_CODE = """"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: Prog"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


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


def _private_cache_layout(root: Path) -> None:
    root.mkdir(mode=0o700, exist_ok=True)
    child = root / "file_ast"
    child.mkdir(mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    os.chmod(child, 0o700)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_worker_cache_retries_a_disabled_handle_and_does_not_retain_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor_module, "_WORKER_CACHES", {})
    root = tmp_path / "cache"
    root.mkdir()
    (root / "file_ast").mkdir(mode=0o700)
    os.chmod(root, 0o755)

    first = executor_module._worker_cache(str(root))
    assert not first.enabled
    assert str(root) not in executor_module._WORKER_CACHES

    os.chmod(root, 0o700)
    second = executor_module._worker_cache(str(root))
    assert second.enabled
    assert executor_module._WORKER_CACHES[str(root)] is second


def test_worker_cache_recreates_a_handle_after_the_directory_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor_module, "_WORKER_CACHES", {})
    root = tmp_path / "cache"
    _private_cache_layout(root)
    first = executor_module._worker_cache(str(root))
    assert first.enabled

    child = root / "file_ast"
    child.rename(root / "file_ast-old")
    child.mkdir(mode=0o700)
    os.chmod(child, 0o700)

    second = executor_module._worker_cache(str(root))
    assert second is not first
    assert second.enabled
    assert not first.enabled


def test_worker_cache_table_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor_module, "_WORKER_CACHES", {})
    monkeypatch.setattr(executor_module, "_MAX_WORKER_CACHES", 2)
    roots = [tmp_path / f"cache{index}" for index in range(3)]
    for root in roots:
        _private_cache_layout(root)

    for root in roots:
        assert executor_module._worker_cache(str(root)).enabled

    assert len(executor_module._WORKER_CACHES) == 2


def test_worker_outcomes_report_cache_attempts(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    cache_root = tmp_path / "cache"
    assert FileASTCache(cache_root).enabled
    cold = parse_code_file((str(code), LoadMode.DRAFT.value, str(cache_root), False, False, True, True))
    assert cold.cache_attempted
    assert not cold.cached

    task = (str(code), LoadMode.DRAFT.value, str(cache_root), False, False, True, True)
    parsed = parse_code_file(task)
    assert parsed.ast is not None
    cache = FileASTCache(cache_root)
    snapshot = source_snapshot(code)
    assert snapshot is not None
    cache.save(code, LoadMode.DRAFT.value, parsed.ast, snapshot=snapshot)
    warm = parse_code_file(task)
    assert warm.cache_attempted
    assert warm.cached


def test_worker_outcome_without_a_snapshot_reports_no_hash(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    cache_root = tmp_path / "cache"
    assert FileASTCache(cache_root).enabled

    def missing_snapshot(path: Path, raw_bytes: bytes | None = None) -> SourceSnapshot | None:
        del path, raw_bytes
        return None

    outcome = parse_code_file(
        (str(code), LoadMode.DRAFT.value, str(cache_root), False, False, True, True),
        snapshot=missing_snapshot,
    )

    assert outcome.ast is not None
    assert outcome.snapshot is None
    assert outcome.stats.bytes_read == len(_CODE.encode("utf-8"))
    assert outcome.stats.files_stat_ed >= 1
    assert outcome.stats.bytes_hashed == 0


_Task = tuple[str, str, str | None, bool, bool, bool, bool]


class _CapturingPool:
    def __init__(self) -> None:
        self.tasks: list[_Task] = []

    def __enter__(self) -> _CapturingPool:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def map(self, function: object, iterable: Iterable[_Task], chunksize: int = 1) -> list[ParseOutcome]:
        del function, chunksize
        self.tasks = list(iterable)
        return [ParseOutcome() for _ in self.tasks]

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        del wait, cancel_futures


def _pool_factory_for(pool: object) -> Callable[[int], ProcessPoolExecutor]:
    def _factory(workers: int) -> ProcessPoolExecutor:
        del workers
        return invalid_value(pool)

    return _factory


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_a_disabled_parent_cache_is_not_passed_to_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    bad_root = tmp_path / "bad"
    bad_root.mkdir()
    os.chmod(bad_root, 0o755)
    cache = FileASTCache(bad_root)
    assert not cache.enabled
    monkeypatch.setattr(executor_module, "warm_default_parser", lambda: None)
    pool = _CapturingPool()
    executor = executor_module.ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=2,
        log_failures=False,
        debug=None,
        ast_cache=cache,
        secure_cache_dir=bad_root,
        pool_factory=_pool_factory_for(pool),
    )

    executor.parse([_plan(code, "A"), _plan(code, "B")])

    assert [task[2] for task in pool.tasks] == [None, None]
    assert [task[6] for task in pool.tasks] == [False, False]


def test_an_enabled_parent_cache_is_passed_to_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    good_root = tmp_path / "cache"
    cache = FileASTCache(good_root)
    assert cache.enabled
    monkeypatch.setattr(executor_module, "warm_default_parser", lambda: None)
    pool = _CapturingPool()
    executor = executor_module.ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=2,
        log_failures=False,
        debug=None,
        ast_cache=cache,
        secure_cache_dir=good_root,
        pool_factory=_pool_factory_for(pool),
    )

    executor.parse([_plan(code, "A"), _plan(code, "B")])

    assert [task[2] for task in pool.tasks] == [str(good_root), str(good_root)]
    assert [task[6] for task in pool.tasks] == [False, False]


def test_failure_records_bound_messages_and_token_values(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")

    def _boom(*args: object, **kwargs: object) -> BasePicture:
        del args, kwargs
        raise ValueError("x" * 200_000)

    outcome = parse_code_file(
        (str(code), LoadMode.DRAFT.value, None, False, False, True, False),
        parse_bytes=_boom,
    )
    record = outcome.failure_record
    assert outcome.failure is not None
    assert len(outcome.failure) <= MAX_FAILURE_MESSAGE
    assert record is not None
    assert len(record.message) <= MAX_FAILURE_MESSAGE
    assert len(pickle.dumps(outcome)) < 10_000


def test_a_token_value_in_a_failure_record_is_bounded() -> None:
    token = Token("NAME", "A" * 200_000)
    record = parse_failure_record(UnexpectedToken(token, {"X"}))

    assert record.token_value is not None
    assert len(record.token_value) <= MAX_FAILURE_TOKEN_VALUE
    assert len(record.message) <= MAX_FAILURE_MESSAGE


class _FakeWorker:
    def __init__(self, *, stays_alive: bool) -> None:
        self.stays_alive = stays_alive
        self.terminated = False
        self.killed = False
        self.joined = False
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def terminate(self) -> None:
        self.terminated = True
        if not self.stays_alive:
            self._alive = False

    def join(self, timeout: float | None = None) -> None:
        del timeout
        self.joined = True

    def kill(self) -> None:
        self.killed = True
        self._alive = False


def test_terminate_pool_workers_kills_survivors() -> None:
    stopped = _FakeWorker(stays_alive=False)
    survivor = _FakeWorker(stays_alive=True)

    executor_module._terminate_pool_workers(invalid_value([stopped, survivor]))

    assert stopped.terminated and stopped.joined
    assert not stopped.killed
    assert survivor.terminated and survivor.joined and survivor.killed


class _BrokenPool:
    def __enter__(self) -> _BrokenPool:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def map(self, function: object, iterable: object, chunksize: int = 1) -> object:
        del function, iterable, chunksize
        raise BrokenProcessPool("worker startup failed")

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        del wait, cancel_futures


def test_a_worker_bootstrap_failure_warns_about_the_main_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    monkeypatch.setattr(executor_module, "warm_default_parser", lambda: None)
    executor = executor_module.ParseExecutor(
        mode=LoadMode.DRAFT,
        workers=2,
        log_failures=False,
        debug=None,
        ast_cache=None,
        secure_cache_dir=None,
        pool_factory=_pool_factory_for(_BrokenPool()),
    )

    def _no_parse(plan: Plan) -> ParseOutcome:
        del plan
        return ParseOutcome()

    monkeypatch.setattr(executor, "_parse_in_process", _no_parse)
    with caplog.at_level(logging.WARNING, logger="sattline_parser.project.executor"):
        executor.parse([_plan(code, "A"), _plan(code, "B")])

    assert any("__main__" in record.message for record in caplog.records)


def test_pool_initializer_marks_and_warms_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    warmed: list[int] = []
    monkeypatch.setattr(parallel_module, "warm_default_parser", lambda: warmed.append(1))
    monkeypatch.delenv(parallel_module.POOL_WORKER_ENV, raising=False)
    try:
        parallel_module._initialize_pool_worker()
        assert os.environ.get(parallel_module.POOL_WORKER_ENV) == "1"
        assert warmed == [1]
    finally:
        os.environ.pop(parallel_module.POOL_WORKER_ENV, None)


def test_worker_accepts_six_field_task_without_cache_path(tmp_path: Path) -> None:
    code = tmp_path / "Main.s"
    code.write_text(_CODE, encoding="utf-8", newline="\n")
    outcome = parse_code_file((str(code), LoadMode.DRAFT.value, None, False, False, True))
    assert outcome.ast is not None
    assert outcome.fragment_state is None
