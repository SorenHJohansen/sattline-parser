"""Adapters from validation-side internal state to shared outcomes.

This module lives in the validation layer and imports only validation, model,
and ``outcomes`` types. It maps every member of the validation status and
reason enums to an explicit public outcome; an unmapped member raises instead
of becoming a generic unknown result. Existing internal classes and enums are
read-only inputs and are not modified here.
"""

from __future__ import annotations

from collections.abc import Mapping

from sattline_parser.models.ast_model import ScalarDatatype, SourceSpan
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeLink,
    OutcomeOrigin,
    OutcomeReason,
    OutcomeSourceKind,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    EffectiveBinding,
    GlobalResolution,
    MappingSourceKind,
    MappingStorage,
    ResolvedVariableStorage,
    StorageIdentity,
)
from sattline_parser.validation.sequence_declarations import (
    FieldAvailability,
    GeneratedSequenceDeclaration,
)
from sattline_parser.validation.type_rules import TypeOutcome

__all__ = [
    "adapt_binding_reason",
    "adapt_binding_status",
    "adapt_binding_status_key",
    "adapt_effective_binding",
    "adapt_field_availability",
    "adapt_generated_sequence_field",
    "adapt_global_resolution",
    "adapt_mapping_source_kind",
    "adapt_resolved_variable_storage",
    "adapt_storage_identity",
    "adapt_type_outcome",
]


_BINDING_REASONS: dict[BindingReason, OutcomeReason] = {
    BindingReason.NONE: OutcomeReason.NONE,
    BindingReason.UNKNOWN_TARGET: OutcomeReason.UNKNOWN_TARGET,
    BindingReason.DUPLICATE_TARGET: OutcomeReason.DUPLICATE_TARGET,
    BindingReason.FORMALS_UNKNOWN: OutcomeReason.FORMALS_UNKNOWN,
    BindingReason.TARGET_FIELD_UNKNOWN: OutcomeReason.TARGET_FIELD_UNKNOWN,
    BindingReason.SOURCE_MISSING: OutcomeReason.SOURCE_MISSING,
    BindingReason.SOURCE_UNRESOLVED: OutcomeReason.SOURCE_UNRESOLVED,
    BindingReason.FIELD_UNKNOWN: OutcomeReason.UNKNOWN_FIELD,
    BindingReason.FIELD_UNRESOLVED: OutcomeReason.FIELD_UNPROVEN,
    BindingReason.LITERAL_INVALID: OutcomeReason.LITERAL_INVALID,
    BindingReason.LITERAL_TYPE_MISMATCH: OutcomeReason.LITERAL_TYPE_MISMATCH,
    BindingReason.TYPE_MISMATCH: OutcomeReason.TYPE_MISMATCH,
    BindingReason.UNKNOWN_DATATYPE: OutcomeReason.UNKNOWN_DATATYPE,
    BindingReason.ALIAS_CYCLE: OutcomeReason.ALIAS_CYCLE,
    BindingReason.GLOBAL_CYCLE: OutcomeReason.GLOBAL_CYCLE,
    BindingReason.GLOBAL_NO_CAPABILITY: OutcomeReason.GLOBAL_NO_CAPABILITY,
    BindingReason.GLOBAL_TOP: OutcomeReason.GLOBAL_TOP,
}

_BINDING_STATUSES: dict[BindingStatus, tuple[OutcomeKind, OutcomeReason | None]] = {
    BindingStatus.RESOLVED: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    BindingStatus.LITERAL_CONVERSION: (OutcomeKind.RESOLVED, OutcomeReason.LITERAL_CONVERSION),
    BindingStatus.TYPE_MISMATCH: (OutcomeKind.UNRESOLVED, OutcomeReason.TYPE_MISMATCH),
    BindingStatus.UNRESOLVED: (OutcomeKind.UNRESOLVED, None),
    BindingStatus.UNPROVEN: (OutcomeKind.UNPROVEN, OutcomeReason.UNPROVEN_SHAPE),
    BindingStatus.STALE: (OutcomeKind.UNRESOLVED, OutcomeReason.STALE_MAPPING),
}

