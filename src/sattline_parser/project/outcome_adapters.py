"""Adapters from project-side internal state to shared outcomes.

This module lives in the project layer. It maps every member of the project
selection, storage, instantiation, journal, and event status and reason enums
to an explicit public outcome; an unmapped member raises instead of becoming a
generic unknown result. Existing internal classes and enums are read-only
inputs and are not modified here.
"""

from __future__ import annotations

from collections.abc import Mapping

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeLink,
    OutcomeOrigin,
    OutcomeReason,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.project.instantiation import (
    InstantiationStatus,
    ModuleInstantiationEdge,
    ModuleInstantiationNode,
    ModuleInstantiationUnresolved,
)
from sattline_parser.project.introspection import (
    ResolvedAccess,
    ResolvedCall,
    ResolvedReference,
    UnresolvedReason,
)
from sattline_parser.project.resolution import DefinitionSelection, SelectionStatus
from sattline_parser.project.semantic_facts import (
    EventConstraintOutcome,
    EventFailureFact,
    EventFailureKind,
    EventMissingBehavior,
    EventTriggerFact,
    EventValueConstraintFact,
    JournalAssociation,
    JournalAssociationStatus,
    JournalDictionaryTagReason,
    JournalLayoutCompatibility,
    JournalLayoutMismatch,
    JournalLayoutStatus,
    JournalTagIndexState,
)
from sattline_parser.project.storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageInstanceStatus,
    StorageLocation,
    StorageUnresolvedFact,
    StorageUnresolvedReason,
)
from sattline_parser.validation.mapping_storage import StorageIdentity
from sattline_parser.validation.outcome_adapters import adapt_binding_status_key, adapt_storage_identity

__all__ = [
    "adapt_definition_selection",
    "adapt_event_constraint_outcome",
    "adapt_event_failure_fact",
    "adapt_event_failure_kind",
    "adapt_event_missing_behavior",
    "adapt_event_trigger_fact",
    "adapt_event_value_constraint_fact",
    "adapt_expanded_module_instance",
    "adapt_expanded_module_instance_key",
    "adapt_instantiation_status",
    "adapt_journal_association",
    "adapt_journal_association_status",
    "adapt_journal_dictionary_tag_reason",
    "adapt_journal_layout_compatibility",
    "adapt_journal_layout_mismatch",
    "adapt_journal_layout_status",
    "adapt_journal_tag_index_state",
    "adapt_module_instantiation_edge",
    "adapt_module_instantiation_node",
    "adapt_module_instantiation_unresolved",
    "adapt_resolved_access",
    "adapt_resolved_call",
    "adapt_resolved_call_key",
    "adapt_resolved_parameter_binding",
    "adapt_resolved_parameter_binding_key",
    "adapt_resolved_reference",
    "adapt_selection_status",
    "adapt_storage_instance_status",
    "adapt_storage_instance_status_key",
    "adapt_storage_location",
    "adapt_storage_unresolved_fact",
    "adapt_storage_unresolved_fact_key",
    "adapt_storage_unresolved_reason",
    "adapt_storage_unresolved_reason_key",
    "adapt_unresolved_reason",
]


_UNRESOLVED_REASONS: dict[UnresolvedReason, OutcomeReason] = {
    UnresolvedReason.NO_SELECTED_OWNER: OutcomeReason.NO_SELECTED_OWNER,
    UnresolvedReason.PRIVATE_DEFINITION: OutcomeReason.PRIVATE_DEFINITION,
    UnresolvedReason.UNKNOWN_FIELD: OutcomeReason.UNKNOWN_FIELD,
    UnresolvedReason.UNKNOWN_DATATYPE: OutcomeReason.UNKNOWN_DATATYPE,
    UnresolvedReason.UNKNOWN_RULE: OutcomeReason.UNKNOWN_RULE,
    UnresolvedReason.MODULE_TYPE_CYCLE: OutcomeReason.MODULE_TYPE_CYCLE,
}

_SELECTION_STATUSES: dict[SelectionStatus, tuple[OutcomeKind, OutcomeReason]] = {
    SelectionStatus.FOUND: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    SelectionStatus.MISSING: (OutcomeKind.UNRESOLVED, OutcomeReason.NO_SELECTED_OWNER),
    SelectionStatus.PRIVATE: (OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_DEFINITION),
}

