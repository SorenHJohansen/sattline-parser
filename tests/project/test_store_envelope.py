"""Tests for the shared signed-envelope machinery in ``project/_store_envelope.py``.

The helpers are exercised directly through a synthetic store envelope with its
own magic, key file name, and identity domain, the way a peer store binds
them. The semantic cache's own binding is covered by
``tests/project/test_semantic_cache.py``; this file covers the shared
implementation: sign and verify round trips, tamper detection, wrong magic and
wrong version rejection, HMAC key file creation and reuse, and the read-only
refusal a worker handle relies on.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project._store_envelope import (
    HEADER_LENGTH_WIDTH,
    HMAC_KEY_SIZE,
    MAX_HEADER_BYTES,
    SIGNATURE_SIZE,
    StoreEnvelope,
    StoreKeyCache,
    decode_body,
    encode_body,
)

_MAGIC = b"SATTLINE-PARSER-TEST-STORE-V2\n"
_PREVIOUS_VERSION_MAGIC = b"SATTLINE-PARSER-TEST-STORE-V1\n"
_OTHER_STORE_MAGIC = b"SATTLINE-PARSER-OTHER-STORE-V1\n"
_KEY_NAME = ".test-hmac-key"
_IDENTITY_DOMAIN = b"sattline-parser:test-store\x00"
_KEY = b"k" * HMAC_KEY_SIZE
_META: dict[str, object] = {"cache_version": 2, "path": "/tmp/Main.s", "sha256": "a" * 64}
_BODY = b'{"schema_version":2}'


def _envelope(magic: bytes = _MAGIC, domain: bytes = _IDENTITY_DOMAIN) -> StoreEnvelope:
    return StoreEnvelope(magic=magic, key_name=_KEY_NAME, identity_domain=domain, store_label="test store")


def _open(directory: Path) -> PrivateDirectory:
    handle = PrivateDirectory.open(directory, create=True)
    assert handle is not None
    return handle


# ---------------------------------------------------------------------------
# Sign and verify round trip
# ---------------------------------------------------------------------------


def test_encode_then_verify_round_trip() -> None:
    envelope = _envelope()
    raw = envelope.encode_entry(_META, _BODY, _KEY)

    assert raw.startswith(_MAGIC)
    head = envelope.split_head(raw)
    assert head is not None
    header_signature, payload_signature, header = head
    assert envelope.signature_matches(header_signature, _KEY, header)
    assert envelope.payload_signature_matches(payload_signature, _KEY, header, _BODY)
    assert envelope.decode_header(raw, _KEY) == _META

    offset = envelope.payload_offset(header)
    assert raw[offset:] == _BODY
    assert envelope.header_read_limit >= offset
    assert envelope.header_read_limit == len(_MAGIC) + 2 * SIGNATURE_SIZE + 2 + HEADER_LENGTH_WIDTH + MAX_HEADER_BYTES


def test_the_header_keeps_only_string_and_integer_values() -> None:
    header = _envelope().entry_header({"a": 1, "b": "x", "c": True, "d": 1.5, "e": None, "f": b"bytes"})

    assert json.loads(header) == {"a": 1, "b": "x"}


def test_the_body_codec_is_canonical_and_strict() -> None:
    payload: JsonObject = {"b": 1, "a": [1, 2]}
    body = encode_body(payload)

    assert body == b'{"a":[1,2],"b":1}'
    assert decode_body(body, path="test record") == payload
    assert decode_body(b"not json", path="test record") is None
    assert decode_body(b"[1,2]", path="test record") is None
    with pytest.raises(ValueError):
        encode_body({"a": float("nan")})


def test_a_header_cannot_be_paired_with_a_different_payload() -> None:
    envelope = _envelope()
    raw_a = envelope.encode_entry(_META, b"body-a", _KEY)
    head_a = envelope.split_head(raw_a)
    assert head_a is not None
    _header_signature, payload_signature, header = head_a

    assert envelope.payload_signature_matches(payload_signature, _KEY, header, b"body-a")
    assert not envelope.payload_signature_matches(payload_signature, _KEY, header, b"body-b")


def test_the_envelope_authenticates_but_does_not_interpret_header_fields() -> None:
    """Version gating is the store's job; the envelope only proves authenticity."""
    envelope = _envelope()
    meta = dict(_META, cache_version=999)
    raw = envelope.encode_entry(meta, _BODY, _KEY)

    assert envelope.decode_header(raw, _KEY) == meta


