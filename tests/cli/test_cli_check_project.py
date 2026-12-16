"""``sattline check --project-root``: validate one file in project context."""

from __future__ import annotations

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

from ._cli_support import (
    CONSECUTIVE_STEPS_SOURCE,
    PARSE_ERROR_SOURCE,
    VALID_SOURCE,
    write_coded,
    write_source,
)


def _unit_source(name: str, *, typedefs: str = "", locals_block: str = "") -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        f"{typedefs}{locals_block}"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )


def _record_project(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "libs"
    root.mkdir()
    dependency = _unit_source(
        "Dep",
        typedefs=(
            "TYPEDEFINITIONS\n"
            "   SensorType = RECORD DateCode_ 1\n"
            "      Value: integer := 0;\n"
            "   ENDDEF (*SensorType*);\n"
        ),
    )
    main_source = _unit_source(
        "Main",
        locals_block="LOCALVARIABLES\n   Sensor: SensorType;\n",
    )
    write_source(root, "Dep.s", dependency)
    main_path = write_source(root, "Main.s", main_source)
    (root / "Main.l").write_bytes(b"Dep\n")
    return root, main_path


def _check_json(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, JsonObject]:
    code = main(["check", *arguments, "--json"])
    payload = load_json_object(capsys.readouterr().out)
    return code, payload


def _findings(payload: JsonObject) -> list[JsonObject]:
    return [require_json_object(item) for item in require_json_list(payload["findings"])]


def test_check_project_root_uses_dependency_types(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root, main_path = _record_project(tmp_path)

    code, payload = _check_json(capsys, str(main_path), "--project-root", str(root))
    assert code == ExitCode.OK
    assert payload["schema"] == "sattline.v1.check"
    assert payload["findings"] == []
    assert payload["files"] == [str(main_path)]

    code, payload = _check_json(capsys, str(main_path), "--project-dir", str(root))
    assert code == ExitCode.OK
    assert payload["findings"] == []

    code, payload = _check_json(capsys, str(main_path))
    assert code == ExitCode.FINDINGS
    [finding] = _findings(payload)
    assert finding["rule"] == "UNKNOWN_DATATYPE_NAME"


def test_check_project_root_runs_strict_validation_and_rule_filter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    source = CONSECUTIVE_STEPS_SOURCE.replace("name: Sample", "name: Steps")
    steps = write_source(root, "Steps.s", source)

    code, payload = _check_json(capsys, str(steps), "--project-root", str(root))
    assert code == ExitCode.FINDINGS
    [finding] = _findings(payload)
    assert finding["rule"] == "CONSECUTIVE_SEQUENCE_STEPS"
    assert finding["file"] == str(steps)
    assert (finding["line"], finding["column"]) == (12, 4)
    assert finding["source_line"] == "   SEQSTEP Second"

    code, payload = _check_json(capsys, str(steps), "--project-root", str(root), "--rule", "SL-V016")
    assert code == ExitCode.FINDINGS
    assert [finding["rule"] for finding in _findings(payload)] == ["CONSECUTIVE_SEQUENCE_STEPS"]

    code, payload = _check_json(capsys, str(steps), "--project-root", str(root), "--rule", "SL-V019")
    assert code == ExitCode.OK
    assert payload["findings"] == []


def test_check_project_root_reports_parse_and_decode_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    broken = write_source(root, "Broken.s", PARSE_ERROR_SOURCE)

    code, payload = _check_json(capsys, str(broken), "--project-root", str(root))
    assert code == ExitCode.FINDINGS
    [finding] = _findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert "unexpected end of file" in require_json_string(finding["message"])
    assert (finding["line"], finding["column"]) == (7, 21)
    assert finding["source_line"] == "ENDDEF (*BasePicture*)"
    assert require_json_string(finding["file"]).endswith("Broken.s")

    undecodable = root / "Undecodable.s"
    undecodable.write_bytes(b"\x81")
    code, payload = _check_json(capsys, str(undecodable), "--project-root", str(root))
    assert code == ExitCode.FINDINGS
    [finding] = _findings(payload)
    assert finding["rule"] == "DECODE_ERROR"
    assert "not valid Windows-1252" in require_json_string(finding["message"])


def test_check_project_root_uses_official_mode_for_x(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_coded(root, "Official.x", VALID_SOURCE.replace("name: Sample", "name: Official"))

    code, payload = _check_json(capsys, str(root / "Official.x"), "--project-root", str(root))
    assert code == ExitCode.OK
    assert payload["findings"] == []


def test_check_project_root_handles_os_errors_and_sarif(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    source = write_source(root, "Main.s", VALID_SOURCE.replace("name: Sample", "name: Main"))

    def broken_is_file(_path: Path) -> bool:
        raise OSError(13, "denied")

    monkeypatch.setattr(Path, "is_file", broken_is_file)
    assert main(["check", str(source), "--project-root", str(root)]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err
    monkeypatch.undo()

    def broken_exists(_path: Path) -> bool:
        raise OSError(13, "denied")

    monkeypatch.setattr(Path, "exists", broken_exists)
    assert main(["check", str(source), "--project-root", str(root)]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err
    monkeypatch.undo()

    def broken_is_dir(_path: Path) -> bool:
        raise OSError(13, "denied")

    monkeypatch.setattr(Path, "is_dir", broken_is_dir)
    assert main(["check", str(source), "--project-root", str(root)]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err
    monkeypatch.undo()

    def not_a_directory(_path: Path) -> bool:
        return False

    monkeypatch.setattr(Path, "is_dir", not_a_directory)
    assert main(["check", str(source), "--project-root", str(root)]) == ExitCode.USAGE
    assert "not a directory" in capsys.readouterr().err
    monkeypatch.undo()

    assert (
        main(
            [
                "check",
                str(source),
                "--project-root",
                str(root),
                "--sarif",
            ]
        )
        == ExitCode.OK
    )
    assert "sarif" in capsys.readouterr().out.lower()


def test_check_project_root_refuses_non_file_inputs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    source = write_source(root, "Main.s", VALID_SOURCE.replace("name: Sample", "name: Main"))

    assert main(["check", "-", "--stdin-name", "Main.s", "--project-root", str(root)]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "regular file" in err
    assert "stdin" in err

    assert main(["check", str(source), str(source), "--project-root", str(root)]) == ExitCode.USAGE
    assert "exactly one" in capsys.readouterr().err

    assert main(["check", str(root), "--project-root", str(root)]) == ExitCode.USAGE
    assert "regular file" in capsys.readouterr().err

    assert main(["check", str(source), "--project-root", str(tmp_path / "Absent")]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err
