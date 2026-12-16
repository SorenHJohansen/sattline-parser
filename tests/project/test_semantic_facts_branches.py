"""Branch and edge coverage for journal and event semantic facts."""

from __future__ import annotations

from dataclasses import replace

from sattline_parser.builtins.functions import BuiltinFunction, get_function_signature
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    FrameModule,
    InteractObject,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.clauses import AssignClause, FlagClause
from sattline_parser.models.expressions import Assignment, UnaryOp, VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    ArgumentKind,
    CallArgumentFact,
    CallKind,
    DefinitionNamespace,
    EventDefinitionFact,
    EventFailureKind,
    EventMissingBehavior,
    EventNameIssue,
    EventObjectOperation,
    EventPropertyRole,
    EventTriggerAction,
    EventVariableRole,
    JournalCallLayoutFact,
    JournalLayoutComponent,
    JournalLayoutMismatch,
    JournalLayoutRole,
    JournalLayoutStatus,
    JournalRecordLayout,
    JournalTagIndexState,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedDefinition,
    SemanticCallSite,
    SemanticFacts,
    SemanticUnitContext,
    SymbolKind,
    classify_event_condition_name,
    classify_journal_tag_index,
    compare_journal_layouts,
    event_condition_name_fact,
    journal_tag_identity,
)
from sattline_parser.project.semantic_facts import (
    JournalAssociationStatus,
    JournalIdentity,
    _AssignmentLiteral,
    _classify_trigger_action,
    _collect_assignments,
    _FactBuilder,
    _module_path_for_parents,
    _storage_contains,
    _unwrap_literal,
)
from sattline_parser.validation.mapping_storage import (
    FieldPath,
    StorageIdentity,
    resolve_variable_storage,
)
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph


def _signature(name: str) -> BuiltinFunction:
    signature = get_function_signature(name)
    assert signature is not None
    return signature


def _call(
    *,
    name: str = "Probe",
    target: str | None = None,
    signature: BuiltinFunction | None = None,
    owner: str = "OWNER",
    module_path: tuple[str, ...] = ("Probe",),
    source: str = "Probe.s",
    offset: int = 100,
    argument_facts: tuple[CallArgumentFact, ...] = (),
) -> ResolvedCall:
    return ResolvedCall(
        owner=owner,
        program="Probe",
        source=source,
        file="Probe.s",
        library=None,
        name=name,
        target=target,
        signature=signature,
        call_kind=CallKind.PROCEDURE,
        line=1,
        column=1,
        length=1,
        module_path=module_path,
        span=SourceSpan(start=offset, end=offset + 1, line=1, column=1),
        argument_facts=argument_facts,
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )


def _site(
    call: ResolvedCall,
    arguments: tuple[object, ...] = (),
    *,
    scope: Scope | None = None,
    type_graph: TypeGraph | None = None,
) -> SemanticCallSite:
    return SemanticCallSite(
        call=call,
        arguments=arguments,
        scope=scope,
        type_graph=type_graph if type_graph is not None else TypeGraph.from_datatypes(()),
        program_code=BasePicture(header=ModuleHeader(name="Probe")),
    )


def _builder() -> _FactBuilder:
    return _FactBuilder(definitions={}, assignments={})


def _definition(
    key: str,
    *,
    kind: SymbolKind,
    name: str,
    owner: str = "OWNER",
    module_path: tuple[str, ...] = ("Probe",),
    field_path: tuple[str, ...] = (),
    initializer: bool | int | float | str | None = None,
) -> ResolvedDefinition:
    namespace_by_kind = {
        SymbolKind.DATATYPE: DefinitionNamespace.DATATYPE,
        SymbolKind.FIELD: DefinitionNamespace.FIELD,
        SymbolKind.VARIABLE: DefinitionNamespace.VARIABLE,
    }
    namespace = namespace_by_kind.get(kind, DefinitionNamespace.VARIABLE)
    return ResolvedDefinition(
        key=key,
        owner=owner,
        program="Probe",
        namespace=namespace,
        name=name,
        kind=kind,
        datatype="integer",
        module_path=module_path,
        display_path=".".join((*module_path, name)),
        field_path=field_path,
        file="Probe.s",
        library=None,
        source="Probe.s",
        span=None,
        initializer=initializer,
        modifiers=(),
    )


def _record(name: str, fields: list[tuple[str, str]]) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=[Variable(name=field_name, datatype=datatype) for field_name, datatype in fields],
    )


