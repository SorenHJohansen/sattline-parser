"""``sattline search``: conservative structural matching over loaded projects."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from sattline_parser import cli as cli_module
from sattline_parser._json_types import JsonObject, JsonValue, load_json_object, require_json_list, require_json_object
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import search as search_cmd

from .._typing_support import invalid_value
from ..project.test_facts import _MAIN_SOURCE, _OTHER_SOURCE
from ._cli_support import PARSE_ERROR_SOURCE, write_source

_PATTERN_ABS = '{"node": "FuncCall", "fields": {"name": "Abs"}}'
_PATTERN_VALUE = '{"node": "VarRef", "fields": {"name": "Value"}}'


def _search_parser() -> argparse.ArgumentParser:
    parser = cli_module._Parser(prog="sattline", description=cli_module._DESCRIPTION)
    parser.add_argument("--debug", action="store_true")
    subparsers = parser.add_subparsers(dest="command", metavar="<command>", required=True)
    search_cmd.register(invalid_value(subparsers))
    return parser


@pytest.fixture
def search_main(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], int]:
    monkeypatch.setattr(cli_module, "build_parser", _search_parser)
    return lambda argv: cli_module.main(["search", *argv])


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Other.s", _OTHER_SOURCE)
    return root


def _base(root: Path, pattern: str = _PATTERN_ABS) -> list[str]:
    return [str(root), "--pattern", pattern, "--no-cache", "--workers", "1"]


def _payload(capsys: pytest.CaptureFixture[str]) -> JsonObject:
    return load_json_object(capsys.readouterr().out)


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _rows(payload: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in _list(payload["rows"])]


def _findings(payload: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in _list(payload["findings"])]


def _text(value: object) -> str:
    assert isinstance(value, str)
    return value


def _int(value: object) -> int:
    assert isinstance(value, int)
    return value


def test_search_json_document_schema_and_match_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root), "--of", "Main", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.search"
    assert payload["mode"] == "draft"
    assert payload["pattern"] == {
        "node": "FuncCall",
        "fields": {"name": "Abs"},
    }
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    rows = _rows(payload)
    assert rows
    assert "matches" not in payload
    assert payload["count"] == len(rows)
    for row in rows:
        assert row["owner"] == "MAIN"
        assert row["program"] == "Main"
        assert row["library"] == "Lib"
        assert row["source"] == "Lib/Main.s"
        assert row["file"] == "Main.s"
        assert isinstance(row["module_path"], list)
        assert isinstance(row["path"], list)
        assert isinstance(row["relation"], str)
        assert row["node_kind"] == "FuncCall"
        assert row["span"] is not None
        assert isinstance(row["line"], int)
        assert isinstance(row["column"], int)
        assert row["instance_path"] == []
        assert row["target"] == "abs"
        assert _obj(row["outcome"])["kind"] in {"resolved", "inherited"}
        evidence = _obj(row["evidence"])
        assert _obj(evidence["node"])["kind"] == "FuncCall"
        assert _obj(evidence["pattern"]) == payload["pattern"]
        assert _obj(evidence["resolution"])["fact"] == "call"


def test_search_jsonl_and_text_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root), "--jsonl", "--limit", "1"]) == ExitCode.OK
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["schema"] == "sattline.v1.search"
    assert payload["ok"] is True
    assert payload["count"] == 1
    assert len(payload["rows"]) == 1

    assert search_main([*_base(root), "--limit", "1"]) == ExitCode.OK
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "matches: 1"
    assert "Lib/Main.s:" in lines[1]
    assert "FuncCall" in lines[1]
    assert "module=Main" in lines[1]
    assert "path=" in lines[1]
    assert "target=abs" in lines[1]
    assert "outcome=resolved/none" in lines[1]

    assert search_main([*_base(root), "--pattern", '{"node": "VarRef", "fields": {"name": "Nope"}}']) == ExitCode.OK
    assert capsys.readouterr().out == "matches: 0\n"


def test_search_selectors_and_valid_empty_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root, _PATTERN_VALUE), "--of", "Other", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    rows = _rows(payload)
    assert rows
    assert all(row["owner"] == "OTHER" for row in rows)

    assert search_main([*_base(root, _PATTERN_VALUE), "--unit", "Main", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["ok"] is True
    assert payload["rows"] == []
    assert "matches" not in payload
    assert payload["count"] == 0

    assert search_main([*_base(root), "--module", "Main/TypeDef:Reader", "--json"]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["module_path"] == ["Main", "TypeDef:Reader"] for row in rows)

    assert search_main([*_base(root), "--name", "abs", "--json"]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["target"] == "abs" for row in rows)
    assert search_main([*_base(root), "--name", "nope", "--json"]) == ExitCode.OK
    assert _rows(_payload(capsys)) == []

    assert search_main([*_base(root), "--limit", "2", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["count"] == 2
    assert len(_rows(payload)) == 2

    assert search_main([*_base(root), "--limit", "0"]) == ExitCode.USAGE
    assert "must be 1 or greater" in capsys.readouterr().err


def test_search_query_errors_are_project_query_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root), "--of", "Missing", "--json"]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.search"
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert "matches" not in payload
    assert payload["count"] == 0
    assert payload["pattern"] == {"node": "FuncCall", "fields": {"name": "Abs"}}
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_QUERY_ERROR"
    assert "not in the loaded graph" in _text(finding["message"])

    assert search_main([*_base(root), "--of", "Missing"]) == ExitCode.FINDINGS
    assert "not in the loaded graph" in capsys.readouterr().out

    assert search_main([*_base(root), "--of", "Missing", "--jsonl"]) == ExitCode.FINDINGS
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    failure_payload = json.loads(lines[0])
    assert failure_payload["schema"] == "sattline.v1.search"
    assert failure_payload["findings"][0]["rule"] == "PROJECT_QUERY_ERROR"
    assert failure_payload["count"] == 0

    assert search_main([*_base(root), "--module", "", "--json"]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert _findings(payload)[0]["rule"] == "PROJECT_QUERY_ERROR"
    assert "requires a path" in _text(_findings(payload)[0]["message"])


def test_search_pattern_file_and_load_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    pattern_path = tmp_path / "pattern.json"
    pattern_path.write_text(_PATTERN_ABS, encoding="utf-8")
    assert (
        search_main(
            [
                str(root),
                "--pattern-file",
                str(pattern_path),
                "--json",
                "--no-cache",
                "--workers",
                "1",
                "--targets",
                "Main",
                "--mode",
                "draft",
                "--strict",
                "--validate",
                "none",
                "--fail-on",
                "none",
            ]
        )
        == ExitCode.OK
    )
    assert _int(_payload(capsys)["count"]) >= 1

    assert (
        search_main(
            [
                str(root),
                "--pattern-file",
                str(tmp_path / "missing.json"),
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.USAGE
    )
    assert "cannot read pattern file" in capsys.readouterr().err

    assert search_main([str(root), "--pattern", _PATTERN_ABS, "--pattern-file", str(pattern_path)]) == ExitCode.USAGE
    assert "not allowed with argument" in capsys.readouterr().err
    assert search_main([str(root), "--json"]) == ExitCode.USAGE
    assert "--pattern" in capsys.readouterr().err

    broken_root = tmp_path / "BrokenLib"
    broken_root.mkdir()
    broken = write_source(broken_root, "Broken.s", PARSE_ERROR_SOURCE)
    assert search_main([*_base(broken_root), "--json"]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.search"
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert payload["count"] == 0
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert finding["file"] == str(broken)

    assert search_main([*_base(broken_root)]) == ExitCode.FINDINGS
    assert "cannot load project" in capsys.readouterr().out

    assert search_main([*_base(broken_root), "--jsonl"]) == ExitCode.FINDINGS
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["schema"] == "sattline.v1.search"


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("not json", "invalid pattern JSON"),
        ('{"node": "VarRef", "regex": "X"}', "unsupported pattern key"),
        ('{"node": "VarRef", "fields": {"name": {"approx": 1}}}', "unsupported field constraint keys"),
        ('{"node": "VarRef", "fields": {"bogus": 1}}', "unsupported field"),
        ('{"node": "NoSuchNode"}', "unknown or unsupported node kind"),
        ('{"node": "VarRef", "node": "VarRef"}', "duplicate pattern key"),
    ],
)
def test_search_unsupported_patterns_are_usage_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    search_main: Callable[[list[str]], int],
    pattern: str,
    message: str,
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root, pattern), "--json"]) == ExitCode.USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_search_pattern_error_precedes_project_load_and_root_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    assert search_main([str(tmp_path / "Absent"), "--pattern", "not json"]) == ExitCode.USAGE
    assert "invalid pattern JSON" in capsys.readouterr().err

    root = _root(tmp_path)
    assert search_main([str(tmp_path / "Absent"), "--pattern", _PATTERN_ABS]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err

    assert (
        search_main(
            [
                "--search-path",
                "Lib",
                "--search-path-base",
                str(tmp_path),
                "--pattern",
                _PATTERN_ABS,
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    payload = _payload(capsys)
    assert {_text(row["owner"]) for row in _rows(payload)} == {"MAIN", "OTHER"}
    assert root.is_dir()

    assert (
        search_main(
            [
                "--search-path-base",
                str(tmp_path),
                "--pattern",
                _PATTERN_ABS,
            ]
        )
        == ExitCode.USAGE
    )
    assert "--search-path-base requires --search-path" in capsys.readouterr().err


def test_search_cli_is_a_thin_wrapper() -> None:
    source = Path(search_cmd.__file__).read_text(encoding="utf-8")
    assert "search_structural" in source
    for forbidden in (
        "ProjectIndex",
        "parse_source",
        "walk(",
        "format_source",
        "format_expr",
        "SattLineProject.load",
    ):
        assert forbidden not in source


def test_search_node_field_shorthand_matches_json_pattern(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    shorthand = [
        str(root),
        "--node",
        "FuncCall",
        "--field",
        "name=Abs",
        "--of",
        "Main",
        "--json",
        "--no-cache",
        "--workers",
        "1",
    ]
    assert search_main(shorthand) == ExitCode.OK
    handy = _payload(capsys)
    assert handy["pattern"] == {"node": "FuncCall", "fields": {"name": "Abs"}}
    assert _rows(handy)

    assert search_main([*_base(root), "--of", "Main", "--json"]) == ExitCode.OK
    explicit = _payload(capsys)
    assert handy["pattern"] == explicit["pattern"]
    assert handy["rows"] == explicit["rows"]

    assert (
        search_main(
            [
                str(root),
                "--node",
                "Variable",
                "--field",
                "name=Status",
                "--field",
                "init_value=0",
                "--field",
                "description=null",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    assert _payload(capsys)["pattern"] == {
        "node": "Variable",
        "fields": {"name": "Status", "init_value": 0, "description": None},
    }

    assert (
        search_main(
            [
                str(root),
                "--node",
                "Variable",
                "--field",
                "name=Monitored",
                "--field",
                "init_value=false",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    assert _rows(_payload(capsys))

    assert (
        search_main(
            [
                str(root),
                "--node",
                "VarRef",
                "--field",
                "name=",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    payload = _payload(capsys)
    assert payload["pattern"] == {"node": "VarRef", "fields": {"name": ""}}
    assert payload["rows"] == []


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--node", "NoSuchNode"], "unknown or unsupported node kind"),
        (["--node", "VarRef", "--field", "bogus=1"], "unsupported field"),
        (["--node", "VarRef", "--field", "name"], "expects NAME=VALUE"),
        (["--node", "VarRef", "--field", "=X"], "expects NAME=VALUE"),
        (["--node", "VarRef", "--field", "name=X", "--field", "name=Y"], "duplicate --field"),
        (["--field", "name=X"], "--field requires --node"),
        (["--node", "VarRef", "--field", "name=[1]"], "scalar value"),
        (["--node", "VarRef", "--field", "name={bad"], "not valid JSON"),
        (["--node", "Variable", "--field", "init_value=NaN"], "non-finite"),
        (["--node", "VarRef", "--pattern", _PATTERN_ABS], "not allowed with argument"),
    ],
)
def test_search_shorthand_usage_errors_precede_load(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    search_main: Callable[[list[str]], int],
    extra: list[str],
    message: str,
) -> None:
    missing_root = str(tmp_path / "Absent")
    assert search_main([missing_root, *extra]) == ExitCode.USAGE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err


def test_search_list_nodes_prints_catalog_without_roots(
    capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    assert search_main(["--list-nodes"]) == ExitCode.OK
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines == sorted(lines)
    assert any(line.startswith("FuncCall:") for line in lines)
    func_call = next(line for line in lines if line.startswith("FuncCall:"))
    assert "name" in func_call
    assert "args" in func_call
    assert any(line.startswith("VarRef:") for line in lines)


def test_search_no_resolve_and_module_type_selector(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    assert search_main([*_base(root), "--no-resolve", "--of", "Main", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    rows = _rows(payload)
    assert rows
    for row in rows:
        assert row["outcome"] is None
        assert row["target"] is None
        assert row["instance_path"] == []
        assert _obj(row["evidence"])["resolution"] is None

    assert search_main([*_base(root), "--module", "Reader", "--json"]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["module_path"] == ["Main", "TypeDef:Reader"] for row in rows)

    assert search_main([*_base(root), "--module", "Missing", "--json"]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert _findings(payload)[0]["rule"] == "PROJECT_QUERY_ERROR"
    assert "not in the loaded graph" in _text(_findings(payload)[0]["message"])


def test_search_instance_and_mapping_source_module_selector_with_and_without_resolve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], search_main: Callable[[list[str]], int]
) -> None:
    root = _root(tmp_path)
    instance_pattern = '{"node": "ModuleTypeInstance", "fields": {"moduletype_name": "Reader"}}'
    source_pattern = '{"node": "VarRef", "fields": {"name": "A"}}'
    for pattern in (instance_pattern, source_pattern):
        assert search_main([*_base(root, pattern), "--module", "Main/First", "--of", "Main", "--json"]) == ExitCode.OK
        payload = _payload(capsys)
        rows = _rows(payload)
        assert _int(payload["count"]) == 1
        assert len(rows) == 1
        assert rows[0]["module_path"] == ["Main"]

        assert (
            search_main([*_base(root, pattern), "--module", "Main/First", "--of", "Main", "--no-resolve", "--json"])
            == ExitCode.OK
        )
        payload = _payload(capsys)
        rows = _rows(payload)
        assert _int(payload["count"]) == 1
        assert len(rows) == 1
        assert rows[0]["module_path"] == ["Main", "First"]
        assert rows[0]["outcome"] is None
