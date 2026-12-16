"""Regression tests for release-audit semantic fact fixes."""

from __future__ import annotations

from dataclasses import replace

from sattline_parser import parse_source_text
from sattline_parser.builtins.functions import BuiltinFunction, get_function_signature
from sattline_parser.models.ast_model import (
    BasePicture,
    Equation,
    ModuleCode,
    ModuleHeader,
    SourceSpan,
)
from sattline_parser.models.expressions import Assignment, FuncCall, IfStmt, VarRef
from sattline_parser.project import (
    CallKind,
    DefinitionNamespace,
    EventDefinitionFact,
    EventObjectOperation,
    JournalCallLayoutFact,
    JournalLayoutComparisonFact,
    JournalLayoutCompatibility,
    JournalLayoutComponent,
    JournalLayoutMismatch,
    JournalLayoutRole,
    JournalLayoutStatus,
    JournalRecordLayout,
    ProjectIndex,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    SemanticCallSite,
    SymbolKind,
    compare_journal_layouts,
    event_condition_name_fact,
    journal_tag_identity,
)
from sattline_parser.project.semantic_facts import (
    JournalAssociation,
    JournalAssociationStatus,
    JournalIdentity,
    _collect_assignments,
    _FactBuilder,
    _if_end_offset,
    _span_of,
)
from sattline_parser.validation.mapping_storage import FieldPath, StorageIdentity
from sattline_parser.validation.type_graph import RecordDef, TypeGraph

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""


def _source(
    name: str,
    *,
    typedefs: str = "",
    locals_block: str = "",
    module_code: str = "",
) -> str:
    return (
        _HEADER.format(name=name)
        + f"""
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
{typedefs}{locals_block}
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
{module_code}ENDDEF (*BasePicture*);
"""
    )


def _index(name: str, source: str) -> ProjectIndex:
    code = parse_source_text(source)
    project = SattLineProject.from_programs({name: SattLineProgram(name=name, code=code)})
    return project.index


def _signature(name: str) -> BuiltinFunction:
    signature = get_function_signature(name)
    assert signature is not None
    return signature


def _call(
    *,
    name: str,
    target: str,
    owner: str = "OWNER",
    source: str = "Probe.s",
    offset: int = 100,
) -> ResolvedCall:
    return ResolvedCall(
        owner=owner,
        program="Probe",
        source=source,
        file=source,
        library=None,
        name=name,
        target=target,
        signature=_signature(target),
        call_kind=CallKind.PROCEDURE,
        line=1,
        column=1,
        length=1,
        module_path=("Probe",),
        span=SourceSpan(start=offset, end=offset + 1, line=1, column=1),
        argument_facts=(),
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )


def _shared_storage(owner: str, module_path: tuple[str, ...], segments: tuple[str, ...]) -> StorageIdentity:
    return StorageIdentity(
        owner=owner,
        module_path=module_path,
        folded_segments=segments,
        field_offset=FieldPath(),
    )


def _definition(key: str, *, kind: SymbolKind, name: str, owner: str = "OWNER") -> ResolvedDefinition:
    namespace = {
        SymbolKind.DATATYPE: DefinitionNamespace.DATATYPE,
        SymbolKind.VARIABLE: DefinitionNamespace.VARIABLE,
    }[kind]
    return ResolvedDefinition(
        key=key,
        owner=owner,
        program="Probe",
        namespace=namespace,
        name=name,
        kind=kind,
        datatype="integer",
        module_path=("Probe",),
        display_path=f"Probe.{name}",
        field_path=(),
        file="Probe.s",
        library=None,
        source="Probe.s",
        span=None,
        initializer=None,
        modifiers=(),
    )