# ---------------------------------------------------------------------------
# Tamper detection
# ---------------------------------------------------------------------------


def test_a_tampered_header_is_rejected() -> None:
    envelope = _envelope()
    raw = bytearray(envelope.encode_entry(_META, _BODY, _KEY))
    head = envelope.split_head(bytes(raw))
    assert head is not None
    _header_signature, _payload_signature, header = head
    header_start = envelope.payload_offset(header) - len(header)
    raw[header_start] ^= 0xFF

    assert envelope.decode_header(bytes(raw), _KEY) is None


def test_a_tampered_payload_breaks_the_payload_signature() -> None:
    envelope = _envelope()
    raw = bytearray(envelope.encode_entry(_META, _BODY, _KEY))
    head = envelope.split_head(bytes(raw))
    assert head is not None
    header_signature, payload_signature, header = head
    raw[-1] ^= 0xFF

    assert envelope.signature_matches(header_signature, _KEY, header)
    assert not envelope.payload_signature_matches(payload_signature, _KEY, header, bytes(raw)[-len(_BODY) :])


def test_a_tampered_signature_is_rejected() -> None:
    envelope = _envelope()
    raw = bytearray(envelope.encode_entry(_META, _BODY, _KEY))
    raw[len(_MAGIC)] ^= 0xFF

    assert envelope.decode_header(bytes(raw), _KEY) is None


def test_a_wrong_key_is_rejected() -> None:
    envelope = _envelope()
    raw = envelope.encode_entry(_META, _BODY, _KEY)
    head = envelope.split_head(raw)
    assert head is not None
    header_signature, payload_signature, header = head
    wrong_key = b"x" * HMAC_KEY_SIZE

    assert not envelope.signature_matches(header_signature, wrong_key, header)
    assert not envelope.payload_signature_matches(payload_signature, wrong_key, header, _BODY)
    assert envelope.decode_header(raw, wrong_key) is None


def test_truncated_and_hostile_envelopes_are_rejected() -> None:
    envelope = _envelope()
    raw = envelope.encode_entry(_META, _BODY, _KEY)
    head = envelope.split_head(raw)
    assert head is not None
    _header_signature, _payload_signature, _header = head
    length_start = len(_MAGIC) + SIGNATURE_SIZE + 1 + SIGNATURE_SIZE + 1

    assert envelope.split_head(b"") is None
    assert envelope.split_head(_MAGIC) is None
    assert envelope.split_head(raw[: length_start + HEADER_LENGTH_WIDTH + 2]) is None
    non_digit = raw[:length_start] + b"abcdefgh" + raw[length_start + HEADER_LENGTH_WIDTH :]
    assert envelope.split_head(non_digit) is None
    oversized = raw[:length_start] + f"{MAX_HEADER_BYTES + 1:0{HEADER_LENGTH_WIDTH}d}".encode("ascii")
    oversized += raw[length_start + HEADER_LENGTH_WIDTH :]
    assert envelope.split_head(oversized) is None


def test_an_oversized_header_is_refused_at_encode_time() -> None:
    envelope = _envelope()
    with pytest.raises(ValueError, match="test store metadata header exceeds the bound"):
        envelope.encode_entry({"blob": "x" * (MAX_HEADER_BYTES + 1)}, _BODY, _KEY)


# ---------------------------------------------------------------------------
# Wrong magic and wrong version
# ---------------------------------------------------------------------------


def test_a_foreign_store_magic_is_rejected() -> None:
    envelope = _envelope()
    foreign = _envelope(magic=_OTHER_STORE_MAGIC)
    raw = foreign.encode_entry(_META, _BODY, _KEY)

    assert envelope.split_head(raw) is None
    assert envelope.decode_header(raw, _KEY) is None


