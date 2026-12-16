"""``sattline project`` validation reporting and ``--fail-on``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser._json_types import (
    JsonObject,
    load_json_object,
    require_json_list,
    require_json_object,
    require_json_string,
)
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode

from ._cli_support import CONSECUTIVE_STEPS_SOURCE, VALID_SOURCE, write_source


def test_project_reports_validation_findings_and_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Sample.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["project", str(tmp_path), "--json"]) == ExitCode.FINDINGS

    payload = json.loads(capsys.readouterr().out)
    assert payload["validation"]
    assert payload["validation"][0]["code"] == "SL-V016"
    assert "severity" not in payload["validation"][0]
    assert payload["programs"][0]["library"] == tmp_path.name


def test_project_fail_on_none_keeps_a_success_exit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Sample.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["project", str(tmp_path), "--json", "--fail-on", "none"]) == ExitCode.OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["validation"]


def test_project_fail_on_none_does_not_hide_a_load_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Child.s", VALID_SOURCE.replace("name: Sample", "name: Child"))
    (tmp_path / "Child.l").write_bytes(b"MissingLib")

    # A missing body is a load failure, not a validation finding, so
    # --fail-on none cannot downgrade it.
    assert main(["project", str(tmp_path), "--json", "--fail-on", "none"]) == ExitCode.FINDINGS
    payload = json.loads(capsys.readouterr().out)
    assert [row["rule"] for row in payload["findings"]] == ["PROJECT_LOAD_ERROR"]


def test_project_validate_none_skips_body_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Sample.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["project", str(tmp_path), "--json", "--validate", "none"]) == ExitCode.OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["validation"] == []


def test_project_validate_none_reports_type_bindings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = VALID_SOURCE.replace("Flag: boolean := False;", "Flag: MissingType;")
    write_source(tmp_path, "Sample.s", source)

    assert main(["project", str(tmp_path), "--json", "--validate", "none"]) == ExitCode.FINDINGS

    payload = json.loads(capsys.readouterr().out)
    assert [row["code"] for row in payload["validation"]] == ["SL-V020"]


def test_project_text_output_lists_validation_findings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Sample.s", CONSECUTIVE_STEPS_SOURCE)

    assert main(["project", str(tmp_path)]) == ExitCode.FINDINGS

    out = capsys.readouterr().out
    assert "validation:" in out
    assert "SL-V016" in out


def test_project_rejects_removed_fail_on_values(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Sample.s", CONSECUTIVE_STEPS_SOURCE)

    for value in ("warning", "any", "never"):
        assert main(["project", str(tmp_path), "--fail-on", value]) == ExitCode.USAGE
        assert "expected one of" in capsys.readouterr().err


def _two_program_root(tmp_path: Path) -> Path:
    good = VALID_SOURCE.replace("name: Sample", "name: Good")
    bad = CONSECUTIVE_STEPS_SOURCE.replace("name: Sample", "name: Bad")
    write_source(tmp_path, "Good.s", good)
    write_source(tmp_path, "Bad.s", bad)
    return tmp_path


def _project_document(root: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, JsonObject]:
    code = main(["project", str(root), "--no-cache", "--workers", "1", "--json", *flags])
    payload = load_json_object(capsys.readouterr().out)
    return code, payload


def _validation_rows(payload: JsonObject) -> list[JsonObject]:
    return [require_json_object(item) for item in require_json_list(payload["validation"])]


def test_project_validation_rule_filter_is_output_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _two_program_root(tmp_path)

    code, payload = _project_document(root, capsys)
    assert code == ExitCode.FINDINGS
    rows = _validation_rows(payload)
    assert [row["code"] for row in rows] == ["SL-V016"]
    assert [row["program"] for row in rows] == ["Bad"]

    code, payload = _project_document(root, capsys, "--rule", "SL-V016")
    assert code == ExitCode.FINDINGS
    assert [row["code"] for row in _validation_rows(payload)] == ["SL-V016"]

    code, payload = _project_document(root, capsys, "--rule", "CONSECUTIVE_SEQUENCE_STEPS")
    assert code == ExitCode.FINDINGS
    assert [row["code"] for row in _validation_rows(payload)] == ["SL-V016"]

    code, payload = _project_document(root, capsys, "--rule", "SL-V019")
    assert code == ExitCode.OK
    assert payload["validation"] == []

    code, payload = _project_document(root, capsys, "--rule", "SL-V016", "--fail-on", "none")
    assert code == ExitCode.OK
    assert [row["code"] for row in _validation_rows(payload)] == ["SL-V016"]

    code, payload = _project_document(root, capsys, "--rule", "SL-V016", "--rule", "SL-V019")
    assert code == ExitCode.FINDINGS
    assert [row["code"] for row in _validation_rows(payload)] == ["SL-V016"]


def test_project_validation_target_and_of_filters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _two_program_root(tmp_path)

    code, payload = _project_document(root, capsys, "--target", "Good")
    assert code == ExitCode.OK
    assert payload["validation"] == []
    assert {
        require_json_string(require_json_object(row)["name"]) for row in require_json_list(payload["programs"])
    } == {
        "Good",
        "Bad",
    }

    code, payload = _project_document(root, capsys, "--target", "Bad")
    assert code == ExitCode.FINDINGS
    assert [row["program"] for row in _validation_rows(payload)] == ["Bad"]

    code, payload = _project_document(root, capsys, "--target", "good,bad")
    assert code == ExitCode.FINDINGS
    assert [row["program"] for row in _validation_rows(payload)] == ["Bad"]

    code, payload = _project_document(root, capsys, "--target", "Bad", "--rule", "SL-V019")
    assert code == ExitCode.OK
    assert payload["validation"] == []

    code, payload = _project_document(root, capsys, "--of", "Good")
    assert code == ExitCode.OK
    assert payload["validation"] == []

    code, payload = _project_document(root, capsys, "--of", "Bad", "--graph")
    assert code == ExitCode.FINDINGS
    assert [row["program"] for row in _validation_rows(payload)] == ["Bad"]

    code, payload = _project_document(root, capsys, "--of", "Bad", "--target", "Good")
    assert code == ExitCode.OK
    assert payload["validation"] == []


def test_project_validation_unknown_rule_and_target_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _two_program_root(tmp_path)

    assert main(["project", str(root), "--no-cache", "--workers", "1", "--rule", "SL-V999"]) == ExitCode.USAGE
    assert "unknown rule" in capsys.readouterr().err

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--rule", "DUPLICATE_VARIABLE_NAME"])
        == ExitCode.USAGE
    )
    assert "is retired" in capsys.readouterr().err

    code, payload = _project_document(root, capsys, "--target", "Nope")
    assert code == ExitCode.FINDINGS
    assert payload["validation"] == []
    findings = [require_json_object(item) for item in require_json_list(payload["findings"])]
    assert [finding["rule"] for finding in findings] == ["PROJECT_QUERY_ERROR"]

    assert main(["project", str(root), "--no-cache", "--workers", "1", "--target", ""]) == ExitCode.USAGE
    assert "--target requires" in capsys.readouterr().err


def test_project_rule_filter_does_not_hide_a_load_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Child.s", VALID_SOURCE.replace("name: Sample", "name: Child"))
    (tmp_path / "Child.l").write_bytes(b"MissingLib")

    code, payload = _project_document(tmp_path, capsys, "--rule", "SL-V016")
    assert code == ExitCode.FINDINGS
    findings = [require_json_object(item) for item in require_json_list(payload["findings"])]
    assert [finding["rule"] for finding in findings] == ["PROJECT_LOAD_ERROR"]