def test_event_condition_change_uses_storage_identity_when_field_declaration_is_shared() -> None:
    source = _source(
        "EventProbe",
        typedefs="""TYPEDEFINITIONS
   AlarmRec = RECORD DateCode_ 1
      AlarmObject: tObject;
      EventState: integer;
      Monitored: boolean;
      OldMonitored: boolean;
      EventText: string;
      TransitionTime: Time;
   ENDDEF (*AlarmRec*);
""",
        locals_block="""LOCALVARIABLES
   PumpA: AlarmRec;
   PumpB: AlarmRec;
   Status: integer := 0;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      DefineEventCondition(PumpA.AlarmObject, "PumpA_Event", PumpA.EventState, 1, 10, PumpA.EventText, 1, 0, 1, PumpA.TransitionTime, PumpA.Monitored, PumpA.OldMonitored, Status);
      DefineEventCondition(PumpB.AlarmObject, "PumpB_Event", PumpB.EventState, 1, 10, PumpB.EventText, 1, 0, 1, PumpB.TransitionTime, PumpB.Monitored, PumpB.OldMonitored, Status);
      EventConditionChange(PumpB.AlarmObject, Status);
""",
    )
    index = _index("EventProbe", source)
    pump_a, pump_b = index.event_facts.definitions
    assert pump_a.condition_name.name == "PumpA_Event"
    assert pump_b.condition_name.name == "PumpB_Event"
    assert pump_a.event_object_reference_key == pump_b.event_object_reference_key
    assert pump_a.event_object_reference_key is not None
    assert pump_a.event_object_storage is not None
    assert pump_b.event_object_storage is not None
    assert pump_a.event_object_storage != pump_b.event_object_storage

    change = next(
        fact for fact in index.event_facts.object_calls if fact.operation is EventObjectOperation.CONDITION_CHANGE
    )
    assert change.definition_call is pump_b.call
    assert change.definition_name == "PumpB_Event"
    assert change.event_object_storage == pump_b.event_object_storage
    assert change.accesses
    assert all(
        access.storage is not None and access.storage.folded_segments[0] == "PUMPB" for access in change.accesses
    )
    assert not any(
        access.storage is not None and access.storage.folded_segments[0] == "PUMPA" for access in change.accesses
    )


def test_event_definition_fallback_requires_unambiguous_declaration_key() -> None:
    builder = _FactBuilder(definitions={}, assignments={})
    call = _call(name="DefineEventCondition", target="defineeventcondition")
    no_name = event_condition_name_fact(None)
    first = EventDefinitionFact(
        call=call,
        condition_name=no_name,
        event_object_reference_key="SHARED",
        event_object_storage=None,
        variables=(),
    )
    second = EventDefinitionFact(
        call=call,
        condition_name=no_name,
        event_object_reference_key="SHARED",
        event_object_storage=None,
        variables=(),
    )
    builder.event_definitions.extend((first, second))
    assert builder._find_event_definition("SHARED", None) is None

    unique_builder = _FactBuilder(definitions={}, assignments={})
    unique_builder.event_definitions.append(first)
    assert unique_builder._find_event_definition("SHARED", None) is first
    different_storage = _shared_storage("OWNER", ("Probe",), ("OTHER",))
    assert unique_builder._find_event_definition("SHARED", different_storage) is None


def test_different_journals_with_same_tag_are_not_compared() -> None:
    source = _source(
        "JournalProbe",
        locals_block="""LOCALVARIABLES
   JournalOne: JChannelType;
   JournalTwo: JChannelType;
   IntValue: integer := 0;
   BoolValue: boolean := False;
   TimeVal: Time;
   TagIndex: integer := -1;
   Status: integer := 0;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      WriteJournalEntry(JournalOne, "Production", TimeVal, IntValue, TagIndex, Status);
      ReadNextJournalEntry(JournalTwo, "Production", TimeVal, BoolValue, True, Status);
""",
    )
    index = _index("JournalProbe", source)
    write, read = index.journal_facts.layouts
    assert write.role is JournalLayoutRole.WRITE_ENTRY
    assert read.role is JournalLayoutRole.READ_DESTINATION
    assert write.journal.channel_storage is not None
    assert read.journal.channel_storage is not None
    assert write.journal.channel_storage != read.journal.channel_storage
    assert compare_journal_layouts(write.layout, read.layout).status is JournalLayoutStatus.INCOMPATIBLE
    assert index.journal_facts.layout_comparisons == ()