def _identity(
    owner: str = "OWNER", module_path: tuple[str, ...] = ("Probe",), segments: tuple[str, ...] = ("REC",)
) -> StorageIdentity:
    offset = FieldPath(tuple(segments[1:]))
    return StorageIdentity(owner=owner, module_path=module_path, folded_segments=segments, field_offset=offset)


def test_fact_dataclass_properties_and_classifiers_cover_edges() -> None:
    empty = JournalRecordLayout(record_name=None, definition_key=None, components=(), complete=False)
    complete = JournalRecordLayout(
        record_name=None,
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "integer"),),
    )
    assert compare_journal_layouts(empty, complete).compatible is None
    assert compare_journal_layouts(complete, empty).status is JournalLayoutStatus.UNRESOLVED
    assert compare_journal_layouts(complete, empty).mismatch is JournalLayoutMismatch.UNRESOLVED

    call = _call()
    definition = EventDefinitionFact(
        call=call,
        condition_name=event_condition_name_fact("_Event"),
        event_object_reference_key=None,
        event_object_storage=None,
        variables=(),
    )
    assert definition.variable(EventVariableRole.STATE) is None
    assert SemanticFacts().call_relationships == ()

    unicode_tag = journal_tag_identity("Ω")
    assert unicode_tag.encoded == "Ω".encode()
    assert unicode_tag.byte_length == 2
    assert classify_journal_tag_index(None).state is JournalTagIndexState.UNKNOWN
    assert classify_event_condition_name(None).identifier_valid is None
    unicode_name = classify_event_condition_name("Ωmega")
    assert unicode_name.byte_length == len("Ωmega".encode())
    assert classify_event_condition_name("-Bad").issues == (
        EventNameIssue.INVALID_CHARACTER,
        EventNameIssue.INVALID_FIRST_CHARACTER,
    )
    assert event_condition_name_fact("Valid").call is None


def test_unwrap_literal_and_module_path_helper_branches() -> None:
    assert _unwrap_literal(True) is True
    assert _unwrap_literal(7) == 7
    assert _unwrap_literal(1.5) == 1.5
    assert _unwrap_literal("text") == "text"
    assert _unwrap_literal(UnaryOp("-", 5)) == -5
    assert _unwrap_literal(UnaryOp("+", 5.0)) == 5.0
    assert _unwrap_literal(UnaryOp("-", "text")) is None
    assert _unwrap_literal(UnaryOp("+", True)) is None
    assert _unwrap_literal(object()) is None

    base = BasePicture(header=ModuleHeader(name="Base"))
    frame = FrameModule(header=ModuleHeader(name="Frame"))
    single = SingleModule(header=ModuleHeader(name="Single"))
    moduletype = ModuleTypeDef(name="Type")
    instance = ModuleTypeInstance(header=ModuleHeader(name="Inst"), moduletype_name="Type")
    assert _module_path_for_parents((base, frame, moduletype, instance, single), "Program") == (
        "Program",
        "Frame",
        "TypeDef:Type",
        "Inst",
        "Single",
    )


def test_storage_contains_all_branch_edges() -> None:
    destination = _identity(segments=("REC",))
    contained = _identity(segments=("REC", "FIELD"))
    assert _storage_contains(None, contained) == (None, None)
    assert _storage_contains(destination, None) == (None, None)
    assert _storage_contains(destination, _identity(owner="OTHER", segments=("REC", "FIELD"))) == (False, None)
    assert _storage_contains(destination, _identity(module_path=("OTHER",), segments=("REC", "FIELD"))) == (
        False,
        None,
    )
    assert _storage_contains(destination, _identity(segments=("OTHER", "FIELD"))) == (False, None)
    assert _storage_contains(destination, contained) == (True, ("FIELD",))


def test_resolved_variable_storage_property() -> None:
    scope = Scope(
        owner="OWNER",
        module_path=("Probe",),
        declarations={"Value": Variable(name="Value", datatype=ScalarDatatype.INTEGER)},
    )
    resolved = resolve_variable_storage("Value", scope)
    assert resolved.resolved is True
    unresolved = resolve_variable_storage("Missing", scope)
    assert unresolved.resolved is False


