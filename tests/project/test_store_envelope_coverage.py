"""Coverage tests for the defensive branches of ``project/_store_envelope.py``.

``test_store_envelope.py`` exercises the round trips and the hostile entry
inputs. This file covers the remaining fail-closed branches: the payload
signature separator in ``split_head``, the malformed header decodes in
``parse_header_object`` (including the non-string-key guard, which real JSON
can never produce, so the decoder is stubbed), a directory that fails
revalidation, the key-installation races in ``_install_key`` and
``_create_key_exclusively``, the key-deriving reads in ``read_entry_header``,
and the ``StoreKeyCache`` refusals for a non-regular key file, a failed key
creation, and a freshly installed key whose file cannot be stat'ed.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser.project import _store_envelope as store_envelope_module
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project._store_envelope import (
    HMAC_KEY_SIZE,
    SIGNATURE_SIZE,
    StoreEnvelope,
    StoreKeyCache,
)

_MAGIC = b"SATTLINE-PARSER-TEST-STORE-V2\n"
_KEY_NAME = ".test-hmac-key"
_IDENTITY_DOMAIN = b"sattline-parser:test-store\x00"
_KEY = b"k" * HMAC_KEY_SIZE
_WINNER_KEY = b"w" * HMAC_KEY_SIZE
_META: dict[str, object] = {"cache_version": 2, "path": "/tmp/Main.s", "sha256": "a" * 64}
_BODY = b'{"schema_version":2}'


def _envelope() -> StoreEnvelope:
    return StoreEnvelope(
        magic=_MAGIC,
        key_name=_KEY_NAME,
        identity_domain=_IDENTITY_DOMAIN,
        store_label="test store",
    )


def _open(directory: Path) -> PrivateDirectory:
    handle = PrivateDirectory.open(directory, create=True)
    assert handle is not None
    return handle


# ---------------------------------------------------------------------------
# Fault-injection helpers, one per defended branch
# ---------------------------------------------------------------------------


def _create_raises_exists(self: PrivateDirectory, name: str, data: bytes) -> bool:
    del self, data
    raise FileExistsError(name)


def _create_returns_false(self: PrivateDirectory, name: str, data: bytes) -> bool:
    del self, name, data
    return False


def _link_raises_exists(self: PrivateDirectory, source: str, target: str) -> None:
    del self, source
    raise FileExistsError(target)


def _link_unsupported(self: PrivateDirectory, source: str, target: str) -> None:
    del self, source, target
    raise OSError("links unsupported")


def _revalidate_fails(self: PrivateDirectory) -> bool:
    del self
    return False


_real_stat = PrivateDirectory.stat


def _stat_hides_key(self: PrivateDirectory, name: str) -> os.stat_result | None:
    """Hide the key file from ``stat`` while delegating every other name."""
    if name == _KEY_NAME:
        return None
    return _real_stat(self, name)


# ---------------------------------------------------------------------------
# split_head: the payload-signature section
# ---------------------------------------------------------------------------


def test_split_head_rejects_a_truncated_or_unseparated_payload_signature() -> None:
    envelope = _envelope()
    raw = envelope.encode_entry(_META, _BODY, _KEY)
    payload_signature_start = len(_MAGIC) + SIGNATURE_SIZE + 1
    separator = payload_signature_start + SIGNATURE_SIZE

    # The payload signature slice is shorter than SIGNATURE_SIZE.
    assert envelope.split_head(raw[: payload_signature_start + 10]) is None
    # The payload signature is complete but its separator is not a newline.
    corrupted = raw[:separator] + b"X" + raw[separator + 1 :]
    assert envelope.split_head(corrupted) is None
    assert envelope.decode_header(corrupted, _KEY) is None


# ---------------------------------------------------------------------------
# parse_header_object: malformed JSON, non-object JSON, non-string keys
# ---------------------------------------------------------------------------


def test_parse_header_object_rejects_malformed_json() -> None:
    envelope = _envelope()

    assert envelope.parse_header_object(b"{not json") is None
    assert envelope.parse_header_object(b"") is None


def test_parse_header_object_treats_a_decoder_recursion_error_as_a_miss() -> None:
    envelope = _envelope()

    with patch.object(store_envelope_module.json, "loads", side_effect=RecursionError("nesting")):
        assert envelope.parse_header_object(b"{}") is None


def test_parse_header_object_rejects_non_object_json() -> None:
    envelope = _envelope()

    assert envelope.parse_header_object(b"[1, 2]") is None
    assert envelope.parse_header_object(b'"text"') is None
    assert envelope.parse_header_object(b"42") is None
    assert envelope.parse_header_object(b"null") is None


def test_parse_header_object_rejects_a_non_string_key() -> None:
    """Real JSON object keys are always strings, so this guard is defensive.

    The decoder is stubbed to return an integer key, the one shape the
    header loop refuses.
    """
    envelope = _envelope()

    with patch.object(store_envelope_module.json, "loads", return_value={1: "v"}):
        assert envelope.parse_header_object(b"{}") is None


# ---------------------------------------------------------------------------
# load_or_create_key: revalidation failure
# ---------------------------------------------------------------------------


def test_load_or_create_key_refuses_a_directory_that_fails_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "revalidate", _revalidate_fails)

        assert envelope.load_or_create_key(directory) is None
        assert directory.names() == []
    finally:
        directory.close()


# ---------------------------------------------------------------------------
# _install_key and _create_key_exclusively: creation and link races
# ---------------------------------------------------------------------------


def test_install_key_refuses_when_the_temporary_file_already_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "create_exclusive", _create_raises_exists)

        assert envelope._install_key(directory, _KEY) is None
        assert directory.names() == []
    finally:
        directory.close()


def test_install_key_refuses_when_the_temporary_file_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "create_exclusive", _create_returns_false)

        assert envelope._install_key(directory, _KEY) is None
        assert directory.names() == []
    finally:
        directory.close()


def test_install_key_link_race_returns_the_concurrent_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The loser of the link race reads the winner's key instead of clobbering it."""
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        directory.write_atomic(_KEY_NAME, _WINNER_KEY)
        monkeypatch.setattr(PrivateDirectory, "link", _link_raises_exists)

        assert envelope._install_key(directory, _KEY) == _WINNER_KEY
        assert envelope.read_key(directory) == _WINNER_KEY
        assert directory.names() == [_KEY_NAME]
    finally:
        directory.close()