_STORAGE_INSTANCE_STATUSES: dict[StorageInstanceStatus, tuple[OutcomeKind, OutcomeReason]] = {
    StorageInstanceStatus.RESOLVED: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    StorageInstanceStatus.UNKNOWN_MODULE_TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_MODULE_TYPE),
    StorageInstanceStatus.PRIVATE_MODULE_TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_MODULE_TYPE),
    StorageInstanceStatus.MODULE_TYPE_CYCLE: (OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
}

_STORAGE_UNRESOLVED_REASONS: dict[StorageUnresolvedReason, tuple[OutcomeKind, OutcomeReason]] = {
    StorageUnresolvedReason.UNKNOWN_MODULE_TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_MODULE_TYPE),
    StorageUnresolvedReason.PRIVATE_MODULE_TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_MODULE_TYPE),
    StorageUnresolvedReason.MODULE_TYPE_CYCLE: (OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
    StorageUnresolvedReason.PARAMETER_UNRESOLVED: (OutcomeKind.UNRESOLVED, OutcomeReason.PARAMETER_UNRESOLVED),
    StorageUnresolvedReason.SOURCE_UNRESOLVED: (OutcomeKind.UNRESOLVED, OutcomeReason.SOURCE_UNRESOLVED),
    StorageUnresolvedReason.UNKNOWN_DATATYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_DATATYPE),
    StorageUnresolvedReason.UNKNOWN_FIELD: (OutcomeKind.UNRESOLVED, OutcomeReason.UNKNOWN_FIELD),
    StorageUnresolvedReason.RECORD_CYCLE: (OutcomeKind.UNRESOLVED, OutcomeReason.RECORD_CYCLE),
    StorageUnresolvedReason.UNMODELED_RECORD: (OutcomeKind.UNPROVEN, OutcomeReason.UNMODELED_RECORD),
    StorageUnresolvedReason.EXPANSION_LIMIT: (OutcomeKind.UNRESOLVED, OutcomeReason.BUDGET_LIMIT),
}

_INSTANTIATION_STATUSES: dict[InstantiationStatus, tuple[OutcomeKind, OutcomeReason]] = {
    InstantiationStatus.RESOLVED: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    InstantiationStatus.UNRESOLVED_MISSING: (OutcomeKind.UNRESOLVED, OutcomeReason.NO_SELECTED_OWNER),
    InstantiationStatus.UNRESOLVED_PRIVATE: (OutcomeKind.UNRESOLVED, OutcomeReason.PRIVATE_DEFINITION),
    InstantiationStatus.CYCLE: (OutcomeKind.UNRESOLVED, OutcomeReason.MODULE_TYPE_CYCLE),
}

_JOURNAL_LAYOUT_STATUSES: dict[JournalLayoutStatus, tuple[OutcomeKind, OutcomeReason]] = {
    JournalLayoutStatus.COMPATIBLE: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    JournalLayoutStatus.INCOMPATIBLE: (OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_MISMATCH),
    JournalLayoutStatus.UNRESOLVED: (OutcomeKind.UNPROVEN, OutcomeReason.LAYOUT_UNRESOLVED),
}

_JOURNAL_LAYOUT_MISMATCHES: dict[JournalLayoutMismatch, tuple[OutcomeKind, OutcomeReason]] = {
    JournalLayoutMismatch.NONE: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    JournalLayoutMismatch.COUNT: (OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_COUNT_MISMATCH),
    JournalLayoutMismatch.TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.LAYOUT_TYPE_MISMATCH),
    JournalLayoutMismatch.UNRESOLVED: (OutcomeKind.UNPROVEN, OutcomeReason.LAYOUT_UNRESOLVED),
}

_JOURNAL_ASSOCIATIONS: dict[JournalAssociationStatus, tuple[OutcomeKind, OutcomeReason]] = {
    JournalAssociationStatus.SAME: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    JournalAssociationStatus.DIFFERENT: (OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_DIFFERENT),
    JournalAssociationStatus.UNRESOLVED: (OutcomeKind.UNPROVEN, OutcomeReason.JOURNAL_UNRESOLVED),
}

