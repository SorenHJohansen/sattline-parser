"""Parser-owned signed semantic cache for unit declaration revision records.

This is a peer of :class:`~sattline_parser.project.ast_cache.FileASTCache` and
:class:`~sattline_parser.project.fragment_cache.FragmentASTCache` under
``<cache_dir>/semantic`` with its own signed-envelope magic, HMAC key name,
cache identity, and schema version. Version 2 stores one record per
:class:`~sattline_parser.project.snapshot_keys.UnitLoadProofKey`: the full
version 2 :class:`~sattline_parser.project.unit_records.UnitRecord` the
analysis produced from that exact load proof, source proof, revision context,
and input-proof mapping. Version 1 entries are discarded, never decoded: the
envelope magic, the identity material, and the record schema all changed, so a
v1 entry is unreachable by name and unreadable by magic.

The payload is the canonical JSON unit record from
:mod:`~sattline_parser.project.unit_records` (``encode_unit_record`` /
``decode_unit_record``), never the AST codec and never a pickle. Decoding is
strict at every nesting level, so a malformed payload is a miss rather than a
partial record. Entry names are the parser identity prefix plus
``proof_key.digest``; source paths are proof metadata carried in the signed
header and the record, never key input, so identical content at two paths
shares one proof digest and the path proof is what keeps the two display
contexts apart.

Every entry is wrapped in the same signed, header-prefixed envelope shape as
the sibling caches, with a distinct version 2 magic
(``SATTLINE-PARSER-SEMANTIC-V2``) and the semantic HMAC key file. The signed
JSON header records the cache version, the record schema version, the load
proof schema version, the proof key digest, the input-proof digest, the source
path, and the source SHA-256, so a load can reject a stale, foreign, or
wrong-version entry from its header before decoding the payload, and pruning
can drop an entry whose recorded source path has vanished without decoding
anything. The header is covered by its own HMAC and the payload signature
covers both, so a header cannot be paired with a different payload.

A load first verifies the current proofs against the proof key: the current
source SHA-256 against ``proof_key.source_sha256``, the folded context
identity via ``compute_revision_context_proof`` against
``proof_key.revision_context``, the input-proof schema version, and the input
proof's own unit digest against ``proof_key.digest``. Any mismatch is an
ordinary miss. It then decodes strictly and requires the record's proof key
digest, the exact source path and SHA-256, the exact full
:class:`~sattline_parser.revisions.RevisionUnitContext` equality including
display metadata, and the exact
:class:`~sattline_parser.project.snapshot_keys.UnitInputProof` equality. The
path and source-proof checks run before the context and input-proof
comparisons, so only a same-path, well-formed entry whose current input proof
or exact full context differs is counted in ``stale_candidates``. Cross-path
and source-proof mismatches are ordinary misses and never hits, even for an
otherwise well-formed entry; missing entries and proof-key mismatches are
ordinary misses too; corruption and version mismatches keep their own
counters. The advisory ``analysis_key_digest`` is record metadata only: it
is not a load parameter and never a serving gate. A hit returns the full
:class:`~sattline_parser.project.unit_records.UnitRecord` so later validation
can inspect the advisory metadata and proofs.

The cache root is opened through :class:`PrivateDirectory` with the same
privacy and revalidation rules as the sibling caches; a privacy refusal
disables the handle fail-closed. A read-only handle (for worker processes)
reads entries but never creates a directory or key, writes, touches, or
prunes. ``enabled=False`` skips reads and writes entirely. Cache writes are
best effort and atomic: :meth:`UnitSemanticCache.save` validates through
``encode_unit_record`` and returns ``True`` only after one durable atomic
write; any validation, encoding, key, or filesystem failure returns ``False``
and never fails a project load, and a partial record is never exposed.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import stat
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Final, TypeGuard

import regex
from lark import __version__ as lark_version

from sattline_parser.__version__ import __version__
from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.grammar.resolved import grammar_fingerprint
from sattline_parser.revisions import DeclarationRevisionInventory, RevisionUnitContext

from ._atomic import TEMP_SUFFIX, PrivateDirectory, temp_file_is_abandoned
from .snapshot_keys import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    UNIT_LOAD_PROOF_SCHEMA_VERSION,
    UnitInputProof,
    UnitLoadProofKey,
    compute_revision_context_proof,
)
from .source_proof import SourceSnapshot
from .unit_records import UNIT_RECORD_SCHEMA_VERSION, UnitRecord, decode_unit_record, encode_unit_record

__all__ = [
    "MAX_SEMANTIC_CACHE_ENTRIES",
    "SEMANTIC_CACHE_VERSION",
    "UnitSemanticCache",
]

SEMANTIC_CACHE_VERSION: Final = 2

_CACHE_MAGIC: Final = b"SATTLINE-PARSER-SEMANTIC-V2\n"
#: Domain separation for the identity digest, distinct from the snapshot-key
#: and sibling-cache domains.
_IDENTITY_DOMAIN: Final = b"sattline-parser:semantic-cache\x00"
_KEY_DIR_NAME: Final = "semantic"
_ENTRY_SUFFIX: Final = ".json"
_IDENTITY_MARKER_NAME: Final = ".parser-identity"
_HMAC_KEY_NAME: Final = ".semantic-hmac-key"
_HMAC_KEY_SIZE: Final = 32

#: Bound the number of entries in the semantic store. The cache is an
#: optimisation, not a store: past this many entries the least recently used
#: are dropped so a long-lived cache directory stays bounded.
MAX_SEMANTIC_CACHE_ENTRIES: Final = 1024

_SIGNATURE_SIZE: Final = 64
_HEADER_LENGTH_WIDTH: Final = 8
#: A header larger than this is not one this package wrote. The header holds a
#: handful of short strings and integers; refusing a larger one keeps a hostile
#: length prefix from allocating an arbitrary buffer.
_MAX_HEADER_BYTES: Final = 4096
_HEADER_READ_LIMIT: Final = len(_CACHE_MAGIC) + 2 * _SIGNATURE_SIZE + 2 + _HEADER_LENGTH_WIDTH + _MAX_HEADER_BYTES

#: The entry cap is also rechecked during a run, not only in ``prune``. It runs
#: every ``max_entries // 8`` writes (at most 64, at least 1).
_MAX_CAP_CHECK_INTERVAL: Final = 64

#: Another identity may share the cache directory during a rolling upgrade. Its
#: fresh entries are left alone; an abandoned identity's entries are removed
#: once they are this old.
_FOREIGN_IDENTITY_MAX_AGE_SECONDS: Final = 3600.0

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

    The cache, record, load-proof, and snapshot-key schema versions all join
    the identity, so a schema bump makes every older entry unreachable by name
    before its payload is ever inspected.
    """
    return (
        f"{SEMANTIC_CACHE_VERSION}\n{__version__}\n{grammar_fingerprint()}\n"
        f"{UNIT_RECORD_SCHEMA_VERSION}\n{UNIT_LOAD_PROOF_SCHEMA_VERSION}\n{SNAPSHOT_KEY_SCHEMA_VERSION}\n"
        f"{_runtime_identity()}\n{fingerprint}\n"
    )


