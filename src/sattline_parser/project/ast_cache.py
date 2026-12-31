"""Parser-owned per-file AST cache.

Each parsed ``BasePicture`` is stored in an HMAC-signed envelope keyed by
code path and source mode. The payload is the compact typed AST codec in
:mod:`~sattline_parser.project.ast_codec`, never a pickle, so decoding can
rebuild only registered model classes with exact wire types, canonical slots,
shared identity, and bounded sizes. The cache namespace and version belong to
``sattline-parser`` (``FILE_AST_CACHE_VERSION``, a distinct file-format magic),
so a cache written by another tool never cross-reads. The key also includes the
package version, the resolved grammar fingerprint, the ``lark``, ``regex``, and
interpreter versions, and a fingerprint of every regular file shipped in the
package, so an upgrade that changes the AST shape, fixes a transformer, changes
decoding, changes the parser stack, or edits a grammar resource cannot serve an
old entry. Bytecode caches are excluded because they are generated output, not
parse input. Path, mode, and the source revision are validated before a cached
AST is trusted: a ``mtime_ns`` + ``size`` stat snapshot is the cheap filter, and
the SHA-256 of the source bytes decides, so an edit that preserves the size and
lands inside the filesystem's mtime granularity is still a miss. Entry names
carry the cache identity as a prefix, so entries left by another identity are
pruned by file name without reading a single payload.

The envelope carries a small signed JSON header in front of the encoded AST.
The header repeats the entry metadata (source path, mode, stat snapshot,
identity), so pruning can drop an entry whose recorded source path has vanished
without decoding a payload it cannot trust. The header is covered by its own
HMAC and the payload signature covers both, so a header cannot be paired with a
different payload. Old pickle envelopes and older payload versions are misses.

The HMAC key lives beside the entries, so the signature only proves that an
entry was written by whoever could write that directory. It is not a defence
against a user who can modify the cache directory, and it is not meant to be:
a directory proven private is the real boundary. On POSIX that means ownership
plus mode ``0700`` and every parent directory free of another user's write
access; on Windows it means a security descriptor whose owner is this user and
whose DACL grants write access to nobody else. The directory descriptor is
opened once with ``O_DIRECTORY | O_NOFOLLOW``, its ``(st_dev, st_ino)`` is
recorded, and every entry and key operation runs relative to it, so a directory
that is renamed and replaced after construction is refused instead of written
into. The cache is disabled (fail closed) when the root, its parent chain, or
the ``file_ast`` subdirectory cannot be proven private, rather than tightening a
directory someone else can write. Treat a cache directory as private to one
user, and never point ``cache_dir`` at a shared location.

A worker process constructs a **read-only** handle: it reads entries and never
prunes, rewrites the identity marker, touches an entry's mtime, or writes one.
The parent owns every mutation, so the key and the entry signatures stay
single-process even when parsing is parallel.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TypeGuard

import regex
from lark import __version__ as lark_version

from sattline_parser.__version__ import __version__
from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.grammar.resolved import grammar_fingerprint
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.freeze import copy_frozen_ast
from sattline_parser.source_io import private_cache_dir

from ._atomic import TEMP_SUFFIX, PrivateDirectory
from ._atomic import temp_file_is_abandoned as _temp_file_is_abandoned
from ._code_identity import compute_code_fingerprint, compute_runtime_identity, interpreter_version
from .ast_codec import AstCodecError, DecodeProfile, decode_payload, encode_payload, profile_decode_payloads
from .load_stats import LoadStatsTracker
from .models import CacheDisabledReason
from .source_proof import SourceSnapshot

FILE_AST_CACHE_VERSION = 20

_CACHE_MAGIC = b"SATTLINE-PARSER-AST-V2\n"
_HMAC_KEY_NAME = ".pickle-hmac-key"
_HMAC_KEY_SIZE = 32
_KEY_DIR_NAME = "file_ast"
_IDENTITY_MARKER_NAME = ".parser-identity"
_PACKAGE_ROOT = Path(__file__).resolve().parents[1]

#: A header larger than this is not one this package wrote. The header holds a
#: handful of short strings and integers; refusing a larger one keeps a hostile
#: length prefix from allocating an arbitrary buffer.
_MAX_HEADER_BYTES = 4096
_SIGNATURE_SIZE = 64
_HEADER_LENGTH_WIDTH = 8
_HEADER_READ_LIMIT = len(_CACHE_MAGIC) + 2 * _SIGNATURE_SIZE + 2 + _HEADER_LENGTH_WIDTH + _MAX_HEADER_BYTES

#: The cache is an optimisation, not a store: past this many entries the least
#: recently used are dropped so a long-lived cache directory stays bounded. A
#: library caller can override it with ``FileASTCache(max_entries=...)``.
MAX_AST_CACHE_ENTRIES = 1024

#: The entry cap is also rechecked during a run, not only at startup. Eviction
#: stats every entry, so it runs every ``max_entries // 8`` writes (at most 64,
#: at least 1): a long run then overshoots the cap by at most that many entries.
_MAX_CAP_CHECK_INTERVAL = 64

#: Another package/identity may be sharing the cache directory during a rolling
#: upgrade or two alternating processes. Its fresh entries are left alone so
#: the two versions do not delete each other's work; an abandoned identity's
#: entries are removed once they are this old.
_FOREIGN_IDENTITY_MAX_AGE_SECONDS = 3600.0

#: Read once at import so the identity is stable even if the module attribute is
#: monkeypatched later.
_REGEX_VERSION = regex.__version__

#: Discard tracker for standalone cache calls outside a measured project load.
_DISCARD_STATS = LoadStatsTracker()


@lru_cache(maxsize=1)
def _code_fingerprint() -> str:
    """Digest every shipped parse input, including non-Python resources.

    The package is the unit of identity. A hand-maintained list of source
    directories has repeatedly missed an input, and a resource such as
    ``preprocessing/scanner_tokens.json`` is as parse-relevant as a module.
    Bytecode caches are generated output, so they are excluded. Directory
    entries are scanned with ``os.scandir`` directly so one construction does
    not allocate a ``Path`` per file or walk the package twice.
    """
    return compute_code_fingerprint(_PACKAGE_ROOT)


def _interpreter_version() -> str:
    """The interpreter version the cache entry was written by."""
    return interpreter_version()


def _runtime_identity() -> str:
    """The parser stack a cached AST depends on.

    Lark and ``regex`` are upgradable inside their pins, and a patch release can
    change how a grammar is compiled or how a terminal is matched. The
    interpreter version decides the codec runtime behaviour and some regex behaviour.
    Recording all three makes an upgrade a cache miss instead of a body parsed
    by one parser stack and read under another.
    """
    return compute_runtime_identity(
        lark=lark_version,
        regex_version=_REGEX_VERSION,
        python=_interpreter_version(),
    )


def _identity_text_for(fingerprint: str) -> str:
    """The full cache identity recorded in the marker and digested below."""
    return f"{FILE_AST_CACHE_VERSION}\n{__version__}\n{grammar_fingerprint()}\n{_runtime_identity()}\n{fingerprint}\n"


def _identity_digest(identity_text: str) -> str:
    """The digest that prefixes every entry file name.

    Pruning compares this prefix, so an entry left by another package version,
    grammar, parser stack, or code fingerprint is removed by name without
    reading it.
    """
    return hashlib.sha256(identity_text.encode("utf-8")).hexdigest()


def _current_identity() -> tuple[str, str] | None:
    """The current ``(identity_digest, identity_text)``, or ``None`` when unavailable."""
    try:
        fingerprint = _code_fingerprint()
    except OSError:
        return None
    identity_text = _identity_text_for(fingerprint)
    return _identity_digest(identity_text), identity_text


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _as_data_dict(value: object) -> dict[object, object] | None:
    return value if _is_object_dict(value) else None


def _verified_source_snapshot(
    path: Path,
    *,
    mtime_ns: object,
    size: object,
    digest: object,
    stats: LoadStatsTracker | None = None,
) -> SourceSnapshot | None:
    """The source snapshot matching the recorded entry metadata, or ``None``.

    ``(mtime_ns, size)`` is the cheap filter; a match is confirmed by hashing
    the current bytes, so an edit that keeps the size and lands inside the
    filesystem's mtime granularity is still a miss.
    """
    if not isinstance(mtime_ns, int) or not isinstance(size, int) or not isinstance(digest, str):
        return None
    tracker = _DISCARD_STATS if stats is None else stats
    tracker.files_stat_ed += 1
    stat_result = _safe_stat(path)
    if stat_result is None or stat_result.st_mtime_ns != mtime_ns or stat_result.st_size != size:
        return None
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return None
    tracker.bytes_read += len(raw_bytes)
    tracker.bytes_hashed += len(raw_bytes)
    actual = hashlib.sha256(raw_bytes).hexdigest()
    if not hmac.compare_digest(actual, digest):
        return None
    return SourceSnapshot(
        path=path,
        size=len(raw_bytes),
        mtime_ns=stat_result.st_mtime_ns,
        ctime_ns=stat_result.st_ctime_ns,
        sha256=actual,
    )


def _safe_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _is_regular_file(path: Path) -> bool:
    """Whether *path* is a regular file, never following a symlink."""
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode)


def _code_path_key(code_path: Path) -> str:
    """A stable cache identity for a code path.

    Resolves the path so the same file reached via a symlink, relative path, or
    alternate spelling shares one cache entry and one meta validation.
    """
    try:
        return str(code_path.resolve())
    except (OSError, RuntimeError):
        return str(code_path)


# ---------------------------------------------------------------------------
# The signed envelope
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _SignedEntry:
    """One parsed envelope: both signatures, the JSON header, and the payload."""

    header_signature: bytes
    payload_signature: bytes
    header: bytes
    payload: bytes


def _split_head(raw: bytes) -> tuple[bytes, bytes, bytes] | None:
    """Split off both signatures and the JSON header, ignoring the payload."""
    if not raw.startswith(_CACHE_MAGIC):
        return None
    offset = len(_CACHE_MAGIC)
    header_signature = raw[offset : offset + _SIGNATURE_SIZE]
    offset += _SIGNATURE_SIZE
    if len(header_signature) != _SIGNATURE_SIZE or raw[offset : offset + 1] != b"\n":
        return None
    offset += 1
    payload_signature = raw[offset : offset + _SIGNATURE_SIZE]
    offset += _SIGNATURE_SIZE
    if len(payload_signature) != _SIGNATURE_SIZE or raw[offset : offset + 1] != b"\n":
        return None
    offset += 1
    length_field = raw[offset : offset + _HEADER_LENGTH_WIDTH]
    offset += _HEADER_LENGTH_WIDTH
    if len(length_field) != _HEADER_LENGTH_WIDTH or not length_field.isdigit():
        return None
    header_length = int(length_field)
    if header_length > _MAX_HEADER_BYTES:
        return None
    header = raw[offset : offset + header_length]
    if len(header) != header_length:
        return None
    return header_signature, payload_signature, header


def _split_entry(raw: bytes) -> _SignedEntry | None:
    """Split one complete envelope, or return ``None`` when it is malformed."""
    head = _split_head(raw)
    if head is None:
        return None
    header_signature, payload_signature, header = head
    offset = len(_CACHE_MAGIC) + _SIGNATURE_SIZE + 1 + _SIGNATURE_SIZE + 1 + _HEADER_LENGTH_WIDTH + len(header)
    return _SignedEntry(
        header_signature=header_signature,
        payload_signature=payload_signature,
        header=header,
        payload=raw[offset:],
    )


def _entry_header(payload: object) -> bytes:
    """The signed JSON metadata header for *payload*.

    Only a string key and a string or integer value survive, so the header can
    never carry an arbitrary encoded payload or a value a JSON reader could not
    round-trip.
    """
    data = _as_data_dict(payload)
    raw_meta = data.get("meta") if data is not None else None
    meta = _as_data_dict(raw_meta) or {}
    safe = {
        key: value
        for key, value in meta.items()
        if isinstance(key, str) and isinstance(value, (str, int)) and not isinstance(value, bool)
    }
    return json.dumps(safe, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _payload_body(payload: object) -> bytes:
    """Encode the version and AST of a logical cache payload."""
    data = _as_data_dict(payload)
    if data is None:
        raise TypeError("AST cache payload must be a mapping")
    version = data.get("version")
    if type(version) is not int:
        raise TypeError("AST cache payload version must be an integer")
    return encode_payload(version, data.get("ast"))


def _encode_entry(payload: object, key: bytes) -> bytes:
    """Encode *payload* into a signed envelope ready for one atomic write."""
    header = _entry_header(payload)
    body = _payload_body(payload)
    header_signature = hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
    payload_signature = hmac.new(key, header + b"\n" + body, hashlib.sha256).hexdigest().encode("ascii")
    length_field = f"{len(header):0{_HEADER_LENGTH_WIDTH}d}".encode("ascii")
    return b"".join(
        [
            _CACHE_MAGIC,
            header_signature,
            b"\n",
            payload_signature,
            b"\n",
            length_field,
            header,
            body,
        ]
    )


def _signature_matches(signature: bytes, key: bytes, data: bytes) -> bool:
    expected = hmac.new(key, data, hashlib.sha256).hexdigest().encode("ascii")
    return hmac.compare_digest(signature, expected)


def _payload_signature_matches(signature: bytes, key: bytes, header: bytes, payload: bytes) -> bool:
    """Verify a payload signature without joining the header and payload in memory."""
    mac = hmac.new(key, header, hashlib.sha256)
    mac.update(b"\n")
    mac.update(payload)
    expected = mac.hexdigest().encode("ascii")
    return hmac.compare_digest(signature, expected)


def _decode_entry(raw: bytes, key: bytes) -> _SignedEntry | None:
    """Verify both signatures of *raw*, returning the entry or ``None``."""
    entry = _split_entry(raw)
    if entry is None:
        return None
    if not _signature_matches(entry.header_signature, key, entry.header):
        return None
    if not _payload_signature_matches(entry.payload_signature, key, entry.header, entry.payload):
        return None
    return entry


def _decode_header(raw: bytes, key: bytes) -> JsonObject | None:
    """Verify *raw*'s header signature and decode its JSON metadata.

    The header signature is independent of the payload, so pruning can trust
    the recorded source path without reading, let alone decoding, the body.
    """
    head = _split_head(raw)
    if head is None:
        return None
    header_signature, _, header = head
    if not _signature_matches(header_signature, key, header):
        return None
    try:
        decoded = json.loads(header)
    except ValueError:
        return None
    if not _is_object_dict(decoded):
        return None
    return require_json_object(decoded, path="header")


def _read_key(directory: PrivateDirectory) -> bytes | None:
    """Read the HMAC key through the validated directory handle."""
    key = directory.read(_HMAC_KEY_NAME)
    if key is None or len(key) != _HMAC_KEY_SIZE:
        return None
    return key


def _load_or_create_key(directory: PrivateDirectory) -> bytes | None:
    """Read the cache key, or install one in a directory proven private.

    The directory is revalidated here, not only at construction: an existing
    key is returned only after the handle still names the directory it
    recorded. A key file that exists with the wrong length is left alone and
    disables the cache, because deleting it could race a writer that has created
    the file but not yet written its bytes.
    """
    if not directory.revalidate():
        return None
    existing_key = _read_key(directory)
    if existing_key is not None:
        return existing_key
    if directory.stat(_HMAC_KEY_NAME) is not None:
        return None
    return _install_key(directory, secrets.token_bytes(_HMAC_KEY_SIZE))


def _install_key(directory: PrivateDirectory, key: bytes) -> bytes | None:
    """Publish *key* without ever clobbering a key another writer installed.

    The bytes are written to a unique temporary sibling and flushed to disk
    before the name exists, then a hard link publishes the complete file. A
    concurrent writer either wins the link or reads the winner's key, so no
    reader ever sees a partial key and no writer deletes one it does not own.
    A filesystem without hard links falls back to an exclusive create, which
    keeps the no-clobber rule but not the complete-bytes guarantee.
    """
    temp_name = f"{_HMAC_KEY_NAME}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    try:
        try:
            created = directory.create_exclusive(temp_name, key)
        except FileExistsError:
            return None
        if not created:
            return None
        try:
            directory.link(temp_name, _HMAC_KEY_NAME)
        except FileExistsError:
            return _read_key(directory)
        except OSError:
            return _create_key_exclusively(directory, key)
        return key
    finally:
        directory.unlink(temp_name)


def _create_key_exclusively(directory: PrivateDirectory, key: bytes) -> bytes | None:
    """Create the key with ``O_EXCL`` when the filesystem has no hard links."""
    try:
        created = directory.create_exclusive(_HMAC_KEY_NAME, key)
    except FileExistsError:
        return _read_key(directory)
    if not created:
        return None
    return key


def _read_entry(directory: PrivateDirectory, name: str) -> object | None:
    """Read, verify, and decode one entry, or return ``None``.

    A read never creates the key. The documented invariant is that the key is
    created by the single writing process, so a missing key means the entry
    cannot be verified: a miss, not a reason to write a new key under a reader.
    """
    key = _read_key(directory)
    if key is None:
        return None
    raw = directory.read(name)
    if raw is None:
        return None
    entry = _decode_entry(raw, key)
    if entry is None:
        return None
    try:
        return decode_payload(entry.payload, expected_version=FILE_AST_CACHE_VERSION, validate=False)
    except Exception:  # noqa: BLE001 - a bad cache entry is a miss, never a load failure
        return None


_TEST_HOOKS = (_read_entry,)


def _write_entry(
    directory: PrivateDirectory,
    name: str,
    payload: object,
    *,
    key: bytes | None = None,
) -> None:
    """Encode and publish one entry relative to the validated directory handle."""
    if key is None:
        key = _load_or_create_key(directory)
    if key is None:
        raise OSError(f"Could not create the AST cache HMAC key for {directory.path}")
    directory.write_atomic(name, _encode_entry(payload, key))


def _read_entry_header(
    directory: PrivateDirectory,
    name: str,
    *,
    key: bytes | None = None,
) -> JsonObject | None:
    """Read only an entry's signed metadata header, without decoding anything."""
    if key is None:
        key = _read_key(directory)
    if key is None:
        return None
    prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
    if prefix is None:
        return None
    return _decode_header(prefix, key)


