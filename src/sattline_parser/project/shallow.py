"""Partial project resolution for a single target.

Shallow resolution loads only the target and the units it directly depends on.
Every declared dependency that lies beyond that directly needed set is reported
as an explicit unresolved fact instead of being resolved, opened, or parsed.
The result is a :class:`ShallowLoadResult`, which marks itself partial and
never claims to be a complete :class:`~sattline_parser.project.SattLineProject`.

This module owns the public policy-free value types for shallow resolution:
the resolution mode, one unresolved dependency fact with shared outcome
semantics, and the partial load result. Loading orchestration lives in the
project loader and the public entry point is
:meth:`SattLineProject.load_shallow`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from sattline_parser._json_data import to_jsonable
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.outcomes import OutcomeKind, OutcomeReason, ResolutionOutcome

from .dependencies import DependencyEntry
from .identity import UnitIdentity
from .load_stats import LoadStats
from .models import CacheInfo, LoadDiagnostic, SattLineProgram
from .ownership import program_ownership
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from .project import SattLineProject

__all__ = [
    "ProjectResolution",
    "ProjectUnresolvedFact",
    "ShallowLoadResult",
]


class ProjectResolution(StrEnum):
    """How much of a project's dependency graph a load resolves."""

    CLOSURE = "closure"
    SHALLOW = "shallow"


@dataclass(frozen=True, slots=True)
class ProjectUnresolvedFact:
    """One dependency fact outside the shallow resolution scope.

    ``owner`` is the owning unit identity key and ``program`` its display
    spelling. ``dependency`` is the declared dependency name, ``path`` is the
    owning unit's source artifact, and ``declared_in`` is the sidecar that
    declared the dependency. ``file``, ``library``, and ``source`` are the
    owning unit's source ownership. ``outcome`` is the shared policy-free
    resolution outcome; its kind is unresolved, and its reason names the
    closure gap. No severity, rule, or finding policy is stored here.
    """

    owner: str
    program: str
    dependency: str
    outcome: ResolutionOutcome
    library: str | None = None
    file: str | None = None
    source: str | None = None
    path: Path | None = None
    declared_in: Path | None = None
    span: SourceSpan | None = None

    def __post_init__(self) -> None:
        if self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}:
            raise ValueError("an unresolved project fact requires an unresolved, ambiguous, or unproven outcome")
        if not self.owner or not self.program or not self.dependency:
            raise ValueError("an unresolved project fact requires owner, program, and declared dependency")

    @property
    def reason(self) -> OutcomeReason:
        """The shared outcome reason for this unresolved dependency."""
        return self.outcome.reason

    def to_json(self) -> dict[str, object]:
        """Return one JSON-ready unresolved row with ownership and outcome."""
        span = self.span
        return {
            "owner": self.owner,
            "program": self.program,
            "library": self.library,
            "file": self.file,
            "source": self.source,
            "path": None if self.path is None else str(self.path),
            "declared_in": None if self.declared_in is None else str(self.declared_in),
            "dependency": self.dependency,
            "span": to_jsonable(span),
            "line": None if span is None else span.line,
            "column": None if span is None else span.column,
            "outcome": to_jsonable(self.outcome),
        }


@dataclass(frozen=True, slots=True)
class ShallowLoadResult:
    """The explicit partial result of :meth:`SattLineProject.load_shallow`.

    The loaded units form a complete resolved subset over the target and its
    direct dependencies, but the result is never a complete project: ``complete``
    is always ``False`` and ``partial`` is always ``True``. ``unresolved`` holds
    every dependency outside that subset, with the owner and shared outcome
    reason. ``project`` is the subset snapshot over the loaded units only;
    ``programs``, ``diagnostics``, and ``cache_info`` expose that snapshot's
    registry, non-fatal load diagnostics, and cache counters.
    """

    target: str
    project: SattLineProject
    unresolved: tuple[ProjectUnresolvedFact, ...] = ()
    resolution: ProjectResolution = ProjectResolution.SHALLOW
    complete: bool = False

    def __post_init__(self) -> None:
        if self.complete:
            raise ValueError("a shallow project load is never complete")
        if self.resolution is not ProjectResolution.SHALLOW:
            raise ValueError("a shallow project load has shallow resolution")
        if not self.target:
            raise ValueError("a shallow project load requires a target")

    @property
    def partial(self) -> bool:
        """Whether this load is explicitly partial; always ``True``."""
        return not self.complete

    @property
    def programs(self) -> Mapping[str, SattLineProgram]:
        """The loaded subset registry, keyed by project view key."""
        return self.project.programs()

    @property
    def diagnostics(self) -> tuple[LoadDiagnostic, ...]:
        """Non-fatal load diagnostics for the resolved subset."""
        return self.project.diagnostics()

    @property
    def cache_info(self) -> CacheInfo:
        """Cache configuration and counters for the resolved subset."""
        return self.project.cache_info

    @property
    def load_stats(self) -> LoadStats:
        """Load counters and measured phase times for the resolved subset."""
        return self.project.load_stats

    @property
    def source_snapshots(self) -> Mapping[Path, SourceSnapshot]:
        """Exact source proof for every artifact read by the shallow load."""
        return self.project.source_snapshots

    def get(self, name: str) -> SattLineProgram:
        """Return one loaded unit from the resolved subset."""
        return self.project.get(name)

    def __contains__(self, name: str) -> bool:
        return name in self.project


def unresolved_fact_for_entry(program: SattLineProgram, entry: DependencyEntry) -> ProjectUnresolvedFact:
    """Build one public unresolved fact for a skipped declared dependency."""
    owner = UnitIdentity.of(program.name).key
    file, library, source = program_ownership(program)
    outcome = ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=OutcomeReason.CLOSURE_GAP,
        owner=owner,
        unit=program.name,
        library=library,
        path=(entry.delivered_name,),
        span=entry.span,
        scope=ProjectResolution.SHALLOW.value,
        detail=f"dependency {entry.logical_name!r} is outside the shallow resolution scope",
    )
    return ProjectUnresolvedFact(
        owner=owner,
        program=program.name,
        dependency=entry.logical_name,
        outcome=outcome,
        library=library,
        file=file,
        source=source,
        path=program.source_path,
        declared_in=program.deps_path,
        span=entry.span,
    )
