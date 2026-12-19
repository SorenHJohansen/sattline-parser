"""Tests for the public project record graph and storage conformance."""

from __future__ import annotations

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import DataType, SourceSpan, Variable
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.project import (
    SattLineProgram,
    SattLineProject,
    StorageBudget,
    SymbolKind,
)
from sattline_parser.project import storage as storage_module
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.resolution import moduletype_resolver
from sattline_parser.project.semantic_facts import _FactBuilder
from sattline_parser.project.storage import (
    StorageUnitInput,
    StorageUnresolvedReason,
    build_storage_inventory,
)
from sattline_parser.semantics import (
    LeafIssueKind,
    LeafOrder,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    expand_leaf_paths,
    variable_modifiers,
)
from sattline_parser.validation.type_graph import TypeGraph


def _source(
    name: str,
    *,
    typedefs: tuple[str, ...] = (),
    locals_: tuple[str, ...] = (),
    code: tuple[str, ...] = (),
) -> str:
    typedef_block = f"TYPEDEFINITIONS\n{''.join(typedefs)}" if typedefs else ""
    local_block = f"LOCALVARIABLES\n{''.join(locals_)}" if locals_ else ""
    module_code = (
        "ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "".join(f"      {line}\n" for line in code)
        if code
        else ""
    )
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        f"{typedef_block}"
        f"{local_block}"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"{module_code}"
        "ENDDEF (*BasePicture*);\n"
    )


def _record(name: str, *fields: Variable, span: SourceSpan | None = None) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=list(fields),
        declaration_span=span,
    )


def _project_program(name: str, *, typedefs: tuple[str, ...] = (), locals_: tuple[str, ...] = ()) -> SattLineProgram:
    return SattLineProgram(
        name=name,
        code=parse_source_text(_source(name, typedefs=typedefs, locals_=locals_), log_failures=False),
    )


def test_project_record_graph_is_public_cached_and_owner_aware() -> None:
    local_signal = "   BooleanSignal = RECORD DateCode_ 1\n      LocalField: integer;\n   ENDDEF (*BooleanSignal*);\n"
    dependency_signal = "   BooleanSignal = RECORD DateCode_ 2\n      DepField: real;\n   ENDDEF (*BooleanSignal*);\n"
    project = SattLineProject.from_programs(
        {
            "Lib": _project_program("Lib", typedefs=(dependency_signal,)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(
                    _source("Main", typedefs=(local_signal,), locals_=("   Data: BooleanSignal;\n",)),
                    log_failures=False,
                ),
                dependencies=("Lib",),
            ),
            "Main2": SattLineProgram(
                name="Main2",
                code=parse_source_text(_source("Main2"), log_failures=False),
                dependencies=("Lib",),
            ),
        }
    )
    index = project.index
    graph = index.type_graph("Main")
    assert isinstance(graph, RecordGraph)
    assert index.type_graph("Main") is graph
    assert graph is not index.type_graph("Main2")

    main_owner = RecordOwner(kind=RecordOwnerKind.UNIT, unit="Main")
    local = graph.lookup_record("BooleanSignal", owner=main_owner)
    assert local.kind is OutcomeKind.RESOLVED
    assert local.record is not None
    assert local.record.field_names == ("LocalField",)

    main2_graph = index.type_graph("Main2")
    main2_owner = RecordOwner(kind=RecordOwnerKind.UNIT, unit="Main2")
    inherited = main2_graph.lookup_record("BooleanSignal", owner=main2_owner)
    assert inherited.kind is OutcomeKind.INHERITED
    assert inherited.outcome.inherited_from is not None
    assert inherited.record is not None
    assert inherited.record.field_names == ("DepField",)
    builtin = main2_graph.lookup_record("StepStatus", owner=main2_owner)
    assert builtin.kind is OutcomeKind.RESOLVED
    assert builtin.record is not None
    assert builtin.record.shape.kind.value == "builtin"

    try:
        index.type_graph("Missing")
    except KeyError as exc:
        assert "no loaded program" in str(exc)
    else:
        raise AssertionError("unknown unit must raise KeyError")


