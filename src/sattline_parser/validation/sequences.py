"""Sequence element-position validation (S/T/M productions).

Each sequence construct classifies into exactly one position, and only specific
interleavings are accepted. The three starter sets define the positions:

===================  ==========================================================
position             constructs
===================  ==========================================================
``S`` (step)         ``SEQINITSTEP``, ``SEQSTEP``, ``SUBSEQSTEP``, ``PARALLELSEQ``
``T`` (transition)   ``SEQTRANSITION``, ``SUBSEQTRANSITION``, ``ALTERNATIVESEQ``
``M`` (structural)   ``SUBSEQUENCE``
===================  ==========================================================

The accepted body shapes are::

    closed_body     = (S T | M)+          SEQUENCE, SUBSEQUENCE
    transition_body = T (S T | M)*        each ALTERNATIVEBRANCH, SUBSEQTRANSITION
    step_body       = M* S (T M* S)*      each PARALLELBRANCH, SUBSEQSTEP
    open_body       = S after_step
                    | T after_boundary
                    | M after_boundary    OPENSEQUENCE
    after_step      = empty | T after_boundary
    after_boundary  = empty | M after_boundary | S after_step

These are parse-time rules, reported as ``EngLoopSeqSym Expected``,
``EndLoopSeqSym Expected`` or ``Incorrect Syntax``. They are enforced after the
parse so comments may appear anywhere, and reported as ``SL-V016``,
``SL-V023``, ``SL-V024``, ``SL-V033``, ``SL-V036`` or ``SL-V054`` accordingly.
``SL-V054`` is the SUBSEQTRANSITION-specific form of the alternative-branch
start rule: the two bodies share a shape but name their own construct.

``SEQFORK`` occupies no position: it is a suffix of its host step/transition
and therefore never appears here.
"""

from __future__ import annotations

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import (
    CodeComment,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
)
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode

__all__ = ["check_sequence_positions"]

STEP = "S"
TRANSITION = "T"
STRUCTURAL = "M"

CLOSED = "closed"
TRANSITION_BODY = "transition"
STEP_BODY = "step"
OPEN = "open"

#: Which construct owns a transition-shaped body. The two share the same
#: accepted shape but report a construct-specific code when the body opens with
#: the wrong element.
ALTERNATIVE_BODY = "alternative"
SUB_TRANSITION_BODY = "sub-transition"


def _position(item: SFCBodyItem) -> str | None:
    """Classify a sequence element; ``None`` for comments."""
    if isinstance(item, CodeComment):
        return None
    if isinstance(item, (SFCStep, SFCParallel)):
        return STEP
    if isinstance(item, (SFCTransition, SFCTransitionSub, SFCAlternative)):
        return TRANSITION
    # The union is exhausted down to SFCSubsequence here; a sub-step occupies the
    # step position and a plain sub-sequence the structural one.
    return STEP if item.kind == "substep" else STRUCTURAL


#: A positioned sequence element: its S/T/M position and the node itself, so a
#: diagnostic can point at the exact element instead of only describing it.
type PositionedElement = tuple[str, SFCBodyItem]


def _elements(items: list[SFCBodyItem]) -> list[PositionedElement]:
    elements: list[PositionedElement] = []
    for item in items:
        position = _position(item)
        if position is not None:
            elements.append((position, item))
    return elements


def _error(code: DiagnosticCode, message: str, item: SFCBodyItem | None = None) -> Diagnostic:
    return Diagnostic(code=code, message=message, span=item.span if item is not None else None)


def _consecutive_steps(item: SFCBodyItem) -> Diagnostic:
    return _error(
        DiagnosticCode.CONSECUTIVE_SEQUENCE_STEPS,
        "Consecutive SFC steps without an intervening SEQTRANSITION",
        item,
    )


def _structural_after_step(item: SFCBodyItem) -> Diagnostic:
    return _error(
        DiagnosticCode.SEQUENCE_POSITION_INVALID,
        "A structural element (SUBSEQUENCE) cannot appear between a SEQSTEP and its SEQTRANSITION",
        item,
    )


