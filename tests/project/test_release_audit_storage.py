"""Expanded instance storage and semantic specialization regressions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import (
    BasePicture,
    IntLiteral,
    ModuleHeader,
    SingleModule,
    SourceSpan,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.walk import unit_declarations
from sattline_parser.project import (
    ArgumentKind,
    CallKind,
    DefinitionNamespace,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    SemanticCallSite,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project import instance_semantics as instance_semantics_module
from sattline_parser.project import storage as storage_module
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.instance_semantics import build_instance_call_sites
from sattline_parser.project.resolution import (
    dependency_entries_from_programs,
    moduletype_resolver,
)
from sattline_parser.project.storage import (
    ExpandedCallOccurrence,
    StorageExpansion,
    StorageInstanceKind,
    StorageInstanceStatus,
    StorageUnitInput,
    StorageUnresolvedReason,
    build_storage_expansion,
    build_storage_inventory,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    MappingStorage,
    ResolvedVariableStorage,
    StorageIdentity,
)
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import FieldDef, TypeGraph

_HEADER = (
    '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-06-19-12:00:00.000, name: Main"\n'
)


def _source(body: str, *, name: str = "Main") -> str:
    return (
        _HEADER.replace("name: Main", f"name: {name}")
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + body
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def _expansion(source: str, name: str = "Main") -> StorageExpansion:
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name=name, code=picture)
    programs = {name.casefold(): program}
    entries = dependency_entries_from_programs(programs)
    lookup = {key: tuple(owners) for key, owners in entries.items()}
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)
    records, _moduletypes = unit_declarations(picture)
    graph = TypeGraph.from_datatypes(records)
    unit = StorageUnitInput(
        mapping_key=name.casefold(),
        unit_key=UnitIdentity.of(name).key,
        program=program,
        type_graph=graph,
    )
    return build_storage_expansion([unit], moduletype_resolver=resolver)


def test_siblings_with_the_same_label_do_not_alias_independent_locals() -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "corpus" / "edge_cases" / "SiblingLabelAcrossKinds.s"
    source = fixture.read_text(encoding="cp1252").replace(
        "Value: integer  := 0;", "Value: integer  := 0;\n   LOCALVARIABLES\n      Counter: integer;"
    )
    inventory = _expansion(source).inventory
    assert len({item.path for item in inventory.instances}) == 5
    assert {item.display_path for item in inventory.locations} == {"Main.Shared.Counter", "Main.Shared#2.Counter"}
    assert len({item.storage for item in inventory.locations}) == 2


def test_numbered_instance_paths_reserve_existing_names_in_constructed_models() -> None:
    picture = parse_source_text(_source(""))
    picture.submodules = [SingleModule(header=ModuleHeader(name)) for name in ("A", "A", "A#2")]
    program = SattLineProgram(name="Main", code=picture)
    inventory = SattLineProject.from_programs({"main": program}).index.storage_inventory
    assert {item.path[-1] for item in inventory.instances} == {"Main", "A", "A#2", "A#3"}


def test_nested_record_fields_expand_with_distinct_storage_and_effective_opsave() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   EngineeringProduct = RECORD DateCode_ 1\n"
        "      Limit: real OpSave;\n"
        "   ENDDEF (*EngineeringProduct*);\n"
        "   Campaign = RECORD DateCode_ 2\n"
        "      ProductA: EngineeringProduct;\n"
        "      ProductB: EngineeringProduct;\n"
        "   ENDDEF (*Campaign*);\n"
        "LOCALVARIABLES\n"
        "   Engineering: Campaign;\n"
    )
    inventory = _expansion(source).inventory
    opsave = {location.display_path: location for location in inventory.opsave_locations}
    assert set(opsave) == {
        "Main.Engineering.ProductA.Limit",
        "Main.Engineering.ProductB.Limit",
    }
    assert opsave["Main.Engineering.ProductA.Limit"].storage != opsave["Main.Engineering.ProductB.Limit"].storage
    assert all(location.datatype == "real" for location in opsave.values())
    assert all(location.opsave and "opsave" in location.modifiers for location in opsave.values())
    assert all(location.field_offset.folded_segments for location in opsave.values())
    assert all(location.identity == location.storage for location in opsave.values())
    assert all(location.all_paths[0] == location.qualified_path for location in opsave.values())


def test_parameter_aliases_do_not_duplicate_storage_and_module_instances_expand() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   RecA = RECORD DateCode_ 1\n"
        "      Value: real;\n"
        "   ENDDEF (*RecA*);\n"
        "   RecB = RECORD DateCode_ 2\n"
        "      BVal: real;\n"
        "      Count: integer;\n"
        "   ENDDEF (*RecB*);\n"
        "TYPEDEFINITIONS\n"
        "   Reader = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "      TagIn: IdentString;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Reader COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      WriteJournalEntry(Chan, TagIn, Stamp, Data, 0, Status);\n"
        "   ENDDEF (*Reader*);\n"
        "LOCALVARIABLES\n"
        "   A: RecA;\n"
        "   B: RecB;\n"
        "   Chan: JChannelType;\n"
        "   Stamp: Time;\n"
        "   Status: integer := 0;\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (\n"
        '      Data => A,\n      TagIn => "TAG_A");\n'
        "   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (\n"
        '      Data => B,\n      TagIn => "TAG_B");\n'
    )
    expansion = _expansion(source)
    inventory = expansion.inventory
    module_instances = [item for item in inventory.instances if item.kind is StorageInstanceKind.MODULE_TYPE]
    assert [(item.path, item.status, item.moduletype_name) for item in module_instances] == [
        (("Main", "First"), StorageInstanceStatus.RESOLVED, "Reader"),
        (("Main", "Second"), StorageInstanceStatus.RESOLVED, "Reader"),
    ]
    first_bindings = {item.formal_name: item for item in module_instances[0].parameter_bindings}
    assert first_bindings["Data"].source_datatype == "RecA"
    assert first_bindings["TagIn"].literal_value == "TAG_A"
    assert first_bindings["TagIn"].resolved is True
    second_bindings = {item.formal_name: item for item in module_instances[1].parameter_bindings}
    assert second_bindings["Data"].source_datatype == "RecB"
    assert second_bindings["TagIn"].literal_value == "TAG_B"

    locations = {location.display_path: location for location in inventory.locations}
    assert "Main.A.Value" in locations
    assert "Main.First.Data.Value" not in locations
    assert ("Main", "First", "Data", "Value") in locations["Main.A.Value"].alias_paths
    assert "Main.B.Count" in locations

    calls = [item for item in expansion.calls if item.call.name == "WriteJournalEntry"]
    assert [item.instance_path for item in calls] == [("Main", "First"), ("Main", "Second")]


def test_missing_module_type_is_an_explicit_unresolved_storage_fact() -> None:
    source = _source("SUBMODULES\n   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType;\n")
    inventory = _expansion(source).inventory
    instance = inventory.instances[-1]
    assert instance.kind is StorageInstanceKind.MODULE_TYPE
    assert instance.status is StorageInstanceStatus.UNKNOWN_MODULE_TYPE
    assert instance.resolved is False
    assert instance.unresolved_reason is StorageUnresolvedReason.UNKNOWN_MODULE_TYPE
    assert inventory.unresolved[-1].reason is StorageUnresolvedReason.UNKNOWN_MODULE_TYPE
    assert inventory.unresolved[-1].display_path == "Main.Broken"


def test_project_index_exposes_instance_semantics_and_storage_views() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   RecA = RECORD DateCode_ 1\n"
        "      Value: real OpSave;\n"
        "   ENDDEF (*RecA*);\n"
        "   RecB = RECORD DateCode_ 2\n"
        "      BVal: real;\n"
        "      Count: integer;\n"
        "   ENDDEF (*RecB*);\n"
        "TYPEDEFINITIONS\n"
        "   Reader = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "      TagIn: IdentString;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Reader COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      WriteJournalEntry(Chan, TagIn, Stamp, Data, 0, Status);\n"
        "   ENDDEF (*Reader*);\n"
        "LOCALVARIABLES\n"
        "   A: RecA;\n"
        "   B: RecB;\n"
        "   Chan: JChannelType;\n"
        "   Stamp: Time;\n"
        "   Status: integer := 0;\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (\n"
        '      Data => A,\n      TagIn => "TAG_A");\n'
        "   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (\n"
        '      Data => B,\n      TagIn => "TAG_B");\n'
    )
    project = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index

    instance_calls = index.instance_calls
    assert [call.instance_path for call in instance_calls] == [("Main", "First"), ("Main", "Second")]
    assert [call.instance_display_path for call in instance_calls] == ["Main.First", "Main.Second"]
    assert [fact.argument_facts[3].datatype for fact in instance_calls] == ["RecA", "RecB"]
    assert [fact.argument_facts[1].literal for fact in instance_calls] == ["TAG_A", "TAG_B"]
    assert index.semantic_facts.instance_calls == instance_calls

    layouts = index.journal_facts.layouts
    assert [(layout.call.instance_path, layout.layout.record_name) for layout in layouts] == [
        (("Main", "First"), "RecA"),
        (("Main", "Second"), "RecB"),
    ]
    assert [[component.datatype for component in layout.layout.components] for layout in layouts] == [
        ["real"],
        ["real", "integer"],
    ]
    tags = index.journal_facts.tags
    assert [(fact.written, fact.tag.text if fact.tag is not None else None) for fact in tags] == [
        ("TagIn", "TAG_A"),
        ("TagIn", "TAG_B"),
    ]
    assert [fact.destination_datatype for fact in index.journal_facts.actions] == ["RecA", "RecB"]

    inventory = index.storage_inventory
    assert [item.path for item in index.expanded_module_instances()] == [
        ("Main",),
        ("Main", "First"),
        ("Main", "Second"),
    ]
    assert [item.display_path for item in index.storage_inventory.opsave_locations] == ["Main.A.Value"]
    assert index.storage_locations() == inventory.locations
    assert index.expanded_module_instances("main") == inventory.instances
    assert index.storage_locations("MAIN") == inventory.locations
    assert index.unresolved_storage() == inventory.unresolved
    assert index.unresolved_storage("Main") == inventory.unresolved
    assert index.storage_inventory_for("Main") == inventory
    assert ("Main", "First", "Data", "Value") in index.storage_locations("Main")[0].alias_paths
    with pytest.raises(KeyError, match="no loaded program"):
        index.storage_inventory_for("Missing")
    with pytest.raises(KeyError, match="no loaded program"):
        index.expanded_module_instances("Missing")
    with pytest.raises(KeyError, match="no loaded program"):
        index.storage_locations("Missing")
    with pytest.raises(KeyError, match="no loaded program"):
        index.unresolved_storage("Missing")


def _resolved_definition(key: str, datatype: str | None) -> ResolvedDefinition:
    return ResolvedDefinition(
        key=key,
        owner="MAIN",
        program="Main",
        namespace=DefinitionNamespace.VARIABLE,
        name="A",
        kind=SymbolKind.VARIABLE,
        datatype=datatype,
        module_path=("Main",),
        display_path="Main.A",
        field_path=(),
        file="Main.s",
        library=None,
        source="Main.s",
        span=None,
        initializer=None,
        modifiers=(),
    )


def test_instance_helpers_and_unknown_call_specialization() -> None:
    base = BasePicture(header=ModuleHeader(name="Main"), origin_file="Origin.s")
    assert instance_semantics_module._file_name(SattLineProgram(name="Main", code=base)) == "Origin.s"
    with_source = SattLineProgram(
        name="Main",
        code=parse_source_text(_source("")),
        source_path=Path("/tmp/Main.s"),
        library="Lib",
    )
    assert instance_semantics_module._file_name(with_source) == "Main.s"
    assert instance_semantics_module._library_name(with_source) == "Lib"
    assert instance_semantics_module._source_key("Main.s", "Lib") == "Lib/Main.s"
    assert instance_semantics_module._source_key("Main.s", None) == "Main.s"
    origin_lib = replace(base, origin_lib="OriginLib")
    assert instance_semantics_module._library_name(SattLineProgram(name="Main", code=origin_lib)) == "OriginLib"
    span = SourceSpan(start=0, end=1, line=1, column=1)
    assert instance_semantics_module._literal_span(3) is None
    assert instance_semantics_module._literal_span(IntLiteral(3, span)) == span
    assert instance_semantics_module._expression_span(object()) is None
    assert instance_semantics_module._expression_span(VarRef("X", span=span)) == span

    source = _source(
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Value: real;\n"
        "   ENDDEF (*Rec*);\n"
        "TYPEDEFINITIONS\n"
        "   Helper = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "   LOCALVARIABLES\n"
        "      LocalVal: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Abs(1 + 2);\n"
        "      Abs(4);\n"
        "      Mystery(UnknownVar);\n"
        "      Abs(LocalVal);\n"
        "      Abs(Data.Value);\n"
        "      Abs(Data.Missing);\n"
        "      Abs(Data.X);\n"
        "   ENDDEF (*Helper*);\n"
        "LOCALVARIABLES\n"
        "   A: Rec;\n"
        "   Step: StepStatus;\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (\n"
        "      Data => A);\n"
        "   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (\n"
        "      Data => Step);\n"
    )
    project = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    calls = index.instance_calls
    unknown_calls = [call for call in calls if call.name == "Mystery"]
    assert len(unknown_calls) == 2
    assert all(call.call_kind is CallKind.UNKNOWN for call in unknown_calls)
    assert all(
        call.target is None and call.unresolved_reason is UnresolvedReason.UNKNOWN_RULE for call in unknown_calls
    )
    assert all(call.argument_facts[0].datatype is None for call in unknown_calls)

    first_calls = [call for call in calls if call.instance_path == ("Main", "First")]
    expression_call = next(
        call for call in first_calls if call.name == "Abs" and call.argument_facts[0].kind is ArgumentKind.EXPRESSION
    )
    assert expression_call.argument_facts[0].datatype == "integer"
    assert expression_call.argument_facts[0].span is not None
    literal_call = next(
        call for call in first_calls if call.name == "Abs" and call.argument_facts[0].kind is ArgumentKind.LITERAL
    )
    assert literal_call.argument_facts[0].datatype == "integer"
    target_field = index.definitions_of("Value", kind=SymbolKind.FIELD)[0]
    field_calls = [
        call for call in first_calls if call.name == "Abs" and call.argument_facts[0].reference_key is not None
    ]
    assert any(call.argument_facts[0].reference_key == target_field.key for call in field_calls)
    assert len(field_calls) >= 3

    second_calls = [call for call in calls if call.instance_path == ("Main", "Second")]
    builtin_field_call = next(
        call for call in second_calls if call.name == "Abs" and call.argument_facts[0].datatype == "boolean"
    )
    assert builtin_field_call.argument_facts[0].reference_key is not None


def test_instance_reference_key_boundary_branches() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Value: real;\n"
        "   ENDDEF (*Rec*);\n"
        "TYPEDEFINITIONS\n"
        "   Helper = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Abs(Data.Value);\n"
        "      Abs(Data.X);\n"
        "   ENDDEF (*Helper*);\n"
        "LOCALVARIABLES\n"
        "   A: Rec;\n"
        "   Step: StepStatus;\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (\n"
        "      Data => A);\n"
        "   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (\n"
        "      Data => Step);\n"
    )
    expansion = _expansion(source)

    def _matches(occurrence: ExpandedCallOccurrence, instance: str, argument_name: str) -> bool:
        argument = occurrence.call.args[0]
        return (
            occurrence.instance_path == ("Main", instance)
            and isinstance(argument, VarRef)
            and argument.name == argument_name
        )

    value_occurrence = next(item for item in expansion.calls if _matches(item, "First", "Data.Value"))
    builtin_occurrence = next(item for item in expansion.calls if _matches(item, "Second", "Data.X"))

    def build(
        occurrence: ExpandedCallOccurrence,
        lookup: Callable[[str], ResolvedDefinition | None],
        node_map: dict[int, str],
        location: Callable[[str, tuple[str, ...], str], str | None] | None = None,
    ) -> tuple[SemanticCallSite, ...]:
        filtered = StorageExpansion(
            inventory=expansion.inventory,
            calls=(occurrence,),
            assignments=expansion.assignments,
        )
        return build_instance_call_sites(
            filtered,
            definition_key_for_location=location or (lambda owner, path, name: "ROOT"),
            definition_key_for_node=node_map,
            definition_lookup=lookup,
        )

    assert build(value_occurrence, lambda key: None, {})[0].call.argument_facts[0].reference_key is None
    assert (
        build(value_occurrence, lambda key: _resolved_definition("ROOT", None), {})[0]
        .call.argument_facts[0]
        .reference_key
        is None
    )
    assert (
        build(value_occurrence, lambda key: _resolved_definition("ROOT", "MissingRec"), {})[0]
        .call.argument_facts[0]
        .reference_key
        is None
    )
    assert (
        build(value_occurrence, lambda key: _resolved_definition("ROOT", "Rec"), {})[0]
        .call.argument_facts[0]
        .reference_key
        is None
    )
    field_variable = value_occurrence.ast_unit.program.code.datatype_defs[0].var_list[0]
    field_site = build(
        value_occurrence,
        lambda key: _resolved_definition("ROOT", "Rec"),
        {id(field_variable): "FIELD"},
    )[0]
    assert field_site.call.argument_facts[0].reference_key == "FIELD"
    assert (
        build(builtin_occurrence, lambda key: _resolved_definition("ROOT", "StepStatus"), {})[0]
        .call.argument_facts[0]
        .reference_key
        is None
    )
    assert (
        build(
            value_occurrence,
            lambda key: _resolved_definition("ROOT", "Rec"),
            {},
            lambda owner, path, name: None,
        )[0]
        .call.argument_facts[0]
        .reference_key
        is None
    )
    data_match = value_occurrence.scope.lookup_declaration("Data")
    assert data_match is not None
    formal_site = build(
        value_occurrence,
        lambda key: _resolved_definition("ROOT", "Rec"),
        {id(data_match[1]): "FORMAL"},
        lambda owner, path, name: None,
    )[0]
    assert formal_site.call.argument_facts[0].reference_key == "FORMAL"
    unknown_scope_site = build(
        value_occurrence,
        lambda key: _resolved_definition("ROOT", "Rec"),
        {},
        lambda owner, path, name: None,
    )[0]
    assert unknown_scope_site.call.argument_facts[0].reference_key is None


def test_module_type_cycle_and_record_cycle_report_unresolved_storage() -> None:
    cycle_source = _source(
        "TYPEDEFINITIONS\n"
        "   Loop = MODULEDEFINITION DateCode_ 1\n"
        "   SUBMODULES\n"
        "      Self Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Loop*);\n"
        "SUBMODULES\n"
        "   Outer Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop;\n"
    )
    inventory = _expansion(cycle_source).inventory
    outer = next(item for item in inventory.instances if item.path == ("Main", "Outer"))
    nested = next(item for item in inventory.instances if item.path == ("Main", "Outer", "Self"))
    assert outer.display_path == "Main.Outer"
    assert nested.status is StorageInstanceStatus.MODULE_TYPE_CYCLE
    assert nested.unresolved_reason is StorageUnresolvedReason.MODULE_TYPE_CYCLE
    assert inventory.unresolved[-1].reason is StorageUnresolvedReason.MODULE_TYPE_CYCLE

    record_source = _source(
        "TYPEDEFINITIONS\n"
        "   Node = RECORD DateCode_ 1\n"
        "      Next: Node;\n"
        "   ENDDEF (*Node*);\n"
        "LOCALVARIABLES\n"
        "   Missing: NoSuchRecord;\n"
        "   Loop: Node;\n"
    )
    record_inventory = _expansion(record_source).inventory
    reasons = {(fact.path[-1], fact.reason) for fact in record_inventory.unresolved}
    assert ("Missing", StorageUnresolvedReason.UNKNOWN_DATATYPE) in reasons
    assert ("Next", StorageUnresolvedReason.RECORD_CYCLE) in reasons


def test_parameter_source_unknown_field_and_datatype_none_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Value: integer;\n"
        "   ENDDEF (*Rec*);\n"
        "TYPEDEFINITIONS\n"
        "   Helper = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Helper*);\n"
        "LOCALVARIABLES\n"
        "   A: Rec;\n"
        "SUBMODULES\n"
        "   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (\n"
        "      Data => A.Nope);\n"
    )
    inventory = _expansion(source).inventory
    assert any(
        fact.reason is StorageUnresolvedReason.UNKNOWN_FIELD and fact.path[-1] == "Data"
        for fact in inventory.unresolved
    )

    assert storage_module._unresolved_reason(BindingReason.UNKNOWN_DATATYPE) is StorageUnresolvedReason.UNKNOWN_DATATYPE
    assert storage_module._unresolved_reason(BindingReason.FIELD_UNKNOWN) is StorageUnresolvedReason.UNKNOWN_FIELD
    assert storage_module._unresolved_reason(BindingReason.SOURCE_MISSING) is StorageUnresolvedReason.SOURCE_UNRESOLVED

    fake = ResolvedVariableStorage(
        status=BindingStatus.RESOLVED,
        reason=BindingReason.NONE,
        identity=StorageIdentity(
            owner="MAIN",
            module_path=("Main",),
            folded_segments=("X",),
            field_offset=FieldPath(),
        ),
        datatype=None,
        const=False,
        state=False,
        writable=True,
        alias_chain=(),
        field_offset=FieldPath(),
        source_name="X",
    )

    def fake_resolve(
        source: object,
        scope: object,
        records: object = None,
        type_graph: object = None,
    ) -> ResolvedVariableStorage:
        del source, scope, records, type_graph
        return fake

    monkeypatch.setattr(storage_module, "resolve_variable_storage", fake_resolve)
    no_datatype_inventory = _expansion(_source("LOCALVARIABLES\n   X: integer;\n")).inventory
    assert any(
        fact.path == ("Main", "X") and fact.reason is StorageUnresolvedReason.UNKNOWN_DATATYPE
        for fact in no_datatype_inventory.unresolved
    )


def test_storage_internal_helpers_and_duplicate_facts() -> None:
    picture = parse_source_text(_source("LOCALVARIABLES\n   X: integer;\n"), log_failures=False)
    program = SattLineProgram(name="Main", code=picture)
    records, _moduletypes = unit_declarations(picture)
    unit = StorageUnitInput(
        mapping_key="main",
        unit_key=UnitIdentity.of("Main").key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )
    builder = storage_module._InventoryBuilder(
        [],
        moduletype_resolver=moduletype_resolver({}, {}),
        definition_key_for_location=None,
        definition_key_for_node=None,
    )
    scope = Scope(owner=unit.unit_key, module_path=("Main",), kind=ScopeKind.BASE_PICTURE)
    runtime = storage_module._RuntimeScope(
        scope=scope,
        graph=unit.type_graph,
        ast_unit=unit,
        runtime_unit=unit,
    )
    identity = StorageIdentity(
        owner=unit.unit_key,
        module_path=("Main",),
        folded_segments=("X",),
        field_offset=FieldPath(),
    )
    for _ in range(2):
        builder._record_location(
            runtime,
            identity=identity,
            qualified_path=("Main", "X"),
            module_path=("Main",),
            variable_path=("X",),
            field_path=(),
            datatype="integer",
            modifiers=("opsave",),
            const=False,
            state=False,
            definition_key="KEY",
        )
    assert len(builder._locations) == 1
    for _ in range(2):
        builder._add_unresolved(
            runtime,
            path=("Main", "X"),
            kind="variable",
            reason=StorageUnresolvedReason.SOURCE_UNRESOLVED,
            detail="detail",
            span=None,
        )
    assert len(builder._unresolved) == 1

    assert storage_module._field_modifiers(FieldDef(name="F", datatype="real", const=True, state=True)) == (
        "const",
        "state",
    )
    empty_source = MappingStorage(
        target=None,
        target_name="X",
        occurrence_index=0,
        source_kind=MappingSourceKind.VARIABLE,
        source_segments=(),
        source_literal=None,
        declaring_module="",
        caller_module="",
        field_offset=FieldPath(),
        selected=True,
    )
    assert storage_module._mapping_source_text(empty_source) is None
    global_source = replace(
        empty_source, source_kind=MappingSourceKind.GLOBAL, source_segments=(IdentifierSegment("G"),)
    )
    assert storage_module._mapping_source_text(global_source) == "GLOBAL G"
    assert storage_module._mapping_span((), 0) is None

    assert build_storage_inventory(
        [unit],
        moduletype_resolver=moduletype_resolver({}, {}),
    ).locations


def test_external_module_type_local_variable_has_no_cross_unit_definition_key() -> None:
    lib_picture = parse_source_text(
        _source(
            "TYPEDEFINITIONS\n"
            "   Helper = MODULEDEFINITION DateCode_ 1\n"
            "   LOCALVARIABLES\n"
            "      LibLocal: integer;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*Helper*);\n",
            name="Lib",
        ),
        log_failures=False,
    )
    main_picture = parse_source_text(
        _source(
            "SUBMODULES\n   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper;\n",
            name="Main",
        ),
        log_failures=False,
    )
    lib = SattLineProgram(name="Lib", code=lib_picture)
    main = SattLineProgram(name="Main", code=main_picture, dependencies=("Lib",))
    programs = {"lib": lib, "main": main}
    entries = dependency_entries_from_programs(programs)
    lookup = {key: tuple(owners) for key, owners in entries.items()}
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)
    units: list[StorageUnitInput] = []
    for mapping_key, program in programs.items():
        records, _moduletypes = unit_declarations(program.code)
        units.append(
            StorageUnitInput(
                mapping_key=mapping_key,
                unit_key=UnitIdentity.of(program.name).key,
                program=program,
                type_graph=TypeGraph.from_datatypes(records),
            )
        )
    inventory = build_storage_inventory(
        units,
        moduletype_resolver=resolver,
        definition_key_for_location=lambda owner, path, name: None,
    )
    location = next(item for item in inventory.locations if item.display_path == "Main.Inst.LibLocal")
    assert location.definition_key is None


def test_external_module_type_specializes_caller_record_and_fields() -> None:
    lib_picture = parse_source_text(
        _source(
            "TYPEDEFINITIONS\n"
            "   Writer = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            "      Data: AnyType;\n"
            "      TagIn: IdentString;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "   EQUATIONBLOCK Write COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            "      WriteJournalEntry(Chan, TagIn, Stamp, Data, 0, Status);\n"
            "      Abs(Data.Value);\n"
            "   ENDDEF (*Writer*);\n",
            name="Lib",
        ),
        log_failures=False,
    )
    main_picture = parse_source_text(
        _source(
            "TYPEDEFINITIONS\n"
            "   RecA = RECORD DateCode_ 1\n"
            "      Value: real;\n"
            "   ENDDEF (*RecA*);\n"
            "LOCALVARIABLES\n"
            "   A: RecA;\n"
            "   Chan: JChannelType;\n"
            "   Stamp: Time;\n"
            "   Status: integer := 0;\n"
            "SUBMODULES\n"
            "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer (\n"
            "      Data => A,\n"
            '      TagIn => "TAG_A");\n',
            name="Main",
        ),
        log_failures=False,
    )
    project = SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=lib_picture),
            "Main": SattLineProgram(name="Main", code=main_picture, dependencies=("Lib",)),
        }
    )
    index = project.index
    layout = index.journal_facts.layouts[0]
    assert layout.layout.record_name == "RecA"
    assert [component.datatype for component in layout.layout.components] == ["real"]
    assert index.journal_facts.tags[0].tag is not None
    assert index.journal_facts.tags[0].tag.text == "TAG_A"
    value_definitions = index.definitions_of("Value", kind=SymbolKind.FIELD)
    assert value_definitions
    abs_call = next(call for call in index.instance_calls if call.name == "Abs")
    assert abs_call.argument_facts[0].datatype == "real"
    assert abs_call.argument_facts[0].reference_key == value_definitions[0].key
    assert any(location.display_path == "Main.A.Value" for location in index.storage_locations())


def test_context_owner_record_resolution_returns_none_when_unresolved() -> None:
    graph = TypeGraph.from_datatypes(
        (),
        record_resolver=lambda type_name, owner: None,
    ).with_context_owners((("unit", "main", None),))
    assert graph.record_in_context("MissingRecord") is None