def test_project_record_graph_uses_identity_unit_and_library_not_view_keys() -> None:
    program = SattLineProgram(
        name="Straße",
        code=parse_source_text(
            _source(
                "Straße",
                typedefs=("   LocalRec = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*LocalRec*);\n",),
                locals_=("   Data: LocalRec;\n",),
            ),
            log_failures=False,
        ),
        library="LibraryA",
    )
    project = SattLineProject.from_programs({"strasse": program})
    graph = project.index.type_graph("Straße")
    owner = RecordOwner(kind=RecordOwnerKind.UNIT, unit="Straße", library="LibraryA")
    expected_owner = RecordOwner(
        kind=RecordOwnerKind.UNIT,
        unit=UnitIdentity.of("Straße").key,
        library="LibraryA",
    )
    resolved = graph.lookup_record("LocalRec", owner=owner)
    assert resolved.kind is OutcomeKind.RESOLVED
    assert resolved.record is not None
    assert resolved.record.owner == expected_owner
    assert resolved.owner == expected_owner
    repeated = graph.lookup_record("LocalRec", owner=owner)
    assert repeated.kind is OutcomeKind.RESOLVED
    assert repeated.record is not None
    assert repeated.record.owner == expected_owner
    wrong_library = graph.lookup_record(
        "LocalRec",
        owner=RecordOwner(kind=RecordOwnerKind.UNIT, unit="Straße", library="OtherLib"),
    )
    assert wrong_library.kind is OutcomeKind.UNRESOLVED


def test_project_record_graph_nested_record_switches_to_defining_unit() -> None:
    lib_a = (
        "   Inner = RECORD DateCode_ 1\n"
        "      Value: integer;\n"
        "   ENDDEF (*Inner*);\n"
        "   Outer = RECORD DateCode_ 2\n"
        "      Child: Inner;\n"
        "   ENDDEF (*Outer*);\n"
    )
    lib_b = "   Inner = RECORD DateCode_ 3\n      Other: boolean;\n   ENDDEF (*Inner*);\n"
    project = SattLineProject.from_programs(
        {
            "LibA": _project_program("LibA", typedefs=(lib_a,)),
            "LibB": _project_program("LibB", typedefs=(lib_b,)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(_source("Main"), log_failures=False),
                dependencies=("LibA", "LibB"),
            ),
        }
    )
    graph = project.index.type_graph("Main")
    main_owner = RecordOwner(kind=RecordOwnerKind.UNIT, unit="Main")
    direct = graph.lookup_record("Inner", owner=main_owner)
    assert direct.record is not None
    assert direct.record.field_names == ("Other",)
    assert direct.owner is not None and direct.owner.unit == "LIBB"

    nested = graph.lookup_field_path("Outer", ["Child", "Value"], owner=main_owner)
    assert nested.kind is OutcomeKind.INHERITED
    assert nested.outcome.inherited_from is not None
    assert nested.outcome.inherited_from.unit == "LIBA"
    assert [field.name for field in nested.fields] == ["Child", "Value"]
    assert nested.outcome.datatype == "integer"
    wrong = graph.lookup_field_path("Outer", ["Child", "Other"], owner=main_owner)
    assert wrong.kind is OutcomeKind.UNRESOLVED
    assert wrong.reason is OutcomeReason.UNKNOWN_FIELD


def test_public_field_modifiers_match_index_and_storage_projection() -> None:
    source = _source(
        "Modifiers",
        typedefs=(
            "   Inner = RECORD DateCode_ 1\n"
            "      Value: real State OpSave := 0.0;\n"
            '      Tag: string Const := "";\n'
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 2\n"
            "      Child: Inner;\n"
            "   ENDDEF (*Outer*);\n",
        ),
        locals_=("   Data: Outer;\n",),
    )
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name="Modifiers", code=picture)
    project = SattLineProject.from_programs({"Modifiers": program})
    index = project.index
    graph = index.type_graph("Modifiers")
    inner = graph.lookup_record("Inner")
    assert inner.record is not None
    value_field = inner.record.field("Value")
    tag_field = inner.record.field("Tag")
    assert value_field is not None and tag_field is not None
    assert value_field.declaration is not None and tag_field.declaration is not None
    assert value_field.modifiers == ("state", "opsave")
    assert tag_field.modifiers == ("const",)
    value_definition = index.definitions_of("Value", kind=SymbolKind.FIELD)[0]
    tag_definition = index.definitions_of("Tag", kind=SymbolKind.FIELD)[0]
    assert value_definition.modifiers == value_field.modifiers == variable_modifiers(value_field.declaration)
    assert tag_definition.modifiers == tag_field.modifiers == variable_modifiers(tag_field.declaration)
    locations = {location.display_path: location for location in index.storage_locations("Modifiers")}
    assert locations["Modifiers.Data.Child.Value"].modifiers == value_field.modifiers
    assert locations["Modifiers.Data.Child.Tag"].modifiers == tag_field.modifiers


