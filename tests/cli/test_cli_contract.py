"""``sattline contract``: per-module contract summaries and query errors."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, JsonValue, require_json_list, require_json_object
from sattline_parser.cli._errors import CliError
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import contract as contract_cmd
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project.contracts import module_contract

from ..project.test_contracts import _MAIN_SOURCE, _NESTED_SOURCE
from ._cli_support import PARSE_ERROR_SOURCE, write_source

_FORBIDDEN_KEYS = {"severity", "rule", "finding", "verdict"}
_METADATA_KEYS = {"schema", "mode", "ok", "counts", "findings"}


def _run_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="sattline")
    parser.add_argument("--debug", action="store_true")
    subparsers = parser.add_subparsers(dest="command", required=True)
    contract_cmd.register(subparsers)
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        return int(exc.code if isinstance(exc.code, int) else 0)
    try:
        return int(args.handler(args))
    except CliError as exc:
        print(f"sattline: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)


def _base(root: Path, *extra: str) -> list[str]:
    return [
        "contract",
        str(root),
        "--no-cache",
        "--workers",
        "1",
        "--validate",
        "none",
        *extra,
    ]


def _payload(capsys: pytest.CaptureFixture[str]) -> JsonObject:
    return require_json_object(json.loads(capsys.readouterr().out))


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _named(items: Sequence[JsonObject]) -> dict[str, JsonObject]:
    result: dict[str, JsonObject] = {}
    for item in items:
        name = item.get("name")
        assert isinstance(name, str)
        result[name] = item
    return result


def _keys(value: JsonValue) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            keys |= _keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _keys(item)
    return keys


def _root(tmp_path: Path, source: str = _MAIN_SOURCE) -> Path:
    write_source(tmp_path, "Main.s", source)
    return tmp_path


def test_contract_cli_json_matches_library_and_text_jsonl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    assert _run_cli([*_base(root, "--of", "Main", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.contract"
    assert payload["mode"] == "draft"
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    assert payload["subject_kind"] == "definition"
    assert payload["program"] == "Main"
    assert _keys(payload).isdisjoint({"severity", "rule", "finding", "verdict"})

    project = SattLineProject.load(
        roots=[root],
        mode=LoadMode.DRAFT,
        targets=["Main"],
        cache_dir=None,
        validate=LoadValidation.NONE,
        workers=1,
    )
    expected = module_contract(project, unit="Main").to_json()
    body = {key: value for key, value in payload.items() if key not in _METADATA_KEYS}
    assert body == expected

    assert _run_cli([*_base(root, "--of", "Main")]) == ExitCode.OK
    text = capsys.readouterr().out
    assert text.startswith("definition Main [")
    assert "formal Param" in text or "variable Shared" in text
    assert "unresolved" in text
    assert "budget_exhausted=False" in text

    assert _run_cli([*_base(root, "--of", "Main", "--module", "Main/TypeDef:ChildType", "--jsonl")]) == ExitCode.OK
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1
    compact = json.loads(out)
    assert compact["schema"] == "sattline.v1.contract"
    assert compact["subject_kind"] == "definition"
    assert compact["module_path"] == ["Main", "TypeDef:ChildType"]
    assert _keys(compact).isdisjoint({"severity", "rule", "finding", "verdict"})


def test_contract_cli_instance_definition_filter_and_nested(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    assert _run_cli([*_base(root, "--of", "Main", "--instance", "Main/First", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["subject_kind"] == "instance"
    assert payload["instance_path"] == ["Main", "First"]
    assert payload["module_path"] == ["Main", "TypeDef:ChildType"]
    assert payload["scope_path"] == ["ChildType"]
    assert [_obj(formal)["name"] for formal in _list(payload["formals"])] == [
        "Param",
        "Gain",
        "OutOnly",
        "Defaulted",
        "UnusedParam",
    ]
    mappings = [_obj(item) for item in _list(payload["mappings"])]
    assert [item["target_name"] for item in mappings] == ["Param", "Gain", "OutOnly", "Extra", "Gain"]
    assert mappings[3]["extra"] is True
    assert mappings[3]["selected"] is False
    assert _obj(mappings[3]["outcome"])["reason"] == "mapping_inactive"
    assert _keys(payload).isdisjoint({"severity", "rule", "finding", "verdict"})

    assert _run_cli([*_base(root, "--of", "Main", "--instance", "Main", "--json")]) == ExitCode.OK
    root_payload = _payload(capsys)
    children = _named([_obj(item) for item in _list(root_payload["children"])])
    first = children["First"]
    bindings = [_obj(item) for item in _list(first["bindings"])]
    assert [binding["formal_name"] for binding in bindings] == ["Param", "Gain", "OutOnly"]
    assert _obj(bindings[1]["source_storage"])["segments"] == ["FIXED"]
    assert ["Main", "First", "Gain"] in _list(bindings[1]["alias_paths"])
    call = _obj(_list(first["calls"])[0])
    argument = _obj(_list(call["arguments"])[0])
    assert call["name"] == "Abs"
    assert argument["text"] == "Gain"
    assert isinstance(argument["reference_key"], str)
    assert _obj(children["Broken"]["outcome"])["reason"] == "unknown_module_type"

    assert (
        _run_cli([*_base(root, "--of", "Main", "--instance", "Main/First", "--formal", "param", "--json")])
        == ExitCode.OK
    )
    filtered = _payload(capsys)
    assert [_obj(formal)["name"] for formal in _list(filtered["formals"])] == ["Param"]
    assert [mapping["target_name"] for mapping in (_obj(item) for item in _list(filtered["mappings"]))] == ["Param"]

    nested = tmp_path / "nested"
    nested.mkdir()
    write_source(nested, "Main.s", _NESTED_SOURCE)
    assert _run_cli([*_base(nested, "--of", "Main", "--instance", "Main/OuterInst", "--json")]) == ExitCode.OK
    outer = _payload(capsys)
    assert outer["subject_kind"] == "instance"
    assert outer["module_path"] == ["Main", "TypeDef:Outer"]
    outer_children = _named([_obj(item) for item in _list(outer["children"])])
    inner_frame = outer_children["InnerFrame"]
    assert _obj(_list(inner_frame["bindings"])[0])["formal_name"] == "FP"
    inner_inst = outer_children["InnerInst"]
    assert _obj(_list(inner_inst["calls"])[0])["name"] == "Abs"

    assert _run_cli([*_base(root, "--of", "Main", "--module", "Main/TypeDef:ChildType", "--json")]) == ExitCode.OK
    definition = _payload(capsys)
    assert definition["subject_kind"] == "definition"
    binding = _obj(_obj(_list(definition["formals"])[0])["binding"])
    assert binding["reason"] == "parameter_unresolved"


def test_contract_cli_budget_flags_unresolved_exit_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    all_limits = [
        "--max-instances",
        "1",
        "--max-depth",
        "4",
        "--max-locations",
        "100",
        "--max-calls",
        "100",
        "--max-assignments",
        "100",
        "--max-code-blocks",
        "100",
    ]
    assert _run_cli([*_base(root, "--of", "Main", "--instance", "Main", "--json", *all_limits)]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    assert payload["budget_exhausted"] is True
    assert payload["children"] == []
    unresolved = [_obj(item) for item in _list(payload["unresolved"])]
    limit = next(item for item in unresolved if item["kind"] == "instances")
    assert _obj(limit["outcome"])["kind"] == "unresolved"
    assert _obj(limit["outcome"])["reason"] == "budget_limit"
    assert "exceeds 1" in str(limit["detail"])

    assert (
        _run_cli([*_base(root, "--of", "Main", "--instance", "Main", "--max-instances", "1", "--json")]) == ExitCode.OK
    )
    payload = _payload(capsys)
    assert payload["budget_exhausted"] is True

    assert _run_cli([*_base(root, "--of", "Main", "--instance", "Main", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["ok"] is True
    assert payload["budget_exhausted"] is False
    assert any(_obj(_obj(item)["outcome"])["reason"] == "unknown_module_type" for item in _list(payload["unresolved"]))


def test_contract_cli_query_errors_findings_and_usage_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    query_cases = (
        (["--of", "Missing"], "not in the loaded graph"),
        (["--of", "Main", "--module", "Main/Missing"], "not in the loaded project"),
        (["--of", "Main", "--instance", "Main/Missing"], "not in the loaded project"),
        (["--of", "Main", "--instance", "Main/First", "--formal", "Missing"], "not declared"),
    )
    for extra, message in query_cases:
        assert _run_cli([*_base(root, *extra, "--json")]) == ExitCode.FINDINGS
        payload = _payload(capsys)
        assert payload["schema"] == "sattline.v1.contract"
        assert payload["ok"] is False
        assert payload["counts"] == {"error": 1}
        assert payload["subject_kind"] is None
        assert payload["formals"] == []
        assert payload["unresolved"] == []
        assert payload["budget_exhausted"] is False
        [finding] = [_obj(item) for item in _list(payload["findings"])]
        assert finding["rule"] == "PROJECT_QUERY_ERROR"
        assert finding["severity"] == "error"
        assert message in str(finding["message"])

    assert _run_cli([*_base(root, "--of", "Missing", "--jsonl")]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["findings"][0]["rule"] == "PROJECT_QUERY_ERROR"

    assert _run_cli([*_base(root, "--of", "Missing")]) == ExitCode.FINDINGS
    assert "not in the loaded graph" in capsys.readouterr().out

    assert _run_cli([*_base(root, "--of", "Main", "--module", "Main", "--instance", "Main")]) == ExitCode.USAGE
    assert "cannot be combined" in capsys.readouterr().err
    assert _run_cli([*_base(root, "--of", "Main", "--module", "")]) == ExitCode.USAGE
    assert "requires a path" in capsys.readouterr().err

    broken = tmp_path / "broken"
    broken.mkdir()
    write_source(broken, "Main.s", _MAIN_SOURCE)
    write_source(broken, "Broken.s", PARSE_ERROR_SOURCE)
    assert _run_cli([*_base(broken, "--of", "Main", "--json")]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.contract"
    assert payload["ok"] is False
    assert payload["subject_kind"] is None
    assert payload["budget_exhausted"] is False
    [finding] = [_obj(item) for item in _list(payload["findings"])]
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert "cannot load project" in str(finding["message"])


def test_contract_cli_shared_project_load_flags_and_search_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    library = tmp_path / "LibA" / "UnitLib"
    library.mkdir(parents=True)
    write_source(library, "Main.s", _MAIN_SOURCE)
    assert (
        _run_cli(
            [
                "contract",
                "--search-path",
                r"LibA\UnitLib",
                "--search-path-base",
                str(tmp_path),
                "--targets",
                "Main",
                "--mode",
                "draft",
                "--strict",
                "--validate",
                "none",
                "--fail-on",
                "none",
                "--cache-dir",
                str(tmp_path / "cache"),
                "--workers",
                "1",
                "--of",
                "Main",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _payload(capsys)
    assert payload["library"] == "UnitLib"
    assert payload["file"] == "Main.s"
    assert payload["source"] == "UnitLib/Main.s"
    assert payload["ok"] is True