class FileASTCache:
    """Per-file AST cache keyed by code path and source mode.

    The backing store lives under ``<cache_dir>/file_ast`` so it never collides
    with the file-lookup cache. A ``read_only`` handle is for a worker process
    or thread: it reads entries and never prunes, rewrites the identity marker,
    touches an entry, or writes one. Public operations, hit and miss counters,
    cached-key state, and bound stat tracker updates are serialized by one
    handle lock, so a read-only handle may be shared for concurrent reads.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        max_entries: int = MAX_AST_CACHE_ENTRIES,
        read_only: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self.cache_dir = cache_dir / _KEY_DIR_NAME
        self._enabled = False
        self._read_only = read_only
        self._max_entries = max(0, max_entries)
        self._startup_pruned_entries = 0
        self._hits = 0
        self._misses = 0
        self._fingerprint = ""
        self._identity = ""
        self._stats = LoadStatsTracker()
        self._writes_since_cap = 0
        self._root: PrivateDirectory | None = None
        self._directory: PrivateDirectory | None = None
        self._cached_key: bytes | None = None
        self._cached_key_signature: tuple[int, int, int, int] | None = None
        try:
            expanded = Path(cache_dir).expanduser().resolve()
        except (OSError, RuntimeError):
            expanded = Path(cache_dir).expanduser()
        self.cache_dir = expanded / _KEY_DIR_NAME
        # Validate the root before touching the subdirectory. A cache under a
        # directory owned by another user must never be read, since that user
        # can plant both the HMAC key and a matching payload. A read-only handle
        # never creates a level: the parent already did.
        try:
            root = PrivateDirectory.open(expanded, create=not read_only)
        except OSError:
            return
        if root is None:
            return
        directory = PrivateDirectory.child(root, _KEY_DIR_NAME, create=not read_only)
        if directory is None:
            root.close()
            return
        self._root = root
        self._directory = directory
        self.cache_dir = directory.path
        try:
            # The fingerprint walks the installed package. An install shape
            # without readable source files disables the cache; it must not
            # fail the load that would otherwise parse successfully.
            self._fingerprint = _code_fingerprint()
        except OSError:
            self._disable()
            return
        self._identity = _identity_digest(self._identity_text())
        self._enabled = True
        if self._read_only:
            # A worker never mutates the cache, so it never prunes or rewrites
            # the identity marker. Only the parent does maintenance.
            return
        try:
            self._startup_pruned_entries = self._initial_prune(directory)
        except OSError:
            self._disable()

    @property
    def enabled(self) -> bool:
        """Whether the cache could establish a private, user-owned directory."""
        with self._lock:
            return self._enabled

    def revalidate(self) -> bool:
        """Whether the held directory still matches the identity it opened.

        A handle whose directory was renamed, replaced, symlinked, or widened
        disables itself and returns ``False``. Callers that pool handles (such
        as a worker process) use this to drop and recreate a handle after a
        transient directory change.
        """
        with self._lock:
            return self._ready_directory() is not None

    @property
    def read_only(self) -> bool:
        """Whether this handle reads entries and never writes or maintains them."""
        return self._read_only

    @property
    def hits(self) -> int:
        """Cache reads that returned an AST so far."""
        with self._lock:
            return self._hits

    @property
    def misses(self) -> int:
        """Cache reads that found no usable entry so far."""
        with self._lock:
            return self._misses

    def bind_stats(self, stats: LoadStatsTracker) -> None:
        """Attach the load tracker that receives this handle's measured work."""
        with self._lock:
            self._stats = stats

    def _identity_text(self) -> str:
        """The full cache identity, recorded in the marker and digested below."""
        return _identity_text_for(self._fingerprint)

    def close(self) -> None:
        """Release this handle's descriptors; further operations are refused."""
        with self._lock:
            self._disable()

    def _disable(self) -> None:
        """Refuse this handle for the rest of the process and release its descriptors."""
        with self._lock:
            self._enabled = False
            self._cached_key = None
            self._cached_key_signature = None
            if self._directory is not None:
                self._directory.close()
            if self._root is not None:
                self._root.close()

    def _directory_key(self, directory: PrivateDirectory, *, create: bool = False) -> bytes | None:
        """The HMAC key for *directory*, cached per handle while its file is unchanged."""
        info = directory.stat(_HMAC_KEY_NAME)
        if info is not None and stat.S_ISREG(info.st_mode):
            signature = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if self._cached_key is not None and self._cached_key_signature == signature:
                return self._cached_key
            key = _read_key(directory)
            if key is not None:
                self._cached_key = key
                self._cached_key_signature = signature
                return key
            self._cached_key = None
            self._cached_key_signature = None
            return None
        if info is not None:
            # A non-regular key file (for example a symlink) disables reads and
            # is never replaced by this handle.
            self._cached_key = None
            self._cached_key_signature = None
            return None
        self._cached_key = None
        self._cached_key_signature = None
        if not create:
            return None
        key = _load_or_create_key(directory)
        if key is None:
            return None
        created_info = directory.stat(_HMAC_KEY_NAME)
        if created_info is not None and stat.S_ISREG(created_info.st_mode):
            self._cached_key = key
            self._cached_key_signature = (
                created_info.st_ino,
                created_info.st_size,
                created_info.st_mtime_ns,
                created_info.st_ctime_ns,
            )
        return key

    def _ready_directory(self) -> PrivateDirectory | None:
        """The held directory when it still matches its recorded identity."""
        directory = self._directory
        if not self._enabled or directory is None:
            return None
        if not directory.revalidate():
            self._disable()
            return None
        return directory

    def _initial_prune(self, directory: PrivateDirectory) -> int:
        """Prune when the identity changed, otherwise only bound the count."""
        marker = directory.read(_IDENTITY_MARKER_NAME)
        try:
            if marker is not None and marker.decode("ascii") == self._identity_text():
                return self._prune_temporary_files() + self._enforce_entry_cap()
        except UnicodeDecodeError:
            # A marker that cannot be decoded is an unusable marker: the prune
            # below rewrites it.
            pass
        return self.prune_stale_entries()

    def _prune_temporary_files(self) -> int:
        if not self._enabled or self._read_only or self._directory is None:
            return 0
        removed = 0
        for name in self._directory.names():
            if not name.endswith(TEMP_SUFFIX):
                continue
            info = self._directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            if _temp_file_is_abandoned(self.cache_dir / name) and self._directory.unlink(name):
                removed += 1
        return removed

    def _enforce_entry_cap(self) -> int:
        """Drop the least recently used entries past the configured cap.

        Only the file names and their mtimes are read, so the cap can run on
        every startup without decoding the whole cache. A successful read/write
        ``load`` touches the entry, so its mtime approximates last use rather
        than write time. Read-only ``load_read_only`` and parent prelookups do
        not touch entries, so repeated parallel warm loads do not refresh the
        approximation.
        """
        directory = self._directory
        if not self._enabled or self._read_only or directory is None:
            return 0
        names = [name for name in directory.names() if name.endswith(".pickle")]
        # A warm startup under the cap needs no per-entry stat at all.
        if len(names) <= self._max_entries:
            return 0
        entries: list[tuple[int, str]] = []
        for name in names:
            info = directory.stat(name)
            if info is None or not stat.S_ISREG(info.st_mode):
                continue
            entries.append((info.st_mtime_ns, name))
        excess = len(entries) - self._max_entries
        if excess <= 0:
            return 0
        entries.sort()
        return sum(1 for _, name in entries[:excess] if directory.unlink(name))

    def _prune_vanished_sources(self) -> int:
        """Drop entries whose recorded source path no longer exists.

        The source path comes from the entry's signed header, so nothing is
        decoded and no unverified path is stat-ed. An entry whose header
        cannot be verified is left for :meth:`load` to reject: pruning does not
        delete a file it cannot interpret.
        """
        directory = self._directory
        if not self._enabled or self._read_only or directory is None:
            return 0
        prefix = f"{self._identity}-"
        removed = 0
        key = self._directory_key(directory)
        if key is None:
            return 0
        for name in directory.names():
            if not name.startswith(prefix) or not name.endswith(".pickle"):
                continue
            header = _read_entry_header(directory, name, key=key)
            if header is None:
                continue
            source = header.get("path")
            if not isinstance(source, str) or _is_regular_file(Path(source)):
                continue
            if directory.unlink(name):
                removed += 1
        return removed

    def _cap_check_interval(self) -> int:
        """How many writes may pass before the entry cap is rechecked."""
        return max(1, min(_MAX_CAP_CHECK_INTERVAL, self._max_entries // 8))

    def _key(self, code_path: Path, mode: str) -> str:
        digest = hashlib.sha256()
        # ``os.fsencode`` keeps two non-UTF-8 names distinct, where a lossy
        # UTF-8 encode with ``errors="ignore"`` would collide them.
        digest.update(os.fsencode(_code_path_key(code_path)))
        digest.update(mode.encode("utf-8", errors="ignore"))
        # The envelope version belongs to the key: a shape change makes every
        # older entry unreachable even before its payload is inspected.
        digest.update(str(FILE_AST_CACHE_VERSION).encode("ascii"))
        digest.update(__version__.encode("ascii"))
        digest.update(grammar_fingerprint().encode("ascii"))
        digest.update(_runtime_identity().encode("ascii"))
        digest.update(self._fingerprint.encode("ascii"))
        return digest.hexdigest()

    def _entry_name(self, code_path: Path, mode: str) -> str:
        """The entry file name, prefixed with the identity so pruning needs no read."""
        return f"{self._identity}-{self._key(code_path, mode)}.pickle"

    def _path(self, code_path: Path, mode: str) -> Path:
        """The absolute entry path, for a caller that inspects the cache."""
        return self.cache_dir / self._entry_name(code_path, mode)

    def _load_counted(self, code_path: Path, mode: str, *, touch: bool) -> tuple[BasePicture, SourceSnapshot] | None:
        with self._lock:
            if not self._enabled:
                return None
            loaded = self._load_entry(code_path, mode, touch=touch)
            if loaded is None:
                self._misses += 1
            else:
                self._hits += 1
            return loaded

    def load(self, code_path: Path, mode: str) -> BasePicture | None:
        """Return the cached AST for ``code_path``/``mode``, or ``None``.

        ``None`` means either no entry exists or the entry failed validation
        (foreign namespace, wrong version, tampered payload, changed source, or
        a cache directory that no longer matches the one this handle opened). A
        disabled cache always returns ``None``. A usable handle counts every
        attempted read as a hit or a miss for :attr:`hits` and :attr:`misses`.
        """
        loaded = self._load_counted(code_path, mode, touch=True)
        return None if loaded is None else loaded[0]

    def load_read_only(self, code_path: Path, mode: str) -> BasePicture | None:
        """Return the cached AST without touching the entry or writing anything.

        Uses the same signed-envelope, metadata, and source digest validation as
        :meth:`load`, and counts the attempt the same way, but leaves the entry's
        mtime untouched. The parent pre-lookup uses it to decide whether a worker
        pool is needed without changing cache maintenance state.
        """
        loaded = self._load_counted(code_path, mode, touch=False)
        return None if loaded is None else loaded[0]

    def load_with_snapshot(self, code_path: Path, mode: str) -> tuple[BasePicture, SourceSnapshot] | None:
        """Return the cached AST and the source proof validated for it.

        Same validation and hit/miss counters as :meth:`load`, with the exact
        source snapshot the validation read so a load can expose its proof
        without reading the source again.
        """
        return self._load_counted(code_path, mode, touch=True)

    def load_read_only_with_snapshot(self, code_path: Path, mode: str) -> tuple[BasePicture, SourceSnapshot] | None:
        """Return the cached AST and source proof without touching the entry.

        The non-touching counterpart used by the parent pre-lookup before a
        worker pool starts.
        """
        return self._load_counted(code_path, mode, touch=False)

    def profile_entries(self, *, repeats: int = 1, validate: bool = False) -> ASTCacheProfile:
        """Profile this handle's signed entries without mutating the cache.

        Every regular entry for the current cache identity is read through the
        validated private directory handle, signature-checked, and decoded. A
        malformed, truncated, wrongly signed, or undecodable entry is counted
        in ``skipped_entries`` instead of aborting the profile. The returned
        sizes cover only valid entries, and ``decode`` averages the exclusive
        per-class decode cost over ``repeats`` passes. This method supports
        cache-cost profiling and never touches, prunes, writes, or decodes
        through the normal load path.
        """
        with self._lock:
            directory = self._ready_directory()
            if directory is None:
                return ASTCacheProfile()
            key = self._directory_key(directory)
            if key is None:
                return ASTCacheProfile()
            entry_prefix = f"{self._identity}-"
            entries = 0
            skipped = 0
            entry_bytes = 0
            payload_bytes = 0
            payloads: list[bytes] = []
            for name in directory.names():
                if not name.startswith(entry_prefix) or not name.endswith(".pickle"):
                    continue
                prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
                if prefix is None:
                    skipped += 1
                    continue
                head = _split_head(prefix)
                if head is None:
                    skipped += 1
                    continue
                header_signature, payload_signature, header_bytes = head
                if not _signature_matches(header_signature, key, header_bytes):
                    skipped += 1
                    continue
                payload_offset = (
                    len(_CACHE_MAGIC)
                    + _SIGNATURE_SIZE
                    + 1
                    + _SIGNATURE_SIZE
                    + 1
                    + _HEADER_LENGTH_WIDTH
                    + len(header_bytes)
                )
                payload = directory.read_from(name, payload_offset)
                if payload is None or not _payload_signature_matches(payload_signature, key, header_bytes, payload):
                    skipped += 1
                    continue
                try:
                    decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION, validate=validate)
                except AstCodecError:
                    skipped += 1
                    continue
                entries += 1
                entry_bytes += payload_offset + len(payload)
                payload_bytes += len(payload)
                payloads.append(payload)
            decode = (
                profile_decode_payloads(
                    payloads,
                    expected_version=FILE_AST_CACHE_VERSION,
                    validate=validate,
                    repeats=repeats,
                )
                if payloads
                else DecodeProfile()
            )
            return ASTCacheProfile(
                entries=entries,
                skipped_entries=skipped,
                entry_bytes=entry_bytes,
                payload_bytes=payload_bytes,
                decode=decode,
            )

    def _meta_snapshot(self, meta: dict[object, object], code_path: Path, mode: str) -> SourceSnapshot | None:
        if meta.get("path") != _code_path_key(code_path):
            return None
        if meta.get("mode") != mode:
            return None
        if meta.get("parser_version") != __version__:
            return None
        if meta.get("grammar") != grammar_fingerprint():
            return None
        if meta.get("runtime") != _runtime_identity():
            return None
        if meta.get("code") != self._fingerprint:
            return None
        return _verified_source_snapshot(
            code_path,
            mtime_ns=meta.get("mtime_ns"),
            size=meta.get("size"),
            digest=meta.get("sha256"),
            stats=self._stats,
        )

    def _load_entry(
        self, code_path: Path, mode: str, *, touch: bool = True
    ) -> tuple[BasePicture, SourceSnapshot] | None:
        """Load one entry and attribute read, signature, and decode time separately.

        The whole call is counted as read validation, minus the nested
        signature-verification and payload-decode intervals those helpers add to
        their own fields, so the public counters never overlap.
        """
        started = time.perf_counter()
        signatures_before = self._stats.ast_signature_seconds
        decode_before = self._stats.decode_seconds
        try:
            return self._load_entry_validated(code_path, mode, touch=touch)
        finally:
            elapsed = time.perf_counter() - started
            nested = self._stats.ast_signature_seconds - signatures_before
            nested += self._stats.decode_seconds - decode_before
            self._stats.ast_read_seconds += max(0.0, elapsed - nested)

    def _load_entry_validated(
        self, code_path: Path, mode: str, *, touch: bool = True
    ) -> tuple[BasePicture, SourceSnapshot] | None:
        directory = self._ready_directory()
        if directory is None:
            return None
        key = self._directory_key(directory)
        if key is None:
            return None
        name = self._entry_name(code_path, mode)
        # Validate the signed metadata header and source revision before reading
        # the body, let alone decoding it. A stale entry costs one short prefix
        # read and a stat/hash of the source, never a full payload decode.
        prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
        if prefix is None:
            return None
        head = _split_head(prefix)
        if head is None:
            return None
        header_signature, payload_signature, header_bytes = head
        started = time.perf_counter()
        header_valid = _signature_matches(header_signature, key, header_bytes)
        self._stats.ast_signature_seconds += time.perf_counter() - started
        if not header_valid:
            return None
        try:
            header_value: object = json.loads(header_bytes)
        except (ValueError, RecursionError):
            return None
        header = _as_data_dict(header_value)
        if header is None:
            return None
        snapshot = self._meta_snapshot(header, code_path, mode)
        if snapshot is None:
            return None
        payload_offset = (
            len(_CACHE_MAGIC) + _SIGNATURE_SIZE + 1 + _SIGNATURE_SIZE + 1 + _HEADER_LENGTH_WIDTH + len(header_bytes)
        )
        payload = directory.read_from(name, payload_offset)
        if payload is None:
            return None
        started = time.perf_counter()
        payload_valid = _payload_signature_matches(payload_signature, key, header_bytes, payload)
        self._stats.ast_signature_seconds += time.perf_counter() - started
        if not payload_valid:
            return None
        try:
            started = time.perf_counter()
            ast = decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION, validate=False)
        except Exception:  # noqa: BLE001 - a bad cache entry is a miss, never a load failure
            return None
        finally:
            self._stats.decode_seconds += time.perf_counter() - started
        if not isinstance(ast, BasePicture):
            return None
        if touch and not self._read_only:
            # Touch on a hit so the entry cap approximates least-recently-used
            # eviction instead of dropping whichever entry was written first. A
            # worker or read-only pre-lookup leaves the cache untouched.
            directory.touch(name)
        return ast, snapshot

    def save_frozen(
        self,
        code_path: Path,
        mode: str,
        ast: BasePicture,
        *,
        snapshot: SourceSnapshot | None = None,
    ) -> None:
        """Store a frozen copy of *ast*, so a warm load skips freezing it again."""
        with self._lock:
            started = time.perf_counter()
            frozen = copy_frozen_ast(ast)
            elapsed = time.perf_counter() - started
            self._stats.freeze_seconds += elapsed
            self._stats.copy_freeze_seconds += elapsed
            if not isinstance(frozen, BasePicture):
                raise TypeError("AST cache root must be a BasePicture")
            self.save(code_path, mode, frozen, snapshot=snapshot)

    def save(
        self,
        code_path: Path,
        mode: str,
        ast: BasePicture,
        *,
        snapshot: SourceSnapshot | None = None,
    ) -> None:
        """Store *ast* for ``code_path``/``mode`` unchanged for cache round trips."""
        with self._lock:
            self._save_ast(code_path, mode, ast, snapshot=snapshot)

    def _save_ast(
        self,
        code_path: Path,
        mode: str,
        ast: BasePicture,
        *,
        snapshot: SourceSnapshot | None = None,
    ) -> None:
        """Store *ast* for ``code_path``/``mode``.

        ``snapshot`` describes the exact bytes the parse read and is required:
        without it this method has no trustworthy revision to record and never
        writes an entry. The current file's stat must still agree with the
        snapshot's size; the entry records the snapshot digest, so a same-size
        edit is a miss on load rather than a stale hit. The source is not read
        or hashed again here. A read-only handle never writes, and a directory
        that no longer matches the one this handle opened is never written into.
        """
        if self._read_only or snapshot is None:
            return
        directory = self._ready_directory()
        if directory is None:
            return
        self._stats.files_stat_ed += 1
        current = _safe_stat(code_path)
        if current is None or current.st_size != snapshot.size:
            return
        saved_ast = ast
        payload: dict[str, object] = {
            "version": FILE_AST_CACHE_VERSION,
            "meta": {
                "path": _code_path_key(code_path),
                "mode": mode,
                "parser_version": __version__,
                "grammar": grammar_fingerprint(),
                "runtime": _runtime_identity(),
                "code": self._fingerprint,
                "mtime_ns": current.st_mtime_ns,
                "size": snapshot.size,
                "sha256": snapshot.sha256,
            },
            "ast": saved_ast,
        }
        started = time.perf_counter()
        try:
            key = self._directory_key(directory, create=True)
            if key is None:
                return
            _write_entry(directory, self._entry_name(code_path, mode), payload, key=key)
            self._stats.ast_saves += 1
        except Exception:  # noqa: BLE001 - a cache write failure must not fail a load
            return
        finally:
            self._stats.ast_save_seconds += time.perf_counter() - started
        self._writes_since_cap += 1
        if self._writes_since_cap >= self._cap_check_interval():
            self._writes_since_cap = 0
            with contextlib.suppress(OSError):
                self._enforce_entry_cap()

    def prune_stale_entries(self) -> int:
        """Remove every entry from another cache identity, plus abandoned temps.

        The entry names start with the digest of the identity they were written
        under, so this pass compares file names rather than decoding a
        payload. It also drops an entry whose signed header records a source
        path that no longer exists, and the least recently used entries past the
        configured cap (``max_entries``, default :data:`MAX_AST_CACHE_ENTRIES`).
        Entry-level validity (envelope, version, source revision) is decided by
        :meth:`load`, which is the only place that decodes a payload. Returns
        the number of files removed. A disabled or read-only cache removes
        nothing.
        """
        if self._read_only:
            return 0
        with self._lock:
            directory = self._ready_directory()
            if directory is None:
                return 0
            removed = self._prune_temporary_files()
            prefix = f"{self._identity}-"
            cutoff = time.time() - _FOREIGN_IDENTITY_MAX_AGE_SECONDS
            for name in directory.names():
                if not name.endswith(".pickle") or name.startswith(prefix):
                    continue
                info = directory.stat(name)
                if info is None or not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
                    continue
                if directory.unlink(name):
                    removed += 1
            removed += self._prune_vanished_sources()
            removed += self._enforce_entry_cap()
            # An unwritable marker only means the next startup prunes again.
            with contextlib.suppress(OSError):
                directory.write_atomic(_IDENTITY_MARKER_NAME, self._identity_text().encode("ascii"))
            return removed

    def drain_startup_pruned_entries(self) -> int:
        """Return (and reset) the count of entries pruned at construction time."""
        with self._lock:
            removed = self._startup_pruned_entries
            self._startup_pruned_entries = 0
            return removed