def test_same_journal_across_units_is_compared() -> None:
    builder = _FactBuilder(definitions={}, assignments={})
    write_call = _call(name="WriteJournalEntry", target="writejournalentry")
    read_call = _call(
        name="ReadNextJournalEntry",
        target="readnextjournalentry",
        owner="OTHER",
        source="Other.s",
    )
    shared_journal = JournalIdentity(
        channel_storage=_shared_storage("SHARED", ("Shared",), ("JOURNAL",)),
    )
    write_layout = JournalRecordLayout(
        record_name="Rec",
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "integer"),),
    )
    read_layout = JournalRecordLayout(
        record_name="Rec",
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "boolean"),),
    )
    builder.journal_layouts.extend(
        (
            JournalCallLayoutFact(
                call=write_call,
                argument_position=4,
                parameter="Variable",
                role=JournalLayoutRole.WRITE_ENTRY,
                layout=write_layout,
                journal=shared_journal,
            ),
            JournalCallLayoutFact(
                call=read_call,
                argument_position=4,
                parameter="Variable",
                role=JournalLayoutRole.READ_DESTINATION,
                layout=read_layout,
                journal=shared_journal,
            ),
        )
    )
    builder.tag_by_call[
        (write_call.owner, write_call.source, write_call.offset, write_call.name, write_call.instance_path)
    ] = journal_tag_identity("Production")
    builder.tag_by_call[
        (read_call.owner, read_call.source, read_call.offset, read_call.name, read_call.instance_path)
    ] = journal_tag_identity("Production")
    builder.build_layout_comparisons()
    assert len(builder.journal_layout_comparisons) == 1
    comparison = builder.journal_layout_comparisons[0]
    assert comparison.write_call is write_call
    assert comparison.read_call is read_call
    assert comparison.association.status is JournalAssociationStatus.SAME
    assert comparison.association.same_journal is True
    assert comparison.association.tag is not None
    assert comparison.association.tag.text == "Production"
    assert comparison.compatibility.status is JournalLayoutStatus.INCOMPATIBLE
    assert comparison.compatibility.mismatch is JournalLayoutMismatch.TYPE


def test_uncertain_journal_association_is_explicitly_unresolved() -> None:
    source = _source(
        "JournalProbe",
        locals_block="""LOCALVARIABLES
   JournalOne: JChannelType;
   IntValue: integer := 0;
   BoolValue: boolean := False;
   TimeVal: Time;
   TagIndex: integer := -1;
   Status: integer := 0;
   JournalOp: AsyncOperation;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      WriteJouSingleEntry("Node", "Journal", "Production", TimeVal, IntValue, JournalOp, Status);
      ReadNextJournalEntry(JournalOne, "Production", TimeVal, BoolValue, True, Status);
""",
    )
    index = _index("JournalProbe", source)
    write, read = index.journal_facts.layouts
    assert write.journal.has_journal_name
    assert write.journal.channel_storage is None
    assert read.journal.channel_storage is not None
    assert read.journal.has_journal_name is False
    assert compare_journal_layouts(write.layout, read.layout).status is JournalLayoutStatus.INCOMPATIBLE
    assert len(index.journal_facts.layout_comparisons) == 1
    comparison = index.journal_facts.layout_comparisons[0]
    assert comparison.tag is not None and comparison.tag.text == "Production"
    assert comparison.association.status is JournalAssociationStatus.UNRESOLVED
    assert comparison.association.same_journal is None
    assert comparison.compatibility.status is JournalLayoutStatus.UNRESOLVED
    assert comparison.compatibility.mismatch is JournalLayoutMismatch.UNRESOLVED
    assert comparison.compatibility.compatible is None


def _tag_for_body(module_code: str, *, initial_tag: str = "INITIAL") -> str | None:
    source = _source(
        "CondProbe",
        locals_block=f"""LOCALVARIABLES
   Jch: JChannelType;
   Flag: boolean := False;
   TimeVal: Time;
   IntValue: integer := 0;
   TagIndex: integer := -1;
   Status: integer := 0;
   Tag: string := "{initial_tag}";
""",
        module_code=f"""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
{module_code}""",
    )
    index = _index("CondProbe", source)
    write = index.journal_facts.tags[0]
    assert write.written == "Tag"
    return None if write.tag is None else write.tag.text


def test_unknown_assignment_invalidates_previous_literal() -> None:
    tag = _tag_for_body(
        """      Tag = "PRODUCT_A";
      Tag = SomeDynamicCall();
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
"""
    )
    assert tag is None


def test_unknown_assignment_blocks_initializer_fallback() -> None:
    tag = _tag_for_body(
        """      Tag = SomeDynamicCall();
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
""",
        initial_tag="PRODUCT_A",
    )
    assert tag is None


def test_conditional_different_branch_values_leave_unknown() -> None:
    tag = _tag_for_body(
        """      Tag = "PRODUCT_A";
      IF Flag THEN
         Tag = "PRODUCT_X";
      ELSE
         Tag = "PRODUCT_Y";
      ENDIF;
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
"""
    )
    assert tag is None


