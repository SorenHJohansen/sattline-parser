"""Benchmark session hooks: machine metadata and deterministic metric capture."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from benchmarks._support import MetricRecorder
from benchmarks.compare_baseline import collect_environment

_SATT_ENVIRONMENT_KEY = "sattline_environment"


def pytest_benchmark_update_machine_info(config: pytest.Config, machine_info: dict[str, object]) -> None:
    """Add parser, dependency, and plugin metadata to pytest-benchmark JSON."""
    del config
    machine_info[_SATT_ENVIRONMENT_KEY] = collect_environment()


@pytest.fixture(scope="session")
def benchmark_metrics() -> Iterator[MetricRecorder]:
    """Collect deterministic metrics and write them when the env var is set."""
    recorder = MetricRecorder()
    yield recorder
    destination = os.environ.get("SATT_BENCHMARK_METRICS_JSON")
    if destination:
        recorder.write(Path(destination))