_MAPPING_SOURCE_KINDS: dict[MappingSourceKind, OutcomeSourceKind] = {
    MappingSourceKind.VARIABLE: OutcomeSourceKind.VARIABLE,
    MappingSourceKind.LITERAL: OutcomeSourceKind.LITERAL,
    MappingSourceKind.GLOBAL: OutcomeSourceKind.GLOBAL,
}

_FIELD_AVAILABILITIES: dict[FieldAvailability, tuple[OutcomeKind, OutcomeReason]] = {
    FieldAvailability.AVAILABLE: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    FieldAvailability.UNAVAILABLE: (OutcomeKind.UNRESOLVED, OutcomeReason.FIELD_UNAVAILABLE),
    FieldAvailability.UNPROVEN: (OutcomeKind.UNPROVEN, OutcomeReason.FIELD_UNPROVEN),
}

_TYPE_OUTCOMES: dict[TypeOutcome, tuple[OutcomeKind, OutcomeReason]] = {
    TypeOutcome.ACCEPT: (OutcomeKind.RESOLVED, OutcomeReason.NONE),
    TypeOutcome.CONVERT: (OutcomeKind.RESOLVED, OutcomeReason.LITERAL_CONVERSION),
    TypeOutcome.REJECT: (OutcomeKind.UNRESOLVED, OutcomeReason.TYPE_MISMATCH),
    TypeOutcome.UNPROVEN: (OutcomeKind.UNPROVEN, OutcomeReason.UNPROVEN_SHAPE),
}


def _mapped[K, V](table: Mapping[K, V], member: K, label: str) -> V:
    try:
        return table[member]
    except KeyError:
        raise ValueError(f"unmapped {label}: {member!r}") from None


def adapt_binding_reason(reason: BindingReason) -> OutcomeReason:
    """Map one internal :class:`BindingReason` to the closed public vocabulary."""
    return _mapped(_BINDING_REASONS, reason, "BindingReason")


def adapt_binding_status_key(
    status: BindingStatus,
    reason: BindingReason = BindingReason.NONE,
) -> tuple[OutcomeKind, OutcomeReason]:
    """Map a binding status and its reason to a lightweight outcome key.

    The key carries the same kind and reason as :func:`adapt_binding_status`
    without constructing the full outcome object.
    """
    kind, default_reason = _mapped(_BINDING_STATUSES, status, "BindingStatus")
    mapped_reason = adapt_binding_reason(reason)
    if status is BindingStatus.STALE:
        mapped_reason = OutcomeReason.STALE_MAPPING
    elif mapped_reason is OutcomeReason.NONE:
        if default_reason is None:
            raise ValueError("BindingStatus.UNRESOLVED requires a concrete BindingReason")
        mapped_reason = default_reason
    return kind, mapped_reason


def adapt_binding_status(
    status: BindingStatus,
    reason: BindingReason = BindingReason.NONE,
) -> ResolutionOutcome:
    """Map a binding status and its reason to a shared outcome.

    ``BindingStatus.UNRESOLVED`` requires a concrete ``BindingReason``; a bare
    unresolved status with ``BindingReason.NONE`` fails loudly. A stale binding
    always reports ``STALE_MAPPING``, while a literal conversion reports
    ``LITERAL_CONVERSION`` on a resolved outcome.
    """
    kind, mapped_reason = adapt_binding_status_key(status, reason)
    return ResolutionOutcome(kind=kind, reason=mapped_reason)


def adapt_mapping_source_kind(kind: MappingSourceKind) -> OutcomeSourceKind:
    """Map one mapping source kind to its public provenance kind."""
    return _mapped(_MAPPING_SOURCE_KINDS, kind, "MappingSourceKind")


def adapt_storage_identity(
    storage: StorageIdentity,
    *,
    library: str | None = None,
    unit: str | None = None,
) -> OutcomeStorage:
    """Snapshot a validation storage identity as public payload."""
    return OutcomeStorage(
        owner=storage.owner or None,
        library=library,
        unit=unit,
        module_path=storage.module_path,
        segments=storage.folded_segments,
        field_offset=storage.field_offset.folded_segments,
    )


def _datatype_text(datatype: ScalarDatatype | str | None) -> str | None:
    if datatype is None:
        return None
    if isinstance(datatype, ScalarDatatype):
        return datatype.value
    return str(datatype)