def _step_before_transition(position: str, item: SFCBodyItem) -> Diagnostic:
    detail = "a structural construct" if position == STRUCTURAL else "another transition"
    return _error(
        DiagnosticCode.SEQUENCE_POSITION_INVALID,
        f"Expected a SEQSTEP before this element, found {detail}; steps and transitions must alternate",
        item,
    )


def _step_expected(position: str, item: SFCBodyItem) -> Diagnostic:
    detail = "a transition" if position == TRANSITION else "a structural construct"
    return _error(
        DiagnosticCode.SEQUENCE_POSITION_INVALID,
        f"Expected a SEQSTEP before this element, found {detail}",
        item,
    )


def check_sequence_positions(sequences: list[Sequence] | None, errors: list[Diagnostic]) -> None:
    """Validate every sequence body and its nested branch/subsequence bodies."""
    for sequence in sequences or ():
        is_open = sequence.type == const.GRAMMAR_VALUE_OPENSEQUENCE
        _check_body(sequence.code, OPEN if is_open else CLOSED, errors)


def _check_body(
    items: list[SFCBodyItem],
    shape: str,
    errors: list[Diagnostic],
    *,
    transition_construct: str = ALTERNATIVE_BODY,
    step_construct: str = "PARALLELSEQ branch",
) -> None:
    if shape == CLOSED:
        _check_closed(items, errors)
    elif shape == TRANSITION_BODY:
        _check_transition_body(items, errors, transition_construct)
    elif shape == OPEN:
        _check_open(items, errors)
    else:
        _check_step_body(items, errors, step_construct)
    _check_nested(items, errors)


def _check_nested(items: list[SFCBodyItem], errors: list[Diagnostic]) -> None:
    """Recurse into branches and sub-bodies, each with its own body shape."""
    for item in items:
        if isinstance(item, SFCAlternative):
            for branch in item.branches:
                _check_body(branch, TRANSITION_BODY, errors)
        elif isinstance(item, SFCParallel):
            for branch in item.branches:
                _check_body(branch, STEP_BODY, errors)
        elif isinstance(item, SFCTransitionSub):
            _check_body(item.body, TRANSITION_BODY, errors, transition_construct=SUB_TRANSITION_BODY)
        elif isinstance(item, SFCSubsequence):
            _check_body(
                item.body,
                CLOSED if item.kind == "sequence" else STEP_BODY,
                errors,
                step_construct="SUBSEQSTEP body",
            )


def _check_closed(items: list[SFCBodyItem], errors: list[Diagnostic]) -> None:
    """``(S T | M)+``: units alternate and the body ends after a T or an M."""
    elements = _elements(items)
    if not elements:
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_POSITION_INVALID,
                "A sequence body must contain at least one step/transition pair or structural construct",
            )
        )
        return
    expecting_unit = True
    last_step: SFCBodyItem | None = None
    for position, item in elements:
        if expecting_unit:
            if position == STEP:
                expecting_unit = False
                last_step = item
            elif position == TRANSITION:
                errors.append(_step_before_transition(position, item))
            continue
        if position == TRANSITION:
            expecting_unit = True
            continue
        if position == STEP:
            errors.append(_consecutive_steps(item))
            continue
        errors.append(_structural_after_step(item))
    if not expecting_unit:
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_ENDS_WITH_STEP,
                "A sequence must not end with a step; it must end with a SEQTRANSITION before ENDSEQUENCE",
                last_step if last_step is not None else elements[-1][1],
            )
        )


def _transition_body_start(construct: str, position: str, item: SFCBodyItem) -> Diagnostic:
    """Report a transition-shaped body that does not open with a transition."""
    found = "a step" if position == STEP else "a nested structure"
    if construct == SUB_TRANSITION_BODY:
        return _error(
            DiagnosticCode.SUBSEQTRANSITION_STARTS_WITH_STEP,
            f"A SUBSEQTRANSITION body must start with a SEQTRANSITION, not {found}",
            item,
        )
    return _error(
        DiagnosticCode.SFC_ALTERNATIVE_BRANCH_START,
        f"Each ALTERNATIVESEQ branch must start with a SEQTRANSITION, not {found}",
        item,
    )


