"""``sattline query --queries-file`` batch mode over one loaded project."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, load_json_object, require_json_list, require_json_object
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import query as query_cmd
from sattline_parser.project import LoadValidation, SattLineProject

from ..project.test_facts import _MAIN_SOURCE, _OTHER_SOURCE
from ._cli_support import PARSE_ERROR_SOURCE, write_source


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Other.s", _OTHER_SOURCE)
    return root


def _write_queries(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "queries.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _batch_args(root: Path, queries: Path, *extra: str) -> list[str]:
    return [
        "query",
        "--project-root",
        str(root),
        "--queries-file",
        str(queries),
        "--no-cache",
        "--workers",
        "1",
        *extra,
    ]


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def _results(payload: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in require_json_list(payload["results"])]


def test_batch_jsonl_and_json_emit_deterministic_per_query_schemas(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    queries = _write_queries(
        tmp_path,
        [
            "",
            json.dumps({"what": "definitions", "target": "Main", "limit": 1}),
            json.dumps({"what": "mappings", "target": "Main", "module": "Reader", "limit": 1}),
            json.dumps({"what": "references", "target": "Main", "name": "NoSuchName"}),
            json.dumps({"what": "calls", "target": "Other", "limit": 1}),
            "   ",
        ],
    )

    assert main([*_batch_args(root, queries, "--jsonl")]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 4
    jsonl_results = [json.loads(line) for line in lines]
    assert [result["what"] for result in jsonl_results] == [
        "definitions",
        "mappings",
        "references",
        "calls",
    ]
    for result in jsonl_results:
        assert result["schema"] == "sattline.v1.query"
        assert result["mode"] == "draft"
        assert result["ok"] is True
        assert result["counts"] == {"error": 0}
        assert result["findings"] == []
    assert len(jsonl_results[0]["rows"]) == 1
    mapping_rows = jsonl_results[1]["rows"]
    assert len(mapping_rows) == 1
    assert mapping_rows[0]["kind"] == "mapping"
    assert mapping_rows[0]["moduletype_name"] == "Reader"
    assert jsonl_results[2]["rows"] == []
    assert len(jsonl_results[3]["rows"]) == 1

    assert main([*_batch_args(root, queries, "--json")]) == ExitCode.OK
    payload = load_json_object(capsys.readouterr().out)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["mode"] == "draft"
    assert payload["batch"] is True
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    assert payload["count"] == 4
    results = _results(payload)
    assert results == jsonl_results

    assert main([*_batch_args(root, queries, "--json")]) == ExitCode.OK
    assert load_json_object(capsys.readouterr().out) == payload

    assert main([*_batch_args(root, queries)]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "definition" in out
    assert "mapping Data" in out

    assert main([*_batch_args(root, queries, "--jsonl")]) == ExitCode.OK
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == jsonl_results


def test_batch_reports_per_query_errors_and_continues(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    queries = _write_queries(
        tmp_path,
        [
            json.dumps({"what": "mappings", "target": "Main", "module": "Missing"}),
            json.dumps({"what": "references", "target": "Main", "name": "NoSuchName"}),
        ],
    )
    assert main([*_batch_args(root, queries, "--json")]) == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["counts"] == {"error": 1}
    assert payload["count"] == 2
    findings = [_obj(item) for item in require_json_list(payload["findings"])]
    assert len(findings) == 1
    assert findings[0]["rule"] == "PROJECT_QUERY_ERROR"
    results = _results(payload)
    assert results[0]["ok"] is False
    assert results[0]["rows"] == []
    assert results[1]["ok"] is True
    assert results[1]["rows"] == []

    assert main([*_batch_args(root, queries, "--jsonl")]) == ExitCode.FINDINGS
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(lines) == 2
    assert lines[0]["ok"] is False
    assert lines[0]["findings"][0]["rule"] == "PROJECT_QUERY_ERROR"
    assert lines[1]["ok"] is True

    assert main([*_batch_args(root, queries)]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "not in the loaded graph" in out


def test_batch_loads_the_project_once_for_many_queries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    queries = _write_queries(
        tmp_path,
        [json.dumps({"what": "definitions", "target": "Main", "limit": 1}) for _ in range(6)],
    )
    real_load = query_cmd.load_project
    loads: list[SattLineProject] = []

    def counting_load(
        args: argparse.Namespace,
        *,
        validate: LoadValidation | None = None,
        load_graphics: bool = True,
        load_distribution: bool = True,
    ) -> SattLineProject:
        project = real_load(
            args,
            validate=validate,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
        )
        loads.append(project)
        return project

    monkeypatch.setattr(query_cmd, "load_project", counting_load)
    assert main([*_batch_args(root, queries, "--jsonl")]) == ExitCode.OK
    assert len(capsys.readouterr().out.splitlines()) == 6
    assert len(loads) == 1


def test_batch_usage_errors_validate_file_and_cli_combinations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    queries = _write_queries(tmp_path, [json.dumps({"what": "definitions"})])

    assert main([*_batch_args(root, queries, "--project-what", "definitions")]) == ExitCode.USAGE
    assert "--queries-file cannot be combined with --project-what" in capsys.readouterr().err

    for flag, value in (
        ("--project-target", "Main"),
        ("--name", "Main"),
        ("--module", "Main"),
        ("--limit", "1"),
    ):
        assert main([*_batch_args(root, queries, flag, value)]) == ExitCode.USAGE
        assert "carries per-query selectors" in capsys.readouterr().err

    missing = tmp_path / "missing.jsonl"
    assert main([*_batch_args(root, missing)]) == ExitCode.USAGE
    assert "cannot read queries file" in capsys.readouterr().err

    bad_utf8 = tmp_path / "bad-utf8.jsonl"
    bad_utf8.write_bytes(b"\xff\xfe")
    assert main([*_batch_args(root, bad_utf8)]) == ExitCode.USAGE
    assert "cannot read queries file" in capsys.readouterr().err

    malformed = _write_queries(tmp_path, ["{not-json"])
    assert main([*_batch_args(root, malformed)]) == ExitCode.USAGE
    assert "line 1: invalid JSON" in capsys.readouterr().err

    unknown_key = _write_queries(
        tmp_path,
        [json.dumps({"what": "definitions", "bogus": 1})],
    )
    called = False

    def fail_load(
        _args: argparse.Namespace,
        *,
        validate: LoadValidation | None = None,
        load_graphics: bool = True,
        load_distribution: bool = True,
    ) -> SattLineProject:
        del validate, load_graphics, load_distribution
        nonlocal called
        called = True
        raise AssertionError("request validation must happen before loading")

    monkeypatch.setattr(query_cmd, "load_project", fail_load)
    assert main([*_batch_args(root, unknown_key)]) == ExitCode.USAGE
    assert "unknown query field" in capsys.readouterr().err
    assert called is False


def test_batch_load_failure_emits_batch_document(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "BrokenLib"
    root.mkdir()
    write_source(root, "Broken.s", PARSE_ERROR_SOURCE)
    queries = _write_queries(tmp_path, [json.dumps({"what": "definitions"})])

    assert main([*_batch_args(root, queries, "--json")]) == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["batch"] is True
    assert payload["ok"] is False
    assert payload["results"] == []
    assert payload["rows"] == []
    [finding] = [_obj(item) for item in require_json_list(payload["findings"])]
    assert finding["rule"] == "PROJECT_LOAD_ERROR"

    assert main([*_batch_args(root, queries, "--jsonl")]) == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert payload["batch"] is True
    assert payload["results"] == []
    assert _obj(require_json_list(payload["findings"])[0])["rule"] == "PROJECT_LOAD_ERROR"

    assert main([*_batch_args(root, queries)]) == ExitCode.FINDINGS
    assert "cannot load project" in capsys.readouterr().out


def test_batch_rejects_cli_selectors_and_single_file_behavior_stays(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    queries = _write_queries(tmp_path, [json.dumps({"what": "definitions"})])
    assert main(["query", str(root / "Main.s"), "--queries-file", str(queries)]) == ExitCode.USAGE
    assert "does not accept a source path" in capsys.readouterr().err
    assert main(["query", "--queries-file", str(queries)]) == ExitCode.USAGE
    assert "expected at least one root" in capsys.readouterr().err
