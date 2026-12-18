"""Tests for the validation-side outcome adapters."""

from __future__ import annotations

import pytest

from sattline_parser.models.ast_model import ScalarDatatype, SourceSpan, Variable
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeReason,
    OutcomeSourceKind,
    ResolutionOutcome,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    EffectiveBinding,
    FieldPath,
    GlobalResolution,
    MappingSourceKind,
    MappingStorage,
    ResolvedVariableStorage,
    StorageIdentity,
)
from sattline_parser.validation.outcome_adapters import (
    adapt_binding_reason,
    adapt_binding_status,
    adapt_effective_binding,
    adapt_field_availability,
    adapt_generated_sequence_field,
    adapt_global_resolution,
    adapt_mapping_source_kind,
    adapt_resolved_variable_storage,
    adapt_storage_identity,
    adapt_type_outcome,
)
from sattline_parser.validation.sequence_declarations import (
    FieldAvailability,
    GeneratedSequenceDeclaration,
    SequenceKind,
)
from sattline_parser.validation.type_rules import TypeOutcome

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


def _mapping_storage(
    *,
    declaring_module: str = "LibA.Main",
    caller_module: str = "LibA.Main",
    source_kind: MappingSourceKind = MappingSourceKind.VARIABLE,
) -> MappingStorage:
    return MappingStorage(
        target=None,
        target_name="Formal",
        occurrence_index=2,
        source_kind=source_kind,
        source_segments=(IdentifierSegment("Actual"),),
        source_literal=None,
        declaring_module=declaring_module,
        caller_module=caller_module,
        field_offset=FieldPath(("field",)),
        selected=True,
    )


def _effective_binding(
    *,
    status: BindingStatus = BindingStatus.RESOLVED,
    reason: BindingReason = BindingReason.NONE,
    alias_chain: tuple[MappingStorage, ...] = (),
    source_storage: StorageIdentity | None = None,
    caller_module: str = "LibA.Main",
    declaring_module: str = "LibA.Main",
    source_datatype: ScalarDatatype | str | None = "integer",
    resolved_source_datatype: ScalarDatatype | str | None = None,
    source_name: str | None = "Actual",
    detail: str | None = None,
) -> EffectiveBinding:
    storage = _mapping_storage(declaring_module=declaring_module, caller_module=caller_module)
    return EffectiveBinding(
        storage=storage,
        status=status,
        reason=reason,
        formal=None,
        formal_datatype="integer",
        source_storage=source_storage,
        source_datatype=source_datatype,
        resolved_source_datatype=resolved_source_datatype,
        source_const=True,
        source_state=False,
        writable=False,
        alias_chain=alias_chain,
        field_offset=FieldPath(("field",)),
        source_name=source_name,
        literal_value=None,
        converted=status is BindingStatus.LITERAL_CONVERSION,
        detail=detail,
    )


def _resolved_variable(
    *,
    status: BindingStatus = BindingStatus.RESOLVED,
    reason: BindingReason = BindingReason.NONE,
    identity: StorageIdentity | None = None,
    alias_chain: tuple[MappingStorage, ...] = (),
    source_datatype: ScalarDatatype | str | None = "integer",
    source_name: str | None = "Actual",
) -> ResolvedVariableStorage:
    return ResolvedVariableStorage(
        status=status,
        reason=reason,
        identity=identity,
        datatype=source_datatype,
        const=True,
        state=False,
        writable=False,
        alias_chain=alias_chain,
        field_offset=FieldPath(("field",)),
        source_name=source_name,
        literal_value=None,
    )


def _global_resolution(
    *,
    status: BindingStatus = BindingStatus.RESOLVED,
    reason: BindingReason = BindingReason.NONE,
    source_segments: tuple[IdentifierSegment, ...] = (IdentifierSegment("GlobalRoot"), IdentifierSegment("Field")),
    source_storage: StorageIdentity | None = None,
    source_datatype: ScalarDatatype | str | None = "integer",
    alias_chain: tuple[MappingStorage, ...] = (),
    detail: str | None = None,
) -> GlobalResolution:
    return GlobalResolution(
        status=status,
        reason=reason,
        source_segments=source_segments,
        source_storage=source_storage,
        source_datatype=source_datatype,
        source_const=True,
        source_state=False,
        writable=False,
        field_offset=FieldPath(("Field",)),
        root_variable=None,
        root_datatype=None,
        alias_chain=alias_chain,
        detail=detail,
    )


