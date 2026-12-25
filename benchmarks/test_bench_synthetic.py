"""Benchmarks and deterministic metrics for parsing, ASTs, cache, and JSON output."""

from __future__ import annotations

import gc
import io
import tracemalloc
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from benchmarks._support import (
    Benchmark,
    MetricRecorder,
    cache_payload_bytes,
    minimal_source,
    object_graph_metrics,
    synthetic_source,
)
from sattline_parser import parse_and_validate, parse_source_text, to_json, validate_basepicture, walk
from sattline_parser.cli import main as cli_main
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import FileASTCache
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot

_SOURCE = synthetic_source("Synthetic", variable_count=32, equation_count=32)
_METRIC_SOURCE = synthetic_source("AstMetric", variable_count=32, equation_count=32)
_LARGE_SOURCE = synthetic_source("LargeOutput", variable_count=60, equation_count=60)
_PICTURE = parse_source_text(_SOURCE, log_failures=False)


def _prepare_cache(tmp_path: Path) -> tuple[FileASTCache, Path, BasePicture, SourceSnapshot]:
    code_path = tmp_path / "Synthetic.s"
    code_path.write_bytes(_SOURCE.encode("cp1252"))
    picture = parse_source_text(_SOURCE, log_failures=False)
    snapshot = source_snapshot(code_path)
    if snapshot is None:
        raise RuntimeError("synthetic source snapshot was not readable")
    cache = FileASTCache(tmp_path / "cache")
    if not cache.enabled:
        raise RuntimeError("synthetic cache directory is not usable")
    cache.save(code_path, "draft", picture, snapshot=snapshot)
    return cache, code_path, picture, snapshot


@pytest.fixture(scope="session")
def large_picture() -> BasePicture:
    return parse_source_text(_LARGE_SOURCE, log_failures=False)


def test_bench_synthetic_parse(benchmark: Benchmark) -> None:
    picture = benchmark(parse_source_text, _SOURCE)
    assert isinstance(picture, BasePicture)


def test_bench_synthetic_parse_and_validate(benchmark: Benchmark) -> None:
    picture, diagnostics = benchmark(parse_and_validate, _SOURCE)
    assert picture.program_name == "Synthetic"
    assert diagnostics == ()


def test_bench_synthetic_walk(benchmark: Benchmark) -> None:
    assert benchmark(lambda: sum(1 for _event in walk(_PICTURE))) > 0


def test_bench_validate_large_unit(benchmark: Benchmark) -> None:
    assert benchmark(validate_basepicture, _PICTURE) == ()


def test_bench_ast_cache_encode(benchmark: Benchmark, tmp_path: Path) -> None:
    cache, code_path, picture, snapshot = _prepare_cache(tmp_path)

    def encode() -> None:
        cache.save(code_path, "draft", picture, snapshot=snapshot)

    benchmark(encode)
    assert cache.load(code_path, "draft") is not None


def test_bench_ast_cache_decode(benchmark: Benchmark, tmp_path: Path) -> None:
    cache, code_path, _picture, _snapshot = _prepare_cache(tmp_path)
    loaded = benchmark(cache.load, code_path, "draft")
    assert loaded is not None


def test_bench_large_json_encode(benchmark: Benchmark, large_picture: BasePicture) -> None:
    encoded = benchmark(to_json, large_picture, compact=True)
    assert encoded.startswith("{")


def test_metrics_ast_memory_and_objects(benchmark_metrics: MetricRecorder) -> None:
    # Warm the shared parser so the trace measures the retained AST, not grammar
    # construction.
    parse_source_text(minimal_source("Warm"), log_failures=False)
    gc.collect()
    tracemalloc.start()
    try:
        picture = parse_source_text(_METRIC_SOURCE, log_failures=False)
        gc.collect()
        current_bytes, _peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    objects, graph_bytes = object_graph_metrics(picture)
    benchmark_metrics.record(
        "ast.memory.retained_bytes",
        current_bytes,
        unit="bytes",
        description="tracemalloc retained bytes for one parsed synthetic AST",
    )
    benchmark_metrics.record(
        "ast.graph.objects",
        objects,
        unit="objects",
        description="unique reachable objects in one parsed synthetic AST",
    )
    benchmark_metrics.record(
        "ast.graph.bytes",
        graph_bytes,
        unit="bytes",
        description="shallow sys.getsizeof bytes over reachable AST objects",
    )
    benchmark_metrics.record(
        "ast.walk.events",
        sum(1 for _event in walk(picture)),
        unit="objects",
        description="walk events yielded by one parsed synthetic AST",
    )


def test_metrics_ast_cache_payload(benchmark_metrics: MetricRecorder, tmp_path: Path) -> None:
    cache, _code_path, _picture, _snapshot = _prepare_cache(tmp_path)
    entries = sorted(cache.cache_dir.glob("*.pickle"))
    assert len(entries) == 1
    raw = entries[0].read_bytes()
    payload_bytes = cache_payload_bytes(raw)
    assert 0 < payload_bytes < len(raw)
    benchmark_metrics.record(
        "ast_cache.entry_bytes",
        len(raw),
        unit="bytes",
        description="signed AST cache entry file bytes for one synthetic unit",
    )
    benchmark_metrics.record(
        "ast_cache.payload_bytes",
        payload_bytes,
        unit="bytes",
        description="AST cache payload bytes after the signed envelope header",
    )


def test_metrics_large_json_output_memory(benchmark_metrics: MetricRecorder, tmp_path: Path) -> None:
    picture = parse_source_text(_LARGE_SOURCE, log_failures=False)
    gc.collect()
    tracemalloc.start()
    try:
        public_json = to_json(picture, compact=True)
        _current, public_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(public_json) > 1000

    source_path = tmp_path / "LargeOutput.s"
    source_path.write_bytes(_LARGE_SOURCE.encode("cp1252"))
    buffer = io.StringIO()
    gc.collect()
    tracemalloc.start()
    try:
        with redirect_stdout(buffer):
            status = cli_main(["parse", str(source_path), "--tree", "--depth", "64", "--compact"])
        _current, cli_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    cli_output = buffer.getvalue()
    assert status == 0
    assert cli_output.startswith("{")
    assert '"schema":"sattline.v1.parse"' in cli_output

    benchmark_metrics.record(
        "json_output.public_output_bytes",
        len(public_json),
        unit="bytes",
        description="compact public to_json output bytes for a large synthetic AST",
    )
    benchmark_metrics.record(
        "json_output.public_peak_bytes",
        public_peak,
        unit="bytes",
        description="tracemalloc peak while encoding the large public JSON output",
    )
    benchmark_metrics.record(
        "json_output.cli_output_bytes",
        len(cli_output),
        unit="bytes",
        description="CLI parse --tree --compact JSON output bytes for a large synthetic unit",
    )
    benchmark_metrics.record(
        "json_output.cli_peak_bytes",
        cli_peak,
        unit="bytes",
        description="tracemalloc peak while parsing and encoding the large CLI JSON output",
    )
