"""Storage budget validation, target-scoped expansion, and limit facts."""

from __future__ import annotations

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import ScalarDatatype, Variable
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.models.walk import unit_declarations
from sattline_parser.project import (
    DEFAULT_STORAGE_BUDGET,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
    StorageExpansionScope,
    StorageInstanceKind,
    StorageUnresolvedReason,
)
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.resolution import (
    dependency_entries_from_programs,
    moduletype_resolver,
)
from sattline_parser.project.storage import (
    StorageUnitInput,
    _InventoryBuilder,
    _RuntimeScope,
    _variable_modifiers,
    build_storage_expansion,
    build_storage_inventory,
)
from sattline_parser.validation.mapping_storage import (
    FieldPath,
    MappingSourceKind,
    MappingStorage,
)
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import TypeGraph


def _source(name: str, *, locals_: str, submodules: str = "", code: str = "") -> str:
    header = (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )
    module_code = f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}" if code else ""
    return (
        header
        + "TYPEDEFINITIONS\n"
        + "   Child = MODULEDEFINITION DateCode_ 1\n"
        + "   MODULEPARAMETERS\n"
        + "      P: integer;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "      P = Abs(P);\n"
        + "   ENDDEF (*Child*);\n"
        + f"LOCALVARIABLES\n{locals_}"
        + (f"SUBMODULES\n{submodules}" if submodules else "")
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + f"{module_code}ENDDEF (*BasePicture*);\n"
    )


def _program(name: str, *, locals_: str, submodules: str = "", code: str = "") -> SattLineProgram:
    return SattLineProgram(
        name=name,
        code=parse_source_text(
            _source(name, locals_=locals_, submodules=submodules, code=code),
            log_failures=False,
        ),
    )


def _project() -> SattLineProject:
    main = _program(
        "Main",
        locals_="   A: integer := 0;\n   B: integer := 0;\n",
        submodules="   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( P => A );\n",
    )
    other = _program("Other", locals_="   C: integer := 0;\n   D: integer := 0;\n")
    return SattLineProject.from_programs({"Main": main, "Other": other})


def _unit(program: SattLineProgram) -> StorageUnitInput:
    records, _moduletypes = unit_declarations(program.code)
    return StorageUnitInput(
        mapping_key=program.name.casefold(),
        unit_key=UnitIdentity.of(program.name).key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )


def test_frame_variable_resolution_falls_back_to_its_own_scope() -> None:
    program = _program("Main", locals_="   X: integer := 0;\n")
    unit = _unit(program)
    records, _moduletypes = unit_declarations(program.code)
    runtime_graph = TypeGraph.from_datatypes(records)
    entries = dependency_entries_from_programs({"main": program})
    resolver = moduletype_resolver(
        {"main": program},
        {"main": ()},
        dependency_entries=entries,
    )
    builder = _InventoryBuilder(
        [unit],
        moduletype_resolver=resolver,
        definition_key_for_location=None,
        definition_key_for_node=None,
    )
    formal = Variable(name="P", datatype=ScalarDatatype.INTEGER)
    actual = Variable(name="X", datatype=ScalarDatatype.INTEGER)
    mapping = MappingStorage(
        target=formal,
        target_name="P",
        occurrence_index=0,
        source_kind=MappingSourceKind.VARIABLE,
        source_segments=parse_identifier_segments("X"),
        source_literal=None,
        declaring_module="Main.Frame",
        caller_module="Main",
        field_offset=FieldPath(),
        selected=True,
    )
    frame_scope = Scope(
        parent=None,
        owner=unit.unit_key,
        module_path=("Main", "Frame"),
        kind=ScopeKind.FRAME,
        declarations={"p": formal, "x": actual},
        mappings=(mapping,),
        parameters=("p",),
    )
    runtime = _RuntimeScope(
        scope=frame_scope,
        graph=runtime_graph,
        ast_unit=unit,
        runtime_unit=unit,
    )
    resolved = builder._resolve_frame_variable(runtime, formal, None)
    assert resolved.source_name is None or resolved.identity is not None
    explicit_caller = builder._resolve_frame_variable(runtime, formal, frame_scope)
    assert explicit_caller.source_name is None or explicit_caller.identity is not None


def test_storage_budget_defaults_and_validation() -> None:
    budget = StorageBudget.default()
    assert budget == StorageBudget()
    assert budget == DEFAULT_STORAGE_BUDGET
    assert budget.max_depth == 128
    assert budget.max_instances == 10_000
    assert budget.max_locations == 50_000
    assert budget.max_calls == 20_000
    assert budget.max_assignments == 20_000
    assert budget.max_code_blocks == 20_000
    for kwargs in (
        {"max_depth": 0},
        {"max_instances": -1},
        {"max_locations": 0},
        {"max_calls": 0},
        {"max_assignments": -2},
        {"max_code_blocks": 0},
    ):
        with pytest.raises(ValueError, match="must be positive"):
            StorageBudget(**kwargs)


def test_budget_limit_facts_and_budget_exhausted() -> None:
    project = _project()
    index = project.index
    tiny_instances = StorageBudget(max_instances=1)
    expansion = index.storage_expansion("Main", budget=tiny_instances)
    assert expansion.budget == tiny_instances
    assert [item.path for item in expansion.inventory.instances] == [("Main",)]
    assert expansion.budget_exhausted is True
    assert any(
        fact.kind == "instances" and fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        for fact in expansion.inventory.unresolved
    )
    assert index.storage_inventory_for("Main").instances

    tiny_locations = StorageBudget(max_locations=1)
    assert len(index.storage_locations("Main", budget=tiny_locations)) == 1
    assert any(
        fact.kind == "locations" and fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        for fact in index.unresolved_storage("Main", budget=tiny_locations)
    )
    assert len(index.storage_locations("Main")) >= 2
    assert index.storage_expansion("Main").budget_exhausted is False


