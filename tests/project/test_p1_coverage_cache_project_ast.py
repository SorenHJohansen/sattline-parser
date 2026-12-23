"""Focused coverage tests for project AST cache edge and failure paths."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser.api import parse_source_file
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import FILE_AST_CACHE_VERSION, FileASTCache
from sattline_parser.project import ast_cache as ast_cache_module
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.ast_cache import (
    _CACHE_MAGIC,
    _HMAC_KEY_NAME,
    _code_fingerprint,
    _decode_entry,
    _read_entry,
    _read_entry_header,
    _write_entry,
)
from sattline_parser.project.ast_codec import encode_payload
from sattline_parser.project.source_proof import source_snapshot

_AC_PATH = "sattline_parser.project.ast_cache"

_SOURCE = """"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: MinimalProgram"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _write_code(tmp_path: Path, name: str = "Prog.s") -> Path:
    path = tmp_path / name
    path.write_bytes(_SOURCE.encode("utf-8"))
    return path


def _picture(code_path: Path) -> BasePicture:
    return parse_source_file(code_path)


def _cache_with_entry(tmp_path: Path) -> tuple[FileASTCache, Path, BasePicture]:
    code_path = _write_code(tmp_path)
    cache = FileASTCache(tmp_path / "cache")
    assert cache.enabled
    ast = _picture(code_path)
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    cache.save(code_path, "draft", ast, snapshot=snapshot)
    return cache, code_path, ast


def _direct_envelope(
    header: bytes,
    key: bytes,
    *,
    payload: bytes = b"",
    header_signature: bytes | None = None,
    payload_signature: bytes | None = None,
) -> bytes:
    header_sig = (
        header_signature
        if header_signature is not None
        else hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
    )
    payload_sig = (
        payload_signature
        if payload_signature is not None
        else hmac.new(key, header + b"\n" + payload, hashlib.sha256).hexdigest().encode("ascii")
    )
    return (
        _CACHE_MAGIC
        + header_sig
        + b"\n"
        + payload_sig
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + payload
    )


class _OddEntry:
    name = "odd"
    path = "/odd"

    def is_dir(self, *, follow_symlinks: bool = False) -> bool:
        del follow_symlinks
        return False

    def is_file(self, *, follow_symlinks: bool = False) -> bool:
        del follow_symlinks
        return False


def test_code_fingerprint_skips_a_directory_that_cannot_be_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(f"{_AC_PATH}._PACKAGE_ROOT", package)

    def _scandir(_path: str) -> list[os.DirEntry[str]]:
        raise OSError("unreadable")

    monkeypatch.setattr(ast_cache_module.os, "scandir", _scandir)
    _code_fingerprint.cache_clear()
    try:
        digest = _code_fingerprint()
    finally:
        _code_fingerprint.cache_clear()

    assert len(digest) == 64


def test_code_fingerprint_skips_an_entry_that_is_neither_file_nor_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    monkeypatch.setattr(f"{_AC_PATH}._PACKAGE_ROOT", package)

    def _scandir(_path: str) -> list[_OddEntry]:
        return [_OddEntry()]

    monkeypatch.setattr(ast_cache_module.os, "scandir", _scandir)
    _code_fingerprint.cache_clear()
    try:
        digest = _code_fingerprint()
    finally:
        _code_fingerprint.cache_clear()

    assert len(digest) == 64


