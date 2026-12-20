"""Tests for the project-side outcome adapters."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeReason,
    ResolutionOutcome,
)
from sattline_parser.project.dependencies import DependencyEntry
from sattline_parser.project.instantiation import (
    InstantiationNodeKind,
    InstantiationStatus,
    ModuleInstantiationEdge,
    ModuleInstantiationNode,
    ModuleInstantiationUnresolved,
)
from sattline_parser.project.introspection import (
    AccessMode,
    AccessRole,
    CallKind,
    ResolvedAccess,
    ResolvedCall,
    ResolvedReference,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project.outcome_adapters import (
    adapt_definition_selection,
    adapt_event_constraint_outcome,
    adapt_event_failure_fact,
    adapt_event_failure_kind,
    adapt_event_missing_behavior,
    adapt_event_trigger_fact,
    adapt_event_value_constraint_fact,
    adapt_expanded_module_instance,
    adapt_instantiation_status,
    adapt_journal_association,
    adapt_journal_association_status,
    adapt_journal_dictionary_tag_reason,
    adapt_journal_layout_compatibility,
    adapt_journal_layout_mismatch,
    adapt_journal_layout_status,
    adapt_journal_tag_index_state,
    adapt_module_instantiation_edge,
    adapt_module_instantiation_node,
    adapt_module_instantiation_unresolved,
    adapt_resolved_access,
    adapt_resolved_call,
    adapt_resolved_call_key,
    adapt_resolved_parameter_binding,
    adapt_resolved_reference,
    adapt_selection_status,
    adapt_storage_instance_status,
    adapt_storage_location,
    adapt_storage_unresolved_fact,
    adapt_storage_unresolved_reason,
    adapt_unresolved_reason,
)
from sattline_parser.project.resolution import DefinitionSelection, SelectionStatus
from sattline_parser.project.semantic_facts import (
    EventConstraintKind,
    EventConstraintOutcome,
    EventFailureFact,
    EventFailureKind,
    EventMissingBehavior,
    EventTriggerAction,
    EventTriggerFact,
    EventValueConstraintFact,
    JournalAssociation,
    JournalAssociationStatus,
    JournalDictionaryTagReason,
    JournalIdentity,
    JournalLayoutCompatibility,
    JournalLayoutComponent,
    JournalLayoutMismatch,
    JournalLayoutStatus,
    JournalRecordLayout,
    JournalTag,
    JournalTagIndexState,
)
from sattline_parser.project.storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageInstanceKind,
    StorageInstanceStatus,
    StorageLocation,
    StorageUnresolvedFact,
    StorageUnresolvedReason,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    StorageIdentity,
)

from .._typing_support import invalid_value


def _span() -> SourceSpan:
    return SourceSpan(start=4, end=9, line=2, column=3)


def _identity(owner: str = "LibA.Main") -> StorageIdentity:
    return StorageIdentity(
        owner=owner,
        module_path=("Main",),
        folded_segments=("value", "field"),
        field_offset=FieldPath(("field",)),
    )


def _call(
    *,
    target: str | None = "ABS",
    unresolved_reason: UnresolvedReason | None = None,
    name: str = "CallName",
) -> ResolvedCall:
    return ResolvedCall(
        owner="LibA.Main",
        program="Main",
        source="Main.s",
        file="Main.s",
        library="LibA",
        name=name,
        target=target,
        signature=None,
        call_kind=CallKind.UNKNOWN if target is None else CallKind.FUNCTION,
        line=1,
        column=1,
        length=len(name),
        module_path=("Main",),
        span=_span(),
        argument_facts=(),
        unresolved_reason=unresolved_reason,
    )


def _reference(
    *,
    target_key: str | None = "LibA.Main::variable::X",
    unresolved_reason: UnresolvedReason | None = None,
) -> ResolvedReference:
    return ResolvedReference(
        owner="LibA.Main",
        program="Main",
        source="Main.s",
        file="Main.s",
        library="LibA",
        kind=SymbolKind.VARIABLE,
        text="X",
        state=None,
        line=1,
        column=1,
        length=1,
        module_path=("Main",),
        span=_span(),
        target_key=target_key,
        unresolved_reason=unresolved_reason,
    )


_SELECTION_CASES: tuple[tuple[SelectionStatus, OutcomeKind, OutcomeReason], ...] = (
    (SelectionStatus.FOUND, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (SelectionStatus.MISSING, OutcomeKind.UNRESOLVED, OutcomeReason.NO_SELECTED_OWNER),
    (SelectionStatus.PRIVATE, OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_DEFINITION),
)

_UNRESOLVED_CASES: tuple[tuple[UnresolvedReason, OutcomeReason], ...] = (
    (UnresolvedReason.NO_SELECTED_OWNER, OutcomeReason.NO_SELECTED_OWNER),
    (UnresolvedReason.PRIVATE_DEFINITION, OutcomeReason.PRIVATE_DEFINITION),
    (UnresolvedReason.UNKNOWN_FIELD, OutcomeReason.UNKNOWN_FIELD),
    (UnresolvedReason.UNKNOWN_DATATYPE, OutcomeReason.UNKNOWN_DATATYPE),
    (UnresolvedReason.UNKNOWN_RULE, OutcomeReason.UNKNOWN_RULE),
    (UnresolvedReason.MODULE_TYPE_CYCLE, OutcomeReason.MODULE_TYPE_CYCLE),
)

_STORAGE_INSTANCE_CASES: tuple[tuple[StorageInstanceStatus, OutcomeKind, OutcomeReason], ...] = (
    (StorageInstanceStatus.RESOLVED, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (StorageInstanceStatus.UNKNOWN_MODULE_TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_MODULE_TYPE),
    (StorageInstanceStatus.PRIVATE_MODULE_TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_MODULE_TYPE),
    (StorageInstanceStatus.MODULE_TYPE_CYCLE, OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
)

_STORAGE_UNRESOLVED_CASES: tuple[tuple[StorageUnresolvedReason, OutcomeKind, OutcomeReason], ...] = (
    (StorageUnresolvedReason.UNKNOWN_MODULE_TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_MODULE_TYPE),
    (StorageUnresolvedReason.PRIVATE_MODULE_TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_MODULE_TYPE),
    (StorageUnresolvedReason.MODULE_TYPE_CYCLE, OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
    (StorageUnresolvedReason.PARAMETER_UNRESOLVED, OutcomeKind.UNRESOLVED, OutcomeReason.PARAMETER_UNRESOLVED),
    (StorageUnresolvedReason.SOURCE_UNRESOLVED, OutcomeKind.UNRESOLVED, OutcomeReason.SOURCE_UNRESOLVED),
    (StorageUnresolvedReason.UNKNOWN_DATATYPE, OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_DATATYPE),
    (StorageUnresolvedReason.UNKNOWN_FIELD, OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_FIELD),
    (StorageUnresolvedReason.RECORD_CYCLE, OutcomeKind.UNRESOLVED, OutcomeReason.RECORD_CYCLE),
    (StorageUnresolvedReason.UNMODELED_RECORD, OutcomeKind.UNPROVEN, OutcomeReason.UNMODELED_RECORD),
    (StorageUnresolvedReason.EXPANSION_LIMIT, OutcomeKind.UNRESOLVED, OutcomeReason.BUDGET_LIMIT),
)

_INSTANTIATION_CASES: tuple[tuple[InstantiationStatus, OutcomeKind, OutcomeReason], ...] = (
    (InstantiationStatus.RESOLVED, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (InstantiationStatus.UNRESOLVED_MISSING, OutcomeKind.UNRESOLVED, OutcomeReason.NO_SELECTED_OWNER),
    (InstantiationStatus.UNRESOLVED_PRIVATE, OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_DEFINITION),
    (InstantiationStatus.CYCLE, OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
)

_JOURNAL_LAYOUT_STATUS_CASES: tuple[tuple[JournalLayoutStatus, OutcomeKind, OutcomeReason], ...] = (
    (JournalLayoutStatus.COMPATIBLE, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (JournalLayoutStatus.INCOMPATIBLE, OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_MISMATCH),
    (JournalLayoutStatus.UNRESOLVED, OutcomeKind.UNPROVEN, OutcomeReason.LAYOUT_UNRESOLVED),
)

_JOURNAL_LAYOUT_MISMATCH_CASES: tuple[tuple[JournalLayoutMismatch, OutcomeKind, OutcomeReason], ...] = (
    (JournalLayoutMismatch.NONE, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (JournalLayoutMismatch.COUNT, OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_COUNT_MISMATCH),
    (JournalLayoutMismatch.TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_TYPE_MISMATCH),
    (JournalLayoutMismatch.UNRESOLVED, OutcomeKind.UNPROVEN, OutcomeReason.LAYOUT_UNRESOLVED),
)

_JOURNAL_ASSOCIATION_CASES: tuple[tuple[JournalAssociationStatus, OutcomeKind, OutcomeReason], ...] = (
    (JournalAssociationStatus.SAME, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (JournalAssociationStatus.DIFFERENT, OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_DIFFERENT),
    (JournalAssociationStatus.UNRESOLVED, OutcomeKind.UNPROVEN, OutcomeReason.JOURNAL_UNRESOLVED),
)

_EVENT_CONSTRAINT_CASES: tuple[tuple[EventConstraintOutcome, OutcomeKind, OutcomeReason], ...] = (
    (EventConstraintOutcome.ACCEPTED, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (EventConstraintOutcome.CLAMPED, OutcomeKind.RESOLVED, OutcomeReason.EVENT_VALUE_CLAMPED),
    (EventConstraintOutcome.COERCED, OutcomeKind.RESOLVED, OutcomeReason.EVENT_VALUE_COERCED),
    (EventConstraintOutcome.INVALID, OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_VALUE_INVALID),
    (EventConstraintOutcome.UNKNOWN, OutcomeKind.UNPROVEN, OutcomeReason.EVENT_VALUE_UNKNOWN),
)

_EVENT_MISSING_CASES: tuple[tuple[EventMissingBehavior, OutcomeKind, OutcomeReason], ...] = (
    (EventMissingBehavior.CREATE, OutcomeKind.RESOLVED, OutcomeReason.EVENT_MISSING_CREATE),
    (EventMissingBehavior.NO_ERROR, OutcomeKind.RESOLVED, OutcomeReason.EVENT_MISSING_NO_ERROR),
    (EventMissingBehavior.UNKNOWN, OutcomeKind.UNPROVEN, OutcomeReason.EVENT_MISSING_UNKNOWN),
)

_JOURNAL_TAG_INDEX_CASES: tuple[tuple[JournalTagIndexState, OutcomeKind, OutcomeReason], ...] = (
    (
        JournalTagIndexState.INITIAL_NEGATIVE_ONE,
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_TAG_INDEX_INITIAL_NEGATIVE_ONE,
    ),
    (JournalTagIndexState.ZERO, OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_TAG_INDEX_ZERO),
    (JournalTagIndexState.POSITIVE, OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_TAG_INDEX_POSITIVE),
    (
        JournalTagIndexState.BELOW_NEGATIVE_ONE,
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_TAG_INDEX_BELOW_NEGATIVE_ONE,
    ),
    (JournalTagIndexState.UNKNOWN, OutcomeKind.UNPROVEN, OutcomeReason.JOURNAL_TAG_INDEX_UNKNOWN),
)

_JOURNAL_DICTIONARY_TAG_CASES: tuple[tuple[JournalDictionaryTagReason, OutcomeKind, OutcomeReason], ...] = (
    (
        JournalDictionaryTagReason.SUPPORTED_STRING_DESTINATION,
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_SUPPORTED,
    ),
    (
        JournalDictionaryTagReason.NON_STRING_DESTINATION,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_NON_STRING_DESTINATION,
    ),
    (
        JournalDictionaryTagReason.ORDINARY_WRITE_REJECTS_DICTIONARY_TAG,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_WRITE_REJECTED,
    ),
    (
        JournalDictionaryTagReason.UNKNOWN_DESTINATION,
        OutcomeKind.UNPROVEN,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_UNKNOWN_DESTINATION,
    ),
)

_EVENT_FAILURE_CASES: tuple[tuple[EventFailureKind, OutcomeKind, OutcomeReason], ...] = (
    (
        EventFailureKind.INVALID_CONDITION_NAME,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_INVALID_CONDITION_NAME,
    ),
    (
        EventFailureKind.CONDITION_NAME_TOO_LONG,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_CONDITION_NAME_TOO_LONG,
    ),
    (EventFailureKind.INVALID_TIME_FILTER, OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_INVALID_TIME_FILTER),
    (EventFailureKind.INVALID_EVENT_TYPE, OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_INVALID_EVENT_TYPE),
    (
        EventFailureKind.INVALID_TRIGGER_ACTION,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_INVALID_TRIGGER_ACTION,
    ),
    (
        EventFailureKind.DYNAMIC_EVENT_TYPE_NOT_ALLOWED,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_DYNAMIC_EVENT_TYPE_NOT_ALLOWED,
    ),
    (
        EventFailureKind.DUPLICATE_REGISTERED_NAME,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_DUPLICATE_REGISTERED_NAME,
    ),
)


@pytest.mark.parametrize(("status", "kind", "reason"), _SELECTION_CASES)
def test_every_selection_status_maps_to_valid_outcome(
    status: SelectionStatus,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_selection_status(status)
    assert isinstance(outcome, ResolutionOutcome)
    assert outcome.kind is kind
    assert outcome.reason is reason


def test_selection_status_table_covers_every_member() -> None:
    assert {status for status, _, _ in _SELECTION_CASES} == set(SelectionStatus)


def test_definition_selection_local_found_and_unresolved_cases() -> None:
    local = DefinitionSelection[object](
        status=SelectionStatus.FOUND,
        definition=object(),
        owner="LibA.Main",
    )
    outcome = adapt_definition_selection(
        local,
        name="Rec",
        requester="LibA.Caller",
        library="LibA",
        path=("Main", "Rec"),
        span=_span(),
        scope="declaration",
    )
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.target == "Rec"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "LibA.Caller"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main", "Rec")
    assert outcome.span == _span()
    assert outcome.scope == "declaration"

    missing = adapt_definition_selection(DefinitionSelection[object](status=SelectionStatus.MISSING), name="Rec")
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.NO_SELECTED_OWNER
    assert missing.target == "Rec"

    private = adapt_definition_selection(
        DefinitionSelection[object](status=SelectionStatus.PRIVATE, owner="LibA.Private"),
        name="Rec",
        requester="LibA.Caller",
    )
    assert private.kind is OutcomeKind.UNRESOLVED
    assert private.reason is OutcomeReason.PRIVATE_DEFINITION
    assert private.owner == "LibA.Private"
    assert private.unit == "LibA.Caller"


def test_definition_selection_dependency_is_inherited() -> None:
    dependency = DependencyEntry(
        text="LibA",
        span=_span(),
        logical_name="LibA",
        effective_name="LibA",
        delivered_name="LIB_A",
        folded_name="lib_a",
    )
    selection = DefinitionSelection[object](
        status=SelectionStatus.FOUND,
        definition=object(),
        owner="LibA.Provider",
        dependency=dependency,
    )
    outcome = adapt_definition_selection(selection, requester="LibA.Caller", path=("Main",), library="LibA")
    assert outcome.kind is OutcomeKind.INHERITED
    assert outcome.reason is OutcomeReason.NONE
    assert outcome.target == "LibA.Provider"
    assert outcome.owner == "LibA.Provider"
    assert outcome.unit == "LibA.Caller"
    assert outcome.inherited_from is not None
    assert outcome.inherited_from.owner == "LibA.Provider"
    assert outcome.inherited_from.library == "LibA"
    assert outcome.inherited_from.unit == "LIB_A"
    assert outcome.inherited_from.target == "LibA"
    assert outcome.inherited_from.path == ("Main",)
    assert outcome.inherited_from.span == _span()
    assert outcome.provenance == (outcome.inherited_from,)


@pytest.mark.parametrize(("reason", "expected"), _UNRESOLVED_CASES)
def test_every_unresolved_reason_maps_to_valid_outcome(reason: UnresolvedReason, expected: OutcomeReason) -> None:
    outcome = adapt_unresolved_reason(
        reason,
        target="X",
        owner="LibA.Main",
        unit="Main",
        library="LibA",
        path=("Main",),
        span=_span(),
        scope="Main.s",
        detail="text",
    )
    assert outcome.kind is OutcomeKind.UNRESOLVED
    assert outcome.reason is expected
    assert outcome.target == "X"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main",)
    assert outcome.span == _span()
    assert outcome.scope == "Main.s"
    assert outcome.detail == "text"


def test_unresolved_reason_table_covers_every_member() -> None:
    assert {reason for reason, _ in _UNRESOLVED_CASES} == set(UnresolvedReason)


def test_resolved_reference_access_and_call_adapters() -> None:
    reference = adapt_resolved_reference(_reference())
    assert reference.kind is OutcomeKind.RESOLVED
    assert reference.target == "LibA.Main::variable::X"
    assert reference.owner == "LibA.Main"
    assert reference.unit == "Main"
    assert reference.library == "LibA"
    assert reference.path == ("Main",)
    assert reference.span == _span()
    assert reference.scope == "Main.s"
    assert reference.detail == "X"

    unresolved_reference = adapt_resolved_reference(
        _reference(target_key=None, unresolved_reason=UnresolvedReason.UNKNOWN_FIELD),
        scope="explicit",
    )
    assert unresolved_reference.kind is OutcomeKind.UNRESOLVED
    assert unresolved_reference.reason is OutcomeReason.UNKNOWN_FIELD
    assert unresolved_reference.scope == "explicit"

    access = adapt_resolved_access(
        ResolvedAccess(
            owner="LibA.Main",
            program="Main",
            source="Main.s",
            file="Main.s",
            library="LibA",
            module_path=("Main",),
            kind=SymbolKind.VARIABLE,
            text="X",
            state="new",
            role=AccessRole.READ,
            mode=AccessMode.READ,
            line=1,
            column=1,
            length=1,
            span=_span(),
            target_key="LibA.Main::variable::X",
            unresolved_reason=None,
        ),
        scope="explicit-access",
    )
    assert access.kind is OutcomeKind.RESOLVED
    assert access.target == "LibA.Main::variable::X"
    assert access.scope == "explicit-access"
    assert access.detail == "X"

    unresolved_access = adapt_resolved_access(
        ResolvedAccess(
            owner="LibA.Main",
            program="Main",
            source="Main.s",
            file="Main.s",
            library="LibA",
            module_path=("Main",),
            kind=SymbolKind.VARIABLE,
            text="Missing",
            state=None,
            role=AccessRole.WRITE,
            mode=AccessMode.WRITE,
            line=1,
            column=1,
            length=7,
            span=_span(),
            target_key=None,
            unresolved_reason=UnresolvedReason.NO_SELECTED_OWNER,
        )
    )
    assert unresolved_access.kind is OutcomeKind.UNRESOLVED
    assert unresolved_access.reason is OutcomeReason.NO_SELECTED_OWNER
    assert unresolved_access.scope == "Main.s"

    call = adapt_resolved_call(_call())
    assert call.kind is OutcomeKind.RESOLVED
    assert call.target == "ABS"
    assert call.detail == "CallName"

    unresolved_call = adapt_resolved_call(
        _call(target=None, unresolved_reason=UnresolvedReason.UNKNOWN_RULE, name="UnknownFn"),
        scope="explicit-call",
    )
    assert unresolved_call.kind is OutcomeKind.UNRESOLVED
    assert unresolved_call.reason is OutcomeReason.UNKNOWN_RULE
    assert unresolved_call.scope == "explicit-call"
    assert unresolved_call.detail == "UnknownFn"


def test_source_fact_without_target_or_reason_fails_loudly() -> None:
    with pytest.raises(ValueError, match="neither a selected target nor an unresolved reason"):
        adapt_resolved_reference(_reference(target_key=None, unresolved_reason=None))


def test_resolved_call_key_maps_target_and_unresolved_reason() -> None:
    assert adapt_resolved_call_key(_call()) == (OutcomeKind.RESOLVED, OutcomeReason.NONE)
    assert adapt_resolved_call_key(_call(target=None, unresolved_reason=UnresolvedReason.UNKNOWN_RULE)) == (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.UNKNOWN_RULE,
    )
    with pytest.raises(ValueError, match="neither a selected target nor an unresolved reason"):
        adapt_resolved_call_key(_call(target=None, unresolved_reason=None))


@pytest.mark.parametrize(("status", "kind", "reason"), _STORAGE_INSTANCE_CASES)
def test_every_storage_instance_status_maps_to_valid_outcome(
    status: StorageInstanceStatus,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_storage_instance_status(
        status,
        target="Instance",
        owner="LibA.Main",
        unit="Main",
        library="LibA",
        path=("Main", "Instance"),
        span=_span(),
        scope="storage",
        detail="detail",
    )
    assert outcome.kind is kind
    assert outcome.reason is reason
    assert outcome.target == "Instance"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main", "Instance")
    assert outcome.span == _span()
    assert outcome.scope == "storage"
    assert outcome.detail == "detail"


def test_storage_instance_status_table_covers_every_member() -> None:
    assert {status for status, _, _ in _STORAGE_INSTANCE_CASES} == set(StorageInstanceStatus)


@pytest.mark.parametrize(("reason", "kind", "expected"), _STORAGE_UNRESOLVED_CASES)
def test_every_storage_unresolved_reason_maps_to_valid_outcome(
    reason: StorageUnresolvedReason,
    kind: OutcomeKind,
    expected: OutcomeReason,
) -> None:
    outcome = adapt_storage_unresolved_reason(
        reason,
        target="Gap",
        owner="LibA.Main",
        unit="Main",
        library="LibA",
        path=("Main", "Gap"),
        span=_span(),
        scope="storage",
        detail="detail",
    )
    assert outcome.kind is kind
    assert outcome.reason is expected
    assert outcome.target == "Gap"
    assert outcome.path == ("Main", "Gap")


def test_storage_unresolved_reason_table_covers_every_member() -> None:
    assert {reason for reason, _, _ in _STORAGE_UNRESOLVED_CASES} == set(StorageUnresolvedReason)


def test_storage_unresolved_fact_preserves_owner_unit_path_and_scope() -> None:
    fact = StorageUnresolvedFact(
        unit="LibA.Main",
        program="Main",
        path=("Main", "value"),
        kind="variable",
        reason=StorageUnresolvedReason.EXPANSION_LIMIT,
        detail="limit reached",
        span=_span(),
    )
    outcome = adapt_storage_unresolved_fact(fact)
    assert outcome.kind is OutcomeKind.UNRESOLVED
    assert outcome.reason is OutcomeReason.BUDGET_LIMIT
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.path == ("Main", "value")
    assert outcome.scope == "variable"
    assert outcome.detail == "limit reached"
    assert outcome.span == _span()


def test_expanded_module_instance_resolved_and_unresolved_adapters() -> None:
    resolved = ExpandedModuleInstance(
        unit="LibA.Main",
        program="Main",
        library="LibA",
        file="Main.s",
        source="Main.s",
        path=("Main", "Child"),
        kind=StorageInstanceKind.MODULE_TYPE,
        name="Child",
        moduletype_name="ChildType",
        moduletype_key="LibA.Main::moduletype::ChildType",
        moduletype_owner="LibA.ChildLib",
        status=StorageInstanceStatus.RESOLVED,
        span=_span(),
    )
    outcome = adapt_expanded_module_instance(resolved)
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.target == "ChildType"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main", "Child")
    assert outcome.span == _span()
    assert outcome.scope == "Main.s"
    assert outcome.detail == "Main.s"
    assert outcome.provenance[0].owner == "LibA.ChildLib"
    assert outcome.provenance[0].target == "LibA.Main::moduletype::ChildType"

    unresolved = ExpandedModuleInstance(
        unit="LibA.Main",
        program="Main",
        library="LibA",
        file=None,
        source="Main.s",
        path=("Main", "Missing"),
        kind=StorageInstanceKind.MODULE,
        name="Missing",
        status=StorageInstanceStatus.UNKNOWN_MODULE_TYPE,
        span=None,
    )
    missing = adapt_expanded_module_instance(unresolved, scope="explicit")
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert missing.target == "Missing"
    assert missing.scope == "explicit"
    assert missing.detail is None
    assert missing.provenance == ()


def test_resolved_parameter_binding_literal_and_inherited_cases() -> None:
    literal = ResolvedParameterBinding(
        instance_path=("Main", "Inst"),
        formal_name="Formal",
        formal_datatype="string",
        position=1,
        source_kind=MappingSourceKind.LITERAL,
        source_text='"value"',
        source_storage=None,
        source_datatype=None,
        literal_value="value",
        status=BindingStatus.RESOLVED,
        reason=BindingReason.NONE,
        alias_depth=0,
    )
    resolved = adapt_resolved_parameter_binding(literal, owner="Owner", library="LibA")
    assert resolved.kind is OutcomeKind.RESOLVED
    assert resolved.target == "Formal"
    assert resolved.owner == "Owner"
    assert resolved.library == "LibA"
    assert resolved.path == ("Main", "Inst")
    assert resolved.field == "Formal"
    assert resolved.datatype == "string"
    assert resolved.detail == '"value"'
    assert resolved.alias_depth == 0
    assert resolved.source_storage is None
    assert resolved.provenance == ()

    variable = ResolvedParameterBinding(
        instance_path=("Main", "Inst"),
        formal_name="Formal",
        formal_datatype="real",
        position=1,
        source_kind=MappingSourceKind.VARIABLE,
        source_text="Actual",
        source_storage=_identity("LibA.Caller"),
        source_datatype="integer",
        literal_value=None,
        status=BindingStatus.LITERAL_CONVERSION,
        reason=BindingReason.NONE,
        alias_depth=2,
    )
    inherited = adapt_resolved_parameter_binding(
        variable,
        owner="CallerOwner",
        library="LibA",
        path=("Caller", "Actual"),
        span=_span(),
        scope="mapping",
    )
    assert inherited.kind is OutcomeKind.INHERITED
    assert inherited.reason is OutcomeReason.LITERAL_CONVERSION
    assert inherited.inherited_from is not None
    assert inherited.inherited_from.owner == "LibA.Caller"
    assert inherited.inherited_from.target == "Actual"
    assert inherited.inherited_from.path == ("Caller", "Actual")
    assert inherited.inherited_from.span == _span()
    assert inherited.provenance == (inherited.inherited_from,)
    assert inherited.source_storage is not None
    assert inherited.source_storage.owner == "LibA.Caller"
    assert inherited.source_storage.library == "LibA"
    assert inherited.source_storage.unit == "CallerOwner"
    assert inherited.datatype == "integer"
    assert inherited.alias_depth == 2
    assert inherited.scope == "mapping"

    aliased_literal = ResolvedParameterBinding(
        instance_path=("Main", "Inst"),
        formal_name="Formal",
        formal_datatype="integer",
        position=1,
        source_kind=MappingSourceKind.GLOBAL,
        source_text=None,
        source_storage=None,
        source_datatype=None,
        literal_value=None,
        status=BindingStatus.RESOLVED,
        reason=BindingReason.NONE,
        alias_depth=1,
    )
    aliased = adapt_resolved_parameter_binding(aliased_literal)
    assert aliased.kind is OutcomeKind.INHERITED
    assert aliased.inherited_from is not None
    assert aliased.inherited_from.owner is None
    assert aliased.inherited_from.target == "Formal"
    assert aliased.inherited_from.path == ("Main", "Inst")
    assert aliased.path == ("Main", "Inst")
    assert aliased.datatype == "integer"


@pytest.mark.parametrize(
    ("status", "reason", "expected_kind", "expected_reason"),
    [
        (
            BindingStatus.TYPE_MISMATCH,
            BindingReason.LITERAL_INVALID,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LITERAL_INVALID,
        ),
        (BindingStatus.UNRESOLVED, BindingReason.SOURCE_MISSING, OutcomeKind.UNRESOLVED, OutcomeReason.SOURCE_MISSING),
        (
            BindingStatus.UNPROVEN,
            BindingReason.TARGET_FIELD_UNKNOWN,
            OutcomeKind.UNPROVEN,
            OutcomeReason.TARGET_FIELD_UNKNOWN,
        ),
        (BindingStatus.STALE, BindingReason.DUPLICATE_TARGET, OutcomeKind.UNRESOLVED, OutcomeReason.STALE_MAPPING),
    ],
)
def test_resolved_parameter_binding_compatibility_outcomes(
    status: BindingStatus,
    reason: BindingReason,
    expected_kind: OutcomeKind,
    expected_reason: OutcomeReason,
) -> None:
    binding = ResolvedParameterBinding(
        instance_path=("Main", "Inst"),
        formal_name="Formal",
        formal_datatype="integer",
        position=1,
        source_kind=MappingSourceKind.LITERAL,
        source_text=None,
        source_storage=None,
        source_datatype=None,
        literal_value=None,
        status=status,
        reason=reason,
        alias_depth=0,
    )
    outcome = adapt_resolved_parameter_binding(binding)
    assert outcome.kind is expected_kind
    assert outcome.reason is expected_reason


def test_storage_location_adapter_preserves_aliases() -> None:
    location = StorageLocation(
        unit="LibA.Main",
        program="Main",
        library="LibA",
        storage=_identity(),
        qualified_path=("Main", "value", "field"),
        module_path=("Main",),
        variable_path=("value",),
        field_path=("field",),
        datatype="integer",
        modifiers=("State",),
        const=False,
        state=True,
        definition_key="LibA.Main::variable::value",
        alias_paths=(("Main", "Formal"), ("Caller", "Other")),
    )
    outcome = adapt_storage_location(location)
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.reason is OutcomeReason.NONE
    assert outcome.target == "LibA.Main::variable::value"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main", "value", "field")
    assert outcome.datatype == "integer"
    assert outcome.const is False
    assert outcome.state is True
    assert outcome.source_storage is not None
    assert outcome.source_storage.owner == "LibA.Main"
    assert outcome.alias_chain[0].target == "Main.Formal"
    assert outcome.alias_chain[0].source_path == ("Main", "Formal")
    assert outcome.alias_chain[1].target == "Caller.Other"
    assert outcome.provenance[0].path == ("Main", "Formal")
    assert outcome.provenance[1].path == ("Caller", "Other")

    plain = StorageLocation(
        unit="LibA.Main",
        program="Main",
        library=None,
        storage=_identity(),
        qualified_path=("Main", "value"),
        module_path=("Main",),
        variable_path=("value",),
        field_path=(),
        datatype="integer",
        modifiers=(),
        const=True,
        state=None,
        definition_key=None,
    )
    plain_outcome = adapt_storage_location(plain)
    assert plain_outcome.alias_chain == ()
    assert plain_outcome.provenance == ()
    assert plain_outcome.target is None


@pytest.mark.parametrize(("status", "kind", "reason"), _INSTANTIATION_CASES)
def test_every_instantiation_status_maps_to_valid_outcome(
    status: InstantiationStatus,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_instantiation_status(
        status,
        target="Node",
        owner="LibA.Main",
        unit="Main",
        library="LibA",
        path=("Main", "Node"),
        span=_span(),
        scope="graph",
        detail="detail",
    )
    assert outcome.kind is kind
    assert outcome.reason is reason
    assert outcome.target == "Node"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.path == ("Main", "Node")


def test_instantiation_status_table_covers_every_member() -> None:
    assert {status for status, _, _ in _INSTANTIATION_CASES} == set(InstantiationStatus)


def test_instantiation_status_unresolved_reason_refines_non_resolved_outcome() -> None:
    refined = adapt_instantiation_status(
        InstantiationStatus.UNRESOLVED_MISSING,
        unresolved_reason=UnresolvedReason.UNKNOWN_DATATYPE,
    )
    assert refined.kind is OutcomeKind.UNRESOLVED
    assert refined.reason is OutcomeReason.UNKNOWN_DATATYPE
    resolved = adapt_instantiation_status(
        InstantiationStatus.RESOLVED,
        unresolved_reason=UnresolvedReason.UNKNOWN_DATATYPE,
    )
    assert resolved.reason is OutcomeReason.NONE


def test_module_instantiation_node_and_edge_adapters() -> None:
    node = ModuleInstantiationNode(
        key="node-1",
        kind=InstantiationNodeKind.INSTANCE,
        name="Child",
        owner="LibA.Main",
        program="Main",
        definition_key="LibA.Main::moduletype::ChildType",
        module_path=("Main", "Child"),
        display_path="Main.Child",
        span=_span(),
        status=InstantiationStatus.UNRESOLVED_PRIVATE,
        unresolved_reason=UnresolvedReason.PRIVATE_DEFINITION,
        moduletype_name="ChildType",
        moduletype_owner="LibA.Private",
        library="LibA",
        file="Main.s",
        source="Main.s",
    )
    outcome = adapt_module_instantiation_node(node)
    assert outcome.kind is OutcomeKind.UNRESOLVED
    assert outcome.reason is OutcomeReason.PRIVATE_DEFINITION
    assert outcome.target == "ChildType"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.scope == "Main.s"
    assert outcome.detail == "Main.s"
    assert outcome.provenance[0].owner == "LibA.Private"

    plain = ModuleInstantiationNode(
        key="node-2",
        kind=InstantiationNodeKind.PROGRAM,
        name="Main",
        owner="LibA.Main",
        program="Main",
        definition_key=None,
        module_path=(),
        display_path="",
        status=InstantiationStatus.RESOLVED,
    )
    plain_outcome = adapt_module_instantiation_node(plain, scope="explicit")
    assert plain_outcome.kind is OutcomeKind.RESOLVED
    assert plain_outcome.target == "Main"
    assert plain_outcome.scope == "explicit"
    assert plain_outcome.provenance == ()

    edge = ModuleInstantiationEdge(
        source_key="node-1",
        target_key="node-2",
        owner="LibA.Main",
        program="Main",
        instance_name="Child",
        moduletype_name="ChildType",
        module_path=("Main", "Child"),
        display_path="Main.Child",
        span=_span(),
    )
    edge_outcome = adapt_module_instantiation_edge(edge)
    assert edge_outcome.kind is OutcomeKind.RESOLVED
    assert edge_outcome.target == "node-2"
    assert edge_outcome.detail == "Child"
    assert edge_outcome.span == _span()

    unresolved_edge = ModuleInstantiationEdge(
        source_key="node-1",
        target_key=None,
        owner="LibA.Main",
        program="Main",
        instance_name="Missing",
        moduletype_name="MissingType",
        module_path=("Main", "Missing"),
        status=InstantiationStatus.UNRESOLVED_MISSING,
        unresolved_reason=UnresolvedReason.NO_SELECTED_OWNER,
    )
    unresolved_edge_outcome = adapt_module_instantiation_edge(unresolved_edge)
    assert unresolved_edge_outcome.kind is OutcomeKind.UNRESOLVED
    assert unresolved_edge_outcome.reason is OutcomeReason.NO_SELECTED_OWNER
    assert unresolved_edge_outcome.target == "MissingType"


def test_module_instantiation_unresolved_adapter_handles_both_reason_families() -> None:
    unresolved_reason_fact = ModuleInstantiationUnresolved(
        path=("Main", "Missing"),
        name="Missing",
        moduletype_name="MissingType",
        reason=UnresolvedReason.UNKNOWN_FIELD,
        owner="LibA.Main",
        program="Main",
        detail="detail",
        span=_span(),
    )
    first = adapt_module_instantiation_unresolved(unresolved_reason_fact)
    assert first.kind is OutcomeKind.UNRESOLVED
    assert first.reason is OutcomeReason.UNKNOWN_FIELD
    assert first.target == "MissingType"
    assert first.owner == "LibA.Main"
    assert first.unit == "Main"
    assert first.detail == "detail"

    storage_reason_fact = ModuleInstantiationUnresolved(
        path=("Main", "Limit"),
        name="Limit",
        moduletype_name=None,
        reason=StorageUnresolvedReason.EXPANSION_LIMIT,
    )
    second = adapt_module_instantiation_unresolved(storage_reason_fact)
    assert second.kind is OutcomeKind.UNRESOLVED
    assert second.reason is OutcomeReason.BUDGET_LIMIT
    assert second.target == "Limit"


@pytest.mark.parametrize(("status", "kind", "reason"), _JOURNAL_LAYOUT_STATUS_CASES)
def test_every_journal_layout_status_maps_to_valid_outcome(
    status: JournalLayoutStatus,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_journal_layout_status(status)
    assert outcome.kind is kind
    assert outcome.reason is reason


def test_journal_layout_status_table_covers_every_member() -> None:
    assert {status for status, _, _ in _JOURNAL_LAYOUT_STATUS_CASES} == set(JournalLayoutStatus)


@pytest.mark.parametrize(("mismatch", "kind", "reason"), _JOURNAL_LAYOUT_MISMATCH_CASES)
def test_every_journal_layout_mismatch_maps_to_valid_outcome(
    mismatch: JournalLayoutMismatch,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_journal_layout_mismatch(mismatch)
    assert outcome.kind is kind
    assert outcome.reason is reason


def test_journal_layout_mismatch_table_covers_every_member() -> None:
    assert {mismatch for mismatch, _, _ in _JOURNAL_LAYOUT_MISMATCH_CASES} == set(JournalLayoutMismatch)


def _layout(name: str, key: str | None = None) -> JournalRecordLayout:
    return JournalRecordLayout(
        record_name=name,
        definition_key=key,
        components=(JournalLayoutComponent(position=1, name="Value", datatype="integer"),),
    )


@pytest.mark.parametrize(
    ("status", "mismatch", "kind", "reason"),
    [
        (JournalLayoutStatus.COMPATIBLE, JournalLayoutMismatch.NONE, OutcomeKind.RESOLVED, OutcomeReason.NONE),
        (
            JournalLayoutStatus.INCOMPATIBLE,
            JournalLayoutMismatch.COUNT,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LAYOUT_COUNT_MISMATCH,
        ),
        (
            JournalLayoutStatus.INCOMPATIBLE,
            JournalLayoutMismatch.TYPE,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LAYOUT_TYPE_MISMATCH,
        ),
        (
            JournalLayoutStatus.INCOMPATIBLE,
            JournalLayoutMismatch.NONE,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LAYOUT_MISMATCH,
        ),
        (
            JournalLayoutStatus.UNRESOLVED,
            JournalLayoutMismatch.UNRESOLVED,
            OutcomeKind.UNPROVEN,
            OutcomeReason.LAYOUT_UNRESOLVED,
        ),
    ],
)
def test_journal_layout_compatibility_adapter(
    status: JournalLayoutStatus,
    mismatch: JournalLayoutMismatch,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    compatibility = JournalLayoutCompatibility(
        left=_layout("Write"),
        right=_layout("Read", "LibA.Main::datatype::Read"),
        status=status,
        mismatch=mismatch,
        mismatch_positions=(1,),
    )
    outcome = adapt_journal_layout_compatibility(compatibility, scope="journal")
    assert outcome.kind is kind
    assert outcome.reason is reason
    assert outcome.target == "Write"
    assert outcome.scope == "journal"
    assert outcome.provenance[0].target == "Write"
    assert outcome.provenance[1].target == "Read"


@pytest.mark.parametrize(("status", "kind", "reason"), _JOURNAL_ASSOCIATION_CASES)
def test_every_journal_association_status_maps_to_valid_outcome(
    status: JournalAssociationStatus,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_journal_association_status(status)
    assert outcome.kind is kind
    assert outcome.reason is reason


def test_journal_association_table_covers_every_member() -> None:
    assert {status for status, _, _ in _JOURNAL_ASSOCIATION_CASES} == set(JournalAssociationStatus)


def test_journal_association_adapter_preserves_tag_and_defaults() -> None:
    association = JournalAssociation(
        status=JournalAssociationStatus.SAME,
        write_journal=JournalIdentity(channel_reference_key="LibA.Main::variable::Chan"),
        read_journal=JournalIdentity(channel_reference_key="LibA.Main::variable::Chan"),
        tag=JournalTag(
            text="TAG",
            encoded=b"TAG",
            key=b"TAG" + b"\x00" * 29,
            byte_length=3,
            beyond_limit=False,
        ),
    )
    outcome = adapt_journal_association(association, scope="journal")
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.reason is OutcomeReason.NONE
    assert outcome.target == "TAG"
    assert outcome.scope == "journal"

    plain = adapt_journal_association(JournalAssociation(status=JournalAssociationStatus.UNRESOLVED))
    assert plain.kind is OutcomeKind.UNPROVEN
    assert plain.reason is OutcomeReason.JOURNAL_UNRESOLVED
    assert plain.target is None


@pytest.mark.parametrize(("outcome", "kind", "reason"), _EVENT_CONSTRAINT_CASES)
def test_every_event_constraint_outcome_maps_to_valid_outcome(
    outcome: EventConstraintOutcome,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    adapted = adapt_event_constraint_outcome(outcome)
    assert adapted.kind is kind
    assert adapted.reason is reason


def test_event_constraint_outcome_table_covers_every_member() -> None:
    assert {outcome for outcome, _, _ in _EVENT_CONSTRAINT_CASES} == set(EventConstraintOutcome)


@pytest.mark.parametrize(("behavior", "kind", "reason"), _EVENT_MISSING_CASES)
def test_every_event_missing_behavior_maps_to_valid_outcome(
    behavior: EventMissingBehavior,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    adapted = adapt_event_missing_behavior(behavior)
    assert adapted.kind is kind
    assert adapted.reason is reason


def test_event_missing_behavior_table_covers_every_member() -> None:
    assert {behavior for behavior, _, _ in _EVENT_MISSING_CASES} == set(EventMissingBehavior)


@pytest.mark.parametrize(("state", "kind", "reason"), _JOURNAL_TAG_INDEX_CASES)
def test_every_journal_tag_index_state_maps_to_valid_outcome(
    state: JournalTagIndexState,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_journal_tag_index_state(state)
    assert outcome.kind is kind
    assert outcome.reason is reason


def test_journal_tag_index_state_table_covers_every_member() -> None:
    assert {state for state, _, _ in _JOURNAL_TAG_INDEX_CASES} == set(JournalTagIndexState)


@pytest.mark.parametrize(("reason", "kind", "outcome_reason"), _JOURNAL_DICTIONARY_TAG_CASES)
def test_every_journal_dictionary_tag_reason_maps_to_valid_outcome(
    reason: JournalDictionaryTagReason,
    kind: OutcomeKind,
    outcome_reason: OutcomeReason,
) -> None:
    outcome = adapt_journal_dictionary_tag_reason(reason)
    assert outcome.kind is kind
    assert outcome.reason is outcome_reason


def test_journal_dictionary_tag_reason_table_covers_every_member() -> None:
    assert {reason for reason, _, _ in _JOURNAL_DICTIONARY_TAG_CASES} == set(JournalDictionaryTagReason)


@pytest.mark.parametrize(("kind", "outcome_kind", "reason"), _EVENT_FAILURE_CASES)
def test_every_event_failure_kind_maps_to_valid_outcome(
    kind: EventFailureKind,
    outcome_kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    outcome = adapt_event_failure_kind(kind)
    assert outcome.kind is outcome_kind
    assert outcome.reason is reason


def test_event_failure_kind_table_covers_every_member() -> None:
    assert {kind for kind, _, _ in _EVENT_FAILURE_CASES} == set(EventFailureKind)


def test_event_failure_fact_adapter_preserves_payload() -> None:
    fact = EventFailureFact(
        call=_call(name="DefineEvent"),
        kind=EventFailureKind.INVALID_EVENT_TYPE,
        parameter="EventType",
        argument_position=2,
        detail="event type must be 1..6",
    )
    outcome = adapt_event_failure_fact(fact, scope="event")
    assert outcome.kind is OutcomeKind.UNRESOLVED
    assert outcome.reason is OutcomeReason.EVENT_INVALID_EVENT_TYPE
    assert outcome.target == "EventType"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main",)
    assert outcome.field == "EventType"
    assert outcome.scope == "event"
    assert outcome.detail == "event type must be 1..6"
    assert outcome.span == _span()

    fallback = adapt_event_failure_fact(
        EventFailureFact(
            call=_call(name="DefineEvent"),
            kind=EventFailureKind.INVALID_CONDITION_NAME,
            parameter=None,
            argument_position=None,
        )
    )
    assert fallback.target == "DefineEvent"
    assert fallback.scope == "Main.s"


def test_event_value_constraint_fact_adapter() -> None:
    call = _call(name="DefineEvent")
    fact = EventValueConstraintFact(
        call=call,
        kind=EventConstraintKind.CLASS,
        parameter="EventClass",
        argument_position=1,
        written="0",
        raw_value=0,
        effective_value=1,
        minimum=1,
        maximum=None,
        outcome=EventConstraintOutcome.CLAMPED,
        clamped=True,
    )
    outcome = adapt_event_value_constraint_fact(fact)
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.reason is OutcomeReason.EVENT_VALUE_CLAMPED
    assert outcome.target == "EventClass"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main",)
    assert outcome.field == "EventClass"
    assert outcome.scope == "Main.s"
    assert outcome.detail == "0"
    assert outcome.span == _span()

    explicit = adapt_event_value_constraint_fact(fact, scope="explicit")
    assert explicit.scope == "explicit"


def test_event_trigger_fact_adapter() -> None:
    fact = EventTriggerFact(
        call=_call(name="TriggerEvent"),
        action=EventTriggerAction.ACTIVATE_CREATE,
        action_raw=1,
        action_argument_position=1,
        action_valid=True,
        event_type_raw=1,
        event_type_argument_position=2,
        event_type_valid=True,
        dynamic_creation_event_type_allowed=True,
        missing_event_behavior=EventMissingBehavior.CREATE,
        missing_event_allowed_without_error=True,
        failure=None,
    )
    outcome = adapt_event_trigger_fact(fact)
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.reason is OutcomeReason.EVENT_MISSING_CREATE
    assert outcome.target == "TriggerEvent"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.scope == "Main.s"
    assert outcome.detail == "activate-create"

    explicit = adapt_event_trigger_fact(fact, scope="explicit")
    assert explicit.scope == "explicit"

    failed_fact = replace(
        fact,
        failure=EventFailureKind.INVALID_EVENT_TYPE,
    )
    failed = adapt_event_trigger_fact(failed_fact)
    assert failed.kind is OutcomeKind.UNRESOLVED
    assert failed.reason is OutcomeReason.EVENT_INVALID_EVENT_TYPE
    assert failed.detail == "invalid-event-type"
    assert failed.scope == "Main.s"


def test_unmapped_project_member_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped SelectionStatus"):
        adapt_selection_status(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped UnresolvedReason"):
        adapt_unresolved_reason(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped StorageInstanceStatus"):
        adapt_storage_instance_status(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped StorageUnresolvedReason"):
        adapt_storage_unresolved_reason(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped InstantiationStatus"):
        adapt_instantiation_status(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped InstantiationStatus"):
        adapt_instantiation_status(invalid_value("bogus"), unresolved_reason=invalid_value("also-bogus"))
    with pytest.raises(ValueError, match="unmapped JournalLayoutStatus"):
        adapt_journal_layout_status(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped JournalLayoutMismatch"):
        adapt_journal_layout_mismatch(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped JournalAssociationStatus"):
        adapt_journal_association_status(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped JournalTagIndexState"):
        adapt_journal_tag_index_state(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped JournalDictionaryTagReason"):
        adapt_journal_dictionary_tag_reason(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped EventConstraintOutcome"):
        adapt_event_constraint_outcome(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped EventFailureKind"):
        adapt_event_failure_kind(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped EventMissingBehavior"):
        adapt_event_missing_behavior(invalid_value("bogus"))
    with pytest.raises(ValueError, match="unmapped UnresolvedReason"):
        adapt_instantiation_status(
            InstantiationStatus.UNRESOLVED_MISSING,
            unresolved_reason=invalid_value("bogus"),
        )
