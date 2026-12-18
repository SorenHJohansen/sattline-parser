"""Policy-free shared resolution outcomes.

This module is a pure layer-2 contract. It imports only the standard library and
the AST ``SourceSpan`` model, never validation, project, or CLI code.

A :class:`ResolutionOutcome` states only language facts: what kind of result a
resolution produced, the closed reason for it, the selected target or owning
unit, explicit candidates for ambiguity, the origin a value was inherited from,
the path or field, and the evidence span or scope. Compatibility results such as
literal conversion, type mismatch, stale mappings, and limits keep their own
reason codes instead of collapsing into a generic unresolved result. Consumers
decide severity, rules, findings, and display policy.

The five kinds are:

* ``RESOLVED``: a value or target was selected and proven. A resolved result may
  carry a non-``NONE`` reason when the success has a specific language meaning,
  such as ``LITERAL_CONVERSION``.
* ``UNRESOLVED``: no target or value was selected. The reason is never
  ``NONE`` and explains the specific failure.
* ``AMBIGUOUS``: several candidates are equally valid. At least two explicit
  :class:`OutcomeCandidate` values are required.
* ``INHERITED``: a selected value came through caller, dependency, or alias
  provenance. ``inherited_from`` records the source origin and the reason is
  ``NONE`` or ``LITERAL_CONVERSION``. Alias chains and source storage remain
  payload on the outcome.
* ``UNPROVEN``: the language facts are insufficient to decide. The reason is
  never ``NONE``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models.ast_model import SourceSpan

__all__ = [
    "OutcomeCandidate",
    "OutcomeKind",
    "OutcomeLink",
    "OutcomeOrigin",
    "OutcomeReason",
    "OutcomeSourceKind",
    "OutcomeStorage",
    "ResolutionOutcome",
]


class OutcomeKind(StrEnum):
    """The closed kind of a shared resolution outcome."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"
    INHERITED = "inherited"
    UNPROVEN = "unproven"