def _declaration(
    *,
    datatype: str = "SeqListAttributes",
    seqcontrol: bool = False,
    declaration_span: SourceSpan | None = None,
) -> GeneratedSequenceDeclaration:
    variable = Variable(name="Seq", datatype=datatype, declaration_span=declaration_span)
    return GeneratedSequenceDeclaration(
        name="Seq",
        kind=SequenceKind.SEQUENCE,
        variable=variable,
        datatype=datatype,
        seqcontrol=seqcontrol,
        seqtimer=False,
        declaration_span=declaration_span,
    )


_BINDING_REASON_EXPECTED: tuple[tuple[BindingReason, OutcomeReason], ...] = (
    (BindingReason.NONE, OutcomeReason.NONE),
    (BindingReason.UNKNOWN_TARGET, OutcomeReason.UNKNOWN_TARGET),
    (BindingReason.DUPLICATE_TARGET, OutcomeReason.DUPLICATE_TARGET),
    (BindingReason.FORMALS_UNKNOWN, OutcomeReason.FORMALS_UNKNOWN),
    (BindingReason.TARGET_FIELD_UNKNOWN, OutcomeReason.TARGET_FIELD_UNKNOWN),
    (BindingReason.SOURCE_MISSING, OutcomeReason.SOURCE_MISSING),
    (BindingReason.SOURCE_UNRESOLVED, OutcomeReason.SOURCE_UNRESOLVED),
    (BindingReason.FIELD_UNKNOWN, OutcomeReason.UNKNOWN_FIELD),
    (BindingReason.FIELD_UNRESOLVED, OutcomeReason.FIELD_UNPROVEN),
    (BindingReason.LITERAL_INVALID, OutcomeReason.LITERAL_INVALID),
    (BindingReason.LITERAL_TYPE_MISMATCH, OutcomeReason.LITERAL_TYPE_MISMATCH),
    (BindingReason.TYPE_MISMATCH, OutcomeReason.TYPE_MISMATCH),
    (BindingReason.UNKNOWN_DATATYPE, OutcomeReason.UNKNOWN_DATATYPE),
    (BindingReason.ALIAS_CYCLE, OutcomeReason.ALIAS_CYCLE),
    (BindingReason.GLOBAL_CYCLE, OutcomeReason.GLOBAL_CYCLE),
    (BindingReason.GLOBAL_NO_CAPABILITY, OutcomeReason.GLOBAL_NO_CAPABILITY),
    (BindingReason.GLOBAL_TOP, OutcomeReason.GLOBAL_TOP),
)


@pytest.mark.parametrize(("reason", "expected"), _BINDING_REASON_EXPECTED)
def test_every_binding_reason_maps_explicitly(reason: BindingReason, expected: OutcomeReason) -> None:
    assert adapt_binding_reason(reason) is expected


def test_binding_reason_table_covers_every_member() -> None:
    assert {reason for reason, _ in _BINDING_REASON_EXPECTED} == set(BindingReason)


