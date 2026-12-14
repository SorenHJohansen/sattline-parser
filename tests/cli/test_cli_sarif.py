"""``sattline check --sarif`` and ``sattline project --sarif``."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser._json_types import (
    JsonObject,
    JsonValue,
    load_json_object,
    require_json_int,
    require_json_list,
    require_json_object,
    require_json_string,
)
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli._findings import Finding
from sattline_parser.cli._sarif import sarif_document

from ._cli_support import CONSECUTIVE_STEPS_SOURCE, VALID_SOURCE, write_source

_SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"


def _object(value: object) -> JsonObject:
    return require_json_object(value)


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _first_object(value: object) -> JsonObject:
    return _object(_list(value)[0])


def _string(value: object) -> str:
    return require_json_string(value)


def _result_uri(result: JsonObject) -> str:
    physical = _object(_first_object(result["locations"])["physicalLocation"])
    artifact = _object(physical["artifactLocation"])
    return _string(artifact["uri"])


def _run_json(capsys: pytest.CaptureFixture[str]) -> JsonObject:
    return load_json_object(capsys.readouterr().out)


def test_check_sarif_is_a_complete_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Steps.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["check", str(source), "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    assert log["version"] == "2.1.0"
    assert log["$schema"] == _SARIF_SCHEMA
    run = _first_object(log["runs"])
    driver = _object(_object(run["tool"])["driver"])
    assert driver["name"] == "sattline"
    assert driver["version"]
    result = _first_object(run["results"])
    assert result["ruleId"] == "SL-V016"
    assert result["level"] == "error"
    assert _object(result["message"])["text"]
    region = _object(_object(_first_object(result["locations"])["physicalLocation"])["region"])
    assert require_json_int(region["startLine"]) >= 1
    assert _first_object(driver["rules"])["id"] == "SL-V016"


def test_check_sarif_reports_a_parse_error_under_its_own_id(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Broken.s", "not a sattline source\n")

    assert main(["check", str(source), "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    result = _first_object(_first_object(log["runs"])["results"])
    assert result["ruleId"] == "PARSE_ERROR"
    assert _result_uri(result).endswith("Broken.s")


def test_sarif_refuses_the_json_output_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Clean.s", VALID_SOURCE)

    assert main(["check", str(source), "--sarif", "--json"]) == ExitCode.USAGE
    assert "cannot be combined" in capsys.readouterr().err


def test_project_sarif_uses_the_source_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Steps.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["project", str(tmp_path), "--sarif", "--workers", "1"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    results = _list(_first_object(log["runs"])["results"])
    assert results
    first = _object(results[0])
    assert first["ruleId"] == "SL-V016"
    assert _result_uri(first).endswith("Steps.s")


def test_sarif_describes_each_rule_once_and_uses_its_details() -> None:
    findings = [
        Finding(severity="error", message="first", rule="WRITE_TO_CONST_VARIABLE", file="a.s", line=1),
        Finding(severity="error", message="second", rule="WRITE_TO_CONST_VARIABLE", file="a.s", line=2),
    ]

    log = sarif_document(findings, version="1.0")

    run = _first_object(log["runs"])
    driver = _object(_object(run["tool"])["driver"])
    descriptors = _list(driver["rules"])
    assert len(descriptors) == 1
    assert len(_list(run["results"])) == 2
    descriptor = _first_object(descriptors)
    assert descriptor["name"] == "WRITE_TO_CONST_VARIABLE"
    full_description = _object(descriptor["fullDescription"])
    assert "caller-write rule" in _string(full_description["text"])


def test_sarif_result_without_a_location_keeps_its_message() -> None:
    log = sarif_document(
        [Finding(severity="error", message="cannot load", rule="PROJECT_LOAD_ERROR")],
        version="1.0",
    )

    result = _first_object(_first_object(log["runs"])["results"])
    assert "locations" not in result
    assert _object(result["message"])["text"] == "cannot load"


def test_a_finding_with_a_hint_gets_a_markdown_message() -> None:
    log = sarif_document(
        [Finding(severity="error", message="broken", rule="PARSE_ERROR", hint="add a colon")],
        version="1.0",
    )

    result = _first_object(_first_object(log["runs"])["results"])
    message = _object(result["message"])
    assert message["text"] == "broken. Help: add a colon"
    assert "**help:** add a colon" in _string(message["markdown"])


def test_project_sarif_reports_a_load_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Broken.s", "not a sattline source\n")

    assert main(["project", str(tmp_path), "--sarif", "--workers", "1"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    result = _first_object(_first_object(log["runs"])["results"])
    assert result["ruleId"] == "PROJECT_LOAD_ERROR"
    physical = _object(_first_object(result["locations"])["physicalLocation"])
    artifact = _object(physical["artifactLocation"])
    assert _string(artifact["uri"]).endswith("Broken.s")
    assert _object(physical["region"])["startLine"] == 1


def test_sarif_uri_is_repository_relative_and_encoded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_source(tmp_path, "Steps one.s", CONSECUTIVE_STEPS_SOURCE)
    monkeypatch.chdir(tmp_path)

    assert main(["check", "Steps one.s", "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    result = _first_object(_first_object(log["runs"])["results"])
    assert _result_uri(result) == "Steps%20one.s"


def test_sarif_rule_descriptor_links_to_the_rule_table(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    source = write_source(tmp_path, "Steps.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["check", str(source), "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    run = _first_object(log["runs"])
    driver = _object(_object(run["tool"])["driver"])
    descriptor = _first_object(driver["rules"])
    assert _string(descriptor["helpUri"]).endswith("docs/validation.md#diagnostics")


def test_project_sarif_refuses_graph_selection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Clean.s", VALID_SOURCE)

    assert main(["project", str(tmp_path), "--sarif", "--of", "Clean"]) == ExitCode.USAGE
    assert "--of" in capsys.readouterr().err
    assert main(["project", str(tmp_path), "--sarif", "--graph"]) == ExitCode.USAGE


def test_sarif_uri_makes_an_absolute_path_repository_relative(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_source(tmp_path, "Steps.s", CONSECUTIVE_STEPS_SOURCE)
    monkeypatch.chdir(tmp_path)

    assert main(["check", str(source), "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    result = _first_object(_first_object(log["runs"])["results"])
    assert _result_uri(result) == "Steps.s"


def test_sarif_uri_resolves_a_relative_path_outside_the_working_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``../`` path is not a repository reference; it becomes a file URI."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = write_source(tmp_path, "Outside.s", CONSECUTIVE_STEPS_SOURCE)
    monkeypatch.chdir(workspace)

    assert main(["check", "../Outside.s", "--sarif"]) == ExitCode.FINDINGS
    log = _run_json(capsys)

    result = _first_object(_first_object(log["runs"])["results"])
    assert _result_uri(result) == source.resolve().as_uri()