def test_storage_locations_match_leaf_expansion_for_records() -> None:
    source = _source(
        "StorageMatch",
        typedefs=(
            "   Inner = RECORD DateCode_ 1\n"
            "      Value: real State OpSave := 0.0;\n"
            "      Flag: boolean State := False;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 2\n"
            "      Child: Inner;\n"
            '      Tag: string Const := "";\n'
            "   ENDDEF (*Outer*);\n",
        ),
        locals_=("   Data: Outer;\n   Plain: integer := 0;\n",),
    )
    project = SattLineProject.from_programs(
        {"StorageMatch": SattLineProgram(name="StorageMatch", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.type_graph("StorageMatch")
    outer = expand_leaf_paths(graph, "Outer")
    locations = {location.display_path: location for location in index.storage_locations("StorageMatch")}
    record_locations = {
        tuple(path.split(".")[2:]): locations[path] for path in locations if path.startswith("StorageMatch.Data.")
    }
    assert set(record_locations) == set(outer.paths)
    for leaf in outer.leaves:
        location = record_locations[leaf.path]
        assert location.datatype == leaf.datatype_text
        assert location.modifiers == leaf.modifiers
        assert location.const == leaf.const
        assert location.state == leaf.state
    plain = locations["StorageMatch.Plain"]
    assert plain.datatype == "integer"
    assert plain.modifiers == ()


def test_storage_unresolved_facts_match_leaf_issues_and_layout() -> None:
    source = _source(
        "StorageGaps",
        typedefs=(
            "   HasOpaque = RECORD DateCode_ 1\n"
            "      Blob: ByteRecord;\n"
            "      Ref: tObject;\n"
            "   ENDDEF (*HasOpaque*);\n"
            "   Loop = RECORD DateCode_ 2\n"
            "      Next: Loop;\n"
            "   ENDDEF (*Loop*);\n",
        ),
        locals_=("   OpaqueData: HasOpaque;\n   LoopData: Loop;\n   UnknownData: MissingType;\n",),
    )
    project = SattLineProject.from_programs(
        {"StorageGaps": SattLineProgram(name="StorageGaps", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.type_graph("StorageGaps")
    inventory = index.storage_inventory_for("StorageGaps")
    reasons = {(fact.path, fact.reason) for fact in inventory.unresolved}

    opaque_issues = expand_leaf_paths(graph, "HasOpaque").issues
    assert [issue.kind for issue in opaque_issues] == [LeafIssueKind.UNPROVEN_SHAPE, LeafIssueKind.OPAQUE_TYPE]
    assert ("StorageGaps", "OpaqueData", "Blob") in {
        fact.path for fact in inventory.unresolved if fact.reason is StorageUnresolvedReason.UNMODELED_RECORD
    }
    assert ("StorageGaps", "OpaqueData", "Ref") in {
        fact.path for fact in inventory.unresolved if fact.reason is StorageUnresolvedReason.UNMODELED_RECORD
    }

    loop_issues = expand_leaf_paths(graph, "Loop").issues
    assert [issue.kind for issue in loop_issues] == [LeafIssueKind.CYCLE]
    assert (("StorageGaps", "LoopData", "Next"), StorageUnresolvedReason.RECORD_CYCLE) in reasons

    unknown_issues = expand_leaf_paths(graph, "MissingType").issues
    assert [issue.kind for issue in unknown_issues] == [LeafIssueKind.UNKNOWN_RECORD]
    assert (("StorageGaps", "UnknownData"), StorageUnresolvedReason.UNKNOWN_DATATYPE) in reasons

    layout = _FactBuilder.create((), index.definitions).make_layout(
        index._type_graph("StorageGaps"), "HasOpaque", "STORAGEGAPS"
    )
    assert layout is not None
    assert layout.complete is False
    assert [component.name for component in layout.components] == [issue.path[0] for issue in opaque_issues]
    assert [component.datatype for component in layout.components] == [
        "ByteRecord",
        "tObject",
    ]


def test_storage_keeps_terminal_locations_for_fieldless_empty_opaque_and_cyclic_variables() -> None:
    source = _source(
        "TerminalStorage",
        typedefs=(
            "   Empty = RECORD DateCode_ 1\n"
            "   ENDDEF (*Empty*);\n"
            "   Loop = RECORD DateCode_ 2\n"
            "      Next: Loop;\n"
            "   ENDDEF (*Loop*);\n"
            "   Opaque = RECORD DateCode_ 3\n"
            "      Blob: ByteRecord;\n"
            "      Ref: tObject;\n"
            "   ENDDEF (*Opaque*);\n",
        ),
        locals_=(
            "   ArrayData: ArrayObject;\n",
            "   EmptyData: Empty;\n",
            "   OpaqueData: Opaque;\n",
            "   LoopData: Loop;\n",
            "   UnknownData: MissingType;\n",
        ),
    )
    project = SattLineProject.from_programs(
        {"TerminalStorage": SattLineProgram(name="TerminalStorage", code=parse_source_text(source, log_failures=False))}
    )
    inventory = project.index.storage_inventory_for("TerminalStorage")
    locations = {location.display_path: location for location in inventory.locations}
    assert locations["TerminalStorage.ArrayData"].datatype == "ArrayObject"
    assert locations["TerminalStorage.EmptyData"].datatype == "Empty"
    assert locations["TerminalStorage.OpaqueData.Blob"].datatype == "ByteRecord"
    assert locations["TerminalStorage.OpaqueData.Ref"].datatype == "tObject"
    assert locations["TerminalStorage.LoopData.Next"].datatype == "Loop"
    assert locations["TerminalStorage.UnknownData"].datatype == "MissingType"

    reasons = {(fact.path, fact.reason) for fact in inventory.unresolved}
    assert (("TerminalStorage", "OpaqueData", "Blob"), StorageUnresolvedReason.UNMODELED_RECORD) in reasons
    assert (("TerminalStorage", "OpaqueData", "Ref"), StorageUnresolvedReason.UNMODELED_RECORD) in reasons
    assert (("TerminalStorage", "LoopData", "Next"), StorageUnresolvedReason.RECORD_CYCLE) in reasons
    assert (("TerminalStorage", "UnknownData"), StorageUnresolvedReason.UNKNOWN_DATATYPE) in reasons


def test_storage_ambiguous_record_and_depth_budget_route_through_shared_core() -> None:
    duplicate_a = _record("Dup", Variable(name="X", datatype="integer"))
    duplicate_b = _record("Dup", Variable(name="Y", datatype="real"))
    picture = parse_source_text(
        _source("AmbiguousStorage", locals_=("   Data: Dup;\n",)),
        log_failures=False,
    )
    program = SattLineProgram(name="AmbiguousStorage", code=picture)
    unit = StorageUnitInput(
        mapping_key="AmbiguousStorage",
        unit_key=UnitIdentity.of("AmbiguousStorage").key,
        program=program,
        type_graph=TypeGraph.from_datatypes([duplicate_a, duplicate_b]),
    )
    inventory = build_storage_inventory([unit], moduletype_resolver=moduletype_resolver({}, {}))
    fact = next(item for item in inventory.unresolved if item.path == ("AmbiguousStorage", "Data"))
    assert fact.reason is StorageUnresolvedReason.UNKNOWN_DATATYPE
    assert fact.detail == "unknown record datatype Dup"

    nested = _source(
        "DepthBudget",
        typedefs=(
            "   Inner = RECORD DateCode_ 1\n"
            "      Value: real := 0.0;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 2\n"
            "      Child: Inner;\n"
            "      Tail: integer;\n"
            "   ENDDEF (*Outer*);\n",
        ),
        locals_=("   Data: Outer;\n",),
    )
    depth_project = SattLineProject.from_programs(
        {"DepthBudget": SattLineProgram(name="DepthBudget", code=parse_source_text(nested, log_failures=False))}
    )
    depth_index = depth_project.index
    expansion = depth_index.storage_expansion("DepthBudget", budget=StorageBudget(max_depth=1))
    assert expansion.budget_exhausted is True
    limit = next(
        fact for fact in expansion.inventory.unresolved if fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
    )
    assert limit.kind == "depth"
    assert limit.detail == "storage expansion depth exceeds 1"
    assert not any("Data.Child.Value" in location.display_path for location in expansion.inventory.locations)
    assert any(location.display_path == "DepthBudget.Data.Tail" for location in expansion.inventory.locations)

    reason, detail = storage_module._storage_issue_detail(LeafIssueKind.UNKNOWN_FIELD, "Rec", "missing")
    assert reason is StorageUnresolvedReason.UNKNOWN_FIELD
    assert detail == "missing"


def test_semantic_layout_matches_leaf_expansion_for_complete_records() -> None:
    source = _source(
        "LayoutMatch",
        typedefs=(
            "   Inner = RECORD DateCode_ 1\n"
            "      Value: real := 0.0;\n"
            "      Flag: boolean := False;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 2\n"
            "      Child: Inner;\n"
            "      Count: integer := 0;\n"
            "   ENDDEF (*Outer*);\n",
        ),
    )
    project = SattLineProject.from_programs(
        {"LayoutMatch": SattLineProgram(name="LayoutMatch", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.type_graph("LayoutMatch")
    expansion = expand_leaf_paths(graph, "Outer", order=LeafOrder.SOURCE)
    layout = _FactBuilder.create((), index.definitions).make_layout(
        index._type_graph("LayoutMatch"), "Outer", "LAYOUTMATCH"
    )
    assert layout is not None
    assert layout.complete is True
    assert [component.name for component in layout.components] == [".".join(leaf.path) for leaf in expansion.leaves]
    assert [component.datatype for component in layout.components] == [leaf.datatype_text for leaf in expansion.leaves]
