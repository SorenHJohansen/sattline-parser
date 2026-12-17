"""Phase 1 semantic, storage, and index regression tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleHeader,
    SourceSpan,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    CallKind,
    DefinitionNamespace,
    EventFailureKind,
    LoadMode,
    LoadValidation,
    ModuleTypeCycleError,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    SymbolKind,
)
from sattline_parser.project import semantic_facts as semantic_facts_module
from sattline_parser.project import storage as storage_module
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.resolution import dependency_entries_from_programs, moduletype_resolver
from sattline_parser.project.semantic_facts import (
    JournalLayoutRole,
    _AssignmentLiteral,
    _FactBuilder,
)
from sattline_parser.project.storage import StorageUnresolvedReason, build_storage_expansion
from sattline_parser.validation.type_graph import TypeGraph

_HEADER = """"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: {name}"
"""


def _source(name: str, body: str) -> str:
    return (
        _HEADER.format(name=name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + body
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def _project(programs: dict[str, tuple[str, tuple[str, ...]]]) -> SattLineProject:
    return SattLineProject.from_programs(
        {
            name: SattLineProgram(
                name=name,
                code=parse_source_text(_source(name, body), log_failures=False),
                dependencies=dependencies,
            )
            for name, (body, dependencies) in programs.items()
        }
    )


def test_storage_distinguishes_same_named_records_in_different_units() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n R = RECORD DateCode_ 1 Wrap: Wrapper; ENDDEF (*R*);\nLOCALVARIABLES\n Root: R;\n",
                ("Lib",),
            ),
            "Lib": (
                "TYPEDEFINITIONS\n Wrapper = RECORD DateCode_ 2 Inner: R; ENDDEF (*Wrapper*);\n"
                " R = RECORD DateCode_ 3 Leaf: integer; ENDDEF (*R*);\n",
                (),
            ),
        }
    )
    inventory = project.index.storage_inventory
    assert not inventory.unresolved
    assert [item.display_path for item in inventory.locations] == ["Main.Root.Wrap.Inner.Leaf"]


def test_x1_caller_record_shape_wins_for_mapped_actual_field_access() -> None:
    project = _project(
        {
            "Lib": (
                "TYPEDEFINITIONS\n"
                "   Rec = RECORD DateCode_ 1\n"
                "      Value: integer;\n"
                "   ENDDEF (*Rec*);\n"
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 2\n"
                "   MODULEPARAMETERS\n"
                "      Data: AnyType;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      Abs(Data.Value);\n"
                "   ENDDEF (*Writer*);\n",
                (),
            ),
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Rec = RECORD DateCode_ 3\n"
                "      Value: real;\n"
                "   ENDDEF (*Rec*);\n"
                "LOCALVARIABLES\n"
                "   A: Rec;\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer ( Data => A );\n",
                ("Lib",),
            ),
        }
    )
    index = project.index
    call = next(call for call in index.instance_calls if call.name == "Abs")
    assert call.argument_facts[0].datatype == "real"
    main_value = next(
        definition for definition in index.definitions_of("Value", kind=SymbolKind.FIELD) if definition.owner == "MAIN"
    )
    assert call.argument_facts[0].reference_key == main_value.key
    location = next(item for item in index.storage_locations() if item.display_path == "Main.A.Value")
    assert location.datatype == "real"


def test_x2_instance_expressions_resolve_mapped_formals() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Rec = RECORD DateCode_ 1\n"
                "      Value: real;\n"
                "   ENDDEF (*Rec*);\n"
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 2\n"
                "   MODULEPARAMETERS\n"
                "      Data: AnyType;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      Abs(Data + 1);\n"
                "      Abs(Data.Value + 1.0);\n"
                "      Abs(-Data);\n"
                "      Abs(IF Data < 2 THEN Data ELSE 1 ENDIF);\n"
                "      Abs(Sin(Data));\n"
                "   ENDDEF (*Writer*);\n"
                "LOCALVARIABLES\n"
                "   Count: integer;\n"
                "   R: Rec;\n"
                "SUBMODULES\n"
                "   IntInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer ( Data => Count );\n"
                "   RecInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer ( Data => R );\n",
                (),
            ),
        }
    )
    calls = [call for call in project.index.instance_calls if call.name == "Abs"]
    assert [call.argument_facts[0].datatype for call in calls] == [
        "integer",
        None,
        "integer",
        "integer",
        "real",
        None,
        "real",
        None,
        None,
        "real",
    ]


def test_x3_instance_calls_see_body_assignments_and_journal_tag() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 1\n"
                "   MODULEPARAMETERS\n"
                "      Data: AnyType;\n"
                "   LOCALVARIABLES\n"
                '      Tag: IdentString := "INC";\n'
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                '      Tag = "PRODUCT_A";\n'
                "      WriteJournalEntry(Chan, Tag, Stamp, Data, 0, Status);\n"
                "   ENDDEF (*Writer*);\n"
                "LOCALVARIABLES\n"
                "   A: integer;\n"
                "   Chan: JChannelType;\n"
                "   Stamp: Time;\n"
                "   Status: integer := 0;\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer ( Data => A );\n",
                (),
            ),
        }
    )
    index = project.index
    tags = [fact for fact in index.journal_facts.tags if fact.written == "Tag"]
    assert tags
    assert tags[0].tag is not None and tags[0].tag.text == "PRODUCT_A"
    assert index.storage_inventory.instances


def test_x4_frame_locals_and_code_expand_inside_module_type() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 1\n"
                "   LOCALVARIABLES\n"
                "      OuterLocal: integer;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ModuleCode\n"
                "   EQUATIONBLOCK Outer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      Abs(OuterLocal);\n"
                "   SUBMODULES\n"
                "      FrameA Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 2 ( Frame_Module )\n"
                "      LOCALVARIABLES\n"
                "         FrameLocal: integer OpSave;\n"
                "      ModuleDef\n"
                "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "      ModuleCode\n"
                "      EQUATIONBLOCK Frame COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "         Abs(OuterLocal);\n"
                "      ENDDEF (*FrameA*);\n"
                "   ENDDEF (*Writer*);\n"
                "LOCALVARIABLES\n"
                "   A: integer;\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer;\n",
                (),
            ),
        }
    )
    index = project.index
    locations = {item.display_path: item for item in index.storage_locations()}
    frame_local = locations["Main.First.FrameA.FrameLocal"]
    assert frame_local.opsave is True
    call_paths = {call.instance_path for call in index.instance_calls if call.name == "Abs"}
    assert ("Main", "First", "FrameA") in call_paths
    assert ("Main", "First") in call_paths


def test_x5_module_type_local_const_is_const_storage() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 1\n"
                "   LOCALVARIABLES\n"
                "      ConstLocal: integer Const := 3;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*Writer*);\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer;\n",
                (),
            ),
        }
    )
    location = next(item for item in project.index.storage_locations() if item.display_path == "Main.First.ConstLocal")
    assert location.const is True
    assert "const" in location.modifiers


def test_x6_alias_merging_keeps_const_and_state_flags_consistent() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 1\n"
                "   MODULEPARAMETERS\n"
                "      ConstFormal: integer Const;\n"
                "      StateFormal: integer State;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*Writer*);\n"
                "LOCALVARIABLES\n"
                "   PlainConst: integer;\n"
                "   PlainState: integer;\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer "
                "( ConstFormal => PlainConst, StateFormal => PlainState );\n",
                (),
            ),
        }
    )
    locations = {item.display_path: item for item in project.index.storage_locations()}
    const_location = locations["Main.PlainConst"]
    state_location = locations["Main.PlainState"]
    assert const_location.const is True
    assert "const" in const_location.modifiers
    assert state_location.state is True
    assert "state" in state_location.modifiers


def test_x7_frame_mapping_target_resolves_to_formal_definition() -> None:
    project = _project(
        {
            "Main": (
                "LOCALVARIABLES\n"
                "   Flag: integer;\n"
                "SUBMODULES\n"
                "   FrameA Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 2 ( Frame_Module )\n"
                "   MODULEPARAMETERS\n"
                "      Value: integer := 0;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*FrameA*) ( Value => Flag );\n",
                (),
            ),
        }
    )
    index = project.index
    target_ref = next(
        reference
        for reference in index.references
        if reference.text == "Value" and reference.module_path == ("Main", "FrameA")
    )
    assert target_ref.target_key is not None
    assert target_ref.unresolved_reason is None
    definition = index.definition(target_ref.target_key)
    assert definition is not None and definition.kind is SymbolKind.PARAMETER


def test_x8_case_variant_declarations_have_distinct_keys() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Rec = RECORD DateCode_ 1\n"
                "      Value: integer;\n"
                "      value: real;\n"
                "   ENDDEF (*Rec*);\n"
                "TYPEDEFINITIONS\n"
                "   T = MODULEDEFINITION DateCode_ 2\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*T*);\n"
                "   t = MODULEDEFINITION DateCode_ 3\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ENDDEF (*t*);\n",
                (),
            ),
        }
    )
    index = project.index
    fields = index.definitions_of("Value", kind=SymbolKind.FIELD)
    assert len(fields) == 2
    assert len({field.key for field in fields}) == 2
    moduletypes = index.definitions_of("T", kind=SymbolKind.MODULETYPE)
    assert len(moduletypes) == 2
    assert len({definition.key for definition in moduletypes}) == 2


def test_x9_unresolved_event_name_variable_is_not_a_registered_name() -> None:
    project = _project(
        {
            "Main": (
                "LOCALVARIABLES\n"
                "   EventObj: tObject;\n"
                "   EventObj2: tObject;\n"
                "   NameVar: string;\n"
                "   EventState: integer := 0;\n"
                '   EventText: string := "";\n'
                "   EventTime: Time;\n"
                "   Monitored: boolean := False;\n"
                "   OldMonitored: boolean := False;\n"
                "   Status: integer := 0;\n"
                "ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      DefineEventCondition(EventObj, NameVar, EventState, 0, 10, EventText, 1, 0, 1, EventTime, Monitored, OldMonitored, Status);\n"
                "      DefineEventCondition(EventObj2, NameVar, EventState, 0, 10, EventText, 1, 0, 1, EventTime, Monitored, OldMonitored, Status);\n",
                (),
            ),
        }
    )
    event = project.index.event_facts
    assert event.names
    assert all(fact.name is None for fact in event.names)
    assert all(fact.written == "NameVar" for fact in event.names)
    assert all(fact.identifier_valid is None for fact in event.names)
    assert not any(failure.kind is EventFailureKind.DUPLICATE_REGISTERED_NAME for failure in event.failures)


def test_x13_nested_module_type_cycle_is_rejected(tmp_path: Path) -> None:
    source = _source(
        "Main",
        "SUBMODULES\n"
        "   SingleChild Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 2\n"
        "   TYPEDEFINITIONS\n"
        "      Loop = MODULEDEFINITION DateCode_ 3\n"
        "      SUBMODULES\n"
        "         Self Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop;\n"
        "      ModuleDef\n"
        "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "      ENDDEF (*Loop*);\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*SingleChild*);\n",
    )
    (tmp_path / "Main.s").write_text(source, encoding="utf-8")
    with pytest.raises(ModuleTypeCycleError):
        SattLineProject.load([tmp_path], mode=LoadMode.DRAFT, targets=("Main",), validate=LoadValidation.NONE)
    results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ("Main",), validate=LoadValidation.NONE)
    assert isinstance(results["Main"].error, ModuleTypeCycleError)


def test_x14_local_module_type_field_reference_uses_field_key() -> None:
    project = _project(
        {
            "Main": (
                "TYPEDEFINITIONS\n"
                "   Rec = RECORD DateCode_ 1\n"
                "      Value: integer;\n"
                "   ENDDEF (*Rec*);\n"
                "TYPEDEFINITIONS\n"
                "   Writer = MODULEDEFINITION DateCode_ 2\n"
                "   LOCALVARIABLES\n"
                "      LocalRec: Rec;\n"
                "   ModuleDef\n"
                "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
                "   ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      Abs(LocalRec.Value);\n"
                "   ENDDEF (*Writer*);\n"
                "SUBMODULES\n"
                "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer;\n",
                (),
            ),
        }
    )
    index = project.index
    call = next(call for call in index.instance_calls if call.name == "Abs")
    field = next(definition for definition in index.definitions_of("Value", kind=SymbolKind.FIELD))
    assert call.argument_facts[0].reference_key == field.key


def _expansion_for_source(source: str, name: str = "Main") -> storage_module.StorageExpansion:
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name=name, code=picture)
    programs = {name.casefold(): program}
    entries = dependency_entries_from_programs(programs)
    lookup = {key: tuple(owners) for key, owners in entries.items()}
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)
    records, _moduletypes = unit_declarations(picture)
    graph = TypeGraph.from_datatypes(records)
    unit = storage_module.StorageUnitInput(
        mapping_key=name.casefold(),
        unit_key=UnitIdentity.of(name).key,
        program=program,
        type_graph=graph,
    )
    return build_storage_expansion([unit], moduletype_resolver=resolver)


def test_x18_expansion_limit_facts_are_kept_per_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    typedefs = ["TYPEDEFINITIONS"]
    typedefs.append("   R0 = RECORD DateCode_ 1\n      Leaf: integer;\n   ENDDEF (*R0*);")
    for level in range(1, 5):
        typedefs.append(
            f"   R{level} = RECORD DateCode_ {level + 1}\n"
            f"      Left: R{level - 1};\n"
            f"      Right: R{level - 1};\n"
            f"   ENDDEF (*R{level}*);"
        )
    body = "\n".join(typedefs) + "\nLOCALVARIABLES\n   Big: R4;\n"
    source_a = _source("First", body)
    source_b = _source("Second", body)
    programs: dict[str, SattLineProgram] = {}
    for name, source in (("First", source_a), ("Second", source_b)):
        picture = parse_source_text(source, log_failures=False)
        programs[name.casefold()] = SattLineProgram(name=name, code=picture)
    entries = dependency_entries_from_programs(programs)
    lookup = {key: tuple(owners) for key, owners in entries.items()}
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)
    units: list[storage_module.StorageUnitInput] = []
    for name in ("First", "Second"):
        program = programs[name.casefold()]
        records, _moduletypes = unit_declarations(program.code)
        units.append(
            storage_module.StorageUnitInput(
                mapping_key=name.casefold(),
                unit_key=UnitIdentity.of(name).key,
                program=program,
                type_graph=TypeGraph.from_datatypes(records),
            )
        )
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_LOCATIONS", 5)
    expansion = build_storage_expansion(units, moduletype_resolver=resolver)
    limit_units = {
        fact.unit for fact in expansion.inventory.unresolved if fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
    }
    assert limit_units == {UnitIdentity.of("First").key, UnitIdentity.of("Second").key}


def test_x18_record_expansion_and_instance_expansion_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    typedefs = ["TYPEDEFINITIONS"]
    typedefs.append("   R0 = RECORD DateCode_ 1\n      Leaf: integer;\n   ENDDEF (*R0*);")
    for level in range(1, 12):
        typedefs.append(
            f"   R{level} = RECORD DateCode_ {level + 1}\n"
            f"      Left: R{level - 1};\n"
            f"      Right: R{level - 1};\n"
            f"   ENDDEF (*R{level}*);"
        )
    source = _source("Main", "\n".join(typedefs) + "\nLOCALVARIABLES\n   Big: R11;\n")
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_LOCATIONS", 17)
    expansion = _expansion_for_source(source)
    assert len(expansion.inventory.locations) <= 17
    assert any(fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT for fact in expansion.inventory.unresolved)

    types = ["TYPEDEFINITIONS"]
    types.append(
        "   T0 = MODULEDEFINITION DateCode_ 1\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*T0*);"
    )
    for level in range(1, 10):
        types.append(
            f"   T{level} = MODULEDEFINITION DateCode_ {level + 1}\n"
            f"   SUBMODULES\n"
            f"      Left Invocation ( 0.0 , 0.0 , 0.0 , 0.2 , 0.2 ) : T{level - 1};\n"
            f"      Right Invocation ( 0.2 , 0.0 , 0.0 , 0.2 , 0.2 ) : T{level - 1};\n"
            f"   ModuleDef\n"
            f"   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            f"   ENDDEF (*T{level}*);"
        )
    types.append("SUBMODULES\n   Root Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : T9;\n")
    instance_source = _source("Main", "\n".join(types))
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_INSTANCES", 25)
    instance_expansion = _expansion_for_source(instance_source)
    assert len(instance_expansion.inventory.instances) <= 25
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT for fact in instance_expansion.inventory.unresolved
    )
    assert any(item.path == ("Main", "Root") for item in instance_expansion.inventory.instances)


def test_x21_layout_comparisons_bucket_by_tag_and_preserve_facts() -> None:
    builder = _FactBuilder(definitions={}, assignments={})
    for index in range(5):
        tag = semantic_facts_module.journal_tag_identity(f"TAG{index}")
        write = ResolvedCall(
            owner="OWNER",
            program="Probe",
            source="Probe.s",
            file="Probe.s",
            library=None,
            name="WriteJournalEntry",
            target="writejournalentry",
            signature=None,
            call_kind=CallKind.PROCEDURE,
            line=1,
            column=1,
            length=1,
            module_path=("Probe",),
            span=SourceSpan(start=100 + index * 10, end=101 + index * 10, line=1, column=1),
            argument_facts=(),
            unresolved_reason=None,
            origin=ReferenceOrigin.SOURCE,
        )
        read = replace(
            write,
            name="ReadNextJournalEntry",
            target="readnextjournalentry",
            span=SourceSpan(start=200 + index * 10, end=201 + index * 10, line=1, column=1),
        )
        layout = semantic_facts_module.JournalRecordLayout(record_name="R", definition_key=None, components=())
        builder.journal_layouts.append(
            semantic_facts_module.JournalCallLayoutFact(
                call=write,
                argument_position=4,
                parameter="Variable",
                role=JournalLayoutRole.WRITE_ENTRY,
                layout=layout,
                journal=semantic_facts_module.JournalIdentity(journal_node="N", journal_name=f"J{index}"),
            )
        )
        builder.journal_layouts.append(
            semantic_facts_module.JournalCallLayoutFact(
                call=read,
                argument_position=4,
                parameter="Variable",
                role=JournalLayoutRole.READ_DESTINATION,
                layout=layout,
                journal=semantic_facts_module.JournalIdentity(journal_node="N", journal_name=f"J{index}"),
            )
        )
        builder.tag_by_call[(write.owner, write.source, write.offset, write.name, write.instance_path)] = tag
        builder.tag_by_call[(read.owner, read.source, read.offset, read.name, read.instance_path)] = tag
    builder.build_layout_comparisons()
    assert len(builder.journal_layout_comparisons) == 5
    assert {comparison.tag.text for comparison in builder.journal_layout_comparisons if comparison.tag is not None} == {
        f"TAG{index}" for index in range(5)
    }


def test_x22_assignment_lookup_is_indexed_and_respects_active_ranges() -> None:
    items = tuple(
        _AssignmentLiteral(
            module_path=("Probe",),
            name_key=fold_identifier("Index"),
            offset=index * 10,
            value=index,
            active_until=155 if index == 15 else None,
        )
        for index in range(200)
    )
    builder = _FactBuilder(definitions={}, assignments={"OWNER": items})
    call = ResolvedCall(
        owner="OWNER",
        program="Probe",
        source="Probe.s",
        file="Probe.s",
        library=None,
        name="Probe",
        target=None,
        signature=None,
        call_kind=CallKind.PROCEDURE,
        line=1,
        column=1,
        length=1,
        module_path=("Probe",),
        span=SourceSpan(start=160, end=161, line=1, column=1),
        argument_facts=(),
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )
    site = semantic_facts_module.SemanticCallSite(
        call=call,
        arguments=(VarRef("Index"),),
        scope=None,
        type_graph=TypeGraph.from_datatypes(()),
        program_code=BasePicture(header=ModuleHeader(name="Probe")),
    )
    assert builder.resolve_argument_value(site, 1) == 14
    index_key = ("OWNER", ("Probe",), fold_identifier("Index"))
    assert len(builder.assignment_index[index_key]) == 200
    assert list(builder.assignment_offsets[index_key]) == list(range(0, 2000, 10))


def test_x23_definition_key_lookups_use_prebuilt_maps() -> None:
    definitions = tuple(
        ResolvedDefinition(
            key=f"OWNER|datatype|datatype:R{index}|OWNER/TYPEDEF:R{index}||0",
            owner="OWNER",
            program="Probe",
            namespace=DefinitionNamespace.DATATYPE,
            name=f"R{index}",
            kind=SymbolKind.DATATYPE,
            datatype=None,
            module_path=("Probe", f"TypeDef:R{index}"),
            display_path=f"Probe.TypeDef:R{index}",
            field_path=(),
            file="Probe.s",
            library=None,
            source="Probe.s",
            span=None,
            initializer=None,
            modifiers=(),
        )
        for index in range(20)
    )
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=definitions)
    assert builder.record_definition_key_for("R7", "OWNER") is not None
    assert builder.datatype_definitions_by_name["R7"]
    assert builder.record_definition_key_for("Missing", "OWNER") is None


def test_x25_index_queries_reuse_cached_views() -> None:
    project = _project(
        {
            "Lib": (
                "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*Rec*);\n",
                (),
            ),
            "Main": (
                "LOCALVARIABLES\n"
                "   A: Rec;\n"
                "ModuleCode\n"
                "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      Abs(A.Value);\n",
                ("Lib",),
            ),
        }
    )
    index = project.index
    view_first = index.ordered_merge_view("Main")
    view_second = index.ordered_merge_view("main")
    assert view_first is view_second
    closure_first = index.loading_closure("Main")
    closure_second = index.loading_closure("MAIN")
    assert closure_first is closure_second
    assert index.definitions_at("Main", 100) == ()
    assert index.references_at("Main", 1) == ()
    assert index.calls_by_file("Main") == index.calls_by_file("MAIN")
    assert index.calls_by_name("Abs") == index.calls_by_name("abs")
    assert index.definitions_by_suffix("Rec", kind=SymbolKind.DATATYPE)
    assert index.target_visible_definitions("Main") == view_first.selected