_EVENT_CONSTRAINTS: dict[EventConstraintOutcome, tuple[OutcomeKind, OutcomeReason]] = {
    EventConstraintOutcome.ACCEPTED: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    EventConstraintOutcome.CLAMPED: (OutcomeKind.RESOLVED, OutcomeReason.EVENT_VALUE_CLAMPED),
    EventConstraintOutcome.COERCED: (OutcomeKind.RESOLVED, OutcomeReason.EVENT_VALUE_COERCED),
    EventConstraintOutcome.INVALID: (OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_VALUE_INVALID),
    EventConstraintOutcome.UNKNOWN: (OutcomeKind.UNPROVEN, OutcomeReason.EVENT_VALUE_UNKNOWN),
}

_EVENT_MISSING_BEHAVIORS: dict[EventMissingBehavior, tuple[OutcomeKind, OutcomeReason]] = {
    EventMissingBehavior.CREATE: (OutcomeKind.RESOLVED, OutcomeReason.EVENT_MISSING_CREATE),
    EventMissingBehavior.NO_ERROR: (OutcomeKind.RESOLVED, OutcomeReason.EVENT_MISSING_NO_ERROR),
    EventMissingBehavior.UNKNOWN: (OutcomeKind.UNPROVEN, OutcomeReason.EVENT_MISSING_UNKNOWN),
}

_JOURNAL_TAG_INDEX_STATES: dict[JournalTagIndexState, tuple[OutcomeKind, OutcomeReason]] = {
    JournalTagIndexState.INITIAL_NEGATIVE_ONE: (
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_TAG_INDEX_INITIAL_NEGATIVE_ONE,
    ),
    JournalTagIndexState.ZERO: (OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_TAG_INDEX_ZERO),
    JournalTagIndexState.POSITIVE: (OutcomeKind.RESOLVED, OutcomeReason.JOURNAL_TAG_INDEX_POSITIVE),
    JournalTagIndexState.BELOW_NEGATIVE_ONE: (
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_TAG_INDEX_BELOW_NEGATIVE_ONE,
    ),
    JournalTagIndexState.UNKNOWN: (OutcomeKind.UNPROVEN, OutcomeReason.JOURNAL_TAG_INDEX_UNKNOWN),
}

_JOURNAL_DICTIONARY_TAG_REASONS: dict[JournalDictionaryTagReason, tuple[OutcomeKind, OutcomeReason]] = {
    JournalDictionaryTagReason.SUPPORTED_STRING_DESTINATION: (
        OutcomeKind.RESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_SUPPORTED,
    ),
    JournalDictionaryTagReason.NON_STRING_DESTINATION: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_NON_STRING_DESTINATION,
    ),
    JournalDictionaryTagReason.ORDINARY_WRITE_REJECTS_DICTIONARY_TAG: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_WRITE_REJECTED,
    ),
    JournalDictionaryTagReason.UNKNOWN_DESTINATION: (
        OutcomeKind.UNPROVEN,
        OutcomeReason.JOURNAL_DICTIONARY_TAG_UNKNOWN_DESTINATION,
    ),
}

_EVENT_FAILURE_KINDS: dict[EventFailureKind, tuple[OutcomeKind, OutcomeReason]] = {
    EventFailureKind.INVALID_CONDITION_NAME: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_INVALID_CONDITION_NAME,
    ),
    EventFailureKind.CONDITION_NAME_TOO_LONG: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_CONDITION_NAME_TOO_LONG,
    ),
    EventFailureKind.INVALID_TIME_FILTER: (OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_INVALID_TIME_FILTER),
    EventFailureKind.INVALID_EVENT_TYPE: (OutcomeKind.UNRESOLVED, OutcomeReason.EVENT_INVALID_EVENT_TYPE),
    EventFailureKind.INVALID_TRIGGER_ACTION: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_INVALID_TRIGGER_ACTION,
    ),
    EventFailureKind.DYNAMIC_EVENT_TYPE_NOT_ALLOWED: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_DYNAMIC_EVENT_TYPE_NOT_ALLOWED,
    ),
    EventFailureKind.DUPLICATE_REGISTERED_NAME: (
        OutcomeKind.UNRESOLVED,
        OutcomeReason.EVENT_DUPLICATE_REGISTERED_NAME,
    ),
}


