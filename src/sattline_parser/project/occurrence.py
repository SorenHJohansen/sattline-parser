"""Ordered language-level occurrences over expanded concrete code blocks.

An expanded module-type code block runs once per concrete invocation. These
value types pair each reference, assignment, or call node written in that
block with its concrete instance path and the concrete scope resolution of
every variable reference it contains. They carry syntax, positions, and
resolution facts only: control-flow meaning, effect policy, issue selection,
and findings stay in the consumer.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.expressions import Assignment, FuncCall, VarRef

if TYPE_CHECKING:
    from .instance_scope import InstanceVariableResolution

__all__ = [
    "InstanceAssignmentOccurrence",
    "InstanceCallOccurrence",
    "InstanceOccurrence",
    "InstanceOccurrences",
    "InstanceReferenceOccurrence",
]


@dataclass(frozen=True, slots=True)
class InstanceReferenceOccurrence:
    """One variable reference under a concrete expanded code block."""

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    owner: str
    program: str
    library: str | None
    reference: VarRef
    span: SourceSpan | None
    resolution: InstanceVariableResolution

    @property
    def name(self) -> str:
        """The written reference text."""
        return self.reference.name

    @property
    def display_path(self) -> str:
        """The resolved effective display path, or the qualified reference path."""
        return self.resolution.display_path

    @property
    def resolved(self) -> bool:
        """Whether the reference selected a declaration or literal."""
        return self.resolution.resolved


@dataclass(frozen=True, slots=True)
class InstanceAssignmentOccurrence:
    """One assignment under a concrete expanded code block."""

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    owner: str
    program: str
    library: str | None
    assignment: Assignment
    span: SourceSpan | None
    target: VarRef
    target_resolution: InstanceVariableResolution
    references: tuple[InstanceReferenceOccurrence, ...]

    @property
    def target_display_path(self) -> str:
        """The resolved display path of the assignment target."""
        return self.target_resolution.display_path

    @property
    def resolved(self) -> bool:
        """Whether the assignment target resolved to a declaration or literal."""
        return self.target_resolution.resolved


@dataclass(frozen=True, slots=True)
class InstanceCallOccurrence:
    """One call under a concrete expanded code block."""

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    owner: str
    program: str
    library: str | None
    call: FuncCall
    span: SourceSpan | None
    arguments: tuple[InstanceVariableResolution | None, ...]
    references: tuple[InstanceReferenceOccurrence, ...]

    @property
    def name(self) -> str:
        """The written call name."""
        return self.call.name


type InstanceOccurrence = InstanceReferenceOccurrence | InstanceAssignmentOccurrence | InstanceCallOccurrence


@dataclass(frozen=True, slots=True)
class InstanceOccurrences:
    """Ordered occurrence views from one concrete storage expansion.

    ``occurrences`` preserves code-block expansion order and AST walk order
    within each block. The typed projections preserve that order while
    selecting one occurrence kind. Calls and assignments are the occurrence
    nodes admitted by the expansion's own call and assignment budgets.
    """

    occurrences: tuple[InstanceOccurrence, ...]
    budget_exhausted: bool = False

    def __iter__(self) -> Iterator[InstanceOccurrence]:
        return iter(self.occurrences)

    def __len__(self) -> int:
        return len(self.occurrences)

    @property
    def references(self) -> tuple[InstanceReferenceOccurrence, ...]:
        """Every variable-reference occurrence in expansion and source order."""
        return tuple(
            occurrence for occurrence in self.occurrences if isinstance(occurrence, InstanceReferenceOccurrence)
        )

    @property
    def assignments(self) -> tuple[InstanceAssignmentOccurrence, ...]:
        """Every admitted assignment occurrence in expansion and source order."""
        return tuple(
            occurrence for occurrence in self.occurrences if isinstance(occurrence, InstanceAssignmentOccurrence)
        )

    @property
    def calls(self) -> tuple[InstanceCallOccurrence, ...]:
        """Every admitted call occurrence in expansion and source order."""
        return tuple(occurrence for occurrence in self.occurrences if isinstance(occurrence, InstanceCallOccurrence))
