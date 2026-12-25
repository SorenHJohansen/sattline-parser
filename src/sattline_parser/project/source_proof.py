"""Load-time source proof: path, metadata, and SHA-256 of the exact bytes read.

A :class:`SourceSnapshot` describes one artifact revision: its path, size,
modification and status-change metadata, and the SHA-256 digest of the exact
bytes a load read and parsed. Consumers use the proof to seed a manifest or
reject stale writes without reading the source again.

``source_snapshot`` always hashes the bytes it returns. A stat value is useful
for cheap staleness checks, but it never substitutes for the digest: an edit
that keeps the size and restores the modification instant must still change the
proof. There is no process-local digest memo; hashing small source artifacts is
cheap next to parsing and returning a cached digest would no longer prove the
bytes read by that load.
"""

from __future__ import annotations

import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path

__all__ = ["SourceSnapshot", "source_snapshot"]


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """One source artifact revision read by a load.

    ``path`` is the artifact path used by the load, ``size`` is the length of
    the bytes read, ``mtime_ns`` and ``ctime_ns`` are the file's modification
    and status-change instants, and ``sha256`` is the lowercase hexadecimal
    SHA-256 digest of those exact bytes. On Windows ``ctime_ns`` is the creation
    instant, so callers keep full digest comparison there instead of treating a
    matching stat as proof of unchanged content.
    """

    path: Path
    size: int
    mtime_ns: int
    ctime_ns: int
    sha256: str


def snapshot_from_bytes(
    path: Path,
    raw_bytes: bytes,
    *,
    mtime_ns: int,
    ctime_ns: int,
) -> SourceSnapshot:
    """Build a snapshot from already-read bytes and their recorded stat instants."""
    return SourceSnapshot(
        path=path,
        size=len(raw_bytes),
        mtime_ns=mtime_ns,
        ctime_ns=ctime_ns,
        sha256=hashlib.sha256(raw_bytes).hexdigest(),
    )


def source_snapshot(path: Path | str, raw_bytes: bytes | None = None) -> SourceSnapshot | None:
    """Return the source proof for *path*, or ``None`` when it cannot be read.

    Pass *raw_bytes* when the caller already read the artifact: the digest then
    describes exactly those bytes, and the file is only stat-ed for metadata.
    Without *raw_bytes* the file is read once and hashed. A missing, unreadable,
    or non-file path returns ``None``; errors from reading are never raised from
    this helper. The digest is always computed from the bytes, on every
    platform, so a same-size edit with a restored modification instant still
    changes the snapshot.
    """
    file_path = Path(path)
    try:
        status = file_path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(status.st_mode):
        return None
    if raw_bytes is None:
        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            return None
    return snapshot_from_bytes(
        file_path,
        raw_bytes,
        mtime_ns=status.st_mtime_ns,
        ctime_ns=status.st_ctime_ns,
    )