def _storage_owner(storage: StorageIdentity | None) -> str | None:
    if storage is None:
        return None
    return storage.owner or None


def _mapping_link(storage: MappingStorage) -> OutcomeLink:
    return OutcomeLink(
        target=storage.target_name or None,
        source_path=tuple(segment.spelling for segment in storage.source_segments),
        source_kind=adapt_mapping_source_kind(storage.source_kind),
        owner=storage.declaring_module or None,
        caller=storage.caller_module or None,
        occurrence=storage.occurrence_index,
        selected=storage.selected,
        field_offset=storage.field_offset.folded_segments,
    )


def _source_origin(
    storage: StorageIdentity | None,
    *,
    target: str | None,
    path: tuple[str, ...],
    span: SourceSpan | None,
    library: str | None = None,
    unit: str | None = None,
) -> OutcomeOrigin:
    if storage is None:
        return OutcomeOrigin(library=library, unit=unit, target=target, path=path, span=span)
    origin_path = path or (*storage.module_path, *storage.folded_segments)
    return OutcomeOrigin(
        owner=storage.owner or None,
        library=library,
        unit=unit,
        target=target,
        path=origin_path,
        span=span,
    )


def _origin_tuple(origin: OutcomeOrigin | None) -> tuple[OutcomeOrigin, ...]:
    if origin is None:
        return ()
    return (origin,)


def adapt_effective_binding(
    binding: EffectiveBinding,
    *,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    library: str | None = None,
    unit: str | None = None,
) -> ResolutionOutcome:
    """Map one effective mapping binding with its alias chain and source storage.

    A resolved binding that followed aliases or crossed caller ownership becomes
    ``INHERITED`` with the source origin recorded; compatibility failures keep
    their explicit type-mismatch, literal, or stale-mapping reasons.
    """
    base = adapt_binding_status(binding.status, binding.reason)
    kind = base.kind
    reason = base.reason
    caller_provenance = bool(binding.storage.caller_module) and (
        binding.storage.caller_module != binding.storage.declaring_module
    )
    inherited = kind is OutcomeKind.RESOLVED and (
        bool(binding.alias_chain) or (binding.source_storage is not None and caller_provenance)
    )
    inherited_from: OutcomeOrigin | None = None
    if inherited:
        kind = OutcomeKind.INHERITED
        inherited_from = _source_origin(
            binding.source_storage,
            target=binding.source_name or binding.storage.target_name,
            path=path,
            span=span,
            library=library,
            unit=binding.storage.caller_module or None,
        )
    alias_chain = tuple(_mapping_link(item) for item in binding.alias_chain)
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=binding.storage.target_name or None,
        owner=binding.storage.declaring_module or None,
        unit=unit if unit is not None else (binding.storage.caller_module or None),
        library=library,
        inherited_from=inherited_from,
        path=path or binding.field_offset.folded_segments,
        span=span,
        scope=scope,
        datatype=_datatype_text(
            binding.source_datatype if binding.source_datatype is not None else binding.resolved_source_datatype
        ),
        const=binding.source_const,
        state=binding.source_state,
        writable=binding.writable,
        alias_depth=len(alias_chain) if alias_chain else None,
        detail=binding.detail,
        alias_chain=alias_chain,
        source_storage=(
            adapt_storage_identity(binding.source_storage, library=library, unit=unit)
            if binding.source_storage is not None
            else None
        ),
        provenance=_origin_tuple(inherited_from),
    )


