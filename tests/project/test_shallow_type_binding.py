"""Shallow resolution withholds field findings an unloaded provider could change."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest

from sattline_parser.api import parse_source_text
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project.models import SattLineProgram
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.validator import validate_moduletype_definitions

from ._support import write_file

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "project" / "shallow_binding"

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""


def _source(name: str, body: str) -> str:
    return (
        _HEADER.format(name=name)
        + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
"""
        + body
        + """
ENDDEF (*BasePicture*);
"""
    )


def _copy_fixture(tmp_path: Path) -> Path:
    root = tmp_path / "libs"
    shutil.copytree(_FIXTURE, root)
    return root


def _codes(programs: Mapping[str, SattLineProgram]) -> list[str]:
    return [diagnostic.code.name for program in programs.values() for diagnostic in program.diagnostics]


@pytest.mark.parametrize("validate", list(LoadValidation))
def test_shallow_withholds_field_type_from_unavailable_transitive_provider(validate: LoadValidation) -> None:
    shallow = SattLineProject.load_shallow([_FIXTURE], LoadMode.DRAFT, "Main", validate=validate)

    assert set(shallow.programs) == {"main", "mid"}
    assert [(fact.owner, fact.program, fact.dependency) for fact in shallow.unresolved] == [("MID", "Mid", "Leaf")]
    assert all(program.diagnostics == () for program in shallow.programs.values())

    full = SattLineProject.load([_FIXTURE], LoadMode.DRAFT, ("Main",), validate=validate)
    assert all(program.diagnostics == () for program in full.programs().values())


@pytest.mark.parametrize("validate", list(LoadValidation))
def test_shallow_suppression_does_not_hide_full_closure_definite_error(
    tmp_path: Path,
    validate: LoadValidation,
) -> None:
    root = _copy_fixture(tmp_path)
    leaf = root / "Leaf.s"
    leaf.write_text(leaf.read_text().replace("CustomFlag: boolean;", "OtherFlag: boolean;"), encoding="utf-8")

    shallow = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", validate=validate)
    assert all(program.diagnostics == () for program in shallow.programs.values())

    full = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=validate)
    full_codes = _codes(full.programs())
    if validate is LoadValidation.NONE:
        assert full_codes == []
    else:
        assert "UNDEFINED_VARIABLE" in full_codes
    shallow_codes = _codes(shallow.programs)
    assert "UNDEFINED_VARIABLE" not in shallow_codes


def test_shallow_keeps_definite_missing_field_on_target_local_record(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            """
TYPEDEFINITIONS
   LocalRec = RECORD DateCode_ 1
      Present: integer;
   ENDDEF (*LocalRec*);
LOCALVARIABLES
   Data: LocalRec;
   Out: integer;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Out = Data.Present;
      Out = Data.Missing;
""",
        ),
    )

    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    diagnostics = result.get("Main").diagnostics
    assert [diagnostic.code.name for diagnostic in diagnostics] == ["UNDEFINED_VARIABLE"]
    assert diagnostics[0].message == "Reference to undefined variable 'Data.Missing'"


def test_shallow_keeps_definite_missing_field_on_partial_units_local_record(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            """
LOCALVARIABLES
   Data: MidRec;
   Out: integer;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
""",
        ),
    )
    write_file(root, "Main.l", "Mid\n")
    write_file(
        root,
        "Mid.s",
        _source(
            "Mid",
            """
TYPEDEFINITIONS
   MidRec = RECORD DateCode_ 1
      Present: integer;
   ENDDEF (*MidRec*);
LOCALVARIABLES
   Data: MidRec;
   Out: integer;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Out = Data.Missing;
""",
        ),
    )
    write_file(root, "Mid.l", "Leaf\n")
    write_file(root, "Leaf.s", _source("Leaf", "\nModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"))

    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", validate=LoadValidation.FULL)

    mid_diagnostics = result.get("Mid").diagnostics
    assert [diagnostic.code.name for diagnostic in mid_diagnostics] == ["UNDEFINED_VARIABLE"]
    assert mid_diagnostics[0].message == "Reference to undefined variable 'Data.Missing'"


def test_shallow_withholds_external_lookup_shadowed_by_skipped_provider(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            """
LOCALVARIABLES
   p: Panel;
   x: boolean;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      x = p.Clock.CustomFlag;
""",
        ),
    )
    write_file(root, "Main.l", "Mid\nBase\n")
    write_file(
        root,
        "Mid.s",
        _source(
            "Mid",
            """
TYPEDEFINITIONS
   Panel = RECORD DateCode_ 1
      Clock: Timer;
   ENDDEF (*Panel*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
""",
        ),
    )
    write_file(root, "Mid.l", "Base\nLeaf\n")
    write_file(
        root,
        "Base.s",
        _source(
            "Base",
            """
TYPEDEFINITIONS
   Timer = RECORD DateCode_ 1
      Running: boolean;
   ENDDEF (*Timer*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
""",
        ),
    )
    write_file(
        root,
        "Leaf.s",
        _source(
            "Leaf",
            """
TYPEDEFINITIONS
   Timer = RECORD DateCode_ 1
      Running: boolean;
      CustomFlag: boolean;
   ENDDEF (*Timer*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
""",
        ),
    )

    shallow = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    assert set(shallow.programs) == {"main", "mid", "base"}
    assert all(program.diagnostics == () for program in shallow.programs.values())
    assert [(fact.owner, fact.dependency) for fact in shallow.unresolved] == [("MID", "Leaf")]

    full = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.INVOKED)
    assert all(program.diagnostics == () for program in full.programs().values())


def _validation_picture() -> BasePicture:
    return parse_source_text(
        _source(
            "Main",
            """
TYPEDEFINITIONS
   Viewer = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      p: Timer;
   LOCALVARIABLES
      Shown: boolean;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Viewer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shown = p.CustomFlag;
   ENDDEF (*Viewer*);
LOCALVARIABLES
   p: Timer;
   Shown: boolean;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shown = p.CustomFlag;
""",
        ),
        log_failures=False,
    )


def test_validate_basepicture_withholds_builtin_field_when_visibility_is_partial() -> None:
    picture = _validation_picture()

    eager = validate_basepicture(picture)
    partial = validate_basepicture(picture, unit_key="main", partial_unit_keys=["main"])

    assert [diagnostic.code.name for diagnostic in eager] == ["UNDEFINED_VARIABLE"] * 2
    assert partial == ()


def test_validate_moduletype_definitions_withholds_builtin_field_when_visibility_is_partial() -> None:
    picture = _validation_picture()

    eager = validate_moduletype_definitions(picture, picture)
    partial = validate_moduletype_definitions(picture, picture, unit_key="main", partial_unit_keys=["main"])

    assert [diagnostic.code.name for diagnostic in eager] == ["UNDEFINED_VARIABLE"]
    assert partial == ()
