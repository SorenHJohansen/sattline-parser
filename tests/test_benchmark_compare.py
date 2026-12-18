"""Tests for the advisory benchmark baseline comparison tooling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks import compare_baseline
from benchmarks.compare_baseline import (
    Budget,
    ComparisonRow,
    compare_documents,
    environment_mismatches,
    environments_match,
    format_report,
    main,
)
from sattline_parser._json_types import (
    JsonObject,
    json_bool_field,
    json_field,
    json_int_field,
    json_object_field,
    json_string_field,
    load_json_object,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_COMMITTED_BASELINE = _REPO_ROOT / "benchmarks" / "baseline.json"


def _environment(*, machine: str = "x86_64", python: str = "3.12.16") -> JsonObject:
    return {
        "platform": {
            "system": "Linux",
            "release": "7.3.6",
            "version": "test",
            "machine": machine,
            "processor": "",
            "node": "bench-host",
        },
        "hardware": {"cpu_count": 12},
        "python": {
            "implementation": "CPython",
            "version": python,
            "compiler": "gcc",
            "build": ["main", "2026-01-01"],
        },
        "packages": {
            "sattline-parser": "2026.11.9",
            "lark": "1.3.1",
            "regex": "2026.11.25",
        },
        "parser": {
            "grammar_fingerprint": "abc123",
            "lexer_plugin": "sattline_parser.grammar.sattline_lexer.SattLineLexer",
        },
        "plugins": {
            "pytest": "9.2.0",
            "pytest-benchmark": "5.3.1",
            "pytest-cov": "7.0.0",
            "pytest-xdist": "3.8.0",
            "pytest-timeout": "2.4.0",
            "contextual_lexer": "sattline_parser.grammar.sattline_lexer.SattLineLexer",
        },
    }


def _budget(*, ratio: float, floor: float, advisory: bool) -> JsonObject:
    return {"ratio": ratio, "floor": floor, "advisory": advisory}


def _timing(value: float, *, ratio: float = 3.0, floor: float = 0.001, advisory: bool = True) -> JsonObject:
    return {"value": value, "unit": "seconds", "budget": _budget(ratio=ratio, floor=floor, advisory=advisory)}


def _metric(value: int, unit: str, *, ratio: float, floor: float = 0.0) -> JsonObject:
    return {"value": value, "unit": unit, "budget": _budget(ratio=ratio, floor=floor, advisory=False)}


def _baseline() -> JsonObject:
    return {
        "schema_version": 1,
        "environment": _environment(),
        "timings": {
            "benchmarks/test_x.py::test_ok": _timing(0.1),
            "benchmarks/test_x.py::test_warn": _timing(0.01),
            "benchmarks/test_x.py::test_missing": _timing(0.02),
        },
        "metrics": {
            "metric.ok": _metric(100, "bytes", ratio=1.15),
            "metric.regressed": _metric(100, "bytes", ratio=1.15),
            "metric.missing": _metric(10, "imports", ratio=1.0),
        },
    }


def _benchmark_entry(fullname: str, median: float) -> JsonObject:
    return {
        "fullname": fullname,
        "stats": {"median": median, "mean": median, "min": median},
    }


def _benchmark_report(environment: JsonObject | None = None) -> JsonObject:
    return {
        "machine_info": {"sattline_environment": _environment() if environment is None else environment},
        "benchmarks": [
            _benchmark_entry("benchmarks/test_x.py::test_ok", 0.15),
            _benchmark_entry("benchmarks/test_x.py::test_warn", 0.05),
            _benchmark_entry("benchmarks/test_x.py::test_new", 0.03),
        ],
    }


def _metrics_report(environment: JsonObject | None = None) -> JsonObject:
    return {
        "schema_version": 1,
        "environment": _environment() if environment is None else environment,
        "metrics": {
            "metric.ok": {"value": 110, "unit": "bytes"},
            "metric.regressed": {"value": 150, "unit": "bytes"},
            "metric.new": {"value": 5, "unit": "imports"},
        },
    }


def _rows_by_name(rows: list[ComparisonRow]) -> dict[str, ComparisonRow]:
    return {row.name: row for row in rows}


def test_budget_allows_ratio_and_absolute_floor() -> None:
    budget = Budget(ratio=3.0, floor=0.001, advisory=True)
    assert budget.allowed(0.01) == pytest.approx(0.03)
    assert budget.allowed(0.0001) == pytest.approx(0.0011)
    assert "advisory" in budget.label()


def test_compare_reports_ok_advisory_missing_new_and_metric_regression() -> None:
    rows = _rows_by_name(compare_documents(_baseline(), _benchmark_report(), _metrics_report()))

    assert rows["benchmarks/test_x.py::test_ok"].status == "ok"
    assert rows["benchmarks/test_x.py::test_ok"].delta == pytest.approx(0.05)
    assert rows["benchmarks/test_x.py::test_ok"].ratio == pytest.approx(1.5)
    assert rows["benchmarks/test_x.py::test_warn"].status == "advisory-warn"
    assert rows["benchmarks/test_x.py::test_warn"].ratio == pytest.approx(5.0)
    assert rows["benchmarks/test_x.py::test_warn"].budget is not None
    assert rows["benchmarks/test_x.py::test_warn"].budget.advisory is True
    assert rows["benchmarks/test_x.py::test_missing"].status == "missing"
    assert rows["benchmarks/test_x.py::test_missing"].current is None
    assert rows["benchmarks/test_x.py::test_new"].status == "new"
    assert rows["benchmarks/test_x.py::test_new"].baseline is None

    assert rows["metric.ok"].status == "ok"
    assert rows["metric.regressed"].status == "regressed"
    assert rows["metric.regressed"].delta == 50
    assert rows["metric.regressed"].ratio == pytest.approx(1.5)
    assert rows["metric.regressed"].budget is not None
    assert rows["metric.regressed"].budget.advisory is False
    assert rows["metric.missing"].status == "missing"
    assert rows["metric.new"].status == "new"


def test_compare_marks_environment_mismatch() -> None:
    other = _environment(machine="aarch64", python="3.14.0")
    assert not environments_match(_environment(), other)
    differences = environment_mismatches(_environment(), other)
    assert len(differences) >= 2

    rows = _rows_by_name(compare_documents(_baseline(), _benchmark_report(other), _metrics_report(other)))

    assert rows["benchmarks/test_x.py::test_ok"].status == "environment-mismatch"
    assert rows["benchmarks/test_x.py::test_warn"].status == "environment-mismatch"
    assert rows["benchmarks/test_x.py::test_missing"].status == "missing"
    assert rows["benchmarks/test_x.py::test_new"].status == "new"
    assert rows["metric.ok"].status == "environment-mismatch"
    assert rows["metric.regressed"].status == "environment-mismatch"


def test_main_reports_metrics_environment_mismatch_and_strict_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    other = _environment(machine="aarch64", python="3.14.0")
    baseline = _write_json(tmp_path / "baseline.json", _baseline())
    benchmark_json = _write_json(tmp_path / "benchmark.json", _benchmark_report())
    metrics_json = _write_json(tmp_path / "metrics.json", _metrics_report(other))
    arguments = [
        "--baseline",
        str(baseline),
        "--benchmark-json",
        str(benchmark_json),
        "--metrics-json",
        str(metrics_json),
    ]

    assert main(arguments) == 0
    output = capsys.readouterr().out
    assert "environment: mismatch" in output
    assert "metrics.platform.machine" in output

    assert main([*arguments, "--fail-on-regression"]) == 1
    capsys.readouterr()


def test_comparison_report_contains_required_columns() -> None:
    rows = compare_documents(_baseline(), _benchmark_report(), _metrics_report())
    report = format_report(rows, environment_note="environment: match")
    assert "status" in report
    assert "baseline" in report
    assert "current" in report
    assert "delta" in report
    assert "ratio" in report
    assert "budget" in report
    assert "environment: match" in report
    assert "advisory-warn" in report
    assert "regressed" in report


def _write_json(path: Path, document: JsonObject) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_main_exits_zero_by_default_and_fails_with_opt_in(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    baseline = _write_json(tmp_path / "baseline.json", _baseline())
    benchmark_json = _write_json(tmp_path / "benchmark.json", _benchmark_report())
    metrics_json = _write_json(tmp_path / "metrics.json", _metrics_report())
    arguments = [
        "--baseline",
        str(baseline),
        "--benchmark-json",
        str(benchmark_json),
        "--metrics-json",
        str(metrics_json),
    ]

    assert main(arguments) == 0
    output = capsys.readouterr().out
    assert "advisory-warn" in output
    assert "regressed" in output

    assert main([*arguments, "--fail-on-regression"]) == 1
    capsys.readouterr()

    assert main([*arguments, "--json"]) == 0
    decoded = load_json_object(capsys.readouterr().out, path="comparison")
    rows = decoded.get("rows")
    assert isinstance(rows, list)
    assert {str(row["status"]) for row in rows if isinstance(row, dict)} >= {"advisory-warn", "regressed", "ok"}


def test_write_baseline_sets_metadata_and_per_entry_budgets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    benchmark_json = _write_json(tmp_path / "benchmark.json", _benchmark_report())
    metrics_json = _write_json(tmp_path / "metrics.json", _metrics_report())
    destination = tmp_path / "baseline.json"

    assert (
        main(
            [
                "--write-baseline",
                str(destination),
                "--benchmark-json",
                str(benchmark_json),
                "--metrics-json",
                str(metrics_json),
            ]
        )
        == 0
    )
    assert "wrote baseline" in capsys.readouterr().out
    baseline = load_json_object(destination.read_text(encoding="utf-8"), path="baseline")

    assert json_int_field(baseline, "schema_version") == 1
    environment = json_object_field(baseline, "environment")
    assert json_string_field(json_object_field(environment, "platform"), "machine")
    assert json_string_field(json_object_field(environment, "python"), "version")
    assert json_string_field(json_object_field(environment, "packages"), "lark")
    assert json_string_field(json_object_field(environment, "packages"), "regex")
    assert json_string_field(json_object_field(environment, "parser"), "grammar_fingerprint")
    assert json_string_field(json_object_field(environment, "plugins"), "pytest-benchmark")

    timings = json_object_field(baseline, "timings")
    entry = json_object_field(timings, "benchmarks/test_x.py::test_ok")
    timing_budget = json_object_field(entry, "budget")
    assert json_bool_field(timing_budget, "advisory") is True
    assert json_field(timing_budget, "ratio") == 3.0
    assert json_field(timing_budget, "floor") == 0.001

    metrics = json_object_field(baseline, "metrics")
    metric_entry = json_object_field(metrics, "metric.ok")
    metric_budget = json_object_field(metric_entry, "budget")
    assert json_bool_field(metric_budget, "advisory") is False
    import_entry = json_object_field(metrics, "metric.new")
    import_budget = json_object_field(import_entry, "budget")
    assert json_field(import_budget, "ratio") == 1.0


def _assert_number_field(document: JsonObject, key: str, *, path: str) -> float:
    value = json_field(document, key, path=path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AssertionError(f"{path}.{key} is not a number")
    return float(value)


def test_committed_baseline_has_schema_metadata_and_budgets() -> None:
    baseline = load_json_object(_COMMITTED_BASELINE.read_text(encoding="utf-8"), path="baseline")

    assert compare_baseline.SCHEMA_VERSION == 1
    assert json_int_field(baseline, "schema_version") == 1
    environment = json_object_field(baseline, "environment")
    for group, keys in {
        "platform": ("system", "release", "machine"),
        "hardware": ("cpu_count",),
        "python": ("implementation", "version", "compiler"),
        "packages": ("sattline-parser", "lark", "regex"),
        "parser": ("grammar_fingerprint", "lexer_plugin"),
        "plugins": ("pytest-benchmark", "contextual_lexer"),
    }.items():
        section = json_object_field(environment, group)
        for key in keys:
            json_field(section, key, path=f"environment.{group}")

    timings = json_object_field(baseline, "timings")
    assert timings
    expected_timings = {
        "benchmarks/test_bench_parse.py::test_bench_parse_source_text",
        "benchmarks/test_bench_parse.py::test_bench_parse_and_validate",
        "benchmarks/test_bench_parse.py::test_bench_walk",
        "benchmarks/test_bench_project.py::test_bench_project_load_deep_chain",
        "benchmarks/test_bench_project.py::test_bench_project_load_wide_graph",
        "benchmarks/test_bench_project.py::test_bench_project_load_cold_ast_cache",
        "benchmarks/test_bench_project.py::test_bench_project_load_warm_ast_cache",
        "benchmarks/test_bench_introspection.py::test_bench_resolved_index_build",
        "benchmarks/test_bench_synthetic.py::test_bench_synthetic_parse",
        "benchmarks/test_bench_synthetic.py::test_bench_synthetic_parse_and_validate",
        "benchmarks/test_bench_synthetic.py::test_bench_synthetic_walk",
        "benchmarks/test_bench_synthetic.py::test_bench_validate_large_unit",
        "benchmarks/test_bench_synthetic.py::test_bench_ast_cache_encode",
        "benchmarks/test_bench_synthetic.py::test_bench_ast_cache_decode",
        "benchmarks/test_bench_synthetic.py::test_bench_large_json_encode",
        "benchmarks/test_bench_fresh_process.py::test_bench_fresh_process_first_parse_cold_parser_cache",
        "benchmarks/test_bench_fresh_process.py::test_bench_fresh_process_first_parse_warm_parser_cache",
        "benchmarks/test_bench_fresh_process.py::test_bench_cli_fresh_process_version",
        "benchmarks/test_bench_workflow.py::test_bench_project_repeated_instances",
        "benchmarks/test_bench_workflow.py::test_bench_project_alias_chain",
        "benchmarks/test_bench_workflow.py::test_bench_project_serial_all_hit_load",
        "benchmarks/test_bench_workflow.py::test_bench_project_worker_all_hit_load",
        "benchmarks/test_bench_workflow.py::test_bench_project_serial_mixed_load",
        "benchmarks/test_bench_workflow.py::test_bench_project_worker_mixed_load",
        "benchmarks/test_bench_workflow.py::test_bench_project_full_validation_load",
        "benchmarks/test_bench_workflow.py::test_bench_parse_large_graphics_companion",
        "benchmarks/test_bench_workflow.py::test_bench_parse_large_distribution_companion",
        "benchmarks/test_bench_workflow.py::test_bench_project_load_large_companions",
    }
    assert expected_timings <= set(timings)
    for name in sorted(timings):
        entry = json_object_field(timings, name)
        assert _assert_number_field(entry, "value", path=f"timings.{name}") > 0
        assert json_string_field(entry, "unit", path=f"timings.{name}") == "seconds"
        budget = json_object_field(entry, "budget", path=f"timings.{name}")
        assert _assert_number_field(budget, "ratio", path=f"timings.{name}.budget") > 1.0
        assert _assert_number_field(budget, "floor", path=f"timings.{name}.budget") > 0.0
        assert json_bool_field(budget, "advisory", path=f"timings.{name}.budget") is True

    metrics = json_object_field(baseline, "metrics")
    assert metrics
    expected_metrics = {
        "ast.memory.retained_bytes",
        "ast.graph.objects",
        "ast.graph.bytes",
        "ast.walk.events",
        "ast_cache.entry_bytes",
        "ast_cache.payload_bytes",
        "json_output.public_output_bytes",
        "json_output.public_peak_bytes",
        "json_output.cli_output_bytes",
        "json_output.cli_peak_bytes",
        "fresh_process.scanner_state_entries",
        "fresh_process.scanner_configurations",
        "fresh_process.scanners_compiled",
        "cli.import.module_count",
        "cli.import.project_module_count",
        "cli.import.command_module_count",
        "cli.version.module_count",
        "cli.version.project_module_count",
        "cli.version.command_module_count",
    }
    assert expected_metrics <= set(metrics)
    expected_ratio_by_unit = {"imports": 1.0, "scanners": 1.0, "objects": 1.05, "bytes": 1.15}
    for name in sorted(metrics):
        entry = json_object_field(metrics, name)
        value = json_field(entry, "value", path=f"metrics.{name}")
        assert isinstance(value, int) and not isinstance(value, bool) and value >= 0
        unit = json_string_field(entry, "unit", path=f"metrics.{name}")
        budget = json_object_field(entry, "budget", path=f"metrics.{name}")
        assert _assert_number_field(budget, "ratio", path=f"metrics.{name}.budget") == expected_ratio_by_unit[unit]
        assert _assert_number_field(budget, "floor", path=f"metrics.{name}.budget") == 0.0
        assert json_bool_field(budget, "advisory", path=f"metrics.{name}.budget") is False
