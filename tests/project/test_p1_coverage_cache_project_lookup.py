"""Focused coverage tests for the project file-lookup cache edge and failure paths."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.lookup_cache import (
    LOOKUP_CACHE_VERSION,
    MAX_LOOKUP_CACHE_FILE_BYTES,
    FileLookupCache,
    _decode_payload,
    _directory_identity,
)

_CACHE_PATH = "sattline_parser.project.lookup_cache"


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700)
    os.chmod(path, 0o700)
    return path


def _no_read_prefix(_self: PrivateDirectory, _name: str, _limit: int) -> bytes | None:
    del _self, _name, _limit
    return None


def _refuse_unlink(_self: PrivateDirectory, _name: str) -> bool:
    del _self, _name
    return False


def _write_raw(cache_dir: Path, payload: object) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "file_lookup_cache.json").write_text(json.dumps(payload), encoding="utf-8")


def _valid_payload(names: tuple[str, ...]) -> dict[str, object]:
    return {
        "version": LOOKUP_CACHE_VERSION,
        "entries": {f"code:draft:{name}": {"base_dir": "/x", "ext": ".s"} for name in names},
    }


def test_directory_identity_reports_dev_inode_and_missing_path(tmp_path: Path) -> None:
    info = tmp_path.stat()
    assert _directory_identity(tmp_path) == (info.st_dev, info.st_ino)
    assert _directory_identity(tmp_path / "missing") is None


def test_decode_payload_rejects_an_oversized_snapshot() -> None:
    assert _decode_payload(b" " * (MAX_LOOKUP_CACHE_FILE_BYTES + 1)) is None


def test_constructor_falls_back_when_resolve_fails(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    with patch(f"{_CACHE_PATH}.Path.resolve", side_effect=OSError("boom")):
        cache = FileLookupCache(cache_dir)

    assert not cache.enabled
    assert cache.cache_dir == cache_dir.expanduser()


def test_disable_is_safe_when_there_is_no_directory(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache._disable()
    cache._disable()

    assert not cache.enabled


def test_enabled_detects_a_recorded_root_identity_mismatch(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache._root_identity = (0, 0)

    assert not cache.enabled
    assert cache._directory is None


def test_read_payload_is_empty_for_a_disabled_cache(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache._disable()

    assert cache._read_payload() == (None, False, False)


def test_read_payload_reports_an_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    _write_raw(tmp_path, _valid_payload(("A",)))
    monkeypatch.setattr(PrivateDirectory, "read_prefix", _no_read_prefix)

    assert cache._read_payload() == (None, True, True)


def test_load_accepts_valid_entries_and_leaves_data_alone_when_missing(tmp_path: Path) -> None:
    cache = FileLookupCache(_private_dir(tmp_path / "valid"))
    _write_raw(cache.cache_dir, _valid_payload(("A",)))
    cache._load()
    assert cache.get("code", "A", "draft") == {"base_dir": "/x", "ext": ".s"}

    empty = FileLookupCache(_private_dir(tmp_path / "empty"))
    empty._data = {"version": LOOKUP_CACHE_VERSION, "entries": {"code:draft:KEEP": {"base_dir": "/x", "ext": ".s"}}}
    empty._load()
    assert empty.get("code", "Keep", "draft") is not None


def test_initial_load_returns_when_the_root_is_no_longer_current(tmp_path: Path) -> None:
    cache = FileLookupCache(_private_dir(tmp_path / "gone"))
    shutil.rmtree(cache.cache_dir)

    assert cache._initial_load_and_prune() == 0


def test_initial_load_keeps_an_invalid_file_when_unlink_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _private_dir(tmp_path / "cache")
    _write_raw(root, {"version": LOOKUP_CACHE_VERSION + 1, "entries": {}})
    monkeypatch.setattr(PrivateDirectory, "unlink", _refuse_unlink)
    cache = FileLookupCache(root)

    assert cache.drain_startup_pruned_entries() == 0
    assert (root / "file_lookup_cache.json").exists()


def test_initial_load_caps_surplus_entries_and_writes_survivors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 1)
    root = _private_dir(tmp_path / "cache")
    _write_raw(root, _valid_payload(("A", "B")))

    cache = FileLookupCache(root)

    assert cache.drain_startup_pruned_entries() == 1
    assert cache.get("code", "A", "draft") is None
    assert cache.get("code", "B", "draft") == {"base_dir": "/x", "ext": ".s"}


def test_prune_stale_entries_returns_when_root_is_not_current(tmp_path: Path) -> None:
    cache = FileLookupCache(_private_dir(tmp_path / "gone"))
    shutil.rmtree(cache.cache_dir)

    assert cache.prune_stale_entries() == 0


def test_prune_stale_entries_removes_an_invalid_file(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    target = tmp_path / "file_lookup_cache.json"
    target.write_text("{bad", encoding="utf-8")

    assert cache.prune_stale_entries() == 1
    assert not target.exists()


def test_prune_stale_entries_keeps_an_invalid_file_when_unlink_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FileLookupCache(tmp_path)
    target = tmp_path / "file_lookup_cache.json"
    target.write_text("{bad", encoding="utf-8")
    monkeypatch.setattr(PrivateDirectory, "unlink", _refuse_unlink)

    assert cache.prune_stale_entries() == 0
    assert target.exists()


def test_prune_stale_entries_survives_a_failed_cap_rewrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    _write_raw(tmp_path, _valid_payload(("A", "B")))
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 1)

    with patch("sattline_parser.project._atomic.PrivateDirectory.write_atomic", side_effect=OSError("boom")):
        assert cache.prune_stale_entries() == 0

    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert len(payload["entries"]) == 2


def test_prune_temporary_files_skips_a_non_regular_owned_temp(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    temp = tmp_path / "file_lookup_cache.json.123.abcdef.tmp"
    temp.mkdir()

    assert cache._prune_temporary_files() == 0
    assert temp.is_dir()


def test_prune_temporary_files_skips_a_failed_unlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    temp = tmp_path / "file_lookup_cache.json.123.abcdef.tmp"
    temp.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(temp, (old, old))
    monkeypatch.setattr(PrivateDirectory, "unlink", _refuse_unlink)

    assert cache._prune_temporary_files() == 0
    assert temp.exists()


def test_write_entries_locked_rejects_a_disabled_cache(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache._disable()

    with pytest.raises(OSError, match="directory changed"):
        cache._write_entries_locked({})


def test_file_lock_rejects_an_invalid_directory(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    directory = cache._directory
    assert directory is not None
    directory.close()

    with pytest.raises(OSError, match="directory changed"), cache._file_lock(directory):
        pass


def test_file_lock_reclaims_a_stale_lock(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    directory = cache._directory
    assert directory is not None
    lock_path = cache.cache_dir / ".file_lookup_cache.lock"
    lock_path.write_bytes(b"")
    old = time.time() - 7200
    os.utime(lock_path, (old, old))

    with cache._file_lock(directory):
        assert lock_path.exists()
    assert not lock_path.exists()


def test_file_lock_retries_when_the_lock_create_returns_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    directory = cache._directory
    assert directory is not None
    real_create = PrivateDirectory.create_exclusive
    calls = 0

    def _create(self: PrivateDirectory, name: str, data: bytes) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        return real_create(self, name, data)

    monkeypatch.setattr(PrivateDirectory, "create_exclusive", _create)
    with cache._file_lock(directory):
        assert calls == 2
    assert calls == 2


def test_file_lock_reports_a_lock_creation_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    directory = cache._directory
    assert directory is not None

    def _create(self: PrivateDirectory, name: str, data: bytes) -> bool:
        del self, name, data
        raise OSError("boom")

    monkeypatch.setattr(PrivateDirectory, "create_exclusive", _create)
    with pytest.raises(OSError, match="lock could not be created") as info, cache._file_lock(directory):
        pass
    assert isinstance(info.value.__cause__, OSError)


def test_file_lock_times_out_on_a_fresh_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path)
    directory = cache._directory
    assert directory is not None
    lock_path = cache.cache_dir / ".file_lookup_cache.lock"
    lock_path.write_bytes(b"")
    monkeypatch.setattr(f"{_CACHE_PATH}._LOCK_WAIT_SECONDS", 0.0)

    with pytest.raises(OSError, match="timed out"), cache._file_lock(directory):
        pass
    assert lock_path.exists()


def test_write_payload_requires_usable_entries_and_writes_valid_ones(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)

    with pytest.raises(OSError, match="no usable entries"):
        cache._write_payload({"version": LOOKUP_CACHE_VERSION, "entries": "bad"})
    cache._write_payload(_valid_payload(("A",)))

    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert payload["entries"]["code:draft:A"] == {"base_dir": "/x", "ext": ".s"}


def test_save_serializes_current_entries_and_handles_a_non_mapping_table(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    cache._save()
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert "code:draft:A" in payload["entries"]

    cache._data = {"version": LOOKUP_CACHE_VERSION, "entries": 42}
    cache._save()
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert payload["entries"] == {}


def test_enforce_entry_cap_skips_a_keep_key_that_was_not_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 0)
    entries: dict[object, object] = {
        1: {"base_dir": "/x", "ext": ".s"},
        "a": {"base_dir": "/x", "ext": ".s"},
    }

    assert cache._enforce_entry_cap(entries, "keep") == ["a"]
    assert list(entries) == [1]


def test_flush_caps_pending_changes_while_keeping_the_last_changed_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    for name in ("A", "B", "C"):
        cache.set("code", name, "draft", base_dir=tmp_path, ext=".s")
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 1)

    cache.flush()

    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert list(payload["entries"]) == ["code:draft:C"]
    assert cache.get("code", "C", "draft") is not None


def test_flush_caps_merged_changes_when_the_last_changed_key_is_not_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    for name in ("A", "B", "C"):
        cache.set("code", name, "draft", base_dir=tmp_path, ext=".s")
    cache.forget("code", "C", "draft")
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 1)

    cache.flush()

    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert list(payload["entries"]) == ["code:draft:B"]


def test_flush_without_pending_changes_serializes_the_current_table(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)

    cache._dirty = True
    cache._pending_changes.clear()
    cache._data = {"version": LOOKUP_CACHE_VERSION, "entries": None}
    cache.flush()
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert payload["entries"] == {}
    assert cache._dirty is False

    cache._dirty = True
    cache._pending_changes.clear()
    cache._data = {
        "version": LOOKUP_CACHE_VERSION,
        "entries": {
            "code:draft:Good": {"base_dir": "/x", "ext": ".s"},
            1: {"base_dir": "/y", "ext": ".s"},
            "code:draft:Bad": {"base_dir": "/z"},
        },
    }
    cache.flush()
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert payload["entries"] == {"code:draft:Good": {"base_dir": "/x", "ext": ".s"}}