def test_conditional_branch_assignment_does_not_leak() -> None:
    tag = _tag_for_body(
        """      Tag = "PRODUCT_A";
      IF Flag THEN
         Tag = "PRODUCT_B";
      ENDIF;
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
"""
    )
    assert tag is None


def test_conditional_same_branch_value_remains_known() -> None:
    tag = _tag_for_body(
        """      Tag = "PRODUCT_A";
      IF Flag THEN
         Tag = "COMMON";
      ELSE
         Tag = "COMMON";
      ENDIF;
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
"""
    )
    assert tag == "COMMON"


def test_conditional_branch_preserving_existing_value_remains_known() -> None:
    tag = _tag_for_body(
        """      Tag = "PRODUCT_A";
      IF Flag THEN
         Tag = "PRODUCT_A";
      ENDIF;
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
"""
    )
    assert tag == "PRODUCT_A"


def test_conditional_branch_calls_see_branch_local_assignment() -> None:
    source = _source(
        "CondProbe",
        locals_block="""LOCALVARIABLES
   Jch: JChannelType;
   Flag: boolean := False;
   TimeVal: Time;
   IntValue: integer := 0;
   TagIndex: integer := -1;
   Status: integer := 0;
   Tag: string := "INITIAL";
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Tag = "PRODUCT_A";
      IF Flag THEN
         Tag = "PRODUCT_B";
         OpenJournalChannel(Jch, "Node", "Journal", True, Status);
         WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
      ELSE
         OpenJournalChannel(Jch, "Node", "Journal", True, Status);
         WriteJournalEntry(Jch, Tag, TimeVal, IntValue, TagIndex, Status);
      ENDIF;
""",
    )
    index = _index("CondProbe", source)
    tags = [None if fact.tag is None else fact.tag.text for fact in index.journal_facts.tags if fact.written == "Tag"]
    assert tags == ["PRODUCT_B", "PRODUCT_A"]


def test_collect_assignments_conditional_merge_marks_differing_values_unknown() -> None:
    picture = BasePicture(
        header=ModuleHeader(name="Probe"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    code=[
                        Assignment(
                            target=VarRef(name="Tag"),
                            value="PRODUCT_A",
                            span=SourceSpan(start=10, end=11, line=1, column=1),
                        ),
                        IfStmt(
                            branches=(
                                (
                                    VarRef(name="Flag"),
                                    (
                                        Assignment(
                                            target=VarRef(name="Tag"),
                                            value="PRODUCT_X",
                                            span=SourceSpan(start=30, end=31, line=2, column=1),
                                        ),
                                    ),
                                ),
                                (
                                    VarRef(name="Other"),
                                    (
                                        Assignment(
                                            target=VarRef(name="Tag"),
                                            value="PRODUCT_Y",
                                            span=SourceSpan(start=50, end=51, line=3, column=1),
                                        ),
                                    ),
                                ),
                            ),
                            else_block=(
                                Assignment(
                                    target=VarRef(name="Tag"),
                                    value="PRODUCT_A",
                                    span=SourceSpan(start=70, end=71, line=4, column=1),
                                ),
                            ),
                            span=SourceSpan(start=20, end=80, line=2, column=1),
                        ),
                        Assignment(
                            target=VarRef(name="After"),
                            value=1,
                            span=SourceSpan(start=90, end=91, line=5, column=1),
                        ),
                    ]
                )
            ]
        ),
    )
    assignments = _collect_assignments(picture, "Probe")
    tag_events = [item for item in assignments if item.name_key == "TAG"]
    assert [item.value for item in tag_events] == ["PRODUCT_A", "PRODUCT_X", "PRODUCT_Y", "PRODUCT_A", None]
    assert tag_events[1].active_until == 50
    assert tag_events[2].active_until == 70
    assert tag_events[3].active_until == 80
    assert tag_events[4].offset == 80
    assert tag_events[4].active_until is None

    builder = _FactBuilder(definitions={}, assignments={"OWNER": assignments})
    call = _call(name="WriteJournalEntry", target="writejournalentry", offset=100)
    site = SemanticCallSite(
        call=call,
        arguments=(VarRef("Tag"),),
        scope=None,
        type_graph=TypeGraph.from_datatypes(()),
        program_code=picture,
    )
    assert builder.latest_assignment(site, "Tag") is None
    assert builder.resolve_argument_value(site, 1) is None


