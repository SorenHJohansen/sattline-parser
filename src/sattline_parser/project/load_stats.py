"""Public project-load work counters and timings.

One load records the filesystem work it performed, the cache activity it saw,
and the wall time of the measured phases. The immutable :class:`LoadStats`
value is the public result; :class:`LoadStatsTracker` is the module-internal
mutable accumulator shared by the load phases.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from typing import Literal

__all__ = ["LoadStats"]

LoadPhase = Literal["discovery", "parse", "assembly", "validation"]


@dataclass(frozen=True, slots=True)
class LoadStats:
    """Counters and measured phase times for one project load.

    ``root_listings`` counts directory listings performed by the root index
    and the companion directory index. ``files_stat_ed`` counts stat calls
    made while validating candidate artifacts and source-cache revisions.
    ``sidecar_reads`` counts dependency sidecars read, and ``bytes_read`` and
    ``bytes_hashed`` count workspace bytes and source bytes fed to SHA-256 for
    snapshots and cache verification.

    ``ast_hits`` and ``ast_misses`` count body parses served from or attempted
    against the AST cache. ``lookup_hits`` and ``lookup_misses`` count lookup
    cache reads; ``lookup_queries`` counts ordered resolution requests and
    ``lookup_remembered`` counts resolutions that changed the lookup cache.

    ``discovery_seconds``, ``parse_seconds``, ``assembly_seconds``, and
    ``validation_seconds`` measure those load phases. ``decode_seconds`` is
    the time spent decoding signed AST cache payloads, and ``freeze_seconds``
    is the time spent freezing ASTs for cache entries and the project snapshot.
    """

    root_listings: int = 0
    files_stat_ed: int = 0
    sidecar_reads: int = 0
    bytes_read: int = 0
    bytes_hashed: int = 0
    ast_hits: int = 0
    ast_misses: int = 0
    lookup_hits: int = 0
    lookup_misses: int = 0
    lookup_queries: int = 0
    lookup_remembered: int = 0
    discovery_seconds: float = 0.0
    parse_seconds: float = 0.0
    decode_seconds: float = 0.0
    freeze_seconds: float = 0.0
    assembly_seconds: float = 0.0
    validation_seconds: float = 0.0


class LoadStatsTracker:
    """Mutable accumulator for one load's :class:`LoadStats`."""

    __slots__ = (
        "assembly_seconds",
        "ast_hits",
        "ast_misses",
        "bytes_hashed",
        "bytes_read",
        "decode_seconds",
        "discovery_seconds",
        "files_stat_ed",
        "freeze_seconds",
        "lookup_hits",
        "lookup_misses",
        "lookup_queries",
        "lookup_remembered",
        "parse_seconds",
        "root_listings",
        "sidecar_reads",
        "validation_seconds",
    )

    def __init__(self) -> None:
        self.root_listings = 0
        self.files_stat_ed = 0
        self.sidecar_reads = 0
        self.bytes_read = 0
        self.bytes_hashed = 0
        self.ast_hits = 0
        self.ast_misses = 0
        self.lookup_hits = 0
        self.lookup_misses = 0
        self.lookup_queries = 0
        self.lookup_remembered = 0
        self.discovery_seconds = 0.0
        self.parse_seconds = 0.0
        self.decode_seconds = 0.0
        self.freeze_seconds = 0.0
        self.assembly_seconds = 0.0
        self.validation_seconds = 0.0

    def reset(self) -> None:
        """Reset every counter and timing before one load starts."""
        self.root_listings = 0
        self.files_stat_ed = 0
        self.sidecar_reads = 0
        self.bytes_read = 0
        self.bytes_hashed = 0
        self.ast_hits = 0
        self.ast_misses = 0
        self.lookup_hits = 0
        self.lookup_misses = 0
        self.lookup_queries = 0
        self.lookup_remembered = 0
        self.discovery_seconds = 0.0
        self.parse_seconds = 0.0
        self.decode_seconds = 0.0
        self.freeze_seconds = 0.0
        self.assembly_seconds = 0.0
        self.validation_seconds = 0.0

    @contextmanager
    def timed_phase(self, phase: LoadPhase) -> Generator[None]:
        """Add elapsed wall time to one phase counter, including on failure."""
        started = perf_counter()
        try:
            yield
        finally:
            elapsed = perf_counter() - started
            if phase == "discovery":
                self.discovery_seconds += elapsed
            elif phase == "parse":
                self.parse_seconds += elapsed
            elif phase == "assembly":
                self.assembly_seconds += elapsed
            else:
                self.validation_seconds += elapsed

    def snapshot(self) -> LoadStats:
        """Return the current measurements as one immutable value."""
        return LoadStats(
            root_listings=self.root_listings,
            files_stat_ed=self.files_stat_ed,
            sidecar_reads=self.sidecar_reads,
            bytes_read=self.bytes_read,
            bytes_hashed=self.bytes_hashed,
            ast_hits=self.ast_hits,
            ast_misses=self.ast_misses,
            lookup_hits=self.lookup_hits,
            lookup_misses=self.lookup_misses,
            lookup_queries=self.lookup_queries,
            lookup_remembered=self.lookup_remembered,
            discovery_seconds=self.discovery_seconds,
            parse_seconds=self.parse_seconds,
            decode_seconds=self.decode_seconds,
            freeze_seconds=self.freeze_seconds,
            assembly_seconds=self.assembly_seconds,
            validation_seconds=self.validation_seconds,
        )

    def add_stats(self, stats: LoadStats) -> None:
        """Accumulate another snapshot, such as one returned by a worker."""
        self.root_listings += stats.root_listings
        self.files_stat_ed += stats.files_stat_ed
        self.sidecar_reads += stats.sidecar_reads
        self.bytes_read += stats.bytes_read
        self.bytes_hashed += stats.bytes_hashed
        self.ast_hits += stats.ast_hits
        self.ast_misses += stats.ast_misses
        self.lookup_hits += stats.lookup_hits
        self.lookup_misses += stats.lookup_misses
        self.lookup_queries += stats.lookup_queries
        self.lookup_remembered += stats.lookup_remembered
        self.discovery_seconds += stats.discovery_seconds
        self.parse_seconds += stats.parse_seconds
        self.decode_seconds += stats.decode_seconds
        self.freeze_seconds += stats.freeze_seconds
        self.assembly_seconds += stats.assembly_seconds
        self.validation_seconds += stats.validation_seconds