@dataclass(frozen=True, slots=True)
class ASTCacheProfile:
    """Read-only sizes and decoded-class cost for one AST cache handle."""

    entries: int = 0
    skipped_entries: int = 0
    entry_bytes: int = 0
    payload_bytes: int = 0
    decode: DecodeProfile = field(default_factory=DecodeProfile)


@dataclass(frozen=True, slots=True)
class ParserCacheStatus:
    """Read-only snapshot of the parser-owned per-file AST cache.

    ``enabled`` is true only when the cache root and its ``file_ast`` store
    exist and are proven private to this user. ``identity_digest`` is the
    digest the current parser would prefix its entries with, ``identity_matches``
    says whether the on-disk marker records that exact identity, and
    ``entry_count`` counts regular entries under that identity. ``cache_dir``
    is the validated ``file_ast`` directory when enabled, while ``cache_root``
    is the resolved directory the caller supplied. ``cache_version`` is
    :data:`FILE_AST_CACHE_VERSION`. A disabled cache reports zero entries.
    """

    enabled: bool = False
    disabled_reason: CacheDisabledReason | None = CacheDisabledReason.NOT_CONFIGURED
    identity_digest: str | None = None
    entry_count: int = 0
    cache_root: Path | None = None
    cache_dir: Path | None = None
    identity_matches: bool = False
    cache_version: int = FILE_AST_CACHE_VERSION