def test_install_key_falls_back_to_exclusive_creation_without_hard_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "link", _link_unsupported)

        assert envelope._install_key(directory, _KEY) == _KEY
        assert envelope.read_key(directory) == _KEY
        assert directory.names() == [_KEY_NAME]
    finally:
        directory.close()


def test_create_key_exclusively_returns_the_concurrent_key(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        directory.write_atomic(_KEY_NAME, _WINNER_KEY)

        assert envelope._create_key_exclusively(directory, _KEY) == _WINNER_KEY
        assert envelope.read_key(directory) == _WINNER_KEY
    finally:
        directory.close()


def test_create_key_exclusively_refuses_when_creation_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "create_exclusive", _create_returns_false)

        assert envelope._create_key_exclusively(directory, _KEY) is None
        assert directory.names() == []
    finally:
        directory.close()


# ---------------------------------------------------------------------------
# read_entry_header: deriving the key from the key file
# ---------------------------------------------------------------------------


def test_read_entry_header_derives_the_key_from_the_key_file(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        key = envelope.load_or_create_key(directory)
        assert key is not None
        envelope.write_entry(directory, "entry.json", _META, _BODY, key=key)

        assert envelope.read_entry_header(directory, "entry.json") == _META
    finally:
        directory.close()


def test_read_entry_header_without_a_key_file_is_a_miss(tmp_path: Path) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        envelope.write_entry(directory, "entry.json", _META, _BODY, key=_KEY)

        assert envelope.read_entry_header(directory, "entry.json") is None
        assert directory.names() == ["entry.json"]
    finally:
        directory.close()


# ---------------------------------------------------------------------------
# StoreKeyCache: non-regular key file, failed creation, unstatable install
# ---------------------------------------------------------------------------


def test_key_cache_refuses_a_non_regular_key_file(tmp_path: Path) -> None:
    """A directory in place of the key file disables reads and is never replaced."""
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        (tmp_path / "store" / _KEY_NAME).mkdir()
        cache = StoreKeyCache(envelope)

        assert cache.key(directory) is None
        assert cache.key(directory, create=True) is None
        assert (tmp_path / "store" / _KEY_NAME).is_dir()
    finally:
        directory.close()


def test_key_cache_create_returns_none_when_no_key_can_be_established(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "revalidate", _revalidate_fails)

        assert StoreKeyCache(envelope).key(directory, create=True) is None
        assert directory.names() == []
    finally:
        directory.close()


def test_key_cache_returns_the_key_when_the_installed_file_cannot_be_statted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key is returned even when the post-install ``stat`` comes up empty.

    Only the caching step is skipped, so a later call re-reads the file
    instead of serving a key whose file identity was never recorded.
    """
    envelope = _envelope()
    directory = _open(tmp_path / "store")
    try:
        monkeypatch.setattr(PrivateDirectory, "stat", _stat_hides_key)

        created = StoreKeyCache(envelope).key(directory, create=True)

        assert created is not None
        assert len(created) == HMAC_KEY_SIZE
        assert envelope.read_key(directory) == created
    finally:
        directory.close()