def _mapped[K, V](table: Mapping[K, V], member: K, label: str) -> V:
    try:
        return table[member]
    except KeyError:
        raise ValueError(f"unmapped {label}: {member!r}") from None


def _payload_outcome(
    base: ResolutionOutcome,
    *,
    target: str | None = None,
    owner: str | None = None,
    unit: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    field: str | None = None,
    span: SourceSpan | None = None,
    scope: str | None = None,
    datatype: str | None = None,
    const: bool | None = None,
    state: bool | None = None,
    writable: bool | None = None,
    alias_depth: int | None = None,
    detail: str | None = None,
    alias_chain: tuple[OutcomeLink, ...] = (),
    source_storage: OutcomeStorage | None = None,
    provenance: tuple[OutcomeOrigin, ...] = (),
) -> ResolutionOutcome:
    return ResolutionOutcome(
        kind=base.kind,
        reason=base.reason,
        target=target,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        field=field,
        span=span,
        scope=scope,
        datatype=datatype,
        const=const,
        state=state,
        writable=writable,
        alias_depth=alias_depth,
        detail=detail,
        alias_chain=alias_chain,
        source_storage=source_storage,
        provenance=provenance,
    )


def adapt_unresolved_reason(
    reason: UnresolvedReason,
    *,
    target: str | None = None,
    owner: str | None = None,
    unit: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    detail: str | None = None,
) -> ResolutionOutcome:
    """Map one project unresolved reason to an unresolved shared outcome."""
    mapped = _mapped(_UNRESOLVED_REASONS, reason, "UnresolvedReason")
    return ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=mapped,
        target=target,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        span=span,
        scope=scope,
        detail=detail,
    )