def test_fact_builder_argument_helper_edges() -> None:
    builder = _builder()
    call = _call()
    site = _site(call)
    assert builder.argument_fact(site, 0) is None
    assert builder.argument_fact(site, 1) is None
    assert builder.raw_argument(site, 0) is None
    assert builder.raw_argument(site, 1) is None

    no_signature = replace(call, signature=None)
    assert builder.parameter_position(no_signature, "Tag") is None
    assert builder.parameter_position(no_signature, "Tag", 7) == 7
    assert builder.parameter_direction(no_signature, 1) is None
    assert builder.parameter_name(no_signature, 1) is None

    assert builder.written_argument(_site(call, (object(),)), 1) is None
    assert builder.resolve_argument_value(_site(call, (object(),)), 1) is None
    assert builder.argument_storage(_site(call, (object(),)), 1) is None
    assert builder.argument_storage(_site(call, (VarRef("Value"),)), 1) is None
    assert builder.argument_datatype(_site(call, (object(),)), 1) is None
    fact_without_key = CallArgumentFact(
        position=1,
        kind=ArgumentKind.VARIABLE,
        datatype="integer",
        direction="in",
        literal=None,
        reference_key=None,
        text="Missing",
        span=None,
    )
    assert builder.argument_datatype(_site(call, (object(),), scope=None), 1) is None
    assert builder.argument_datatype(_site(replace(call, argument_facts=(fact_without_key,)), ()), 1) == "integer"


def test_fact_builder_latest_assignment_and_reference_resolution_edges() -> None:
    builder = _FactBuilder(
        definitions={},
        assignments={
            "OWNER": (
                _AssignmentLiteral(module_path=("Probe",), name_key=fold_identifier("Index"), offset=10, value=0),
                _AssignmentLiteral(module_path=("Probe",), name_key=fold_identifier("Index"), offset=20, value=5),
            )
        },
    )
    call = _call()
    site = _site(call, (VarRef("Index"),))
    assert builder.resolve_argument_value(site, 1) == 5
    assert builder.latest_assignment(_site(replace(call, span=None), (VarRef("Index"),)), "Index") is None

    missing_fact = CallArgumentFact(
        position=1,
        kind=ArgumentKind.VARIABLE,
        datatype=None,
        direction=None,
        literal=None,
        reference_key=None,
        text="Missing",
        span=None,
    )
    no_key_call = replace(call, argument_facts=(missing_fact,))
    assert (
        _FactBuilder(definitions={}, assignments={}).resolve_argument_value(_site(no_key_call, (VarRef("Missing"),)), 1)
        is None
    )

    missing_definition = replace(missing_fact, reference_key="ABSENT")
    assert (
        _FactBuilder(definitions={}, assignments={}).resolve_argument_value(
            _site(replace(call, argument_facts=(missing_definition,)), (VarRef("Value"),)), 1
        )
        is None
    )

    no_initializer = _definition("K", kind=SymbolKind.VARIABLE, name="Value", initializer=None)
    with_definition = _FactBuilder(definitions={"K": no_initializer}, assignments={})
    assert (
        with_definition.resolve_argument_value(
            _site(replace(call, argument_facts=(missing_definition,)), (VarRef("Value"),)), 1
        )
        is None
    )


def test_fact_builder_definition_key_lookup_edges() -> None:
    empty = _builder()
    assert empty.record_definition_key_for("Rec", "OWNER") is None
    assert empty.field_definition_key_for("Rec", "Value", "OWNER") is None

    one_record = _definition(
        "D1", kind=SymbolKind.DATATYPE, name="Rec", owner="OTHER", module_path=("Probe", "TypeDef:Rec")
    )
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=(one_record,))
    assert builder.record_definition_key_for("Rec", "OWNER") == "D1"
    other_record = _definition(
        "D2", kind=SymbolKind.DATATYPE, name="Rec", owner="OTHER2", module_path=("Probe", "TypeDef:Rec")
    )
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=(one_record, other_record))
    assert builder.record_definition_key_for("Rec", "OWNER") is None

    wrong_kind = _definition("V", kind=SymbolKind.VARIABLE, name="Value")
    empty_field = _definition("F0", kind=SymbolKind.FIELD, name="Value", module_path=(), field_path=("Value",))
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=(wrong_kind, empty_field))
    assert builder.field_definition_key_for("Rec", "Value", "OWNER") is None

    one_field = _definition(
        "F1",
        kind=SymbolKind.FIELD,
        name="Value",
        owner="OTHER",
        module_path=("Probe", "TypeDef:Rec"),
        field_path=("Value",),
    )
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=(one_field,))
    assert builder.field_definition_key_for("Rec", "Value", "OWNER") == "F1"
    second_field = _definition(
        "F2",
        kind=SymbolKind.FIELD,
        name="Value",
        owner="OTHER2",
        module_path=("Probe", "TypeDef:Rec"),
        field_path=("Value",),
    )
    builder = _FactBuilder(definitions={}, assignments={}, definitions_list=(one_field, second_field))
    assert builder.field_definition_key_for("Rec", "Value", "OWNER") is None


