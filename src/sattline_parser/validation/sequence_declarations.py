"""Generated SFC sequence declarations for one module code block.

SFC elements create ordinary typed record variables in their owning module.
This module turns one :class:`ModuleCode` into immutable
:class:`GeneratedSequenceDeclaration` facts, one per named sequence, init step,
step, and transition. Wrapper names (``SUBSEQUENCE``, ``SUBSEQSTEP``,
``SUBSEQTRANSITION``) are traversed so nested elements are reached, but they do
not create declarations: only the named sequence, step, init step, and
transition forms have confirmed runtime status tables, and a wrapper name may
reuse the name of an element inside its own body.

Datatypes come from the builtin record catalogue. A step or init step uses the
``Timer*`` table when its enclosing sequence enables ``SeqTimer``. Names are
kept exactly as written and matched through :func:`fold_identifier`. Source
order is preserved, with the sequence declaration before its body elements. A
duplicate folded name keeps its first declaration; the scope builder decides
how to report the duplicate.

Field availability is driven by the record table plus the confirmed capability
rules. A capability-gated field whose capability is not enabled is
``UNAVAILABLE`` and carries the needed capability name (``SeqControl`` or
``SeqTimer``) so ``SL-V051`` can be reported. A field that is absent from a
modelled record table is ``UNAVAILABLE`` with no reason, matching strict
record-shape rules. A datatype whose record shape is not modelled, or a
combination the tables and rules do not confirm, is ``UNPROVEN`` with a reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS, BuiltinFieldSpec
from sattline_parser.models.ast_model import (
    ModuleCode,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SourceSpan,
    Variable,
)
from sattline_parser.names import fold_identifier

__all__ = [
    "FieldAvailability",
    "GeneratedSequenceDeclaration",
    "SequenceKind",
    "available_fields",
    "collect_sequence_declarations",
    "field_status",
]

_SEQCONTROL_CAPABILITY = "SeqControl"
_SEQTIMER_CAPABILITY = "SeqTimer"

_STEP_STATUS = "StepStatus"
_INIT_STEP_STATUS = "InitStepStatus"
_TIMER_STEP_STATUS = "TimerStepStatus"
_TIMER_INIT_STEP_STATUS = "TimerInitStepStatus"
_TRANSITION_STATUS = "TransitionStatus"
_SEQUENCE_STATUS = "SeqListAttributes"

_T_FIELD = fold_identifier("T")
_STEP_UNCONDITIONAL_FIELDS = frozenset(fold_identifier(name) for name in ("X", "Transit", "Disable"))
_SEQUENCE_CONTROL_FIELDS = frozenset(fold_identifier(name) for name in ("Hold", "Reset", "Disable", "Reseted", "Check"))
_SEQUENCE_TIMER_FIELDS = frozenset(fold_identifier(name) for name in ("TimedOut", "MaxTime"))


class SequenceKind(StrEnum):
    """The kind of SFC element a generated declaration belongs to."""

    STEP = "step"
    INIT_STEP = "init_step"
    TRANSITION = "transition"
    SEQUENCE = "sequence"


class FieldAvailability(StrEnum):
    """Whether a runtime field of a generated declaration is available."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNPROVEN = "unproven"


@dataclass(frozen=True, slots=True)
class GeneratedSequenceDeclaration:
    """One ordinary typed variable generated from a named SFC element."""

    name: str
    kind: SequenceKind
    variable: Variable
    datatype: str
    seqcontrol: bool
    seqtimer: bool
    declaration_span: SourceSpan | None

    def field_status(self, field_name: str) -> tuple[FieldAvailability, str | None]:
        """Status of *field_name* on this generated declaration."""
        return field_status(self, field_name)


def collect_sequence_declarations(
    modulecode: ModuleCode | None,
) -> tuple[GeneratedSequenceDeclaration, ...]:
    """Return generated sequence declarations for one module code block.

    Only named elements produce declarations. Folded duplicate names keep the
    first declaration in source pre-order.
    """
    if modulecode is None:
        return ()
    sequences = modulecode.sequences
    if not sequences:
        return ()
    declarations: list[GeneratedSequenceDeclaration] = []
    seen: set[str] = set()
    for sequence in sequences:
        seqcontrol = bool(sequence.seqcontrol)
        seqtimer = bool(sequence.seqtimer)
        _append_declaration(
            declarations,
            seen,
            name=sequence.name,
            kind=SequenceKind.SEQUENCE,
            datatype=_SEQUENCE_STATUS,
            seqcontrol=seqcontrol,
            seqtimer=seqtimer,
            declaration_span=sequence.declaration_span,
        )
        _walk_body(
            sequence.code,
            seqcontrol=seqcontrol,
            seqtimer=seqtimer,
            declarations=declarations,
            seen=seen,
        )
    return tuple(declarations)


