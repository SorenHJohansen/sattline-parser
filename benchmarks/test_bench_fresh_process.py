"""Fresh-process probes for scanner compilation, first parse, and CLI startup."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from benchmarks._support import (
    FRESH_PROBE_SOURCE,
    Benchmark,
    MetricRecorder,
    run_module_probe,
    run_python_probe,
)
from benchmarks.compare_baseline import JsonObject, loads_json_object

_PARSER_PROBE_SCRIPT = (
    "import json, time\n"
    "from sattline_parser.source_io import build_lark_parser, parse_source_text\n"
    f"source = {FRESH_PROBE_SOURCE!r}\n"
    "start = time.perf_counter()\n"
    "parser = build_lark_parser()\n"
    "picture = parse_source_text(source, parser=parser, log_failures=False)\n"
    "elapsed = time.perf_counter() - start\n"
    "print(json.dumps({'seconds': elapsed, 'program': picture.program_name, 'length': len(source)}))\n"
)

_SCANNER_PROBE_SCRIPT = (
    "import json\n"
    "from sattline_parser.source_io import build_lark_parser, parse_source_text\n"
    f"source = {FRESH_PROBE_SOURCE!r}\n"
    "parser = build_lark_parser()\n"
    "def stats():\n"
    "    lexer = parser.parser.lexer\n"
    "    basics = list(lexer.lexers.values()) + [lexer.root_lexer, lexer._comment_lexer]\n"
    "    unique = {}\n"
    "    for basic in basics:\n"
    "        unique[id(basic)] = basic\n"
    "    values = list(unique.values())\n"
    "    return {\n"
    "        'state_entries': len(lexer.lexers),\n"
    "        'configurations': len(values),\n"
    "        'compiled': sum(1 for basic in values if basic._scanner is not None),\n"
    "    }\n"
    "before = stats()\n"
    "parse_source_text(source, parser=parser, log_failures=False)\n"
    "after = stats()\n"
    "print(json.dumps({'before': before, 'after': after}))\n"
)

_CLI_IMPORT_PROBE_SCRIPT = (
    "import contextlib, io, json, sys\n"
    "import sattline_parser.cli as cli\n"
    "import_modules = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
    "buffer = io.StringIO()\n"
    "with contextlib.redirect_stdout(buffer):\n"
    "    status = cli.main(['version'])\n"
    "version_modules = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
    "print(json.dumps({\n"
    "    'status': status,\n"
    "    'import_total': len(import_modules),\n"
    "    'import_project': sum(1 for name in import_modules if name.startswith('sattline_parser.project')),\n"
    "    'import_commands': sum(1 for name in import_modules if name.startswith('sattline_parser.cli.cmds')),\n"
    "    'version_total': len(version_modules),\n"
    "    'version_project': sum(1 for name in version_modules if name.startswith('sattline_parser.project')),\n"
    "    'version_commands': sum(1 for name in version_modules if name.startswith('sattline_parser.cli.cmds')),\n"
    "    'version_output': 'sattline ' in buffer.getvalue(),\n"
    "}))\n"
)


def _object_field(document: JsonObject, key: str) -> JsonObject:
    value = document.get(key)
    if not isinstance(value, dict):
        raise RuntimeError(f"probe field {key!r} is not an object")
    return value


def _int_field(document: JsonObject, key: str) -> int:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError(f"probe field {key!r} is not an integer")
    return value


def _cold_probe_dir(probe_root: Path) -> Path:
    return Path(tempfile.mkdtemp(dir=probe_root, prefix="cold-parser-"))


def _run_parser_probe(tmp_dir: Path) -> JsonObject:
    stdout = run_python_probe(_PARSER_PROBE_SCRIPT, tmp_dir=tmp_dir)
    document = loads_json_object(stdout.strip(), path="parser probe")
    if document.get("program") != "FreshProbe":
        raise RuntimeError("fresh parser probe returned the wrong program")
    return document


def _run_cold_parser_probe(probe_root: Path) -> JsonObject:
    return _run_parser_probe(_cold_probe_dir(probe_root))


def _run_warm_parser_probe(warm_dir: Path) -> JsonObject:
    return _run_parser_probe(warm_dir)


@pytest.fixture(scope="session")
def probe_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("fresh-probes")
    os.chmod(root, 0o700)
    return root


@pytest.fixture(scope="session")
def warm_parser_dir(probe_root: Path) -> Path:
    directory = Path(tempfile.mkdtemp(dir=probe_root, prefix="warm-parser-"))
    document = _run_parser_probe(directory)
    assert document.get("length") == len(FRESH_PROBE_SOURCE)
    return directory


def test_bench_fresh_process_first_parse_cold_parser_cache(benchmark: Benchmark, probe_root: Path) -> None:
    result = benchmark.pedantic(lambda: _run_cold_parser_probe(probe_root), rounds=3, warmup_rounds=1)
    assert _int_field(result, "length") == len(FRESH_PROBE_SOURCE)


def test_bench_fresh_process_first_parse_warm_parser_cache(benchmark: Benchmark, warm_parser_dir: Path) -> None:
    result = benchmark.pedantic(lambda: _run_warm_parser_probe(warm_parser_dir), rounds=3, warmup_rounds=1)
    assert _int_field(result, "length") == len(FRESH_PROBE_SOURCE)


def test_metrics_fresh_process_scanner_counts(benchmark_metrics: MetricRecorder, probe_root: Path) -> None:
    directory = _cold_probe_dir(probe_root)
    document = loads_json_object(
        run_python_probe(_SCANNER_PROBE_SCRIPT, tmp_dir=directory).strip(),
        path="scanner probe",
    )
    before = _object_field(document, "before")
    after = _object_field(document, "after")
    state_entries = _int_field(after, "state_entries")
    configurations = _int_field(after, "configurations")
    compiled = _int_field(after, "compiled")
    assert _int_field(before, "compiled") == 0
    assert 0 < compiled <= configurations <= state_entries
    benchmark_metrics.record(
        "fresh_process.scanner_state_entries",
        state_entries,
        unit="scanners",
        description="contextual lexer state entries after parser construction",
    )
    benchmark_metrics.record(
        "fresh_process.scanner_configurations",
        configurations,
        unit="scanners",
        description="unique BasicLexer scanner configurations in the fresh parser",
    )
    benchmark_metrics.record(
        "fresh_process.scanners_compiled",
        compiled,
        unit="scanners",
        description="scanner configurations compiled by the first parse",
    )


def test_bench_cli_fresh_process_version(benchmark: Benchmark, probe_root: Path) -> None:
    def run_version() -> int:
        completed = run_module_probe(["version"], tmp_dir=Path(tempfile.mkdtemp(dir=probe_root, prefix="cli-")))
        if completed.returncode != 0:
            raise RuntimeError(f"CLI version failed ({completed.returncode}): {completed.stderr}")
        if not completed.stdout.startswith("sattline "):
            raise RuntimeError(f"unexpected CLI version output: {completed.stdout!r}")
        return completed.returncode

    assert benchmark.pedantic(run_version, rounds=3, warmup_rounds=1) == 0


def test_metrics_cli_import_set(benchmark_metrics: MetricRecorder, probe_root: Path) -> None:
    directory = Path(tempfile.mkdtemp(dir=probe_root, prefix="cli-import-"))
    document = loads_json_object(
        run_python_probe(_CLI_IMPORT_PROBE_SCRIPT, tmp_dir=directory).strip(),
        path="CLI import probe",
    )
    if _int_field(document, "status") != 0 or document.get("version_output") is not True:
        raise RuntimeError("CLI version dispatch failed in the import probe")
    benchmark_metrics.record(
        "cli.import.module_count",
        _int_field(document, "import_total"),
        unit="imports",
        description="sattline_parser modules loaded by importing sattline_parser.cli",
    )
    benchmark_metrics.record(
        "cli.import.project_module_count",
        _int_field(document, "import_project"),
        unit="imports",
        description="project modules loaded by importing sattline_parser.cli",
    )
    benchmark_metrics.record(
        "cli.import.command_module_count",
        _int_field(document, "import_commands"),
        unit="imports",
        description="CLI command modules loaded by importing sattline_parser.cli",
    )
    benchmark_metrics.record(
        "cli.version.module_count",
        _int_field(document, "version_total"),
        unit="imports",
        description="sattline_parser modules loaded after dispatching the version command",
    )
    benchmark_metrics.record(
        "cli.version.project_module_count",
        _int_field(document, "version_project"),
        unit="imports",
        description="project modules loaded after dispatching the version command",
    )
    benchmark_metrics.record(
        "cli.version.command_module_count",
        _int_field(document, "version_commands"),
        unit="imports",
        description="CLI command modules loaded after dispatching the version command",
    )
