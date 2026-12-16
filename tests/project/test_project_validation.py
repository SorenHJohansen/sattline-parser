"""Project load validation, provenance, datecodes, and cycles."""

from __future__ import annotations

import pickle
from collections.abc import Sequence
from pathlib import Path

import pytest

from sattline_parser.api import parse_source_text
from sattline_parser.models.ast_model import DataType
from sattline_parser.project import (
    DependencyCycleError,
    DependencyNotFoundError,
    LoadMode,
    LoadValidation,
    ModuleTypeCycleError,
    SattLineProject,
    invoked_moduletypes,
    lookup_dependencies_from_programs,
    moduletype_resolver,
)
from sattline_parser.project import scope as scope_module
from sattline_parser.project._cycles import cycle_key, dependency_cycles, first_cycle
from sattline_parser.project.loader import ProjectLoader
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.resolution import dependency_entries_from_programs
from sattline_parser.project.scope import ProjectValidator

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: {name}\"
"""


def _source(
    name: str,
    *,
    typedefs: str = "",
    locals_block: str = "",
    body: str = "",
    module_code: str = "",
) -> str:
    return (
        _HEADER.format(name=name)
        + f"""
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
{typedefs}{locals_block}{body}
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
{module_code}ENDDEF (*BasePicture*);
"""
    )


def _load(
    root: Path,
    target: str,
    *,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=(target,),
        validate=validate,
    )


def test_project_validator_validation_owner_hooks_cover_fallback_paths(tmp_path: Path) -> None:
    source = _source(
        "Main",
        typedefs=("TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Rec*);\n"),
    )
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(source, log_failures=False),
        source_path=tmp_path / "Main.s",
    )
    ghost = SattLineProgram(name="Ghost", code=parse_source_text(_source("Ghost"), log_failures=False))
    registry = {"main": program, "ghost": ghost}

    validator = ProjectValidator(
        validate=LoadValidation.FULL,
        registry=registry,
        resolved_dependencies={"main": (), "ghost": ()},
        target_plan_keys={"main"},
        lookup_dependencies={"main": (), "ghost": ()},
        dependency_entries=dependency_entries_from_programs(registry),
    )
    owner_of, record_resolver = validator._validation_owner_hooks("main")
    local = program.code.datatype_defs[0]
    assert owner_of(local, True) == ("unit", "main", None)
    mapped = DataType(name="Mapped", description=None, datecode=None, origin_file="Main.s")
    assert owner_of(mapped, False) == ("unit", "main", None)
    external = DataType(name="External", description=None, datecode=None, origin_file="Other.s")
    assert owner_of(external, False) == ("external", "Other.s", None)
    assert record_resolver("Rec", ("external", "Other.s", None)) is None
    assert record_resolver("Missing", ("unit", "main", None)) is None
    record = record_resolver("Rec", ("unit", "main", None))
    assert record is not None
    assert record_resolver("Rec", ("unit", "main", None)) is record


def test_load_populates_library_resolved_base_and_origin(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    project = _load(root, "Main")
    program = project.get("Main")
    assert program.library == "libs"
    assert program.resolved_base == root.resolve()
    assert program.code.origin_file == "Main.s"
    assert program.code.origin_lib == "libs"
    assert project.libraries() == ("libs",)


def test_load_shadows_a_later_library_with_the_same_name(tmp_path: Path) -> None:
    """One library per name: a later root of the same name is not in the path."""
    first = tmp_path / "one" / "libs"
    second = tmp_path / "two" / "libs"
    write_file(first, "Alpha.s", _source("Alpha"))
    write_file(second, "Beta.s", _source("Beta"))

    project = SattLineProject.load(
        [first, second],
        mode=LoadMode.DRAFT,
        targets=("Alpha",),
        cache_dir=None,
    )

    assert project.libraries() == ("libs",)
    assert project.get("Alpha").library == "libs"
    assert "Beta" not in project


def test_a_target_from_a_shadowed_library_is_not_found(tmp_path: Path) -> None:
    first = tmp_path / "one" / "libs"
    second = tmp_path / "two" / "libs"
    write_file(first, "Alpha.s", _source("Alpha"))
    write_file(second, "Beta.s", _source("Beta"))

    with pytest.raises(DependencyNotFoundError, match="missing code file for 'Beta'"):
        SattLineProject.load(
            [first, second],
            mode=LoadMode.DRAFT,
            targets=("Beta",),
            cache_dir=None,
        )


def test_load_reports_local_validation_findings(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Main.s", _source("Main", locals_block="LOCALVARIABLES\n   Bad: NotAType;\n"))
    program = _load(root, "Main").get("Main")
    assert [diagnostic.code.value for diagnostic in program.diagnostics] == ["SL-V020"]


def test_load_with_validation_none_reports_type_bindings(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Main.s", _source("Main", locals_block="LOCALVARIABLES\n   Bad: NotAType;\n"))
    program = _load(root, "Main", validate=LoadValidation.NONE).get("Main")
    assert [diagnostic.code.value for diagnostic in program.diagnostics] == ["SL-V020"]


def test_external_datatypes_are_visible_to_dependents(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Dep.s",
        _source(
            "Dep",
            typedefs=(
                "TYPEDEFINITIONS\n"
                "   SensorType = RECORD DateCode_ 1\n"
                "      RawValue: real := 0.0;\n"
                "      Valid: boolean := False;\n"
                "   ENDDEF\n"
                "    (*SensorType*);\n"
            ),
        ),
    )
    write_file(root, "Main.s", _source("Main", locals_block="LOCALVARIABLES\n   Sensor: SensorType;\n"))
    write_file(root, "Main.l", "Dep\n")
    program = _load(root, "Main").get("Main")
    assert program.diagnostics == ()


def test_instance_may_omit_every_parameter_mapping(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    moduletype = (
        "TYPEDEFINITIONS\n"
        "   ControllerType = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Setpoint: real := 0.0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ControllerType*);\n"
    )
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : ControllerType;\n"
    write_file(root, "Main.s", _source("Main", typedefs=moduletype, body=body))
    program = _load(root, "Main").get("Main")
    assert program.diagnostics == ()


def test_external_typedef_parameter_mapping_target_is_checked(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    records = "TYPEDEFINITIONS\n   RecType = RECORD DateCode_ 1\n      Value: integer := 0;\n   ENDDEF (*RecType*);\n"
    moduletype = (
        "TYPEDEFINITIONS\n"
        "   ChildType = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Param: RecType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ChildType*);\n"
    )
    write_file(root, "Dep.s", _source("Dep", typedefs=records + moduletype))
    body = (
        "SUBMODULES\n"
        "   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : ChildType (\n"
        '      Param => "not an integer");\n'
    )
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "Dep\n")
    diagnostics = _load(root, "Main").get("Main").diagnostics
    assert [diagnostic.code.value for diagnostic in diagnostics] == ["SL-V050"]
    assert "Param" in diagnostics[0].message


def test_external_record_fields_belong_to_the_defining_program(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    broken_record = (
        "TYPEDEFINITIONS\n"
        "   BrokenRecord = RECORD DateCode_ 1\n"
        "      BadField: MissingFieldType := 0;\n"
        "   ENDDEF (*BrokenRecord*);\n"
    )
    write_file(root, "Dep.s", _source("Dep", typedefs=broken_record))
    write_file(root, "Main.s", _source("Main", locals_block="LOCALVARIABLES\n   Sensor: BrokenRecord;\n"))
    write_file(root, "Main.l", "Dep\n")
    for scope in LoadValidation:
        project = _load(root, "Main", validate=scope)
        assert project.get("Main").diagnostics == ()
        diagnostics = project.get("Dep").diagnostics
        assert len(diagnostics) == 1
        assert "MissingFieldType" in diagnostics[0].message


def test_external_record_field_type_resolves_in_defining_unit_visibility(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Core.s",
        _source(
            "Core",
            typedefs=(
                "TYPEDEFINITIONS\n"
                "   ColoursType = RECORD DateCode_ 1\n"
                "      CustomColour: integer := 0;\n"
                "   ENDDEF (*ColoursType*);\n"
            ),
        ),
    )
    write_file(
        root,
        "Mid.s",
        _source(
            "Mid",
            typedefs=(
                "TYPEDEFINITIONS\n"
                "   OuterType = RECORD DateCode_ 1\n"
                "      Palette: ColoursType;\n"
                "   ENDDEF (*OuterType*);\n"
            ),
        ),
    )
    write_file(root, "Mid.l", "Core\n")
    write_file(
        root,
        "App.s",
        _source(
            "App",
            locals_block="LOCALVARIABLES\n   Item: OuterType;\n   Sink: integer := 0;\n",
            module_code=("ModuleCode\n   EQUATIONBLOCK Main :\n      Sink = Item.Palette.CustomColour;\n"),
        ),
    )
    write_file(root, "App.l", "Mid\n")

    project = _load(root, "App")

    assert project.get("App").diagnostics == ()


def test_visible_definitions_come_from_direct_dependencies(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    hidden_type = (
        "TYPEDEFINITIONS\n   HiddenType = RECORD DateCode_ 1\n      Value: integer := 0;\n   ENDDEF (*HiddenType*);\n"
    )
    write_file(root, "Other.s", _source("Other", typedefs=hidden_type))
    write_file(root, "Main.s", _source("Main", locals_block="LOCALVARIABLES\n   Value: HiddenType;\n"))
    project = SattLineProject.load([root], mode=LoadMode.DRAFT, targets=("Other", "Main"))
    assert project.get("Other").diagnostics == ()
    assert [diagnostic.code.value for diagnostic in project.get("Main").diagnostics] == ["SL-V020"]


def test_invoked_validation_limits_dependencies_to_used_moduletypes(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    library_types = (
        "TYPEDEFINITIONS\n"
        "   UsedType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadUsed: MissingUsedType;\n"
        "   SUBMODULES\n"
        "      Deep Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : DeepType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*UsedType*);\n"
        "   UnusedType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadUnused: MissingUnusedType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*UnusedType*);\n"
        "   DeepType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadDeep: MissingDeepType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*DeepType*);\n"
    )
    own_type = (
        "TYPEDEFINITIONS\n"
        "   OwnType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadOwn: MissingOwnType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*OwnType*);\n"
    )
    other_types = (
        "TYPEDEFINITIONS\n"
        "   OnlyUnused = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadOnlyUnused: MissingOtherType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*OnlyUnused*);\n"
    )
    body = (
        "SUBMODULES\n"
        "   Used Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : UsedType;\n"
        "   UsedAgain Invocation ( 0.6 , 0.1 , 0.0 , 0.4 , 0.4 ) : UsedType;\n"
    )
    write_file(root, "Lib.s", _source("Lib", typedefs=library_types))
    write_file(root, "Other.s", _source("Other", typedefs=other_types))
    write_file(root, "Main.s", _source("Main", typedefs=own_type, body=body))
    write_file(root, "Main.l", "Lib\nOther\n")

    full = _load(root, "Main", validate=LoadValidation.FULL)
    full_library = " ".join(d.message for d in full.get("Lib").diagnostics)
    assert "MissingUsedType" in full_library
    assert "MissingUnusedType" in full_library
    assert "MissingDeepType" in full_library
    assert "MissingOtherType" in " ".join(d.message for d in full.get("Other").diagnostics)

    invoked = _load(root, "Main", validate=LoadValidation.INVOKED)
    invoked_library = " ".join(d.message for d in invoked.get("Lib").diagnostics)
    assert "MissingUsedType" in invoked_library
    assert "MissingDeepType" in invoked_library
    assert "MissingUnusedType" in invoked_library
    assert "MissingOtherType" in " ".join(d.message for d in invoked.get("Other").diagnostics)
    assert len(invoked.get("Lib").diagnostics) == 3
    assert "MissingOwnType" in " ".join(d.message for d in invoked.get("Main").diagnostics)


@pytest.mark.parametrize("scope", list(LoadValidation))
def test_all_scopes_bind_unused_declarations_in_their_own_closure(tmp_path: Path, scope: LoadValidation) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    types = (
        "TYPEDEFINITIONS\n"
        "   BrokenRecord = RECORD DateCode_ 1\n"
        "      Field: MissingRecord;\n"
        "   ENDDEF (*BrokenRecord*);\n"
        "TYPEDEFINITIONS\n"
        "   UnusedType = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Param: MissingParam;\n"
        "   LOCALVARIABLES\n"
        "      Local: MissingLocal;\n"
        "   SUBMODULES\n"
        "      Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MissingModule;\n"
        "      Nested Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 1 (Frame_Module)\n"
        "      LOCALVARIABLES\n"
        "         NestedLocal: MissingNested;\n"
        "         Typo: intege;\n"
        "      ModuleDef\n"
        "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "      ENDDEF (*Nested*);\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*UnusedType*);\n"
    )
    # Main owns a matching type, but dependencies cannot see their consumer.
    main_types = (
        "TYPEDEFINITIONS\n   MissingLocal = RECORD DateCode_ 1\n      Field: integer;\n   ENDDEF (*MissingLocal*);\n"
    )
    write_file(root, "Lib.s", _source("Lib", typedefs=types))
    write_file(root, "Main.s", _source("Main", typedefs=main_types))
    write_file(root, "Main.l", "Lib\n")

    project = _load(root, "Main", validate=scope)
    assert project.get("Main").diagnostics == ()
    findings = project.get("Lib").diagnostics
    assert sorted(d.code.value for d in findings) == [
        "SL-V018",
        "SL-V020",
        "SL-V020",
        "SL-V020",
        "SL-V020",
        "SL-V058",
    ]
    assert all(
        any(name in d.message for d in findings)
        for name in ("MissingRecord", "MissingParam", "MissingLocal", "MissingModule", "MissingNested", "intege")
    )
    assert all(d.span is not None for d in findings)


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        (LoadValidation.NONE, set[str]()),
        (LoadValidation.INVOKED, {"Used", "Deep"}),
        (LoadValidation.FULL, {"Used", "Deep", "Unused"}),
    ],
)
def test_executable_findings_follow_invocation_scope(tmp_path: Path, scope: LoadValidation, expected: set[str]) -> None:
    root = tmp_path / "libs"
    root.mkdir()

    def definition(name: str, child: str = "") -> str:
        nested = f"   SUBMODULES\n      Next Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : {child};\n" if child else ""
        return (
            f"   {name}Type = MODULEDEFINITION DateCode_ 1\n"
            "   LOCALVARIABLES\n      Value: integer;\n"
            f"{nested}   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            f"      Value = Missing{name};\n"
            f"   ENDDEF (*{name}Type*);\n"
        )

    typedefs = "TYPEDEFINITIONS\n" + definition("Used", "DeepType") + definition("Deep") + definition("Unused")
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : UsedType;\n"
    write_file(root, "Lib.s", _source("Lib", typedefs=typedefs))
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "Lib\n")

    project = _load(root, "Main", validate=scope)
    findings = project.get("Lib").diagnostics
    assert {
        name for name in ("Used", "Deep", "Unused") if any(f"Missing{name}" in d.message for d in findings)
    } == expected


@pytest.mark.parametrize("scope", list(LoadValidation))
def test_only_type_bindings_are_unconditional(tmp_path: Path, scope: LoadValidation) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = (
        "TYPEDEFINITIONS\n"
        "   ChildType = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n      P: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ChildType*);\n"
    )
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : ChildType (P => 0, P => 1);\n"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib", typedefs=typedefs, locals_block="LOCALVARIABLES\n   Saved: integer OpSave State := 0;\n", body=body
        ),
    )
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")

    project = _load(root, "Main", validate=scope)
    codes = {d.code.value for d in project.get("Lib").diagnostics}
    if scope is LoadValidation.FULL:
        assert codes == {"SL-V031", "SL-V049"}
    else:
        assert codes == set()


def test_invoked_module_does_not_validate_dependency_records_or_base_parameters(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = (
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      BadField: integer OpSave State := 2147483648;\n"
        "      ExtraLongRecordFieldName: integer;\n"
        "   ENDDEF (*Rec*);\n"
        "TYPEDEFINITIONS\n"
        "   UsedType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      BadUsed: integer OpSave State;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*UsedType*);\n"
    )
    lib = _source("Lib", typedefs=typedefs).replace(
        "ModuleDef\nClippingBounds",
        "MODULEPARAMETERS\n   BadParam: integer OpSave State;\n"
        "   ExtraLongParameterName: integer;\nModuleDef\nClippingBounds",
    )
    write_file(root, "Lib.s", lib)
    write_file(
        root,
        "Main.s",
        _source("Main", body="SUBMODULES\n   Child Invocation (0.1, 0.1, 0.0, 0.4, 0.4) : UsedType;\n"),
    )
    write_file(root, "Main.l", "Lib\n")

    invoked = _load(root, "Main", validate=LoadValidation.INVOKED)
    invoked_findings = invoked.get("Lib").diagnostics
    assert [d.code.value for d in invoked_findings] == ["SL-V031"]
    assert "BadUsed" in invoked_findings[0].message
    full = _load(root, "Main", validate=LoadValidation.FULL)
    findings = [d for d in full.get("Lib").diagnostics if d.code.value == "SL-V031"]
    assert len(findings) == 3
    assert all(any(name in d.message for d in findings) for name in ("BadField", "BadParam", "BadUsed"))
    assert sum(d.code.value == "SL-V038" for d in full.get("Lib").diagnostics) == 2
    assert sum(d.code.value == "SL-V059" for d in full.get("Lib").diagnostics) == 1


@pytest.mark.parametrize("scope", [LoadValidation.INVOKED, LoadValidation.FULL])
def test_invoked_module_keeps_local_record_shapes_and_duplicate_ambiguity(
    tmp_path: Path, scope: LoadValidation
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    fallback = "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Rec*);\n"
    records = (
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n      Value: boolean;\n   ENDDEF (*Rec*);\n"
        "   BooleanSignal = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*BooleanSignal*);\n"
        "   Ambiguous = RECORD DateCode_ 1\n      Value: boolean;\n   ENDDEF (*Ambiguous*);\n"
        "   Ambiguous = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Ambiguous*);\n"
        "TYPEDEFINITIONS\n"
        "   UsedType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n      Local: Rec;\n      Unknown: Ambiguous;\n      Builtin: BooleanSignal;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Local.Value = 1;\n"
        "      Builtin.Value = 1;\n"
        "      Unknown.Value = 1;\n"
        "      Unknown.Missing = 1;\n"
        "   ENDDEF (*UsedType*);\n"
    )
    write_file(root, "Fallback.s", _source("Fallback", typedefs=fallback))
    write_file(root, "Lib.s", _source("Lib", typedefs=records))
    write_file(root, "Lib.l", "Fallback\n")
    write_file(
        root,
        "Main.s",
        _source("Main", body="SUBMODULES\n   Child Invocation (0.1, 0.1, 0.0, 0.4, 0.4) : UsedType;\n"),
    )
    write_file(root, "Main.l", "Lib\n")

    findings = _load(root, "Main", validate=scope).get("Lib").diagnostics
    # The local Rec wins over the dependency shape and the local BooleanSignal
    # wins over the builtin transcription, so only Local.Value is a mismatch.
    # Ambiguous stays unproven and reports nothing.
    expected = ["SL-V001", "SL-V029"] if scope is LoadValidation.FULL else ["SL-V029"]
    assert [d.code.value for d in findings] == expected
    mismatch = next(d for d in findings if d.code.value == "SL-V029")
    assert "Local.Value" in mismatch.message


def test_datecode_conflict_is_reported_within_one_unit(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    definition = (
        "   ControllerType = MODULEDEFINITION DateCode_ {datecode}\n"
        "   MODULEPARAMETERS\n"
        "      Setpoint: real := 0.0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ControllerType*);\n"
    )
    write_file(
        root,
        "Main.s",
        _source("Main", typedefs="TYPEDEFINITIONS\n" + definition.format(datecode=1) + definition.format(datecode=2)),
    )
    program = _load(root, "Main").get("Main")
    conflicts = [diagnostic for diagnostic in program.diagnostics if diagnostic.code.value == "SL-V057"]
    assert len(conflicts) == 1
    assert "libs/Main.s" in conflicts[0].message
    assert "1 in libs/Main.s" in conflicts[0].message
    assert "2 in libs/Main.s" in conflicts[0].message


def test_a_program_declaration_shadows_a_dependency_version(tmp_path: Path) -> None:
    """A program's own declaration wins over a same-named dependency one."""
    root = tmp_path / "libs"
    root.mkdir()
    definition = (
        "TYPEDEFINITIONS\n"
        "   ControllerType = MODULEDEFINITION DateCode_ {datecode}\n"
        "   MODULEPARAMETERS\n"
        "      Setpoint: real := 0.0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ControllerType*);\n"
    )
    write_file(root, "Dep.s", _source("Dep", typedefs=definition.format(datecode=1)))
    write_file(root, "Main.s", _source("Main", typedefs=definition.format(datecode=2)))
    write_file(root, "Main.l", "Dep\n")

    project = _load(root, "Main")

    assert [d.code.value for d in project.get("Main").diagnostics] == []
    assert [d.code.value for d in project.get("Dep").diagnostics] == []


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        (LoadValidation.NONE, set[str]()),
        (LoadValidation.INVOKED, set[str]()),
        (LoadValidation.FULL, {"Middle"}),
    ],
)
def test_datecode_scope_is_unchanged(tmp_path: Path, scope: LoadValidation, expected: set[str]) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    definition = "   Shared = RECORD DateCode_ {datecode}\n      Field: integer;\n   ENDDEF (*Shared*);\n"
    write_file(
        root,
        "Middle.s",
        _source("Middle", typedefs="TYPEDEFINITIONS\n" + definition.format(datecode=1) + definition.format(datecode=2)),
    )
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Middle\n")

    project = _load(root, "Main", validate=scope)
    assert {
        name for name in ("Middle", "Main") if any(d.code.value == "SL-V057" for d in project.get(name).diagnostics)
    } == expected


