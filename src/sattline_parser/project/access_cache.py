"""Parser-owned signed project-level cache of resolved-access records.

This is a peer of
:class:`~sattline_parser.project.semantic_cache.UnitSemanticCache` under
``<cache_dir>/accesses`` with its own signed-envelope magic
(``SATTLINE-PARSER-ACCESSES-V1``), HMAC key file, identity domain, cache
version, and record schema version. It stores one signed record per project
state: the version 1
:class:`~sattline_parser.project.access_records.AccessRecord` pairing the
exact :class:`~sattline_parser.project.access_gate.AccessGateListing` with the
per-unit resolved-access tuples derived from that state.

Entry names join the parser cache identity (package version, grammar
fingerprint, code fingerprint, runtime identity, and the cache, record, and
gate schema versions) with the listing digest, so a changed project state is
an ordinary miss by name and a schema bump makes every older entry
unreachable before its payload is ever inspected. Source paths never enter
digests or entry names.

The signed JSON header records the cache version, the record schema version,
the gate schema version, the listing digest, and the parser, grammar, runtime,
and code identity components, so a load can reject a stale, foreign, or
wrong-version entry from its header before decoding the payload. Every entry
is wrapped in the shared signed-envelope machinery of
:mod:`~sattline_parser.project._store_envelope`, bound here to this store's
magic, key file name, and identity domain, so this store and its siblings run
one audited implementation.

A load verifies the envelope signatures and the header, decodes the record
strictly, and then requires the record's listing to equal the current listing
exactly and the payload key set to equal the listing unit keys, defense in
depth on top of what the entry name already implies. Any failure is a miss:
corruption increments ``corrupt_records``, cache, record, or gate schema
mismatches increment ``version_mismatches``, and a same-name entry whose
signed header or decoded record listing disagrees with the current listing
increments ``stale_candidates``. A listing that names a different entry is an
ordinary miss and never touches the stale counter. A hit returns the full
record; a partial record is never returned.

The cache root is opened through :class:`PrivateDirectory` with the same
privacy and revalidation rules as the sibling stores; a privacy refusal
disables the handle fail-closed. A read-only handle reads entries but never
creates a directory or key, writes, touches, or prunes. ``enabled=False``
skips reads and writes entirely. Writes are best effort and atomic:
:meth:`AccessCache.save` validates through ``encode_access_record`` and
returns ``True`` only after one durable atomic write; any validation,
encoding, key, or filesystem failure returns ``False`` and never raises, so
cache failures never become project load failures.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import sys
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Final

import regex
from lark import __version__ as lark_version

from sattline_parser.__version__ import __version__
from sattline_parser.grammar.resolved import grammar_fingerprint

from ._atomic import TEMP_SUFFIX, PrivateDirectory, temp_file_is_abandoned
from ._store_envelope import StoreEnvelope, StoreKeyCache, decode_body, encode_body
from .access_gate import ACCESS_GATE_SCHEMA_VERSION, AccessGateListing
from .access_records import (
    ACCESS_RECORD_SCHEMA_VERSION,
    AccessRecord,
    decode_access_record,
    encode_access_record,
)

__all__ = [
    "ACCESS_CACHE_VERSION",
    "MAX_ACCESS_CACHE_ENTRIES",
    "AccessCache",
    "AccessCacheStats",
]

ACCESS_CACHE_VERSION: Final = 1

_CACHE_MAGIC: Final = b"SATTLINE-PARSER-ACCESSES-V1\n"
#: Domain separation for the identity digest, distinct from the snapshot-key
#: and sibling-cache domains.
_IDENTITY_DOMAIN: Final = b"sattline-parser:access-cache\x00"
_KEY_DIR_NAME: Final = "accesses"
_ENTRY_SUFFIX: Final = ".json"
_IDENTITY_MARKER_NAME: Final = ".parser-identity"
_HMAC_KEY_NAME: Final = ".accesses-hmac-key"

#: Bound the number of entries in the access store. The cache is an
#: optimisation, not a store: past this many entries the least recently used
#: are dropped so a long-lived cache directory stays bounded. Project-level
#: records are larger than the per-unit semantic records, so the cap is
#: lower than the semantic store's.
MAX_ACCESS_CACHE_ENTRIES: Final = 256

#: The entry cap is also rechecked during a run, not only in ``prune``. It runs
#: every ``max_entries // 8`` writes (at most 64, at least 1).
_MAX_CAP_CHECK_INTERVAL: Final = 64

#: Another identity may share the cache directory during a rolling upgrade. Its
#: fresh entries are left alone; an abandoned identity's entries are removed
#: once they are this old.
_FOREIGN_IDENTITY_MAX_AGE_SECONDS: Final = 3600.0

#: The shared signed-envelope machinery bound to this store's magic, key file
#: name, and identity domain. Every envelope operation in this module delegates
#: to it.
_ENVELOPE: Final = StoreEnvelope(
    magic=_CACHE_MAGIC,
    key_name=_HMAC_KEY_NAME,
    identity_domain=_IDENTITY_DOMAIN,
    store_label="access cache",
)

_HEADER_READ_LIMIT: Final = _ENVELOPE.header_read_limit

#: The exception types a cache read, write, or maintenance pass can raise.
#: Everything within them is a miss or a refused write, never a project load
#: failure; anything else is a programming error and propagates.
_CACHE_FAILURE_EXCEPTIONS: Final = (OSError, ValueError, TypeError, RuntimeError)

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
#: Generated bytecode is not a parse input, and including it would make the
#: fingerprint change as modules are imported.
_FINGERPRINT_EXCLUDED_PARTS: Final = frozenset({"__pycache__"})
_FINGERPRINT_EXCLUDED_SUFFIXES: Final = frozenset({".pyc", ".pyo"})
#: Read once at import so the identity is stable even if the module attribute is
#: monkeypatched later.
_REGEX_VERSION: Final = regex.__version__


@lru_cache(maxsize=1)
def _code_fingerprint() -> str:
    """Digest every shipped parse input, including non-Python resources."""
    digest = hashlib.sha256()
    root = _PACKAGE_ROOT
    files: list[tuple[str, str]] = []
    pending: list[str] = [str(root)]
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                if entry.name in _FINGERPRINT_EXCLUDED_PARTS:
                    continue
                pending.append(entry.path)
            elif entry.is_file(follow_symlinks=False):
                suffix = os.path.splitext(entry.name)[1]
                if suffix in _FINGERPRINT_EXCLUDED_SUFFIXES:
                    continue
                relative = os.path.relpath(entry.path, root).replace(os.sep, "/")
                files.append((relative, entry.path))
    for relative, path in sorted(files):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        try:
            with open(path, "rb") as handle:
                digest.update(handle.read())
        except OSError:
            continue
        digest.update(b"\0")
    return digest.hexdigest()


def _interpreter_version() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}"


def _runtime_identity() -> str:
    """The parser stack a cached record depends on."""
    return f"lark={lark_version}\nregex={_REGEX_VERSION}\npython={_interpreter_version()}"


def _identity_text_for(fingerprint: str) -> str:
    """The full cache identity recorded in the marker and digested below.

    The cache, record, and gate schema versions all join the identity, so a
    schema bump makes every older entry unreachable by name before its payload
    is ever inspected.
    """
    return (
        f"{__version__}\n{grammar_fingerprint()}\n{fingerprint}\n{_runtime_identity()}\n"
        f"{ACCESS_CACHE_VERSION}\n{ACCESS_RECORD_SCHEMA_VERSION}\n{ACCESS_GATE_SCHEMA_VERSION}\n"
    )


# ---------------------------------------------------------------------------
# Stats snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessCacheStats:
    """A frozen snapshot of one handle's counters at call time."""

    hits: int
    misses: int
    saves: int
    corrupt_records: int
    version_mismatches: int
    stale_candidates: int


