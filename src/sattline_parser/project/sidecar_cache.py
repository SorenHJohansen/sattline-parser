"""Metadata-validated dependency sidecar declaration cache.

A dependency sidecar is a small declaration list, and the same sidecar is
consulted by project planning, reverse-consumer discovery, and repeated loads in
one session. This cache keeps parsed :class:`DependencyDeclarations` keyed by
sidecar path and validates every read against the file's current stat metadata.
A changed size, timestamp, mode, or identity is a miss: the sidecar is read
again and the cached value is replaced. A failed stat or read is never cached.

The cache also enumerates configured-workspace sidecar files from the session's
:class:`SourceIndex`, so a consumer can find sidecars for reverse discovery from
the root listing the index already performed.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .dependencies import DependencyDeclarations, parse_dependency_text
from .discovery import SourceIndex
from .inventory import FileMetadata, InventoryFile
from .load_stats import LoadStatsTracker
from .source_proof import SourceSnapshot, snapshot_from_bytes

__all__ = [
    "SidecarDeclarationCache",
    "read_dependency_declarations",
    "read_dependency_names",
]

_UTF8_BOM = b"\xef\xbb\xbf"

_Reader = Callable[[bytes], DependencyDeclarations]


def _parse_dependency_bytes(raw_bytes: bytes) -> DependencyDeclarations:
    """Parse dependency-sidecar bytes with the cp1252 BOM rule."""
    text = (raw_bytes[len(_UTF8_BOM) :] if raw_bytes.startswith(_UTF8_BOM) else raw_bytes).decode("cp1252")
    return parse_dependency_text(text)


def read_dependency_declarations(deps_path: Path) -> DependencyDeclarations:
    """Read a ``.l`` / ``.z`` dependency file into raw entries and lookup order.

    Each non-blank line is one dependency name; lines are trimmed, blank lines
    are ignored, and declaration order is preserved. Raw entries retain source
    positions, duplicates, and normalization facts.
    """
    return _parse_dependency_bytes(deps_path.read_bytes())


def read_dependency_names(deps_path: Path) -> tuple[str, ...]:
    """Read a ``.l`` / ``.z`` dependency file into declared dependency names.

    Each non-blank line is one dependency name; lines are trimmed, blank lines
    are ignored, and declaration order is preserved, including duplicates.
    """
    return read_dependency_declarations(deps_path).spellings


@dataclass(frozen=True, slots=True)
class _CachedSidecar:
    metadata: FileMetadata
    declarations: DependencyDeclarations
    snapshot: SourceSnapshot


def _cache_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


class SidecarDeclarationCache:
    """Metadata-validated sidecar declarations and workspace sidecar listing.

    One cache is single-threaded, matching a :class:`ProjectLoadSession`. The
    hit and miss counters are cumulative for the cache's lifetime. A sidecar
    read is served from the cache only when the current stat metadata equals the
    metadata captured when the declarations were stored.
    """

    def __init__(self, index: SourceIndex, *, stats: LoadStatsTracker | None = None) -> None:
        self._index = index
        self._entries: dict[str, _CachedSidecar] = {}
        self._stats = LoadStatsTracker() if stats is None else stats
        self._hits = 0
        self._misses = 0

    @property
    def hits(self) -> int:
        """Sidecar reads answered from cached declarations."""
        return self._hits

    @property
    def misses(self) -> int:
        """Sidecar reads that had to read the file again."""
        return self._misses

    def bind_stats(self, stats: LoadStatsTracker) -> None:
        """Route subsequent sidecar work to *stats*."""
        self._stats = stats

    def invalidate(self) -> None:
        """Forget all cached declarations."""
        self._entries.clear()

    def workspace_sidecars(self) -> tuple[InventoryFile, ...]:
        """Every dependency sidecar file in the configured effective roots.

        The result is built from the source index's cached root listing in
        effective root order and name order. It does not open any file and does
        not perform a second directory scan.
        """
        return self._index.inventory().sidecar_files

    def read(
        self,
        deps_path: Path,
        *,
        reader: _Reader | None = None,
    ) -> DependencyDeclarations:
        """Return the declarations for *deps_path*, validating its metadata.

        OSError and UnicodeError from the stat or the sidecar read propagate
        unchanged after dropping any stale cached entry, so callers keep their
        existing load-error classification.
        """
        declarations, _snapshot = self.read_with_snapshot(deps_path, reader=reader)
        return declarations

    def read_with_snapshot(
        self,
        deps_path: Path,
        *,
        reader: _Reader | None = None,
    ) -> tuple[DependencyDeclarations, SourceSnapshot]:
        """Return declarations and the exact source proof for *deps_path*.

        A metadata-validated cache hit returns the proof captured when the file
        was read. On a miss the file is read once into bytes, those exact bytes
        are hashed for the proof, and a reader receives the same bytes, so the
        proof always describes what the reader consumed. The default reader
        parses the same bytes; a caller-supplied reader must return declarations
        for those bytes and never opens the file again.
        """
        key = _cache_key(deps_path)
        try:
            status = deps_path.stat()
        except OSError:
            self._misses += 1
            self._entries.pop(key, None)
            raise
        self._stats.files_stat_ed += 1
        metadata = FileMetadata.from_stat(status)
        cached = self._entries.get(key)
        if cached is not None and cached.metadata == metadata:
            self._hits += 1
            return cached.declarations, cached.snapshot
        self._misses += 1
        self._entries.pop(key, None)
        raw_bytes = deps_path.read_bytes()
        snapshot = snapshot_from_bytes(
            deps_path,
            raw_bytes,
            mtime_ns=metadata.mtime_ns,
            ctime_ns=metadata.ctime_ns,
        )
        parse_reader = _parse_dependency_bytes if reader is None else reader
        declarations = parse_reader(raw_bytes)
        self._stats.sidecar_reads += 1
        self._stats.bytes_read += len(raw_bytes)
        self._stats.bytes_hashed += len(raw_bytes)
        self._entries[key] = _CachedSidecar(metadata=metadata, declarations=declarations, snapshot=snapshot)
        return declarations, snapshot
