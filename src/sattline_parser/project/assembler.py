"""The assembly phase: turn parsed plans into the canonical registry.

Assembly is where a parsed body becomes a :class:`SattLineProgram`: its origin is
stamped, its diagnostics are computed, its definitions are recorded for datecode
conflicts, and its graphics and distribution companions are attached. It runs in
plan order, which is post-order, so every dependency is registered before its
consumer.

Companion loading is injected so a caller can substitute it, and a companion
failure is an artifact failure rather than a load diagnostic: an unreadable file
must never be reported as "no companion".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.walk import unit_declarations

from .companion_resolution import resolve_distribution_path, resolve_graphics_path
from .distribution import DistributionParseError, parse_distribution_file_with_snapshot
from .errors import PlanFailureError, ProjectLoadError
from .executor import ParseOutcome, rebuild_parse_failure
from .formats import CompanionIndex, body_mode
from .graphics_parsing import GraphicsParseError, parse_graphics_file_with_snapshot
from .load_stats import LoadStatsTracker
from .models import (
    DistributionData,
    GraphicsModel,
    LoadDiagnosticKind,
    LoadMode,
    ProgramFormat,
    SattLineProgram,
)
from .plan import Plan, dependency_of, program_of
from .scope import ProjectValidator
from .source_proof import SourceSnapshot

__all__ = ["CompanionFacts", "ProjectAssembler"]

#: A callback the assembler uses to report a non-fatal load condition.
Diagnose = Callable[[LoadDiagnosticKind, str, str, Path | None], None]


@dataclass(frozen=True, slots=True)
class CompanionFacts:
    """Per-role companion presence and content proof facts for one plan.

    ``graphics_present`` and ``distribution_present`` record whether the
    companion path resolved beside the unit body, independent of whether the
    companion contents were loaded. Presence comes from the resolved path, not
    from the parsed content: a present companion whose contents were not
    loaded (a disabled load flag) is present without a snapshot, and an
    absent companion is absent without one. ``graphics_snapshot`` and
    ``distribution_snapshot`` carry the exact source proof of the companion
    bytes when the contents were read.
    """

    graphics_present: bool
    graphics_snapshot: SourceSnapshot | None
    distribution_present: bool
    distribution_snapshot: SourceSnapshot | None


class ProjectAssembler:
    """Build the plan-key registry from parsed bodies and their companions."""

    def __init__(
        self,
        *,
        mode: LoadMode,
        registry: dict[str, SattLineProgram],
        validator: ProjectValidator,
        debug: Callable[[str], None] | None,
        companions: CompanionIndex,
        diagnose: Diagnose,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
        companion_loader: CompanionLoader | None = None,
        stats: LoadStatsTracker | None = None,
    ) -> None:
        self._mode = mode
        self._strict = strict
        self._load_graphics_contents = load_graphics
        self._load_distribution_contents = load_distribution
        self._stats = LoadStatsTracker() if stats is None else stats
        self._registry = registry
        self._validator = validator
        self._debug = debug
        self._companions = companions
        self._diagnose = diagnose
        self._companion_loader = companion_loader or self._load_companion
        #: Plan key -> exact source proof of every companion whose contents were read.
        self._plan_snapshots: dict[str, tuple[SourceSnapshot, ...]] = {}
        #: Plan key -> per-role companion presence and content proof facts.
        self._plan_companion_facts: dict[str, CompanionFacts] = {}

    def _dbg(self, message: str) -> None:
        if self._debug is not None:
            self._debug(message)

    def snapshots_for(self, plan_key: str) -> tuple[SourceSnapshot, ...]:
        """Return the companion source proofs recorded for one plan."""
        return self._plan_snapshots[plan_key]

    def companion_facts_for(self, plan_key: str) -> CompanionFacts:
        """Return the per-role companion presence and snapshot facts for one plan."""
        return self._plan_companion_facts[plan_key]

    def assemble(
        self,
        plans: Sequence[Plan],
        *,
        outcomes: Mapping[str, ParseOutcome],
    ) -> None:
        """Attach every parsed plan to the registry, in plan order."""
        for plan in plans:
            try:
                self._assemble_one(plan, outcomes[plan.key])
            except PlanFailureError as failure:
                raise failure.to_error(
                    program=program_of(plan),
                    dependency=dependency_of(plan),
                ) from failure.cause

    def assemble_collecting(
        self,
        plans: Sequence[Plan],
        *,
        outcomes: Mapping[str, ParseOutcome],
    ) -> dict[str, PlanFailureError | ProjectLoadError]:
        """Attach every plan, returning the requester-neutral failure for each.

        A plan whose dependency already failed is not assembled: its missing
        definitions could turn a downstream consequence into a misleading
        finding. It inherits the dependency's failure instead, so a caller can
        report the artifact that actually failed against each target's own
        dependency edge. The registry keeps every plan that assembled
        successfully.
        """
        failures: dict[str, PlanFailureError | ProjectLoadError] = {}
        for plan in plans:
            blocker = next((failures[dependency] for dependency in plan.dependencies if dependency in failures), None)
            if blocker is not None:
                failures[plan.key] = blocker
                continue
            try:
                self._assemble_one(plan, outcomes[plan.key])
            except PlanFailureError as exc:
                failures[plan.key] = exc
            except ProjectLoadError as exc:
                failures[plan.key] = exc
        return failures

    def _assemble_one(self, plan: Plan, outcome: ParseOutcome) -> None:
        artifact = plan.artifact
        basepicture = outcome.ast
        if basepicture is None:
            cause = outcome.error
            if cause is None and outcome.failure_record is not None:
                cause = rebuild_parse_failure(outcome.failure_record)
            if cause is None:
                cause = RuntimeError(outcome.failure)
            raise PlanFailureError(
                "parse",
                plan.name,
                artifact.code_path,
                source_line=outcome.source_line,
                cause=cause,
            )
        _set_origin(basepicture, file_name=artifact.code_path.name, library=artifact.library)
        self._assemble_body(plan, basepicture)

    def _assemble_body(self, plan: Plan, basepicture: BasePicture) -> None:
        """Attach diagnostics, definitions, and companions, then register."""
        artifact = plan.artifact
        name = plan.name
        program_name = program_of(plan)
        dependency = dependency_of(plan)
        diagnostics_loader = self._validator.artifact_diagnostics_loader(
            basepicture,
            key=plan.key,
            artifact=artifact,
        )
        graphics_path, graphics, graphics_snapshot = self._companion_loader(
            artifact.code_path,
            name=name,
            program_name=program_name,
            dependency=dependency,
        )
        distribution_path, distribution, distribution_snapshot = self._load_distribution(
            artifact.code_path,
            name=name,
            program_name=program_name,
            dependency=dependency,
        )
        self._plan_snapshots[plan.key] = tuple(
            snapshot for snapshot in (graphics_snapshot, distribution_snapshot) if snapshot is not None
        )
        self._plan_companion_facts[plan.key] = CompanionFacts(
            graphics_present=graphics_path is not None,
            graphics_snapshot=graphics_snapshot,
            distribution_present=distribution_path is not None,
            distribution_snapshot=distribution_snapshot,
        )
        self._registry[plan.key] = SattLineProgram(
            name=name,
            code=basepicture,
            graphics=graphics,
            dependencies=artifact.dependencies,
            dependency_declarations=artifact.dependency_declarations,
            format=ProgramFormat(
                mode=body_mode(artifact.code_path.suffix, self._mode),
                code_ext=artifact.code_path.suffix.lower(),
                graphics_ext=graphics_path.suffix.lower() if graphics_path is not None else None,
                deps_ext=artifact.deps_path.suffix.lower() if artifact.deps_path is not None else None,
                distribution_ext=distribution_path.suffix.lower() if distribution_path is not None else None,
            ),
            source_path=artifact.code_path,
            deps_path=artifact.deps_path,
            sidecar=artifact.sidecar,
            library=artifact.library,
            resolved_base=artifact.resolved_base,
            distribution_path=distribution_path,
            distribution=distribution,
            diagnostics=(),
            _diagnostics_loader=diagnostics_loader,
        )

    def _load_companion(
        self,
        code_path: Path,
        *,
        name: str,
        program_name: str,
        dependency: str | None,
    ) -> tuple[Path | None, GraphicsModel | None, SourceSnapshot | None]:
        del program_name, dependency
        graphics_path = resolve_graphics_path(
            code_path,
            name=name,
            mode=self._mode,
            strict=self._strict,
            companions=self._companions,
            diagnose=self._diagnose,
        )
        if graphics_path is None:
            return None, None, None
        if not self._load_graphics_contents:
            return graphics_path, None, None
        graphics, snapshot = _load_graphics(self._dbg, graphics_path, name=name)
        self._count_companion_bytes(snapshot)
        return graphics_path, graphics, snapshot

    def _load_distribution(
        self,
        code_path: Path,
        *,
        name: str,
        program_name: str,
        dependency: str | None,
    ) -> tuple[Path | None, DistributionData | None, SourceSnapshot | None]:
        """Read the distribution companion beside the selected body.

        A missing companion answers "unknown" and stays silent: distribution data
        is optional. A companion that exists but does not parse is an artifact
        failure, because an unreadable file must never be reported as "no
        executing system". A companion in the other artifact family is not
        paired and is reported, so the operator can see why the answer is
        unknown.
        """
        del program_name, dependency
        distribution_path = resolve_distribution_path(
            code_path,
            name=name,
            mode=self._mode,
            companions=self._companions,
            diagnose=self._diagnose,
        )
        if distribution_path is None:
            return None, None, None
        if not self._load_distribution_contents:
            return distribution_path, None, None
        self._dbg(f"Parsing distribution: {distribution_path}")
        try:
            distribution, snapshot = parse_distribution_file_with_snapshot(distribution_path)
        except (OSError, UnicodeError, DistributionParseError) as exc:
            raise PlanFailureError(
                "distribution",
                name,
                distribution_path,
                detail=str(exc),
                cause=exc,
            ) from exc
        self._count_companion_bytes(snapshot)
        return distribution_path, distribution, snapshot

    def _count_companion_bytes(self, snapshot: SourceSnapshot) -> None:
        self._stats.bytes_read += snapshot.size
        self._stats.bytes_hashed += snapshot.size


#: The companion callable the assembler uses: the loader's own method by default.
CompanionLoader = Callable[..., tuple[Path | None, "GraphicsModel | None", SourceSnapshot | None]]


def _set_origin(basepicture: BasePicture, *, file_name: str, library: str) -> None:
    """Set provenance before the tree enters the immutable project snapshot.

    A warm AST cache can hand the assembler a tree whose frozen flags are
    already set. The tree is still private to this assembly, so the origin
    fields are written through ``object.__setattr__`` without unfreezing it.
    """
    object.__setattr__(basepicture, "origin_file", file_name)
    object.__setattr__(basepicture, "origin_lib", library)
    datatypes, moduletypes = unit_declarations(basepicture)
    for moduletype in moduletypes:
        object.__setattr__(moduletype, "origin_file", file_name)
        object.__setattr__(moduletype, "origin_lib", library)
    for datatype in datatypes:
        object.__setattr__(datatype, "origin_file", file_name)
        object.__setattr__(datatype, "origin_lib", library)


def _load_graphics(
    debug: Callable[[str], None],
    graphics_path: Path,
    *,
    name: str,
) -> tuple[GraphicsModel, SourceSnapshot]:
    debug(f"Parsing graphics: {graphics_path}")
    try:
        return parse_graphics_file_with_snapshot(graphics_path)
    except (OSError, UnicodeError, GraphicsParseError) as exc:
        raise PlanFailureError(
            "graphics",
            name,
            graphics_path,
            detail=str(exc),
            cause=exc,
        ) from exc