_BINDING_STATUS_CASES: tuple[tuple[BindingStatus, BindingReason, OutcomeKind, OutcomeReason], ...] = (
    (BindingStatus.RESOLVED, BindingReason.NONE, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (
        BindingStatus.LITERAL_CONVERSION,
        BindingReason.NONE,
        OutcomeKind.RESOLVED,
        OutcomeReason.LITERAL_CONVERSION,
    ),
    (BindingStatus.TYPE_MISMATCH, BindingReason.TYPE_MISMATCH, OutcomeKind.UNRESOLVED, OutcomeReason.TYPE_MISMATCH),
    (
        BindingStatus.UNRESOLVED,
        BindingReason.SOURCE_UNRESOLVED,
        OutcomeKind.UNRESOLVED,
        OutcomeReason.SOURCE_UNRESOLVED,
    ),
    (
        BindingStatus.UNPROVEN,
        BindingReason.TARGET_FIELD_UNKNOWN,
        OutcomeKind.UNPROVEN,
        OutcomeReason.TARGET_FIELD_UNKNOWN,
    ),
    (BindingStatus.STALE, BindingReason.DUPLICATE_TARGET, OutcomeKind.UNRESOLVED, OutcomeReason.STALE_MAPPING),
)


@pytest.mark.parametrize(("status", "reason", "kind", "expected_reason"), _BINDING_STATUS_CASES)
def test_every_binding_status_maps_to_valid_outcome(
    status: BindingStatus,
    reason: BindingReason,
    kind: OutcomeKind,
    expected_reason: OutcomeReason,
) -> None:
    outcome = adapt_binding_status(status, reason)
    assert isinstance(outcome, ResolutionOutcome)
    assert outcome.kind is kind
    assert outcome.reason is expected_reason


def test_binding_status_table_covers_every_member() -> None:
    assert {status for status, _, _, _ in _BINDING_STATUS_CASES} == set(BindingStatus)


@pytest.mark.parametrize(
    ("status", "reason", "expected_kind", "expected_reason"),
    [
        (BindingStatus.TYPE_MISMATCH, BindingReason.NONE, OutcomeKind.UNRESOLVED, OutcomeReason.TYPE_MISMATCH),
        (BindingStatus.UNPROVEN, BindingReason.NONE, OutcomeKind.UNPROVEN, OutcomeReason.UNPROVEN_SHAPE),
        (BindingStatus.STALE, BindingReason.UNKNOWN_TARGET, OutcomeKind.UNRESOLVED, OutcomeReason.STALE_MAPPING),
    ],
)
def test_binding_status_defaults_and_stale_override(
    status: BindingStatus,
    reason: BindingReason,
    expected_kind: OutcomeKind,
    expected_reason: OutcomeReason,
) -> None:
    outcome = adapt_binding_status(status, reason)
    assert outcome.kind is expected_kind
    assert outcome.reason is expected_reason


def test_unresolved_binding_status_requires_concrete_reason() -> None:
    with pytest.raises(ValueError, match="requires a concrete BindingReason"):
        adapt_binding_status(BindingStatus.UNRESOLVED)


_MAPPING_SOURCE_CASES: tuple[tuple[MappingSourceKind, OutcomeSourceKind], ...] = (
    (MappingSourceKind.VARIABLE, OutcomeSourceKind.VARIABLE),
    (MappingSourceKind.LITERAL, OutcomeSourceKind.LITERAL),
    (MappingSourceKind.GLOBAL, OutcomeSourceKind.GLOBAL),
)


@pytest.mark.parametrize(("kind", "expected"), _MAPPING_SOURCE_CASES)
def test_every_mapping_source_kind_maps_explicitly(kind: MappingSourceKind, expected: OutcomeSourceKind) -> None:
    assert adapt_mapping_source_kind(kind) is expected


def test_mapping_source_kind_table_covers_every_member() -> None:
    assert {kind for kind, _ in _MAPPING_SOURCE_CASES} == set(MappingSourceKind)


_FIELD_AVAILABILITY_CASES: tuple[tuple[FieldAvailability, OutcomeKind, OutcomeReason], ...] = (
    (FieldAvailability.AVAILABLE, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (FieldAvailability.UNAVAILABLE, OutcomeKind.UNRESOLVED, OutcomeReason.FIELD_UNAVAILABLE),
    (FieldAvailability.UNPROVEN, OutcomeKind.UNPROVEN, OutcomeReason.FIELD_UNPROVEN),
)


@pytest.mark.parametrize(("availability", "kind", "reason"), _FIELD_AVAILABILITY_CASES)
def test_every_field_availability_maps_to_valid_outcome(
    availability: FieldAvailability,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    declaration = _declaration(declaration_span=_span())
    outcome = adapt_field_availability(
        availability,
        reason_text="detail",
        field="Hold",
        declaration=declaration,
        path=("Main", "Seq"),
        span=_span(),
        scope="module",
    )
    assert outcome.kind is kind
    assert outcome.reason is reason
    assert outcome.target == "Seq"
    assert outcome.field == "Hold"
    assert outcome.datatype == "SeqListAttributes"
    assert outcome.span == _span()
    assert outcome.detail == "detail"
    assert outcome.path == ("Main", "Seq")
    assert outcome.scope == "module"


def test_field_availability_table_covers_every_member() -> None:
    assert {availability for availability, _, _ in _FIELD_AVAILABILITY_CASES} == set(FieldAvailability)


def test_field_availability_without_declaration_and_with_declaration_span() -> None:
    bare = adapt_field_availability(FieldAvailability.AVAILABLE)
    assert bare.target is None
    assert bare.datatype is None
    assert bare.span is None
    declaration = _declaration(declaration_span=_span())
    with_span = adapt_field_availability(FieldAvailability.AVAILABLE, declaration=declaration)
    assert with_span.span == _span()
    no_span = adapt_field_availability(FieldAvailability.AVAILABLE, declaration=_declaration())
    assert no_span.span is None


@pytest.mark.parametrize(
    ("field_name", "seqcontrol", "datatype", "expected_kind", "expected_reason"),
    [
        ("Hold", False, "SeqListAttributes", OutcomeKind.UNRESOLVED, OutcomeReason.FIELD_UNAVAILABLE),
        ("Hold", True, "SeqListAttributes", OutcomeKind.RESOLVED, OutcomeReason.NONE),
        ("Any", False, "UnmodeledRecord", OutcomeKind.UNPROVEN, OutcomeReason.FIELD_UNPROVEN),
    ],
)
def test_generated_sequence_field_adapter(
    field_name: str,
    seqcontrol: bool,
    datatype: str,
    expected_kind: OutcomeKind,
    expected_reason: OutcomeReason,
) -> None:
    declaration = _declaration(datatype=datatype, seqcontrol=seqcontrol, declaration_span=_span())
    outcome = adapt_generated_sequence_field(declaration, field_name, path=("Main",), scope="sequence")
    assert outcome.kind is expected_kind
    assert outcome.reason is expected_reason
    assert outcome.field == field_name
    assert outcome.target == "Seq"
    assert outcome.span == _span()
    assert outcome.path == ("Main",)
    assert outcome.scope == "sequence"


_TYPE_OUTCOME_CASES: tuple[tuple[TypeOutcome, OutcomeKind, OutcomeReason], ...] = (
    (TypeOutcome.ACCEPT, OutcomeKind.RESOLVED, OutcomeReason.NONE),
    (TypeOutcome.CONVERT, OutcomeKind.RESOLVED, OutcomeReason.LITERAL_CONVERSION),
    (TypeOutcome.REJECT, OutcomeKind.UNRESOLVED, OutcomeReason.TYPE_MISMATCH),
    (TypeOutcome.UNPROVEN, OutcomeKind.UNPROVEN, OutcomeReason.UNPROVEN_SHAPE),
)


@pytest.mark.parametrize(("outcome", "kind", "reason"), _TYPE_OUTCOME_CASES)
def test_every_type_outcome_maps_to_valid_outcome(
    outcome: TypeOutcome,
    kind: OutcomeKind,
    reason: OutcomeReason,
) -> None:
    adapted = adapt_type_outcome(outcome, path=("Main",), field="Value", span=_span(), scope="call")
    assert adapted.kind is kind
    assert adapted.reason is reason
    assert adapted.path == ("Main",)
    assert adapted.field == "Value"
    assert adapted.span == _span()
    assert adapted.scope == "call"


def test_type_outcome_table_covers_every_member() -> None:
    assert {outcome for outcome, _, _ in _TYPE_OUTCOME_CASES} == set(TypeOutcome)


def test_storage_identity_snapshot_preserves_fields() -> None:
    snapshot = adapt_storage_identity(_identity(), library="LibA", unit="Main")
    assert snapshot.owner == "LibA.Main"
    assert snapshot.library == "LibA"
    assert snapshot.unit == "Main"
    assert snapshot.module_path == ("Main",)
    assert snapshot.segments == ("value", "field")
    assert snapshot.field_offset == ("field",)
    empty_owner = adapt_storage_identity(_identity(owner=""))
    assert empty_owner.owner is None


def test_effective_binding_resolved_local_is_not_inherited() -> None:
    binding = _effective_binding(
        source_storage=_identity(),
        source_datatype=ScalarDatatype.INTEGER,
        detail="bound",
    )
    outcome = adapt_effective_binding(binding, path=("Main",), span=_span(), scope="mapping", library="LibA")
    assert outcome.kind is OutcomeKind.RESOLVED
    assert outcome.reason is OutcomeReason.NONE
    assert outcome.target == "Formal"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "LibA.Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main",)
    assert outcome.span == _span()
    assert outcome.scope == "mapping"
    assert outcome.datatype == "integer"
    assert outcome.const is True
    assert outcome.state is False
    assert outcome.writable is False
    assert outcome.alias_depth is None
    assert outcome.detail == "bound"
    assert outcome.source_storage is not None
    assert outcome.source_storage.owner == "LibA.Main"
    assert outcome.alias_chain == ()
    assert outcome.provenance == ()


def test_effective_binding_alias_chain_marks_inherited_with_origin() -> None:
    alias = _mapping_storage(declaring_module="LibA.Main", caller_module="LibA.Caller")
    binding = _effective_binding(
        alias_chain=(alias,),
        source_storage=_identity(),
        resolved_source_datatype="integer",
        source_datatype=None,
        source_name=None,
    )
    outcome = adapt_effective_binding(binding, path=(), span=_span(), library="LibA", unit="CallerExplicit")
    assert outcome.kind is OutcomeKind.INHERITED
    assert outcome.reason is OutcomeReason.NONE
    assert outcome.unit == "CallerExplicit"
    assert outcome.alias_depth == 1
    assert outcome.alias_chain[0].target == "Formal"
    assert outcome.alias_chain[0].source_path == ("Actual",)
    assert outcome.alias_chain[0].source_kind is OutcomeSourceKind.VARIABLE
    assert outcome.alias_chain[0].owner == "LibA.Main"
    assert outcome.alias_chain[0].caller == "LibA.Caller"
    assert outcome.alias_chain[0].occurrence == 2
    assert outcome.alias_chain[0].selected is True
    assert outcome.alias_chain[0].field_offset == ("field",)
    assert outcome.inherited_from is not None
    assert outcome.inherited_from.owner == "LibA.Main"
    assert outcome.inherited_from.unit == "LibA.Main"
    assert outcome.inherited_from.target == "Formal"
    assert outcome.inherited_from.path == ("Main", "value", "field")
    assert outcome.provenance == (outcome.inherited_from,)
    assert outcome.datatype == "integer"


def test_effective_binding_caller_provenance_marks_inherited() -> None:
    binding = _effective_binding(
        source_storage=_identity(),
        caller_module="LibA.Caller",
        declaring_module="LibA.Main",
        source_name="ActualValue",
    )
    outcome = adapt_effective_binding(binding, path=("Caller",), span=None, scope=None, library=None)
    assert outcome.kind is OutcomeKind.INHERITED
    assert outcome.unit == "LibA.Caller"
    assert outcome.inherited_from is not None
    assert outcome.inherited_from.owner == "LibA.Main"
    assert outcome.inherited_from.unit == "LibA.Caller"
    assert outcome.inherited_from.target == "ActualValue"
    assert outcome.inherited_from.path == ("Caller",)


def test_effective_binding_alias_literal_without_source_storage_is_inherited() -> None:
    alias = _mapping_storage(source_kind=MappingSourceKind.LITERAL)
    binding = _effective_binding(
        alias_chain=(alias,),
        source_storage=None,
        source_datatype=None,
        resolved_source_datatype=None,
    )
    outcome = adapt_effective_binding(binding, path=("Caller",), span=_span(), library="LibA")
    assert outcome.kind is OutcomeKind.INHERITED
    assert outcome.inherited_from is not None
    assert outcome.inherited_from.owner is None
    assert outcome.inherited_from.target == "Actual"
    assert outcome.inherited_from.path == ("Caller",)
    assert outcome.source_storage is None
    assert outcome.datatype is None
    assert outcome.owner == "LibA.Main"


@pytest.mark.parametrize(
    ("status", "reason", "expected_kind", "expected_reason"),
    [
        (BindingStatus.LITERAL_CONVERSION, BindingReason.NONE, OutcomeKind.RESOLVED, OutcomeReason.LITERAL_CONVERSION),
        (
            BindingStatus.TYPE_MISMATCH,
            BindingReason.LITERAL_TYPE_MISMATCH,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LITERAL_TYPE_MISMATCH,
        ),
        (
            BindingStatus.TYPE_MISMATCH,
            BindingReason.LITERAL_INVALID,
            OutcomeKind.UNRESOLVED,
            OutcomeReason.LITERAL_INVALID,
        ),
        (BindingStatus.STALE, BindingReason.DUPLICATE_TARGET, OutcomeKind.UNRESOLVED, OutcomeReason.STALE_MAPPING),
        (BindingStatus.UNPROVEN, BindingReason.FORMALS_UNKNOWN, OutcomeKind.UNPROVEN, OutcomeReason.FORMALS_UNKNOWN),
    ],
)
def test_effective_binding_compatibility_reasons_are_explicit(
    status: BindingStatus,
    reason: BindingReason,
    expected_kind: OutcomeKind,
    expected_reason: OutcomeReason,
) -> None:
    outcome = adapt_effective_binding(_effective_binding(status=status, reason=reason))
    assert outcome.kind is expected_kind
    assert outcome.reason is expected_reason


def test_resolved_variable_storage_local_and_inherited() -> None:
    local = adapt_resolved_variable_storage(_resolved_variable(), path=("Main",))
    assert local.kind is OutcomeKind.RESOLVED
    assert local.target == "Actual"
    assert local.owner is None
    assert local.source_storage is None
    assert local.alias_depth is None
    assert local.path == ("Main",)

    alias = _mapping_storage()
    inherited = adapt_resolved_variable_storage(
        _resolved_variable(identity=_identity(), alias_chain=(alias,), source_datatype=None),
        path=(),
        span=_span(),
        scope="frame",
        library="LibA",
        unit="Main",
    )
    assert inherited.kind is OutcomeKind.INHERITED
    assert inherited.owner == "LibA.Main"
    assert inherited.alias_depth == 1
    assert inherited.source_storage is not None
    assert inherited.source_storage.owner == "LibA.Main"
    assert inherited.inherited_from is not None
    assert inherited.inherited_from.owner == "LibA.Main"
    assert inherited.inherited_from.path == ("Main", "value", "field")
    assert inherited.inherited_from.unit == "Main"
    assert inherited.provenance == (inherited.inherited_from,)
    assert inherited.datatype is None
    assert inherited.path == ("field",)
    assert inherited.scope == "frame"
    assert inherited.span == _span()


def test_resolved_variable_storage_unresolved_alias_literal() -> None:
    alias = _mapping_storage(source_kind=MappingSourceKind.LITERAL)
    outcome = adapt_resolved_variable_storage(
        _resolved_variable(status=BindingStatus.UNRESOLVED, reason=BindingReason.SOURCE_MISSING, alias_chain=(alias,)),
        path=("Main",),
    )
    assert outcome.kind is OutcomeKind.UNRESOLVED
    assert outcome.reason is OutcomeReason.SOURCE_MISSING
    assert outcome.inherited_from is None
    assert outcome.alias_depth == 1
    assert outcome.source_storage is None


def test_global_resolution_resolved_and_inherited_edges() -> None:
    resolved = adapt_global_resolution(
        _global_resolution(source_storage=_identity(), detail="loaded"),
        path=(),
        span=_span(),
        scope="module",
        library="LibA",
        unit="Main",
    )
    assert resolved.kind is OutcomeKind.RESOLVED
    assert resolved.target == "Field"
    assert resolved.owner == "LibA.Main"
    assert resolved.path == ("GlobalRoot", "Field")
    assert resolved.datatype == "integer"
    assert resolved.detail == "loaded"
    assert resolved.source_storage is not None
    assert resolved.provenance == ()

    alias = _mapping_storage()
    inherited = adapt_global_resolution(
        _global_resolution(
            source_storage=None,
            source_segments=(),
            source_datatype=None,
            alias_chain=(alias,),
        ),
        path=("Provided",),
        span=_span(),
        scope=None,
        library="LibA",
        unit="Main",
    )
    assert inherited.kind is OutcomeKind.INHERITED
    assert inherited.target is None
    assert inherited.owner is None
    assert inherited.path == ("Provided",)
    assert inherited.inherited_from is not None
    assert inherited.inherited_from.owner is None
    assert inherited.inherited_from.target is None
    assert inherited.inherited_from.path == ("Provided",)
    assert inherited.alias_depth == 1


def test_global_resolution_unresolved_reason() -> None:
    unresolved = adapt_global_resolution(
        _global_resolution(status=BindingStatus.UNRESOLVED, reason=BindingReason.GLOBAL_TOP, source_storage=None),
        path=("Main",),
    )
    assert unresolved.kind is OutcomeKind.UNRESOLVED
    assert unresolved.reason is OutcomeReason.GLOBAL_TOP
    assert unresolved.target == "Field"
    assert unresolved.source_storage is None
    assert unresolved.datatype == "integer"


def test_unmapped_binding_reason_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped BindingReason"):
        adapt_binding_reason(invalid_value("bogus-reason"))


def test_unmapped_binding_status_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped BindingStatus"):
        adapt_binding_status(invalid_value("bogus-status"))


def test_unmapped_mapping_source_kind_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped MappingSourceKind"):
        adapt_mapping_source_kind(invalid_value("bogus-source"))


def test_unmapped_field_availability_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped FieldAvailability"):
        adapt_field_availability(invalid_value("bogus-availability"))


def test_unmapped_type_outcome_fails_loudly() -> None:
    with pytest.raises(ValueError, match="unmapped TypeOutcome"):
        adapt_type_outcome(invalid_value("bogus-type-outcome"))
