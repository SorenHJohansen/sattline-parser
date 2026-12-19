"""``sattline query`` project mode: selectors, ownership, outcomes, and errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser._json_types import JsonObject, JsonValue, load_json_object, require_json_list, require_json_object
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import query as query_cmd
from sattline_parser.project import LoadMode, SattLineProgram, SattLineProject
from sattline_parser.serialization import to_jsonable

from .._typing_support import invalid_value
from ..project.test_facts import _MAIN_SOURCE, _OTHER_SOURCE
from ._cli_support import PARSE_ERROR_SOURCE, VALID_SOURCE, write_source

_NO_RAWS = {"status", "reason", "unresolved_reason", "resolved"}


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Other.s", _OTHER_SOURCE)
    return root


def _loaded(root: Path) -> SattLineProject:
    return SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main", "Other"),
        cache_dir=None,
        workers=1,
    )


def _args(root: Path, what: str, *extra: str, target: str | None = "Main") -> list[str]:
    args = ["query", "--project-root", str(root), "--project-what", what, "--no-cache", "--workers", "1"]
    if target is not None:
        args.extend(["--project-target", target])
    return [*args, *extra]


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


def _outcome(row: JsonObject) -> JsonObject:
    return _obj(row["outcome"])


def _text(value: object) -> str:
    assert isinstance(value, str)
    return value


def _assert_common(row: JsonObject) -> None:
    for key in ("owner", "program", "library", "source", "file", "span", "line", "column", "outcome"):
        assert key in row
    assert _NO_RAWS.isdisjoint(row)


def _assert_outcome(row: JsonObject, target: str | None) -> None:
    outcome = _obj(row["outcome"])
    if target is not None:
        assert outcome["kind"] in {"resolved", "inherited"}
        assert outcome["target"] == target
    else:
        assert outcome["kind"] in {"unresolved", "ambiguous", "unproven"}
        assert outcome["reason"] != "none"
    assert "severity" not in outcome
    assert "rule" not in outcome


def test_definitions_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)
    assert main([*_args(root, "definitions", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["mode"] == "draft"
    assert payload["what"] == "definitions"
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []

    definitions = project.index.definitions_for("Main")
    rows = _rows(payload)
    assert len(rows) == len(definitions)
    for row, definition in zip(rows, definitions, strict=True):
        _assert_common(row)
        assert row["kind"] == "definition"
        assert row["owner"] == definition.owner == "MAIN"
        assert row["program"] == definition.program == "Main"
        assert row["library"] == definition.library == "Lib"
        assert row["source"] == definition.source == "Lib/Main.s"
        assert row["file"] == definition.file == "Main.s"
        assert row["span"] == to_jsonable(definition.span)
        assert row["line"] == (None if definition.span is None else definition.span.line)
        assert row["column"] == (None if definition.span is None else definition.span.column)
        assert row["definition_kind"] == definition.kind.value
        assert row["namespace"] == definition.namespace.value
        assert row["name"] == definition.name
        assert row["key"] == definition.key
        assert row["target"] == row["target_key"] == definition.key
        assert row["datatype"] == definition.datatype
        assert row["module_path"] == list(definition.module_path)
        assert row["display_path"] == definition.display_path
        assert row["field_path"] == list(definition.field_path)
        assert row["initializer"] == to_jsonable(definition.initializer)
        assert row["modifiers"] == list(definition.modifiers)
        assert row["outcome"] is None


def test_references_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)
    assert main([*_args(root, "references", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["what"] == "references"
    references = project.index.references_for("Main")
    rows = _rows(payload)
    assert len(rows) == len(references)
    assert any(_outcome(row)["kind"] == "unresolved" for row in rows)
    assert any(_outcome(row)["kind"] == "resolved" for row in rows)
    for row, reference in zip(rows, references, strict=True):
        _assert_common(row)
        assert row["kind"] == "reference"
        assert row["owner"] == reference.owner == "MAIN"
        assert row["program"] == reference.program == "Main"
        assert row["library"] == reference.library == "Lib"
        assert row["source"] == reference.source == "Lib/Main.s"
        assert row["file"] == reference.file == "Main.s"
        assert row["span"] == to_jsonable(reference.span)
        assert row["line"] == reference.line
        assert row["column"] == reference.column
        assert row["symbol_kind"] == reference.kind.value
        assert row["name"] == row["text"] == reference.text
        assert row["state"] == reference.state
        assert row["access_role"] == reference.role.value
        assert row["access_mode"] == reference.mode.value
        assert row["length"] == reference.length
        assert row["module_path"] == list(reference.module_path)
        assert row["module_context"] == reference.module_context
        assert row["target"] == row["target_key"] == reference.target_key
        assert row["origin"] == reference.origin.value
        _assert_outcome(row, reference.target_key)


def test_calls_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)

    assert main([*_args(root, "calls", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    calls = project.index.calls_for("Main")
    rows = _rows(payload)
    assert len(rows) == len(calls)
    assert any(_outcome(row)["kind"] == "unresolved" for row in rows)
    for row, call in zip(rows, calls, strict=True):
        _assert_common(row)
        assert row["kind"] == "call"
        assert row["owner"] == call.owner == "MAIN"
        assert row["program"] == call.program == "Main"
        assert row["library"] == call.library == "Lib"
        assert row["source"] == call.source == "Lib/Main.s"
        assert row["file"] == call.file == "Main.s"
        assert row["span"] == to_jsonable(call.span)
        assert row["name"] == call.name
        assert row["target"] == row["target_key"] == call.target
        assert row["call_kind"] == call.call_kind.value
        assert row["signature"] == (None if call.signature is None else to_jsonable(call.signature))
        assert row["length"] == call.length
        assert row["module_path"] == list(call.module_path)
        assert row["module_context"] == call.module_context
        assert row["instance_path"] == list(call.instance_path)
        assert row["instance_display_path"] == call.instance_display_path
        assert row["origin"] == call.origin.value
        assert row["argument_facts"] == to_jsonable(call.argument_facts)
        _assert_outcome(row, call.target)


def test_accesses_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)

    assert main([*_args(root, "accesses", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    accesses = project.index.accesses_for("Main")
    rows = _rows(payload)
    assert len(rows) == len(accesses)
    for row, access in zip(rows, accesses, strict=True):
        _assert_common(row)
        assert row["kind"] == "access"
        assert row["owner"] == access.owner == "MAIN"
        assert row["program"] == access.program == "Main"
        assert row["library"] == access.library == "Lib"
        assert row["source"] == access.source == "Lib/Main.s"
        assert row["file"] == access.file == "Main.s"
        assert row["span"] == to_jsonable(access.span)
        assert row["symbol_kind"] == access.kind.value
        assert row["name"] == row["text"] == access.text
        assert row["state"] == access.state
        assert row["role"] == access.role.value
        assert row["mode"] == access.mode.value
        assert row["length"] == access.length
        assert row["module_path"] == list(access.module_path)
        assert row["module_context"] == access.module_context
        assert row["target"] == row["target_key"] == access.target_key
        assert row["origin"] == access.origin.value
        _assert_outcome(row, access.target_key)


def test_instances_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)

    assert main([*_args(root, "instances", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    instances = project.index.expanded_module_instances("Main")
    rows = _rows(payload)
    assert len(rows) == len(instances)
    assert any(_outcome(row)["kind"] == "unresolved" for row in rows)
    for row, instance in zip(rows, instances, strict=True):
        _assert_common(row)
        assert row["kind"] == "instance"
        assert row["owner"] == instance.unit == "MAIN"
        assert row["program"] == instance.program == "Main"
        assert row["library"] == instance.library == "Lib"
        assert row["source"] == "Lib/Main.s"
        assert row["file"] == instance.file == "Main.s"
        assert row["span"] == to_jsonable(instance.span)
        assert row["instance_kind"] == instance.kind.value
        assert row["name"] == instance.name
        assert row["path"] == list(instance.path)
        assert row["display_path"] == instance.display_path
        assert row["parent_path"] == (None if instance.parent_path is None else list(instance.parent_path))
        assert row["moduletype_name"] == instance.moduletype_name
        assert row["moduletype_key"] == row["target"] == row["target_key"] == instance.moduletype_key
        assert row["moduletype_owner"] == instance.moduletype_owner
        outcome = _outcome(row)
        if instance.resolved:
            expected = instance.moduletype_name if instance.moduletype_name is not None else instance.name
            assert outcome["kind"] in {"resolved", "inherited"}
            assert outcome["target"] == expected
        else:
            assert outcome["kind"] == "unresolved"
            assert outcome["reason"] != "none"


def test_mappings_rows_agree_with_project_index(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)

    assert main([*_args(root, "mappings", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    bindings = project.index.parameter_bindings("Main")
    rows = _rows(payload)
    assert len(rows) == len(bindings)
    assert any(_outcome(row)["kind"] == "inherited" for row in rows)
    assert any(_outcome(row)["kind"] == "unresolved" for row in rows)
    for row, binding in zip(rows, bindings, strict=True):
        _assert_common(row)
        assert row["kind"] == "mapping"
        assert row["owner"] == "MAIN"
        assert row["program"] == binding.instance_path[0]
        assert row["library"] == "Lib"
        assert row["source"] == "Lib/Main.s"
        assert row["file"] == "Main.s"
        assert row["span"] is None
        assert row["line"] is None and row["column"] is None
        assert row["name"] == row["formal_name"] == binding.formal_name
        assert row["formal_datatype"] == binding.formal_datatype
        assert row["position"] == binding.position
        assert row["instance_path"] == list(binding.instance_path)
        assert row["display_path"] == ".".join(binding.instance_path)
        assert row["source_kind"] == binding.source_kind.value
        assert row["source_text"] == binding.source_text
        assert row["source_storage"] == to_jsonable(binding.source_storage)
        assert row["source_datatype"] == binding.source_datatype
        assert row["literal_value"] == to_jsonable(binding.literal_value)
        assert row["alias_depth"] == binding.alias_depth
        _assert_outcome(row, binding.formal_name if binding.resolved else None)


def test_project_filters_name_module_limit_and_empty_result(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert main([*_args(root, "calls", "--name", "abs", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    rows = _rows(payload)
    assert rows
    assert all(row["name"] == "Abs" for row in rows)

    assert main([*_args(root, "calls", "--module", "Main/TypeDef:Reader", "--json")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["module_path"] == ["Main", "TypeDef:Reader"] for row in rows)

    assert (
        main([*_args(root, "references", "--module", "Main/TypeDef:Reader", "--limit", "1", "--json")]) == ExitCode.OK
    )
    rows = _rows(_payload(capsys))
    assert len(rows) == 1
    assert rows[0]["module_path"] == ["Main", "TypeDef:Reader"]

    assert main([*_args(root, "definitions", "--module", "Main.A", "--name", "A", "--json")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert [row["name"] for row in rows] == ["A"]

    for what, name in (
        ("definitions", "SpeedRef"),
        ("references", "SpeedRef"),
        ("calls", "Abs"),
        ("accesses", "SpeedRef"),
        ("instances", "First"),
        ("mappings", "Data"),
    ):
        assert main([*_args(root, what, "--name", name, "--limit", "1", "--json")]) == ExitCode.OK
        payload = _payload(capsys)
        rows = _rows(payload)
        assert len(rows) == 1, what
        assert rows[0]["outcome"] is None or isinstance(rows[0]["outcome"], dict)

    assert main([*_args(root, "references", "--name", "NoSuchName", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["ok"] is True
    assert payload["rows"] == []
    assert payload["findings"] == []

    for what in query_cmd.PROJECT_KINDS:
        assert main([*_args(root, what, "--module", "Main/NoSuchModule", "--json")]) == ExitCode.FINDINGS
        payload = _payload(capsys)
        assert payload["ok"] is False
        assert payload["rows"] == []
        [finding] = _findings(payload)
        assert finding["rule"] == "PROJECT_QUERY_ERROR"
        assert "Main/NoSuchModule" in _text(finding["message"])
        assert "not in the loaded graph" in _text(finding["message"])

    assert main([*_args(root, "mappings", "--name", "Data", "--json")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["name"] == "Data" for row in rows)

    assert main([*_args(root, "references", "--name", "NoSuchName", "--json")]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["ok"] is True
    assert payload["rows"] == []
    assert payload["findings"] == []

    assert main([*_args(root, "references", "--name", "NoSuchName")]) == ExitCode.OK
    assert capsys.readouterr().out == ""


def test_project_query_text_and_jsonl_outputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert main([*_args(root, "definitions", "--name", "A")]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "Lib/Main.s:" in out
    assert "definition A" in out
    assert "owner=MAIN" in out
    assert "program=Main" in out
    assert "path=Main" in out
    assert "target=" in out

    assert main([*_args(root, "mappings", "--name", "Data", "--limit", "1")]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "Lib/Main.s: mapping Data" in out
    assert "path=Main.First" in out
    assert "outcome=inherited/none" in out

    assert main([*_args(root, "references", "--limit", "1", "--jsonl")]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    row = json.loads(lines[0])
    assert row["owner"] == "MAIN"
    assert row["kind"] == "reference"
    assert json.loads(lines[1]) == {
        "schema": "sattline.v1.query",
        "summary": True,
        "counts": {"error": 0},
    }

    assert main([*_args(root, "references", "--name", "NoSuchName", "--jsonl")]) == ExitCode.OK
    assert capsys.readouterr().out.splitlines() == [
        '{"schema":"sattline.v1.query","summary":true,"counts":{"error":0}}'
    ]


def test_project_query_unknown_target_and_selector_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert main([*_args(root, "definitions", "--json", target="Missing")]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["mode"] == "draft"
    assert payload["what"] == "definitions"
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert payload["counts"] == {"error": 1}
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_QUERY_ERROR"
    assert "not in the loaded graph" in _text(finding["message"])

    assert main([*_args(root, "definitions", target="Missing")]) == ExitCode.FINDINGS
    assert "not in the loaded graph" in capsys.readouterr().out

    assert main([*_args(root, "references", "--module", "", "--json")]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_QUERY_ERROR"
    assert "module selector requires a path" in _text(finding["message"])

    assert main([*_args(root, "definitions", "--jsonl", target="Missing")]) == ExitCode.FINDINGS
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    finding_line = json.loads(lines[0])
    assert finding_line["rule"] == "PROJECT_QUERY_ERROR"
    assert json.loads(lines[1]) == {
        "schema": "sattline.v1.query",
        "summary": True,
        "counts": {"error": 1},
    }


def test_project_query_load_failure_is_a_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    broken = write_source(root, "Broken.s", PARSE_ERROR_SOURCE)

    assert main([*_args(root, "definitions", "--json", target="Broken")]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["ok"] is False
    assert payload["rows"] == []
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert finding["file"] == str(broken)
    assert "cannot load project" in _text(finding["message"])

    assert main([*_args(root, "definitions", target="Broken")]) == ExitCode.FINDINGS
    assert "cannot load project" in capsys.readouterr().out

    assert main([*_args(root, "definitions", "--jsonl", target="Broken")]) == ExitCode.FINDINGS
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["rule"] == "PROJECT_LOAD_ERROR"
    assert json.loads(lines[1])["summary"] is True


def test_project_mode_usage_errors_and_root_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    source = root / "Main.s"

    assert main(["query", str(source), "--project-root", str(root), "--project-what", "definitions"]) == ExitCode.USAGE
    assert "does not accept a source path" in capsys.readouterr().err

    assert main(["query", "--project-target", "Main"]) == ExitCode.USAGE
    assert "requires --project-what" in capsys.readouterr().err

    assert (
        main(["query", "--project-root", str(root), "--what", "symbols", "--project-what", "definitions"])
        == ExitCode.USAGE
    )
    assert "--what applies to single-file query" in capsys.readouterr().err

    extra = tmp_path / "Extra"
    extra.mkdir()
    assert main(["query", str(extra), "--project-root", str(root), "--project-what", "definitions"]) == ExitCode.USAGE
    assert "does not accept a source path" in capsys.readouterr().err

    assert (
        main(
            [
                "query",
                "--project-root",
                str(root),
                "--search-path",
                str(root),
                "--project-what",
                "definitions",
            ]
        )
        == ExitCode.USAGE
    )
    assert "either ROOT... or --search-path" in capsys.readouterr().err

    assert (
        main(
            [
                "query",
                "--project-root",
                str(tmp_path / "Absent"),
                "--project-what",
                "definitions",
            ]
        )
        == ExitCode.USAGE
    )
    assert "cannot read" in capsys.readouterr().err

    assert (
        main(
            [
                "query",
                "--project-dir",
                str(root),
                "--project-what",
                "definitions",
                "--project-target",
                "Main",
                "--mode",
                "draft",
                "--strict",
                "--validate",
                "none",
                "--fail-on",
                "none",
                "--no-cache",
                "--workers",
                "1",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    assert _rows(_payload(capsys))

    other_root = tmp_path / "Lib2"
    other_root.mkdir()
    write_source(other_root, "Other.s", _OTHER_SOURCE)
    assert (
        main(
            [
                "query",
                "--search-path",
                "Lib,Lib2",
                "--search-path-base",
                str(tmp_path),
                "--project-what",
                "definitions",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    rows = _rows(_payload(capsys))
    assert {_text(row["program"]) for row in rows} == {"Main", "Other"}

    assert (
        main(
            [
                "query",
                "--project-root",
                str(root),
                "--project-dir",
                str(other_root),
                "--targets",
                "Main",
                "--project-what",
                "definitions",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ]
        )
        == ExitCode.OK
    )
    rows = _rows(_payload(capsys))
    assert {_text(row["program"]) for row in rows} == {"Main"}


def test_single_file_query_behaviour_is_unchanged(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Single.s", VALID_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    assert set(payload) == {"schema", "ok", "counts", "findings", "file", "rows"}
    assert payload["schema"] == "sattline.v1.query"
    assert payload["file"] == str(source)
    assert payload["ok"] is True
    assert any(row["kind"] == "symbols" for row in _rows(payload))
    assert all("owner" not in row for row in _rows(payload))

    assert main(["query", str(source), "--json"]) == ExitCode.OK
    payload = _payload(capsys)
    assert payload["file"] == str(source)
    assert payload["rows"]

    broken = tmp_path / "BrokenDecode.s"
    broken.write_bytes(b"\x81")
    assert main(["query", str(broken), "--json"]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    [finding] = _findings(payload)
    assert finding["rule"] == "DECODE_ERROR"
    assert payload["file"] == str(broken)
    assert payload["rows"] == []

    assert main(["query", str(source), "--what", "definitions"]) == ExitCode.USAGE
    assert "invalid choice" in capsys.readouterr().err

    assert main(["query"]) == ExitCode.USAGE
    assert "expected a source path" in capsys.readouterr().err

    assert main(["query", str(source), "extra"]) == ExitCode.USAGE
    assert "use --project-root to name project roots" in capsys.readouterr().err


def test_project_resolution_helpers_and_other_target(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    project = _loaded(root)
    records = query_cmd._project_unit_records(project.index)
    assert query_cmd._resolve_project_unit(project, records, None) is None
    assert query_cmd._resolve_project_unit(project, records, "Other") is not None
    alien = SattLineProgram(name="Alien", code=parse_source_text(VALID_SOURCE, log_failures=False))

    class _AlienProject:
        def get(self, _selector: str) -> SattLineProgram:
            return alien

    with pytest.raises(query_cmd.ProjectQueryError, match="Alien"):
        query_cmd._resolve_project_unit(invalid_value(_AlienProject()), records, "Alien")

    assert query_cmd._record_for_program(records, None) is None
    assert query_cmd._record_for_program(records, "Main") is not None
    assert query_cmd._record_for_program(records, "Alien") is None

    assert main([*_args(root, "definitions", "--json", target="Other")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["owner"] == "OTHER" for row in rows)


def test_project_row_text_helper_branches() -> None:
    assert query_cmd._project_row_text({}) == "-: -"
    row: dict[str, object] = {
        "source": "Lib/Main.s",
        "line": 4,
        "kind": "definition",
        "name": "A",
        "path": ["Main"],
        "target": "KEY",
        "outcome": {"kind": "resolved", "reason": "none"},
    }
    text = query_cmd._project_row_text(row)
    assert text == "Lib/Main.s:4: definition A target=KEY outcome=resolved/none"
    assert "path=" not in text
    row["line"] = None
    row["module_path"] = ["Main", "Child"]
    assert query_cmd._project_row_text(row).startswith("Lib/Main.s: definition A path=Main.Child")
    assert query_cmd._project_row_text({"source": None}) == "-: -"


def test_project_mappings_and_instances_module_name_and_path_selectors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    for selector in ("Reader", "Main/TypeDef:Reader", "Main/Reader", "main/typedef:reader"):
        assert main([*_args(root, "mappings", "--module", selector, "--limit", "1", "--json")]) == ExitCode.OK
        payload = _payload(capsys)
        rows = _rows(payload)
        assert len(rows) == 1, selector
        assert rows[0]["kind"] == "mapping"
        assert rows[0]["moduletype_name"] == "Reader"

    for selector in ("Main/First", "First"):
        assert main([*_args(root, "mappings", "--module", selector, "--limit", "5", "--json")]) == ExitCode.OK
        rows = _rows(_payload(capsys))
        assert rows, selector
        assert all(row["instance_path"] == ["Main", "First"] for row in rows)

    assert main([*_args(root, "instances", "--module", "Reader", "--json")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert rows
    assert all(row["kind"] == "instance" and row["moduletype_name"] == "Reader" for row in rows)

    assert main([*_args(root, "instances", "--module", "Main/First", "--limit", "1", "--json")]) == ExitCode.OK
    rows = _rows(_payload(capsys))
    assert len(rows) == 1
    assert rows[0]["path"] == ["Main", "First"]


def test_project_module_selector_path_shape_explanation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    assert main([*_args(root, "calls", "--module", "Main/TypeDef:RecA", "--json")]) == ExitCode.FINDINGS
    payload = _payload(capsys)
    assert payload["ok"] is False
    assert payload["rows"] == []
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_QUERY_ERROR"
    message = _text(finding["message"])
    assert "known module or module type" in message
    assert "matching module or instance path" in message

    assert (
        main([*_args(root, "calls", "--module", "Main/TypeDef:RecA", "--name", "NoSuchName", "--json")]) == ExitCode.OK
    )
    assert _rows(_payload(capsys)) == []
