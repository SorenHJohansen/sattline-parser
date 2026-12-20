from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from pytest import CaptureFixture

from sattline_parser.cli import main
from sattline_parser.cli.cmds import project as project_module
from sattline_parser.project import TargetLoadResult
from tests.project.test_index import _SOURCE


def test_partial_project_keeps_successful_targets_and_reports_failures(
    tmp_path: Path, capsys: CaptureFixture[str]
) -> None:
    (tmp_path / "Good.s").write_text(_SOURCE, encoding="cp1252")
    (tmp_path / "Bad.s").write_text("this is not SattLine", encoding="cp1252")
    code = main(["project", str(tmp_path), "--partial", "--json", "--no-cache", "--workers", "1"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["schema"] == "sattline.v1.project.partial"
    assert payload["status"] == "partial"
    by_target = {row["target"]: row for row in payload["targets"]}
    assert by_target["Good"]["ok"] is True
    assert by_target["Good"]["programs"]
    assert by_target["Bad"]["ok"] is False


def test_partial_project_rejects_inspection_output(tmp_path: Path, capsys: CaptureFixture[str]) -> None:
    (tmp_path / "Good.s").write_text(_SOURCE, encoding="cp1252")
    assert main(["project", str(tmp_path), "--partial", "--graph"]) == 2
    assert "--partial supports only the project summary" in capsys.readouterr().err


def test_partial_project_text_reports_each_target(tmp_path: Path, capsys: CaptureFixture[str]) -> None:
    (tmp_path / "Good.s").write_text(_SOURCE, encoding="cp1252")
    (tmp_path / "Bad.s").write_text("this is not SattLine", encoding="cp1252")
    code = main(["project", str(tmp_path), "--partial", "--no-cache", "--workers", "1"])
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert any(line.startswith("Good: ok programs=") for line in lines)
    assert any(line.startswith("Bad: failed ") for line in lines)
    assert lines[-1] == "targets: 2"


def test_partial_project_text_reports_unknown_error_for_an_incomplete_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: CaptureFixture[str],
) -> None:
    del tmp_path

    def incomplete_results(_args: argparse.Namespace) -> dict[str, TargetLoadResult]:
        return {"Ghost": TargetLoadResult(target="Ghost")}

    monkeypatch.setattr(project_module, "load_project_many", incomplete_results)
    code = main(["project", "Root", "--partial", "--no-cache", "--workers", "1"])
    assert code == 1
    assert capsys.readouterr().out.splitlines() == ["Ghost: failed unknown error", "targets: 1"]
