"""Unit tests for the parser-owned ``project/lookup_cache.py``."""

from __future__ import annotations

import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser.project import LoadMode
from sattline_parser.project.discovery import ProjectLookup
from sattline_parser.project.formats import ArtifactKind
from sattline_parser.project.lookup_cache import (
    DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL,
    LOOKUP_CACHE_VERSION,
    MAX_LOOKUP_CACHE_FILE_BYTES,
    FileLookupCache,
    _as_file_lookup_entry,
    _load_file_lookup_entries,
    _normalize_base_dir,
    _remove_file,
)
from sattline_parser.source_io import private_cache_dir

_CACHE_PATH = "sattline_parser.project.lookup_cache"


def _write_raw(cache_dir: Path, payload: object) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "file_lookup_cache.json").write_text(json.dumps(payload), encoding="utf-8")


def test_defaults_are_exposed() -> None:
    assert DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL == 25
    assert isinstance(LOOKUP_CACHE_VERSION, int)


def test_enabled_tracks_the_root_directory(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    assert cache.enabled is True

    tmp_path.rmdir()
    assert cache.enabled is False


def test_set_get_roundtrip_is_case_insensitive(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)
    base_dir = Path("/tmp/X")
    cache.set("code", "ControlLib", "draft", base_dir=base_dir, ext=".s")
    assert cache.get("code", "controllib", "draft") == {
        "base_dir": _normalize_base_dir(base_dir),
        "ext": ".s",
    }
    assert cache.get("code", "Unknown", "draft") is None


def test_set_get_keeps_language_distinct_names_apart(tmp_path: Path) -> None:
    """``Straße`` and ``STRASSE`` are different units, so they need two entries."""
    cache = FileLookupCache(tmp_path, write_through=True)
    sharp = tmp_path / "sharp"
    upper = tmp_path / "upper"
    cache.set("code", "Straße", "draft", base_dir=sharp, ext=".s")
    cache.set("code", "STRASSE", "draft", base_dir=upper, ext=".s")

    assert cache.get("code", "Straße", "draft") == {"base_dir": str(sharp), "ext": ".s"}
    assert cache.get("code", "STRASSE", "draft") == {"base_dir": str(upper), "ext": ".s"}
    assert cache.get("code", "Strasse", "draft") == {"base_dir": str(upper), "ext": ".s"}


def test_set_get_roundtrips_resolved_base_dir(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    cache = FileLookupCache(tmp_path, write_through=True)
    cache.set("deps", "Lib", "official", base_dir=base, ext=".z")
    entry = cache.get("deps", "lib", "official")
    assert entry is not None
    assert entry["base_dir"] == str(base.resolve())


def test_set_identical_entry_is_not_mutating(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    assert cache._pending_mutations == 1
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    assert cache._pending_mutations == 1


def test_forget_removes_entry(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    cache.forget("code", "A", "draft")
    assert cache.get("code", "A", "draft") is None
    cache.forget("code", "A", "draft")


def test_write_through_persists_and_reloads(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)
    base_dir = tmp_path / "lib"
    base_dir.mkdir()
    cache.set("code", "Lib", "official", base_dir=base_dir, ext=".x")
    reloaded = FileLookupCache(tmp_path, write_through=True)
    assert reloaded.get("code", "lib", "official") == {
        "base_dir": _normalize_base_dir(base_dir),
        "ext": ".x",
    }


def test_flush_interval_skips_disk_until_threshold(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=2)
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    assert not (tmp_path / "file_lookup_cache.json").exists()
    cache.set("deps", "A", "draft", base_dir=Path("/x"), ext=".l")
    assert (tmp_path / "file_lookup_cache.json").exists()


def test_flush_noop_when_clean(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache.flush()
    assert not (tmp_path / "file_lookup_cache.json").exists()


def test_invalid_flush_interval_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="flush_interval"):
        FileLookupCache(tmp_path, flush_interval=0)


def test_prunes_wrong_version_at_startup(tmp_path: Path) -> None:
    _write_raw(tmp_path, {"version": LOOKUP_CACHE_VERSION + 1, "entries": {}})
    cache = FileLookupCache(tmp_path)
    assert cache.drain_startup_pruned_entries() == 1
    assert cache.get("code", "A", "draft") is None


def test_prunes_corrupted_json_at_startup(tmp_path: Path) -> None:
    (tmp_path / "file_lookup_cache.json").write_text("{not json", encoding="utf-8")
    cache = FileLookupCache(tmp_path)
    assert cache.drain_startup_pruned_entries() == 1
    assert not (tmp_path / "file_lookup_cache.json").exists()


def test_prunes_a_cache_file_that_is_not_utf8(tmp_path: Path) -> None:
    """An undecodable file is unusable, not a reason to fail the load."""
    (tmp_path / "file_lookup_cache.json").write_bytes(b"\xff\xfe\x80")
    cache = FileLookupCache(tmp_path)
    assert cache.drain_startup_pruned_entries() == 1
    assert not (tmp_path / "file_lookup_cache.json").exists()


def test_load_ignores_corrupt_or_wrong_version_json_direct(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    (tmp_path / "file_lookup_cache.json").write_text("{bad", encoding="utf-8")
    cache._load()
    assert cache.get("code", "A", "draft") is None
    _write_raw(tmp_path, [1, 2, 3])
    cache._load()
    assert cache.get("code", "A", "draft") is None
    _write_raw(
        tmp_path, {"version": LOOKUP_CACHE_VERSION + 1, "entries": {"code:draft:A": {"base_dir": "/x", "ext": ".s"}}}
    )
    cache._load()
    assert cache.get("code", "A", "draft") is None


def test_ignores_unparseable_entries_on_load(tmp_path: Path) -> None:
    _write_raw(tmp_path, {"version": LOOKUP_CACHE_VERSION, "entries": {"code:draft:A": "bad"}})
    cache = FileLookupCache(tmp_path, write_through=True)
    assert cache.get("code", "A", "draft") is None


def test_set_guards_against_non_dict_entries(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    cache._data = {"version": LOOKUP_CACHE_VERSION, "entries": 42}
    cache.set("code", "A", "draft", base_dir=Path("/x"), ext=".s")
    cache.forget("code", "A", "draft")
    assert cache.get("code", "A", "draft") is None


def test_normalize_base_dir_resolves(tmp_path: Path) -> None:
    base = tmp_path / "sub"
    base.mkdir()
    assert _normalize_base_dir(base) == str(base.resolve())


def test_normalize_base_dir_falls_back_on_resolve_error(tmp_path: Path) -> None:
    with patch(f"{_CACHE_PATH}.Path.resolve", side_effect=OSError("boom")):
        assert _normalize_base_dir(Path("~")) == str(Path("~").expanduser())


def test_as_file_lookup_entry_shapes() -> None:
    assert _as_file_lookup_entry({"base_dir": "/x", "ext": ".s"}) == {"base_dir": "/x", "ext": ".s"}
    assert _as_file_lookup_entry(None) is None
    assert _as_file_lookup_entry({"base_dir": "/x"}) is None
    assert _as_file_lookup_entry({"base_dir": 1, "ext": ".s"}) is None


def test_load_file_lookup_entries_shapes() -> None:
    assert _load_file_lookup_entries({"code:draft:A": {"base_dir": "/x", "ext": ".s"}}) == {
        "code:draft:A": {"base_dir": "/x", "ext": ".s"}
    }
    assert _load_file_lookup_entries(None) is None
    assert _load_file_lookup_entries({"code:draft:A": {}}) is None
    assert _load_file_lookup_entries({1: {"base_dir": "/x", "ext": ".s"}}) is None


def test_remove_file(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    assert not _remove_file(missing)
    present = tmp_path / "x"
    present.write_text("x", encoding="utf-8")
    assert _remove_file(present)
    assert not present.exists()
    (tmp_path / "locked").write_text("x", encoding="utf-8")
    with patch(f"{_CACHE_PATH}.Path.unlink", side_effect=OSError("boom")):
        assert not _remove_file(tmp_path / "locked")


def test_write_failure_is_tolerated_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)

    with patch("sattline_parser.project._atomic.PrivateDirectory.write_atomic", side_effect=OSError("boom")):
        cache.set("code", "Lib", "draft", base_dir=tmp_path, ext=".s")

    assert cache.get("code", "lib", "draft") is not None
    assert not list(tmp_path.glob("*.tmp"))


def test_flush_tolerates_a_write_failure(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, flush_interval=None)
    cache.set("code", "Lib", "draft", base_dir=tmp_path, ext=".s")

    with patch.object(FileLookupCache, "_save", side_effect=OSError("boom")):
        cache.flush()

    assert cache.get("code", "lib", "draft") is not None


def test_prunes_an_abandoned_temporary_sibling(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    abandoned = tmp_path / "file_lookup_cache.json.123.abcdef.tmp"
    abandoned.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(abandoned, (old, old))

    assert cache.prune_stale_entries() == 1
    assert not abandoned.exists()


def test_keeps_a_temporary_sibling_a_writer_may_still_own(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    inflight = tmp_path / "file_lookup_cache.json.123.abcdef.tmp"
    inflight.write_bytes(b"x")

    assert cache.prune_stale_entries() == 0
    assert inflight.exists()


def test_pruning_does_not_stat_a_recorded_base(tmp_path: Path) -> None:
    """A recorded base is untrusted data, so startup never touches it.

    On Windows a planted UNC path would otherwise turn a prune into an outbound
    SMB connection. The entry is kept and resolution is what rejects it.
    """
    cache = FileLookupCache(tmp_path, write_through=True)
    cache.set("code", "A", "draft", base_dir=tmp_path / "gone", ext=".s")

    with patch("pathlib.Path.is_dir", side_effect=AssertionError("prune must not stat a recorded base")):
        assert cache.prune_stale_entries() == 0

    reloaded = FileLookupCache(tmp_path)
    assert reloaded.get("code", "A", "draft") is not None


def test_resolution_forgets_a_recorded_base_outside_the_roots(tmp_path: Path) -> None:
    """A planted base outside the configured roots is dropped, never trusted."""
    cache = FileLookupCache(tmp_path, write_through=True)
    cache.set("code", "Planted", "draft", base_dir=Path("/planted"), ext=".s")
    lookup = ProjectLookup([tmp_path], LoadMode.DRAFT, cache=cache)

    assert lookup.find("Planted", ArtifactKind.CODE) is None
    assert cache.get("code", "Planted", "draft") is None


def test_caps_the_entry_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)
    for name in ("A", "B", "C"):
        cache.set("code", name, "draft", base_dir=tmp_path, ext=".s")
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 2)

    assert cache.prune_stale_entries() == 1

    reloaded = FileLookupCache(tmp_path)
    assert sum(1 for name in ("A", "B", "C") if reloaded.get("code", name, "draft") is not None) == 2


def test_prune_keeps_the_file_when_the_rewrite_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed cap rewrite leaves the old file; the next flush replaces it."""
    entries = {f"code:draft:{name}": {"base_dir": str(tmp_path), "ext": ".s"} for name in ("A", "B")}
    _write_raw(tmp_path, {"version": LOOKUP_CACHE_VERSION, "entries": entries})
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 1)

    with patch("sattline_parser.project._atomic.PrivateDirectory.write_atomic", side_effect=OSError("boom")):
        cache = FileLookupCache(tmp_path)

    assert cache.drain_startup_pruned_entries() == 0
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert len(payload["entries"]) == 2


def test_prune_temporary_files_is_a_noop_without_a_cache_directory(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path / "cache")
    shutil.rmtree(cache.cache_dir)

    assert cache._prune_temporary_files() == 0


def test_set_enforces_the_cap_during_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cap runs on every write, not only at startup."""
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 2)
    cache = FileLookupCache(tmp_path, write_through=True)

    for name in ("A", "B", "C", "D"):
        cache.set("code", name, "draft", base_dir=tmp_path, ext=".s")

    present = [name for name in ("A", "B", "C", "D") if cache.get("code", name, "draft") is not None]
    assert present == ["C", "D"]
    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert len(payload["entries"]) == 2


def test_set_honours_a_zero_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{_CACHE_PATH}.MAX_LOOKUP_CACHE_ENTRIES", 0)
    cache = FileLookupCache(tmp_path, flush_interval=None)

    cache.set("code", "A", "draft", base_dir=tmp_path, ext=".s")

    assert cache.get("code", "A", "draft") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_direct_constructor_refuses_a_non_private_directory(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o777)
    try:
        cache = FileLookupCache(shared / "cache")
        assert not cache.enabled
        cache.set("code", "A", "draft", base_dir=tmp_path, ext=".s")
        assert not (shared / "cache").exists()
    finally:
        os.chmod(shared, 0o700)


def test_constructor_fails_closed_when_the_private_open_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(path: Path, *, create: bool) -> object:
        del path, create
        raise OSError("boom")

    monkeypatch.setattr("sattline_parser.project.lookup_cache.PrivateDirectory.open", _fail)
    cache = FileLookupCache(tmp_path / "cache")

    assert not cache.enabled
    cache.set("code", "A", "draft", base_dir=tmp_path, ext=".s")
    assert cache.get("code", "A", "draft") is not None
    cache.flush()
    assert not (tmp_path / "cache").exists()


def test_relative_cache_dir_is_normalized_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cache = FileLookupCache(Path("relative-cache"))

    assert cache.enabled
    assert cache.cache_dir == (tmp_path / "relative-cache").resolve()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_privacy_is_checked_before_creating_a_leaf_directory(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o777)
    target = shared / "cache"
    try:
        assert private_cache_dir(target) is None
        assert not target.exists()
    finally:
        os.chmod(shared, 0o700)


def test_lookup_prune_removes_only_owned_temporary_names(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path)
    old = time.time() - 7200
    unrelated = tmp_path / "other.tmp"
    unrelated.write_bytes(b"keep")
    owned = tmp_path / "file_lookup_cache.json.123.abcdef.tmp"
    owned.write_bytes(b"drop")
    for path in (unrelated, owned):
        os.utime(path, (old, old))

    assert cache._prune_temporary_files() == 1
    assert unrelated.exists()
    assert not owned.exists()


def test_an_oversized_snapshot_is_rejected_without_reading_it(tmp_path: Path) -> None:
    (tmp_path / "file_lookup_cache.json").write_bytes(b" " * (MAX_LOOKUP_CACHE_FILE_BYTES + 1))

    cache = FileLookupCache(tmp_path)

    assert cache.enabled
    assert cache.drain_startup_pruned_entries() == 1
    assert not (tmp_path / "file_lookup_cache.json").exists()


def test_a_deeply_nested_snapshot_is_unusable_not_a_crash(tmp_path: Path) -> None:
    depth = 3000
    (tmp_path / "file_lookup_cache.json").write_text("[" * depth + "]" * depth, encoding="utf-8")

    cache = FileLookupCache(tmp_path)

    assert cache.enabled
    assert cache.drain_startup_pruned_entries() == 1
    assert not (tmp_path / "file_lookup_cache.json").exists()


def test_sequential_writers_merge_instead_of_overwriting(tmp_path: Path) -> None:
    first = FileLookupCache(tmp_path, flush_interval=None)
    second = FileLookupCache(tmp_path, flush_interval=None)
    first.set("code", "A", "draft", base_dir=tmp_path, ext=".s")
    second.set("code", "B", "draft", base_dir=tmp_path, ext=".s")

    first.flush()
    second.flush()

    reloaded = FileLookupCache(tmp_path)
    assert reloaded.get("code", "A", "draft") is not None
    assert reloaded.get("code", "B", "draft") is not None


def test_concurrent_threads_do_not_corrupt_the_snapshot(tmp_path: Path) -> None:
    cache = FileLookupCache(tmp_path, write_through=True)

    def _worker(worker: int) -> None:
        for index in range(20):
            name = f"N{worker}_{index}"
            cache.set("code", name, "draft", base_dir=tmp_path, ext=".s")
            cache.get("code", name, "draft")

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_worker, worker) for worker in range(4)]
        for future in futures:
            future.result()

    payload = json.loads((tmp_path / "file_lookup_cache.json").read_text(encoding="utf-8"))
    assert payload["version"] == LOOKUP_CACHE_VERSION
    assert isinstance(payload["entries"], dict)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_constructor_disables_a_cache_whose_directory_is_unreadable(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    os.chmod(cache_dir, 0o000)
    try:
        cache = FileLookupCache(cache_dir)
        assert not cache.enabled
        cache.set("code", "A", "draft", base_dir=tmp_path, ext=".s")
    finally:
        os.chmod(cache_dir, 0o700)
    assert not (cache_dir / "file_lookup_cache.json").exists()


def test_constructor_disables_the_cache_when_startup_prune_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(self: FileLookupCache) -> int:
        del self
        raise OSError("boom")

    monkeypatch.setattr(FileLookupCache, "_initial_load_and_prune", _boom)
    cache = FileLookupCache(tmp_path / "cache")

    assert not cache.enabled
    assert cache.get("code", "A", "draft") is None
