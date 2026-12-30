"""Reusable in-memory project session primitives.

A session owns its project and derived products. It never reloads behind the
caller's back: reads check the source snapshot and refuse to answer once a
source file changes or a newly selected unit appears under the retained
source discovery scope.

A session may also consume the persistent resolved-access cache through
:mod:`sattline_parser.project.access_reuse`. An injected ``access_cache``
handle is borrowed and stays open; an ``access_cache_dir`` entry point
constructs an owned handle per operation and closes it before the operation
returns; neither bypasses with zero counters. No handle is stored on the
project and no module-level handle registry exists.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sattline_parser.source_io import decode_source_bytes
from sattline_parser.source_slice import SourceSliceResult, source_slice

from .access_cache import AccessCache
from .access_gate import AccessGateListing
from .access_reuse import (
    AccessReuseStats,
    AccessReuseTracker,
    consume_access_cache,
    consume_with_owned_cache,
    probe_gate_listing,
    save_access_record_if_complete,
    save_with_owned_cache,
)
from .index import ProjectIndex
from .locate import EntityIndex, LocatedEntity, LocateRequest, LocateResult, build_entity_index, locate
from .project import SattLineProject
from .source_proof import SourceSnapshot, source_snapshot
from .targets import SourceDiscoveryScope

__all__ = [
    "Freshness",
    "ProjectSession",
    "StaleProjectError",
]


class StaleProjectError(RuntimeError):
    """The project sources changed after this session was built."""


@dataclass(frozen=True, slots=True)
class Freshness:
    fresh: bool
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    added: tuple[str, ...] = ()

    @property
    def stale(self) -> bool:
        return not self.fresh


def _snapshot(project: SattLineProject) -> dict[str, SourceSnapshot | None]:
    snapshots: dict[str, SourceSnapshot | None] = {}
    proof = project.source_snapshots
    for name, program in sorted(project.programs().items()):
        path = program.source_path
        if path is None:
            snapshots[name] = None
            continue
        snapshots[name] = proof.get(path) or source_snapshot(path)
    return snapshots


class ProjectSession:
    """One loaded project with lazily built derived indexes and a freshness check."""

    def __init__(
        self,
        project: SattLineProject,
        *,
        access_cache: AccessCache | None = None,
        access_cache_dir: Path | None = None,
    ) -> None:
        if type(project) is not SattLineProject:
            raise TypeError(f"expected SattLineProject, got {type(project).__name__}")
        if access_cache is not None and access_cache_dir is not None:
            raise ValueError("pass either access_cache or access_cache_dir, not both")
        self._project = project
        self._index: ProjectIndex = project.index
        self._snapshots = _snapshot(project)
        self._source_scope: SourceDiscoveryScope | None = project.source_discovery_scope
        self._entity_index: EntityIndex | None = None
        self._source_texts: dict[str, str] = {}
        self._access_cache = access_cache
        self._access_cache_dir = access_cache_dir
        self._access_tracker = AccessReuseTracker(self._index)
        self._access_listing: AccessGateListing | None = None
        self._access_save_check: Callable[[], bool] | None = None
        self._open_access_reuse()

    def _open_access_reuse(self) -> None:
        """Run the access cache consumer once, at session open.

        The gate listing is probed once here and reused by every later save
        check, so per-query save attempts never recompute it. A warm hit
        attaches before any query runs. A miss or a rejected candidate arms
        the opportunistic save check that :class:`ProjectQuerySession`
        operations run after they derive; a bypass or a hit arms nothing.
        Base :class:`ProjectSession` users can run the save entry points
        directly. Without a configured cache nothing is probed and no
        counters move.
        """
        if self._access_cache is None and self._access_cache_dir is None:
            return
        listing = probe_gate_listing(self._project)
        self._access_listing = listing
        if listing is None:
            return
        handle = self._access_cache
        if handle is not None:
            outcome = consume_access_cache(self._project, self._index, handle, listing=listing)
            self._access_tracker.record_consume(outcome)
            if outcome.status in ("miss", "rejected"):
                self._access_save_check = lambda: save_access_record_if_complete(
                    self._project, self._index, handle, listing=listing
                )
            return
        cache_dir = self._access_cache_dir
        if cache_dir is not None:
            outcome = consume_with_owned_cache(self._project, self._index, cache_dir, listing=listing)
            self._access_tracker.record_consume(outcome)
            if outcome.status in ("miss", "rejected"):
                self._access_save_check = lambda: save_with_owned_cache(
                    self._project, self._index, cache_dir, listing=listing
                )

    def _run_access_save_check(self) -> None:
        """Run the armed opportunistic save check, disarming it on success."""
        check = self._access_save_check
        if check is None:
            return
        saved = check()
        self._access_tracker.record_save(saved)
        if saved:
            self._access_save_check = None

    @property
    def access_reuse_stats(self) -> AccessReuseStats:
        """A frozen snapshot of this session's resolved-access reuse counters."""
        return self._access_tracker.stats()

    @property
    def project(self) -> SattLineProject:
        return self._project

    @property
    def index(self) -> ProjectIndex:
        return self._index

    @property
    def source_snapshots(self) -> Mapping[Path, SourceSnapshot]:
        """Exact source proof of the project this session holds."""
        return self._project.source_snapshots

    def freshness(self) -> Freshness:
        changed: list[str] = []
        removed: list[str] = []
        for name, previous in self._snapshots.items():
            program = self._project.programs()[name]
            path = program.source_path
            current = None if path is None else source_snapshot(path)
            if previous is not None and current is None:
                removed.append(name)
            elif previous != current:
                changed.append(name)
        added = () if self._source_scope is None else self._source_scope.added_units()
        fresh = not changed and not removed and not added
        return Freshness(fresh, tuple(sorted(changed)), tuple(sorted(removed)), added)

    def _require_fresh(self) -> None:
        state = self.freshness()
        if state.stale:
            changed = ", ".join((*state.changed, *state.removed, *state.added))
            raise StaleProjectError(f"project sources changed since the session was built: {changed}")

    def refresh(self, project: SattLineProject) -> None:
        """Replace the session contents with a newly loaded project."""
        if type(project) is not SattLineProject:
            raise TypeError(f"expected SattLineProject, got {type(project).__name__}")
        self._project = project
        self._index = project.index
        self._snapshots = _snapshot(project)
        self._source_scope = project.source_discovery_scope
        self._entity_index = None
        self._source_texts = {}
        self._access_tracker = AccessReuseTracker(self._index)
        self._access_listing = None
        self._access_save_check = None
        self._open_access_reuse()

    def _source_text(self, unit: str) -> str:
        if unit not in self._source_texts:
            programs = self._project.programs()
            program = programs.get(unit)
            if program is None:
                program = next((item for item in programs.values() if item.name == unit), None)
            if program is None:
                raise ValueError(f"unknown unit {unit!r}")
            path = program.source_path
            if path is None:
                raise ValueError(f"unit {unit!r} has no source file")
            self._source_texts[unit] = decode_source_bytes(path.read_bytes(), source_path=path, log_failures=False)
        return self._source_texts[unit]

    def source_slice(self, entity: LocatedEntity, *, lines: int | Literal["all"] = 0) -> SourceSliceResult:
        """Return the exact original-source slice for an indexed entity."""
        self._require_fresh()
        if entity.span is None:
            raise ValueError("entity has no source span")
        return source_slice(self._source_text(entity.unit), entity.span, lines=lines)

    def entity_index(self) -> EntityIndex:
        self._require_fresh()
        if self._entity_index is None:
            programs = self._project.programs()
            source_texts = {
                unit: self._source_text(unit)
                for unit, program in sorted(programs.items())
                if program.source_path is not None
            }
            self._entity_index = build_entity_index(self._project, self._index, source_texts=source_texts)
        return self._entity_index

    def locate(self, request: LocateRequest) -> LocateResult:
        self._require_fresh()
        return locate(self.entity_index(), request)