def test_target_scoped_expansion_and_unknown_target() -> None:
    project = _project()
    index = project.index
    main_expansion = index.storage_expansion("Main")
    assert main_expansion.inventory.instances
    assert all(instance.unit == "MAIN" for instance in main_expansion.inventory.instances)
    assert all(location.unit == "MAIN" for location in main_expansion.inventory.locations)
    assert all(fact.unit == "MAIN" for fact in main_expansion.inventory.unresolved)
    assert any(instance.kind is StorageInstanceKind.MODULE_TYPE for instance in main_expansion.inventory.instances)
    assert main_expansion == index.storage_expansion("main")
    assert {location.display_path for location in index.storage_locations("Main")} >= {"Main.A", "Main.B"}
    assert {location.display_path for location in index.storage_locations("Other")} == {
        "Other.C",
        "Other.D",
    }

    other_expansion = index.storage_expansion("Other", budget=StorageBudget(max_locations=1))
    assert all(instance.unit == "OTHER" for instance in other_expansion.inventory.instances)
    assert other_expansion.budget_exhausted is True
    assert index.storage_expansion("Main").budget_exhausted is False

    full = index.storage_expansion()
    assert {item.unit for item in full.inventory.instances} == {"MAIN", "OTHER"}
    assert full.calls
    assert full.assignments or full.inventory.locations

    program = _program("Solo", locals_="   X: integer := 0;\n")
    programs = {"solo": program}
    entries = dependency_entries_from_programs(programs)
    resolver = moduletype_resolver(
        programs,
        {key: tuple(owners) for key, owners in entries.items()},
        dependency_entries=entries,
    )
    unit = _unit(program)
    with pytest.raises(ValueError, match="unknown storage expansion target"):
        build_storage_expansion([unit], moduletype_resolver=resolver, targets=["Missing"])
    with pytest.raises(ValueError, match="unknown storage expansion target"):
        build_storage_inventory([unit], moduletype_resolver=resolver, targets=["Missing"])
    scoped = build_storage_expansion(
        [unit],
        moduletype_resolver=resolver,
        targets=[unit.unit_key],
        budget=StorageBudget(max_locations=10),
    )
    assert scoped.inventory.locations
    assert build_storage_inventory([unit], moduletype_resolver=resolver, targets=["solo"]).instances
    assert build_storage_inventory([unit], moduletype_resolver=resolver, targets=["SoLo"]).instances
    keyed = build_storage_expansion(
        [unit],
        moduletype_resolver=resolver,
        definition_key_for_location=lambda _owner, _path, name: f"KEY:{name}",
        definition_key_for_node={},
    )
    assert any(location.definition_key == "KEY:X" for location in keyed.inventory.locations)


def test_empty_scope_expands_whole_target_with_subject_budget() -> None:
    project = _project()
    index = project.index
    assert index.storage_expansion("Main", scope=StorageExpansionScope()) == index.storage_expansion("Main")
    budget = StorageBudget(max_instances=1)
    empty_scoped = index.storage_expansion("Main", scope=StorageExpansionScope(), budget=budget)
    assert empty_scoped == index.storage_expansion("Main", budget=budget)
    assert empty_scoped.budget_exhausted is True
    assert any(fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT for fact in empty_scoped.inventory.unresolved)

    subject_scoped = index.storage_expansion(
        "Main",
        scope=StorageExpansionScope(paths=(("Main", "Inst"),)),
        budget=budget,
    )
    assert subject_scoped.budget_exhausted is False
    assert any(instance.path == ("Main", "Inst") for instance in subject_scoped.inventory.instances)
    assert any(location.display_path == "Main.A" for location in subject_scoped.inventory.locations)


def test_variable_modifiers_cover_duplicate_attributes_and_flag_fallback() -> None:
    duplicate = Variable(
        name="Dup",
        datatype="integer",
        const=True,
        attribute_order=("const", "const"),
    )
    flags = Variable(
        name="Flag",
        datatype="integer",
        global_var=True,
        secure=True,
        state=True,
        attribute_order=(),
    )
    assert _variable_modifiers(duplicate) == ("const",)
    assert _variable_modifiers(flags) == ("global", "state", "secure")


def test_storage_modifiers_cover_global_duplicate_attributes_and_secure() -> None:
    program = _program(
        "Modifiers",
        locals_=("   GlobalValue: GLOBAL integer Secure := 0;\n   Duplicate: integer Const OpSave := 0;\n"),
    )
    expansion = build_storage_expansion(
        [_unit(program)],
        moduletype_resolver=moduletype_resolver(
            {"modifiers": program},
            {"modifiers": ()},
            dependency_entries=dependency_entries_from_programs({"modifiers": program}),
        ),
    )
    locations = {location.display_path: location for location in expansion.inventory.locations}
    assert "global" in locations["Modifiers.GlobalValue"].modifiers
    assert "secure" in locations["Modifiers.GlobalValue"].modifiers
    assert "const" in locations["Modifiers.Duplicate"].modifiers


def test_project_index_storage_views_accept_budget_keyword() -> None:
    project = _project()
    index = project.index
    budget = StorageBudget(max_instances=1)
    assert index.expanded_module_instances("Main", budget=budget) == (index.expanded_module_instances("Main")[:1])
    assert index.storage_inventory_for("Other", budget=budget).instances
    assert index.storage_expansion(unit=None, budget=budget).budget == budget
    with pytest.raises(KeyError, match="no loaded program"):
        index.expanded_module_instances("Missing")
