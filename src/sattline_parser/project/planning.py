"""Discovery-only planning over the parser's shared load session.

A project plan resolves the same targets, sidecars, dependency closure,
companions, warnings, and discovery failures as :meth:`SattLineProject.load`,
but it never parses a body or a companion's contents. The result is immutable
and can drive manifest construction, preflight diagnostics, or a later load
that shares the same session and sidecar cache.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from .companion_resolution import resolve_distribution_path, resolve_graphics_path
from .dependencies import DependencyDeclarations
from .formats import body_mode
from .load_stats import LoadStats, LoadStatsTracker
from .models import LoadDiagnostic, LoadDiagnosticKind, LoadMode, ProgramFormat, SidecarState
from .planner import ProjectPlanner

if TYPE_CHECKING:
    from .load_session import ProjectLoadSession
    from .semantic_cache import UnitSemanticCache

__all__ = ["PlannedArtifact", "ProjectPlan", "build_project_plan"]


def _semantic_cache_totals(cache: UnitSemanticCache | None) -> tuple[int, int, int, int, int, int]:
    """The shared semantic handle's lifetime counters, or zeros when bypassed."""
    if cache is None:
        return 0, 0, 0, 0, 0, 0
    return (
        cache.hits,
        cache.misses,
        cache.saves,
        cache.corrupt_records,
        cache.version_mismatches,
        cache.stale_candidates,
    )


def _apply_semantic_deltas(
    stats: LoadStatsTracker,
    cache: UnitSemanticCache,
    baseline: tuple[int, int, int, int, int, int],
) -> None:
    """Assign one plan's semantic counters as deltas over the shared handle.

    Like the loader's per-load counters, the deltas keep a handle shared across
    plans reporting per-plan values. Planning itself performs no semantic cache
    reads or writes, so the counts stay zero until an analysis consumer drives
    the handle between this plan's baseline and its snapshot.
    """
    totals = _semantic_cache_totals(cache)
    stats.semantic_hits = totals[0] - baseline[0]
    stats.semantic_misses = totals[1] - baseline[1]
    stats.semantic_saves = totals[2] - baseline[2]
    stats.semantic_corrupt_records = totals[3] - baseline[3]
    stats.semantic_version_mismatches = totals[4] - baseline[4]
    stats.semantic_stale_candidates = totals[5] - baseline[5]


@dataclass(frozen=True, slots=True)
class PlannedArtifact:
    """One resolved unit in a discovery-only project plan.

    ``format`` is the same :class:`ProgramFormat` an assembled program reports
    for the resolved body and companions. ``graphics_path`` and
    ``distribution_path`` are only resolved paths: companion contents are never
    read by planning. ``resolved_dependencies`` and ``lookup_dependencies`` hold
    plan keys in the same order the loader records for the unit.
    """

    key: str
    name: str
    declared_by: str | None
    code_path: Path
    resolved_base: Path
    library: str
    family: LoadMode
    format: ProgramFormat
    deps_path: Path | None
    graphics_path: Path | None
    distribution_path: Path | None
    sidecar: SidecarState
    dependency_declarations: DependencyDeclarations
    dependencies: tuple[str, ...]
    resolved_dependencies: tuple[str, ...]
    lookup_dependencies: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProjectPlan:
    """The complete discovery-only result for one target set.

    ``artifacts`` is in post-order, dependencies before their consumers.
    ``targets`` maps every requested target spelling to its artifact key.
    ``diagnostics`` carries the same non-fatal warnings a load reports for a
    successfully parsed tree. Discovery failures are raised as the same
    :class:`ProjectLoadError` subclasses :meth:`SattLineProject.load` uses.
    """

    roots: tuple[Path, ...]
    mode: LoadMode
    strict: bool
    targets: Mapping[str, str]
    artifacts: tuple[PlannedArtifact, ...]
    diagnostics: tuple[LoadDiagnostic, ...]
    load_stats: LoadStats

    @property
    def closure(self) -> tuple[str, ...]:
        """Every planned artifact key in post-order."""
        return tuple(artifact.key for artifact in self.artifacts)

    @property
    def dependency_edges(self) -> tuple[tuple[str, str], ...]:
        """Direct resolved dependency edges as ``(consumer, dependency)`` keys."""
        return tuple(
            (artifact.key, dependency) for artifact in self.artifacts for dependency in artifact.resolved_dependencies
        )

    def artifact(self, key: str) -> PlannedArtifact:
        """Return the planned artifact for *key*, or raise ``KeyError``."""
        for artifact in self.artifacts:
            if artifact.key == key:
                return artifact
        raise KeyError(f"no planned artifact {key!r}")


