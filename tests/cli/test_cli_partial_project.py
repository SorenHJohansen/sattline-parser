from __future__ import annotations

import json
from pathlib import Path

from pytest import CaptureFixture

from sattline_parser.cli import main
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
