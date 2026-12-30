"""Reusable signed-envelope persistence machinery for the project peer stores.

Every persistent project cache store wraps each entry in the same signed,
header-prefixed envelope: a store magic, an HMAC signature over the JSON
header, an HMAC signature over the header plus the payload, a fixed-width
header length field, the header, and the payload. The semantic unit-record
cache was the first store to implement this shape, and the later peer stores
(resolved-access, validation, and closure caches) need the same machinery.
This module holds it once, so each store binds it to its own magic, HMAC key
file name, and identity domain instead of duplicating security-critical code.

:class:`StoreEnvelope` bundles one store's constants and the operations over
them: header splitting and parsing, entry encoding, signature verification,
HMAC key file reading and installation, signed header reads, atomic entry
writes, and the domain-separated identity digest that prefixes entry names.
:class:`StoreKeyCache` adds the per-handle key caching a store handle needs,
including the ``create=False`` form a read-only handle relies on to never
create a key. :func:`encode_body` and :func:`decode_body` are the canonical
JSON payload codec the envelope signatures cover.

All of it is fail-closed: a wrong magic, a bad length prefix, an oversized
header, a signature mismatch, or a malformed header yields ``None`` (or raises
at encode time), never a partial result. The private directory handle from
:mod:`~sattline_parser.project._atomic` remains the privacy boundary every
operation runs through, and entry publication stays one durable atomic write.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import stat
from typing import Final, TypeGuard

from sattline_parser._json_types import JsonObject, require_json_object

from ._atomic import PrivateDirectory

__all__ = [
    "HEADER_LENGTH_WIDTH",
    "HMAC_KEY_SIZE",
    "MAX_HEADER_BYTES",
    "SIGNATURE_SIZE",
    "StoreEnvelope",
    "StoreKeyCache",
    "decode_body",
    "encode_body",
]

SIGNATURE_SIZE: Final = 64
HEADER_LENGTH_WIDTH: Final = 8
#: A header larger than this is not one this package wrote. The header holds a
#: handful of short strings and integers; refusing a larger one keeps a hostile
#: length prefix from allocating an arbitrary buffer.
MAX_HEADER_BYTES: Final = 4096
HMAC_KEY_SIZE: Final = 32


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def encode_body(payload: JsonObject) -> bytes:
    """The canonical JSON form of one store payload."""
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def decode_body(body: bytes, *, path: str) -> JsonObject | None:
    """Decode a canonical JSON body, or return ``None`` when it is malformed."""
    try:
        decoded: object = json.loads(body.decode("ascii"))
    except (ValueError, RecursionError):
        return None
    try:
        return require_json_object(decoded, path=path)
    except ValueError:
        return None


class StoreEnvelope:
    """One peer store's signed-envelope machinery, bound to its own constants.

    ``magic`` is the store's envelope magic (versioned, so an entry written
    under an older version is unreadable by magic), ``key_name`` the HMAC key
    file name inside the store directory, ``identity_domain`` the
    domain-separation prefix for the identity digest that names entries, and
    ``store_label`` the store name used in the encode-time error messages.
    """

    def __init__(
        self,
        *,
        magic: bytes,
        key_name: str,
        identity_domain: bytes,
        store_label: str,
        key_size: int = HMAC_KEY_SIZE,
        max_header_bytes: int = MAX_HEADER_BYTES,
    ) -> None:
        self.magic = magic
        self.key_name = key_name
        self.identity_domain = identity_domain
        self.store_label = store_label
        self.key_size = key_size
        self.max_header_bytes = max_header_bytes
        #: The most a header-only read ever needs: the magic, both signatures,
        #: the separators, the length field, and the largest accepted header.
        self.header_read_limit = len(magic) + 2 * SIGNATURE_SIZE + 2 + HEADER_LENGTH_WIDTH + max_header_bytes

    # ------------------------------------------------------------------
    # Envelope shape
    # ------------------------------------------------------------------

    def split_head(self, raw: bytes) -> tuple[bytes, bytes, bytes] | None:
        """Split off both signatures and the JSON header, ignoring the payload."""
        if not raw.startswith(self.magic):
            return None
        offset = len(self.magic)
        header_signature = raw[offset : offset + SIGNATURE_SIZE]
        offset += SIGNATURE_SIZE
        if len(header_signature) != SIGNATURE_SIZE or raw[offset : offset + 1] != b"\n":
            return None
        offset += 1
        payload_signature = raw[offset : offset + SIGNATURE_SIZE]
        offset += SIGNATURE_SIZE
        if len(payload_signature) != SIGNATURE_SIZE or raw[offset : offset + 1] != b"\n":
            return None
        offset += 1
        length_field = raw[offset : offset + HEADER_LENGTH_WIDTH]
        offset += HEADER_LENGTH_WIDTH
        if len(length_field) != HEADER_LENGTH_WIDTH or not length_field.isdigit():
            return None
        header_length = int(length_field)
        if header_length > self.max_header_bytes:
            return None
        header = raw[offset : offset + header_length]
        if len(header) != header_length:
            return None
        return header_signature, payload_signature, header

    def payload_offset(self, header: bytes) -> int:
        """The offset of the payload that follows a header of *header* bytes."""
        return len(self.magic) + SIGNATURE_SIZE + 1 + SIGNATURE_SIZE + 1 + HEADER_LENGTH_WIDTH + len(header)

    def entry_header(self, meta: dict[str, object]) -> bytes:
        """The signed JSON metadata header.

        Only a string key and a string or integer value survive, so the header
        can never carry an arbitrary encoded payload or a value a JSON reader
        could not round-trip.
        """
        safe = {
            key: value for key, value in meta.items() if isinstance(value, (str, int)) and not isinstance(value, bool)
        }
        return json.dumps(safe, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")

    def encode_entry(self, meta: dict[str, object], body: bytes, key: bytes) -> bytes:
        """Encode *meta* and *body* into a signed envelope for one atomic write."""
        header = self.entry_header(meta)
        if len(header) > self.max_header_bytes:
            raise ValueError(f"{self.store_label} metadata header exceeds the bound")
        header_signature = hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
        payload_signature = hmac.new(key, header + b"\n" + body, hashlib.sha256).hexdigest().encode("ascii")
        length_field = f"{len(header):0{HEADER_LENGTH_WIDTH}d}".encode("ascii")
        return b"".join(
            [
                self.magic,
                header_signature,
                b"\n",
                payload_signature,
                b"\n",
                length_field,
                header,
                body,
            ]
        )

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    def signature_matches(self, signature: bytes, key: bytes, data: bytes) -> bool:
        """Whether *signature* is the HMAC of *data* under *key*."""
        expected = hmac.new(key, data, hashlib.sha256).hexdigest().encode("ascii")
        return hmac.compare_digest(signature, expected)

    def payload_signature_matches(self, signature: bytes, key: bytes, header: bytes, payload: bytes) -> bool:
        """Whether *signature* covers *header* plus *payload* under *key*."""
        mac = hmac.new(key, header, hashlib.sha256)
        mac.update(b"\n")
        mac.update(payload)
        expected = mac.hexdigest().encode("ascii")
        return hmac.compare_digest(signature, expected)

    def parse_header_object(self, raw: bytes) -> dict[str, object] | None:
        """Decode a JSON header object, or return ``None`` when it is malformed."""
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

    def decode_header(self, raw: bytes, key: bytes) -> dict[str, object] | None:
        """Verify *raw*'s header signature and decode its JSON metadata."""
        head = self.split_head(raw)
        if head is None:
            return None
        header_signature, _, header = head
        if not self.signature_matches(header_signature, key, header):
            return None
        return self.parse_header_object(header)

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------

    def identity_digest(self, identity_text: str) -> str:
        """The domain-separated digest that prefixes every entry file name."""
        digest = hashlib.sha256()
        digest.update(self.identity_domain)
        digest.update(identity_text.encode("utf-8"))
        return digest.hexdigest()

    # ------------------------------------------------------------------
    # HMAC key file
    # ------------------------------------------------------------------

    def read_key(self, directory: PrivateDirectory) -> bytes | None:
        """Read the store key, or return ``None`` when it is missing or wrong-sized."""
        key = directory.read(self.key_name)
        if key is None or len(key) != self.key_size:
            return None
        return key

    def load_or_create_key(self, directory: PrivateDirectory) -> bytes | None:
        """Read the store key, or install one in a directory proven private."""
        if not directory.revalidate():
            return None
        existing = self.read_key(directory)
        if existing is not None:
            return existing
        if directory.stat(self.key_name) is not None:
            return None
        return self._install_key(directory, secrets.token_bytes(self.key_size))

    def _install_key(self, directory: PrivateDirectory, key: bytes) -> bytes | None:
        """Publish *key* without ever clobbering a key another writer installed."""
        temp_name = f"{self.key_name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        try:
            try:
                created = directory.create_exclusive(temp_name, key)
            except FileExistsError:
                return None
            if not created:
                return None
            try:
                directory.link(temp_name, self.key_name)
            except FileExistsError:
                return self.read_key(directory)
            except OSError:
                return self._create_key_exclusively(directory, key)
            return key
        finally:
            directory.unlink(temp_name)

    def _create_key_exclusively(self, directory: PrivateDirectory, key: bytes) -> bytes | None:
        try:
            created = directory.create_exclusive(self.key_name, key)
        except FileExistsError:
            return self.read_key(directory)
        if not created:
            return None
        return key

    # ------------------------------------------------------------------
    # Entry io
    # ------------------------------------------------------------------

    def read_entry_header(
        self,
        directory: PrivateDirectory,
        name: str,
        *,
        key: bytes | None = None,
    ) -> dict[str, object] | None:
        """Read only an entry's signed metadata header, without decoding anything."""
        if key is None:
            key = self.read_key(directory)
        if key is None:
            return None
        prefix = directory.read_prefix(name, self.header_read_limit)
        if prefix is None:
            return None
        return self.decode_header(prefix, key)

    def write_entry(
        self,
        directory: PrivateDirectory,
        name: str,
        meta: dict[str, object],
        body: bytes,
        *,
        key: bytes | None = None,
    ) -> None:
        """Encode and publish one entry relative to the validated directory handle."""
        if key is None:
            key = self.load_or_create_key(directory)
        if key is None:
            raise OSError(f"Could not create the {self.store_label} HMAC key for {directory.path}")
        directory.write_atomic(name, self.encode_entry(meta, body, key))