def build_project_plan(
    session: ProjectLoadSession,
    targets: Sequence[str],
    *,
    debug: Callable[[str], None] | None = None,
) -> ProjectPlan:
    """Build a plan over an open session without parsing any body or companion.

    Planning performs no semantic cache reads or writes. The per-plan semantic
    counters in ``load_stats`` are baseline deltas over the session's shared
    semantic cache handle, mirroring :class:`ProjectLoader`, so they stay zero
    until an analysis consumer drives the handle during planning.
    """
    session.require_open()
    debug_sink = session.debug if debug is None else debug
    stats = LoadStatsTracker()
    diagnostics: list[LoadDiagnostic] = []
    seen: set[LoadDiagnostic] = set()

    def diagnose(
        kind: LoadDiagnosticKind,
        program: str,
        detail: str,
        path: Path | None = None,
    ) -> None:
        diagnostic = LoadDiagnostic(kind=kind, program=program, detail=detail, path=path)
        if diagnostic in seen:
            return
        diagnostics.append(diagnostic)
        seen.add(diagnostic)

    lookup_cache = session.lookup_cache
    baseline_hits, baseline_misses = (lookup_cache.hits, lookup_cache.misses) if lookup_cache is not None else (0, 0)
    semantic_cache = session.semantic_cache
    semantic_baseline = _semantic_cache_totals(semantic_cache)
    session.bind_load(stats, diagnose)
    planner = ProjectPlanner(
        lookup=session.lookup,
        mode=session.mode,
        debug=debug_sink,
        diagnose=diagnose,
        companions=session.companions,
        sidecar_cache=session.sidecar_cache,
        strict=session.strict,
        stats=stats,
    )
    with stats.timed_phase("discovery"):
        planner.resolve(targets)
        artifacts: list[PlannedArtifact] = []
        for plan in planner.plans:
            resolved = plan.artifact
            code_path = resolved.code_path
            graphics_path = resolve_graphics_path(
                code_path,
                name=plan.name,
                mode=session.mode,
                strict=session.strict,
                companions=session.companions,
                diagnose=diagnose,
            )
            distribution_path = resolve_distribution_path(
                code_path,
                name=plan.name,
                mode=session.mode,
                companions=session.companions,
                diagnose=diagnose,
            )
            family = body_mode(code_path.suffix, session.mode)
            artifacts.append(
                PlannedArtifact(
                    key=plan.key,
                    name=plan.name,
                    declared_by=plan.declared_by,
                    code_path=code_path,
                    resolved_base=resolved.resolved_base,
                    library=resolved.library,
                    family=family,
                    format=ProgramFormat(
                        mode=family,
                        code_ext=code_path.suffix.lower(),
                        graphics_ext=graphics_path.suffix.lower() if graphics_path is not None else None,
                        deps_ext=resolved.deps_path.suffix.lower() if resolved.deps_path is not None else None,
                        distribution_ext=(distribution_path.suffix.lower() if distribution_path is not None else None),
                    ),
                    deps_path=resolved.deps_path,
                    graphics_path=graphics_path,
                    distribution_path=distribution_path,
                    sidecar=resolved.sidecar,
                    dependency_declarations=resolved.dependency_declarations,
                    dependencies=resolved.dependencies,
                    resolved_dependencies=planner.resolved_dependencies[plan.key],
                    lookup_dependencies=planner.lookup_dependencies[plan.key],
                )
            )
    if lookup_cache is not None:
        stats.lookup_hits = lookup_cache.hits - baseline_hits
        stats.lookup_misses = lookup_cache.misses - baseline_misses
    if semantic_cache is not None:
        _apply_semantic_deltas(stats, semantic_cache, semantic_baseline)
    return ProjectPlan(
        roots=session.roots,
        mode=session.mode,
        strict=session.strict,
        targets=MappingProxyType(dict(planner.target_keys)),
        artifacts=tuple(artifacts),
        diagnostics=tuple(diagnostics),
        load_stats=stats.snapshot(),
    )