def _walk_body(
    items: list[SFCBodyItem],
    *,
    seqcontrol: bool,
    seqtimer: bool,
    declarations: list[GeneratedSequenceDeclaration],
    seen: set[str],
) -> None:
    for item in items:
        if isinstance(item, SFCStep):
            if item.kind == "init":
                kind = SequenceKind.INIT_STEP
                datatype = _TIMER_INIT_STEP_STATUS if seqtimer else _INIT_STEP_STATUS
            else:
                kind = SequenceKind.STEP
                datatype = _TIMER_STEP_STATUS if seqtimer else _STEP_STATUS
            _append_declaration(
                declarations,
                seen,
                name=item.name,
                kind=kind,
                datatype=datatype,
                seqcontrol=seqcontrol,
                seqtimer=seqtimer,
                declaration_span=item.span,
            )
        elif isinstance(item, SFCTransition):
            _append_declaration(
                declarations,
                seen,
                name=item.name,
                kind=SequenceKind.TRANSITION,
                datatype=_TRANSITION_STATUS,
                seqcontrol=seqcontrol,
                seqtimer=seqtimer,
                declaration_span=item.span,
            )
        elif isinstance(item, (SFCAlternative, SFCParallel)):
            for branch in item.branches:
                _walk_body(
                    branch,
                    seqcontrol=seqcontrol,
                    seqtimer=seqtimer,
                    declarations=declarations,
                    seen=seen,
                )
        elif isinstance(item, (SFCSubsequence, SFCTransitionSub)):
            _walk_body(
                item.body,
                seqcontrol=seqcontrol,
                seqtimer=seqtimer,
                declarations=declarations,
                seen=seen,
            )


def _append_declaration(
    declarations: list[GeneratedSequenceDeclaration],
    seen: set[str],
    *,
    name: str | None,
    kind: SequenceKind,
    datatype: str,
    seqcontrol: bool,
    seqtimer: bool,
    declaration_span: SourceSpan | None,
) -> None:
    if not name:
        return
    key = fold_identifier(name)
    if key in seen:
        return
    seen.add(key)
    declarations.append(
        GeneratedSequenceDeclaration(
            name=name,
            kind=kind,
            variable=Variable(name=name, datatype=datatype, declaration_span=declaration_span),
            datatype=datatype,
            seqcontrol=seqcontrol,
            seqtimer=seqtimer,
            declaration_span=declaration_span,
        )
    )


def _record_spec(datatype: str) -> tuple[BuiltinFieldSpec, ...] | None:
    target = fold_identifier(datatype)
    for name, spec in BUILTIN_RECORD_SPECS.items():
        if fold_identifier(name) == target:
            return spec
    return None


def _record_has_field(spec: tuple[BuiltinFieldSpec, ...] | None, field_key: str) -> bool:
    if spec is None:
        return False
    return any(fold_identifier(name) == field_key for name, _ in spec)


def _unconfirmed_field_reason(declaration: GeneratedSequenceDeclaration, field_name: str) -> str:
    return f"datatype {declaration.datatype!r} does not confirm field {field_name!r} for {declaration.kind.value}"


def field_status(
    declaration: GeneratedSequenceDeclaration,
    field_name: str,
) -> tuple[FieldAvailability, str | None]:
    """Return availability for *field_name* on a generated declaration.

    The second item is the required capability name for a capability-gated
    field that is unavailable, a reason for an unproven combination, and
    ``None`` otherwise.
    """
    field_key = fold_identifier(field_name)
    spec = _record_spec(declaration.datatype)
    if spec is None:
        return (FieldAvailability.UNPROVEN, f"record shape for {declaration.datatype!r} is not modelled")
    in_table = _record_has_field(spec, field_key)
    kind = declaration.kind

    if kind in (SequenceKind.STEP, SequenceKind.INIT_STEP):
        if field_key == _T_FIELD:
            if not declaration.seqtimer:
                return (FieldAvailability.UNAVAILABLE, _SEQTIMER_CAPABILITY)
            if in_table:
                return (FieldAvailability.AVAILABLE, None)
            return (FieldAvailability.UNPROVEN, _unconfirmed_field_reason(declaration, field_name))
        if field_key in _STEP_UNCONDITIONAL_FIELDS:
            if in_table:
                return (FieldAvailability.AVAILABLE, None)
            return (FieldAvailability.UNPROVEN, _unconfirmed_field_reason(declaration, field_name))
    elif kind is SequenceKind.TRANSITION:
        if in_table:
            return (FieldAvailability.AVAILABLE, None)
    elif kind is SequenceKind.SEQUENCE:
        if field_key in _SEQUENCE_CONTROL_FIELDS:
            if not declaration.seqcontrol:
                return (FieldAvailability.UNAVAILABLE, _SEQCONTROL_CAPABILITY)
            if in_table:
                return (FieldAvailability.AVAILABLE, None)
            return (FieldAvailability.UNPROVEN, _unconfirmed_field_reason(declaration, field_name))
        if field_key in _SEQUENCE_TIMER_FIELDS:
            if not declaration.seqtimer:
                return (FieldAvailability.UNAVAILABLE, _SEQTIMER_CAPABILITY)
            if in_table:
                return (FieldAvailability.AVAILABLE, None)
            return (FieldAvailability.UNPROVEN, _unconfirmed_field_reason(declaration, field_name))

    if in_table:
        return (
            FieldAvailability.UNPROVEN,
            f"field availability for {field_name!r} on {declaration.kind.value} is not confirmed",
        )
    return (FieldAvailability.UNAVAILABLE, None)


def available_fields(declaration: GeneratedSequenceDeclaration) -> tuple[str, ...]:
    """Canonical record-table field names that are available on *declaration*.

    Fields keep their record-table order. A field whose status is unavailable
    or unproven is omitted, so this is the filtered view a scope can expose.
    """
    spec = _record_spec(declaration.datatype)
    if spec is None:
        return ()
    return tuple(
        field_name for field_name, _ in spec if field_status(declaration, field_name)[0] is FieldAvailability.AVAILABLE
    )
