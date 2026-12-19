"""``sattline check --project-resolution shallow`` and its partial output."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, require_json_list, require_json_object, require_json_string
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds.check import _unresolved_finding
from sattline_parser.outcomes import OutcomeKind, OutcomeReason, ResolutionOutcome
from sattline_parser.project import ProjectUnresolvedFact

from ._cli_support import write_source

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""

_BROKEN = "this is not a SattLine program at all $$$"


def _unit(
    name: str,
    *,
    typedefs: str = "",
    locals_block: str = "",
    modulecode: str = "",
) -> str:
    return (
        _HEADER.format(name=name)
        + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
"""
        + typedefs
        + locals_block
        + """
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
"""
        + modulecode
        + """
ENDDEF (*BasePicture*);
"""
    )


_MID_SOURCE = _unit(
    "Mid",
    typedefs=(
        "TYPEDEFINITIONS\n   SensorType = RECORD DateCode_ 1\n      Value: integer := 0;\n   ENDDEF (*SensorType*);\n"
    ),
)

_MAIN_SOURCE = _unit("Main", locals_block="LOCALVARIABLES\n   Sensor: SensorType;\n")


def _shallow_root(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "libs"
    root.mkdir()
    main_path = write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Main.l", "Mid\n")
    write_source(root, "Mid.s", _MID_SOURCE)
    write_source(root, "Mid.l", "Leaf\n")
    write_source(root, "Leaf.s", _BROKEN)
    (root / "Leaf.l").write_bytes(b"\x81\n")
    return root, main_path


def _check_json(
    capsys: pytest.CaptureFixture[str],
    *arguments: str,
) -> tuple[int, JsonObject]:
    code = main(["check", *arguments, "--json"])
    payload = require_json_object(json.loads(capsys.readouterr().out))
    return code, payload


def _findings(payload: JsonObject) -> list[JsonObject]:
    return [require_json_object(item) for item in require_json_list(payload["findings"])]


def test_check_shallow_reports_partial_unresolved_with_ownership(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, main_path = _shallow_root(tmp_path)

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "shallow",
    )

    assert code == ExitCode.FINDINGS
    assert payload["schema"] == "sattline.v1.check"
    assert payload["ok"] is False
    assert payload["counts"] == {"error": 1}
    assert payload["resolution"] == "shallow"
    assert payload["partial"] is True
    assert payload["files"] == [str(main_path)]
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_UNRESOLVED"
    message = require_json_string(finding["message"])
    assert "Leaf" in message
    assert "Mid" in message
    assert "closure_gap" in message
    assert require_json_string(finding["file"]) == str((root / "Mid.s").resolve())
    assert finding["line"] is None
    assert finding["column"] is None

    [row] = [require_json_object(item) for item in require_json_list(payload["unresolved"])]
    assert row["owner"] == "MID"
    assert row["program"] == "Mid"
    assert row["library"] == root.name
    assert row["file"] == "Mid.s"
    assert row["source"] == f"{root.name}/Mid.s"
    assert row["path"] == str((root / "Mid.s").resolve())
    assert row["declared_in"] == str((root / "Mid.l").resolve())
    assert row["dependency"] == "Leaf"
    assert row["line"] == 1
    assert row["column"] == 1
    outcome = require_json_object(row["outcome"])
    assert outcome["kind"] == "unresolved"
    assert outcome["reason"] == "closure_gap"
    assert not any(finding["rule"] == "UNKNOWN_DATATYPE_NAME" for finding in _findings(payload))


def test_check_shallow_text_and_jsonl_report_partial_resolution(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, main_path = _shallow_root(tmp_path)

    assert main(["check", str(main_path), "--project-root", str(root), "--project-resolution", "shallow"]) == (
        ExitCode.FINDINGS
    )
    text = capsys.readouterr().out
    assert "Leaf" in text
    assert "closure_gap" in text
    assert "project resolution: shallow (partial); unresolved dependencies: 1" in text

    code = main(
        [
            "check",
            str(main_path),
            "--project-root",
            str(root),
            "--project-resolution",
            "shallow",
            "--jsonl",
        ]
    )
    assert code == ExitCode.FINDINGS
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    finding = require_json_object(json.loads(lines[0]))
    assert finding["rule"] == "PROJECT_UNRESOLVED"
    summary = require_json_object(json.loads(lines[1]))
    assert summary["schema"] == "sattline.v1.check"
    assert summary["summary"] is True
    assert summary["counts"] == {"error": 1}
    assert summary["files"] == [str(main_path)]
    assert summary["resolution"] == "shallow"
    assert summary["partial"] is True
    assert len(require_json_list(summary["unresolved"])) == 1

    assert (
        main(
            [
                "check",
                str(main_path),
                "--project-root",
                str(root),
                "--project-resolution",
                "shallow",
                "--jsonl",
                "--max-findings",
                "0",
            ]
        )
        == ExitCode.FINDINGS
    )
    captured = capsys.readouterr()
    assert "1 more finding(s) not shown" in captured.err
    limited_lines = captured.out.splitlines()
    assert len(limited_lines) == 1
    limited_summary = require_json_object(json.loads(limited_lines[0]))
    assert limited_summary["summary"] is True

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "shallow",
        "--rule",
        "PROJECT_UNRESOLVED",
    )
    assert code == ExitCode.FINDINGS
    assert [finding["rule"] for finding in _findings(payload)] == ["PROJECT_UNRESOLVED"]


def test_check_shallow_preserves_target_validation_finding_and_spans(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    step_source = _unit(
        "Main",
        locals_block="LOCALVARIABLES\n   Flag: boolean := False;\n",
        modulecode=(
            "ModuleCode\n"
            "SEQUENCE Demo COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "   SEQINITSTEP Init\n"
            "   SEQSTEP Second\n"
            "   SEQTRANSITION Tr WAIT_FOR Flag\n"
            "ENDSEQUENCE\n"
        ),
    )
    main_path = write_source(root, "Main.s", step_source)
    write_source(root, "Main.l", "Mid\n")
    write_source(root, "Mid.s", _MID_SOURCE)
    write_source(root, "Mid.l", "Leaf\n")
    write_source(root, "Leaf.s", _unit("Leaf"))

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "shallow",
    )

    assert code == ExitCode.FINDINGS
    first, second = _findings(payload)
    assert first["rule"] == "CONSECUTIVE_SEQUENCE_STEPS"
    assert (first["line"], first["column"]) == (16, 4)
    assert first["source_line"] == "   SEQSTEP Second"
    assert second["rule"] == "PROJECT_UNRESOLVED"
    assert payload["counts"] == {"error": 2}


def test_check_shallow_with_no_skipped_dependencies_is_clean_but_partial(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    main_path = write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Main.l", "Mid\n")
    write_source(root, "Mid.s", _MID_SOURCE)

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "shallow",
    )

    assert code == ExitCode.OK
    assert payload["ok"] is True
    assert payload["findings"] == []
    assert payload["resolution"] == "shallow"
    assert payload["partial"] is True
    assert payload["unresolved"] == []


def test_check_closure_mode_is_unchanged_and_fails_on_deep_broken_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, main_path = _shallow_root(tmp_path)

    code, payload = _check_json(capsys, str(main_path), "--project-root", str(root))
    assert code == ExitCode.FINDINGS
    assert "resolution" not in payload
    assert "partial" not in payload
    assert "unresolved" not in payload
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "closure",
    )
    assert code == ExitCode.FINDINGS
    assert "resolution" not in payload
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"