def test_unknown_assignment_record_is_unknown() -> None:
    picture = BasePicture(
        header=ModuleHeader(name="Probe"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    code=[
                        Assignment(
                            target=VarRef(name="Tag"),
                            value="PRODUCT_A",
                            span=SourceSpan(start=10, end=11, line=1, column=1),
                        ),
                        Assignment(
                            target=VarRef(name="Tag"),
                            value=FuncCall(name="SomeDynamicCall", args=()),
                            span=SourceSpan(start=20, end=21, line=2, column=1),
                        ),
                    ]
                )
            ]
        ),
    )
    assignments = _collect_assignments(picture, "Probe")
    assert [(item.name_key, item.value) for item in assignments] == [("TAG", "PRODUCT_A"), ("TAG", None)]
    builder = _FactBuilder(definitions={}, assignments={"OWNER": assignments})
    call = _call(name="WriteJournalEntry", target="writejournalentry", offset=100)
    site = SemanticCallSite(
        call=call,
        arguments=(VarRef("Tag"),),
        scope=None,
        type_graph=TypeGraph.from_datatypes(()),
        program_code=picture,
    )
    assert builder.latest_assignment(site, "Tag") is None
    assert builder.resolve_argument_value(site, 1) is None


def test_journal_identity_association_properties_and_defaults() -> None:
    assert JournalIdentity().known is False
    assert JournalIdentity(channel_storage=_shared_storage("OWNER", ("Probe",), ("JCH",))).known is True
    assert JournalIdentity(journal_node="Node", journal_name="Journal").known is True
    assert JournalAssociation(status=JournalAssociationStatus.DIFFERENT).same_journal is False
    assert JournalAssociation(status=JournalAssociationStatus.UNRESOLVED).same_journal is None

    call = _call(name="WriteJournalEntry", target="writejournalentry")
    layout = JournalRecordLayout(
        record_name="Rec",
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "integer"),),
    )
    compatibility = JournalLayoutCompatibility(
        left=layout,
        right=layout,
        status=JournalLayoutStatus.UNRESOLVED,
        mismatch=JournalLayoutMismatch.UNRESOLVED,
    )
    comparison = JournalLayoutComparisonFact(
        write_call=call,
        read_call=call,
        write_argument_position=4,
        read_argument_position=4,
        tag=None,
        compatibility=compatibility,
    )
    assert comparison.association.status is JournalAssociationStatus.UNRESOLVED
    assert comparison.association.write_journal == JournalIdentity()

    builder = _FactBuilder(definitions={}, assignments={})
    shared_storage = _shared_storage("OWNER", ("Probe",), ("JCH",))
    identity = JournalIdentity(
        channel_storage=shared_storage,
        journal_node="Node",
        journal_name="Journal",
    )
    assert builder._canonical_journal_identity(identity) is identity
    assert builder._canonical_journal_identity(JournalIdentity()) == JournalIdentity()
    builder.channel_journal_names[shared_storage] = ("Node", "Journal")
    assert builder._canonical_journal_identity(identity) is identity
    unknown = replace(identity, journal_node=None, journal_name=None)
    canonical = builder._canonical_journal_identity(unknown)
    assert (canonical.journal_node, canonical.journal_name) == ("Node", "Journal")


def test_span_and_if_control_flow_edges() -> None:
    assert _span_of(object()) is None
    start = SourceSpan(start=0, end=100, line=1, column=1)
    body_span = SourceSpan(start=10, end=20, line=1, column=11)
    else_span = SourceSpan(start=30, end=40, line=2, column=1)
    condition_span = SourceSpan(start=1, end=2, line=1, column=2)

    no_own_span = IfStmt(
        branches=((VarRef("Flag", span=condition_span), (Assignment(VarRef("X"), 1, span=body_span),)),),
        else_block=(
            Assignment(VarRef("Y"), 2, span=None),
            Assignment(VarRef("Z"), 3, span=else_span),
        ),
        span=None,
    )
    assert _if_end_offset(no_own_span) == else_span.end
    empty_span = IfStmt(branches=((True, (Assignment(VarRef("Z"), 1, span=None),)),), else_block=None, span=None)
    assert _if_end_offset(empty_span) is None

    spanless = BasePicture(
        header=ModuleHeader(name="Probe"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    code=[
                        Assignment(target=VarRef("Skipped"), value=2, span=None),
                        IfStmt(branches=((True, ()),), else_block=None, span=None),
                        IfStmt(
                            branches=((True, (Assignment(target=VarRef("Inner"), value=1, span=None),)),),
                            else_block=None,
                            span=start,
                        ),
                    ]
                )
            ]
        ),
    )
    assert _collect_assignments(spanless, "Probe") == ()

    conditions = BasePicture(
        header=ModuleHeader(name="Probe"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    code=[
                        IfStmt(
                            branches=(
                                (
                                    VarRef("Flag", span=condition_span),
                                    (
                                        Assignment(VarRef("X"), 1, span=body_span),
                                        Assignment(VarRef("Y"), FuncCall("Dynamic", ()), span=body_span),
                                        Assignment(VarRef("Z"), 1, span=body_span),
                                    ),
                                ),
                            ),
                            else_block=(
                                Assignment(VarRef("X"), 2, span=else_span),
                                Assignment(VarRef("Y"), 3, span=else_span),
                            ),
                            span=start,
                        )
                    ]
                )
            ]
        ),
    )
    assignments = _collect_assignments(conditions, "Probe")
    merged_unknown = [item for item in assignments if item.offset == start.end]
    assert {item.name_key for item in merged_unknown} == {"X", "Y", "Z"}
    assert all(item.value is None for item in merged_unknown)