def test_fact_builder_layout_edges() -> None:
    builder = _builder()
    call = _call()
    builder.layout_from_datatype(
        TypeGraph.from_datatypes(()),
        "MissingRecord",
        call=call,
        position=1,
        parameter="Variable",
        role=JournalLayoutRole.WRITE_ENTRY,
    )
    assert builder.journal_layouts == []

    graph = TypeGraph.from_datatypes(())
    opaque_layout = builder.make_layout(graph, "ByteRecord", "OWNER")
    assert opaque_layout is not None and opaque_layout.complete is False
    assert builder.make_layout(graph, "MissingRecord", "OWNER") is None
    scalar_layout = builder.make_layout(graph, "integer", "OWNER")
    assert scalar_layout is not None and scalar_layout.record_name is None

    inner = _record("Inner", [("Value", "integer")])
    outer = _record("Outer", [("Nested", "Inner"), ("Missing", "MissingRecord")])
    outer_complete = _record("OuterComplete", [("Nested", "Inner"), ("Count", "integer")])
    with_incomplete = _record("WithIncomplete", [("Blob", "ByteRecord")])
    cycle = _record("Cycle", [("Next", "Cycle")])
    nested_graph = TypeGraph.from_datatypes([inner, outer, outer_complete, with_incomplete, cycle])
    missing_layout = builder.make_layout(nested_graph, "Outer", "OWNER")
    assert missing_layout is not None
    assert missing_layout.complete is False
    assert [component.name for component in missing_layout.components] == ["Nested.Value", "Missing"]
    complete_layout = builder.make_layout(nested_graph, "OuterComplete", "OWNER")
    assert complete_layout is not None and complete_layout.complete is True
    assert [component.name for component in complete_layout.components] == ["Nested.Value", "Count"]
    incomplete_layout = builder.make_layout(nested_graph, "WithIncomplete", "OWNER")
    assert incomplete_layout is not None and incomplete_layout.complete is False
    cycle_layout = builder.make_layout(nested_graph, "Cycle", "OWNER")
    assert cycle_layout is not None and cycle_layout.complete is True


def test_fact_builder_journal_edge_branches() -> None:
    builder = _builder()
    open_call = _call(
        name="OpenJournalChannel", target="openjournalchannel", signature=_signature("openjournalchannel")
    )
    open_site = _site(open_call)
    builder._build_journal_action_fact(open_site, "deletejournalentries", 1, None)
    assert builder.journal_actions == []

    read_call = _call(
        name="ReadNextJournalEntry", target="readnextjournalentry", signature=_signature("readnextjournalentry")
    )
    read_site = _site(read_call, (object(), object(), object(), object(), object(), object()))
    builder._build_journal_action_fact(read_site, "readnextjournalentry", 2, journal_tag_identity("Dictionary"))
    action = builder.journal_actions[0]
    assert action.supported is None
    assert action.rejection_reason is not None
    assert action.rejection_reason.value == "unknown-destination"

    status_builder = _builder()
    status_builder._build_journal_status_effect(open_site, None)
    assert status_builder.journal_effects == []
    status_builder._build_journal_status_effect(open_site, 5)
    assert len(status_builder.journal_effects) == 1
    status_builder._build_journal_status_effect(open_site, 5)
    assert len(status_builder.journal_effects) == 1

    assert _FactBuilder._record_field_position("NoSuchRecord", "Status") is None
    assert _FactBuilder._record_field_position("JChannelType", "NoSuchField") is None


