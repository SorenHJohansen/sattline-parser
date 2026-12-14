"""``sattline project`` validation reporting and ``--fail-on``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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
