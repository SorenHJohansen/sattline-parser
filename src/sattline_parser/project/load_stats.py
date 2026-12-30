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
    ``validation_seconds`` measure those load phases. ``ast_read_seconds`` is
    signed AST envelope and source-revision validation time excluding signature
    verification and payload decode, ``ast_signature_seconds`` is HMAC
    verification time, ``decode_seconds`` is payload decode time,
    ``ast_save_seconds`` is AST cache encode and write time, and ``ast_saves``
    counts entries written. ``freeze_seconds`` is total AST freeze and copy time
    for cache entries and the project snapshot, and ``copy_freeze_seconds`` is
    the portion spent copying a frozen cache entry instead of freezing an owned
    tree in place.

    ``semantic_hits``, ``semantic_misses``, ``semantic_saves``,
    ``semantic_corrupt_records``, ``semantic_version_mismatches``, and
    ``semantic_stale_candidates`` count one load's activity against a shared
    :class:`~sattline_parser.project.semantic_cache.UnitSemanticCache` handle,
    measured as deltas over the handle's lifetime counters the same way the
    lookup counters are, so a handle shared across loads reports per-load
    values. The load path itself performs no semantic cache reads or writes,
    so these counters honestly stay zero until a later analysis consumer
    drives the handle during the load. Semantic cache enablement is separate
    from the lookup and AST cache semantics above: it never changes
    ``cache_enabled`` or :class:`~sattline_parser.project.models.CacheInfo`.
    These six fields are declared last so every pre-existing positional
    construction prefix keeps its original field meaning.
    """

    root_listings: int = 0
    files_stat_ed: int = 0
    sidecar_reads: int = 0
    bytes_read: int = 0
    bytes_hashed: int = 0
    ast_hits: int = 0
    ast_misses: int = 0
    ast_saves: int = 0
    lookup_hits: int = 0
    lookup_misses: int = 0
    lookup_queries: int = 0
    lookup_remembered: int = 0
    discovery_seconds: float = 0.0
    parse_seconds: float = 0.0
    ast_read_seconds: float = 0.0
    ast_signature_seconds: float = 0.0
    decode_seconds: float = 0.0
    ast_save_seconds: float = 0.0
    freeze_seconds: float = 0.0
    copy_freeze_seconds: float = 0.0
    assembly_seconds: float = 0.0
    validation_seconds: float = 0.0
    semantic_hits: int = 0
    semantic_misses: int = 0
    semantic_saves: int = 0
    semantic_corrupt_records: int = 0
    semantic_version_mismatches: int = 0
    semantic_stale_candidates: int = 0


class LoadStatsTracker:
    """Mutable accumulator for one load's :class:`LoadStats`."""

    __slots__ = (
        "assembly_seconds",
        "ast_hits",
        "ast_misses",
        "ast_read_seconds",
        "ast_save_seconds",
        "ast_saves",
        "ast_signature_seconds",
        "bytes_hashed",
        "bytes_read",
        "copy_freeze_seconds",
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
        "semantic_corrupt_records",
        "semantic_hits",
        "semantic_misses",
        "semantic_saves",
        "semantic_stale_candidates",
        "semantic_version_mismatches",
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
        self.ast_saves = 0
        self.lookup_hits = 0
        self.lookup_misses = 0
        self.lookup_queries = 0
        self.lookup_remembered = 0
        self.semantic_hits = 0
        self.semantic_misses = 0
        self.semantic_saves = 0
        self.semantic_corrupt_records = 0
        self.semantic_version_mismatches = 0
        self.semantic_stale_candidates = 0
        self.discovery_seconds = 0.0
        self.parse_seconds = 0.0
        self.ast_read_seconds = 0.0
        self.ast_signature_seconds = 0.0
        self.decode_seconds = 0.0
        self.ast_save_seconds = 0.0
        self.freeze_seconds = 0.0
        self.copy_freeze_seconds = 0.0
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
        self.ast_saves = 0
        self.lookup_hits = 0
        self.lookup_misses = 0
        self.lookup_queries = 0
        self.lookup_remembered = 0
        self.semantic_hits = 0
        self.semantic_misses = 0
        self.semantic_saves = 0
        self.semantic_corrupt_records = 0
        self.semantic_version_mismatches = 0
        self.semantic_stale_candidates = 0
        self.discovery_seconds = 0.0
        self.parse_seconds = 0.0
        self.ast_read_seconds = 0.0
        self.ast_signature_seconds = 0.0
        self.decode_seconds = 0.0
        self.ast_save_seconds = 0.0
        self.freeze_seconds = 0.0
        self.copy_freeze_seconds = 0.0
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
            ast_saves=self.ast_saves,
            lookup_hits=self.lookup_hits,
            lookup_misses=self.lookup_misses,
            lookup_queries=self.lookup_queries,
            lookup_remembered=self.lookup_remembered,
            semantic_hits=self.semantic_hits,
            semantic_misses=self.semantic_misses,
            semantic_saves=self.semantic_saves,
            semantic_corrupt_records=self.semantic_corrupt_records,
            semantic_version_mismatches=self.semantic_version_mismatches,
            semantic_stale_candidates=self.semantic_stale_candidates,
            discovery_seconds=self.discovery_seconds,
            parse_seconds=self.parse_seconds,
            ast_read_seconds=self.ast_read_seconds,
            ast_signature_seconds=self.ast_signature_seconds,
            decode_seconds=self.decode_seconds,
            ast_save_seconds=self.ast_save_seconds,
            freeze_seconds=self.freeze_seconds,
            copy_freeze_seconds=self.copy_freeze_seconds,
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
        self.ast_saves += stats.ast_saves
        self.lookup_hits += stats.lookup_hits
        self.lookup_misses += stats.lookup_misses
        self.lookup_queries += stats.lookup_queries
        self.lookup_remembered += stats.lookup_remembered
        self.semantic_hits += stats.semantic_hits
        self.semantic_misses += stats.semantic_misses
        self.semantic_saves += stats.semantic_saves
        self.semantic_corrupt_records += stats.semantic_corrupt_records
        self.semantic_version_mismatches += stats.semantic_version_mismatches
        self.semantic_stale_candidates += stats.semantic_stale_candidates
        self.discovery_seconds += stats.discovery_seconds
        self.parse_seconds += stats.parse_seconds
        self.ast_read_seconds += stats.ast_read_seconds
        self.ast_signature_seconds += stats.ast_signature_seconds
        self.decode_seconds += stats.decode_seconds
        self.ast_save_seconds += stats.ast_save_seconds
        self.freeze_seconds += stats.freeze_seconds
        self.copy_freeze_seconds += stats.copy_freeze_seconds
        self.assembly_seconds += stats.assembly_seconds
        self.validation_seconds += stats.validation_seconds