def _unavailable_reason(path: Path) -> CacheDisabledReason:
    """Classify a directory that failed the private-directory policy, without writing."""
    try:
        info = path.lstat()
    except OSError:
        return CacheDisabledReason.UNAVAILABLE
    if stat.S_ISLNK(info.st_mode):
        try:
            return CacheDisabledReason.PRIVACY if path.is_dir() else CacheDisabledReason.UNAVAILABLE
        except OSError:
            return CacheDisabledReason.UNAVAILABLE
    if not stat.S_ISDIR(info.st_mode):
        return CacheDisabledReason.UNAVAILABLE
    return CacheDisabledReason.PRIVACY


def _directory_failure_reason(path: Path) -> CacheDisabledReason:
    """Classify a ``PrivateDirectory`` open or child failure for *path*.

    A path that passes the privacy policy but still yields no handle failed at
    descriptor or platform-handle open time, which is an availability failure,
    not a privacy refusal.
    """
    try:
        if private_cache_dir(path, create=False) is not None:
            return CacheDisabledReason.UNAVAILABLE
    except OSError:
        return CacheDisabledReason.UNAVAILABLE
    return _unavailable_reason(path)


def _marker_matches(directory: PrivateDirectory, identity_text: str) -> bool:
    """Whether the identity marker records *identity_text*, without writing."""
    try:
        marker = directory.read(_IDENTITY_MARKER_NAME)
    except OSError:
        return False
    if marker is None:
        return False
    try:
        return marker.decode("ascii") == identity_text
    except UnicodeDecodeError:
        return False