def test_an_entry_written_under_a_previous_version_magic_is_rejected() -> None:
    """The magic carries the version, so an older entry is unreadable by magic."""
    current = _envelope(magic=_MAGIC)
    previous = _envelope(magic=_PREVIOUS_VERSION_MAGIC)
    raw = previous.encode_entry(_META, _BODY, _KEY)

    assert current.split_head(raw) is None
    assert current.decode_header(raw, _KEY) is None


# ---------------------------------------------------------------------------
# Identity digest
# ---------------------------------------------------------------------------


def test_the_identity_digest_is_domain_separated_and_stable() -> None:
    envelope = _envelope()
    other = _envelope(domain=b"sattline-parser:other-store\x00")
    text = "2\nabc\ndef\n"

    assert envelope.identity_digest(text) == envelope.identity_digest(text)
    assert len(envelope.identity_digest(text)) == 64
    assert envelope.identity_digest(text) != other.identity_digest(text)


# ---------------------------------------------------------------------------
# HMAC key file creation and reuse
# ---------------------------------------------------------------------------


def test_load_or_create_key_installs_once_and_reuses(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        first = envelope.load_or_create_key(directory)
        assert first is not None
        assert len(first) == HMAC_KEY_SIZE

        assert envelope.load_or_create_key(directory) == first
        assert envelope.read_key(directory) == first
        assert directory.names() == [_KEY_NAME]
    finally:
        directory.close()


def test_the_key_cache_reuses_one_key_across_handles(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        writer = StoreKeyCache(envelope)
        created = writer.key(directory, create=True)
        assert created is not None

        reader = StoreKeyCache(envelope)
        assert reader.key(directory) == created
        assert writer.key(directory) == created
        assert envelope.read_key(directory) == created
    finally:
        directory.close()


def test_a_wrong_length_key_file_is_refused_and_never_replaced(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        key_path = tmp_path / "store" / _KEY_NAME
        key_path.write_bytes(b"k" * 16)

        assert envelope.read_key(directory) is None
        keys = StoreKeyCache(envelope)
        assert keys.key(directory, create=True) is None
        assert key_path.read_bytes() == b"k" * 16
    finally:
        directory.close()


def test_write_entry_raises_when_no_key_can_be_established(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        (tmp_path / "store" / _KEY_NAME).write_bytes(b"k" * 16)

        with pytest.raises(OSError, match="Could not create the test store HMAC key"):
            envelope.write_entry(directory, "entry.json", _META, _BODY)
        assert directory.names() == [_KEY_NAME]
    finally:
        directory.close()


# ---------------------------------------------------------------------------
# Read-only refusal
# ---------------------------------------------------------------------------


def test_a_read_only_open_refuses_to_create_a_missing_directory(tmp_path: Path) -> None:
    missing = tmp_path / "missing"

    assert PrivateDirectory.open(missing, create=False) is None
    assert not missing.exists()


def test_read_only_key_access_never_creates_key_material(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        reader = StoreKeyCache(envelope)
        assert reader.key(directory, create=False) is None
        assert directory.stat(_KEY_NAME) is None
        assert directory.names() == []

        writer = StoreKeyCache(envelope)
        created = writer.key(directory, create=True)
        assert created is not None
        assert reader.key(directory, create=False) == created
    finally:
        directory.close()


# ---------------------------------------------------------------------------
# Entry io through the private directory handle
# ---------------------------------------------------------------------------


def test_write_entry_then_read_entry_header_round_trip(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        envelope.write_entry(directory, "entry.json", _META, _BODY, key=_KEY)

        assert envelope.read_entry_header(directory, "entry.json", key=_KEY) == _META
        assert envelope.read_entry_header(directory, "entry.json", key=b"x" * HMAC_KEY_SIZE) is None
        assert envelope.read_entry_header(directory, "missing.json", key=_KEY) is None

        raw = directory.read("entry.json")
        assert raw is not None
        head = envelope.split_head(raw)
        assert head is not None
        _header_signature, _payload_signature, header = head
        assert directory.read_from("entry.json", envelope.payload_offset(header)) == _BODY
    finally:
        directory.close()
