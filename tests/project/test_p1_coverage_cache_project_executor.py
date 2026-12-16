"""Focused coverage tests for executor helper edge paths."""

from __future__ import annotations

from sattline_parser.project import executor as executor_module

from .._typing_support import invalid_value


class _NoProcessTable:
    pass


class _WithProcessTable:
    def __init__(self, workers: dict[object, object]) -> None:
        self._processes = workers


class _DeadWorker:
    def is_alive(self) -> bool:
        return False

    def terminate(self) -> None:
        raise AssertionError("a dead worker must not be terminated")

    def join(self, timeout: float | None = None) -> None:
        del timeout

    def kill(self) -> None:
        raise AssertionError("a dead worker must not be killed")


def test_bounded_text_with_a_tiny_limit_returns_the_prefix() -> None:
    assert executor_module._bounded_text("abcdef", 3) == "abc"
    assert executor_module._bounded_text("abcdef", 1) == "a"


def test_pool_workers_reports_no_workers_for_a_non_dict_process_table() -> None:
    assert executor_module._pool_workers(invalid_value(_NoProcessTable())) == []


def test_pool_workers_returns_process_table_values() -> None:
    first = object()
    second = object()
    pool = _WithProcessTable({"a": first, "b": second})

    assert executor_module._pool_workers(invalid_value(pool)) == [first, second]


def test_terminate_pool_workers_skips_a_dead_worker() -> None:
    executor_module._terminate_pool_workers([_DeadWorker()])