class StoreKeyCache:
    """Per-handle cache of one store's HMAC key, keyed on the key file identity.

    A store handle revalidates the key file on every operation through
    :meth:`key`. While the file's ``(st_ino, st_size, st_mtime_ns,
    st_ctime_ns)`` is unchanged the cached key is returned without a read. A
    missing key is created only when *create* is true, which is what a
    read-only handle passes as false so it never installs key material. A
    non-regular key file (for example a symlink) disables reads and is never
    replaced. :meth:`clear` drops the cached key, for example when the handle
    is disabled.
    """

    def __init__(self, envelope: StoreEnvelope) -> None:
        self._envelope = envelope
        self._cached_key: bytes | None = None
        self._cached_signature: tuple[int, int, int, int] | None = None

    def clear(self) -> None:
        """Drop the cached key and its file signature."""
        self._cached_key = None
        self._cached_signature = None

    def key(self, directory: PrivateDirectory, *, create: bool = False) -> bytes | None:
        """The HMAC key for *directory*, cached while its file is unchanged."""
        info = directory.stat(self._envelope.key_name)
        if info is not None and stat.S_ISREG(info.st_mode):
            signature = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if self._cached_key is not None and self._cached_signature == signature:
                return self._cached_key
            key = self._envelope.read_key(directory)
            if key is not None:
                self._cached_key = key
                self._cached_signature = signature
                return key
            self.clear()
            return None
        if info is not None:
            # A non-regular key file (for example a symlink) disables reads and
            # is never replaced by this handle.
            self.clear()
            return None
        self.clear()
        if not create:
            return None
        key = self._envelope.load_or_create_key(directory)
        if key is None:
            return None
        created_info = directory.stat(self._envelope.key_name)
        if created_info is not None and stat.S_ISREG(created_info.st_mode):
            self._cached_key = key
            self._cached_signature = (
                created_info.st_ino,
                created_info.st_size,
                created_info.st_mtime_ns,
                created_info.st_ctime_ns,
            )
        return key
