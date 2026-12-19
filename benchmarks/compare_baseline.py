"""Compare pytest-benchmark JSON and deterministic metrics against a baseline.

Timing budgets are advisory: a timing entry over budget is reported as
``advisory-warn`` and the command exits zero by default. Deterministic metrics
use tighter budgets and over-budget values are reported as ``regressed``. Pass
``--fail-on-regression`` to make either status fail a local run, or to fail
when the recorded environment does not match the baseline. Pull requests never
make timing a hard gate.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import os
import platform
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeGuard

from sattline_parser.__version__ import __version__
from sattline_parser.grammar.resolved import grammar_fingerprint

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]
type Status = Literal["ok", "advisory-warn", "regressed", "missing", "new", "environment-mismatch"]
type Kind = Literal["timing", "metric"]

SCHEMA_VERSION = 1

#: Timing budgets are deliberately generous: 3x the median plus a 1 ms floor.
DEFAULT_TIMING_RATIO = 3.0
DEFAULT_TIMING_FLOOR = 0.001

#: Deterministic budgets are tighter and independent of wall-clock noise.
DEFAULT_METRIC_RATIO = 1.15
DEFAULT_METRIC_FLOOR = 0.0
IMPORT_METRIC_RATIO = 1.0
OBJECT_METRIC_RATIO = 1.05
SCANNER_METRIC_RATIO = 1.0


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _validate_json(value: object, *, path: str = "value") -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path}: expected a finite number")
        return value
    if _is_object_list(value):
        return [_validate_json(item, path=f"{path}[{index}]") for index, item in enumerate(value)]
    if _is_object_dict(value):
        result: JsonObject = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path}: expected a string object key")
            result[key] = _validate_json(item, path=f"{path}.{key}")
        return result
    raise ValueError(f"{path}: expected a JSON value, got {type(value).__name__}")


def _require_object(value: object, *, path: str) -> JsonObject:
    validated = _validate_json(value, path=path)
    if isinstance(validated, dict):
        return validated
    raise ValueError(f"{path}: expected an object")


def _require_number(value: object, *, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{path}: expected a number")
    if not math.isfinite(float(value)):
        raise ValueError(f"{path}: expected a finite number")
    return float(value)


def _require_int(value: object, *, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{path}: expected an integer")
    return value


def _require_string(value: object, *, path: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{path}: expected a string")
    return value


def loads_json_object(text: str, *, path: str = "JSON document") -> JsonObject:
    """Parse and validate one JSON object from *text*."""
    decoded = _validate_json(json.loads(text), path=path)
    if isinstance(decoded, dict):
        return decoded
    raise ValueError(f"{path}: expected a JSON object")


def load_json_file(path: Path) -> JsonObject:
    """Load and validate one JSON object from *path*."""
    return loads_json_object(path.read_text(encoding="utf-8"), path=str(path))


def _distribution_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def collect_environment() -> JsonObject:
    """Machine, interpreter, parser, dependency, and plugin metadata."""
    return {
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "node": platform.node(),
        },
        "hardware": {
            "cpu_count": os.cpu_count(),
        },
        "python": {
            "implementation": platform.python_implementation(),
            "version": platform.python_version(),
            "compiler": platform.python_compiler(),
            "build": list(platform.python_build()),
        },
        "packages": {
            "sattline-parser": __version__,
            "lark": _distribution_version("lark"),
            "regex": _distribution_version("regex"),
        },
        "parser": {
            "grammar_fingerprint": grammar_fingerprint(),
            "lexer_plugin": "sattline_parser.grammar.sattline_lexer.SattLineLexer",
        },
        "plugins": {
            "pytest": _distribution_version("pytest"),
            "pytest-benchmark": _distribution_version("pytest-benchmark"),
            "pytest-cov": _distribution_version("pytest-cov"),
            "pytest-xdist": _distribution_version("pytest-xdist"),
            "pytest-timeout": _distribution_version("pytest-timeout"),
            "contextual_lexer": "sattline_parser.grammar.sattline_lexer.SattLineLexer",
        },
    }


_ENVIRONMENT_COMPARE_KEYS: tuple[tuple[str, str], ...] = (
    ("platform", "system"),
    ("platform", "release"),
    ("platform", "machine"),
    ("hardware", "cpu_count"),
    ("python", "implementation"),
    ("python", "version"),
    ("packages", "sattline-parser"),
    ("packages", "lark"),
    ("packages", "regex"),
    ("parser", "grammar_fingerprint"),
    ("parser", "lexer_plugin"),
    ("plugins", "pytest-benchmark"),
)


def _environment_field(environment: Mapping[str, object], group: str, key: str) -> object:
    section = environment.get(group)
    if _is_object_mapping(section):
        return section.get(key)
    return None


def environment_mismatches(expected: Mapping[str, object], actual: Mapping[str, object]) -> tuple[str, ...]:
    """Names of critical environment fields that differ between two environments."""
    differences: list[str] = []
    for group, key in _ENVIRONMENT_COMPARE_KEYS:
        left = _environment_field(expected, group, key)
        right = _environment_field(actual, group, key)
        if left != right:
            differences.append(f"{group}.{key}: {left!r} != {right!r}")
    return tuple(differences)


def environments_match(expected: Mapping[str, object], actual: Mapping[str, object]) -> bool:
    return not environment_mismatches(expected, actual)


def _baseline_environment(baseline: Mapping[str, object]) -> JsonObject:
    environment = baseline.get("environment")
    return _require_object(environment, path="baseline.environment")


def environment_from_benchmark_report(report: Mapping[str, object]) -> JsonObject:
    """Current environment recorded by the benchmark conftest hook."""
    machine_info_value = report.get("machine_info")
    machine_info = _require_object(machine_info_value, path="benchmark.machine_info")
    embedded = machine_info.get("sattline_environment")
    if embedded is not None:
        return _require_object(embedded, path="benchmark.machine_info.sattline_environment")
    # Older reports have only pytest-benchmark's built-in fields. Fill in the
    # package and plugin metadata from the interpreter running the comparison.
    environment = collect_environment()
    platform_section = _require_object(environment.get("platform"), path="environment.platform")
    python_section = _require_object(environment.get("python"), path="environment.python")
    for source_key, section, target_key in (
        ("system", platform_section, "system"),
        ("release", platform_section, "release"),
        ("machine", platform_section, "machine"),
        ("processor", platform_section, "processor"),
        ("node", platform_section, "node"),
        ("python_implementation", python_section, "implementation"),
        ("python_version", python_section, "version"),
    ):
        value = machine_info.get(source_key)
        if isinstance(value, str):
            section[target_key] = value
    return environment


def _environment_from_metrics_report(report: Mapping[str, object]) -> JsonObject:
    environment_value = report.get("environment")
    if environment_value is None:
        return collect_environment()
    return _require_object(environment_value, path="metrics.environment")


@dataclass(frozen=True, slots=True)
class Budget:
    """One advisory or deterministic ratio-plus-floor budget."""

    ratio: float
    floor: float
    advisory: bool

    def allowed(self, baseline: float) -> float:
        return max(baseline * self.ratio, baseline + self.floor)

    def label(self) -> str:
        mode = "advisory" if self.advisory else "deterministic"
        return f"{self.ratio:g}x+{self.floor:g} ({mode})"

    def to_json(self) -> JsonObject:
        return {"ratio": self.ratio, "floor": self.floor, "advisory": self.advisory}

    @classmethod
    def from_json(cls, value: object, *, path: str) -> Budget:
        data = _require_object(value, path=path)
        ratio = _require_number(data.get("ratio"), path=f"{path}.ratio")
        floor = _require_number(data.get("floor"), path=f"{path}.floor")
        advisory_value = data.get("advisory")
        if not isinstance(advisory_value, bool):
            raise ValueError(f"{path}.advisory: expected a boolean")
        if ratio <= 0 or floor < 0:
            raise ValueError(f"{path}: ratio must be positive and floor non-negative")
        return cls(ratio=ratio, floor=floor, advisory=advisory_value)


def default_timing_budget() -> Budget:
    return Budget(ratio=DEFAULT_TIMING_RATIO, floor=DEFAULT_TIMING_FLOOR, advisory=True)


def default_metric_budget(unit: str) -> Budget:
    if unit in {"imports", "scanners"}:
        ratio = IMPORT_METRIC_RATIO if unit == "imports" else SCANNER_METRIC_RATIO
        return Budget(ratio=ratio, floor=DEFAULT_METRIC_FLOOR, advisory=False)
    if unit == "objects":
        return Budget(ratio=OBJECT_METRIC_RATIO, floor=DEFAULT_METRIC_FLOOR, advisory=False)
    return Budget(ratio=DEFAULT_METRIC_RATIO, floor=DEFAULT_METRIC_FLOOR, advisory=False)


@dataclass(frozen=True, slots=True)
class ComparisonRow:
    """One benchmark or metric comparison row."""

    name: str
    kind: Kind
    unit: str
    baseline: float | int | None
    current: float | int | None
    delta: float | int | None
    ratio: float | None
    budget: Budget | None
    status: Status


def _baseline_timings(baseline: Mapping[str, object]) -> dict[str, tuple[float, str, Budget]]:
    raw = _require_object(baseline.get("timings", {}), path="baseline.timings")
    result: dict[str, tuple[float, str, Budget]] = {}
    for name, entry_value in raw.items():
        entry = _require_object(entry_value, path=f"baseline.timings.{name}")
        value = _require_number(entry.get("value"), path=f"baseline.timings.{name}.value")
        unit = _require_string(entry.get("unit", "seconds"), path=f"baseline.timings.{name}.unit")
        budget_value = entry.get("budget")
        budget = (
            default_timing_budget()
            if budget_value is None
            else Budget.from_json(budget_value, path=f"baseline.timings.{name}.budget")
        )
        result[name] = (value, unit, budget)
    return result


def _baseline_metrics(baseline: Mapping[str, object]) -> dict[str, tuple[int, str, Budget]]:
    raw = _require_object(baseline.get("metrics", {}), path="baseline.metrics")
    result: dict[str, tuple[int, str, Budget]] = {}
    for name, entry_value in raw.items():
        entry = _require_object(entry_value, path=f"baseline.metrics.{name}")
        value = _require_int(entry.get("value"), path=f"baseline.metrics.{name}.value")
        unit = _require_string(entry.get("unit"), path=f"baseline.metrics.{name}.unit")
        budget_value = entry.get("budget")
        budget = (
            default_metric_budget(unit)
            if budget_value is None
            else Budget.from_json(budget_value, path=f"baseline.metrics.{name}.budget")
        )
        result[name] = (value, unit, budget)
    return result


def _current_timings(report: Mapping[str, object], *, stat: str) -> dict[str, float]:
    raw_value = report.get("benchmarks")
    if not _is_object_list(raw_value):
        raise ValueError("benchmark.benchmarks: expected an array")
    result: dict[str, float] = {}
    for index, entry_value in enumerate(raw_value):
        path = f"benchmark.benchmarks[{index}]"
        entry = _require_object(entry_value, path=path)
        fullname = _require_string(entry.get("fullname"), path=f"{path}.fullname")
        stats = _require_object(entry.get("stats"), path=f"{path}.stats")
        value = _require_number(stats.get(stat), path=f"{path}.stats.{stat}")
        result[fullname] = value
    return result


def _current_metrics(report: Mapping[str, object]) -> dict[str, tuple[int, str]]:
    raw = _require_object(report.get("metrics"), path="metrics.metrics")
    result: dict[str, tuple[int, str]] = {}
    for name, entry_value in raw.items():
        entry = _require_object(entry_value, path=f"metrics.metrics.{name}")
        value = _require_int(entry.get("value"), path=f"metrics.metrics.{name}.value")
        unit = _require_string(entry.get("unit"), path=f"metrics.metrics.{name}.unit")
        result[name] = (value, unit)
    return result


def _ratio(current: float | int, baseline: float | int) -> float | None:
    if baseline == 0:
        return None if current != 0 else 1.0
    return float(current) / float(baseline)


def _shared_status(
    *,
    current: float | int,
    baseline: float | int,
    budget: Budget,
    environment_matches: bool,
) -> Status:
    if not environment_matches:
        return "environment-mismatch"
    if current > budget.allowed(float(baseline)):
        return "advisory-warn" if budget.advisory else "regressed"
    return "ok"


def compare_documents(
    baseline: Mapping[str, object],
    benchmark_report: Mapping[str, object],
    metrics_report: Mapping[str, object] | None = None,
    *,
    stat: str = "median",
) -> list[ComparisonRow]:
    """Compare current benchmark and metric reports against *baseline*."""
    baseline_environment = _baseline_environment(baseline)
    benchmark_environment = environment_from_benchmark_report(benchmark_report)
    timing_environment_matches = environments_match(baseline_environment, benchmark_environment)
    baseline_timings = _baseline_timings(baseline)
    current_timings = _current_timings(benchmark_report, stat=stat)

    rows: list[ComparisonRow] = []
    for name in sorted(set(baseline_timings) | set(current_timings)):
        baseline_entry = baseline_timings.get(name)
        current_value = current_timings.get(name)
        if baseline_entry is None and current_value is not None:
            rows.append(
                ComparisonRow(
                    name=name,
                    kind="timing",
                    unit="seconds",
                    baseline=None,
                    current=current_value,
                    delta=None,
                    ratio=None,
                    budget=None,
                    status="new",
                )
            )
            continue
        if baseline_entry is not None and current_value is None:
            baseline_value, unit, budget = baseline_entry
            rows.append(
                ComparisonRow(
                    name=name,
                    kind="timing",
                    unit=unit,
                    baseline=baseline_value,
                    current=None,
                    delta=None,
                    ratio=None,
                    budget=budget,
                    status="missing",
                )
            )
            continue
        if baseline_entry is None or current_value is None:
            continue
        baseline_value, unit, budget = baseline_entry
        rows.append(
            ComparisonRow(
                name=name,
                kind="timing",
                unit=unit,
                baseline=baseline_value,
                current=current_value,
                delta=current_value - baseline_value,
                ratio=_ratio(current_value, baseline_value),
                budget=budget,
                status=_shared_status(
                    current=current_value,
                    baseline=baseline_value,
                    budget=budget,
                    environment_matches=timing_environment_matches,
                ),
            )
        )

    baseline_metrics = _baseline_metrics(baseline)
    if metrics_report is None:
        current_metrics: dict[str, tuple[int, str]] = {}
        metric_environment_matches = True
    else:
        current_metrics = _current_metrics(metrics_report)
        metric_environment_matches = environments_match(
            baseline_environment,
            _environment_from_metrics_report(metrics_report),
        )
    for name in sorted(set(baseline_metrics) | set(current_metrics)):
        baseline_entry = baseline_metrics.get(name)
        current_entry = current_metrics.get(name)
        if baseline_entry is None and current_entry is not None:
            current_value, unit = current_entry
            rows.append(
                ComparisonRow(
                    name=name,
                    kind="metric",
                    unit=unit,
                    baseline=None,
                    current=current_value,
                    delta=None,
                    ratio=None,
                    budget=None,
                    status="new",
                )
            )
            continue
        if baseline_entry is not None and current_entry is None:
            baseline_value, unit, budget = baseline_entry
            rows.append(
                ComparisonRow(
                    name=name,
                    kind="metric",
                    unit=unit,
                    baseline=baseline_value,
                    current=None,
                    delta=None,
                    ratio=None,
                    budget=budget,
                    status="missing",
                )
            )
            continue
        if baseline_entry is None or current_entry is None:
            continue
        baseline_value, unit, budget = baseline_entry
        current_value, current_unit = current_entry
        if current_unit != unit:
            raise ValueError(f"metrics.{name}: unit changed from {unit!r} to {current_unit!r}")
        rows.append(
            ComparisonRow(
                name=name,
                kind="metric",
                unit=unit,
                baseline=baseline_value,
                current=current_value,
                delta=current_value - baseline_value,
                ratio=_ratio(current_value, baseline_value),
                budget=budget,
                status=_shared_status(
                    current=current_value,
                    baseline=baseline_value,
                    budget=budget,
                    environment_matches=metric_environment_matches,
                ),
            )
        )
    return rows


def _format_value(value: float | int | None) -> str:
    if value is None:
        return "-"
    if isinstance(value, int):
        return str(value)
    return f"{value:.6g}"


def format_report(rows: Sequence[ComparisonRow], *, environment_note: str | None = None) -> str:
    """Render a fixed-width report with baseline, current, delta, ratio, budget, status."""
    name_width = max([len("name"), *(len(row.name) for row in rows)], default=4)
    lines = [
        f"{'status':<20} {'kind':<7} {'name':<{name_width}} {'baseline':>12} {'current':>12} "
        f"{'delta':>12} {'ratio':>8} {'unit':<9} budget"
    ]
    if environment_note:
        lines.append(environment_note)
    for row in rows:
        ratio_text = "-" if row.ratio is None else f"{row.ratio:.2f}x"
        budget_text = "-" if row.budget is None else row.budget.label()
        lines.append(
            f"{row.status:<20} {row.kind:<7} {row.name:<{name_width}} "
            f"{_format_value(row.baseline):>12} {_format_value(row.current):>12} "
            f"{_format_value(row.delta):>12} {ratio_text:>8} {row.unit:<9} {budget_text}"
        )
    return "\n".join(lines)


def rows_to_json(rows: Sequence[ComparisonRow]) -> JsonObject:
    encoded_rows: list[JsonValue] = []
    for row in rows:
        encoded_rows.append(
            {
                "name": row.name,
                "kind": row.kind,
                "unit": row.unit,
                "baseline": row.baseline,
                "current": row.current,
                "delta": row.delta,
                "ratio": row.ratio,
                "budget": None if row.budget is None else row.budget.to_json(),
                "status": row.status,
            }
        )
    return {"schema_version": SCHEMA_VERSION, "rows": encoded_rows}


def build_baseline(
    benchmark_report: Mapping[str, object],
    metrics_report: Mapping[str, object] | None = None,
    *,
    stat: str = "median",
) -> JsonObject:
    """Build a committed baseline document from current measurements."""
    environment = environment_from_benchmark_report(benchmark_report)
    timing_budget = default_timing_budget().to_json()
    timings: JsonObject = {}
    for name, value in sorted(_current_timings(benchmark_report, stat=stat).items()):
        timings[name] = {"value": value, "unit": "seconds", "budget": timing_budget}
    metrics: JsonObject = {}
    if metrics_report is not None:
        for name, (value, unit) in sorted(_current_metrics(metrics_report).items()):
            metrics[name] = {
                "value": value,
                "unit": unit,
                "budget": default_metric_budget(unit).to_json(),
            }
    return {
        "schema_version": SCHEMA_VERSION,
        "environment": environment,
        "timings": timings,
        "metrics": metrics,
    }


def _write_json(path: Path, document: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(_validate_json(document, path=str(path)), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline",
        type=Path,
        default=Path(__file__).with_name("baseline.json"),
        help="baseline JSON file (default: benchmarks/baseline.json)",
    )
    parser.add_argument(
        "--benchmark-json",
        type=Path,
        default=Path("benchmark.json"),
        help="pytest-benchmark JSON output (default: ./benchmark.json)",
    )
    parser.add_argument("--metrics-json", type=Path, default=None, help="optional deterministic metrics JSON")
    parser.add_argument(
        "--stat",
        choices=("median", "mean", "min"),
        default="median",
        help="pytest-benchmark summary statistic to compare (default: median)",
    )
    parser.add_argument("--json", action="store_true", help="emit the comparison as JSON rows")
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help=(
            "exit 1 when any deterministic budget regresses, any timing budget is exceeded, "
            "or the environment does not match"
        ),
    )
    parser.add_argument(
        "--write-baseline",
        type=Path,
        default=None,
        metavar="PATH",
        help="write a fresh baseline from the current reports and exit",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        benchmark_report = load_json_file(args.benchmark_json)
        metrics_report = load_json_file(args.metrics_json) if args.metrics_json is not None else None
        if args.write_baseline is not None:
            baseline = build_baseline(benchmark_report, metrics_report, stat=args.stat)
            _write_json(args.write_baseline, baseline)
            print(f"wrote baseline: {args.write_baseline}")
            return 0
        baseline = load_json_file(args.baseline)
        rows = compare_documents(baseline, benchmark_report, metrics_report, stat=args.stat)
    except (OSError, ValueError, KeyError) as exc:
        print(f"benchmark baseline error: {exc}", file=sys.stderr)
        return 2

    baseline_environment = _baseline_environment(baseline)
    current_environment = environment_from_benchmark_report(benchmark_report)
    differences = [
        f"benchmark.{difference}" for difference in environment_mismatches(baseline_environment, current_environment)
    ]
    if metrics_report is not None:
        differences.extend(
            f"metrics.{difference}"
            for difference in environment_mismatches(
                baseline_environment,
                _environment_from_metrics_report(metrics_report),
            )
        )
    environment_note = (
        "environment: match" if not differences else "environment: mismatch (" + "; ".join(differences) + ")"
    )
    if args.json:
        print(json.dumps(_validate_json(rows_to_json(rows)), indent=2, sort_keys=True))
    else:
        print(format_report(rows, environment_note=environment_note))
    if args.fail_on_regression and any(
        row.status in {"regressed", "advisory-warn", "environment-mismatch"} for row in rows
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