def test_a_duplicate_datecode_is_not_a_conflict(tmp_path: Path) -> None:
    """Two declarations at one datecode do not conflict, but duplicates still report."""
    root = tmp_path / "libs"
    root.mkdir()
    record = "   SensorType = RECORD DateCode_ 1\n      RawValue: real := 0.0;\n   ENDDEF\n    (*SensorType*);\n"
    write_file(root, "Main.s", _source("Main", typedefs="TYPEDEFINITIONS\n" + record + record))

    program = _load(root, "Main").get("Main")

    assert [d.code.value for d in program.diagnostics] == ["SL-V001"]


def test_a_declaration_without_a_datecode_is_not_compared(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    record = "   SensorType = RECORD\n      RawValue: real := 0.0;\n   ENDDEF (*SensorType*);\n"
    write_file(root, "Main.s", _source("Main", typedefs="TYPEDEFINITIONS\n" + record + record))

    program = _load(root, "Main").get("Main")

    assert [d.code.value for d in program.diagnostics] == ["SL-V001"]


def test_invoked_validation_stays_inside_the_referencing_closure(tmp_path: Path) -> None:
    """Bindings in an unrelated dependency still belong to that dependency.

    ``Main`` depends on ``A`` and invokes ``SharedType``. ``B`` also defines
    ``SharedType`` but is loaded only through ``Other``, which invokes nothing.
    The reference in ``Main`` must resolve to ``A``, never to ``B``.
    """
    root = tmp_path / "libs"
    root.mkdir()
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SharedType;\n"
    shared = (
        "TYPEDEFINITIONS\n"
        "   SharedType = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      {local}: MissingType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*SharedType*);\n"
    )
    write_file(root, "A.s", _source("A", typedefs=shared.format(local="BadInA")))
    write_file(root, "B.s", _source("B", typedefs=shared.format(local="BadInB")))
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "A\n")
    write_file(root, "Other.s", _source("Other"))
    write_file(root, "Other.l", "B\n")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main", "Other"),
        validate=LoadValidation.INVOKED,
    )

    assert project.get("Main").diagnostics == ()
    assert "MissingType" in " ".join(d.message for d in project.get("A").diagnostics)
    assert "MissingType" in " ".join(d.message for d in project.get("B").diagnostics)


