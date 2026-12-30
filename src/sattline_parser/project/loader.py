"""Recursive project resolution: the orchestrator over four load phases.

A load has four phases with different failure modes, and each lives in its own
module:

:mod:`~sattline_parser.project.planner`
    Resolve names to artifacts and dependencies into post-order plans. No
    parsing, no registry.
:mod:`~sattline_parser.project.executor`
    Parse the planned bodies, in this process or in a worker pool. Owns the AST
    and incremental fragment cache reads, the picklable failure record, and the
    parent-side cache writes.
:mod:`~sattline_parser.project.assembler`
    Turn a parsed body into a ``SattLineProgram``: origin, diagnostics,
    companions, registry entry.
:mod:`~sattline_parser.project.scope`
    Validation scope and diagnostic aggregation over the assembled registry.

``ProjectLoader`` wires them together, owns the non-fatal load diagnostics, and
runs the three cross-phase invariants: registry post-order, module-type
recursion, and validation. Cache handles come from the shared or loader-created
load session. The optional semantic cache handle is driven by
:meth:`resolve` and :meth:`resolve_many`, which run the pre-ProjectIndex
declaration revision inventory consumer after assembly and before validation;
:meth:`resolve_shallow` bypasses semantic reuse entirely. The per-load
semantic counters are baseline deltas over the shared handle. ``resolve`` is
all or nothing: a missing or unparseable artifact raises, and the two
structural errors (a recursive sidecar chain and a self-instantiating module
type) are fatal in the same way. ``resolve_many`` shares the planning, parse,
and semantic-reuse pass over the union registry, then reports each target's
failure separately so healthy targets still load.

A ``ProjectLoader`` resolves one load. Discovery plans, parse outcomes, and the
registry are per-load state, so a second ``resolve()`` call raises rather than
doubling the plans over an existing registry. Construct another loader.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from sattline_parser.revisions import DeclarationRevisionInventory
from sattline_parser.validation.context import ValidationLoadContext

from . import parallel as _parallel
from .assembler import ProjectAssembler
from .ast_cache import FileASTCache
from .discovery import ProjectLookup, ordered_lookup_bases
from .errors import PlanFailureError, ProjectLoadError, clone_load_error
from .executor import ParseExecutor
from .formats import CompanionIndex
from .identity import UnitIdentity
from .load_revision import UnitReuseKind
from .load_session import ProjectLoadSession, validate_roots
from .load_stats import LoadStats, LoadStatsTracker
from .lookup_cache import FileLookupCache
from .models import (
    CacheInfo,
    LoadDiagnostic,
    LoadDiagnosticKind,
    LoadMode,
    LoadValidation,
    SattLineProgram,
)
from .plan import Plan
from .planner import ProjectPlanner, UnresolvedPlanDependency, read_dependency_declarations, read_dependency_names
from .revision_reuse import reuse_declaration_revisions, reuse_declaration_revisions_by_plan
from .scope import ProjectValidator
from .semantic_cache import UnitSemanticCache
from .shallow import ProjectUnresolvedFact, unresolved_fact_for_entry
from .source_proof import SourceSnapshot

__all__ = [
    "LoadedShallowTarget",
    "LoadedTarget",
    "ProjectLoader",
    "read_dependency_declarations",
    "read_dependency_names",
]


_EMPTY_SOURCE_SNAPSHOTS: Mapping[Path, SourceSnapshot] = MappingProxyType({})
_EMPTY_DECLARATION_REVISION_INVENTORIES: Mapping[str, DeclarationRevisionInventory] = MappingProxyType({})
_EMPTY_UNIT_REUSE_KINDS: Mapping[str, UnitReuseKind] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class LoadedTarget:
    """One successful target produced by :meth:`ProjectLoader.resolve_many`.

    The loader hands back the registry slice, the alias table, the scoped
    diagnostics, and the cache snapshot. ``SattLineProject`` turns it into the
    public result, so the loader never imports the project class.
    """

    programs: Mapping[str, SattLineProgram]
    identity_views: Mapping[str, str]
    diagnostics: tuple[LoadDiagnostic, ...]
    cache_info: CacheInfo
    load_stats: LoadStats
    #: Exact source proof of every artifact read for this target's closure.
    source_snapshots: Mapping[Path, SourceSnapshot] = _EMPTY_SOURCE_SNAPSHOTS
    #: Target-local public view key -> declaration revision inventory for this
    #: target's closure. Empty when semantic reuse is bypassed or a unit was
    #: skipped fail-closed. Keys are target-local view keys, which can differ
    #: from the union view for shared-casefold groups.
    declaration_revision_inventories: Mapping[str, DeclarationRevisionInventory] = (
        _EMPTY_DECLARATION_REVISION_INVENTORIES
    )
    #: Target-local public view key -> how the unit's body reached the registry.
    #: Empty when no executor outcome recorded reuse provenance.
    unit_reuse_kinds: Mapping[str, UnitReuseKind] = _EMPTY_UNIT_REUSE_KINDS


@dataclass(frozen=True, slots=True)
class LoadedShallowTarget:
    """One partial shallow resolution produced by :meth:`ProjectLoader.resolve_shallow`.

    ``programs`` holds the complete resolved subset: the target and the direct
    dependencies that were strictly loaded. ``unresolved`` holds every declared
    dependency beyond that set with its owner and shared outcome reason.
    """

    target: str
    programs: Mapping[str, SattLineProgram]
    identity_views: Mapping[str, str]
    unresolved: tuple[ProjectUnresolvedFact, ...]
    diagnostics: tuple[LoadDiagnostic, ...]
    cache_info: CacheInfo
    load_stats: LoadStats
    #: Exact source proof of every artifact read for the shallow subset.
    source_snapshots: Mapping[Path, SourceSnapshot] = _EMPTY_SOURCE_SNAPSHOTS
    #: Public view key -> how the unit's body reached the registry.
    unit_reuse_kinds: Mapping[str, UnitReuseKind] = _EMPTY_UNIT_REUSE_KINDS


class ProjectLoader:
    """Orchestrate one load: plan, parse, assemble, validate."""

    def __init__(
        self,
        *,
        roots: Sequence[Path],
        mode: LoadMode,
        debug: Callable[[str], None] | None,
        cache_dir: Path | None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        defer_validation: bool = False,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
        session: ProjectLoadSession | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
    ) -> None:
        # Validate the roots before constructing either cache, so a bad root is
        # reported as a root error instead of a cache side effect.
        validate_roots(roots)
        if session is not None:
            if (
                lookup is not None
                or companions is not None
                or lookup_cache is not None
                or ast_cache is not None
                or semantic_cache is not None
                or cache_dir is not None
            ):
                raise ValueError(
                    "session cannot be combined with lookup, companions, cache handle, or cache_dir arguments"
                )
            session.require_open()
            if ordered_lookup_bases(roots) != session.roots or mode is not session.mode or strict != session.strict:
                raise ValueError("session configuration does not match loader roots, mode, and strict")
            self._session = session
            self._owns_session = False
        else:
            self._session = ProjectLoadSession(
                roots,
                mode,
                strict=strict,
                cache_dir=cache_dir,
                lookup=lookup,
                companions=companions,
                lookup_cache=lookup_cache,
                ast_cache=ast_cache,
                semantic_cache=semantic_cache,
                debug=debug,
            )
            self._owns_session = True
        self._cache_dir = self._session.cache_dir
        self._secure_cache_dir = self._session.secure_cache_dir
        self._lookup_cache = self._session.lookup_cache
        self._ast_cache = self._session.ast_cache
        self._fragment_cache = self._session.fragment_cache
        self._semantic_cache = self._session.semantic_cache
        self._defer_validation = defer_validation
        self._load_graphics, self._load_distribution = load_graphics, load_distribution
        #: Plan key -> declaration revision inventory, filled by
        #: :meth:`resolve_many` for per-target closure filtering; and union
        #: public view key -> inventory for the project-attachment consumer.
        #: The plan key is stable across union and target-local views, unlike
        #: view keys which can differ for shared-casefold groups.
        #: :meth:`resolve_shallow` leaves all three empty: it bypasses semantic
        #: reuse entirely.
        (
            self._declaration_revision_inventories_by_plan,
            self._declaration_revision_inventories,
            self._unit_reuse_kinds,
        ) = (
            _EMPTY_DECLARATION_REVISION_INVENTORIES,
            _EMPTY_DECLARATION_REVISION_INVENTORIES,
            _EMPTY_UNIT_REUSE_KINDS,
        )
        lookup = self._session.lookup
        #: The parser logs a failure with its traceback. A plain load reports the
        #: problem once as a structured finding, so only a debug run asks for the
        #: parser's own log line and stack.
        log_failures = debug is not None
        self._validate = validate
        self._resolved = False
        self._phase = "discovery"
        self._diagnostic_phases: dict[LoadDiagnostic, str] = {}
        #: Non-fatal load findings, and the set that keeps them unique.
        self._diagnostics: list[LoadDiagnostic] = []
        self._diagnostic_set: set[LoadDiagnostic] = set()
        #: Extra spellings that reached a loaded unit: the spelling's folded
        #: language identity -> the project view key of the unit it reached. One
        #: body can be named twice, for example through a symlink, and every
        #: spelling a sidecar used must resolve back to the unit it named.
        self._identity_views: dict[str, str] = {}
        #: One lazy companion directory index shared by the planner's sidecar
        #: probe and the assembler's graphics and distribution roles.
        self._companions = self._session.companions
        #: Whether this loader was constructed while another load was resolving.
        #: A nested load parses in this process rather than starting a second pool.
        self._construction_depth = _parallel.loads_in_progress()
        self._nested = self._construction_depth > 0

        self._stats = LoadStatsTracker()
        self._final_cache_info: CacheInfo | None = None
        self._final_load_stats: LoadStats | None = None
        self._source_snapshots: Mapping[Path, SourceSnapshot] = MappingProxyType({})
        self._lookup_cache_baseline = (
            (self._lookup_cache.hits, self._lookup_cache.misses) if self._lookup_cache is not None else (0, 0)
        )
        self._semantic_cache_baseline = self._semantic_cache_totals()
        self._planner = ProjectPlanner(
            lookup=lookup,
            mode=mode,
            debug=debug,
            diagnose=self._diagnose,
            companions=self._companions,
            sidecar_cache=self._session.sidecar_cache,
            strict=strict,
            stats=self._stats,
        )
        #: Plan key -> the assembled unit. The public view keeps one unit per
        #: folded name; this registry keeps every resolved body.
        self._registry: dict[str, SattLineProgram] = {}
        self._validation_context = ValidationLoadContext()
        self._validator = ProjectValidator(
            validate=validate,
            registry=self._registry,
            resolved_dependencies=self._planner.resolved_dependencies,
            lookup_dependencies=self._planner.lookup_dependencies,
            dependency_entries=self._planner.dependency_entries,
            target_plan_keys=self._planner.target_plan_keys,
            validation_context=self._validation_context,
        )
        #: A batch load defers target-scoped validation until it has split the
        #: registry into per-target closures, so assembly computes only the
        #: always-on type-reference diagnostics.
        self._assembly_validator = (
            ProjectValidator(
                validate=LoadValidation.NONE,
                registry=self._registry,
                resolved_dependencies=self._planner.resolved_dependencies,
                lookup_dependencies=self._planner.lookup_dependencies,
                dependency_entries=self._planner.dependency_entries,
                target_plan_keys=set(),
                validation_context=self._validation_context,
            )
            if defer_validation
            else self._validator
        )
        self._assembler = ProjectAssembler(
            mode=mode,
            registry=self._registry,
            validator=self._assembly_validator,
            debug=debug,
            companions=self._companions,
            diagnose=self._diagnose,
            strict=strict,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
            stats=self._stats,
        )
        self._executor_mode = mode
        self._executor_workers = workers
        self._executor_log_failures = log_failures
        self._executor_debug = debug
        self._executor = self._make_executor(nested=self._nested)

    def _make_executor(self, *, nested: bool) -> ParseExecutor:
        """Build the parse executor for the current nesting and cache state.

        A disabled parent cache must not hand its directory to workers: the
        workers build fresh read-only handles, which could be enabled even when
        the parent handle was disabled, so serial and parallel loads would
        disagree about cache reads. An injected AST cache handle has no
        ``cache_dir`` on the session, so its validated private root (the parent
        of its ``file_ast`` store) is handed to workers instead. When the AST
        cache is disabled but the fragment cache remains enabled, the fragment
        cache root is handed to workers so both paths agree.
        """
        ast_cache = self._ast_cache
        fragment_cache = self._fragment_cache
        worker_cache_dir: Path | None = None
        if ast_cache is not None and ast_cache.enabled:
            worker_cache_dir = self._secure_cache_dir
            if worker_cache_dir is None:
                worker_cache_dir = ast_cache.cache_dir.parent
        elif fragment_cache is not None and fragment_cache.enabled:
            worker_cache_dir = fragment_cache.cache_dir.parent
        return ParseExecutor(
            mode=self._executor_mode,
            workers=self._executor_workers,
            log_failures=self._executor_log_failures,
            debug=self._executor_debug,
            ast_cache=self._ast_cache,
            fragment_cache=self._fragment_cache,
            secure_cache_dir=worker_cache_dir,
            pool_factory=_parallel.process_pool,
            nested=nested,
            stats=self._stats,
        )

    def _begin_load(self) -> None:
        """Reset per-load counters and bind the session's lookup and caches."""
        self._stats.reset()
        if self._lookup_cache is not None:
            self._lookup_cache_baseline = (self._lookup_cache.hits, self._lookup_cache.misses)
        else:
            self._lookup_cache_baseline = (0, 0)
        self._semantic_cache_baseline = self._semantic_cache_totals()
        self._session.bind_load(self._stats, self._diagnose)

    def _lookup_cache_counts(self) -> tuple[int, int]:
        if self._lookup_cache is None:
            return 0, 0
        baseline_hits, baseline_misses = self._lookup_cache_baseline
        return (self._lookup_cache.hits - baseline_hits, self._lookup_cache.misses - baseline_misses)

    def _semantic_cache_totals(self) -> tuple[int, int, int, int, int, int]:
        """The shared semantic handle's lifetime counters, or zeros when bypassed."""
        cache = self._semantic_cache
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

    def _semantic_cache_counts(self) -> tuple[int, int, int, int, int, int]:
        """This load's semantic cache activity as deltas over the shared handle.

        Like the lookup counters, the deltas keep a handle shared across loads
        reporting per-load values. :meth:`resolve` and :meth:`resolve_many`
        drive the handle through the declaration revision inventory consumer
        between this load's baseline and its snapshot; :meth:`resolve_shallow`
        leaves the counts at zero.
        """
        totals = self._semantic_cache_totals()
        baseline = self._semantic_cache_baseline
        return (
            totals[0] - baseline[0],
            totals[1] - baseline[1],
            totals[2] - baseline[2],
            totals[3] - baseline[3],
            totals[4] - baseline[4],
            totals[5] - baseline[5],
        )

    def _current_load_stats(self) -> LoadStats:
        lookup_hits, lookup_misses = self._lookup_cache_counts()
        self._stats.lookup_hits = lookup_hits
        self._stats.lookup_misses = lookup_misses
        (
            self._stats.semantic_hits,
            self._stats.semantic_misses,
            self._stats.semantic_saves,
            self._stats.semantic_corrupt_records,
            self._stats.semantic_version_mismatches,
            self._stats.semantic_stale_candidates,
        ) = self._semantic_cache_counts()
        return self._stats.snapshot()

    def _release_session(self) -> None:
        """Close an owned session or flush a borrowed one without failing cleanup.

        Cache cleanup is an optimisation: a handle flush or close failure must
        not turn a completed load into a load failure.
        """
        if self._owns_session:
            with contextlib.suppress(Exception):
                self._session.close()
        else:
            with contextlib.suppress(Exception):
                self._session.flush()

    def _finish_load(self) -> None:
        """Snapshot the load results, then close owned or flush borrowed caches."""
        self._final_cache_info = CacheInfo(
            enabled=self._session.cache_enabled,
            disabled_reason=self._session.disabled_cache_reason(),
            ast_hits=self._executor.ast_hits,
            ast_misses=self._executor.ast_misses,
            lookup_hits=self._lookup_cache_counts()[0],
            lookup_misses=self._lookup_cache_counts()[1],
        )
        self._final_load_stats = self._current_load_stats()
        self._release_session()

    def close(self) -> None:
        """Close owned cache handles or flush borrowed ones."""
        self._release_session()

    @property
    def session(self) -> ProjectLoadSession:
        """The shared or loader-owned load session."""
        return self._session

    @property
    def semantic_cache(self) -> UnitSemanticCache | None:
        """The attached semantic cache handle, when any.

        :meth:`resolve` and :meth:`resolve_many` drive the handle through the
        pre-ProjectIndex declaration revision inventory consumer;
        :meth:`resolve_shallow` never touches it. The per-load semantic
        counters in :attr:`load_stats` report the handle's activity as
        baseline deltas. ``None`` means bypass; an injected ``enabled=False``
        handle is an explicit bypass that never touches disk.
        """
        return self._semantic_cache

    def _reset_for_resolve(self) -> None:
        """Refresh per-resolve executor state before planning or parsing starts.

        Nesting is decided at resolve time from the current load depth, so a
        loader constructed before an outer load started is still recognised as
        nested when it is resolved inside that load.
        """
        nested = self._nested or _parallel.loads_in_progress() > self._construction_depth
        self._executor = self._make_executor(nested=nested)

    @property
    def diagnostics(self) -> tuple[LoadDiagnostic, ...]:
        """Non-fatal load findings, in discovery then assembly order."""
        return tuple(self._diagnostics)

    @property
    def validation_context(self) -> ValidationLoadContext:
        """The per-load validation context shared by every unit and target."""
        return self._validation_context

    @property
    def identity_views(self) -> Mapping[str, str]:
        """Every spelling that reached a loaded unit, as identity -> view key.

        Keys are the spelling's folded language identity, values are the project
        view key of the unit it reached. The mapping is filled by
        :meth:`resolve`.
        """
        return self._identity_views

    @property
    def cache_info(self) -> CacheInfo:
        """The cache configuration and the work this load did against it."""
        if self._final_cache_info is not None:
            return self._final_cache_info
        lookup_hits, lookup_misses = self._lookup_cache_counts()
        return CacheInfo(
            enabled=self._session.cache_enabled,
            disabled_reason=self._session.disabled_cache_reason(),
            ast_hits=self._executor.ast_hits,
            ast_misses=self._executor.ast_misses,
            lookup_hits=lookup_hits,
            lookup_misses=lookup_misses,
        )

    @property
    def load_stats(self) -> LoadStats:
        """Work counters and phase timings for this load."""
        if self._final_load_stats is not None:
            return self._final_load_stats
        return self._current_load_stats()

    @property
    def source_snapshots(self) -> Mapping[Path, SourceSnapshot]:
        """Exact source proof of every artifact read by the completed load."""
        return self._source_snapshots

    @property
    def declaration_revision_inventories(self) -> Mapping[str, DeclarationRevisionInventory]:
        """Union public view key -> declaration revision inventory for this load.

        Filled by :meth:`resolve` and :meth:`resolve_many` when a semantic
        cache handle is attached: each entry is either the stored record's
        inventory on a cache hit or the freshly derived inventory on a miss.
        For :meth:`resolve_many` the keys are union view keys over every
        successfully assembled unit; per-target slices with target-local view
        keys are on each :class:`LoadedTarget`. The mapping is empty when no
        semantic cache is attached, when the handle is disabled, and after
        :meth:`resolve_shallow`, which bypasses semantic reuse entirely. A
        dependent project-attachment consumer reads this mapping to attach
        inventories without building a ``ProjectIndex``.
        """
        return self._declaration_revision_inventories

    @property
    def unit_reuse_kinds(self) -> Mapping[str, UnitReuseKind]:
        """Union public view key -> how the unit's body reached the registry.

        Filled by :meth:`resolve`, :meth:`resolve_many`, and
        :meth:`resolve_shallow` from the executor outcomes after the registry
        is named. Each entry classifies the unit as served from the AST cache,
        assembled from cached fragments, or parsed fresh. For
        :meth:`resolve_many` the keys are union view keys; per-target slices
        with target-local view keys are on each :class:`LoadedTarget`.
        """
        return self._unit_reuse_kinds

    def _compute_unit_reuse_kinds(
        self,
        registry: Mapping[str, SattLineProgram],
        view_of_plan: Mapping[str, str],
    ) -> Mapping[str, UnitReuseKind]:
        """Classify each registry unit by how its body reached the load.

        Reads the executor outcomes keyed by plan key: an outcome with
        ``cached=True`` was served from the AST cache, an outcome with a
        fragment state was assembled incrementally from cached fragments, and
        any other successful outcome was parsed fresh. Plans absent from the
        outcomes (failed assembly in a batch resolve) are skipped. Returns a
        mapping from public view key to reuse kind.
        """
        kinds: dict[str, UnitReuseKind] = {}
        for plan_key in registry:
            view_key = view_of_plan.get(plan_key)
            if view_key is None:
                continue
            outcome = self._executor.outcomes.get(plan_key)
            if outcome is None:
                continue
            if outcome.cached:
                kinds[view_key] = UnitReuseKind.AST_CACHE
            elif outcome.fragment_state is not None:
                kinds[view_key] = UnitReuseKind.FRAGMENT_CACHE
            else:
                kinds[view_key] = UnitReuseKind.FRESH_PARSE
        return MappingProxyType(kinds)

    def _plan_source_snapshots(self, plan: Plan) -> tuple[SourceSnapshot, ...]:
        """Source proofs one planned unit contributed to the load."""
        snapshots: list[SourceSnapshot] = []
        outcome_snapshot = self._executor.outcomes[plan.key].snapshot
        if outcome_snapshot is not None:
            snapshots.append(outcome_snapshot)
        if plan.artifact.deps_snapshot is not None:
            snapshots.append(plan.artifact.deps_snapshot)
        snapshots.extend(self._assembler.snapshots_for(plan.key))
        return tuple(snapshots)

    def _proof_for(self, plan_keys: Iterable[str]) -> Mapping[Path, SourceSnapshot]:
        """Union the source proofs of the given plans, keyed by artifact path."""
        selected = set(plan_keys)
        proofs: dict[Path, SourceSnapshot] = {}
        for plan in self._planner.plans:
            if plan.key not in selected:
                continue
            for snapshot in self._plan_source_snapshots(plan):
                proofs[snapshot.path] = snapshot
        return MappingProxyType(proofs)

    def _diagnose(self, kind: LoadDiagnosticKind, program: str, detail: str, path: Path | None = None) -> None:
        diagnostic = LoadDiagnostic(kind=kind, program=program, detail=detail, path=path)
        if diagnostic in self._diagnostic_set:
            return
        self._diagnostics.append(diagnostic)
        self._diagnostic_set.add(diagnostic)
        self._diagnostic_phases[diagnostic] = self._phase

    def resolve(self, targets: Sequence[str]) -> dict[str, SattLineProgram]:
        """Load every target and its dependencies; return the folded registry."""
        if self._resolved:
            raise RuntimeError("this ProjectLoader has already resolved a load; construct another loader")
        if self._defer_validation:
            raise RuntimeError("this ProjectLoader defers validation; use resolve_many for a batch load")
        self._resolved = True
        self._reset_for_resolve()
        self._begin_load()
        try:
            with _parallel.load_in_progress():
                self._phase = "discovery"
                with self._stats.timed_phase("discovery"):
                    self._planner.resolve(targets)
                self._phase = "assembly"
                with self._stats.timed_phase("parse"):
                    outcomes = self._executor.parse(self._planner.plans)
                with self._stats.timed_phase("assembly"):
                    self._assembler.assemble(self._planner.plans, outcomes=outcomes)
                    self._assert_registry_post_order()
                    _, view_of_plan = self._name_registry(self._registry)
                    self._declaration_revision_inventories = reuse_declaration_revisions(
                        cache=self._semantic_cache,
                        plans=self._planner.plans,
                        outcomes=outcomes,
                        planner=self._planner,
                        assembler=self._assembler,
                        registry=self._registry,
                        view_of_plan=view_of_plan,
                        mode=self._session.mode,
                        strict=self._session.strict,
                        load_graphics=self._load_graphics,
                        load_distribution=self._load_distribution,
                        stats=self._stats,
                    )
                with self._stats.timed_phase("validation"):
                    self._validator.assert_no_moduletype_cycles()
                    if self._validate is LoadValidation.INVOKED:
                        self._validator.validate_invoked()
                # Validation replaces registry entries with copies that carry
                # the appended diagnostics, so the public registry is rebuilt
                # from the updated registry under the same view keys.
                programs = {view_of_plan[key]: self._registry[key] for key in self._registry}
                self._identity_views = self._identity_view_registry(self._registry, view_of_plan)
                self._source_snapshots = self._proof_for(plan.key for plan in self._planner.plans)
                self._unit_reuse_kinds = self._compute_unit_reuse_kinds(self._registry, view_of_plan)
                return programs
        finally:
            self._finish_load()

    def resolve_shallow(self, target: str) -> LoadedShallowTarget:
        """Load *target* and its direct dependencies only.

        The target and every direct dependency it declares follow the ordinary
        strict discovery, parse, assembly, and validation rules. Declared
        dependencies of those direct dependencies that lie beyond that directly
        needed set are recorded as unresolved facts and never opened, read, or
        parsed. Type-reference unknown-name diagnostics for a direct dependency
        with skipped providers are withheld because the skipped scope explains
        the gap explicitly.
        """
        if self._resolved:
            raise RuntimeError("this ProjectLoader has already resolved a load; construct another loader")
        if self._defer_validation:
            raise RuntimeError("this ProjectLoader defers validation; use resolve_many for a batch load")
        self._resolved = True
        self._reset_for_resolve()
        self._begin_load()
        try:
            with _parallel.load_in_progress():
                self._phase = "discovery"
                with self._stats.timed_phase("discovery"):
                    self._planner.resolve_shallow(target)
                partial_keys = frozenset(item.owner_key for item in self._planner.unresolved_dependencies)
                self._validator.set_partial_plan_keys(partial_keys)
                self._phase = "assembly"
                with self._stats.timed_phase("parse"):
                    outcomes = self._executor.parse(self._planner.plans)
                with self._stats.timed_phase("assembly"):
                    self._assembler.assemble(self._planner.plans, outcomes=outcomes)
                    self._assert_registry_post_order()
                with self._stats.timed_phase("validation"):
                    self._validator.assert_no_moduletype_cycles()
                    if self._validate is LoadValidation.INVOKED:
                        self._validator.validate_invoked()
                programs, view_of_plan = self._name_registry(self._registry)
                identity_views = self._identity_view_registry(self._registry, view_of_plan)
                unresolved = tuple(self._build_unresolved(item) for item in self._planner.unresolved_dependencies)
                source_snapshots = self._proof_for(plan.key for plan in self._planner.plans)
                self._source_snapshots = source_snapshots
                unit_reuse_kinds = self._compute_unit_reuse_kinds(self._registry, view_of_plan)
                self._unit_reuse_kinds = unit_reuse_kinds
                return LoadedShallowTarget(
                    target=target,
                    programs=programs,
                    identity_views=identity_views,
                    unresolved=unresolved,
                    diagnostics=self.diagnostics,
                    cache_info=self.cache_info,
                    load_stats=self._current_load_stats(),
                    source_snapshots=source_snapshots,
                    unit_reuse_kinds=unit_reuse_kinds,
                )
        finally:
            self._finish_load()

    def _build_unresolved(self, item: UnresolvedPlanDependency) -> ProjectUnresolvedFact:
        """Build one unresolved fact against its loaded owning program."""
        return unresolved_fact_for_entry(self._registry[item.owner_key], item.entry)

    def resolve_many(self, targets: Sequence[str]) -> tuple[dict[str, LoadedTarget], dict[str, ProjectLoadError]]:
        """Load targets independently while sharing every closure that succeeds.

        Discovery and parsing run once for the union of the targets. A target
        whose own closure contains a failed artifact reports that error and is
        left out of the successful results. The registry, parse outcomes, and
        cache work of the healthy targets are shared, so a dependency common to
        several targets is planned and parsed once.

        Each successful target carries a registry slice over its own closure
        only, with scoped validation applied against that target alone, so
        another target's findings cannot leak into its diagnostics.
        """
        if self._resolved:
            raise RuntimeError("this ProjectLoader has already resolved a load; construct another loader")
        if not self._defer_validation:
            raise RuntimeError("resolve_many requires a loader constructed with defer_validation=True")
        self._resolved = True
        self._reset_for_resolve()
        self._begin_load()
        loaded: dict[str, LoadedTarget] = {}
        failures: dict[str, ProjectLoadError] = {}
        try:
            with _parallel.load_in_progress():
                self._phase = "discovery"
                with self._stats.timed_phase("discovery"):
                    try:
                        successes, planning_failures = self._planner.resolve_many(targets)
                    except ProjectLoadError as exc:
                        return loaded, {target: clone_load_error(exc) for target in targets}
                failures.update(planning_failures)
                self._phase = "assembly"
                with self._stats.timed_phase("parse"):
                    outcomes = self._executor.parse(self._planner.plans)
                with self._stats.timed_phase("assembly"):
                    assembly_failures = self._assembler.assemble_collecting(self._planner.plans, outcomes=outcomes)
                    self._assert_registry_post_order()
                    # Run the by-plan consumer once over the union registry
                    # before per-target validation. Successfully assembled
                    # units only: failed plans are absent from the registry,
                    # and their dependents are skipped fail-closed through the
                    # incomplete-closure check inside the consumer.
                    _, union_view_of_plan = self._name_registry(self._registry)
                    self._declaration_revision_inventories_by_plan = reuse_declaration_revisions_by_plan(
                        cache=self._semantic_cache,
                        plans=self._planner.plans,
                        outcomes=outcomes,
                        planner=self._planner,
                        assembler=self._assembler,
                        registry=self._registry,
                        view_of_plan=union_view_of_plan,
                        mode=self._session.mode,
                        strict=self._session.strict,
                        load_graphics=self._load_graphics,
                        load_distribution=self._load_distribution,
                        stats=self._stats,
                    )
                    self._declaration_revision_inventories = MappingProxyType(
                        {
                            union_view_of_plan[plan_key]: inventory
                            for plan_key, inventory in self._declaration_revision_inventories_by_plan.items()
                            if plan_key in union_view_of_plan
                        }
                    )
                    self._unit_reuse_kinds = self._compute_unit_reuse_kinds(self._registry, union_view_of_plan)
                for target, target_key in successes.items():
                    closure = self._closure(target_key)
                    failure = self._closure_failure(target, target_key, closure, assembly_failures)
                    if failure is not None:
                        failures[target] = failure
                        continue
                    success = self._target_loaded(target_key, closure)
                    if isinstance(success, ProjectLoadError):
                        failures[target] = success
                    else:
                        loaded[target] = success
                final_stats = self._current_load_stats()
                loaded = {target: replace(item, load_stats=final_stats) for target, item in loaded.items()}
                combined: dict[Path, SourceSnapshot] = {}
                for item in loaded.values():
                    combined.update(item.source_snapshots)
                self._source_snapshots = MappingProxyType(combined)
                return loaded, failures
        finally:
            self._finish_load()

    def _closure(self, key: str) -> frozenset[str]:
        """Plan keys of *key* and every unit it reaches through resolved deps."""
        seen: set[str] = set()
        pending = [key]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            pending.extend(self._planner.resolved_dependencies.get(current, ()))
        return frozenset(seen)

    def _preorder(self, root_key: str, closure: frozenset[str]) -> tuple[str, ...]:
        """Plan keys of *closure* in root-first dependency traversal order."""
        order: list[str] = []
        seen: set[str] = set()
        stack = [root_key]
        while stack:
            key = stack.pop()
            if key in seen or key not in closure:
                continue
            seen.add(key)
            order.append(key)
            for dependency in reversed(self._planner.resolved_dependencies.get(key, ())):
                stack.append(dependency)
        return tuple(order)

    def _requester_key(self, target_key: str, closure: frozenset[str], failed_key: str) -> str:
        """The plan in *closure* whose dependency edge first reaches *failed_key*."""
        for key in self._preorder(target_key, closure):
            if failed_key in self._planner.resolved_dependencies.get(key, ()):
                return key
        return target_key

    def _closure_failure(
        self,
        target: str,
        target_key: str,
        closure: frozenset[str],
        failures: Mapping[str, PlanFailureError | ProjectLoadError],
    ) -> ProjectLoadError | None:
        """Build one target's error from the first failed plan in its closure."""
        del target
        plans_by_key = {plan.key: plan for plan in self._planner.plans}
        for plan in self._planner.plans:
            if plan.key not in closure or plan.key not in failures:
                continue
            blocker = failures[plan.key]
            if not isinstance(blocker, PlanFailureError):
                return clone_load_error(blocker)
            if plan.key == target_key:
                program = plan.name
                dependency = None
            else:
                requester_key = self._requester_key(target_key, closure, plan.key)
                requester = plans_by_key.get(requester_key, plan)
                program = requester.name
                entry = self._planner.dependency_entries.get(requester_key, {}).get(plan.key)
                dependency = entry.logical_name if entry is not None else plan.name
            return blocker.to_error(program=program, dependency=dependency)
        return None

    def _target_loaded(self, target_key: str, closure: frozenset[str]) -> LoadedTarget | ProjectLoadError:
        """Build one successful target's registry slice from its own closure."""
        plan_order = [plan.key for plan in self._planner.plans if plan.key in closure]
        registry = {key: self._registry[key] for key in plan_order}
        resolved_dependencies = {
            key: tuple(dependency for dependency in self._planner.resolved_dependencies[key] if dependency in closure)
            for key in registry
        }
        lookup_dependencies = {
            key: tuple(
                dependency for dependency in self._planner.lookup_dependencies.get(key, ()) if dependency in closure
            )
            for key in registry
        }
        dependency_entries = {
            key: {
                owner: entry
                for owner, entry in self._planner.dependency_entries.get(key, {}).items()
                if owner in closure
            }
            for key in registry
        }
        validator = ProjectValidator(
            validate=self._validate,
            registry=registry,
            resolved_dependencies=resolved_dependencies,
            lookup_dependencies=lookup_dependencies,
            dependency_entries=dependency_entries,
            target_plan_keys={target_key},
            validation_context=self._validation_context,
        )
        started = time.perf_counter()
        try:
            validator.assert_no_moduletype_cycles()
            validator.apply_scope()
        except ProjectLoadError as exc:
            return exc
        finally:
            self._stats.validation_seconds += time.perf_counter() - started
        programs, view_of_plan = self._name_registry(registry)
        # Map only this closure's plan keys through the by-plan inventories
        # into target-local view keys. The plan key is stable across union and
        # target-local views; the view key is not, because a shared-casefold
        # group that collides in the union view may be unambiguous inside one
        # target's closure.
        target_inventories: dict[str, DeclarationRevisionInventory] = {}
        for plan_key, view_key in view_of_plan.items():
            inventory = self._declaration_revision_inventories_by_plan.get(plan_key)
            if inventory is not None:
                target_inventories[view_key] = inventory
        target_reuse_kinds = self._compute_unit_reuse_kinds(registry, view_of_plan)
        return LoadedTarget(
            programs=programs,
            identity_views=self._identity_view_registry(registry, view_of_plan),
            diagnostics=self._diagnostics_for(closure, target_key),
            cache_info=self.cache_info,
            load_stats=self._current_load_stats(),
            source_snapshots=self._proof_for(closure),
            declaration_revision_inventories=MappingProxyType(target_inventories),
            unit_reuse_kinds=target_reuse_kinds,
        )

    def _diagnostics_for(self, closure: frozenset[str], target_key: str) -> tuple[LoadDiagnostic, ...]:
        """Load findings that belong to *closure*, plus skipped-file findings.

        A finding about a loaded unit is included only for a target whose
        closure holds that unit. Emission is grouped by owning plan so shared
        dependency findings appear in a deterministic order independent of which
        target caused the dependency to be discovered.
        """
        closure_identities = {UnitIdentity.of(self._registry[key].name).key for key in closure}
        plan_by_identity: dict[str, str] = {}
        for key in closure:
            plan_by_identity[UnitIdentity.of(self._registry[key].name).key] = key
        for spelling, plan_key in self._planner.resolved_names.values():
            if plan_key in closure:
                closure_identities.add(UnitIdentity.of(spelling).key)
                plan_by_identity.setdefault(UnitIdentity.of(spelling).key, plan_key)
        preorder_rank = {key: rank for rank, key in enumerate(self._preorder(target_key, closure))}
        postorder_rank = {plan.key: rank for rank, plan in enumerate(self._planner.plans) if plan.key in closure}
        entries: list[tuple[tuple[int, int, int], LoadDiagnostic]] = []
        for sequence, diagnostic in enumerate(self._diagnostics):
            if diagnostic.kind is LoadDiagnosticKind.SKIPPED_FILE:
                owner = None
            else:
                identity = UnitIdentity.of(diagnostic.program).key
                if identity not in closure_identities:
                    continue
                owner = plan_by_identity.get(identity)
            phase = self._diagnostic_phases.get(diagnostic, "discovery")
            if phase == "discovery":
                owner_rank = -1 if owner is None else preorder_rank.get(owner, len(preorder_rank))
                sort_key = (0, owner_rank, sequence)
            else:
                owner_rank = -1 if owner is None else postorder_rank.get(owner, len(postorder_rank))
                sort_key = (1, owner_rank, sequence)
            entries.append((sort_key, diagnostic))
        entries.sort(key=lambda item: item[0])
        return tuple(diagnostic for _sort_key, diagnostic in entries)

    def _name_registry(
        self, registry: Mapping[str, SattLineProgram]
    ) -> tuple[dict[str, SattLineProgram], dict[str, str]]:
        """The public registry and the view key of every plan.

        One unit per ``str.casefold`` key. The key is the project view's own
        canonical spelling, and ``SattLineProject`` looks up by the same rule.

        Two units can share that key even though the language keeps them apart,
        for example ``Straße`` and ``STRASSE``. The casefold key then names no
        single unit, so every unit in that group is keyed by its language
        identity (:func:`~sattline_parser.names.fold_identifier`) instead. That
        identity is unique among the loaded units, so both stay addressable and a
        declared dependency on either one round-trips through ``get``. The
        planner has already reported the pair as a folded-name collision.
        """
        shared: dict[str, int] = {}
        for program in registry.values():
            key = program.name.casefold()
            shared[key] = shared.get(key, 0) + 1
        named: dict[str, SattLineProgram] = {}
        view_of_plan: dict[str, str] = {}
        for plan_key, program in registry.items():
            view = program.name.casefold()
            if shared[view] > 1:
                view = UnitIdentity.of(program.name).key
            named[view] = program
            view_of_plan[plan_key] = view
        return named, view_of_plan

    def _identity_view_registry(
        self, registry: Mapping[str, SattLineProgram], view_of_plan: Mapping[str, str]
    ) -> dict[str, str]:
        """Every spelling that reached a unit in the view, as identity -> view.

        A sidecar may name one body twice, for example directly and through a
        symlink. The body is planned once, so the second spelling would otherwise
        disappear and ``dependencies_of`` could return a name ``get`` cannot
        resolve. The unit's own name is registered from the registry, so a unit
        in a shared casefold group is reachable under its language identity.
        """
        views: dict[str, str] = {}
        for plan_key, program in registry.items():
            views.setdefault(UnitIdentity.of(program.name).key, view_of_plan[plan_key])
        for spelling, plan_key in self._planner.resolved_names.values():
            if plan_key in view_of_plan:
                views.setdefault(UnitIdentity.of(spelling).key, view_of_plan[plan_key])
        return views

    def _assert_registry_post_order(self) -> None:
        """Assert that every loaded dependency precedes its consumer."""
        seen: set[str] = set()
        for key, program in self._registry.items():
            for dependency_key in self._planner.resolved_dependencies.get(key, ()):
                if dependency_key in self._registry and dependency_key not in seen:
                    dependency_name = self._registry[dependency_key].name
                    raise RuntimeError(
                        f"loader registry is not in post-order: {program.name!r} precedes dependency {dependency_name!r}"
                    )
            seen.add(key)
