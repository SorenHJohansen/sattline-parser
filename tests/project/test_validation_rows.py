"""Project validation rows carry the owning unit's source identity."""

from __future__ import annotations

from pathlib import Path

from sattline_parser.models.ast_model import BasePicture, ModuleHeader, SourceSpan
from sattline_parser.project import LoadMode, LoadValidation, SattLineProgram, SattLineProject
from sattline_parser.project.validation_rows import program_ownership, validation_rows
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode

from ._support import write_file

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


def test_program_ownership_follows_inspection_conventions(tmp_path: Path) -> None:
    with_source = SattLineProgram(
        name="Display",
        code=BasePicture(header=ModuleHeader(name="Display"), origin_file="Ignored.s", origin_lib="IgnoredLib"),
        source_path=tmp_path / "Lib" / "Actual.s",
        library="RootLib",
    )
    origin_only = SattLineProgram(
        name="Display",
        code=BasePicture(header=ModuleHeader(name="Display"), origin_file="Origin.s", origin_lib="OriginLib"),
    )
    bare = SattLineProgram(
        name="Display",
        code=BasePicture(header=ModuleHeader(name="Display")),
    )

    assert program_ownership(with_source) == ("Actual.s", "RootLib", "RootLib/Actual.s")
    assert program_ownership(origin_only) == ("Origin.s", "OriginLib", "OriginLib/Origin.s")
    assert program_ownership(bare) == ("Display", None, "Display")


def test_validation_rows_keep_existing_fields_and_add_ownership() -> None:
    span = SourceSpan(start=10, end=20, line=4, column=2)
    program = SattLineProgram(
        name="Unit",
        code=BasePicture(header=ModuleHeader(name="Unit"), origin_file="Origin.s", origin_lib="OriginLib"),
        diagnostics=(
            Diagnostic(DiagnosticCode.UNKNOWN_DATATYPE_NAME, "unknown type", span),
            Diagnostic(DiagnosticCode.CONSECUTIVE_SEQUENCE_STEPS, "consecutive steps"),
        ),
    )

    rows = validation_rows({"unit": program})

    assert rows == [
        {
            "program": "Unit",
            "code": "SL-V020",
            "message": "unknown type",
            "line": 4,
            "column": 2,
            "file": "Origin.s",
            "library": "OriginLib",
            "source": "OriginLib/Origin.s",
        },
        {
            "program": "Unit",
            "code": "SL-V016",
            "message": "consecutive steps",
            "line": None,
            "column": None,
            "file": "Origin.s",
            "library": "OriginLib",
            "source": "OriginLib/Origin.s",
        },
    ]


def test_validation_rows_attribute_program_and_library_units(tmp_path: Path) -> None:
    app = tmp_path / "App"
    shared = tmp_path / "Shared"
    app.mkdir()
    shared.mkdir()
    write_file(app, "Main.s", _MAIN_SOURCE)
    write_file(app, "Main.l", "Lib\n")
    write_file(shared, "Lib.s", _LIB_SOURCE)

    project = SattLineProject.load(
        [app, shared],
        mode=LoadMode.DRAFT,
        targets=("Main",),
        validate=LoadValidation.INVOKED,
        cache_dir=None,
    )
    rows = validation_rows(project.programs())

    assert [(row["program"], row["code"]) for row in rows] == [
        ("Lib", "SL-V020"),
        ("Main", "SL-V020"),
        ("Main", "SL-V016"),
    ]
    ownership = {
        "Lib": ("Lib.s", "Shared", "Shared/Lib.s"),
        "Main": ("Main.s", "App", "App/Main.s"),
    }
    for row in rows:
        program_name = row["program"]
        assert isinstance(program_name, str)
        file_name, library, source = ownership[program_name]
        assert (row["file"], row["library"], row["source"]) == (file_name, library, source)
    assert "MissingNestedType" in str(rows[1]["message"])

    for program in project.programs().values():
        unit_rows = [row for row in rows if row["program"] == program.name]
        assert [(row["code"], row["line"], row["column"]) for row in unit_rows] == [
            (
                diagnostic.code.value,
                None if diagnostic.span is None else diagnostic.span.line,
                None if diagnostic.span is None else diagnostic.span.column,
            )
            for diagnostic in program.diagnostics
        ]