def test_a_dependency_version_is_not_a_conflict(tmp_path: Path) -> None:
    """A sibling program's declaration, and a dependency's, both stay silent.

    Unit libraries load dozens of independent programs that each declare their
    own local module types; those copies must not be compared with each other,
    and a dependency's version is shadowed by the declaring program's own.
    """
    root = tmp_path / "libs"
    root.mkdir()
    definition = (
        "TYPEDEFINITIONS\n"
        "   ControllerType = MODULEDEFINITION DateCode_ {datecode}\n"
        "   MODULEPARAMETERS\n"
        "      Setpoint: real := 0.0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ControllerType*);\n"
    )
    write_file(root, "Unrelated.s", _source("Unrelated", typedefs=definition.format(datecode=1)))
    write_file(root, "Dep.s", _source("Dep", typedefs=definition.format(datecode=2)))
    write_file(root, "Main.s", _source("Main", typedefs=definition.format(datecode=3)))
    write_file(root, "Main.l", "Dep\n")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Unrelated", "Main"),
    )
    codes = {
        program.name: [diagnostic.code.value for diagnostic in program.diagnostics]
        for program in project.programs().values()
    }
    assert codes["Unrelated"] == []
    assert codes["Dep"] == []
    assert codes["Main"] == []


def test_dependency_cycle_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "A.s", _source("A"))
    write_file(root, "B.s", _source("B"))
    write_file(root, "A.l", "B\n")
    write_file(root, "B.l", "A\n")
    with pytest.raises(DependencyCycleError) as excinfo:
        _load(root, "A")
    assert excinfo.value.cycle == ("a", "b", "a")
    assert "dependency cycle: a -> b -> a" in str(excinfo.value)