def test_fact_builder_layout_comparison_matches_same_journal_across_owners() -> None:
    builder = _builder()
    write_call = _call(
        name="WriteJournalEntry",
        target="writejournalentry",
        signature=_signature("writejournalentry"),
    )
    read_call = replace(write_call, owner="OTHER", source="Other.s")
    layout = JournalRecordLayout(
        record_name="Rec",
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "integer"),),
    )
    shared_journal = JournalIdentity(channel_storage=_identity(segments=("JOURNAL",)))
    builder.journal_layouts.append(
        JournalCallLayoutFact(
            call=write_call,
            argument_position=4,
            parameter="Variable",
            role=JournalLayoutRole.WRITE_ENTRY,
            layout=layout,
            journal=shared_journal,
        )
    )
    builder.journal_layouts.append(
        JournalCallLayoutFact(
            call=read_call,
            argument_position=4,
            parameter="Variable",
            role=JournalLayoutRole.READ_DESTINATION,
            layout=layout,
            journal=shared_journal,
        )
    )
    builder.tag_by_call[
        (write_call.owner, write_call.source, write_call.offset, write_call.name, write_call.instance_path)
    ] = journal_tag_identity("Tag")
    builder.tag_by_call[
        (read_call.owner, read_call.source, read_call.offset, read_call.name, read_call.instance_path)
    ] = journal_tag_identity("Tag")
    builder.build_layout_comparisons()
    assert len(builder.journal_layout_comparisons) == 1
    comparison = builder.journal_layout_comparisons[0]
    assert comparison.association.status is JournalAssociationStatus.SAME
    assert comparison.association.same_journal is True
    assert comparison.compatibility.compatible is True


def test_fact_builder_event_name_and_definition_edges() -> None:
    builder = _builder()
    no_signature = _site(_call(name="DefineEventCondition", target="defineeventcondition"))
    builder._build_event_name_fact(no_signature)
    assert builder.event_names == []

    out_call = _call(
        name="GetFirstEventMgrList",
        target="getfirsteventmgrlist",
        signature=_signature("getfirsteventmgrlist"),
    )
    builder._build_event_name_fact(_site(out_call))
    assert builder.event_names == []

    builder._build_event_definition(no_signature)
    assert len(builder.event_definitions) == 1
    assert builder.event_definitions[0].condition_name.name is None


def test_fact_builder_event_constraint_unknown_edges() -> None:
    builder = _builder()
    define_call = _call(
        name="DefineEventCondition",
        target="defineeventcondition",
        signature=_signature("defineeventcondition"),
    )
    site = _site(define_call)
    assert builder._constraint_raw_int(site, None) is None

    builder._build_class_constraint(site, 4)
    builder._build_severity_constraint(site, 5)
    builder._build_time_filter_constraint(site, 8)
    builder._build_event_type_constraint(site)
    builder._build_event_initial_state(site)
    assert [fact.kind.value for fact in builder.event_constraints] == [
        "class",
        "severity",
        "time-filter",
        "event-type",
        "initial-state",
    ]
    assert all(fact.raw_value is None for fact in builder.event_constraints)

    unsupported = _site(_call())
    builder._build_event_type_constraint(unsupported)
    builder._build_event_initial_state(unsupported)
    assert len(builder.event_constraints) == 5


def test_fact_builder_trigger_invalid_type_and_none_action() -> None:
    call = _call(name="TriggerEvent", target="triggerevent", signature=_signature("triggerevent"))
    site = _site(call, ("_Event_1", 1, 10, "text", 1, 7, "Time", 1, True, "Status"))
    builder = _builder()
    builder._build_trigger_fact(site)
    assert len(builder.event_triggers) == 1
    fact = builder.event_triggers[0]
    assert fact.failure is EventFailureKind.INVALID_EVENT_TYPE
    assert fact.event_type_raw == 7
    assert len(builder.event_constraints) == 1
    assert _classify_trigger_action(None) == (
        EventTriggerAction.INVALID,
        None,
        EventMissingBehavior.UNKNOWN,
    )


def test_fact_builder_event_object_lookup_and_hidden_access_edges() -> None:
    builder = _builder()
    call = _call()
    identity = _identity(segments=("EVENT",))
    definition = EventDefinitionFact(
        call=call,
        condition_name=event_condition_name_fact("_Event"),
        event_object_reference_key="OTHER",
        event_object_storage=identity,
        variables=(),
    )
    builder.event_definitions.append(definition)
    assert builder._find_event_definition("MISSING", identity) is definition
    assert builder._find_event_definition("MISSING", None) is None
    assert builder._find_event_definition(None, identity) is definition
    assert builder._event_object_accesses(definition, EventObjectOperation.CONDITION_CHANGE) == ()
    assert builder._event_object_accesses(None, EventObjectOperation.CONDITION_CHANGE) == ()
    assert builder._event_object_accesses(definition, EventObjectOperation.RESET_DELAY) == ()