def adapt_selection_status(status: SelectionStatus) -> ResolutionOutcome:
    """Map one ordered definition selection status to a shared outcome."""
    kind, reason = _mapped(_SELECTION_STATUSES, status, "SelectionStatus")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_definition_selection[T](
    selection: DefinitionSelection[T],
    *,
    name: str | None = None,
    requester: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map an ordered definition selection, marking dependency selection inherited.

    A found definition supplied by a dependency becomes ``INHERITED`` and records
    the dependency entry as the source origin. A local found selection is
    resolved; missing and private selections keep their explicit reasons.
    """
    target = name if name is not None else selection.owner
    if selection.status is SelectionStatus.FOUND:
        dependency = selection.dependency
        if dependency is not None:
            origin = OutcomeOrigin(
                owner=selection.owner,
                library=library,
                unit=dependency.delivered_name,
                target=dependency.logical_name,
                path=path,
                span=dependency.span,
            )
            return ResolutionOutcome(
                kind=OutcomeKind.INHERITED,
                reason=OutcomeReason.NONE,
                target=target,
                owner=selection.owner,
                unit=requester,
                library=library,
                inherited_from=origin,
                path=path,
                span=span,
                scope=scope,
                provenance=(origin,),
            )
        return ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            target=target,
            owner=selection.owner,
            unit=requester,
            library=library,
            path=path,
            span=span,
            scope=scope,
        )
    kind, reason = _mapped(_SELECTION_STATUSES, selection.status, "SelectionStatus")
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=target,
        owner=selection.owner,
        unit=requester,
        library=library,
        path=path,
        span=span,
        scope=scope,
    )


def _source_target_outcome(
    *,
    target: str | None,
    unresolved_reason: UnresolvedReason | None,
    owner: str,
    unit: str,
    library: str | None,
    path: tuple[str, ...],
    span: SourceSpan | None,
    scope: str,
    detail: str,
) -> ResolutionOutcome:
    if target is not None:
        return ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            target=target,
            owner=owner,
            unit=unit,
            library=library,
            path=path,
            span=span,
            scope=scope,
            detail=detail,
        )
    if unresolved_reason is None:
        raise ValueError("source fact has neither a selected target nor an unresolved reason")
    return adapt_unresolved_reason(
        unresolved_reason,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        span=span,
        scope=scope,
        detail=detail,
    )


def adapt_resolved_reference(
    reference: ResolvedReference,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one resolved or unresolved index reference."""
    return _source_target_outcome(
        target=reference.target_key,
        unresolved_reason=reference.unresolved_reason,
        owner=reference.owner,
        unit=reference.program,
        library=reference.library,
        path=reference.module_path,
        span=reference.span,
        scope=scope if scope is not None else reference.source,
        detail=reference.text,
    )


def adapt_resolved_access(
    access: ResolvedAccess,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one resolved or unresolved index access."""
    return _source_target_outcome(
        target=access.target_key,
        unresolved_reason=access.unresolved_reason,
        owner=access.owner,
        unit=access.program,
        library=access.library,
        path=access.module_path,
        span=access.span,
        scope=scope if scope is not None else access.source,
        detail=access.text,
    )


def adapt_resolved_call(
    call: ResolvedCall,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one resolved or unresolved index call."""
    return _source_target_outcome(
        target=call.target,
        unresolved_reason=call.unresolved_reason,
        owner=call.owner,
        unit=call.program,
        library=call.library,
        path=call.module_path,
        span=call.span,
        scope=scope if scope is not None else call.source,
        detail=call.name,
    )


def adapt_resolved_call_key(call: ResolvedCall) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one resolved or unresolved index call to a lightweight outcome key."""
    return _source_target_key(call.target, call.unresolved_reason)


def _source_target_key(
    target: str | None,
    unresolved_reason: UnresolvedReason | None,
) -> tuple[OutcomeKind, OutcomeReason]:
    if target is not None:
        return OutcomeKind.RESOLVED, OutcomeReason.NONE
    if unresolved_reason is None:
        raise ValueError("source fact has neither a selected target nor an unresolved reason")
    return OutcomeKind.UNRESOLVED, _mapped(_UNRESOLVED_REASONS, unresolved_reason, "UnresolvedReason")


def adapt_storage_instance_status_key(status: StorageInstanceStatus) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one expanded module-instance status to a lightweight outcome key."""
    return _mapped(_STORAGE_INSTANCE_STATUSES, status, "StorageInstanceStatus")


def adapt_storage_instance_status(
    status: StorageInstanceStatus,
    *,
    target: str | None = None,
    owner: str | None = None,
    unit: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    detail: str | None = None,
) -> ResolutionOutcome:
    """Map one expanded module-instance status to a shared outcome."""
    kind, reason = adapt_storage_instance_status_key(status)
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=target,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        span=span,
        scope=scope,
        detail=detail,
    )


def adapt_storage_unresolved_reason_key(
    reason: StorageUnresolvedReason,
) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one storage coverage-gap reason to a lightweight outcome key."""
    return _mapped(_STORAGE_UNRESOLVED_REASONS, reason, "StorageUnresolvedReason")


def adapt_storage_unresolved_reason(
    reason: StorageUnresolvedReason,
    *,
    target: str | None = None,
    owner: str | None = None,
    unit: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    detail: str | None = None,
) -> ResolutionOutcome:
    """Map one storage coverage-gap reason to a shared outcome.

    An expansion limit keeps the explicit ``BUDGET_LIMIT`` reason, cycles keep
    their specific reason, and an unmodeled record is an unproven shape.
    """
    kind, mapped = adapt_storage_unresolved_reason_key(reason)
    return ResolutionOutcome(
        kind=kind,
        reason=mapped,
        target=target,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        span=span,
        scope=scope,
        detail=detail,
    )


def adapt_storage_unresolved_fact(fact: StorageUnresolvedFact) -> ResolutionOutcome:
    """Map one storage unresolved coverage fact."""
    return adapt_storage_unresolved_reason(
        fact.reason,
        owner=fact.unit,
        unit=fact.program,
        path=fact.path,
        span=fact.span,
        scope=fact.kind,
        detail=fact.detail,
    )


def adapt_storage_unresolved_fact_key(fact: StorageUnresolvedFact) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one storage unresolved coverage fact to a lightweight outcome key."""
    return adapt_storage_unresolved_reason_key(fact.reason)


def adapt_expanded_module_instance_key(instance: ExpandedModuleInstance) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one expanded module instance to a lightweight outcome key."""
    return adapt_storage_instance_status_key(instance.status)


def adapt_expanded_module_instance(
    instance: ExpandedModuleInstance,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one expanded module instance and its module-type provenance."""
    base = adapt_storage_instance_status(instance.status)
    provenance: tuple[OutcomeOrigin, ...] = ()
    if instance.moduletype_owner is not None or instance.moduletype_key is not None:
        provenance = (
            OutcomeOrigin(
                owner=instance.moduletype_owner,
                library=instance.library,
                target=instance.moduletype_key,
                path=instance.path,
                span=instance.span,
            ),
        )
    return _payload_outcome(
        base,
        target=instance.moduletype_name if instance.moduletype_name is not None else instance.name,
        owner=instance.unit,
        unit=instance.program,
        library=instance.library,
        path=instance.path,
        span=instance.span,
        scope=scope if scope is not None else instance.source,
        detail=instance.file,
        provenance=provenance,
    )


def adapt_resolved_parameter_binding_key(
    binding: ResolvedParameterBinding,
) -> tuple[OutcomeKind, OutcomeReason]:
    """Map one resolved module parameter binding to a lightweight outcome key."""
    kind, reason = adapt_binding_status_key(binding.status, binding.reason)
    if kind is OutcomeKind.RESOLVED and (binding.alias_depth > 0 or binding.source_storage is not None):
        kind = OutcomeKind.INHERITED
    return kind, reason


def adapt_resolved_parameter_binding(
    binding: ResolvedParameterBinding,
    *,
    owner: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one resolved module parameter binding.

    A resolved binding whose value came from caller storage or an alias chain is
    ``INHERITED`` and carries the source origin and storage snapshot.
    """
    kind, reason = adapt_resolved_parameter_binding_key(binding)
    inherited_from: OutcomeOrigin | None = None
    if kind is OutcomeKind.INHERITED:
        inherited_from = _source_origin(
            binding.source_storage,
            target=binding.source_text or binding.formal_name,
            path=path if path else binding.instance_path,
            span=span,
            library=library,
            owner=owner,
        )
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=binding.formal_name,
        owner=owner,
        library=library,
        inherited_from=inherited_from,
        path=path if path else binding.instance_path,
        field=binding.formal_name,
        span=span,
        scope=scope,
        datatype=binding.source_datatype if binding.source_datatype is not None else binding.formal_datatype,
        detail=binding.source_text,
        alias_depth=binding.alias_depth,
        source_storage=(
            adapt_storage_identity(binding.source_storage, library=library, unit=owner)
            if binding.source_storage is not None
            else None
        ),
        provenance=() if inherited_from is None else (inherited_from,),
    )


def _source_origin(
    storage: StorageIdentity | None,
    *,
    target: str | None,
    path: tuple[str, ...],
    span: SourceSpan | None,
    library: str | None,
    owner: str | None,
) -> OutcomeOrigin:
    if storage is None:
        return OutcomeOrigin(owner=owner, library=library, target=target, path=path, span=span)
    origin_path = path or (*storage.module_path, *storage.folded_segments)
    return OutcomeOrigin(
        owner=storage.owner or owner or None,
        library=library,
        target=target,
        path=origin_path,
        span=span,
    )


def adapt_storage_location(location: StorageLocation) -> ResolutionOutcome:
    """Map one concrete storage location, preserving alias paths as payload."""
    alias_chain = tuple(
        OutcomeLink(target=".".join(alias), source_path=alias, library=location.library, unit=location.program)
        for alias in location.alias_paths
    )
    provenance = tuple(
        OutcomeOrigin(
            owner=location.unit,
            library=location.library,
            unit=location.program,
            path=alias,
        )
        for alias in location.alias_paths
    )
    return ResolutionOutcome(
        kind=OutcomeKind.RESOLVED,
        reason=OutcomeReason.NONE,
        target=location.definition_key,
        owner=location.unit,
        unit=location.program,
        library=location.library,
        path=location.qualified_path,
        datatype=location.datatype,
        const=location.const,
        state=location.state,
        source_storage=adapt_storage_identity(location.storage, library=location.library, unit=location.program),
        alias_chain=alias_chain,
        provenance=provenance,
    )


def adapt_instantiation_status(
    status: InstantiationStatus,
    *,
    unresolved_reason: UnresolvedReason | None = None,
    target: str | None = None,
    owner: str | None = None,
    unit: str | None = None,
    library: str | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    detail: str | None = None,
    provenance: tuple[OutcomeOrigin, ...] = (),
) -> ResolutionOutcome:
    """Map one instantiation status and optional unresolved reason.

    Missing, private, and cyclic statuses keep their own reasons; an explicit
    unresolved reason refines the reason for a non-resolved status.
    """
    kind, default_reason = _mapped(_INSTANTIATION_STATUSES, status, "InstantiationStatus")
    reason = default_reason
    if kind is not OutcomeKind.RESOLVED and unresolved_reason is not None:
        reason = _mapped(_UNRESOLVED_REASONS, unresolved_reason, "UnresolvedReason")
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=target,
        owner=owner,
        unit=unit,
        library=library,
        path=path,
        span=span,
        scope=scope,
        detail=detail,
        provenance=provenance,
    )


def adapt_module_instantiation_node(
    node: ModuleInstantiationNode,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one module instantiation graph node."""
    provenance: tuple[OutcomeOrigin, ...] = ()
    if node.moduletype_owner is not None:
        provenance = (
            OutcomeOrigin(
                owner=node.moduletype_owner,
                library=node.library,
                target=node.moduletype_name,
                path=node.module_path,
                span=node.span,
            ),
        )
    return adapt_instantiation_status(
        node.status,
        unresolved_reason=node.unresolved_reason,
        target=node.moduletype_name if node.moduletype_name is not None else node.name,
        owner=node.owner,
        unit=node.program,
        library=node.library,
        path=node.module_path,
        span=node.span,
        scope=scope if scope is not None else node.source,
        detail=node.file,
        provenance=provenance,
    )


def adapt_module_instantiation_edge(edge: ModuleInstantiationEdge) -> ResolutionOutcome:
    """Map one module instantiation graph edge."""
    return adapt_instantiation_status(
        edge.status,
        unresolved_reason=edge.unresolved_reason,
        target=edge.target_key if edge.target_key is not None else edge.moduletype_name,
        owner=edge.owner,
        unit=edge.program,
        path=edge.module_path,
        span=edge.span,
        detail=edge.instance_name,
    )


def adapt_module_instantiation_unresolved(fact: ModuleInstantiationUnresolved) -> ResolutionOutcome:
    """Map one module instantiation unresolved gap."""
    reason = fact.reason
    if isinstance(reason, StorageUnresolvedReason):
        base = adapt_storage_unresolved_reason(reason)
    else:
        base = adapt_unresolved_reason(reason)
    return _payload_outcome(
        base,
        target=fact.moduletype_name if fact.moduletype_name is not None else fact.name,
        owner=fact.owner,
        unit=fact.program,
        path=fact.path,
        span=fact.span,
        detail=fact.detail,
    )


def adapt_journal_layout_status(status: JournalLayoutStatus) -> ResolutionOutcome:
    """Map one journal layout compatibility status."""
    kind, reason = _mapped(_JOURNAL_LAYOUT_STATUSES, status, "JournalLayoutStatus")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_journal_layout_mismatch(mismatch: JournalLayoutMismatch) -> ResolutionOutcome:
    """Map one journal layout mismatch kind."""
    kind, reason = _mapped(_JOURNAL_LAYOUT_MISMATCHES, mismatch, "JournalLayoutMismatch")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_journal_layout_compatibility(
    compatibility: JournalLayoutCompatibility,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one journal layout compatibility comparison."""
    base = adapt_journal_layout_status(compatibility.status)
    if compatibility.status is JournalLayoutStatus.INCOMPATIBLE and (
        compatibility.mismatch is not JournalLayoutMismatch.NONE
    ):
        base = adapt_journal_layout_mismatch(compatibility.mismatch)
    return _payload_outcome(
        base,
        target=compatibility.left.record_name,
        path=(),
        scope=scope,
        provenance=(
            OutcomeOrigin(target=compatibility.left.record_name),
            OutcomeOrigin(target=compatibility.right.record_name),
        ),
    )


def adapt_journal_association_status(status: JournalAssociationStatus) -> ResolutionOutcome:
    """Map one journal association status."""
    kind, reason = _mapped(_JOURNAL_ASSOCIATIONS, status, "JournalAssociationStatus")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_journal_association(
    association: JournalAssociation,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one journal association result."""
    base = adapt_journal_association_status(association.status)
    return _payload_outcome(
        base,
        target=association.tag.text if association.tag is not None else None,
        scope=scope,
    )


def adapt_journal_tag_index_state(state: JournalTagIndexState) -> ResolutionOutcome:
    """Map one journal tag-index state."""
    kind, reason = _mapped(_JOURNAL_TAG_INDEX_STATES, state, "JournalTagIndexState")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_journal_dictionary_tag_reason(reason: JournalDictionaryTagReason) -> ResolutionOutcome:
    """Map one dictionary-tag support or rejection reason."""
    kind, outcome_reason = _mapped(
        _JOURNAL_DICTIONARY_TAG_REASONS,
        reason,
        "JournalDictionaryTagReason",
    )
    return ResolutionOutcome(kind=kind, reason=outcome_reason)


def adapt_event_constraint_outcome(outcome: EventConstraintOutcome) -> ResolutionOutcome:
    """Map one event constraint outcome."""
    kind, reason = _mapped(_EVENT_CONSTRAINTS, outcome, "EventConstraintOutcome")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_event_missing_behavior(behavior: EventMissingBehavior) -> ResolutionOutcome:
    """Map one missing-event trigger behavior."""
    kind, reason = _mapped(_EVENT_MISSING_BEHAVIORS, behavior, "EventMissingBehavior")
    return ResolutionOutcome(kind=kind, reason=reason)


def adapt_event_failure_kind(kind: EventFailureKind) -> ResolutionOutcome:
    """Map one confirmed event failure kind."""
    outcome_kind, reason = _mapped(_EVENT_FAILURE_KINDS, kind, "EventFailureKind")
    return ResolutionOutcome(kind=outcome_kind, reason=reason)


def adapt_event_failure_fact(
    fact: EventFailureFact,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one event failure fact with its call-site payload."""
    base = adapt_event_failure_kind(fact.kind)
    return _payload_outcome(
        base,
        target=fact.parameter if fact.parameter is not None else fact.call.name,
        owner=fact.call.owner,
        unit=fact.call.program,
        library=fact.call.library,
        path=fact.call.module_path,
        field=fact.parameter,
        span=fact.call.span,
        scope=scope if scope is not None else fact.call.source,
        detail=fact.detail,
    )


def adapt_event_value_constraint_fact(
    fact: EventValueConstraintFact,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one event value constraint fact with its call-site payload."""
    base = adapt_event_constraint_outcome(fact.outcome)
    return _payload_outcome(
        base,
        target=fact.parameter,
        owner=fact.call.owner,
        unit=fact.call.program,
        library=fact.call.library,
        path=fact.call.module_path,
        field=fact.parameter,
        span=fact.call.span,
        scope=scope if scope is not None else fact.call.source,
        detail=fact.written,
    )


def adapt_event_trigger_fact(
    fact: EventTriggerFact,
    *,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one event trigger fact with its call-site payload.

    A confirmed trigger failure wins over the missing-event behavior because it
    makes the action outcome unresolved regardless of what the missing-event
    branch would do.
    """
    if fact.failure is not None:
        base = adapt_event_failure_kind(fact.failure)
        detail = fact.failure.value
    else:
        base = adapt_event_missing_behavior(fact.missing_event_behavior)
        detail = fact.action.value
    return _payload_outcome(
        base,
        target=fact.call.name,
        owner=fact.call.owner,
        unit=fact.call.program,
        library=fact.call.library,
        path=fact.call.module_path,
        span=fact.call.span,
        scope=scope if scope is not None else fact.call.source,
        detail=detail,
    )
