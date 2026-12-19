"""Tests for the shared policy-free resolution outcome model."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

import pytest

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.outcomes import (
    OutcomeCandidate,
    OutcomeKind,
    OutcomeLink,
    OutcomeOrigin,
    OutcomeReason,
    OutcomeSourceKind,
    OutcomeStorage,
    ResolutionOutcome,
)

from .._typing_support import invalid_value

_SRC = Path(__file__).resolve().parents[2] / "src"


def _span() -> SourceSpan:
    return SourceSpan(start=4, end=9, line=2, column=3)


def test_outcome_kind_is_closed() -> None:
    assert [member.value for member in OutcomeKind] == [
        "resolved",
        "unresolved",
        "ambiguous",
        "inherited",
        "unproven",
    ]


@pytest.mark.parametrize(
    "reason",
    [
        OutcomeReason.LITERAL_CONVERSION,
        OutcomeReason.TYPE_MISMATCH,
        OutcomeReason.STALE_MAPPING,
        OutcomeReason.BUDGET_LIMIT,
        OutcomeReason.ALIAS_CYCLE,
        OutcomeReason.GLOBAL_CYCLE,
        OutcomeReason.MODULE_TYPE_CYCLE,
        OutcomeReason.RECORD_CYCLE,
        OutcomeReason.UNKNOWN_FIELD,
        OutcomeReason.FIELD_UNPROVEN,
        OutcomeReason.UNKNOWN_DATATYPE,
        OutcomeReason.UNPROVEN_SHAPE,
        OutcomeReason.SCOPE_MISSING,
        OutcomeReason.BOUNDARY_BLOCKED,
        OutcomeReason.CLOSURE_GAP,
        OutcomeReason.AMBIGUOUS_CANDIDATES,
    ],
)
def test_reason_vocabulary_covers_required_families(reason: OutcomeReason) -> None:
    assert reason in OutcomeReason
    assert reason is not OutcomeReason.NONE


def test_outcome_source_kind_is_closed() -> None:
    assert {member.value for member in OutcomeSourceKind} == {"variable", "literal", "global"}


def test_model_has_no_policy_fields() -> None:
    forbidden = {"severity", "rule", "finding", "verdict", "message", "code", "level", "diagnostic", "policy"}
    model_types = (ResolutionOutcome, OutcomeOrigin, OutcomeCandidate, OutcomeLink, OutcomeStorage)
    for model_type in model_types:
        field_names = {item.name for item in fields(model_type)}
        assert field_names.isdisjoint(forbidden)


def test_model_is_frozen_and_slotted() -> None:
    assert {"kind", "reason", "candidates", "inherited_from"} <= set(ResolutionOutcome.__slots__)
    outcome = ResolutionOutcome(kind=OutcomeKind.RESOLVED, reason=OutcomeReason.NONE, target="Main")
    with pytest.raises(FrozenInstanceError):
        outcome.__setattr__("target", "Other")


def test_resolved_outcome_carries_language_facts() -> None:
    storage = OutcomeStorage(
        owner="LibA.Main",
        library="LibA",
        unit="Main",
        module_path=("Main",),
        segments=("value", "field"),
        field_offset=("field",),
    )
    link = OutcomeLink(
        target="Formal",
        source_path=("Caller", "Actual"),
        source_kind=OutcomeSourceKind.VARIABLE,
        owner="LibA.Main",
        caller="LibA.Caller",
        occurrence=1,
        selected=True,
        field_offset=("field",),
        storage=storage,
    )
    origin = OutcomeOrigin(
        owner="LibA.Caller",
        library="LibA",
        unit="Caller",
        target="Actual",
        path=("Caller", "Actual"),
        span=_span(),
    )
    candidate = OutcomeCandidate(
        target="RecA",
        owner="LibA.A",
        definition_key="LibA.A::datatype::RecA",
        path=("RecA",),
        span=_span(),
    )
    outcome = ResolutionOutcome(
        kind=OutcomeKind.RESOLVED,
        reason=OutcomeReason.LITERAL_CONVERSION,
        target="Formal",
        owner="LibA.Main",
        unit="Main",
        library="LibA",
        path=("Main", "Formal"),
        field="field",
        span=_span(),
        scope="Caller",
        datatype="integer",
        const=False,
        state=True,
        writable=True,
        alias_depth=1,
        detail="converted",
        alias_chain=(link,),
        source_storage=storage,
        provenance=(origin,),
    )
    assert outcome.target == "Formal"
    assert outcome.owner == "LibA.Main"
    assert outcome.unit == "Main"
    assert outcome.library == "LibA"
    assert outcome.path == ("Main", "Formal")
    assert outcome.field == "field"
    assert outcome.span == _span()
    assert outcome.scope == "Caller"
    assert outcome.datatype == "integer"
    assert outcome.const is False
    assert outcome.state is True
    assert outcome.writable is True
    assert outcome.alias_depth == 1
    assert outcome.detail == "converted"
    assert outcome.alias_chain == (link,)
    assert outcome.source_storage == storage
    assert outcome.provenance == (origin,)
    assert candidate.definition_key == "LibA.A::datatype::RecA"


def test_ambiguous_outcome_requires_two_explicit_candidates() -> None:
    first = OutcomeCandidate(target="First", owner="A")
    second = OutcomeCandidate(target="Second", owner="B")
    outcome = ResolutionOutcome(
        kind=OutcomeKind.AMBIGUOUS,
        reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
        candidates=(first, second),
    )
    assert outcome.candidates == (first, second)
    with pytest.raises(ValueError, match="at least two"):
        ResolutionOutcome(
            kind=OutcomeKind.AMBIGUOUS,
            reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
            candidates=(first,),
        )
    with pytest.raises(ValueError, match="cannot carry inherited_from"):
        ResolutionOutcome(
            kind=OutcomeKind.AMBIGUOUS,
            reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
            candidates=(first, second),
            inherited_from=OutcomeOrigin(owner="A"),
        )


def test_candidates_only_valid_for_ambiguous_outcomes() -> None:
    with pytest.raises(ValueError, match="only valid for ambiguous"):
        ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            candidates=(OutcomeCandidate(target="First"), OutcomeCandidate(target="Second")),
        )


def test_candidates_are_rejected_on_unresolved_kind() -> None:
    with pytest.raises(ValueError, match="only valid for ambiguous"):
        _unresolved_with_candidate()


def _unresolved_with_candidate() -> ResolutionOutcome:
    return ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=OutcomeReason.UNKNOWN_FIELD,
        candidates=(OutcomeCandidate(target="First"), OutcomeCandidate(target="Second")),
    )


def test_inherited_outcome_requires_origin_and_supported_reason() -> None:
    origin = OutcomeOrigin(owner="Caller", target="Actual")
    outcome = ResolutionOutcome(
        kind=OutcomeKind.INHERITED,
        reason=OutcomeReason.NONE,
        target="Formal",
        inherited_from=origin,
    )
    assert outcome.inherited_from == origin
    with pytest.raises(ValueError, match="requires inherited_from"):
        ResolutionOutcome(kind=OutcomeKind.INHERITED, reason=OutcomeReason.NONE)
    with pytest.raises(ValueError, match="NONE or LITERAL_CONVERSION"):
        ResolutionOutcome(
            kind=OutcomeKind.INHERITED,
            reason=OutcomeReason.TYPE_MISMATCH,
            inherited_from=origin,
        )


def test_inherited_origin_only_valid_for_inherited_outcomes() -> None:
    with pytest.raises(ValueError, match="only valid for inherited"):
        ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            inherited_from=OutcomeOrigin(owner="Caller"),
        )
    with pytest.raises(ValueError, match="only valid for inherited"):
        ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=OutcomeReason.SOURCE_MISSING,
            inherited_from=OutcomeOrigin(owner="Caller"),
        )


@pytest.mark.parametrize("kind", [OutcomeKind.UNRESOLVED, OutcomeKind.AMBIGUOUS, OutcomeKind.UNPROVEN])
def test_failure_kinds_require_non_none_reason(kind: OutcomeKind) -> None:
    candidates = (
        (OutcomeCandidate(target="First"), OutcomeCandidate(target="Second")) if kind is OutcomeKind.AMBIGUOUS else ()
    )
    with pytest.raises(ValueError, match="non-NONE reason"):
        ResolutionOutcome(kind=kind, reason=OutcomeReason.NONE, candidates=candidates)


def test_unproven_outcome_constructs_with_concrete_reason() -> None:
    outcome = ResolutionOutcome(
        kind=OutcomeKind.UNPROVEN,
        reason=OutcomeReason.UNPROVEN_SHAPE,
        owner="LibA.Main",
        path=("Main", "Record"),
        field="Unknown",
    )
    assert outcome.kind is OutcomeKind.UNPROVEN
    assert outcome.path == ("Main", "Record")
    assert outcome.field == "Unknown"


def test_closed_value_validation_rejects_raw_strings() -> None:
    with pytest.raises(TypeError, match="kind must be OutcomeKind"):
        ResolutionOutcome(kind=invalid_value("resolved"))
    with pytest.raises(TypeError, match="reason must be OutcomeReason"):
        ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=invalid_value("resolved"),
        )


def test_outcomes_module_imports_no_validation_or_project_code() -> None:
    source = (_SRC / "sattline_parser" / "outcomes.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
    assert all(
        module.startswith("sattline_parser.models") or not module.startswith("sattline_parser.") for module in imported
    )
    code = "import sys, sattline_parser.outcomes; print('sattline_parser.project' in sys.modules)"
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"