def test_code_fingerprint_skips_a_file_that_cannot_be_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(f"{_AC_PATH}._PACKAGE_ROOT", package)

    def _open_fails(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise OSError("unreadable")

    monkeypatch.setattr(ast_cache_module, "open", _open_fails, raising=False)
    _code_fingerprint.cache_clear()
    try:
        digest = _code_fingerprint()
    finally:
        _code_fingerprint.cache_clear()

    assert len(digest) == 64


def test_read_entry_returns_none_when_the_entry_cannot_be_read(tmp_path: Path) -> None:
    handle = PrivateDirectory.open(tmp_path, create=True)
    assert handle is not None
    try:
        _write_entry(handle, "present.pickle", {"version": 1})
        assert _read_entry(handle, "missing.pickle") is None
    finally:
        handle.close()


def test_read_entry_header_returns_none_without_a_key(tmp_path: Path) -> None:
    handle = PrivateDirectory.open(tmp_path, create=True)
    assert handle is not None
    try:
        assert _read_entry_header(handle, "entry.pickle") is None
    finally:
        handle.close()


def test_constructor_falls_back_when_resolve_fails(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    with patch(f"{_AC_PATH}.Path.resolve", side_effect=OSError("boom")):
        cache = FileASTCache(cache_dir)

    assert not cache.enabled
    assert cache.cache_dir == cache_dir / "file_ast"


def test_constructor_disables_the_cache_when_opening_the_root_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(path: Path, *, create: bool) -> object:
        del path, create
        raise OSError("boom")

    monkeypatch.setattr(f"{_AC_PATH}.PrivateDirectory.open", _fail)
    cache = FileASTCache(tmp_path / "cache")

    assert not cache.enabled


def test_constructor_disables_the_cache_when_opening_the_child_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_child(parent: object, name: str, *, create: bool) -> None:
        del parent, name, create
        return None

    monkeypatch.setattr(f"{_AC_PATH}.PrivateDirectory.child", _no_child)
    cache = FileASTCache(tmp_path / "cache")

    assert not cache.enabled


def test_directory_key_rejects_a_regular_key_of_the_wrong_size(tmp_path: Path) -> None:
    cache, code_path, _ast = _cache_with_entry(tmp_path)
    key_path = cache.cache_dir / _HMAC_KEY_NAME
    key_path.write_bytes(b"short")
    directory = cache._directory
    assert directory is not None

    assert cache._directory_key(directory) is None
    assert cache.load(code_path, "draft") is None


def _no_key(_directory: PrivateDirectory) -> bytes | None:
    del _directory
    return None


def _some_key(_directory: PrivateDirectory) -> bytes | None:
    del _directory
    return b"k" * 32


def test_directory_key_handles_a_missing_key_after_creation_and_direct_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FileASTCache(tmp_path / "cache")
    directory = cache._directory
    assert directory is not None

    monkeypatch.setattr(ast_cache_module, "_load_or_create_key", _no_key)
    assert cache._directory_key(directory, create=True) is None

    monkeypatch.setattr(ast_cache_module, "_load_or_create_key", _some_key)
    assert cache._directory_key(directory, create=True) == b"k" * 32


def test_entry_cap_skips_entries_whose_stat_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileASTCache(tmp_path / "cache")
    (cache.cache_dir / "gone.pickle").write_bytes(b"x")
    cache._max_entries = 0

    def _no_stat(self: PrivateDirectory, name: str) -> None:
        del self, name
        return None

    monkeypatch.setattr(PrivateDirectory, "stat", _no_stat)
    assert cache._enforce_entry_cap() == 0


def test_prune_vanished_sources_skips_an_unreadable_header(tmp_path: Path) -> None:
    cache, _code_path, _ast = _cache_with_entry(tmp_path)
    garbage = cache.cache_dir / f"{cache._identity}-garbage.pickle"
    garbage.write_bytes(b"not a signed entry")

    assert cache._prune_vanished_sources() == 0
    assert garbage.exists()


def test_load_rejects_an_entry_with_a_malformed_head(tmp_path: Path) -> None:
    cache, code_path, _ast = _cache_with_entry(tmp_path)
    cache._path(code_path, "draft").write_bytes(b"garbage")

    assert cache.load(code_path, "draft") is None


def test_load_rejects_a_signed_header_that_is_not_valid_json(tmp_path: Path) -> None:
    cache, code_path, _ast = _cache_with_entry(tmp_path)
    key = (cache.cache_dir / _HMAC_KEY_NAME).read_bytes()
    entry_path = cache._path(code_path, "draft")
    entry_path.write_bytes(_direct_envelope(b"{not json", key))

    assert cache.load(code_path, "draft") is None


def test_load_rejects_an_entry_whose_body_read_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache, code_path, _ast = _cache_with_entry(tmp_path)
    entry_name = cache._path(code_path, "draft").name
    real_read = PrivateDirectory.read_from

    def _read(self: PrivateDirectory, name: str, offset: int) -> bytes | None:
        if name == entry_name:
            return None
        return real_read(self, name, offset)

    monkeypatch.setattr(PrivateDirectory, "read_from", _read)
    assert cache.load(code_path, "draft") is None


def test_load_rejects_payload_metadata_that_does_not_match_the_header(tmp_path: Path) -> None:
    cache, code_path, _ast = _cache_with_entry(tmp_path)
    key = (cache.cache_dir / _HMAC_KEY_NAME).read_bytes()
    entry_path = cache._path(code_path, "draft")
    entry = _decode_entry(entry_path.read_bytes(), key)
    assert entry is not None
    # Re-sign the same header with a body encoded for another cache version:
    # only the signed envelope is trusted, and its payload version decides.
    body = encode_payload(FILE_AST_CACHE_VERSION + 1, parse_source_file(code_path))
    entry_path.write_bytes(
        _direct_envelope(
            entry.header,
            key,
            payload=body,
            header_signature=entry.header_signature,
        )
    )

    assert cache.load(code_path, "draft") is None


def test_prune_stale_entries_keeps_a_foreign_entry_whose_unlink_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache, _code_path, _ast = _cache_with_entry(tmp_path)
    foreign = cache.cache_dir / f"{'0' * 64}-foreign.pickle"
    foreign.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(foreign, (old, old))
    real_unlink = PrivateDirectory.unlink

    def _unlink(self: PrivateDirectory, name: str) -> bool:
        if name == foreign.name:
            return False
        return real_unlink(self, name)

    monkeypatch.setattr(PrivateDirectory, "unlink", _unlink)
    assert cache.prune_stale_entries() == 0
    assert foreign.exists()