def test_dependency_cycle_is_canonical_for_a_three_node_cycle(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "A.s", _source("A"))
    write_file(root, "B.s", _source("B"))
    write_file(root, "C.s", _source("C"))
    write_file(root, "A.l", "B\n")
    write_file(root, "B.l", "C\n")
    write_file(root, "C.l", "A\n")
    with pytest.raises(DependencyCycleError) as excinfo:
        _load(root, "B")
    assert excinfo.value.cycle == ("a", "b", "c", "a")


def test_dependency_cycle_is_structural_even_when_a_source_is_unparseable(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "A.s", "not SattLine\n")
    write_file(root, "B.s", "not SattLine\n")
    write_file(root, "A.l", "B\n")
    write_file(root, "B.l", "A\n")

    with pytest.raises(DependencyCycleError):
        SattLineProject.load(
            [root],
            mode=LoadMode.DRAFT,
            targets=("A", "B"),
            validate=LoadValidation.NONE,
        )


def test_official_sidecar_cycle_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "A.x", _source("A"))
    write_file(root, "B.x", _source("B"))
    write_file(root, "A.z", "B\n")
    write_file(root, "B.z", "A\n")
    with pytest.raises(DependencyCycleError):
        SattLineProject.load([root], mode=LoadMode.OFFICIAL, targets=("A",))