def test_check_shallow_direct_needed_failure_stays_project_load_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    main_path = write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Main.l", "Mid\n")
    write_source(root, "Mid.s", _BROKEN)

    code, payload = _check_json(
        capsys,
        str(main_path),
        "--project-root",
        str(root),
        "--project-resolution",
        "shallow",
    )

    assert code == ExitCode.FINDINGS
    assert payload["resolution"] == "shallow"
    assert payload["partial"] is True
    assert payload["unresolved"] == []
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert "Mid" in require_json_string(finding["message"])


def test_check_shallow_sarif_and_usage_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, main_path = _shallow_root(tmp_path)

    assert main(["check", str(main_path), "--project-resolution", "shallow"]) == ExitCode.USAGE
    assert "--project-resolution shallow requires --project-root" in capsys.readouterr().err
    assert (
        main(
            [
                "check",
                str(main_path),
                "--project-root",
                str(root),
                "--project-resolution",
                "deep",
            ]
        )
        == ExitCode.USAGE
    )
    capsys.readouterr()

    assert (
        main(
            [
                "check",
                str(main_path),
                "--project-root",
                str(root),
                "--project-resolution",
                "shallow",
                "--sarif",
            ]
        )
        == ExitCode.FINDINGS
    )
    sarif = require_json_object(json.loads(capsys.readouterr().out))
    runs = require_json_list(sarif["runs"])
    [run] = [require_json_object(item) for item in runs]
    results = require_json_list(run["results"])
    [result] = [require_json_object(item) for item in results]
    assert result["ruleId"] == "PROJECT_UNRESOLVED"


def test_unresolved_finding_falls_back_to_owner_file() -> None:
    outcome = ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.CLOSURE_GAP)
    with_file = ProjectUnresolvedFact(
        owner="MID",
        program="Mid",
        dependency="Leaf",
        outcome=outcome,
        file="Mid.s",
    )
    without_file = ProjectUnresolvedFact(
        owner="MID",
        program="Mid",
        dependency="Leaf",
        outcome=outcome,
    )

    assert _unresolved_finding(with_file, absolute=False).file == "Mid.s"
    assert _unresolved_finding(without_file, absolute=False).file is None
