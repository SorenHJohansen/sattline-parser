"""Tests for the public semantics facade."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sattline_parser import outcomes, semantics
from sattline_parser.validation import leaf_expansion, type_graph

_SRC = Path(__file__).resolve().parents[2] / "src"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
    )


def test_semantics_reexports_shared_outcomes_and_public_graph_types() -> None:
    assert semantics.ResolutionOutcome is outcomes.ResolutionOutcome
    assert semantics.OutcomeKind is outcomes.OutcomeKind
    assert semantics.OutcomeReason is outcomes.OutcomeReason
    assert semantics.OutcomeCandidate is outcomes.OutcomeCandidate
    assert semantics.OutcomeOrigin is outcomes.OutcomeOrigin
    assert semantics.OutcomeLink is outcomes.OutcomeLink
    assert semantics.OutcomeStorage is outcomes.OutcomeStorage
    assert semantics.OutcomeSourceKind is outcomes.OutcomeSourceKind


def test_semantics_reexports_public_graph_and_leaf_api() -> None:
    assert semantics.RecordGraph is type_graph.RecordGraph
    assert semantics.RecordOwner is type_graph.RecordOwner
    assert semantics.RecordField is type_graph.RecordField
    assert semantics.RecordType is type_graph.RecordType
    assert semantics.RecordShape is type_graph.RecordShape
    assert semantics.expand_leaf_paths is type_graph.expand_leaf_paths
    assert semantics.LeafExpansion is leaf_expansion.LeafExpansion
    assert semantics.LeafExpansionIssue is leaf_expansion.LeafExpansionIssue


def test_semantics_facade_hides_internal_graph_signatures() -> None:
    assert "OwnerKey" not in semantics.__all__
    assert "RecordDef" not in semantics.__all__
    assert "RecordResolver" not in semantics.__all__
    assert "TypeGraph" not in semantics.__all__


def test_importing_semantics_does_not_load_the_project_layer() -> None:
    completed = _run("import sys, sattline_parser.semantics; print('sattline_parser.project' in sys.modules)")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"