def _moduletype(name: str, *, instantiates: str | None = None, private: bool = False) -> str:
    marker = "PRIVATE_ " if private else ""
    submodules = ""
    if instantiates is not None:
        submodules = (
            "   SUBMODULES\n"
            "      Child Invocation\n"
            "         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4\n"
            f"          ) : {instantiates};\n"
        )
    return (
        f"   {name} = {marker}MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      Value: integer := 0;\n"
        f"{submodules}"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{name}*);\n"
    )


def _moduletype_calling(name: str, *children: str) -> str:
    lines = [f"   {name} = MODULEDEFINITION DateCode_ 1", "   SUBMODULES"]
    for index, child in enumerate(children):
        lines.extend(
            [
                f"      Child{index} Invocation",
                "         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4",
                f"          ) : {child};",
            ]
        )
    lines.extend(
        [
            "   ModuleDef",
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            f"   ENDDEF (*{name}*);",
        ]
    )
    return "\n".join(lines) + "\n"


def _typedefinitions(*moduletypes: str) -> str:
    return "TYPEDEFINITIONS\n" + "".join(moduletypes)


def test_moduletype_that_instantiates_itself_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = _typedefinitions(_moduletype("LoopType", instantiates="LoopType"))
    write_file(root, "Main.s", _source("Main", typedefs=typedefs))
    with pytest.raises(ModuleTypeCycleError) as excinfo:
        _load(root, "Main")
    assert excinfo.value.cycle == ("LoopType", "LoopType")
    assert "module type instantiates itself recursively: LoopType -> LoopType" in str(excinfo.value)


def test_mutually_recursive_moduletypes_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = _typedefinitions(
        _moduletype("AType", instantiates="BType"),
        _moduletype("BType", instantiates="AType"),
    )
    write_file(root, "Main.s", _source("Main", typedefs=typedefs))
    with pytest.raises(ModuleTypeCycleError) as excinfo:
        _load(root, "Main")
    assert excinfo.value.cycle == ("AType", "BType", "AType")


def test_a_reference_outside_the_referencing_unit_closure_is_not_a_cycle(tmp_path: Path) -> None:
    """Each definition binds inside its own closure, so B cannot reach A's type.

    ``A`` declares ``AType`` instantiating ``BType`` and depends on ``B``, which
    declares ``BType`` instantiating ``AType``. ``B`` cannot see ``A``, so its
    reference resolves to nothing and is a missing name to validation, not a
    recursion: only the checked unit's closure is searched, and B is the only
    unit in B's closure. A genuine cycle needs both definitions to see each
    other, which the dependency planner would already reject as a cycle.
    """
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "A.s",
        _source("A", typedefs=_typedefinitions(_moduletype("AType", instantiates="BType"))),
    )
    write_file(
        root,
        "B.s",
        _source("B", typedefs=_typedefinitions(_moduletype("BType", instantiates="AType"))),
    )
    write_file(root, "A.l", "B\n")

    project = _load(root, "A")

    assert set(project.programs()) == {"a", "b"}


def test_a_wrapper_may_reuse_a_dependency_type_name_from_another_library(tmp_path: Path) -> None:
    """Base's ``Motor`` reference binds in Base's closure, never the wrapper's.

    ``Wrapper`` defines its own ``Motor`` around ``Base.Valve``. ``Base``
    instantiates ``Motor`` from ``MotorLib``. Resolving Base's reference against
    the checked unit's closure would bind it to Wrapper's ``Motor`` and report a
    cycle that no file declares; resolving it against Base's own closure binds it
    to ``MotorLib.Motor`` and the wrapper loads.
    """
    root = tmp_path / "libs"
    root.mkdir()
    write_file(
        root,
        "Wrapper.s",
        _source("Wrapper", typedefs=_typedefinitions(_moduletype("Motor", instantiates="Valve"))),
    )
    write_file(root, "Wrapper.l", "Base\n")
    write_file(
        root,
        "Base.s",
        _source("Base", typedefs=_typedefinitions(_moduletype("Valve", instantiates="Motor"))),
    )
    write_file(root, "Base.l", "MotorLib\n")
    write_file(root, "MotorLib.s", _source("MotorLib", typedefs=_typedefinitions(_moduletype("Motor"))))

    project = _load(root, "Wrapper")

    assert set(project.programs()) == {"wrapper", "base", "motorlib"}
    assert project.dependencies_of("Wrapper") == ("Base",)
    assert project.dependencies_of("Base") == ("MotorLib",)