def _count_entries(directory: PrivateDirectory, identity_digest: str) -> int:
    """Count regular entries carrying *identity_digest* in their names."""
    prefix = f"{identity_digest}-"
    count = 0
    for name in directory.names():
        if not name.startswith(prefix) or not name.endswith(".pickle"):
            continue
        try:
            info = directory.stat(name)
        except OSError:
            info = None
        if info is not None and stat.S_ISREG(info.st_mode):
            count += 1
    return count


def parser_cache_status(cache_dir: Path | None) -> ParserCacheStatus:
    """Return a read-only status snapshot for the per-file AST cache.

    The probe never creates a directory, writes or rewrites the identity
    marker, prunes or touches an entry, or opens a writable cache handle.
    Missing, unreadable, or non-regular directories and markers are reported
    as disabled or unmatched instead of raising. ``None`` means no cache
    directory was configured.
    """
    identity = _current_identity()
    identity_digest = None if identity is None else identity[0]
    if cache_dir is None:
        return ParserCacheStatus(
            disabled_reason=CacheDisabledReason.NOT_CONFIGURED,
            identity_digest=identity_digest,
            cache_version=FILE_AST_CACHE_VERSION,
        )
    raw = Path(cache_dir).expanduser()
    try:
        expanded = raw.resolve()
    except (OSError, RuntimeError):
        expanded = raw
    if identity is None:
        return ParserCacheStatus(
            disabled_reason=CacheDisabledReason.UNAVAILABLE,
            cache_root=expanded,
            cache_version=FILE_AST_CACHE_VERSION,
        )
    current_digest = identity[0]
    root: PrivateDirectory | None = None
    directory: PrivateDirectory | None = None
    try:
        try:
            root = PrivateDirectory.open(expanded, create=False)
        except OSError:
            return ParserCacheStatus(
                disabled_reason=CacheDisabledReason.UNAVAILABLE,
                identity_digest=current_digest,
                cache_root=expanded,
                cache_version=FILE_AST_CACHE_VERSION,
            )
        if root is None:
            return ParserCacheStatus(
                disabled_reason=_directory_failure_reason(expanded),
                identity_digest=current_digest,
                cache_root=expanded,
                cache_version=FILE_AST_CACHE_VERSION,
            )
        try:
            directory = PrivateDirectory.child(root, _KEY_DIR_NAME, create=False)
        except OSError:
            return ParserCacheStatus(
                disabled_reason=CacheDisabledReason.UNAVAILABLE,
                identity_digest=current_digest,
                cache_root=root.path,
                cache_version=FILE_AST_CACHE_VERSION,
            )
        if directory is None:
            child_path = root.path / _KEY_DIR_NAME
            return ParserCacheStatus(
                disabled_reason=_directory_failure_reason(child_path),
                identity_digest=current_digest,
                cache_root=root.path,
                cache_version=FILE_AST_CACHE_VERSION,
            )
        return ParserCacheStatus(
            enabled=True,
            disabled_reason=None,
            identity_digest=current_digest,
            entry_count=_count_entries(directory, current_digest),
            cache_root=root.path,
            cache_dir=directory.path,
            identity_matches=_marker_matches(directory, identity[1]),
            cache_version=FILE_AST_CACHE_VERSION,
        )
    finally:
        if directory is not None:
            directory.close()
        if root is not None:
            root.close()


__all__ = [
    "FILE_AST_CACHE_VERSION",
    "MAX_AST_CACHE_ENTRIES",
    "FileASTCache",
    "ParserCacheStatus",
    "parser_cache_status",
]