def _check_transition_body(items: list[SFCBodyItem], errors: list[Diagnostic], construct: str) -> None:
    """``T (S T | M)*``: alternative branches and SUBSEQTRANSITION bodies."""
    elements = _elements(items)
    body_name = "a SUBSEQTRANSITION body" if construct == SUB_TRANSITION_BODY else "an alternative branch"
    title_name = body_name[0].upper() + body_name[1:]
    if not elements:
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_POSITION_INVALID,
                f"{title_name} must contain at least one SEQTRANSITION",
            )
        )
        return
    first, first_item = elements[0]
    if first != TRANSITION:
        errors.append(_transition_body_start(construct, first, first_item))
    state = "unit" if first == TRANSITION else ("after_step" if first == STEP else "unit")
    last_step: SFCBodyItem | None = first_item if first == STEP else None
    for position, item in elements[1:]:
        if state == "unit":
            if position == STEP:
                state = "after_step"
                last_step = item
            elif position == TRANSITION:
                errors.append(_step_before_transition(position, item))
            continue
        if position == TRANSITION:
            state = "unit"
            continue
        if position == STEP:
            errors.append(_consecutive_steps(item))
            continue
        errors.append(_structural_after_step(item))
    if state == "after_step":
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_POSITION_INVALID,
                f"{title_name} must not end with a step; it needs a closing SEQTRANSITION",
                last_step if last_step is not None else elements[-1][1],
            )
        )


def _check_step_body(items: list[SFCBodyItem], errors: list[Diagnostic], construct: str) -> None:
    """``M* S (T M* S)*``: parallel branches and SUBSEQSTEP bodies."""
    elements = _elements(items)
    if not elements:
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_POSITION_INVALID,
                f"A {construct} must contain at least one SEQSTEP",
            )
        )
        return
    state = "start"
    last_step: SFCBodyItem | None = None
    for position, item in elements:
        if state == "start":
            if position == STEP:
                state = "after_step"
                last_step = item
            elif position == STRUCTURAL:
                continue
            else:
                errors.append(
                    _error(
                        DiagnosticCode.SFC_PARALLEL_BRANCH_START,
                        f"Each {construct} must start with a SEQSTEP",
                        item,
                    )
                )
            continue
        if state == "after_step":
            if position == TRANSITION:
                state = "between"
            elif position == STEP:
                errors.append(_consecutive_steps(item))
            else:
                errors.append(_structural_after_step(item))
            continue
        # between a transition and the step that must follow it
        if position == STRUCTURAL:
            continue
        if position == STEP:
            state = "after_step"
            last_step = item
            continue
        errors.append(_step_expected(position, item))
    if state != "after_step":
        errors.append(
            _error(
                DiagnosticCode.SFC_PARALLEL_BRANCH_START,
                f"Each {construct} must end with a SEQSTEP",
                last_step if last_step is not None else elements[-1][1],
            )
        )


def _check_open(items: list[SFCBodyItem], errors: list[Diagnostic]) -> None:
    """``open_body``: an open sequence may stop anywhere, but still alternates."""
    elements = _elements(items)
    if not elements:
        errors.append(
            _error(
                DiagnosticCode.SEQUENCE_POSITION_INVALID,
                "An open sequence body must not be empty",
            )
        )
        return
    state = "start"
    for position, item in elements:
        if state == "start":
            state = "after_step" if position == STEP else "boundary"
            continue
        if state == "after_step":
            if position == TRANSITION:
                state = "boundary"
            elif position == STEP:
                errors.append(_consecutive_steps(item))
            else:
                errors.append(_structural_after_step(item))
            continue
        if position == STRUCTURAL:
            continue
        if position == STEP:
            state = "after_step"
            continue
        errors.append(_step_expected(position, item))