# ---------------------------------------------------------------------------
# Cache handle
# ---------------------------------------------------------------------------


class AccessCache:
    """Signed project-level store of version 1 access records.

    The backing store lives under ``<cache_dir>/accesses`` with its own signed
    envelope magic, HMAC key name, and cache identity. A read-only handle never
    creates a directory or key, writes, touches, or prunes entries. An
    ``enabled=False`` handle skips reads and writes entirely. Writes from a
    normal handle are fail-closed: :meth:`save` validates through
    ``encode_access_record`` and any validation, encoding, key, or filesystem
    failure returns ``False`` instead of raising, so cache failures never
    become project load failures.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        read_only: bool = False,
        enabled: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._read_only = read_only
        self._max_entries = MAX_ACCESS_CACHE_ENTRIES
        self._hits = 0
        self._misses = 0
        self._saves = 0
        self._corrupt_records = 0
        self._version_mismatches = 0
        self._stale_candidates = 0
        self._fingerprint = ""
        self._identity = ""
        self._writes_since_cap = 0
        self._root: PrivateDirectory | None = None
        self._directory: PrivateDirectory | None = None
        self._keys = StoreKeyCache(_ENVELOPE)
        try:
            expanded = Path(cache_dir).expanduser().resolve()
        except (OSError, RuntimeError):
            expanded = Path(cache_dir).expanduser()
        self.cache_dir = expanded / _KEY_DIR_NAME
        if not enabled:
            # An explicit kill switch: the handle never touches the filesystem.
            return
        try:
            root = PrivateDirectory.open(expanded, create=not read_only)
        except OSError:
            return
        if root is None:
            # A privacy refusal disables the handle fail-closed.
            return
        directory = PrivateDirectory.child(root, _KEY_DIR_NAME, create=not read_only)
        if directory is None:
            root.close()
            return
        self._root = root
        self._directory = directory
        self.cache_dir = directory.path
        try:
            self._fingerprint = _code_fingerprint()
        except OSError:
            self._disable()
            return
        self._identity = _ENVELOPE.identity_digest(self._identity_text())
        self._enabled = True

    @property
    def enabled(self) -> bool:
        """Whether the cache could establish a private, user-owned directory."""
        with self._lock:
            return self._enabled

    @property
    def read_only(self) -> bool:
        """Whether this handle reads entries and never writes or maintains them."""
        return self._read_only

    @property
    def hits(self) -> int:
        """Cache loads that returned a validated record so far."""
        with self._lock:
            return self._hits

    @property
    def misses(self) -> int:
        """Cache loads that found no servable record so far."""
        with self._lock:
            return self._misses

    @property
    def saves(self) -> int:
        """Durable atomic writes completed so far."""
        with self._lock:
            return self._saves

    @property
    def corrupt_records(self) -> int:
        """Loads that found a corrupt or tampered entry so far."""
        with self._lock:
            return self._corrupt_records

    @property
    def version_mismatches(self) -> int:
        """Loads that found a cache, record, or gate schema mismatch so far."""
        with self._lock:
            return self._version_mismatches

    @property
    def stale_candidates(self) -> int:
        """Loads that found a same-name entry whose header or record listing disagrees.

        The entry name already joins the identity with the current listing
        digest, so a same-name entry whose signed header names a different
        listing digest, or whose decoded record carries a different listing, is
        a candidate for a refreshed save rather than a servable hit. A listing
        that names a different entry is an ordinary miss and never reaches this
        counter.
        """
        with self._lock:
            return self._stale_candidates

    @property
    def stats(self) -> AccessCacheStats:
        """A frozen snapshot of every counter at call time."""
        with self._lock:
            return AccessCacheStats(
                hits=self._hits,
                misses=self._misses,
                saves=self._saves,
                corrupt_records=self._corrupt_records,
                version_mismatches=self._version_mismatches,
                stale_candidates=self._stale_candidates,
            )

    def _identity_text(self) -> str:
        return _identity_text_for(self._fingerprint)

    def close(self) -> None:
        """Release this handle's descriptors; further operations are refused.

        Idempotent: closing an already-closed handle changes nothing.
        """
        with self._lock:
            self._disable()

    def _disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._keys.clear()
            if self._directory is not None:
                self._directory.close()
                self._directory = None
            if self._root is not None:
                self._root.close()
                self._root = None

    def _ready_directory(self) -> PrivateDirectory | None:
        directory = self._directory
        if not self._enabled or directory is None:
            return None
        if not directory.revalidate():
            self._disable()
            return None
        return directory

    def _directory_key(self, directory: PrivateDirectory, *, create: bool = False) -> bytes | None:
        """The HMAC key for *directory*, cached per handle while its file is unchanged."""
        return self._keys.key(directory, create=create)

    def _entry_name(self, listing: AccessGateListing) -> str:
        """The entry file name: parser identity prefix plus the listing digest.

        Source paths are deliberately absent: they never enter digests or entry
        names.
        """
        return f"{self._identity}-{listing.digest}{_ENTRY_SUFFIX}"

    def _entry_meta(self, listing: AccessGateListing) -> dict[str, object]:
        """The signed header metadata recorded for one entry.

        The listing digest enables early stale rejection: a load whose current
        listing hashes differently rejects a same-name entry from its header
        without decoding the payload.
        """
        return {
            "cache_version": ACCESS_CACHE_VERSION,
            "record_schema_version": ACCESS_RECORD_SCHEMA_VERSION,
            "gate_schema_version": ACCESS_GATE_SCHEMA_VERSION,
            "listing_digest": listing.digest,
            "parser_version": __version__,
            "grammar": grammar_fingerprint(),
            "runtime": _runtime_identity(),
            "code": self._fingerprint,
        }

    def _identity_meta_matches(self, header: dict[str, object]) -> bool:
        return (
            header.get("parser_version") == __version__
            and header.get("grammar") == grammar_fingerprint()
            and header.get("runtime") == _runtime_identity()
            and header.get("code") == self._fingerprint
        )

    def load(self, listing: AccessGateListing) -> AccessRecord | None:
        """Return the cached record for the current listing, or ``None``.

        The entry name already joins the identity with the listing digest, so
        a listing that names a different entry is an ordinary miss. A same-name
        entry must pass the envelope signatures, the header version and
        identity checks, a strict decode, an exact listing equality against the
        current listing, and the payload key set check; any failure increments
        the matching counter on top of ``misses`` and returns ``None``. Only a
        same-name entry whose signed header or decoded record listing disagrees
        increments ``stale_candidates``. A hit returns the full
        :class:`AccessRecord`; a partial record is never returned.
        """
        with self._lock:
            if not self._enabled:
                self._misses += 1
                return None
            try:
                record = self._load_validated(listing)
            except _CACHE_FAILURE_EXCEPTIONS:
                # Cache corruption is always a miss.
                record = None
            if record is None:
                self._misses += 1
                return None
            self._hits += 1
            return record

    def _load_validated(self, listing: AccessGateListing) -> AccessRecord | None:
        directory = self._ready_directory()
        if directory is None:
            return None
        key_bytes = self._directory_key(directory)
        if key_bytes is None:
            return None
        name = self._entry_name(listing)
        valid = self._read_valid_header(directory, name, key_bytes, listing)
        if valid is None:
            return None
        _header, payload_signature, header_bytes = valid
        payload_offset = _ENVELOPE.payload_offset(header_bytes)
        body = directory.read_from(name, payload_offset)
        if body is None:
            return None
        if not _ENVELOPE.payload_signature_matches(payload_signature, key_bytes, header_bytes, body):
            self._corrupt_records += 1
            return None
        record = self._decode_record(body, listing)
        if record is None:
            return None
        if not self._read_only:
            # Touch on a hit so the entry cap approximates least-recently-used
            # eviction. A read-only handle leaves the cache untouched.
            directory.touch(name)
        return record

    def _read_valid_header(
        self,
        directory: PrivateDirectory,
        name: str,
        key_bytes: bytes,
        listing: AccessGateListing,
    ) -> tuple[dict[str, object], bytes, bytes] | None:
        """Read and validate the signed header, classifying failures into counters.

        Returns the header, the payload signature, and the raw header bytes. A
        missing entry is an ordinary miss; corruption and version mismatches
        increment their own counters; a same-name header that names a different
        listing digest is a stale candidate.
        """
        prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
        if prefix is None:
            return None
        head = _ENVELOPE.split_head(prefix)
        if head is None:
            self._corrupt_records += 1
            return None
        header_signature, payload_signature, header_bytes = head
        if not _ENVELOPE.signature_matches(header_signature, key_bytes, header_bytes):
            self._corrupt_records += 1
            return None
        header = _ENVELOPE.parse_header_object(header_bytes)
        if header is None:
            self._corrupt_records += 1
            return None
        if header.get("cache_version") != ACCESS_CACHE_VERSION:
            self._version_mismatches += 1
            return None
        if header.get("record_schema_version") != ACCESS_RECORD_SCHEMA_VERSION:
            self._version_mismatches += 1
            return None
        if header.get("gate_schema_version") != ACCESS_GATE_SCHEMA_VERSION:
            self._version_mismatches += 1
            return None
        if header.get("listing_digest") != listing.digest:
            # A same-name entry whose signed header names a different listing:
            # stale, never served and never counted as corruption.
            self._stale_candidates += 1
            return None
        if not self._identity_meta_matches(header):
            self._corrupt_records += 1
            return None
        return header, payload_signature, header_bytes

    def _decode_record(self, body: bytes, listing: AccessGateListing) -> AccessRecord | None:
        """Decode the payload strictly and verify it against the current listing.

        The decoded record's listing must equal the current listing exactly and
        its payload key set must equal the listing unit keys, defense in depth
        on top of the entry name. A same-name record whose listing disagrees is
        a stale candidate; any shape or key-set violation is corruption.
        """
        payload = decode_body(body, path="access record")
        if payload is None:
            self._corrupt_records += 1
            return None
        schema = payload.get("schema_version")
        if isinstance(schema, bool) or not isinstance(schema, int):
            self._corrupt_records += 1
            return None
        if schema != ACCESS_RECORD_SCHEMA_VERSION:
            self._version_mismatches += 1
            return None
        try:
            record = decode_access_record(payload)
        except ValueError:
            self._corrupt_records += 1
            return None
        if record.listing != listing:
            # A same-name, well-formed entry whose decoded record listing
            # disagrees with the current listing: stale, never served.
            self._stale_candidates += 1
            return None
        if set(record.accesses) != {entry.unit_key for entry in listing.units}:
            self._corrupt_records += 1
            return None
        return record

    def save(self, listing: AccessGateListing, record: AccessRecord) -> bool:
        """Store one version 1 record, returning whether it was stored.

        The record's listing must equal *listing* exactly, and validation runs
        through ``encode_access_record``: a strict decode round trip over the
        listing, the row invariants, the canonical row order, and the payload
        key set all fail closed. A disabled or read-only handle and any
        encoding, key, or filesystem failure return ``False`` and never raise.
        ``True`` is returned only after the entry reached disk through one
        durable atomic write.
        """
        with self._lock:
            if not self._enabled or self._read_only:
                return False
            try:
                return self._save_validated(listing, record)
            except _CACHE_FAILURE_EXCEPTIONS:
                # A cache write failure must not fail a load.
                return False

    def _save_validated(self, listing: AccessGateListing, record: AccessRecord) -> bool:
        if record.listing != listing:
            return False
        directory = self._ready_directory()
        if directory is None:
            return False
        payload = encode_access_record(record)
        body = encode_body(payload)
        key_bytes = self._directory_key(directory, create=True)
        if key_bytes is None:
            return False
        meta = self._entry_meta(listing)
        _ENVELOPE.write_entry(directory, self._entry_name(listing), meta, body, key=key_bytes)
        self._saves += 1
        self._writes_since_cap += 1
        if self._writes_since_cap >= self._cap_check_interval():
            self._writes_since_cap = 0
            with contextlib.suppress(OSError):
                self._enforce_entry_cap(directory)
        return True

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------

    def prune(self) -> None:
        """Remove foreign-identity, temporary, and excess entries.

        Entry names start with the digest of the identity they were written
        under, so foreign entries are compared by file name rather than by
        decoding a payload; an abandoned foreign identity's entries are removed
        once they are old enough, while a fresh one is left alone. Abandoned
        temporary files are removed and the least recently used entries past
        the configured cap are evicted. A disabled or read-only handle removes
        nothing, and any failure is swallowed: cache maintenance is best effort.
        """
        if self._read_only:
            return
        with self._lock:
            if not self._enabled:
                return
            try:
                self._prune_locked()
            except _CACHE_FAILURE_EXCEPTIONS:
                # Cache maintenance is best effort.
                return

    def _prune_locked(self) -> None:
        directory = self._ready_directory()
        if directory is None:
            return
        self._prune_temporary_files(directory)
        self._prune_foreign_identities(directory)
        self._enforce_entry_cap(directory)
        # An unwritable marker only means the next prune runs again.
        with contextlib.suppress(OSError):
            directory.write_atomic(_IDENTITY_MARKER_NAME, self._identity_text().encode("ascii"))

    def _prune_temporary_files(self, directory: PrivateDirectory) -> None:
        for name in directory.names():
            if not name.endswith(TEMP_SUFFIX):
                continue
            info = directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            if temp_file_is_abandoned(directory.path / name):
                directory.unlink(name)

    def _prune_foreign_identities(self, directory: PrivateDirectory) -> None:
        prefix = f"{self._identity}-"
        cutoff = time.time() - _FOREIGN_IDENTITY_MAX_AGE_SECONDS
        for name in directory.names():
            if not name.endswith(_ENTRY_SUFFIX) or name.startswith(prefix):
                continue
            info = directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
                continue
            directory.unlink(name)

    def _cap_check_interval(self) -> int:
        return max(1, min(_MAX_CAP_CHECK_INTERVAL, self._max_entries // 8))

    def _enforce_entry_cap(self, directory: PrivateDirectory) -> None:
        """Drop the least recently used entries past the configured cap."""
        names = [name for name in directory.names() if name.endswith(_ENTRY_SUFFIX)]
        if len(names) <= self._max_entries:
            return
        entries: list[tuple[int, str]] = []
        for name in names:
            info = directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            entries.append((info.st_mtime_ns, name))
        excess = len(entries) - self._max_entries
        if excess <= 0:
            return
        entries.sort()
        for _, name in entries[:excess]:
            directory.unlink(name)