def test_moduletype_cycle_is_structural(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = _typedefinitions(_moduletype("LoopType", instantiates="LoopType"))
    write_file(root, "Main.s", _source("Main", typedefs=typedefs))
    with pytest.raises(ModuleTypeCycleError):
        _load(root, "Main")


def test_uninvoked_recursive_moduletype_in_a_dependency_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Main.s", _source("Main"))
    typedefs = _typedefinitions(_moduletype("LoopType", instantiates="LoopType"))
    write_file(root, "Dep.s", _source("Dep", typedefs=typedefs))
    write_file(root, "Main.l", "Dep\n")
    with pytest.raises(ModuleTypeCycleError):
        _load(root, "Main")


def test_acyclic_moduletype_instances_load(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = _typedefinitions(
        _moduletype("Outer", instantiates="Inner"),
        _moduletype("Inner"),
    )
    write_file(root, "Main.s", _source("Main", typedefs=typedefs))
    project = _load(root, "Main")
    assert tuple(project.programs()) == ("main",)
    assert project.cycles() == ()


def _diamond_root(tmp_path: Path) -> Path:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Base.s", _source("Base", typedefs=_typedefinitions(_moduletype("BaseType"))))
    write_file(
        root,
        "Left.s",
        _source("Left", typedefs=_typedefinitions(_moduletype("LeftType", instantiates="BaseType"))),
    )
    write_file(
        root,
        "Right.s",
        _source("Right", typedefs=_typedefinitions(_moduletype("RightType", instantiates="BaseType"))),
    )
    write_file(
        root,
        "Top.s",
        _source("Top", typedefs=_typedefinitions(_moduletype("TopType", instantiates="LeftType"))),
    )
    write_file(root, "Left.l", "Base\n")
    write_file(root, "Right.l", "Base\n")
    write_file(root, "Top.l", "Left\nRight\n")
    return root


def test_an_acyclic_project_searches_the_cycle_graph_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A clean graph must not run a closure-scoped cycle search per unit."""
    root = _diamond_root(tmp_path)
    calls: list[int] = []
    real_first_cycle = scope_module.first_cycle

    def counting(edges: Sequence[tuple[str, str]]) -> tuple[str, ...] | None:
        calls.append(1)
        return real_first_cycle(edges)

    monkeypatch.setattr(scope_module, "first_cycle", counting)
    project = _load(root, "Top")

    assert set(project.programs()) == {"base", "left", "right", "top"}
    assert len(calls) == 1


def test_dependency_closures_are_traversed_once_per_distinct_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Left and Right share Base's closure, so it is traversed once."""
    root = _diamond_root(tmp_path)
    traversed: list[frozenset[str]] = []
    real_closure = ProjectValidator.closure

    def recording(self: ProjectValidator, dependencies: Sequence[str]) -> frozenset[str]:
        memo_key = frozenset(dependencies)
        if memo_key not in self._closure_cache:
            traversed.append(memo_key)
        return real_closure(self, dependencies)

    monkeypatch.setattr(ProjectValidator, "closure", recording)
    project = _load(root, "Top")

    assert set(project.programs()) == {"base", "left", "right", "top"}
    assert traversed == []


def test_same_type_names_in_unrelated_closures_are_not_a_cycle(tmp_path: Path) -> None:
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    left_types = _typedefinitions(
        _moduletype("AType", instantiates="BType"),
        _moduletype("BType"),
    )
    right_types = _typedefinitions(
        _moduletype("BType", instantiates="AType"),
        _moduletype("AType"),
    )
    write_file(left, "Left.s", _source("Left", typedefs=left_types))
    write_file(right, "Right.s", _source("Right", typedefs=right_types))

    project = SattLineProject.load([left, right], mode=LoadMode.DRAFT, targets=("Left", "Right"))

    assert set(project.programs()) == {"left", "right"}


def test_same_type_names_in_unrelated_closures_are_not_a_cycle_under_one_consumer(tmp_path: Path) -> None:
    """A build root that pulls both libraries in must not merge their type graphs."""
    root = tmp_path / "libs"
    root.mkdir()
    left_types = _typedefinitions(
        _moduletype("AType", instantiates="BType"),
        _moduletype("BType"),
    )
    right_types = _typedefinitions(
        _moduletype("BType", instantiates="AType"),
        _moduletype("AType"),
    )
    write_file(root, "Left.s", _source("Left", typedefs=left_types))
    write_file(root, "Right.s", _source("Right", typedefs=right_types))
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Left\nRight\n")

    project = _load(root, "Main")

    assert set(project.programs()) == {"main", "left", "right"}


def test_a_library_may_shadow_a_dependency_type_name(tmp_path: Path) -> None:
    """A local definition wins, so wrapping a dependency's type is not recursion."""
    root = tmp_path / "libs"
    root.mkdir()
    base_types = _typedefinitions(
        _moduletype("Valve", instantiates="Motor"),
        _moduletype("Motor"),
    )
    ext_types = _typedefinitions(_moduletype("Motor", instantiates="Valve"))
    write_file(root, "Base.s", _source("Base", typedefs=base_types))
    write_file(root, "Ext.s", _source("Ext", typedefs=ext_types))
    write_file(root, "Ext.l", "Base\n")

    project = _load(root, "Ext")

    assert set(project.programs()) == {"base", "ext"}


def test_project_errors_survive_pickling() -> None:
    """An error raised in a worker must reach the parent with its fields intact."""
    cycle_error = DependencyCycleError(("a", "b", "a"))
    moduletype_error = ModuleTypeCycleError("Main", ("AType", "BType", "AType"))

    restored_cycle = pickle.loads(pickle.dumps(cycle_error))
    restored_moduletype = pickle.loads(pickle.dumps(moduletype_error))

    assert restored_cycle.cycle == ("a", "b", "a")
    assert str(restored_cycle) == str(cycle_error)
    assert restored_moduletype.cycle == ("AType", "BType", "AType")
    assert restored_moduletype.program == "Main"


def test_cycle_key_keeps_direction_and_folds_rotation() -> None:
    assert cycle_key(("a", "b", "c", "a")) == cycle_key(("b", "c", "a", "b")) == ("a", "b", "c")
    assert cycle_key(("a", "b", "c", "a")) != cycle_key(("a", "c", "b", "a"))
    assert cycle_key(()) == ()


def test_first_cycle_stops_at_the_first_cycle() -> None:
    """A dense graph holds exponentially many cycles; rejection must not list them."""
    names = [f"t{index:02d}" for index in range(14)]
    edges = [(name, other) for name in names for other in names]

    assert first_cycle(edges) == ("t00", "t00")


def test_first_cycle_is_canonical_and_closed() -> None:
    edges = (("b", "c"), ("c", "a"), ("a", "b"))

    found = first_cycle(edges)

    assert found == ("a", "b", "c", "a")
    assert found in dependency_cycles(edges)


def test_first_cycle_is_none_for_a_dag() -> None:
    assert first_cycle((("a", "b"), ("b", "c"), ("a", "c"))) is None


def test_first_cycle_keeps_opposite_orderings_apart() -> None:
    assert first_cycle((("a", "b"), ("b", "a"))) == ("a", "b", "a")
    assert first_cycle((("a", "b"), ("b", "c"), ("c", "a"), ("a", "c"), ("c", "b"), ("b", "a"))) == ("a", "b", "a")


def test_dependency_cycles_does_not_collapse_orderings_with_the_same_members() -> None:
    edges = (("a", "b"), ("b", "c"), ("c", "a"), ("a", "c"), ("c", "b"), ("b", "a"))
    assert dependency_cycles(edges) == (
        ("a", "b", "a"),
        ("a", "b", "c", "a"),
        ("a", "c", "a"),
        ("a", "c", "b", "a"),
        ("b", "c", "b"),
    )


def test_libraries_reports_every_resolving_root(tmp_path: Path) -> None:
    first = tmp_path / "lib_a"
    second = tmp_path / "lib_b"
    first.mkdir()
    second.mkdir()
    write_file(first, "A.s", _source("A"))
    write_file(second, "B.s", _source("B"))
    project = SattLineProject.load([first, second], mode=LoadMode.DRAFT, targets=("A", "B"))
    assert project.libraries() == ("lib_a", "lib_b")


def test_datatype_datecode_conflict_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    definition = (
        "   SensorType = RECORD DateCode_ {datecode}\n"
        "      RawValue: real := 0.0;\n"
        "      Valid: boolean := False;\n"
        "   ENDDEF\n"
        "    (*SensorType*);\n"
    )
    write_file(
        root,
        "Main.s",
        _source("Main", typedefs="TYPEDEFINITIONS\n" + definition.format(datecode=1) + definition.format(datecode=2)),
    )
    program = _load(root, "Main").get("Main")
    conflicts = [diagnostic for diagnostic in program.diagnostics if diagnostic.code.value == "SL-V057"]
    assert len(conflicts) == 1
    assert "datatype 'SensorType'" in conflicts[0].message


def test_registry_post_order_assertion_catches_a_consumer_first(tmp_path: Path) -> None:
    loader = ProjectLoader(roots=[tmp_path], mode=LoadMode.DRAFT, debug=None, cache_dir=None)
    consumer = parse_source_text(_source("A"))
    dependency = parse_source_text(_source("B"))
    loader._registry["a"] = SattLineProgram(name="A", code=consumer, dependencies=("B",))
    loader._registry["b"] = SattLineProgram(name="B", code=dependency)
    loader._planner.resolved_dependencies["a"] = ("b",)
    with pytest.raises(RuntimeError, match="not in post-order"):
        loader._assert_registry_post_order()


def test_cycles_are_computed_for_directly_built_projects() -> None:
    code = parse_source_text(_source("X"))
    a = SattLineProgram(name="A", code=code, dependencies=("B",))
    b = SattLineProgram(name="B", code=code, dependencies=("A",))
    project = SattLineProject.from_programs({"A": a, "B": b})
    assert project.cycles() == (("a", "b", "a"),)


def test_cycles_report_no_cycle_for_a_dag() -> None:
    code = parse_source_text(_source("X"))
    a = SattLineProgram(name="A", code=code, dependencies=("B",))
    b = SattLineProgram(name="B", code=code)
    project = SattLineProject.from_programs({"A": a, "B": b})
    assert project.cycles() == ()


def test_a_cycle_keeps_fold_pair_units_distinct(tmp_path: Path, case_sensitive_fs: None) -> None:
    """``Straße`` and ``STRASSE`` are different units, even though casefold agrees."""
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Straße.s", _source("Straße"))
    write_file(root, "STRASSE.s", _source("STRASSE"))
    (root / "Straße.l").write_bytes(b"STRASSE\n")
    (root / "STRASSE.l").write_bytes("Straße\n".encode("cp1252"))

    with pytest.raises(DependencyCycleError) as excinfo:
        _load(root, "Straße")

    assert excinfo.value.cycle == ("STRASSE", "STRAßE", "STRASSE")


def _record_type(name: str, field_type: str) -> str:
    return f"TYPEDEFINITIONS\n   {name} = RECORD DateCode_ 1\n      Value: {field_type};\n   ENDDEF (*{name}*);\n"


def test_sidecar_lookup_order_selects_the_last_listed_module_type(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "First.s", _source("First", typedefs=_typedefinitions(_moduletype("SharedType"))))
    write_file(root, "Last.s", _source("Last", typedefs=_typedefinitions(_moduletype("SharedType"))))
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SharedType;\n"
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "First\nLast\n")

    project = _load(root, "Main", validate=LoadValidation.INVOKED)

    project_result = project.invoked_moduletypes(("Main",))
    reachability_result = invoked_moduletypes(project.programs(), ["Main"])
    assert reachability_result == {"last": frozenset({"SHAREDTYPE"})}
    assert project_result == {**reachability_result, "main": frozenset()}


def test_sidecar_lookup_order_selects_the_last_listed_record(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "First.s", _source("First", typedefs=_record_type("SharedRecord", "boolean")))
    write_file(root, "Last.s", _source("Last", typedefs=_record_type("SharedRecord", "integer")))
    locals_block = "LOCALVARIABLES\n   Shared: SharedRecord;\n"
    module_code = "ModuleCode\nEQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n   Shared.Value = 1;\n"
    write_file(root, "Main.s", _source("Main", locals_block=locals_block, module_code=module_code))
    write_file(root, "Main.l", "First\nLast\n")

    assert _load(root, "Main").get("Main").diagnostics == ()

    write_file(root, "Main.l", "Last\nFirst\n")
    diagnostics = _load(root, "Main").get("Main").diagnostics
    assert [diagnostic.code.value for diagnostic in diagnostics] == ["SL-V029"]
    assert "Shared.Value" in diagnostics[0].message


def test_sidecar_duplicate_keeps_first_position_for_lookup(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "First.s", _source("First", typedefs=_typedefinitions(_moduletype("SharedType"))))
    write_file(root, "Last.s", _source("Last", typedefs=_typedefinitions(_moduletype("SharedType"))))
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SharedType;\n"
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "First\nLast\nFirst\n")

    project = _load(root, "Main", validate=LoadValidation.INVOKED)

    assert project.invoked_moduletypes(("Main",)) == {"main": frozenset(), "last": frozenset({"SHAREDTYPE"})}


