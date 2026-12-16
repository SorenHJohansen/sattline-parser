"""Resolved access roles and lazy access queries."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import MappingSource, ParameterMapping
from sattline_parser.models.expressions import VarRef
from sattline_parser.project import (
    AccessMode,
    AccessRole,
    GraphicsModel,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
    parse_graphics_text,
)


def _source(name: str, body: str) -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n" + body
    )


def _main_source() -> str:
    return _source(
        "Main",
        "TYPEDEFINITIONS\n"
        "   Child = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      P: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Child*);\n"
        "LOCALVARIABLES\n"
        "   X: integer State := 0;\n"
        "   Y: integer := 0;\n"
        "   ListObj: integer := 0;\n"
        "   Cond: IdentString;\n"
        "   Status: integer := 0;\n"
        "   Async: integer := 0;\n"
        "SUBMODULES\n"
        "   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( P => X );\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Y = X:Old;\n"
        "      GetFirstEventMgrList(ListObj, Cond, Status);\n"
        "      GetEventData(Cond, ListObj, Y, Async, Status);\n"
        "      Y = Abs(X);\n"
        "ENDDEF (*BasePicture*);\n",
    )


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(_main_source(), log_failures=False))}
    )


def test_assignment_state_mapping_and_output_argument_roles() -> None:
    index = _project().index
    p_definition = index.definitions_of("P")[0]
    x_definition = index.definitions_of("X")[0]
    y_definition = index.definitions_of("Y")[0]

    mapping_target = index.references_to(p_definition.key)[0]
    assert mapping_target.role is AccessRole.MAPPING_TARGET
    assert mapping_target.mode is AccessMode.WRITE
    assert mapping_target.access_role is AccessRole.MAPPING_TARGET

    x_refs = index.references_to(x_definition.key)
    by_role = {reference.role for reference in x_refs}
    assert AccessRole.MAPPING_SOURCE in by_role
    assert AccessRole.STATE_READ in by_role
    assert AccessRole.READ in by_role
    state_ref = next(reference for reference in x_refs if reference.role is AccessRole.STATE_READ)
    assert state_ref.state == "old"
    assert state_ref.mode is AccessMode.READ

    y_roles = [(reference.role, reference.mode) for reference in index.references_to(y_definition.key)]
    assert (AccessRole.WRITE, AccessMode.WRITE) in y_roles
    assert (AccessRole.OUTPUT_ARGUMENT, AccessMode.WRITE) in y_roles

    async_output = index.references_to(index.definitions_of("Async")[0].key)[0]
    assert async_output.role is AccessRole.OUTPUT_ARGUMENT
    assert async_output.mode is AccessMode.READ_WRITE
    cond_output = next(
        reference
        for reference in index.references_to(index.definitions_of("Cond")[0].key)
        if reference.role is AccessRole.OUTPUT_ARGUMENT
    )
    assert cond_output.mode is AccessMode.WRITE
    list_input = next(
        reference
        for reference in index.references_to(index.definitions_of("ListObj")[0].key)
        if reference.role is AccessRole.READ
    )
    assert list_input.mode is AccessMode.READ


def test_access_queries_cover_roles_files_positions_and_writes_reads() -> None:
    index = _project().index
    assert index._accesses_built is False
    accesses = index.accesses
    assert index._accesses_built is True
    assert accesses
    assert all(access.access_role is access.role for access in accesses)
    assert all(access.resolved is (access.target_key is not None) for access in accesses)

    y_key = index.definitions_of("Y")[0].key
    x_key = index.definitions_of("X")[0].key
    assert index.writes_for(y_key)
    assert all(access.mode in {AccessMode.WRITE, AccessMode.READ_WRITE} for access in index.writes_for(y_key))
    assert any(access.role is AccessRole.WRITE for access in index.writes_for(y_key))
    assert index.reads_for(x_key)
    assert all(access.mode in {AccessMode.READ, AccessMode.READ_WRITE} for access in index.reads_for(x_key))

    mapping_sources = index.accesses_by_role(AccessRole.MAPPING_SOURCE)
    assert mapping_sources
    assert index.accesses_by_role("mapping-source") == mapping_sources
    assert index.accesses_by_role("STATE_READ") == index.accesses_by_role(AccessRole.STATE_READ)
    with pytest.raises(ValueError, match="unknown access role"):
        index.accesses_by_role("missing-role")

    writes = index.accesses_by_role(AccessRole.WRITE)
    assert writes
    first = writes[0]
    assert first.span is not None
    assert first.name == first.text
    assert first.module_context == "Main"
    assert first.offset == first.span.start
    assert first in index.accesses_at("Main", first.span.line, first.span.column)
    assert first in index.accesses_at("Main", first.span.line)
    assert first in index.accesses_by_file("Main")
    assert index.accesses_by_file("Missing.s") == ()
    assert index.accesses_at("Missing.s", 1) == ()
    assert first != index.accesses_by_role(AccessRole.READ)[0]
    assert {access.owner for access in index.accesses_for("Main")} == {"MAIN"}
    assert index.accesses_for() == accesses
    with pytest.raises(KeyError, match="no loaded program"):
        index.accesses_for("Missing")


def test_reference_mode_covers_explicit_and_derived_roles() -> None:
    index = _project().index
    reference = index.references[0]
    for role, expected in (
        (AccessRole.WRITE, AccessMode.WRITE),
        (AccessRole.MAPPING_TARGET, AccessMode.WRITE),
        (AccessRole.READ_WRITE, AccessMode.READ_WRITE),
        (AccessRole.OUTPUT_ARGUMENT, AccessMode.WRITE),
        (AccessRole.READ, AccessMode.READ),
    ):
        assert replace(reference, access_role=role, access_mode=None).mode is expected


def test_unresolved_access_and_mapping_role_fallthrough() -> None:
    source = _source(
        "Unresolved",
        "LOCALVARIABLES\n   Y: integer := 0;\n"
        "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n   EQUATIONBLOCK Main :\n      Y = MissingValue;\n"
        "ENDDEF (*BasePicture*);\n",
    )
    project = SattLineProject.from_programs(
        {"Unresolved": SattLineProgram(name="Unresolved", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    unresolved = index.usages_of("MissingValue")[0]
    assert unresolved.target_key is None
    assert unresolved.role is AccessRole.READ
    assert index.accesses_to("missing") == ()

    mapping = ParameterMapping(
        target=VarRef("P"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef("Other"),
    )
    node = VarRef("Neither")
    assert index._reference_access_role(node, (mapping,)) == (AccessRole.READ, AccessMode.READ)


def test_graphics_references_have_graphics_role() -> None:
    graphics = parse_graphics_text("Var meta 5 Speed\n")
    program = SattLineProgram(
        name="GraphicsUnit",
        code=parse_source_text(
            _source(
                "GraphicsUnit",
                "LOCALVARIABLES\n   Speed: real;\n"
                "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "ENDDEF (*BasePicture*);\n",
            ),
            log_failures=False,
        ),
        source_path=Path("/x/Lib/GraphicsUnit.s"),
        library="Lib",
        graphics=graphics,
    )
    index = SattLineProject.from_programs({"GraphicsUnit": program}).index
    graphics_accesses = [access for access in index.accesses if access.origin.value == "graphics"]
    assert graphics_accesses
    assert all(access.role is AccessRole.GRAPHICS_REFERENCE for access in graphics_accesses)
    assert all(access.mode is AccessMode.READ for access in graphics_accesses)
    assert all(access.kind is SymbolKind.VARIABLE for access in graphics_accesses)
    assert isinstance(graphics, GraphicsModel)
