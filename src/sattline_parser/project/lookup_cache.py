"""Parser-owned file-lookup cache.

Persists ``(kind, name, mode) -> (base_dir, ext)`` resolutions so consecutive
project loads skip filesystem scans for stable layouts. The namespace and
version belong to this package. A resolution is never trusted because it is in
the cache: resolution validates the recorded base against the configured roots
before it is used, and forgets the entry on any mismatch. Startup pruning drops
entries the file cannot use (wrong version, wrong shape), abandoned temporary
siblings owned by this cache, and the surplus past the entry cap. It never
stats a recorded base: a recorded base is untrusted data, and on Windows a
planted UNC path would turn a startup prune into an outbound SMB connection.
"""

from __future__ import annotations

import contextlib
import json
import re
import stat
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import TypeGuard

from sattline_parser.names import fold_identifier

from ._atomic import PrivateDirectory

LOOKUP_CACHE_VERSION = 3

DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL = 25

#: The cache is an optimisation, not a store: past this many entries the surplus
#: is dropped in key order so a long-lived cache directory stays bounded.
MAX_LOOKUP_CACHE_ENTRIES = 512

#: The JSON snapshot is small even at the entry cap; a larger file is hostile
#: corruption and is refused without reading it into memory.
MAX_LOOKUP_CACHE_FILE_BYTES = 4 * 1024 * 1024

_CACHE_FILE_NAME = "file_lookup_cache.json"
_LOCK_FILE_NAME = ".file_lookup_cache.lock"
_OWNED_TEMP_RE = re.compile(r"^file_lookup_cache\.json\.\d+\.[0-9a-f]+\.tmp$")
_TEMP_MAX_AGE_SECONDS = 3600.0
_LOCK_STALE_SECONDS = 60.0
_LOCK_WAIT_SECONDS = 2.0
_LOCK_RETRY_SECONDS = 0.005


def _normalize_base_dir(base_dir: Path) -> str:
    expanded = base_dir.expanduser()
    try:
        return str(expanded.resolve())
    except (OSError, RuntimeError):
        return str(expanded)


def _directory_identity(path: Path) -> tuple[int, int] | None:
    """The device and inode of *path*, or ``None`` when it cannot be stat-ed."""
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _as_data_dict(value: object) -> dict[object, object] | None:
    return value if _is_object_dict(value) else None


def _as_file_lookup_entry(value: object) -> dict[str, str] | None:
    data = _as_data_dict(value)
    if data is None:
        return None
    base_dir = data.get("base_dir")
    ext = data.get("ext")
    if isinstance(base_dir, str) and isinstance(ext, str):
        return {"base_dir": base_dir, "ext": ext}
    return None


def _load_file_lookup_entries(value: object) -> dict[str, dict[str, str]] | None:
    data = _as_data_dict(value)
    if data is None:
        return None
    entries: dict[str, dict[str, str]] = {}
    for raw_key, raw_entry in data.items():
        if not isinstance(raw_key, str):
            return None
        entry = _as_file_lookup_entry(raw_entry)
        if entry is None:
            return None
        entries[raw_key] = entry
    return entries


def _remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


_TEST_HOOKS = (_directory_identity, _remove_file)


def _decode_payload(raw: bytes) -> dict[str, dict[str, str]] | None:
    """Decode one snapshot, treating parse/depth/shape failures as unusable."""
    if len(raw) > MAX_LOOKUP_CACHE_FILE_BYTES:
        return None
    try:
        text = raw.decode("utf-8")
        payload = json.loads(text)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    data = _as_data_dict(payload)
    if data is None or data.get("version") != LOOKUP_CACHE_VERSION:
        return None
    return _load_file_lookup_entries(data.get("entries"))


