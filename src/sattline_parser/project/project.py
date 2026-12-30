"""SattLineProject: the loaded, resolved view of a SattLine artifact set.

``load`` walks the whole tree: file discovery, recursive dependency resolution,
and ``.g`` / ``.y`` graphics companion parsing through the project loader. The
public ``from_programs`` builder covers tests and consumers that already hold
parsed programs.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import cast

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.freeze import copy_frozen_ast, freeze_ast
from sattline_parser.revisions import DeclarationRevisionInventory
from sattline_parser.validation.context import ValidationLoadContext

from ._cycles import dependency_cycles
from .ast_cache import FileASTCache
from .discovery import ProjectLookup
from .errors import ProjectLoadError, clone_load_error
from .formats import CompanionIndex
from .identity import UnitIdentity
from .index import ProjectIndex
from .instance_scope import ConcreteInstanceScopes
from .instantiation import ModuleInstantiationGraph
from .load_revision import (
    LoadReuseReport,
    ProjectLoadRevision,
    UnitReuseEntry,
    UnitReuseKind,
    compute_project_load_revision,
)
from .load_session import ProjectLoadSession
from .load_stats import LoadStats
from .loader import ProjectLoader
from .lookup_cache import FileLookupCache
from .models import (
    CacheDisabledReason,
    CacheInfo,
    DependencyGraph,
    LoadDiagnostic,
    LoadMode,
    LoadValidation,
    SattLineProgram,
    TargetLoadResult,
)
from .reachability import invoked_moduletypes as _invoked_moduletypes
from .resolution import dependency_entries_from_programs, lookup_dependencies_from_programs, moduletype_resolver
from .semantic_cache import UnitSemanticCache
from .semantic_facts import SemanticFacts
from .shallow import ShallowLoadResult
from .snapshot_keys import SnapshotProofState
from .source_proof import SourceSnapshot
from .storage import ResolvedParameterBinding, StorageBudget, StorageExpansionScope
from .targets import DefaultTargetSet, SourceDiscoveryScope, discover_targets, source_discovery_scope


class SattLineProject:
    """Owns the resolved program registry and the derived dependency graph.

    Program names use canonical (casefolded) identities internally, giving
    case-insensitive lookup while preserving the caller's original spelling in
    each ``SattLineProgram.name``. A casefolded key is only a view key, and a
    name the language keeps apart from the stored spelling, such as ``STRASSE``
    beside ``Straße``, is not resolved by it: each unit is resolved by its own
    language identity. When two loaded units share one casefold key, the key
    names no single unit and both are keyed by their language identities, so both
    stay addressable and neither answers for the other.
    """

    def __init__(self) -> None:
        self._programs: dict[str, SattLineProgram] = {}
        #: Folded language identity of every spelling that reached a loaded unit
        #: -> that unit's view key.
        self._identity_views: dict[str, str] = {}
        self._diagnostics: tuple[LoadDiagnostic, ...] = ()
        self._index: ProjectIndex | None = None
        self._validation_context: ValidationLoadContext | None = None
        self._cache_info = CacheInfo(enabled=False, disabled_reason=CacheDisabledReason.NOT_CONFIGURED)
        self._load_stats = LoadStats()
        self._source_scope: SourceDiscoveryScope | None = None
        self._source_snapshots: Mapping[Path, SourceSnapshot] = MappingProxyType({})
        self._declaration_revision_inventories: Mapping[str, DeclarationRevisionInventory] = MappingProxyType({})
        self._unit_reuse_kinds: Mapping[str, UnitReuseKind] = MappingProxyType({})

    def _attach(
        self,
        programs: Mapping[str, SattLineProgram],
        *,
        copy_ast: bool,
        identity_views: Mapping[str, str] | None = None,
        validation_context: ValidationLoadContext | None = None,
        source_snapshots: Mapping[Path, SourceSnapshot] | None = None,
        declaration_revision_inventories: Mapping[str, DeclarationRevisionInventory] | None = None,
        unit_reuse_kinds: Mapping[str, UnitReuseKind] | None = None,
    ) -> float:
        """Install the registry as an immutable snapshot.

        ``load`` owns the trees the loader produced, so it freezes them in
        place. ``from_programs`` receives trees the caller still owns, so it
        copies first. The copy is built and frozen in one iterative pass, so a
        tree at the depth the parser accepts is copied without growing the
        Python call stack. ``declaration_revision_inventories`` records the
        load-time declaration revision inventory of each public view key beside
        the source snapshots; paths that bypass semantic reuse leave it empty.
        ``unit_reuse_kinds`` records how each public view key's body reached
        the registry (AST cache, fragment cache, or fresh parse); paths without
        loader provenance leave it empty. Only keys that name an attached unit
        are kept, so a broader supplied mapping cannot leak extra-target or
        stale-view recordings into the project. Returns the measured freeze
        time in seconds.
        """
        started = time.perf_counter()
        registry: dict[str, SattLineProgram] = {}
        for key, program in programs.items():
            code = copy_frozen_ast(program.code) if copy_ast else freeze_ast(program.code)
            registry[key] = program.with_code(cast(BasePicture, code))
        self._programs = registry
        self._identity_views = {UnitIdentity.of(program.name).key: key for key, program in registry.items()}
        for identity, view in (identity_views or {}).items():
            self._identity_views.setdefault(identity, view)
        self._validation_context = validation_context
        self._source_snapshots = MappingProxyType(dict(source_snapshots or {}))
        self._declaration_revision_inventories = MappingProxyType(
            {key: inventory for key, inventory in (declaration_revision_inventories or {}).items() if key in registry}
        )
        self._unit_reuse_kinds = MappingProxyType(
            {key: kind for key, kind in (unit_reuse_kinds or {}).items() if key in registry}
        )
        return time.perf_counter() - started

    @classmethod
    def from_programs(cls, programs: Mapping[str, SattLineProgram]) -> SattLineProject:
        """Build a project directly from a name-to-program mapping.

        For a consumer that already holds parsed programs, or a test that wants
        to exercise the graph views without a filesystem. Each mapping key must
        be the program's own name, compared case-insensitively, because the
        project keys programs by folded name. A key that disagrees with
        ``program.name``, or two keys that fold together, raise ``ValueError``.
        Unlike ``load``, this path does not reject a cycle, which is what makes
        ``cycles`` useful.
        """
        project = cls()
        registry: dict[str, SattLineProgram] = {}
        for key, program in programs.items():
            canonical = key.casefold()
            if canonical != program.name.casefold():
                raise ValueError(f"mapping key {key!r} does not match program name {program.name!r}")
            if canonical in registry:
                raise ValueError(f"two mapping keys fold to {canonical!r}")
            registry[canonical] = program
        project._attach(registry, copy_ast=True)
        return project

    @classmethod
    def combine(cls, projects: Sequence[SattLineProject]) -> SattLineProject:
        """Build one snapshot over already loaded projects without copying ASTs.

        Every source project must already hold frozen ASTs, as returned by the
        parser loaders. Units with the same folded language identity are kept
        once, with the earliest project in the sequence winning. Language-distinct
        units that share a ``str.casefold`` key both remain addressable and use
        their language identities as view keys, matching a single loaded project.
        """
        selected: list[SattLineProgram] = []
        seen_identities: set[str] = set()
        for project in projects:
            for program in project.programs().values():
                identity = UnitIdentity.of(program.name).key
                if identity in seen_identities:
                    continue
                seen_identities.add(identity)
                selected.append(program)
        shared_casefold: dict[str, int] = {}
        for program in selected:
            folded = program.name.casefold()
            shared_casefold[folded] = shared_casefold.get(folded, 0) + 1
        registry: dict[str, SattLineProgram] = {}
        view_by_identity: dict[str, str] = {}
        for program in selected:
            identity = UnitIdentity.of(program.name).key
            view = identity if shared_casefold[program.name.casefold()] > 1 else program.name.casefold()
            registry[view] = program
            view_by_identity[identity] = view
        identity_views: dict[str, str] = {}
        for project in projects:
            for identity, old_view in project._identity_views.items():
                program = project._programs[old_view]
                identity_views.setdefault(identity, view_by_identity[UnitIdentity.of(program.name).key])
        combined = cls()
        merged_snapshots: dict[Path, SourceSnapshot] = {}
        for project in projects:
            for path, snapshot in project.source_snapshots.items():
                merged_snapshots.setdefault(path, snapshot)
        combined._attach(
            registry,
            copy_ast=False,
            identity_views=identity_views,
            source_snapshots=merged_snapshots,
        )
        return combined

    @classmethod
    def load(
        cls,
        roots: Sequence[Path],
        mode: LoadMode,
        targets: Sequence[str] | None = None,
        *,
        debug: Callable[[str], None] | None = None,
        cache_dir: Path | None = None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
        session: ProjectLoadSession | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
    ) -> SattLineProject:
        """Load a project from ``roots`` plus ``targets``.

        ``targets`` defaults to the default direct-root target set discovered
        under ``roots`` with the same mode and strictness. A target sequence
        produced by :func:`discover_targets` keeps that default discovery scope;
        any other explicit sequence limits the retained scope to those target
        names. The project retains this discovery scope for session freshness.

        Every scope checks type-reference bindings in all loaded files.
        ``validate`` defaults to :attr:`LoadValidation.INVOKED`: additional
        checks cover each target and the dependency module types it invokes.

        Each target is resolved through ``roots`` in the caller's order, its
        ``.l`` / ``.z`` dependency file (when present) is read, and the whole
        dependency closure is planned before the target itself is loaded. The
        path holds one library per name: a root whose directory name repeats an
        earlier root is shadowed and never searched, so a unit only it holds is
        not found. When two effective roots hold a same-named unit, the body in
        the earlier root is the one loaded, and the later body is never planned,
        parsed, or validated. When a code file has a ``.g`` / ``.y`` sibling,
        the companion is parsed into the program's graphics model. A name resolves to a body
        only when it matches under the language name table, so one name reaches
        one body and each body is visited and parsed once; every spelling that
        reached a body stays a name for it. A missing or unparseable artifact
        fails the whole load, so a project is either complete or not returned. A
        recursive sidecar chain or a module type that instantiates itself is a
        structural error too.

        ``validate=INVOKED`` (default) validates each target in full while a
        dependency file contributes only the module types the target invokes,
        transitively, beyond the always-on type-reference checks.
        ``validate=FULL`` validates every loaded program. ``validate=NONE``
        runs only type-reference binding checks.

        ``cache_dir`` optionally enables the parser-owned lookup and AST caches
        so repeated loads skip re-discovery and re-parsing. Injected cache
        handles via ``session=``, ``lookup_cache=``, or ``ast_cache=`` enable
        those handles without ``cache_dir``. When neither ``cache_dir`` nor
        cache handles are supplied, the project layer reads and writes neither
        project cache and shares no project cache state; the separate compiled
        Lark grammar cache may still be written.

        ``semantic_cache`` injects a borrowed
        :class:`~sattline_parser.project.semantic_cache.UnitSemanticCache`
        handle that a later analysis consumer can drive during the load; the
        load itself performs no semantic cache reads or writes, and the
        per-load semantic counters in :attr:`load_stats` report the handle's
        activity as deltas. An injected ``enabled=False`` handle is an explicit
        bypass that never touches disk, and no ``cache_dir`` with no injected
        handle means no semantic cache. Semantic enablement is separate from
        :attr:`cache_info`, which describes the lookup and AST caches only.

        ``workers`` parses program bodies in that many processes. Discovery
        resolves every artifact first, so the closure is complete before any
        parse starts and the result is identical at any worker count; only the
        time changes. ``1`` keeps the load in the calling process.

        ``strict`` keeps the default fallback policy: official selection
        accepts only ``.x`` and draft selection prefers ``.s`` with its
        existing one-way fallback handled by the selection policy. With
        ``strict=False`` source selection falls back in both directions, so
        official mode may select a ``.s`` body when no ``.x`` exists. Strict
        loading also reports a missing graphics companion; missing distribution
        companions are always tolerated.

        ``load_graphics`` and ``load_distribution`` select whether companion
        contents are read and parsed after their paths are resolved for the
        program format records and diagnostics. With ``False`` the parsed
        companion model stays ``None`` even when a paired companion exists; a
        caller that never inspects companion data can skip that work. Both
        default to ``True``, so an unusable companion still fails the load.
        """
        default_targets = targets is None or isinstance(targets, DefaultTargetSet)
        selected = discover_targets(roots, mode=mode, strict=strict) if targets is None else targets
        loader = ProjectLoader(
            roots=roots,
            mode=mode,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate,
            workers=workers,
            strict=strict,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
            session=session,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
            semantic_cache=semantic_cache,
        )
        program_registry = loader.resolve(selected)
        project = cls()
        freeze_seconds = project._attach(
            program_registry,
            copy_ast=False,
            identity_views=loader.identity_views,
            validation_context=loader.validation_context,
            source_snapshots=loader.source_snapshots,
            declaration_revision_inventories=loader.declaration_revision_inventories,
            unit_reuse_kinds=loader.unit_reuse_kinds,
        )
        project._diagnostics = loader.diagnostics
        project._cache_info = loader.cache_info
        base_stats = loader.load_stats
        project._load_stats = replace(base_stats, freeze_seconds=base_stats.freeze_seconds + freeze_seconds)
        project._source_scope = source_discovery_scope(
            roots,
            mode=mode,
            strict=strict,
            targets=selected,
            default_targets=default_targets,
        )
        return project

    @classmethod
    def load_shallow(
        cls,
        roots: Sequence[Path],
        mode: LoadMode,
        target: str,
        *,
        debug: Callable[[str], None] | None = None,
        cache_dir: Path | None = None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        strict: bool = True,
        session: ProjectLoadSession | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
    ) -> ShallowLoadResult:
        """Load one target and only the definitions directly needed by it.

        The target and its effective direct dependencies are strict-loaded and
        validated normally. Declared dependencies beyond that directly needed
        set are not resolved or opened; each becomes an explicit
        :class:`~sattline_parser.project.ProjectUnresolvedFact` on the returned
        partial :class:`~sattline_parser.project.ShallowLoadResult`. The result
        always reports ``complete=False`` and ``partial=True`` and never
        masquerades as a complete project. Use :meth:`load` for the ordinary
        all-or-nothing transitive closure. ``semantic_cache`` has the same
        meaning as in :meth:`load`.
        """
        loader = ProjectLoader(
            roots=roots,
            mode=mode,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate,
            workers=workers,
            strict=strict,
            session=session,
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            ast_cache=ast_cache,
            semantic_cache=semantic_cache,
        )
        loaded = loader.resolve_shallow(target)
        project = cls()
        freeze_seconds = project._attach(
            loaded.programs,
            copy_ast=False,
            identity_views=loaded.identity_views,
            validation_context=loader.validation_context,
            source_snapshots=loaded.source_snapshots,
            unit_reuse_kinds=loaded.unit_reuse_kinds,
        )
        project._diagnostics = loaded.diagnostics
        project._cache_info = loaded.cache_info
        project._load_stats = replace(
            loaded.load_stats,
            freeze_seconds=loaded.load_stats.freeze_seconds + freeze_seconds,
        )
        project._source_scope = source_discovery_scope(
            roots,
            mode=mode,
            strict=strict,
            targets=(target,),
            default_targets=False,
        )
        return ShallowLoadResult(target=target, project=project, unresolved=loaded.unresolved)

    @classmethod
    def load_many(
        cls,
        roots: Sequence[Path],
        mode: LoadMode,
        targets: Sequence[str] | None = None,
        *,
        debug: Callable[[str], None] | None = None,
        cache_dir: Path | None = None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
        session: ProjectLoadSession | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
    ) -> dict[str, TargetLoadResult]:
        """Load several targets, keeping the ones that succeed.

        Unlike :meth:`load`, one target's missing or unparseable artifact does
        not fail the others. Discovery and parsing are shared: a dependency
        common to several targets is planned, parsed, and cached once, and each
        successful target receives a project over its own complete closure.
        A target whose closure contains a failure reports that error in
        ``TargetLoadResult.error`` instead.

        The result is keyed by the target spelling the caller supplied. Each
        successful project has its own diagnostics, scoped to its closure, and
        its own validation scope, so another target's findings cannot leak in.
        A skipped-file finding belongs to no loaded unit and is reported for
        every target. :meth:`load` keeps its all-or-nothing contract for callers
        that require one complete dependency closure.

        ``cache_dir``, ``validate``, ``workers``, ``debug``, ``strict``,
        ``load_graphics``, ``load_distribution``, and ``semantic_cache`` have
        the same meaning as in :meth:`load`, including the optional default
        target set when ``targets`` is omitted or ``None``. Each successful
        project retains the load's shared source discovery scope for session
        freshness. A cache that cannot be established is reported through
        :attr:`cache_info` on each returned project. When the loader recorded
        declaration revision inventories for a target's closure, the project
        retains them keyed by that target's local public view keys; see
        :attr:`declaration_revision_inventories`.
        """
        default_targets = targets is None or isinstance(targets, DefaultTargetSet)
        selected = discover_targets(roots, mode=mode, strict=strict) if targets is None else targets
        try:
            loader = ProjectLoader(
                roots=roots,
                mode=mode,
                debug=debug,
                cache_dir=cache_dir,
                validate=validate,
                workers=workers,
                defer_validation=True,
                strict=strict,
                load_graphics=load_graphics,
                load_distribution=load_distribution,
                session=session,
                lookup=lookup,
                companions=companions,
                lookup_cache=lookup_cache,
                ast_cache=ast_cache,
                semantic_cache=semantic_cache,
            )
        except ProjectLoadError as exc:
            return {target: TargetLoadResult(target=target, error=clone_load_error(exc)) for target in selected}
        try:
            loaded, failures = loader.resolve_many(selected)
        except ProjectLoadError as exc:
            return {target: TargetLoadResult(target=target, error=clone_load_error(exc)) for target in selected}
        scope = (
            source_discovery_scope(
                roots,
                mode=mode,
                strict=strict,
                targets=selected,
                default_targets=default_targets,
            )
            if loaded
            else None
        )
        results: dict[str, TargetLoadResult] = {}
        for target in selected:
            if target in results:
                continue
            if target in failures:
                results[target] = TargetLoadResult(target=target, error=failures[target])
                continue
            if target not in loaded:
                continue
            payload = loaded[target]
            project = cls()
            freeze_seconds = project._attach(
                payload.programs,
                copy_ast=False,
                identity_views=payload.identity_views,
                validation_context=loader.validation_context,
                source_snapshots=payload.source_snapshots,
                declaration_revision_inventories=payload.declaration_revision_inventories,
                unit_reuse_kinds=payload.unit_reuse_kinds,
            )
            project._diagnostics = payload.diagnostics
            project._cache_info = payload.cache_info
            base_stats = loader.load_stats
            project._load_stats = replace(base_stats, freeze_seconds=base_stats.freeze_seconds + freeze_seconds)
            project._source_scope = scope
            results[target] = TargetLoadResult(target=target, project=project)
        return results

    def _resolve_view(self, name: str) -> str | None:
        """The view key *name* designates, or ``None``.

        A view key round-trips even when its spelling is not the unit's language
        name (``strasse`` for ``Straße``), so the caller's spelling is compared
        as written with the stored view key first. Any other name must match a
        loaded unit's spelling under :func:`~sattline_parser.names.fold_identifier`.
        A casefold-only name such as ``STRASSE`` beside ``Straße`` therefore
        designates neither through the casefold key nor through the identity
        table unless that unit loaded, and two language-distinct units that share
        a casefold key stay reachable through their own identities.
        """
        key = name.casefold()
        program = self._programs.get(key)
        if program is not None and (name == key or UnitIdentity.of(program.name) == UnitIdentity.of(name)):
            return key
        return self._identity_views.get(UnitIdentity.of(name).key)

    def _resolve(self, name: str) -> SattLineProgram | None:
        """The loaded unit *name* designates, or ``None``."""
        view = self._resolve_view(name)
        return None if view is None else self._programs[view]

    def _view_key(self, name: str) -> str:
        """The view key *name* designates, or its folded spelling when unknown.

        Used for graph edges: a declared dependency that resolved to a loaded
        unit points at that unit's own view key, so every endpoint of a loaded
        project is also a node and a unit that lost a casefold collision is not
        replaced by the unit that won it.
        """
        view = self._resolve_view(name)
        return view if view is not None else name.casefold()

    def get(self, name: str) -> SattLineProgram:
        """Return the loaded program by name (case-insensitive).

        Case-insensitivity is the language's own rule, so ``util``, ``Util``,
        and ``UTIL`` all designate one unit while ``STRASSE`` does not designate
        ``Straße``. A name that matches a loaded unit under ``fold_identifier``
        designates that unit, including a unit keyed by its language identity
        because the shared casefold key names no single unit. Raises ``KeyError``
        when the project holds no such unit.
        """
        program = self._resolve(name)
        if program is None:
            raise KeyError(f"no loaded program {name!r} in this project")
        return program

    def __contains__(self, name: str) -> bool:
        return self._resolve(name) is not None

    def programs(self) -> Mapping[str, SattLineProgram]:
        """Read-only canonical view over the loaded programs.

        Keys are the casefolded unit name, which is the view key every ordinary
        ASCII name has always had. When two loaded units share one casefold key,
        it names no single unit: every unit in that group is keyed by its
        language identity instead, so the mapping holds every loaded unit once
        and a dependency on either one still round-trips through :meth:`get`.
        """
        return MappingProxyType(self._programs)

    def diagnostics(self) -> tuple[LoadDiagnostic, ...]:
        """Non-fatal load findings, in discovery then assembly order.

        Missing, empty, stray, and family-mismatched sidecars and a folded name
        that resolved to two bodies are conditions the loader reports and an
        operator may continue past. They are surfaced rather than raised,
        because a missing *body* is a load failure and a sidecar is not.
        """
        return self._diagnostics

    @property
    def source_discovery_scope(self) -> SourceDiscoveryScope | None:
        """Retained file-discovery scope, or ``None`` for :meth:`from_programs`."""
        return self._source_scope

    @property
    def load_stats(self) -> LoadStats:
        """Load counters and measured phase times for this project's load."""
        return self._load_stats

    @property
    def cache_info(self) -> CacheInfo:
        """Cache configuration and counters for the load that built this project.

        A project built by :meth:`from_programs` reports no cache. A project
        built by :meth:`load` or :meth:`load_many` reports whether the caches
        were usable, why they were not, and how many AST and lookup reads each
        cache answered.
        """
        return self._cache_info

    @property
    def source_snapshots(self) -> Mapping[Path, SourceSnapshot]:
        """Exact source proof for every artifact read by this project's load.

        Keys are the artifact paths the load used (code bodies, dependency
        sidecars, graphics companions, and distribution companions whose
        contents were read). Each value carries the path, size, modification and
        status-change metadata, and SHA-256 of the exact bytes read, so a caller
        can seed a manifest and reject stale writes without hashing again.
        Projects built directly with :meth:`from_programs` have no load proof.
        """
        return self._source_snapshots

    @property
    def identity_views(self) -> Mapping[str, str]:
        """The language-identity to view-key map this project resolves names through.

        Every loaded unit's own identity maps to its view key, plus any extra
        spellings the load recorded while planning (target spellings, aliases,
        symlinked roots) so a declared dependency name can be resolved back to
        the unit it named. :meth:`combine` merges these maps from its source
        projects. Resolution-dependent consumers, such as the resolved-access
        gate listing, must treat this map as exact proof metadata: two projects
        with equal unit registries but different maps can resolve a declared
        name differently.
        """
        return MappingProxyType(dict(self._identity_views))

    @property
    def declaration_revision_inventories(self) -> Mapping[str, DeclarationRevisionInventory]:
        """Load-time declaration revision inventories keyed by public view key.

        :meth:`load` records the loader's semantic-reuse inventories here when
        a semantic cache handle drove the load: each entry is the stored
        record's inventory on a cache hit or the freshly derived inventory on a
        miss. :meth:`load_many` records each successful target's own closure
        inventories the same way, keyed by that target's local public view
        keys. The mapping is empty for :meth:`from_programs`, :meth:`combine`,
        and :meth:`load_shallow`, which bypass semantic reuse, and when no
        semantic cache was attached. It is a read-only snapshot of what the
        load recorded, filtered to the attached units, and is never
        revalidated against disk;
        :func:`~sattline_parser.project.project_declaration_revisions`
        revalidates the source and context before reusing a recording.
        """
        return self._declaration_revision_inventories

    def declaration_revision_inventory(self, unit: str | SattLineProgram) -> DeclarationRevisionInventory | None:
        """The load-time recorded inventory for *unit*, or ``None`` when unrecorded.

        *unit* resolves like :meth:`get`: a name designates the loaded unit it
        names, and a :class:`SattLineProgram` must be the exact program object
        this project holds under its view key, so a foreign program that merely
        shares a name records nothing. This accessor performs no disk freshness
        check: it returns what the load recorded even when the source changed
        afterwards. Callers that need source-proven facts must go through
        :func:`~sattline_parser.project.project_declaration_revisions`, which
        re-reads, hashes, and decodes the source on every call and reuses a
        recording only when the resolved context exactly equals it.
        """
        if isinstance(unit, SattLineProgram):
            view = self._resolve_view(unit.name)
            if view is None or self._programs.get(view) is not unit:
                return None
        else:
            view = self._resolve_view(unit)
            if view is None:
                return None
        return self._declaration_revision_inventories.get(view)

    @property
    def snapshot_revision(self) -> ProjectLoadRevision | None:
        """Stable deterministic revision token for this project snapshot.

        The token digest aggregates the canonical folded language identity and
        the exact source SHA-256 of every loaded unit, sorted by unit key, plus
        the proof state. It is stable across processes and changes when any
        unit's body source content changes or a unit is added or removed.
        Filesystem paths, Python object IDs, display spellings, and stat
        metadata never enter the digest.

        Returns ``None`` for projects built by :meth:`from_programs` or
        :meth:`combine`, which record no per-unit load proof. The token covers
        unit body source content only; sidecar-only edits, companion content
        changes, and dependency-topology changes surface through
        :attr:`reuse_report` counters and fallback flags rather than through
        the token digest. See docs/incremental-loader-api.md.
        """
        if not self._source_snapshots:
            return None
        unit_proofs: list[tuple[str, str]] = []
        all_proven = True
        for program in self._programs.values():
            unit_key = UnitIdentity.of(program.name).key
            path = program.source_path
            snapshot = self._source_snapshots.get(path) if path is not None else None
            if snapshot is None:
                all_proven = False
                continue
            unit_proofs.append((unit_key, snapshot.sha256))
        if not unit_proofs:
            return None
        proof_state = SnapshotProofState.PROVEN if all_proven else SnapshotProofState.UNPROVEN
        return compute_project_load_revision(tuple(unit_proofs), proof_state)

    @property
    def reuse_report(self) -> LoadReuseReport:
        """Consumer-facing reuse summary for this project's load.

        Classifies each unit by how its body reached the registry (AST cache,
        fragment cache, or fresh parse), surfaces the load's cache activity
        counters, and flags any unit that fell back to a full load. Projects
        built by :meth:`from_programs` or :meth:`combine` report zero counters
        and empty unit lists because no load provenance was recorded. See
        docs/incremental-loader-api.md.
        """
        stats = self._load_stats
        unit_reuse: list[UnitReuseEntry] = []
        units_reused: list[str] = []
        units_fresh: list[str] = []
        fallback_units: list[str] = []
        for view_key, program in self._programs.items():
            unit_key = UnitIdentity.of(program.name).key
            kind = self._unit_reuse_kinds.get(view_key, UnitReuseKind.FRESH_PARSE)
            unit_reuse.append(UnitReuseEntry(unit_key=unit_key, view_key=view_key, reuse_kind=kind))
            if kind is UnitReuseKind.FRESH_PARSE:
                units_fresh.append(view_key)
            else:
                units_reused.append(view_key)
        has_fallback = stats.semantic_corrupt_records > 0 or stats.semantic_version_mismatches > 0
        if has_fallback:
            fallback_units.extend(units_fresh)
        revision = self.snapshot_revision
        return LoadReuseReport(
            revision=revision,
            units_reused=tuple(sorted(units_reused)),
            units_fresh=tuple(sorted(units_fresh)),
            unit_reuse=tuple(unit_reuse),
            full_load_fallback=has_fallback,
            fallback_units=tuple(sorted(fallback_units)),
            ast_hits=stats.ast_hits,
            ast_misses=stats.ast_misses,
            semantic_hits=stats.semantic_hits,
            semantic_misses=stats.semantic_misses,
            semantic_saves=stats.semantic_saves,
            semantic_corrupt_records=stats.semantic_corrupt_records,
            semantic_version_mismatches=stats.semantic_version_mismatches,
            semantic_stale_candidates=stats.semantic_stale_candidates,
        )

    @property
    def validation_context(self) -> ValidationLoadContext:
        """The owner-aware validation context attached to this snapshot."""
        if self._validation_context is None:
            self._validation_context = ValidationLoadContext()
        return self._validation_context

    def cycles(self) -> tuple[tuple[str, ...], ...]:
        """Every dependency cycle in the declared graph, canonical and sorted.

        Each path starts at its smallest node name and ends at the same name,
        for example ``("alpha", "beta", "alpha")``. A loaded project has no
        cycles because the loader rejects them, so this view is only non-empty
        for a project built directly from programs. It stays available for
        consumers that inspect a hand-built graph or a stored edge set.
        """
        return dependency_cycles(self.graph().edges)

    def libraries(self) -> tuple[str, ...]:
        """Library names that resolved at least one loaded program, sorted."""
        return tuple(sorted({program.library for program in self._programs.values() if program.library is not None}))

    def dependencies_of(self, name: str) -> tuple[str, ...]:
        """Declared dependencies (as spelled) of ``name``, in declaration order.

        Every returned name designates a loaded unit in a project that came from
        :meth:`load`, so a caller can pass each one back to :meth:`get`. That
        includes a unit in a shared casefold group: it is reachable under its own
        language identity because the shared key names no single unit.
        """
        return self.get(name).dependencies

    def _unit_key(self, name: str) -> str:
        """The language identity of the unit *name* designates.

        The argument is resolved through :meth:`_resolve_view` first, so a
        ``programs()`` view key or a loaded spelling compares as the unit it
        names rather than as its own spelling. A name that designates no unit
        keeps its own identity, which is what lets a project built with
        ``from_programs`` compare a declared dependency it does not hold.
        """
        program = self._resolve(name)
        return UnitIdentity.of(program.name if program is not None else name).key

    def identity_of(self, name: str) -> UnitIdentity:
        """The language identity of the unit *name* designates.

        Use this for every unit-name comparison instead of ``str.casefold()``.
        A name that designates no loaded unit keeps its own folded identity.
        ``ArtifactIdentity`` is separate: it compares a resolved filesystem
        path with the platform's rule.
        """
        program = self._resolve(name)
        return UnitIdentity.of(program.name if program is not None else name)

    def invoked_moduletypes(self, targets: Sequence[str] | None = None) -> dict[str, frozenset[str]]:
        """Module types each unit reaches from *targets*, over this project.

        Keys are the view keys of :meth:`programs`, and values are module-type
        names folded with :func:`~sattline_parser.names.fold_identifier`.
        ``targets`` names units in this project's key space; ``None`` treats
        every loaded unit as a target. Every selected target appears in the
        result, with an empty set when it reaches no module types. The walk
        follows resolved dependency edges, so an alias spelling in a sidecar
        still reaches the body it named.
        """
        selected = tuple(self._programs) if targets is None else tuple(self._view_key(target) for target in targets)
        lookup_dependencies = lookup_dependencies_from_programs(
            self._programs,
            resolve_spelling=self._resolve_view,
        )
        dependency_entries = dependency_entries_from_programs(
            self._programs,
            resolve_spelling=self._resolve_view,
        )
        resolver = moduletype_resolver(
            self._programs,
            lookup_dependencies,
            dependency_entries=dependency_entries,
        )
        reachable = _invoked_moduletypes(
            self._programs,
            selected,
            resolver=resolver,
        )
        result = {key: frozenset(names) for key, names in reachable.items()}
        for key in selected:
            if key in self._programs:
                result.setdefault(key, frozenset())
        return result

    def dependents_of(self, name: str) -> tuple[str, ...]:
        """Loaded programs declaring ``name`` as a dependency, in load order.

        The argument is resolved first, so a view key or an alias designates the
        unit it names. Like :meth:`dependencies_of`, the answer is spelled the
        way each dependent declared itself, so a caller can pass a returned name
        back to :meth:`get` and read the same program's ``name``.
        """
        target = self._unit_key(name)
        return tuple(
            program.name
            for program in self._programs.values()
            if any(self._unit_key(dependency) == target for dependency in program.dependencies)
        )

    def graph(self) -> DependencyGraph:
        """Derived dependency graph: sorted nodes, all declared edges.

        Edge endpoints are view keys. A declared dependency that resolved to a
        loaded unit points at that unit's own view key, including when the
        dependency used an alias or when its unit belongs to a shared casefold
        group keyed by language identity, so every endpoint of a loaded project
        is also a node and no edge is retargeted at a same-key unit. A project
        assembled directly with ``from_programs`` may declare an edge to a program
        it does not hold; that edge keeps the declared spelling's view key and
        names no node.
        """
        edges = tuple(
            (owner, self._view_key(dependency))
            for owner, program in self._programs.items()
            for dependency in program.dependencies
        )
        return DependencyGraph(nodes=tuple(sorted(self._programs)), edges=edges)

    @property
    def index(self) -> ProjectIndex:
        """Resolved definitions, references, calls, views, and module trees.

        The index is derived from the immutable snapshot and cached for the
        lifetime of the project. It shares the ordered resolver rules with the
        project view and accepts alias spellings when selecting dependency
        definitions.
        """
        if self._index is None:
            self._index = ProjectIndex(self._programs, resolve_spelling=self._resolve_view)
        return self._index

    @property
    def semantic_facts(self) -> SemanticFacts:
        """Journal and event semantic facts over the resolved project calls."""
        return self.index.semantic_facts

    def semantic_facts_for(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> SemanticFacts:
        """Semantic facts scoped to one loaded unit and its loading closure."""
        return self.index.semantic_facts_for(unit, budget=budget)

    def instantiation_graph(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> ModuleInstantiationGraph:
        """Concrete expanded module instantiation graph."""
        return self.index.instantiation_graph(unit, budget=budget)

    def module_instantiation_graph(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> ModuleInstantiationGraph:
        """Alias for :meth:`instantiation_graph`, the expanded concrete graph."""
        return self.index.module_instantiation_graph(unit, budget=budget)

    def moduletype_instantiation_graph(
        self,
        unit: str | None = None,
    ) -> ModuleInstantiationGraph:
        """Static module-type instantiation graph over program/type definitions."""
        return self.index.moduletype_instantiation_graph(unit)

    def parameter_bindings(
        self,
        unit: str | None = None,
        *,
        instance_path: tuple[str, ...] | None = None,
        formal: str | None = None,
        unresolved_only: bool = False,
        budget: StorageBudget | None = None,
    ) -> tuple[ResolvedParameterBinding, ...]:
        """Formal parameter bindings from expanded module instances."""
        return self.index.parameter_bindings(
            unit,
            instance_path=instance_path,
            formal=formal,
            unresolved_only=unresolved_only,
            budget=budget,
        )

    def instance_scopes(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        """Concrete instance scopes over this project's cached expansion."""
        return self.index.instance_scopes(unit, budget=budget, scope=scope)


__all__ = ["SattLineProject"]