def _identity_digest(identity_text: str) -> str:
    """The domain-separated digest that prefixes every entry file name."""
    digest = hashlib.sha256()
    digest.update(_IDENTITY_DOMAIN)
    digest.update(identity_text.encode("utf-8"))
    return digest.hexdigest()


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_regular_file(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode)


# ---------------------------------------------------------------------------
# Signed envelope (same shape as the sibling caches, distinct magic and key)
# ---------------------------------------------------------------------------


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


def _entry_header(meta: dict[str, object]) -> bytes:
    """The signed JSON metadata header.

    Only a string key and a string or integer value survive, so the header can
    never carry an arbitrary encoded payload or a value a JSON reader could not
    round-trip.
    """
    safe = {key: value for key, value in meta.items() if isinstance(value, (str, int)) and not isinstance(value, bool)}
    return json.dumps(safe, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _encode_entry(meta: dict[str, object], body: bytes, key: bytes) -> bytes:
    """Encode *meta* and *body* into a signed envelope for one atomic write."""
    header = _entry_header(meta)
    if len(header) > _MAX_HEADER_BYTES:
        raise ValueError("semantic cache metadata header exceeds the bound")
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
    mac = hmac.new(key, header, hashlib.sha256)
    mac.update(b"\n")
    mac.update(payload)
    expected = mac.hexdigest().encode("ascii")
    return hmac.compare_digest(signature, expected)


def _parse_header_object(raw: bytes) -> dict[str, object] | None:
    try:
        value: object = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not _is_object_dict(value):
        return None
    result: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            return None
        result[key] = item
    return result


def _decode_header(raw: bytes, key: bytes) -> dict[str, object] | None:
    """Verify *raw*'s header signature and decode its JSON metadata."""
    head = _split_head(raw)
    if head is None:
        return None
    header_signature, _, header = head
    if not _signature_matches(header_signature, key, header):
        return None
    return _parse_header_object(header)


def _read_key(directory: PrivateDirectory) -> bytes | None:
    key = directory.read(_HMAC_KEY_NAME)
    if key is None or len(key) != _HMAC_KEY_SIZE:
        return None
    return key


def _load_or_create_key(directory: PrivateDirectory) -> bytes | None:
    """Read the cache key, or install one in a directory proven private."""
    if not directory.revalidate():
        return None
    existing = _read_key(directory)
    if existing is not None:
        return existing
    if directory.stat(_HMAC_KEY_NAME) is not None:
        return None
    return _install_key(directory, secrets.token_bytes(_HMAC_KEY_SIZE))


def _install_key(directory: PrivateDirectory, key: bytes) -> bytes | None:
    """Publish *key* without ever clobbering a key another writer installed."""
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
    try:
        created = directory.create_exclusive(_HMAC_KEY_NAME, key)
    except FileExistsError:
        return _read_key(directory)
    if not created:
        return None
    return key


def _read_entry_header(
    directory: PrivateDirectory,
    name: str,
    *,
    key: bytes | None = None,
) -> dict[str, object] | None:
    """Read only an entry's signed metadata header, without decoding anything."""
    if key is None:
        key = _read_key(directory)
    if key is None:
        return None
    prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
    if prefix is None:
        return None
    return _decode_header(prefix, key)


def _write_entry(
    directory: PrivateDirectory,
    name: str,
    meta: dict[str, object],
    body: bytes,
    *,
    key: bytes | None = None,
) -> None:
    """Encode and publish one entry relative to the validated directory handle."""
    if key is None:
        key = _load_or_create_key(directory)
    if key is None:
        raise OSError(f"Could not create the semantic cache HMAC key for {directory.path}")
    directory.write_atomic(name, _encode_entry(meta, body, key))


# ---------------------------------------------------------------------------
# Canonical unit-record JSON body
# ---------------------------------------------------------------------------


def _encode_body(payload: JsonObject) -> bytes:
    """The canonical JSON form of one unit record payload."""
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _decode_body(body: bytes) -> JsonObject | None:
    """Decode a canonical JSON body, or return ``None`` when it is malformed."""
    try:
        decoded: object = json.loads(body.decode("ascii"))
    except (ValueError, RecursionError):
        return None
    try:
        return require_json_object(decoded, path="semantic record")
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Cache handle
# ---------------------------------------------------------------------------


class UnitSemanticCache:
    """Signed per-proof-key store of version 2 unit records.

    The backing store lives under ``<cache_dir>/semantic`` with its own signed
    envelope magic, HMAC key name, and cache identity. A read-only handle never
    creates a directory or key, writes, touches, or prunes entries. An
    ``enabled=False`` handle skips reads and writes entirely. Writes from a
    normal handle are fail-closed: :meth:`save` validates through
    ``encode_unit_record`` and any validation, encoding, key, or filesystem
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
        self._max_entries = MAX_SEMANTIC_CACHE_ENTRIES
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
        self._cached_key: bytes | None = None
        self._cached_key_signature: tuple[int, int, int, int] | None = None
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
        self._identity = _identity_digest(self._identity_text())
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
        """Loads that found a cache, record, or load-proof schema mismatch so far."""
        with self._lock:
            return self._version_mismatches

    @property
    def stale_candidates(self) -> int:
        """Loads that found a same-path, well-formed entry with different inputs.

        The entry passed every signature, version, proof-digest, and source
        path check, but its recorded input proof or exact full revision
        context differs from the current ones, so it is a candidate for a
        refreshed save rather than a servable hit. Cross-path and source-proof
        mismatches never reach this counter: they are ordinary misses and
        never hits.
        """
        with self._lock:
            return self._stale_candidates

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
            self._cached_key = None
            self._cached_key_signature = None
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

    def _entry_name(self, proof_key: UnitLoadProofKey) -> str:
        """The entry file name: parser identity prefix plus the proof digest.

        The source path is deliberately absent: it is proof metadata, never
        key input.
        """
        return f"{self._identity}-{proof_key.digest}{_ENTRY_SUFFIX}"

    def _entry_meta(
        self,
        proof_key: UnitLoadProofKey,
        source: SourceSnapshot,
        input_proof: UnitInputProof,
    ) -> dict[str, object]:
        """The signed header metadata recorded for one entry.

        The input-proof digest enables early stale rejection: a load whose
        current input proof hashes differently rejects the entry from its
        header without decoding the payload.
        """
        return {
            "cache_version": SEMANTIC_CACHE_VERSION,
            "record_schema_version": UNIT_RECORD_SCHEMA_VERSION,
            "load_proof_schema_version": proof_key.schema_version,
            "proof_key_digest": proof_key.digest,
            "input_proof_digest": input_proof.digest,
            "path": str(source.path),
            "sha256": source.sha256,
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

    def load(
        self,
        proof_key: UnitLoadProofKey,
        current_source: SourceSnapshot,
        current_context: RevisionUnitContext,
        current_input_proof: UnitInputProof,
    ) -> UnitRecord | None:
        """Return the cached record for the current proofs, or ``None``.

        The current proofs are verified against *proof_key* first: the source
        SHA-256, the folded context identity, the input-proof schema version,
        and the input proof's own unit digest. Any mismatch is an ordinary
        miss. A missing entry is an ordinary miss, and so is a cross-path or
        source-proof mismatch, which never increments ``stale_candidates``
        and is never a hit. Only a same-path, well-formed entry whose current
        input proof or exact full context differs increments
        ``stale_candidates``; corruption increments ``corrupt_records`` and
        cache, record, or load-proof schema mismatches increment
        ``version_mismatches``, each on top of ``misses``. The advisory
        analysis key digest is not a parameter here and never a serving gate.
        A hit returns the full :class:`UnitRecord`; a partial record is never
        returned.
        """
        with self._lock:
            if not self._enabled or not self._proof_inputs_match(
                proof_key, current_source, current_context, current_input_proof
            ):
                self._misses += 1
                return None
            try:
                record = self._load_validated(proof_key, current_source, current_context, current_input_proof)
            except Exception:  # noqa: BLE001 - cache corruption is always a miss
                record = None
            if record is None:
                self._misses += 1
                return None
            self._hits += 1
            return record

    def _proof_inputs_match(
        self,
        proof_key: UnitLoadProofKey,
        current_source: SourceSnapshot,
        current_context: RevisionUnitContext,
        current_input_proof: UnitInputProof,
    ) -> bool:
        """Whether the current proofs agree with *proof_key* before any lookup."""
        if current_source.sha256 != proof_key.source_sha256:
            return False
        if compute_revision_context_proof(current_context) != proof_key.revision_context:
            return False
        if current_input_proof.schema_version != proof_key.schema_version:
            return False
        own_digest = current_input_proof.proof_for(proof_key.unit_key)
        return own_digest is not None and own_digest == proof_key.digest

    def _load_validated(
        self,
        proof_key: UnitLoadProofKey,
        current_source: SourceSnapshot,
        current_context: RevisionUnitContext,
        current_input_proof: UnitInputProof,
    ) -> UnitRecord | None:
        directory = self._ready_directory()
        if directory is None:
            return None
        key_bytes = self._directory_key(directory)
        if key_bytes is None:
            return None
        name = self._entry_name(proof_key)
        valid = self._read_valid_header(directory, name, key_bytes, proof_key, current_source)
        if valid is None:
            return None
        header, payload_signature, header_bytes = valid
        payload_offset = (
            len(_CACHE_MAGIC) + _SIGNATURE_SIZE + 1 + _SIGNATURE_SIZE + 1 + _HEADER_LENGTH_WIDTH + len(header_bytes)
        )
        body = directory.read_from(name, payload_offset)
        if body is None:
            return None
        if not _payload_signature_matches(payload_signature, key_bytes, header_bytes, body):
            self._corrupt_records += 1
            return None
        if header.get("input_proof_digest") != current_input_proof.digest:
            # A same-path, well-formed entry built from different current
            # inputs: stale. The header path check already ran and the payload
            # signature already verified, so this is never served and never
            # counted as corruption.
            self._stale_candidates += 1
            return None
        record = self._decode_record(body, proof_key, current_source, current_context, current_input_proof)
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
        proof_key: UnitLoadProofKey,
        current_source: SourceSnapshot,
    ) -> tuple[dict[str, object], bytes, bytes] | None:
        """Read and validate the signed header, classifying failures into counters.

        Returns the header, the payload signature, and the raw header bytes.
        A missing entry is an ordinary miss; corruption and version mismatches
        increment their own counters; a cross-path or stale source proof in the
        header is an ordinary miss.
        """
        prefix = directory.read_prefix(name, _HEADER_READ_LIMIT)
        if prefix is None:
            return None
        head = _split_head(prefix)
        if head is None:
            self._corrupt_records += 1
            return None
        header_signature, payload_signature, header_bytes = head
        if not _signature_matches(header_signature, key_bytes, header_bytes):
            self._corrupt_records += 1
            return None
        header = _parse_header_object(header_bytes)
        if header is None:
            self._corrupt_records += 1
            return None
        if header.get("cache_version") != SEMANTIC_CACHE_VERSION:
            self._version_mismatches += 1
            return None
        if header.get("record_schema_version") != UNIT_RECORD_SCHEMA_VERSION:
            self._version_mismatches += 1
            return None
        if header.get("load_proof_schema_version") != proof_key.schema_version:
            self._version_mismatches += 1
            return None
        if header.get("proof_key_digest") != proof_key.digest:
            self._corrupt_records += 1
            return None
        if not self._identity_meta_matches(header):
            self._corrupt_records += 1
            return None
        if header.get("path") != str(current_source.path) or header.get("sha256") != current_source.sha256:
            # A cross-path or stale source proof: an ordinary miss, never a hit.
            return None
        return header, payload_signature, header_bytes

    def _decode_record(
        self,
        body: bytes,
        proof_key: UnitLoadProofKey,
        current_source: SourceSnapshot,
        current_context: RevisionUnitContext,
        current_input_proof: UnitInputProof,
    ) -> UnitRecord | None:
        """Decode the payload strictly and verify it against the current proofs.

        The record source path and SHA-256 are compared before the context and
        input-proof comparisons, so a cross-path or source-proof mismatch is
        an ordinary miss and never reaches the stale counter; only a same-path
        record whose exact full context or input proof differs is stale.
        """
        payload = _decode_body(body)
        if payload is None:
            self._corrupt_records += 1
            return None
        schema = payload.get("schema_version")
        if isinstance(schema, bool) or not isinstance(schema, int):
            self._corrupt_records += 1
            return None
        if schema != UNIT_RECORD_SCHEMA_VERSION:
            self._version_mismatches += 1
            return None
        try:
            record = decode_unit_record(payload)
        except ValueError:
            self._corrupt_records += 1
            return None
        if record.proof_key_digest != proof_key.digest:
            self._corrupt_records += 1
            return None
        if record.source.path != current_source.path or record.source.sha256 != current_source.sha256:
            # The decoded record must prove the same path and content; this is
            # what keeps identical content at another path from reusing this
            # record's display context. An ordinary miss, never a hit.
            return None
        if record.context != current_context or record.input_proof != current_input_proof:
            # A same-path, well-formed entry whose exact full context
            # (including display metadata) or current input proof differs: a
            # stale candidate. The record source path and SHA-256 already
            # matched above, so cross-path and source-proof mismatches never
            # reach this counter.
            self._stale_candidates += 1
            return None
        return record

    def save(
        self,
        proof_key: UnitLoadProofKey,
        source: SourceSnapshot,
        context: RevisionUnitContext,
        input_proof: UnitInputProof,
        analysis_key_digest: str | None,
        inventory: DeclarationRevisionInventory,
    ) -> bool:
        """Store one version 2 record, returning whether it was stored.

        Validation runs through ``encode_unit_record``: the source SHA-256, the
        folded context identity, the input-proof schema version and own unit
        digest, the advisory digest shape, and a strict decode round trip all
        fail closed. A disabled or read-only handle and any encoding, key, or
        filesystem failure return ``False`` and never raise. ``True`` is
        returned only after the entry reached disk through one durable atomic
        write. *analysis_key_digest* is advisory record metadata only.
        """
        with self._lock:
            if not self._enabled or self._read_only:
                return False
            try:
                return self._save_validated(proof_key, source, context, input_proof, analysis_key_digest, inventory)
            except Exception:  # noqa: BLE001 - a cache write failure must not fail a load
                return False

    def _save_validated(
        self,
        proof_key: UnitLoadProofKey,
        source: SourceSnapshot,
        context: RevisionUnitContext,
        input_proof: UnitInputProof,
        analysis_key_digest: str | None,
        inventory: DeclarationRevisionInventory,
    ) -> bool:
        directory = self._ready_directory()
        if directory is None:
            return False
        payload = encode_unit_record(proof_key, source, context, input_proof, analysis_key_digest, inventory)
        body = _encode_body(payload)
        key_bytes = self._directory_key(directory, create=True)
        if key_bytes is None:
            return False
        meta = self._entry_meta(proof_key, source, input_proof)
        _write_entry(directory, self._entry_name(proof_key), meta, body, key=key_bytes)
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
        """Remove foreign-identity, vanished-source, temporary, and excess entries.

        Entry names start with the digest of the identity they were written
        under, so foreign entries are compared by file name rather than by
        decoding a payload; an abandoned foreign identity's entries are removed
        once they are old enough, while a fresh one is left alone. Entries
        whose signed header records a source path that no longer exists are
        dropped, abandoned temporary files are removed, and the least recently
        used entries past the configured cap are evicted. A disabled or
        read-only handle removes nothing, and any failure is swallowed: cache
        maintenance is best effort.
        """
        if self._read_only:
            return
        with self._lock:
            if not self._enabled:
                return
            try:
                self._prune_locked()
            except Exception:  # noqa: BLE001 - cache maintenance is best effort
                return

    def _prune_locked(self) -> None:
        directory = self._ready_directory()
        if directory is None:
            return
        self._prune_temporary_files(directory)
        self._prune_foreign_identities(directory)
        self._prune_vanished_sources(directory)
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

    def _prune_vanished_sources(self, directory: PrivateDirectory) -> None:
        """Drop entries whose signed header records a source path that is gone."""
        prefix = f"{self._identity}-"
        key_bytes = self._directory_key(directory)
        if key_bytes is None:
            return
        for name in directory.names():
            if not name.startswith(prefix) or not name.endswith(_ENTRY_SUFFIX):
                continue
            header = _read_entry_header(directory, name, key=key_bytes)
            if header is None:
                continue
            source = header.get("path")
            if not isinstance(source, str) or _is_regular_file(Path(source)):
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