class OutcomeReason(StrEnum):
    """Closed, policy-free reason vocabulary for resolution outcomes.

    The vocabulary covers every internal resolution family: mapping and
    compatibility outcomes, selection and ownership failures, scope and closure
    gaps, shape and field knowledge, cycles, expansion limits, ambiguity,
    journal compatibility and association, and event constraint behavior.
    """

    NONE = "none"

    # Compatibility and mapping outcomes.
    LITERAL_CONVERSION = "literal_conversion"
    LITERAL_INVALID = "literal_invalid"
    LITERAL_TYPE_MISMATCH = "literal_type_mismatch"
    TYPE_MISMATCH = "type_mismatch"
    STALE_MAPPING = "stale_mapping"

    # Selection and ownership outcomes.
    UNKNOWN_TARGET = "unknown_target"
    NO_SELECTED_OWNER = "no_selected_owner"
    DUPLICATE_TARGET = "duplicate_target"
    PRIVATE_DEFINITION = "private_definition"
    PRIVATE_MODULE_TYPE = "private_module_type"
    UNKNOWN_MODULE_TYPE = "unknown_module_type"
    UNKNOWN_RULE = "unknown_rule"

    # Mapping, alias, scope, and closure outcomes.
    FORMALS_UNKNOWN = "formals_unknown"
    TARGET_FIELD_UNKNOWN = "target_field_unknown"
    SOURCE_MISSING = "source_missing"
    SOURCE_UNRESOLVED = "source_unresolved"
    PARAMETER_UNRESOLVED = "parameter_unresolved"
    ALIAS_BROKEN = "alias_broken"
    ALIAS_CYCLE = "alias_cycle"
    GLOBAL_CYCLE = "global_cycle"
    GLOBAL_NO_CAPABILITY = "global_no_capability"
    GLOBAL_TOP = "global_top"
    SCOPE_MISSING = "scope_missing"
    BOUNDARY_BLOCKED = "boundary_blocked"
    MAPPING_INACTIVE = "mapping_inactive"
    CLOSURE_GAP = "closure_gap"

    # Shape and field outcomes.
    UNKNOWN_FIELD = "unknown_field"
    FIELD_UNPROVEN = "field_unproven"
    FIELD_UNAVAILABLE = "field_unavailable"
    UNKNOWN_DATATYPE = "unknown_datatype"
    UNPROVEN_SHAPE = "unproven_shape"
    UNMODELED_RECORD = "unmodeled_record"

    # Cycle and limit outcomes.
    MODULE_TYPE_CYCLE = "module_type_cycle"
    RECORD_CYCLE = "record_cycle"
    BUDGET_LIMIT = "budget_limit"

    # Ambiguity.
    AMBIGUOUS_CANDIDATES = "ambiguous_candidates"

    # Journal compatibility, association, and layout outcomes.
    LAYOUT_MISMATCH = "layout_mismatch"
    LAYOUT_COUNT_MISMATCH = "layout_count_mismatch"
    LAYOUT_TYPE_MISMATCH = "layout_type_mismatch"
    LAYOUT_UNRESOLVED = "layout_unresolved"
    JOURNAL_DIFFERENT = "journal_different"
    JOURNAL_UNRESOLVED = "journal_unresolved"
    JOURNAL_TAG_INDEX_INITIAL_NEGATIVE_ONE = "journal_tag_index_initial_negative_one"
    JOURNAL_TAG_INDEX_ZERO = "journal_tag_index_zero"
    JOURNAL_TAG_INDEX_POSITIVE = "journal_tag_index_positive"
    JOURNAL_TAG_INDEX_BELOW_NEGATIVE_ONE = "journal_tag_index_below_negative_one"
    JOURNAL_TAG_INDEX_UNKNOWN = "journal_tag_index_unknown"
    JOURNAL_DICTIONARY_TAG_SUPPORTED = "journal_dictionary_tag_supported"
    JOURNAL_DICTIONARY_TAG_NON_STRING_DESTINATION = "journal_dictionary_tag_non_string_destination"
    JOURNAL_DICTIONARY_TAG_WRITE_REJECTED = "journal_dictionary_tag_write_rejected"
    JOURNAL_DICTIONARY_TAG_UNKNOWN_DESTINATION = "journal_dictionary_tag_unknown_destination"

    # Event constraint, failure, and missing-event behavior outcomes.
    EVENT_VALUE_CLAMPED = "event_value_clamped"
    EVENT_VALUE_COERCED = "event_value_coerced"
    EVENT_VALUE_INVALID = "event_value_invalid"
    EVENT_VALUE_UNKNOWN = "event_value_unknown"
    EVENT_INVALID_CONDITION_NAME = "event_invalid_condition_name"
    EVENT_CONDITION_NAME_TOO_LONG = "event_condition_name_too_long"
    EVENT_INVALID_TIME_FILTER = "event_invalid_time_filter"
    EVENT_INVALID_EVENT_TYPE = "event_invalid_event_type"
    EVENT_INVALID_TRIGGER_ACTION = "event_invalid_trigger_action"
    EVENT_DYNAMIC_EVENT_TYPE_NOT_ALLOWED = "event_dynamic_event_type_not_allowed"
    EVENT_DUPLICATE_REGISTERED_NAME = "event_duplicate_registered_name"
    EVENT_MISSING_CREATE = "event_missing_create"
    EVENT_MISSING_NO_ERROR = "event_missing_no_error"
    EVENT_MISSING_UNKNOWN = "event_missing_unknown"


class OutcomeSourceKind(StrEnum):
    """The source form of one mapping link in an alias chain."""

    VARIABLE = "variable"
    LITERAL = "literal"
    GLOBAL = "global"