def test_record_owner_lookup_fallback_edges() -> None:
    record = RecordDef(
        name="Rec",
        fields_by_key={},
        owner=("unit", "core", None),
    )
    empty = _FactBuilder(definitions={}, assignments={})
    assert empty._record_owner_unit_key(record, "FALLBACK") == "FALLBACK"
    non_record = _definition("V", kind=SymbolKind.VARIABLE, name="Rec", owner="CORE")
    other_record = _definition("D", kind=SymbolKind.DATATYPE, name="Rec", owner="OTHER")
    mismatched = _FactBuilder(
        definitions={},
        assignments={},
        definitions_list=(non_record, other_record),
    )
    assert mismatched._record_owner_unit_key(record, "FALLBACK") == "FALLBACK"
    local_record = RecordDef(name="Rec", fields_by_key={}, owner=("local", None, None))
    assert empty._record_owner_unit_key(local_record, "FALLBACK") == "FALLBACK"


def test_open_journal_channel_with_non_string_node_and_name_and_cross_unit_identity() -> None:
    non_string = _source(
        "OpenProbe",
        locals_block="""LOCALVARIABLES
   Jch: JChannelType;
   NodeVal: integer := 0;
   NameVal: integer := 0;
   Status: integer := 0;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OpenJournalChannel(Jch, NodeVal, NameVal, True, Status);
""",
    )
    index = _index("OpenProbe", non_string)
    assert index.journal_facts.actions == ()

    source_a = _source(
        "UnitA",
        locals_block="""LOCALVARIABLES
   Jch: JChannelType;
   IntValue: integer := 0;
   TimeVal: Time;
   TagIndex: integer := -1;
   Status: integer := 0;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      WriteJournalEntry(Jch, "Production", TimeVal, IntValue, TagIndex, Status);
""",
    )
    source_b = _source(
        "UnitB",
        locals_block="""LOCALVARIABLES
   Jch: JChannelType;
   BoolValue: boolean := False;
   TimeVal: Time;
   Status: integer := 0;
""",
        module_code="""ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OpenJournalChannel(Jch, "Node", "Journal", True, Status);
      ReadNextJournalEntry(Jch, "Production", TimeVal, BoolValue, True, Status);
""",
    )
    project = SattLineProject.from_programs(
        {
            "UnitA": SattLineProgram(name="UnitA", code=parse_source_text(source_a)),
            "UnitB": SattLineProgram(name="UnitB", code=parse_source_text(source_b)),
        }
    )
    comparisons = project.index.journal_facts.layout_comparisons
    assert len(comparisons) == 1
    comparison = comparisons[0]
    assert comparison.association.status is JournalAssociationStatus.SAME
    assert comparison.compatibility.status is JournalLayoutStatus.INCOMPATIBLE
    assert comparison.write_call.owner == "UNITA"
    assert comparison.read_call.owner == "UNITB"

    source_other = source_b.replace('"Journal"', '"Other"')
    different = SattLineProject.from_programs(
        {
            "UnitA": SattLineProgram(name="UnitA", code=parse_source_text(source_a)),
            "UnitB": SattLineProgram(name="UnitB", code=parse_source_text(source_other)),
        }
    )
    assert different.index.journal_facts.layout_comparisons == ()
