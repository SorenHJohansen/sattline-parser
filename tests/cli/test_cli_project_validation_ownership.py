"""Project validation rows keep source ownership across modes and filters."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser._json_types import (
    JsonObject,
    load_json_object,
    require_json_int,
    require_json_list,
    require_json_object,
    require_json_optional_int,
    require_json_string,
)
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode

from ._cli_support import write_source

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

"""

_MAIN_SOURCE = (
    _HEADER.format(name="Main")
    + """LOCALVARIABLES
   Flag: boolean := False;
SUBMODULES
   Child Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      NestedBad: MissingNestedType;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*Child*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Demo COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Init
      SEQSTEP Second
      SEQTRANSITION Tr WAIT_FOR Flag
   ENDSEQUENCE
ENDDEF (*BasePicture*);
"""
)

_LIB_SOURCE = (
    _HEADER.format(name="Lib")
    + """TYPEDEFINITIONS
   LibType = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      LibBad: MissingLibType;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*LibType*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
)


def _ownership_project(tmp_path: Path) -> tuple[Path, Path]:
    app = tmp_path / "App"
    shared = tmp_path / "Shared"
    app.mkdir()
    shared.mkdir()
    write_source(app, "Main.s", _MAIN_SOURCE)
    write_source(app, "Main.l", "Lib\n")
    write_source(shared, "Lib.s", _LIB_SOURCE)
    return app, shared


def _project_args(roots: tuple[Path, Path], *flags: str) -> list[str]:
    app, shared = roots
    return ["project", str(app), str(shared), "--targets", "Main", "--no-cache", "--workers", "1", *flags]


def _project_json(
    capsys: pytest.CaptureFixture[str],
    roots: tuple[Path, Path],
    *flags: str,
) -> tuple[int, JsonObject]:
    code = main(_project_args(roots, "--json", *flags))
    return code, load_json_object(capsys.readouterr().out)


def _project_jsonl(
    capsys: pytest.CaptureFixture[str],
    roots: tuple[Path, Path],
    *flags: str,
) -> tuple[int, JsonObject]:
    code = main(_project_args(roots, "--jsonl", *flags))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    return code, load_json_object(lines[0])


def _validation_rows(payload: JsonObject) -> list[JsonObject]:
    return [require_json_object(item) for item in require_json_list(payload["validation"])]


def _row_ownership(row: JsonObject) -> tuple[str, str, str]:
    return (
        require_json_string(row["file"]),
        require_json_string(row["library"]),
        require_json_string(row["source"]),
    )


def _row_order_key(row: JsonObject) -> tuple[str, str, int | None, int | None]:
    return (
        require_json_string(row["program"]),
        require_json_string(row["code"]),
        require_json_optional_int(row["line"]),
        require_json_optional_int(row["column"]),
    )


def _assert_expected_validation_rows(rows: list[JsonObject]) -> None:
    assert [
        (require_json_string(row["program"]), require_json_string(row["code"]), *_row_ownership(row)) for row in rows
    ] == [
        ("Lib", "SL-V020", "Lib.s", "Shared", "Shared/Lib.s"),
        ("Main", "SL-V020", "Main.s", "App", "App/Main.s"),
        ("Main", "SL-V016", "Main.s", "App", "App/Main.s"),
    ]


def test_project_validation_json_rows_carry_owning_source_identity(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    roots = _ownership_project(tmp_path)

    code, payload = _project_json(capsys, roots)

    assert code == ExitCode.FINDINGS
    rows = _validation_rows(payload)
    _assert_expected_validation_rows(rows)
    assert "MissingNestedType" in require_json_string(rows[1]["message"])
    assert require_json_int(rows[1]["line"]) > 0
    assert require_json_int(rows[1]["column"]) > 0
    for row in rows:
        assert set(row) == {"program", "code", "message", "line", "column", "file", "library", "source"}
        assert "severity" not in row


def test_project_validation_ownership_matches_inspection_rows(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    roots = _ownership_project(tmp_path)

    validation_code, validation_payload = _project_json(capsys, roots)
    inspection_code, inspection_payload = _project_json(capsys, roots, "--inspect", "definitions")

    assert validation_code == ExitCode.FINDINGS
    assert inspection_code == ExitCode.FINDINGS
    definitions = [require_json_object(item) for item in require_json_list(inspection_payload["definitions"])]
    program_definitions = {require_json_string(row["program"]): row for row in definitions if row["kind"] == "program"}
    assert set(program_definitions) == {"Lib", "Main"}
    for row in _validation_rows(validation_payload):
        definition = program_definitions[require_json_string(row["program"])]
        assert _row_ownership(row) == _row_ownership(definition)
    assert inspection_payload["validation"] == validation_payload["validation"]


@pytest.mark.parametrize(
    "flags",
    [
        (),
        ("--graph",),
        ("--inspect", "definitions"),
        ("--inspect", "instantiation"),
    ],
    ids=["programs", "graph", "definitions", "instantiation"],
)
def test_project_output_modes_keep_validation_ownership(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
) -> None:
    roots = _ownership_project(tmp_path)

    code, payload = _project_json(capsys, roots, *flags)

    assert code == ExitCode.FINDINGS
    _assert_expected_validation_rows(_validation_rows(payload))


def test_project_jsonl_validation_rows_keep_ownership(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    roots = _ownership_project(tmp_path)

    code, payload = _project_jsonl(capsys, roots, "--graph")

    assert code == ExitCode.FINDINGS
    _assert_expected_validation_rows(_validation_rows(payload))


def test_project_validation_filters_preserve_ownership_and_order(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    roots = _ownership_project(tmp_path)
    code, payload = _project_json(capsys, roots)
    assert code == ExitCode.FINDINGS
    base_rows = _validation_rows(payload)
    main_rows = [row for row in base_rows if row["program"] == "Main"]
    lib_rows = [row for row in base_rows if row["program"] == "Lib"]
    v020_rows = [row for row in base_rows if row["code"] == "SL-V020"]
    v016_rows = [row for row in base_rows if row["code"] == "SL-V016"]
    main_v020_rows = [row for row in main_rows if row["code"] == "SL-V020"]

    cases: list[tuple[tuple[str, ...], list[JsonObject], int]] = [
        (("--target", "Main"), main_rows, ExitCode.FINDINGS),
        (("--target", "Lib"), lib_rows, ExitCode.FINDINGS),
        (("--target", "main"), main_rows, ExitCode.FINDINGS),
        (("--rule", "SL-V016"), v016_rows, ExitCode.FINDINGS),
        (("--rule", "SL-V020"), v020_rows, ExitCode.FINDINGS),
        (("--rule", "SL-V019"), [], ExitCode.OK),
        (("--of", "Main", "--graph"), main_rows, ExitCode.FINDINGS),
        (("--of", "Lib", "--graph"), lib_rows, ExitCode.FINDINGS),
        (("--of", "main", "--graph"), main_rows, ExitCode.FINDINGS),
        (("--target", "Main", "--rule", "SL-V020"), main_v020_rows, ExitCode.FINDINGS),
        (("--target", "Lib", "--of", "Main"), [], ExitCode.OK),
    ]

    for flags, expected, expected_exit in cases:
        filtered_code, filtered_payload = _project_json(capsys, roots, *flags)
        filtered_rows = _validation_rows(filtered_payload)
        assert filtered_code == expected_exit
        assert filtered_rows == expected
        assert [_row_order_key(row) for row in filtered_rows] == [_row_order_key(row) for row in expected]


def test_project_validation_text_output_keeps_shape(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    roots = _ownership_project(tmp_path)
    code, payload = _project_json(capsys, roots, "--of", "Lib", "--graph")
    assert code == ExitCode.FINDINGS
    row = _validation_rows(payload)[0]

    assert main(_project_args(roots, "--of", "Lib", "--graph")) == ExitCode.FINDINGS

    expected_line = (
        f"  {require_json_string(row['code'])} {require_json_string(row['program'])} "
        f"{require_json_int(row['line'])}:{require_json_int(row['column'])}: "
        f"{require_json_string(row['message'])}"
    )
    assert capsys.readouterr().out.splitlines() == ["validation:", expected_line]
