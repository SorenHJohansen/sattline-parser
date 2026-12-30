"""Shared load session: ordered lookup, companion index, and cache handles.

A :class:`ProjectLoadSession` owns the long-lived pieces a run reuses across
several project loads: one ordered :class:`ProjectLookup` with its per-root
:class:`SourceIndex`, one :class:`CompanionIndex`, and optionally one
:class:`FileLookupCache`, one :class:`FileASTCache`, one
:class:`FragmentASTCache`, and one :class:`UnitSemanticCache`. A ``cache_dir``
creates and owns the lookup, AST, fragment, and semantic cache handles; the
semantic cache is created independently of AST and fragment cache enablement.
Injected lookup, AST, and semantic cache handles are borrowed, and a disabled
AST cache leaves the fragment cache unset, so callers that want incremental
fragment reuse supply ``cache_dir`` with an enabled AST cache. An injected
``enabled=False`` semantic handle is an explicit bypass that never touches
disk, and no ``cache_dir`` with no injected handle means no semantic cache at
all. Session state is single-threaded: the mutable lookup index, companion
index, and per-load bindings are not locked, so callers must serialize use of
one session.
Read-only :class:`FileASTCache` and :class:`FragmentASTCache` handles are
internally synchronized and may be shared with background threads or workers
for reads; their hit and miss counters and bound stat tracker updates are
serialized by the handle lock. Read-write handles and all session mutations
belong to the session thread. Cross-process cache correctness stays with atomic
writes, signed cache entries, and source validation rather than process-local
locks.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from pathlib import Path
from types import TracebackType

from sattline_parser.source_io import private_cache_dir

from .ast_cache import FileASTCache
from .discovery import ProjectLookup, ordered_lookup_bases, validate_roots
from .formats import CompanionDiagnose, CompanionIndex
from .fragment_cache import FragmentASTCache
from .inventory import RootInventory
from .load_stats import LoadStatsTracker
from .lookup_cache import FileLookupCache
from .models import CacheDisabledReason, LoadMode
from .planning import ProjectPlan, build_project_plan
from .semantic_cache import UnitSemanticCache
from .sidecar_cache import SidecarDeclarationCache
from .targets import discover_targets

__all__ = ["ProjectLoadSession", "plan_project", "validate_roots"]


class ProjectLoadSession:
    """Reusable lookup, companion index, and cache handles for loads in one run.

    ``roots``, ``mode``, and ``strict`` describe the ordered lookup. A supplied
    ``lookup`` must match that configuration. ``cache_dir`` creates and owns the
    lookup, whole-file AST, fragment, and semantic caches, creating the fragment
    cache only when the whole-file AST cache is enabled and the semantic cache
    independently of AST and fragment enablement; it cannot be combined with
    injected cache handles. Injected ``lookup_cache``, ``ast_cache``, and
    ``semantic_cache`` handles are borrowed, and injected lookup and AST handles
    leave the fragment cache unset, so incremental fragment reuse requires
    ``cache_dir`` and an enabled whole-file AST cache. An injected semantic
    handle with ``enabled=False`` is an explicit bypass that never touches disk,
    and no ``cache_dir`` with no injected handle leaves the semantic cache unset.
    The session flushes the lookup cache when asked or closed, but closes only
    handles it created itself. ``close()`` is idempotent, and a closed session
    rejects further use. ``invalidate()`` forgets directory listings only; it
    never clears persistent semantic cache entries.
    """

    def __init__(
        self,
        roots: Sequence[Path],
        mode: LoadMode,
        *,
        strict: bool = True,
        cache_dir: Path | None = None,
        lookup: ProjectLookup | None = None,
        companions: CompanionIndex | None = None,
        lookup_cache: FileLookupCache | None = None,
        ast_cache: FileASTCache | None = None,
        semantic_cache: UnitSemanticCache | None = None,
        debug: Callable[[str], None] | None = None,
    ) -> None:
        validate_roots(roots)
        if lookup is not None and (
            ordered_lookup_bases(roots) != lookup.roots or mode is not lookup.mode or strict != lookup.strict
        ):
            raise ValueError("lookup configuration does not match session roots, mode, and strict")
        if cache_dir is not None and (lookup_cache is not None or ast_cache is not None or semantic_cache is not None):
            raise ValueError("cache_dir cannot be combined with injected cache handles")
        controlled_cache = cache_dir is not None or lookup_cache is not None
        self._cache_dir = cache_dir
        self._secure_cache_dir: Path | None = None
        self._owns_lookup_cache = False
        self._owns_ast_cache = False
        self._owns_fragment_cache = False
        self._owns_semantic_cache = False
        fragment_cache: FragmentASTCache | None = None
        if cache_dir is not None:
            lookup_cache, ast_cache, fragment_cache, semantic_cache = self._open_owned_caches(cache_dir)
        elif lookup_cache is None and lookup is not None:
            lookup_cache = lookup.cache
        if lookup is None:
            self._lookup = ProjectLookup(
                roots,
                mode,
                cache=lookup_cache,
                debug=debug,
                strict=strict,
            )
        else:
            if controlled_cache:
                lookup.set_cache(lookup_cache)
            self._lookup = lookup
        self._companions = companions if companions is not None else CompanionIndex()
        self._lookup_cache = lookup_cache
        self._ast_cache = ast_cache
        self._fragment_cache = fragment_cache
        self._semantic_cache = semantic_cache
        self._sidecar_cache = SidecarDeclarationCache(self._lookup.index)
        self._debug = debug
        self._closed = False

    def _open_owned_caches(
        self, cache_dir: Path
    ) -> tuple[FileLookupCache | None, FileASTCache | None, FragmentASTCache | None, UnitSemanticCache | None]:
        """Create the cache handles a supplied ``cache_dir`` owns, failing closed per handle.

        The directory is validated once through :func:`private_cache_dir`; a
        refusal leaves every handle unset. The fragment cache is created only
        when the whole-file AST cache is enabled, while the semantic cache is
        created independently of AST and fragment enablement. Each handle
        fails closed on a filesystem refusal instead of raising.
        """
        lookup_cache: FileLookupCache | None = None
        ast_cache: FileASTCache | None = None
        fragment_cache: FragmentASTCache | None = None
        semantic_cache: UnitSemanticCache | None = None
        try:
            self._secure_cache_dir = private_cache_dir(cache_dir)
        except OSError:
            self._secure_cache_dir = None
        secure = self._secure_cache_dir
        if secure is None:
            return lookup_cache, ast_cache, fragment_cache, semantic_cache
        try:
            lookup_cache = FileLookupCache(secure)
            self._owns_lookup_cache = True
        except OSError:
            lookup_cache = None
        try:
            ast_cache = FileASTCache(secure)
            self._owns_ast_cache = True
        except OSError:
            ast_cache = None
        if ast_cache is not None and ast_cache.enabled:
            try:
                fragment_cache = FragmentASTCache(secure)
                self._owns_fragment_cache = True
            except OSError:
                fragment_cache = None
        try:
            semantic_cache = UnitSemanticCache(secure)
            self._owns_semantic_cache = True
        except OSError:
            semantic_cache = None
        return lookup_cache, ast_cache, fragment_cache, semantic_cache

    @property
    def lookup(self) -> ProjectLookup:
        """The shared ordered lookup and root index."""
        return self._lookup

    @property
    def companions(self) -> CompanionIndex:
        """The shared companion directory index."""
        return self._companions

    @property
    def lookup_cache(self) -> FileLookupCache | None:
        """The attached lookup cache handle, when any."""
        return self._lookup_cache

    @property
    def ast_cache(self) -> FileASTCache | None:
        """The attached AST cache handle, when any."""
        return self._ast_cache

    @property
    def fragment_cache(self) -> FragmentASTCache | None:
        """The attached incremental fragment cache handle, when any."""
        return self._fragment_cache

    @property
    def semantic_cache(self) -> UnitSemanticCache | None:
        """The attached semantic cache handle, when any.

        Read-only for consumers: the session never reads or writes it during a
        load, so a later analysis consumer drives the handle. ``None`` means
        bypass (no ``cache_dir`` and no injected handle); an injected handle
        with ``enabled=False`` is an explicit bypass that never touches disk.
        Semantic enablement is separate from :attr:`cache_enabled`, which
        describes the lookup and AST caches only.
        """
        return self._semantic_cache

    @property
    def sidecar_cache(self) -> SidecarDeclarationCache:
        """The metadata-validated sidecar declaration cache for this session."""
        return self._sidecar_cache

    @property
    def debug(self) -> Callable[[str], None] | None:
        """The debug sink configured for this session, when any."""
        return self._debug

    @property
    def roots(self) -> tuple[Path, ...]:
        """The effective roots in lookup order."""
        return self._lookup.roots

    @property
    def mode(self) -> LoadMode:
        """The requested artifact mode."""
        return self._lookup.mode

    @property
    def strict(self) -> bool:
        """Whether source selection rejects the other artifact family."""
        return self._lookup.strict

    @property
    def owns_lookup_cache(self) -> bool:
        """Whether this session created and closes its lookup cache handle."""
        return self._owns_lookup_cache

    @property
    def owns_ast_cache(self) -> bool:
        """Whether this session created and closes its AST cache handle."""
        return self._owns_ast_cache

    @property
    def owns_fragment_cache(self) -> bool:
        """Whether this session created and closes its fragment cache handle."""
        return self._owns_fragment_cache

    @property
    def owns_semantic_cache(self) -> bool:
        """Whether this session created and closes its semantic cache handle."""
        return self._owns_semantic_cache

    @property
    def closed(self) -> bool:
        """Whether this session has been closed."""
        return self._closed

    def require_open(self) -> None:
        if self._closed:
            raise RuntimeError("load session is closed")

    @property
    def cache_enabled(self) -> bool:
        return (
            self._lookup_cache is not None
            and self._lookup_cache.enabled
            and self._ast_cache is not None
            and self._ast_cache.enabled
        )

    def disabled_cache_reason(self) -> CacheDisabledReason | None:
        if self.cache_enabled:
            return None
        if self._cache_dir is None:
            if self._lookup_cache is None and self._ast_cache is None:
                return CacheDisabledReason.NOT_CONFIGURED
            return CacheDisabledReason.UNAVAILABLE
        if self._secure_cache_dir is None:
            return CacheDisabledReason.PRIVACY if self._cache_dir.is_dir() else CacheDisabledReason.UNAVAILABLE
        return CacheDisabledReason.UNAVAILABLE

    def bind_load(self, stats: LoadStatsTracker, diagnose: CompanionDiagnose | None) -> None:
        """Bind one load's counters and diagnostic sink to shared handles."""
        self.require_open()
        self._lookup.bind_stats(stats)
        self._companions.begin_load(diagnose, stats)
        self._sidecar_cache.bind_stats(stats)
        if self._ast_cache is not None:
            self._ast_cache.bind_stats(stats)
        if self._fragment_cache is not None:
            self._fragment_cache.bind_stats(stats)

    def inventory(self) -> RootInventory:
        """Return the read-only inventory of the effective roots."""
        self.require_open()
        return self._lookup.inventory()

    def plan_project(self, targets: Sequence[str] | None = None) -> ProjectPlan:
        """Plan discovery for *targets* without parsing bodies or companions.

        When ``targets`` is omitted the default direct-root target set is
        discovered from the same roots, mode, and strictness a load uses. The
        plan shares this session's lookup index, companion index, and sidecar
        declaration cache; the session stays open for later loads or plans.
        """
        selected = discover_targets(self.roots, mode=self.mode, strict=self.strict) if targets is None else targets
        validate_roots(self.roots)
        self.require_open()
        return build_project_plan(self, selected)

    @property
    def cache_dir(self) -> Path | None:
        """The configured cache directory, when one was supplied."""
        return self._cache_dir

    @property
    def secure_cache_dir(self) -> Path | None:
        """The validated private cache directory, or ``None``."""
        return self._secure_cache_dir

    def flush(self) -> None:
        """Flush pending lookup cache mutations to disk."""
        self.require_open()
        if self._lookup_cache is not None:
            self._lookup_cache.flush()

    def close(self) -> None:
        """Flush the lookup cache and close cache handles this session owns.

        Borrowed handles stay open for their owner. Closing is idempotent, and
        a cache flush or close failure never propagates because the caches are
        optimizations rather than load inputs. Every cleanup step is attempted
        even when an earlier one fails.
        """
        if self._closed:
            return
        self._closed = True
        if self._lookup_cache is not None:
            with contextlib.suppress(Exception):
                self._lookup_cache.flush()
            if self._owns_lookup_cache:
                with contextlib.suppress(Exception):
                    self._lookup_cache.close()
        if self._ast_cache is not None and self._owns_ast_cache:
            with contextlib.suppress(Exception):
                self._ast_cache.close()
        if self._fragment_cache is not None and self._owns_fragment_cache:
            with contextlib.suppress(Exception):
                self._fragment_cache.close()
        if self._semantic_cache is not None and self._owns_semantic_cache:
            with contextlib.suppress(Exception):
                self._semantic_cache.close()

    def invalidate(self) -> None:
        """Forget cached root and companion directory listings.

        Call this after a workspace edit that must be visible to a later load
        on the same session. Persistent cache entries, including semantic cache
        entries, are never cleared: invalidation forgets listings only.
        """
        self.require_open()
        self._lookup.invalidate()
        self._companions.invalidate()
        self._sidecar_cache.invalidate()

    def __enter__(self) -> ProjectLoadSession:
        self.require_open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, exc_tb
        self.close()