class FileLookupCache:
    """File-lookup resolution cache with atomic, interval-flushed persistence."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        flush_interval: int | None = DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL,
        write_through: bool = False,
    ) -> None:
        if flush_interval is not None and flush_interval <= 0:
            raise ValueError("flush_interval must be positive or None")
        self._lock = threading.RLock()
        try:
            expanded = Path(cache_dir).expanduser().resolve()
        except (OSError, RuntimeError):
            expanded = Path(cache_dir).expanduser()
        self.cache_dir = expanded
        self.path = expanded / _CACHE_FILE_NAME
        self._directory: PrivateDirectory | None = None
        self._root_identity: tuple[int, int] | None = None
        self._root_valid = False
        self._flush_interval = flush_interval
        self._write_through = write_through
        self._pending_mutations = 0
        self._pending_changes: dict[str, dict[str, str] | None] = {}
        self._last_changed_key: str | None = None
        self._data: dict[str, object] = {"version": LOOKUP_CACHE_VERSION, "entries": {}}
        self._dirty = False
        self._closed = False
        self._hits = 0
        self._misses = 0
        self._startup_pruned_entries = 0
        try:
            root = PrivateDirectory.open(expanded, create=True)
        except OSError:
            root = None
        if root is None:
            # A cache is an optimisation: an unprovable or unreadable location
            # disables it instead of failing the project load.
            return
        self._directory = root
        self.cache_dir = root.path
        self.path = root.path / _CACHE_FILE_NAME
        self._root_identity = root.identity
        self._root_valid = True
        try:
            with self._lock:
                self._startup_pruned_entries = self._initial_load_and_prune()
        except OSError:
            self._disable()
            self._startup_pruned_entries = 0
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": {}}

    def _disable(self) -> None:
        self._root_valid = False
        directory, self._directory = self._directory, None
        if directory is not None:
            directory.close()

    def _root_is_current(self) -> bool:
        """Whether the configured root is still the directory this cache opened."""
        if not self._root_valid:
            return False
        directory = self._directory
        if directory is None or directory.identity != self._root_identity:
            self._disable()
            return False
        if not directory.revalidate():
            self._disable()
            return False
        return True

    @property
    def enabled(self) -> bool:
        """Whether the configured root is still the directory this cache opened."""
        with self._lock:
            return self._root_is_current()

    def _read_payload(self) -> tuple[dict[str, dict[str, str]] | None, bool, bool]:
        """Read the snapshot once.

        Returns ``(entries, invalid, existed)``. The file is checked for regular
        type and size before any bytes are read, then decoded through the
        directory handle; a parse or recursion failure is unusable data, never
        a constructor error.
        """
        directory = self._directory
        if directory is None or not self._root_is_current():
            return None, False, False
        info = directory.stat(_CACHE_FILE_NAME)
        if info is None:
            return None, False, False
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_LOOKUP_CACHE_FILE_BYTES:
            return None, True, True
        raw = directory.read_prefix(_CACHE_FILE_NAME, MAX_LOOKUP_CACHE_FILE_BYTES + 1)
        if raw is None:
            return None, True, True
        entries = _decode_payload(raw)
        if entries is None:
            return None, True, True
        return entries, False, True

    def _load(self) -> None:
        with self._lock:
            if not self._root_is_current():
                return
            entries, invalid, _existed = self._read_payload()
            if entries is not None:
                self._data = {"version": LOOKUP_CACHE_VERSION, "entries": entries}
            elif invalid:
                # Leave the current in-memory table alone; a later write
                # replaces the unusable file.
                return

    def _initial_load_and_prune(self) -> int:
        removed = self._prune_temporary_files()
        if not self._root_is_current():
            return removed
        entries, invalid, existed = self._read_payload()
        if existed and invalid:
            directory = self._directory
            if directory is not None and directory.unlink(_CACHE_FILE_NAME):
                removed += 1
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": {}}
            return removed
        if entries is None:
            return removed
        survivors = dict(entries)
        surplus = len(survivors) - MAX_LOOKUP_CACHE_ENTRIES
        if surplus > 0:
            for key in sorted(survivors)[:surplus]:
                del survivors[key]
        dropped = len(entries) - len(survivors)
        if dropped:
            try:
                self._write_entries_locked(survivors)
            except (OSError, ValueError, TypeError, RuntimeError):
                # The cache is an optimisation: a failed prune leaves the old
                # file in place, and the next successful flush replaces it.
                self._data = {"version": LOOKUP_CACHE_VERSION, "entries": entries}
                return removed
            removed += dropped
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": survivors}
        else:
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": survivors}
        return removed

    def prune_stale_entries(self) -> int:
        """Drop unusable entries, abandoned temporary files, and surplus entries.

        Runs at construction, before the in-memory table is loaded, so the
        survivors are what a later ``_load`` sees. Returns the number of entries
        and files removed. An unusable cache file counts as one removal, because
        the whole file is discarded. An entry is kept when its shape is usable:
        a recorded base directory is *not* stat-ed here. It is untrusted data
        until resolution compares it with the configured roots, so a foreign or
        planted path is never touched by a prune.
        """
        with self._lock:
            removed = self._prune_temporary_files()
            if not self._root_is_current():
                return removed
            entries, invalid, existed = self._read_payload()
            directory = self._directory
            if directory is not None and existed and invalid:
                if directory.unlink(_CACHE_FILE_NAME):
                    removed += 1
                return removed
            if entries is None:
                return removed
            survivors = dict(entries)
            surplus = len(survivors) - MAX_LOOKUP_CACHE_ENTRIES
            if surplus > 0:
                for key in sorted(survivors)[:surplus]:
                    del survivors[key]
            dropped = len(entries) - len(survivors)
            if dropped:
                try:
                    self._write_entries_locked(survivors)
                except (OSError, ValueError, TypeError, RuntimeError):
                    return removed
                self._data = {"version": LOOKUP_CACHE_VERSION, "entries": survivors}
            return removed + dropped

    def _prune_temporary_files(self) -> int:
        with self._lock:
            directory = self._directory
            if directory is None or not self._root_is_current():
                return 0
            removed = 0
            now = time.time()
            for name in directory.names():
                if _OWNED_TEMP_RE.match(name) is None:
                    continue
                info = directory.stat(name)
                if info is None or not stat.S_ISREG(info.st_mode):
                    continue
                if now - info.st_mtime < _TEMP_MAX_AGE_SECONDS:
                    continue
                if directory.unlink(name):
                    removed += 1
            return removed

    def drain_startup_pruned_entries(self) -> int:
        removed = self._startup_pruned_entries
        self._startup_pruned_entries = 0
        return removed

    def _write_entries_locked(self, entries: dict[str, dict[str, str]]) -> None:
        """Serialize and atomically publish *entries* under a short file lock."""
        directory = self._directory
        if directory is None or not self._root_is_current():
            raise OSError("lookup cache directory changed after construction")
        payload = json.dumps(
            {"version": LOOKUP_CACHE_VERSION, "entries": entries},
            ensure_ascii=True,
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        with self._file_lock(directory):
            directory.write_atomic(_CACHE_FILE_NAME, payload)

    @contextlib.contextmanager
    def _file_lock(self, directory: PrivateDirectory) -> Generator[None]:
        """Coordinate writers across threads and processes with an owned lock."""
        if not directory.revalidate():
            raise OSError("lookup cache directory changed after construction")
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS
        while True:
            try:
                if directory.create_exclusive(_LOCK_FILE_NAME, b""):
                    break
            except FileExistsError:
                pass
            except OSError as exc:
                raise OSError("lookup cache lock could not be created") from exc
            info = directory.stat(_LOCK_FILE_NAME)
            if info is not None and time.time() - info.st_mtime > _LOCK_STALE_SECONDS:
                directory.unlink(_LOCK_FILE_NAME)
                continue
            if time.monotonic() >= deadline:
                raise OSError("lookup cache lock timed out")
            time.sleep(_LOCK_RETRY_SECONDS)
        try:
            yield
        finally:
            directory.unlink(_LOCK_FILE_NAME)

    def _write_payload(self, payload: dict[str, object]) -> None:
        entries = _load_file_lookup_entries(payload.get("entries"))
        if entries is None:
            raise OSError("lookup cache payload has no usable entries")
        self._write_entries_locked(entries)

    def _save(self) -> None:
        entries = self._entries_map()
        if entries is None:
            entries = {}
        self._write_payload({"version": LOOKUP_CACHE_VERSION, "entries": entries})

    def _record_mutation(self, key: str, change: dict[str, str] | None) -> None:
        self._dirty = True
        self._pending_mutations += 1
        self._pending_changes[key] = change
        self._last_changed_key = key
        should_flush = self._write_through or (
            self._flush_interval is not None and self._pending_mutations >= self._flush_interval
        )
        if should_flush:
            self.flush()

    def _key(self, kind: str, name: str, mode: str) -> str:
        # Language identity, not Unicode case folding: ``Straße`` and ``STRASSE``
        # are different units, so they must not share one resolution.
        return f"{kind}:{mode}:{fold_identifier(name)}"

    def _entries_map(self) -> dict[object, object] | None:
        return _as_data_dict(self._data.get("entries"))

    def _enforce_entry_cap(self, entries: dict[object, object], keep: str) -> list[str]:
        """Drop the surplus entries in key order, never the one just written.

        The cap runs on every insert, not only at construction, so a single long
        run cannot grow the file past ``MAX_LOOKUP_CACHE_ENTRIES``. Eviction is
        by key order, matching the startup prune, and the newest resolution is
        always kept so a ``set`` is never immediately undone.
        """
        surplus = len(entries) - MAX_LOOKUP_CACHE_ENTRIES
        if surplus <= 0:
            return []
        victims = sorted(key for key in entries if isinstance(key, str) and key != keep)
        victims.append(keep)
        removed: list[str] = []
        for key in victims[:surplus]:
            if key in entries:
                entries.pop(key, None)
                removed.append(key)
        return removed

    def get(self, kind: str, name: str, mode: str) -> dict[str, str] | None:
        with self._lock:
            if self._closed:
                return None
            entries = self._entries_map()
            if entries is None:
                self._misses += 1
                return None
            entry = _as_file_lookup_entry(entries.get(self._key(kind, name, mode)))
            if entry is None:
                self._misses += 1
            else:
                self._hits += 1
            return entry

    def set(self, kind: str, name: str, mode: str, base_dir: Path, ext: str) -> bool:
        """Record one resolution, returning whether the cache changed."""
        with self._lock:
            if self._closed:
                return False
            entries = self._entries_map()
            if entries is None:
                return False
            payload: dict[str, str] = {"base_dir": _normalize_base_dir(base_dir), "ext": ext}
            key = self._key(kind, name, mode)
            if entries.get(key) == payload:
                return False
            entries[key] = payload
            removed = self._enforce_entry_cap(entries, key)
            for victim in removed:
                self._pending_changes[victim] = None
            self._record_mutation(key, payload)
            if key in removed:
                self._pending_changes[key] = None
            return True

    def forget(self, kind: str, name: str, mode: str) -> None:
        with self._lock:
            if self._closed:
                return
            key = self._key(kind, name, mode)
            entries = self._entries_map()
            if entries is None:
                return
            if key in entries:
                entries.pop(key, None)
                self._record_mutation(key, None)

    def close(self) -> None:
        """Flush pending mutations and release the directory handle.

        Closing is idempotent. A closed handle behaves as a disabled cache:
        reads return ``None`` and writes are ignored. This releases the
        directory descriptor without changing the bytes already published.
        """
        if self._closed:
            return
        self.flush()
        with self._lock:
            self._disable()
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": {}}
            self._pending_changes.clear()
            self._pending_mutations = 0
            self._dirty = False
            self._closed = True

    def flush(self) -> None:
        with self._lock:
            if self._closed:
                return
            if not self._dirty or not self._root_valid:
                return
            directory = self._directory
            if directory is None or not self._root_is_current():
                return
            keep = self._last_changed_key
            try:
                with self._file_lock(directory):
                    if self._pending_changes:
                        disk_entries, _invalid, _existed = self._read_payload()
                        merged: dict[str, dict[str, str]] = dict(disk_entries or {})
                        for key, change in self._pending_changes.items():
                            if change is None:
                                merged.pop(key, None)
                            else:
                                merged[key] = change
                        if keep is not None and keep in merged:
                            survivors = dict(merged)
                            surplus = len(survivors) - MAX_LOOKUP_CACHE_ENTRIES
                            if surplus > 0:
                                victims = sorted(k for k in survivors if k != keep)
                                victims.append(keep)
                                for victim in victims[:surplus]:
                                    survivors.pop(victim, None)
                            merged = survivors
                        else:
                            surplus = len(merged) - MAX_LOOKUP_CACHE_ENTRIES
                            if surplus > 0:
                                for victim in sorted(merged)[:surplus]:
                                    del merged[victim]
                        entries_to_write = merged
                    else:
                        current = self._entries_map()
                        entries_to_write = {}
                        if current is not None:
                            for key, raw_entry in current.items():
                                if isinstance(key, str):
                                    entry = _as_file_lookup_entry(raw_entry)
                                    if entry is not None:
                                        entries_to_write[key] = entry
                    payload = json.dumps(
                        {"version": LOOKUP_CACHE_VERSION, "entries": entries_to_write},
                        ensure_ascii=True,
                        indent=2,
                        sort_keys=True,
                    ).encode("utf-8")
                    directory.write_atomic(_CACHE_FILE_NAME, payload)
            except (OSError, ValueError, TypeError, RuntimeError):
                # The cache is an optimisation: keep the data in memory and retry
                # on the next flush rather than failing the load that triggered it.
                return
            self._data = {"version": LOOKUP_CACHE_VERSION, "entries": entries_to_write}
            self._dirty = False
            self._pending_mutations = 0
            self._pending_changes.clear()

    @property
    def hits(self) -> int:
        """Lookups answered from the cache so far."""
        return self._hits

    @property
    def misses(self) -> int:
        """Lookups that found no usable entry so far."""
        return self._misses


__all__ = [
    "DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL",
    "LOOKUP_CACHE_VERSION",
    "MAX_LOOKUP_CACHE_ENTRIES",
    "MAX_LOOKUP_CACHE_FILE_BYTES",
    "FileLookupCache",
]