@dataclass(frozen=True, slots=True)
class OutcomeOrigin:
    """One provenance origin for an inherited value or candidate."""

    owner: str | None = None
    library: str | None = None
    unit: str | None = None
    target: str | None = None
    path: tuple[str, ...] = ()
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class OutcomeStorage:
    """A public snapshot of one storage identity."""

    owner: str | None = None
    library: str | None = None
    unit: str | None = None
    module_path: tuple[str, ...] = ()
    segments: tuple[str, ...] = ()
    field_offset: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OutcomeCandidate:
    """One explicit candidate in an ambiguous resolution."""

    target: str
    owner: str | None = None
    library: str | None = None
    unit: str | None = None
    definition_key: str | None = None
    path: tuple[str, ...] = ()
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class OutcomeLink:
    """One alias or mapping hop preserved as provenance payload."""

    target: str | None = None
    source_path: tuple[str, ...] = ()
    source_kind: OutcomeSourceKind | None = None
    owner: str | None = None
    caller: str | None = None
    library: str | None = None
    unit: str | None = None
    occurrence: int | None = None
    selected: bool | None = None
    field_offset: tuple[str, ...] = ()
    span: SourceSpan | None = None
    storage: OutcomeStorage | None = None


@dataclass(frozen=True, slots=True)
class ResolutionOutcome:
    """Immutable, policy-free result of one language resolution.

    Construction validates the kind and payload combinations: only
    ``AMBIGUOUS`` carries explicit candidates (at least two), only
    ``INHERITED`` carries ``inherited_from``, and unresolved, ambiguous, and
    unproven outcomes require a concrete reason. There are no severity, rule,
    finding, or verdict fields.
    """

    kind: OutcomeKind
    reason: OutcomeReason = OutcomeReason.NONE
    target: str | None = None
    owner: str | None = None
    unit: str | None = None
    library: str | None = None
    candidates: tuple[OutcomeCandidate, ...] = ()
    inherited_from: OutcomeOrigin | None = None
    path: tuple[str, ...] = ()
    field: str | None = None
    span: SourceSpan | None = None
    scope: str | None = None
    datatype: str | None = None
    const: bool | None = None
    state: bool | None = None
    writable: bool | None = None
    alias_depth: int | None = None
    detail: str | None = None
    alias_chain: tuple[OutcomeLink, ...] = ()
    source_storage: OutcomeStorage | None = None
    provenance: tuple[OutcomeOrigin, ...] = ()

    def __post_init__(self) -> None:
        _validate_closed_values(self.kind, self.reason)
        if self.kind is OutcomeKind.AMBIGUOUS:
            if len(self.candidates) < 2:
                raise ValueError("ambiguous outcome requires at least two explicit candidates")
            if self.inherited_from is not None:
                raise ValueError("ambiguous outcome cannot carry inherited_from")
        else:
            if self.candidates:
                raise ValueError("explicit candidates are only valid for ambiguous outcomes")
            if self.kind is OutcomeKind.INHERITED:
                if self.inherited_from is None:
                    raise ValueError("inherited outcome requires inherited_from")
                if self.reason not in {OutcomeReason.NONE, OutcomeReason.LITERAL_CONVERSION}:
                    raise ValueError("inherited outcome reason must be NONE or LITERAL_CONVERSION")
            elif self.inherited_from is not None:
                raise ValueError("inherited_from is only valid for inherited outcomes")
        if (
            self.kind in {OutcomeKind.UNRESOLVED, OutcomeKind.AMBIGUOUS, OutcomeKind.UNPROVEN}
            and self.reason is OutcomeReason.NONE
        ):
            raise ValueError(f"{self.kind.value} outcome requires a non-NONE reason")


def _validate_closed_values(kind: object, reason: object) -> None:
    if not isinstance(kind, OutcomeKind):
        raise TypeError(f"kind must be OutcomeKind, got {type(kind).__name__}")
    if not isinstance(reason, OutcomeReason):
        raise TypeError(f"reason must be OutcomeReason, got {type(reason).__name__}")
