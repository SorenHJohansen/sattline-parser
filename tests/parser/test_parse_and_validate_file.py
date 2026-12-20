"""Focused tests for the ``parse_and_validate_file`` entry point."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from lark.exceptions import UnexpectedToken

import sattline_parser
from sattline_parser import parse_and_validate, parse_and_validate_file
from sattline_parser.api import parse_and_validate_file as api_parse_and_validate_file
from sattline_parser.models.semantics import semantic_fingerprint
from sattline_parser.validation.diagnostics import DiagnosticCode

_VALID_SOURCE = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "    Counter: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "        Counter = Counter + 1;\n"
    "ENDDEF (*BasePicture*);\n"
)

_INVALID_SOURCE = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "    Counter: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "        Counter = Missing + 1;\n"
    "ENDDEF (*BasePicture*);\n"
)


@pytest.mark.parametrize("as_string", [False, True])
def test_parse_and_validate_file_matches_parse_and_validate_for_valid_source(tmp_path: Path, as_string: bool) -> None:
    source_file = tmp_path / "Valid.s"
    source_file.write_text(_VALID_SOURCE, encoding="utf-8", newline="\n")
    target: Path | str = str(source_file) if as_string else source_file

    picture, diagnostics = parse_and_validate_file(target)
    expected_picture, expected_diagnostics = parse_and_validate(_VALID_SOURCE)

    assert diagnostics == ()
    assert diagnostics == expected_diagnostics
    assert semantic_fingerprint(picture) == semantic_fingerprint(expected_picture)


def test_parse_and_validate_file_is_exported_and_forwards_debug(tmp_path: Path) -> None:
    source_file = tmp_path / "Program.s"
    source_file.write_text(_VALID_SOURCE, encoding="utf-8", newline="\n")
    events: list[str] = []

    _picture, diagnostics = parse_and_validate_file(source_file, debug=events.append)

    assert diagnostics == ()
    assert f"Parsing file: {source_file}" in events
    assert parse_and_validate_file is api_parse_and_validate_file
    assert "parse_and_validate_file" in sattline_parser.__all__
    assert sattline_parser.parse_and_validate_file is api_parse_and_validate_file


def test_parse_and_validate_file_matches_parse_and_validate_for_invalid_source(tmp_path: Path) -> None:
    source_file = tmp_path / "Invalid.s"
    source_file.write_text(_INVALID_SOURCE, encoding="utf-8", newline="\n")

    picture, diagnostics = parse_and_validate_file(source_file)
    expected_picture, expected_diagnostics = parse_and_validate(_INVALID_SOURCE)

    assert DiagnosticCode.UNDEFINED_VARIABLE in {diagnostic.code for diagnostic in diagnostics}
    assert diagnostics == expected_diagnostics
    assert semantic_fingerprint(picture) == semantic_fingerprint(expected_picture)

    _filtered_picture, filtered = parse_and_validate_file(source_file, rules=["SL-V019"])
    assert filtered == diagnostics


def test_parse_and_validate_file_logs_parse_failure_with_path(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    source_file = tmp_path / "Broken.s"
    source_file.write_text("IF X THEN", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="sattline_parser"), pytest.raises(UnexpectedToken):
        parse_and_validate_file(source_file)

    assert str(source_file) in caplog.text