def test_fact_builder_interactor_flag_and_expression_values() -> None:
    builder = _builder()
    unit = SemanticUnitContext(
        owner="OWNER",
        program="Probe",
        file="Probe.s",
        library=None,
        source="Probe.s",
        type_graph=TypeGraph.from_datatypes(()),
        program_code=BasePicture(header=ModuleHeader(name="Probe")),
    )
    obj = InteractObject(
        type="ComButProc_",
        properties={
            "flags": [FlagClause(name="Event_Text_"), FlagClause(name="Event_Severity_")],
            "assigns": [AssignClause(name="Event_Class_", value=VarRef(name="VarName"))],
        },
    )
    fact = builder._build_interactor_fact(unit, obj, ("Probe",))
    assert [prop.role for prop in fact.properties] == [
        EventPropertyRole.TEXT,
        EventPropertyRole.SEVERITY,
        EventPropertyRole.CLASS,
    ]
    assert [prop.value_kind for prop in fact.properties] == ["flag", "flag", "expression"]
    assert all(prop.value is None for prop in fact.properties)
    assert fact.missing_roles == (EventPropertyRole.TAG,)


def test_collect_assignments_records_known_and_unknown_values() -> None:
    picture = BasePicture(
        header=ModuleHeader(name="Probe"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    code=[
                        Assignment(
                            target=VarRef(name="Index"),
                            value=5,
                            span=SourceSpan(start=10, end=11, line=2, column=1),
                        ),
                        Assignment(
                            target=VarRef(name="Other"),
                            value=VarRef(name="Source"),
                            span=SourceSpan(start=20, end=21, line=3, column=1),
                        ),
                    ]
                )
            ]
        ),
    )
    assignments = _collect_assignments(picture, "Probe")
    assert len(assignments) == 2
    assert assignments[0].name_key == fold_identifier("Index")
    assert assignments[0].value == 5
    assert assignments[1].name_key == fold_identifier("Other")
    assert assignments[1].value is None


def test_fact_builder_journal_unresolved_and_non_channel_targets() -> None:
    builder = _builder()
    init_call = _call(
        name="InitializeJournal",
        target="initializejournal",
        signature=_signature("initializejournal"),
    )
    builder.build_journal(_site(init_call))
    assert builder.journal_layouts == []
    assert builder.journal_filtered_reads == []

    write_call = _call(
        name="WriteJournalEntry",
        target="writejournalentry",
        signature=_signature("writejournalentry"),
    )
    builder.build_journal(_site(write_call))
    assert builder.journal_layouts == []
    assert len(builder.journal_tags) == 1
    assert builder.journal_tags[0].tag is None
    assert len(builder.journal_effects) == 3

    read_call = _call(
        name="ReadNextJournalEntry",
        target="readnextjournalentry",
        signature=_signature("readnextjournalentry"),
    )
    builder.build_journal(_site(read_call))
    assert builder.journal_layouts == []

    channel_builder = _builder()
    open_call = _call(
        name="OpenJournalChannel",
        target="openjournalchannel",
        signature=_signature("openjournalchannel"),
    )
    channel_builder._build_journal_channel_facts(_site(open_call), "openjournalchannel", None)
    assert channel_builder.journal_channel_effects
    assert len(channel_builder.journal_effects) == 1

    filtered_builder = _builder()
    filtered_call = _call(
        name="ReadJournalEntryFilt",
        target="readjournalentryfilt",
        signature=_signature("readjournalentryfilt"),
    )
    filtered_builder._build_filtered_read_fact(_site(filtered_call))
    assert len(filtered_builder.journal_filtered_reads) == 1
    assert filtered_builder.journal_filtered_reads[0].key_contained_in_destination is None
    assert filtered_builder.journal_effects == []


def test_fact_builder_event_unresolved_clamp_trigger_and_object_edges() -> None:
    builder = _builder()
    no_signature = _site(_call())
    builder._build_event_clamp_facts(no_signature, include_time_filter=True)
    builder._build_event_clamp_facts(no_signature, include_time_filter=False)
    assert builder.event_constraints == []

    trigger_call = _call(
        name="TriggerEvent",
        target="triggerevent",
        signature=_signature("triggerevent"),
    )
    builder._build_trigger_fact(_site(trigger_call))
    assert len(builder.event_triggers) == 1
    assert builder.event_triggers[0].event_type_raw is None
    assert builder.event_constraints == []

    change_call = _call(
        name="EventConditionChange",
        target="eventconditionchange",
        signature=_signature("eventconditionchange"),
    )
    builder._build_event_object_call(_site(change_call), "eventconditionchange")
    assert len(builder.event_object_calls) == 1
    assert builder.event_object_calls[0].definition_call is None
    assert builder.event_time_filter_effects