def test_transitive_dependency_is_loaded_but_not_directly_visible(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "Base.s", _source("Base", typedefs=_record_type("BaseRecord", "integer")))
    write_file(
        root,
        "Mid.s",
        _source(
            "Mid",
            typedefs=_record_type("MidRecord", "integer"),
            locals_block="LOCALVARIABLES\n   BaseValue: BaseRecord;\n",
        ),
    )
    write_file(root, "Mid.l", "Base\n")
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            locals_block="LOCALVARIABLES\n   MidValue: MidRecord;\n   BaseValue: BaseRecord;\n",
        ),
    )
    write_file(root, "Main.l", "Mid\n")

    project = _load(root, "Main")

    assert set(project.programs()) == {"base", "main", "mid"}
    assert project.get("Mid").diagnostics == ()
    diagnostics = project.get("Main").diagnostics
    assert [diagnostic.code.value for diagnostic in diagnostics] == ["SL-V020"]
    assert "BaseRecord" in diagnostics[0].message


def test_private_marked_direct_invocation_and_wrapper_child_are_reached(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    typedefs = _typedefinitions(
        _moduletype("SecretType", private=True),
        _moduletype("WrapperType", instantiates="SecretType"),
    )
    write_file(root, "Lib.s", _source("Lib", typedefs=typedefs))
    wrapper_body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : WrapperType;\n"
    direct_body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SecretType;\n"
    write_file(root, "Main.s", _source("Main", body=wrapper_body))
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Direct.s", _source("Direct", body=direct_body))
    write_file(root, "Direct.l", "Lib\n")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main", "Direct"),
        validate=LoadValidation.INVOKED,
    )

    assert project.invoked_moduletypes(("Main",)) == {
        "main": frozenset(),
        "lib": frozenset({"WRAPPERTYPE", "SECRETTYPE"}),
    }
    assert project.invoked_moduletypes(("Direct",)) == {
        "direct": frozenset(),
        "lib": frozenset({"SECRETTYPE"}),
    }


