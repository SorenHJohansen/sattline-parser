"""Focused tests for the Wave 11 journal and event semantic facts."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser import parse_source_file
from sattline_parser.project import (
    EVENT_PENDING_TIME_FILTER_STATUS,
    EVENT_QUEUE_OUTPUT_LAYOUT,
    JOURNAL_DICTIONARY_TAG,
    JOURNAL_TAG_KEY_BYTES,
    EventConstraintKind,
    EventConstraintOutcome,
    EventFailureKind,
    EventGroupPresence,
    EventMissingBehavior,
    EventNameIssue,
    EventObjectOperation,
    EventPendingTimeFilterMeaning,
    EventPropertyRole,
    EventTriggerAction,
    EventVariableAccessKind,
    EventVariableRole,
    JournalAction,
    JournalDictionaryTagReason,
    JournalLayoutComparisonFact,
    JournalLayoutMismatch,
    JournalLayoutStatus,
    JournalTagIndexFact,
    JournalTagIndexState,
    ProjectIndex,
    SattLineProgram,
    SattLineProject,
    SemanticRelationshipKind,
    classify_event_condition_name,
    classify_journal_tag_index,
    compare_journal_layouts,
    journal_tag_identity,
)
from sattline_parser.project.semantic_facts import JournalLayoutComponent, JournalRecordLayout

_FIXTURE = Path(__file__).parents[1] / "fixtures" / "semantic" / "journal_event_facts.s"


@pytest.fixture(scope="module")
def project() -> SattLineProject:
    code = parse_source_file(_FIXTURE)
    return SattLineProject.from_programs({"SemanticFactsProbe": SattLineProgram(name="SemanticFactsProbe", code=code)})


@pytest.fixture(scope="module")
def index(project: SattLineProject) -> ProjectIndex:
    return project.index


def _comparison(index: ProjectIndex, tag: str) -> JournalLayoutComparisonFact:
    matches = [
        comparison
        for comparison in index.journal_facts.layout_comparisons
        if comparison.tag is not None and comparison.tag.text == tag
    ]
    assert len(matches) == 1
    return matches[0]


def test_journal_layout_compatibility_uses_positional_resolved_datatypes(index: ProjectIndex) -> None:
    rename = _comparison(index, "LayoutTag")
    reorder = _comparison(index, "ReorderTag")
    reorder_fixture = _comparison(index, "LayoutTag2")
    count = _comparison(index, "LayoutTag3")
    type_mismatch = _comparison(index, "LayoutTag4")

    assert rename.compatibility.status is JournalLayoutStatus.COMPATIBLE
    assert rename.compatibility.mismatch is JournalLayoutMismatch.NONE
    assert reorder.compatibility.status is JournalLayoutStatus.COMPATIBLE
    assert reorder_fixture.compatibility.status is JournalLayoutStatus.INCOMPATIBLE
    assert reorder_fixture.compatibility.mismatch is JournalLayoutMismatch.TYPE
    assert count.compatibility.mismatch is JournalLayoutMismatch.COUNT
    assert type_mismatch.compatibility.mismatch is JournalLayoutMismatch.TYPE

    layouts = [fact for fact in index.journal_facts.layouts if fact.layout.record_name in {"LayoutA", "LayoutB"}]
    layout_a = next(fact for fact in layouts if fact.layout.record_name == "LayoutA")
    layout_b = next(fact for fact in layouts if fact.layout.record_name == "LayoutB")
    assert layout_a.layout.definition_key is not None
    assert layout_b.layout.definition_key is not None
    assert [component.name for component in layout_a.layout.components] == ["X", "Y"]
    assert [component.name for component in layout_b.layout.components] == ["RenamedX", "RenamedY"]
    assert [component.datatype for component in layout_a.layout.components] == ["integer", "real"]
    assert [component.datatype for component in layout_b.layout.components] == ["integer", "real"]
    assert all(component.definition_key is not None for component in layout_a.layout.components)
    assert [component.field_offset for component in layout_a.layout.components] == [("X",), ("Y",)]


def test_compare_journal_layouts_direct_contract() -> None:
    left = JournalRecordLayout(
        record_name="Left",
        definition_key=None,
        components=(
            JournalLayoutComponent(1, "A", "integer"),
            JournalLayoutComponent(2, "B", "integer"),
        ),
    )
    reordered = JournalRecordLayout(
        record_name="Right",
        definition_key=None,
        components=(
            JournalLayoutComponent(1, "Other", "integer"),
            JournalLayoutComponent(2, "Name", "integer"),
        ),
    )
    different = JournalRecordLayout(
        record_name="Different",
        definition_key=None,
        components=(
            JournalLayoutComponent(1, "A", "real"),
            JournalLayoutComponent(2, "B", "integer"),
        ),
    )
    shorter = JournalRecordLayout(
        record_name="Shorter",
        definition_key=None,
        components=(JournalLayoutComponent(1, "A", "integer"),),
    )

    assert compare_journal_layouts(left, reordered).compatible is True
    assert compare_journal_layouts(left, different).compatible is False
    assert compare_journal_layouts(left, shorter).mismatch is JournalLayoutMismatch.COUNT


def test_journal_tag_identity_is_case_sensitive_and_space_padded(index: ProjectIndex) -> None:
    tag = journal_tag_identity("Tag")
    assert tag.key == b"Tag" + b" " * (JOURNAL_TAG_KEY_BYTES - 3)
    assert len(tag.key) == JOURNAL_TAG_KEY_BYTES
    assert tag.byte_length == 3
    assert tag.beyond_limit is False
    assert tag.case_sensitive is True
    assert tag.matches(journal_tag_identity("tag")) is False
    assert journal_tag_identity("ABC").key != journal_tag_identity("abc").key

    long_fact = next(fact for fact in index.journal_facts.tags if fact.written == "LongTag")
    assert long_fact.tag is not None
    assert long_fact.tag.beyond_limit is True
    assert long_fact.tag.byte_length > JOURNAL_TAG_KEY_BYTES
    assert len(long_fact.tag.key) == JOURNAL_TAG_KEY_BYTES


def test_journal_tag_index_states_and_negative_write_update(index: ProjectIndex) -> None:
    direct = classify_journal_tag_index(-1)
    assert direct.state is JournalTagIndexState.INITIAL_NEGATIVE_ONE
    assert direct.uses_name_lookup is True
    assert direct.bypasses_name_lookup is False
    assert direct.success_may_update_argument is True

    zero = classify_journal_tag_index(0)
    positive = classify_journal_tag_index(3)
    below = classify_journal_tag_index(-2)
    assert zero.state is JournalTagIndexState.ZERO
    assert zero.success_may_update_argument is False
    assert positive.state is JournalTagIndexState.POSITIVE
    assert positive.uses_name_lookup is False
    assert positive.bypasses_name_lookup is True
    assert below.state is JournalTagIndexState.BELOW_NEGATIVE_ONE
    assert below.success_may_update_argument is True

    by_value: dict[int, JournalTagIndexFact] = {}
    for fact in index.journal_facts.tag_indices:
        if fact.value is not None:
            by_value[fact.value] = fact
    assert by_value[-1].state is JournalTagIndexState.INITIAL_NEGATIVE_ONE
    assert by_value[0].state is JournalTagIndexState.ZERO
    assert by_value[5].state is JournalTagIndexState.POSITIVE
    assert by_value[-2].state is JournalTagIndexState.BELOW_NEGATIVE_ONE
    assert all(fact.index_exposed for fact in index.journal_facts.tag_indices)

    negative_fact = next(fact for fact in index.journal_facts.tag_indices if fact.value == -1)
    assert negative_fact.argument_key is not None
    shared = index.journal_facts.tag_index_uses_for(negative_fact.argument_key)
    assert len(shared) >= 2
    assert any(
        effect.kind.value == "update" and effect.on_success_only
        for effect in index.journal_facts.effects
        if effect.call is negative_fact.call
    )


def test_filtered_read_containment_uses_resolved_offsets_and_alias_identity(index: ProjectIndex) -> None:
    aliased = next(fact for fact in index.journal_facts.filtered_reads if "Worker" in fact.call.module_path)
    outside = next(
        fact
        for fact in index.journal_facts.filtered_reads
        if fact.destination_reference_key is not None
        and fact.key_reference_key is not None
        and fact.call.module_path == ("SemanticFactsProbe",)
    )
    assert aliased.key_contained_in_destination is True
    assert aliased.destination_storage is not None
    assert aliased.key_storage is not None
    assert aliased.destination_storage.owner == aliased.key_storage.owner
    assert aliased.destination_storage.module_path == aliased.key_storage.module_path
    assert aliased.destination_storage.folded_segments == ("OUTREC",)
    assert aliased.key_storage.folded_segments == ("OUTREC", "KEY")
    assert aliased.destination_field_offset.folded_segments == ()
    assert aliased.key_field_offset.folded_segments == ("KEY",)
    assert aliased.key_offset_within_destination == ("KEY",)
    assert aliased.destination_key_read_before_replace is True
    assert aliased.destination_replaced is True
    assert aliased.status_written_on_failure is True

    assert outside.key_contained_in_destination is False
    assert outside.key_offset_within_destination is None

    effects = [effect for effect in index.journal_facts.effects if effect.call is aliased.call]
    read_key = next(
        effect
        for effect in effects
        if effect.kind.value == "read" and effect.argument_position == aliased.key_argument_position
    )
    write_destination = next(
        effect
        for effect in effects
        if effect.kind.value == "write" and effect.argument_position == aliased.destination_argument_position
    )
    status_effect = next(effect for effect in effects if effect.kind.value == "status-write")
    assert read_key.before_argument_position == aliased.destination_argument_position
    assert write_destination.argument_position == aliased.destination_argument_position
    assert status_effect.on_failure is True


def test_channel_status_and_explicit_status_are_separate_effects(index: ProjectIndex) -> None:
    operations = {fact.operation.value: fact for fact in index.journal_facts.channel_effects}
    for operation in ("open", "write", "read", "close"):
        fact = operations[operation]
        assert fact.channel_status_written is True
        assert fact.explicit_status_written is True
        assert fact.explicit_status_written_on_failure is True
        assert fact.channel_status_field_offset.folded_segments == ("STATUS",)
        assert fact.channel_status_field_index == 2
        assert fact.channel_status_storage is not None
        assert fact.explicit_status_storage is not None
        assert fact.channel_status_storage != fact.explicit_status_storage
    assert operations["write"].channel_status_via_input_declared_argument is True
    assert operations["read"].channel_status_via_input_declared_argument is True
    assert operations["open"].channel_status_via_input_declared_argument is False
    assert operations["close"].channel_status_via_input_declared_argument is False

    write_call = operations["write"].call
    effects = [effect for effect in index.journal_facts.effects if effect.call is write_call]
    assert any(effect.kind.value == "channel-status-write" for effect in effects)
    assert any(effect.kind.value == "status-write" and effect.on_failure for effect in effects)


def test_single_entry_write_is_not_a_journal_channel_operation(index: ProjectIndex) -> None:
    actions = [fact for fact in index.journal_facts.actions if fact.call.target == "writejousingleentry"]
    assert len(actions) == 1
    action = actions[0]
    assert action.action is JournalAction.WRITE
    assert action.tag is not None and action.tag.text == "SingleTag"
    assert action.destination_argument_position == 5
    assert not any(fact.call is action.call for fact in index.journal_facts.channel_effects)
    effects = [effect for effect in index.journal_facts.effects if effect.call is action.call]
    assert any(effect.kind.value == "write" and effect.argument_position == 5 for effect in effects)
    assert any(effect.kind.value == "status-write" and effect.argument_position == 7 for effect in effects)
    layout = next(fact for fact in index.journal_facts.layouts if fact.call is action.call)
    assert layout.layout.record_name == "LayoutA"


def test_dictionary_tag_is_a_distinct_action(index: ProjectIndex) -> None:
    dictionary_actions = [fact for fact in index.journal_facts.actions if fact.dictionary_tag]
    assert len(dictionary_actions) == 3
    assert all(fact.tag is not None and fact.tag.text == JOURNAL_DICTIONARY_TAG for fact in dictionary_actions)
    write = next(fact for fact in dictionary_actions if fact.action is JournalAction.DICTIONARY_WRITE)
    reads = [fact for fact in dictionary_actions if fact.action is JournalAction.DICTIONARY_READ]
    assert write.supported is False
    assert write.rejection_reason is JournalDictionaryTagReason.ORDINARY_WRITE_REJECTS_DICTIONARY_TAG
    assert len(reads) == 2
    supported = next(fact for fact in reads if fact.supported is True)
    unsupported = next(fact for fact in reads if fact.supported is False)
    assert supported.destination_is_string is True
    assert supported.rejection_reason is JournalDictionaryTagReason.SUPPORTED_STRING_DESTINATION
    assert unsupported.destination_is_string is False
    assert unsupported.rejection_reason is JournalDictionaryTagReason.NON_STRING_DESTINATION


def test_event_condition_name_rules_and_registration_comparison(index: ProjectIndex) -> None:
    valid = classify_event_condition_name("_Event_1")
    assert valid.identifier_valid is True
    assert valid.first_character_allowed is True
    assert valid.within_length_limit is True
    assert valid.comparison_case_sensitive is True
    assert classify_event_condition_name("_").identifier_valid is True
    assert classify_event_condition_name("$Bad").identifier_valid is False
    assert EventNameIssue.INVALID_FIRST_CHARACTER in classify_event_condition_name("$Bad").issues
    assert EventNameIssue.INVALID_FIRST_CHARACTER in classify_event_condition_name("1Bad").issues
    assert EventNameIssue.EMPTY in classify_event_condition_name("").issues
    assert EventNameIssue.INVALID_CHARACTER in classify_event_condition_name("Bad-Name").issues
    long_name = "A" * 31
    assert classify_event_condition_name(long_name).exceeds_length_limit is True
    assert classify_event_condition_name(long_name).byte_length == 31
    assert classify_event_condition_name("A" * 30).within_length_limit is True

    bad_name_fact = next(fact for fact in index.event_facts.names if fact.name == "$Bad")
    assert bad_name_fact.identifier_valid is False
    long_name_fact = next(fact for fact in index.event_facts.names if fact.exceeds_length_limit)
    assert long_name_fact.byte_length == 31
    assert long_name_fact.within_length_limit is False
    assert any(failure.kind is EventFailureKind.CONDITION_NAME_TOO_LONG for failure in index.event_facts.input_failures)

    registrations = index.event_facts.registrations
    assert [fact.name for fact in registrations] == ["_Event_1", "_Event_1", "_event_1"]
    assert [fact.duplicate for fact in registrations] == [False, True, False]
    assert registrations[1].first_call is registrations[0].call
    duplicate_failures = index.event_facts.duplicate_failures
    assert len(duplicate_failures) == 1
    assert duplicate_failures[0].kind is EventFailureKind.DUPLICATE_REGISTERED_NAME
    assert duplicate_failures[0].duplicate_of is registrations[0].call
    assert all(
        failure.kind is not EventFailureKind.DUPLICATE_REGISTERED_NAME for failure in index.event_facts.input_failures
    )


def test_event_constraints_clamps_ranges_and_initial_state(index: ProjectIndex) -> None:
    constraints = index.event_facts.constraints
    class_zero = next(fact for fact in constraints if fact.kind is EventConstraintKind.CLASS and fact.raw_value == 0)
    assert class_zero.effective_value == 1
    assert class_zero.outcome is EventConstraintOutcome.CLAMPED
    assert class_zero.minimum == 1

    severity_high = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.SEVERITY and fact.raw_value == 200
    )
    assert severity_high.effective_value == 127
    assert severity_high.minimum == 0
    assert severity_high.maximum == 127
    assert severity_high.outcome is EventConstraintOutcome.CLAMPED

    time_invalid = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.TIME_FILTER and fact.raw_value == 7200
    )
    assert time_invalid.outcome is EventConstraintOutcome.INVALID
    assert time_invalid.minimum == 0
    assert time_invalid.maximum == 3600
    assert time_invalid.unit == "seconds"
    assert time_invalid.converted_value is None

    time_valid = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.TIME_FILTER and fact.raw_value == 5000
    )
    assert time_valid.outcome is EventConstraintOutcome.INVALID

    time_zero = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.TIME_FILTER and fact.raw_value == 0
    )
    assert time_zero.outcome is EventConstraintOutcome.ACCEPTED
    assert time_zero.converted_value == 0
    assert time_zero.converted_unit == "milliseconds"

    type_invalid = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.EVENT_TYPE and fact.raw_value == 7
    )
    assert type_invalid.outcome is EventConstraintOutcome.INVALID
    assert type_invalid.minimum == 1
    assert type_invalid.maximum == 6

    initial_invalid = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.INITIAL_STATE and fact.raw_value == 9
    )
    assert initial_invalid.effective_value == 2
    assert initial_invalid.coerced is True
    assert initial_invalid.outcome is EventConstraintOutcome.COERCED

    initial_valid = next(
        fact for fact in constraints if fact.kind is EventConstraintKind.INITIAL_STATE and fact.raw_value == 4
    )
    assert initial_valid.effective_value == 4
    assert initial_valid.outcome is EventConstraintOutcome.ACCEPTED

    assert any(failure.kind is EventFailureKind.INVALID_TIME_FILTER for failure in index.event_facts.input_failures)
    assert any(failure.kind is EventFailureKind.INVALID_EVENT_TYPE for failure in index.event_facts.input_failures)


def test_event_trigger_actions_dynamic_types_and_missing_events(index: ProjectIndex) -> None:
    triggers = index.event_facts.triggers
    actions = [fact.action for fact in triggers]
    assert EventTriggerAction.ACTIVATE_CREATE in actions
    assert EventTriggerAction.DEACTIVATE in actions
    assert EventTriggerAction.ACKNOWLEDGE in actions
    assert EventTriggerAction.INVALID in actions
    create = next(
        fact for fact in triggers if fact.action is EventTriggerAction.ACTIVATE_CREATE and fact.event_type_raw == 1
    )
    deactivate = next(fact for fact in triggers if fact.action is EventTriggerAction.DEACTIVATE)
    acknowledge = next(fact for fact in triggers if fact.action is EventTriggerAction.ACKNOWLEDGE)
    assert create.missing_event_behavior is EventMissingBehavior.CREATE
    assert deactivate.missing_event_behavior is EventMissingBehavior.NO_ERROR
    assert deactivate.missing_event_allowed_without_error is True
    assert acknowledge.missing_event_allowed_without_error is True
    assert acknowledge.missing_event_behavior is EventMissingBehavior.NO_ERROR

    dynamic_rejected = next(
        fact for fact in triggers if fact.failure is EventFailureKind.DYNAMIC_EVENT_TYPE_NOT_ALLOWED
    )
    assert dynamic_rejected.action is EventTriggerAction.ACTIVATE_CREATE
    assert dynamic_rejected.event_type_raw == 4
    assert dynamic_rejected.dynamic_creation_event_type_allowed is False
    invalid_action = next(fact for fact in triggers if fact.action is EventTriggerAction.INVALID)
    assert invalid_action.action_valid is False
    assert invalid_action.failure is EventFailureKind.INVALID_TRIGGER_ACTION


def test_event_definition_registers_variables_and_links_object_change_calls(index: ProjectIndex) -> None:
    definitions = index.event_facts.definitions
    assert len(definitions) == 3
    first = definitions[0]
    assert [variable.role for variable in first.variables] == [
        EventVariableRole.MONITORED,
        EventVariableRole.OLD_MONITORED,
        EventVariableRole.STATE,
        EventVariableRole.TRANSITION_TIME,
        EventVariableRole.TEXT,
        EventVariableRole.OBJECT,
    ]
    assert all(variable.reference_key is not None for variable in first.variables)
    assert all(variable.storage is not None for variable in first.variables)
    assert first.event_object_reference_key is not None
    assert first.event_object_storage is not None
    monitored = first.variable(EventVariableRole.MONITORED)
    assert monitored is not None and monitored.storage is not None
    assert monitored.storage.folded_segments == ("MONITORED",)

    change = next(
        fact for fact in index.event_facts.object_calls if fact.operation is EventObjectOperation.CONDITION_CHANGE
    )
    assert change.definition_call is first.call
    assert change.definition_name == "_Event_1"
    assert change.event_object_reference_key == first.event_object_reference_key
    accesses = [(access.role, access.access) for access in change.accesses]
    assert (EventVariableRole.MONITORED, EventVariableAccessKind.READ) in accesses
    assert (EventVariableRole.OLD_MONITORED, EventVariableAccessKind.UPDATE) in accesses
    assert (EventVariableRole.STATE, EventVariableAccessKind.UPDATE) in accesses
    assert (EventVariableRole.TRANSITION_TIME, EventVariableAccessKind.UPDATE) in accesses
    assert (EventVariableRole.TEXT, EventVariableAccessKind.READ) in accesses
    assert all(access.named_in_arguments is False for access in change.accesses)
    state_variable = first.variable(EventVariableRole.STATE)
    assert state_variable is not None
    state_access = next(
        access
        for access in change.accesses
        if access.role is EventVariableRole.STATE and access.access is EventVariableAccessKind.UPDATE
    )
    assert state_access.target_key == state_variable.reference_key
    assert state_access.storage == state_variable.storage

    reset = next(fact for fact in index.event_facts.object_calls if fact.operation is EventObjectOperation.RESET_DELAY)
    assert reset.definition_call is first.call


def test_pending_time_filter_status_is_a_named_fact(index: ProjectIndex) -> None:
    status = index.event_facts.pending_time_filter_status
    assert status is EVENT_PENDING_TIME_FILTER_STATUS
    assert status.status_code == 700
    assert status.meaning is EventPendingTimeFilterMeaning.PENDING_TIME_FILTER
    assert status.meaning.value == "pending-time-filter"
    effects = index.event_facts.time_filter_status_effects
    assert effects
    assert all(effect.status is status for effect in effects)
    assert {effect.operation for effect in effects} >= {"condition-change", "reset-delay"}


def test_interactor_event_properties_native_order_and_group_presence(index: ProjectIndex) -> None:
    facts = index.event_facts.interactor_properties
    assert [fact.presence for fact in facts] == [
        EventGroupPresence.COMPLETE,
        EventGroupPresence.PARTIAL,
        EventGroupPresence.NONE,
    ]
    complete = facts[0]
    assert complete.has_event_group is True
    assert [prop.role for prop in complete.properties] == [
        EventPropertyRole.TEXT,
        EventPropertyRole.TAG,
        EventPropertyRole.SEVERITY,
        EventPropertyRole.CLASS,
    ]
    assert [prop.datatype for prop in complete.properties] == ["string", "string", "integer", "integer"]
    assert [prop.value for prop in complete.properties] == ["ready", "tag", 5, 2]
    assert complete.missing_roles == ()

    partial = facts[1]
    assert partial.has_event_group is True
    assert [prop.role for prop in partial.properties] == [EventPropertyRole.TEXT]
    assert partial.missing_roles == (
        EventPropertyRole.TAG,
        EventPropertyRole.SEVERITY,
        EventPropertyRole.CLASS,
    )

    none = facts[2]
    assert none.has_event_group is False
    assert none.properties == ()
    assert none.missing_roles == (
        EventPropertyRole.TEXT,
        EventPropertyRole.TAG,
        EventPropertyRole.SEVERITY,
        EventPropertyRole.CLASS,
    )


def test_event_queue_output_layout_includes_time_components_and_overflow(index: ProjectIndex) -> None:
    layout = index.event_facts.queue_layout
    assert layout is EVENT_QUEUE_OUTPUT_LAYOUT
    assert layout.record_name == "EventQueueItem"
    assert layout.function_name == "GetFirstEventMgrQue"
    assert layout.element_argument_position == 2
    assert layout.overflow_argument_position == 3
    assert layout.status_argument_position == 4
    assert layout.overflow_name == "OverFlow"
    assert layout.overflow_datatype == "boolean"
    components = layout.components
    assert [component.position for component in components] == list(range(1, len(components) + 1))
    assert [component.name for component in components] == [
        "EventCondName",
        "EventState",
        "Class",
        "Severity",
        "EventText",
        "TextGroup",
        "Time.Date",
        "Time.Time",
        "TransitionType",
        "OldOpValue",
        "NewOpValue",
    ]
    time_components = [component for component in components if component.time_component is not None]
    assert [component.time_component for component in time_components] == ["Date", "Time"]
    assert [component.datatype for component in time_components] == ["integer", "integer"]
    assert all(component.record_field == "Time" for component in time_components)
    assert index.event_facts.queue_outputs
    output = index.event_facts.queue_outputs[0]
    assert output.call is not None
    assert output.call.target == "getfirsteventmgrque"
    assert output.components == components


def test_semantic_facts_are_cached_relationships_and_not_findings(
    project: SattLineProject, index: ProjectIndex
) -> None:
    assert project.semantic_facts is index.semantic_facts
    assert index.semantic_facts.journal is index.journal_facts
    assert index.semantic_facts.event is index.event_facts
    kinds = {relationship.kind for relationship in index.semantic_call_relationships}
    assert {
        SemanticRelationshipKind.READ,
        SemanticRelationshipKind.WRITE,
        SemanticRelationshipKind.REGISTRATION,
        SemanticRelationshipKind.CONTAINMENT,
        SemanticRelationshipKind.RESOLUTION,
        SemanticRelationshipKind.CONSTRAINT,
    } <= kinds