def plan_project(
    roots: Sequence[Path],
    mode: LoadMode,
    targets: Sequence[str] | None = None,
    *,
    strict: bool = True,
    session: ProjectLoadSession | None = None,
    lookup: ProjectLookup | None = None,
    companions: CompanionIndex | None = None,
    lookup_cache: FileLookupCache | None = None,
    semantic_cache: UnitSemanticCache | None = None,
    debug: Callable[[str], None] | None = None,
) -> ProjectPlan:
    """Plan a project's discovery without parsing bodies or companion contents.

    ``targets`` defaults to the default direct-root target set with the same
    mode and strictness as :meth:`SattLineProject.load`. A supplied ``session``
    must match ``roots``, ``mode``, and ``strict`` and is neither closed nor
    owned by this call. When no session is supplied, the plan uses a temporary
    session with the optional lookup, companion index, lookup cache, and
    semantic cache handles; the temporary session is closed after planning
    while injected handles stay open for their owner. The plan performs no
    semantic cache reads or writes.
    """
    selected = discover_targets(roots, mode=mode, strict=strict) if targets is None else targets
    validate_roots(roots)
    if session is not None:
        if lookup is not None or companions is not None or lookup_cache is not None or semantic_cache is not None:
            raise ValueError("session cannot be combined with lookup, companions, or cache handle arguments")
        session.require_open()
        if ordered_lookup_bases(roots) != session.roots or mode is not session.mode or strict != session.strict:
            raise ValueError("session configuration does not match planned roots, mode, and strict")
        return build_project_plan(session, selected, debug=debug)
    owned = ProjectLoadSession(
        roots,
        mode,
        strict=strict,
        lookup=lookup,
        companions=companions,
        lookup_cache=lookup_cache,
        semantic_cache=semantic_cache,
        debug=debug,
    )
    try:
        return owned.plan_project(selected)
    finally:
        owned.close()