def test_cycle_edges_use_the_selected_owner_and_direct_visibility() -> None:
    main_code = parse_source_text(
        _source(
            "Main",
            typedefs=_typedefinitions(_moduletype_calling("MainType", "SharedType", "HiddenType")),
        )
    )
    first_code = parse_source_text(_source("First", typedefs=_typedefinitions(_moduletype("SharedType"))))
    last_code = parse_source_text(_source("Last", typedefs=_typedefinitions(_moduletype("SharedType"))))
    mid_code = parse_source_text(_source("Mid"))
    base_code = parse_source_text(_source("Base", typedefs=_typedefinitions(_moduletype("HiddenType"))))
    programs = {
        "Main": SattLineProgram(name="Main", code=main_code, dependencies=("First", "Last", "Mid")),
        "First": SattLineProgram(name="First", code=first_code),
        "Last": SattLineProgram(name="Last", code=last_code),
        "Mid": SattLineProgram(name="Mid", code=mid_code, dependencies=("Base",)),
        "Base": SattLineProgram(name="Base", code=base_code),
    }
    resolver = moduletype_resolver(programs, lookup_dependencies_from_programs(programs))

    edges, _, _ = scope_module._moduletype_edges(programs, resolver)

    assert edges["Main"] == (("Main\x00MAINTYPE", "Last\x00SHAREDTYPE"),)


def test_visible_plan_keys_are_memoized() -> None:
    code = parse_source_text(_source("Plain"))
    program = SattLineProgram(name="Plain", code=code)
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry={"plain": program},
        resolved_dependencies={"plain": ()},
        target_plan_keys={"plain"},
    )

    assert validator.visible_plan_keys("plain") == frozenset({"plain"})
    assert validator.visible_plan_keys("plain") == frozenset({"plain"})


def test_path_prefixed_sidecar_agrees_across_loader_project_and_reachability(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    write_file(root, "PathLib.s", _source("PathLib", typedefs=_typedefinitions(_moduletype("SharedType"))))
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SharedType;\n"
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", "C:\\Libraries\\PathLib\n")

    project = _load(root, "Main", validate=LoadValidation.INVOKED)

    entry = project.get("Main").dependency_declarations.entries[0]
    assert entry.text == "C:\\Libraries\\PathLib"
    assert entry.logical_name == "PathLib"
    assert entry.effective_name == "PathLib"
    assert entry.delivered_name == "PathLib"
    assert entry.path_prefix == "C:\\Libraries\\"
    assert entry.truncated is False
    assert project.get("PathLib").source_path == root / "PathLib.s"
    assert project.dependencies_of("Main") == ("PathLib",)
    reachability = invoked_moduletypes(project.programs(), ["Main"])
    assert reachability == {"pathlib": frozenset({"SHAREDTYPE"})}
    assert project.invoked_moduletypes(("Main",)) == {**reachability, "main": frozenset()}


def test_truncated_sidecar_agrees_across_loader_project_and_reachability(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    logical = "T" * 105
    delivered = "T" * 100
    write_file(
        root,
        f"{delivered}.s",
        _source(delivered, typedefs=_typedefinitions(_moduletype("SharedType"))),
    )
    body = "SUBMODULES\n   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : SharedType;\n"
    write_file(root, "Main.s", _source("Main", body=body))
    write_file(root, "Main.l", f"{logical}\n")

    project = _load(root, "Main", validate=LoadValidation.INVOKED)

    entry = project.get("Main").dependency_declarations.entries[0]
    assert entry.text == logical
    assert entry.logical_name == logical
    assert entry.effective_name == logical
    assert entry.delivered_name == delivered
    assert entry.folded_name == delivered.upper()
    assert entry.truncated is True
    assert entry.problem is None
    assert project.get(delivered).source_path == root / f"{delivered}.s"
    assert project.get(logical).source_path == root / f"{delivered}.s"
    assert project.dependencies_of("Main") == (logical,)
    reachability = invoked_moduletypes(project.programs(), ["Main"])
    expected = {delivered.casefold(): frozenset({"SHAREDTYPE"})}
    assert reachability == expected
    assert project.invoked_moduletypes(("Main",)) == {**expected, "main": frozenset()}
