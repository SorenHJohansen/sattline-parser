"""Public semantic facade for shared outcomes, record graphs, and leaf expansion.

This module is the document-facing import door for the shared language
semantics. It imports only ``outcomes`` and the validation layer, never the
project layer. Project callers reach the same owner-aware graph through
:meth:`sattline_parser.project.ProjectIndex.type_graph`.
"""

from __future__ import annotations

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
from sattline_parser.validation.leaf_expansion import (
    LeafExpansion,
    LeafExpansionIssue,
    LeafIssueKind,
    LeafOrder,
    LeafPath,
)
from sattline_parser.validation.type_graph import (
    LEAF_EXPANSION_CACHE_LIMIT,
    FieldPathResolution,
    FieldResolution,
    RecordField,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    RecordResolution,
    RecordShape,
    RecordShapeKind,
    RecordType,
    expand_leaf_paths,
    variable_modifiers,
)

__all__ = [
    "LEAF_EXPANSION_CACHE_LIMIT",
    "FieldPathResolution",
    "FieldResolution",
    "LeafExpansion",
    "LeafExpansionIssue",
    "LeafIssueKind",
    "LeafOrder",
    "LeafPath",
    "OutcomeCandidate",
    "OutcomeKind",
    "OutcomeLink",
    "OutcomeOrigin",
    "OutcomeReason",
    "OutcomeSourceKind",
    "OutcomeStorage",
    "RecordField",
    "RecordGraph",
    "RecordOwner",
    "RecordOwnerKind",
    "RecordResolution",
    "RecordShape",
    "RecordShapeKind",
    "RecordType",
    "ResolutionOutcome",
    "expand_leaf_paths",
    "variable_modifiers",
]