def adapt_resolved_variable_storage(
    resolved: ResolvedVariableStorage,
    *,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    library: str | None = None,
    unit: str | None = None,
) -> ResolutionOutcome:
    """Map one resolved variable storage fact, including its alias chain."""
    base = adapt_binding_status(resolved.status, resolved.reason)
    kind = base.kind
    reason = base.reason
    inherited_from: OutcomeOrigin | None = None
    inherited = kind is OutcomeKind.RESOLVED and bool(resolved.alias_chain)
    if inherited:
        kind = OutcomeKind.INHERITED
        inherited_from = _source_origin(
            resolved.identity,
            target=resolved.source_name,
            path=path,
            span=span,
            library=library,
            unit=unit,
        )
    alias_chain = tuple(_mapping_link(item) for item in resolved.alias_chain)
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=resolved.source_name,
        owner=_storage_owner(resolved.identity),
        unit=unit,
        library=library,
        inherited_from=inherited_from,
        path=path or resolved.field_offset.folded_segments,
        span=span,
        scope=scope,
        datatype=_datatype_text(resolved.datatype),
        const=resolved.const,
        state=resolved.state,
        writable=resolved.writable,
        alias_depth=len(alias_chain) if alias_chain else None,
        alias_chain=alias_chain,
        source_storage=(
            adapt_storage_identity(resolved.identity, library=library, unit=unit)
            if resolved.identity is not None
            else None
        ),
        provenance=_origin_tuple(inherited_from),
    )


def adapt_global_resolution(
    global_resolution: GlobalResolution,
    *,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
    library: str | None = None,
    unit: str | None = None,
) -> ResolutionOutcome:
    """Map one GLOBAL lookup result, preserving its source storage and aliases."""
    base = adapt_binding_status(global_resolution.status, global_resolution.reason)
    kind = base.kind
    reason = base.reason
    source_path = tuple(segment.spelling for segment in global_resolution.source_segments)
    target = source_path[-1] if source_path else None
    inherited_from: OutcomeOrigin | None = None
    inherited = kind is OutcomeKind.RESOLVED and bool(global_resolution.alias_chain)
    if inherited:
        kind = OutcomeKind.INHERITED
        inherited_from = _source_origin(
            global_resolution.source_storage,
            target=target,
            path=path,
            span=span,
            library=library,
            unit=unit,
        )
    alias_chain = tuple(_mapping_link(item) for item in global_resolution.alias_chain)
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=target,
        owner=_storage_owner(global_resolution.source_storage),
        unit=unit,
        library=library,
        inherited_from=inherited_from,
        path=path if path else source_path,
        span=span,
        scope=scope,
        datatype=_datatype_text(global_resolution.source_datatype),
        const=global_resolution.source_const,
        state=global_resolution.source_state,
        writable=global_resolution.writable,
        alias_depth=len(alias_chain) if alias_chain else None,
        detail=global_resolution.detail,
        alias_chain=alias_chain,
        source_storage=(
            adapt_storage_identity(global_resolution.source_storage, library=library, unit=unit)
            if global_resolution.source_storage is not None
            else None
        ),
        provenance=_origin_tuple(inherited_from),
    )


def adapt_field_availability(
    availability: FieldAvailability,
    *,
    reason_text: str | None = None,
    field: str | None = None,
    declaration: GeneratedSequenceDeclaration | None = None,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one generated field availability result to a shared outcome."""
    kind, reason = _mapped(_FIELD_AVAILABILITIES, availability, "FieldAvailability")
    effective_span = span if span is not None else (declaration.declaration_span if declaration is not None else None)
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        target=declaration.name if declaration is not None else None,
        path=path,
        field=field,
        span=effective_span,
        scope=scope,
        datatype=declaration.datatype if declaration is not None else None,
        detail=reason_text,
    )


def adapt_generated_sequence_field(
    declaration: GeneratedSequenceDeclaration,
    field_name: str,
    *,
    path: tuple[str, ...] = (),
    span: SourceSpan | None = None,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map ``declaration.field_status(field_name)`` to a shared outcome."""
    availability, reason_text = declaration.field_status(field_name)
    return adapt_field_availability(
        availability,
        reason_text=reason_text,
        field=field_name,
        declaration=declaration,
        path=path,
        span=span,
        scope=scope,
    )


def adapt_type_outcome(
    outcome: TypeOutcome,
    *,
    path: tuple[str, ...] = (),
    field: str | None = None,
    span: SourceSpan | None = None,
    scope: str | None = None,
) -> ResolutionOutcome:
    """Map one operation type outcome to a shared outcome."""
    kind, reason = _mapped(_TYPE_OUTCOMES, outcome, "TypeOutcome")
    return ResolutionOutcome(
        kind=kind,
        reason=reason,
        path=path,
        field=field,
        span=span,
        scope=scope,
    )
