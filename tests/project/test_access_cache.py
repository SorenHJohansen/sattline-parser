"""Tests for the signed project-level access cache (``project/access_cache.py``).

All inputs are synthetic but fully proven: synthetic gate listings, access
records that satisfy the version 1 record invariants, and a real private cache
directory under ``tmp_path``. The store is exercised through direct
``save``/``load``/``prune`` calls only; no project loader is involved.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import access_cache as ac
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.access_cache import (
    ACCESS_CACHE_VERSION,
    MAX_ACCESS_CACHE_ENTRIES,
    AccessCache,
    AccessCacheStats,
)
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
)
from sattline_parser.project.access_records import (
    ACCESS_RECORD_SCHEMA_VERSION,
    AccessRecord,
    encode_access_record,
)
from sattline_parser.project.introspection import (
    AccessMode,
    AccessRole,
    ReferenceOrigin,
    ResolvedAccess,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project.semantic_cache import _CACHE_MAGIC as _SEMANTIC_MAGIC

_SHA = "0123456789abcdef" * 4


# ---------------------------------------------------------------------------
# Synthetic listings, rows, and records
# ---------------------------------------------------------------------------


def _make_entry(view_key: str, *, source_sha256: str = _SHA) -> UnitAccessGateEntry:
    return UnitAccessGateEntry(
        view_key=view_key,
        unit_key=view_key.upper(),
        name=view_key,
        mode="draft",
        source_path=f"/tmp/{view_key}.s",
        source_sha256=source_sha256,
        sidecar_sha256=_SHA,
        file=f"{view_key}.s",
        library="libs",
        source_key=f"libs/{view_key}.s",
        stem=view_key,
        graphics_source=None,
        graphics_file=None,
        graphics_library=None,
        graphics_loaded=False,
        graphics_sha256=None,
    )


def _make_listing(*view_keys: str) -> AccessGateListing:
    return AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=tuple(_make_entry(view_key) for view_key in view_keys),
        identity_views=tuple((view_key, view_key) for view_key in sorted(view_keys)),
    )


def _row(
    *,
    text: str = "Speed",
    span: SourceSpan | None = None,
    target_key: str | None = "libs/Main.s/Speed",
    unresolved_reason: UnresolvedReason | None = None,
    line: int = 3,
    column: int = 5,
) -> ResolvedAccess:
    if span is not None:
        line = span.line
        column = span.column
    return ResolvedAccess(
        owner="Main",
        program="Main",
        source="Main.s",
        file="Main.s",
        library="libs",
        module_path=(),
        kind=SymbolKind.VARIABLE,
        text=text,
        state=None,
        role=AccessRole.READ,
        mode=AccessMode.READ,
        line=line,
        column=column,
        length=5,
        span=span,
        target_key=target_key,
        unresolved_reason=unresolved_reason,
        origin=ReferenceOrigin.SOURCE,
    )


def _alpha_rows() -> tuple[ResolvedAccess, ...]:
    return (
        _row(span=SourceSpan(start=10, end=15, line=3, column=5), text="Speed", target_key="libs/Main.s/Speed"),
        _row(span=SourceSpan(start=20, end=25, line=4, column=5), text="Temp", target_key="libs/Main.s/Temp"),
    )


def _make_record(listing: AccessGateListing) -> AccessRecord:
    accesses: dict[str, tuple[ResolvedAccess, ...]] = {}
    for entry in listing.units:
        accesses[entry.unit_key] = _alpha_rows() if entry.unit_key == "ALPHA" else ()
    return AccessRecord(listing=listing, accesses=accesses)


def _parts() -> tuple[AccessGateListing, AccessRecord]:
    listing = _make_listing("alpha", "beta")
    return listing, _make_record(listing)


# ---------------------------------------------------------------------------
# Direct store helpers
# ---------------------------------------------------------------------------


def _entry_name(cache: AccessCache, listing: AccessGateListing) -> str:
    return cache._entry_name(listing)


def _entry_path(cache: AccessCache, listing: AccessGateListing) -> Path:
    return cache.cache_dir / _entry_name(cache, listing)


def _read_key_bytes(cache: AccessCache) -> bytes:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        key = ac._ENVELOPE.read_key(directory)
        assert key is not None
        return key
    finally:
        directory.close()


def _write_raw(cache: AccessCache, name: str, data: bytes) -> None:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        directory.write_atomic(name, data)
    finally:
        directory.close()


def _craft_entry(
    cache: AccessCache,
    listing: AccessGateListing,
    record: AccessRecord,
    *,
    meta_mutate: Callable[[dict[str, object]], None] | None = None,
    payload_mutate: Callable[[JsonObject], None] | None = None,
    body: bytes | None = None,
    name: str | None = None,
) -> None:
    """Write one signed entry with deliberately mutated metadata or payload."""
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(listing)
    if meta_mutate is not None:
        meta_mutate(meta)
    payload = encode_access_record(record)
    if payload_mutate is not None:
        payload_mutate(payload)
    encoded_body = ac.encode_body(payload) if body is None else body
    entry_name = name if name is not None else _entry_name(cache, listing)
    _write_raw(cache, entry_name, ac._ENVELOPE.encode_entry(meta, encoded_body, key_bytes))


def _entry_files(cache: AccessCache) -> list[Path]:
    return sorted(cache.cache_dir.glob(f"*{ac._ENTRY_SUFFIX}"))


# ---------------------------------------------------------------------------
# Round trip, entry shape, and counters
# ---------------------------------------------------------------------------


def test_save_then_load_returns_the_full_equal_record(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.enabled
    assert not cache.read_only

    assert cache.save(listing, record) is True
    assert cache.saves == 1

    loaded = cache.load(listing)

    assert loaded is not None
    assert loaded == record
    assert loaded.listing == listing
    assert loaded.accesses["ALPHA"] == _alpha_rows()
    assert loaded.accesses["BETA"] == ()
    assert cache.hits == 1
    assert cache.misses == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0
    assert cache.stats == AccessCacheStats(
        hits=1,
        misses=0,
        saves=1,
        corrupt_records=0,
        version_mismatches=0,
        stale_candidates=0,
    )


def test_missing_entry_is_a_plain_miss_without_other_counters(tmp_path: Path) -> None:
    listing, _record = _parts()
    cache = AccessCache(tmp_path / "cache")

    assert cache.load(listing) is None

    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_hit_and_miss_counters_track_each_load(tmp_path: Path) -> None:
    listing, record = _parts()
    other = _make_listing("alpha", "gamma")
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    assert cache.load(listing) is not None
    assert cache.load(other) is None
    assert cache.load(listing) is not None

    assert cache.hits == 2
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.stale_candidates == 0


def test_stats_snapshot_is_a_point_in_time_copy(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    before = cache.stats

    assert cache.load(listing) is not None

    assert before.hits == 0
    assert cache.stats.hits == 1
    assert cache.stats.saves == 1


def test_stored_entry_uses_the_identity_prefix_plus_listing_digest_name(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    name = _entry_name(cache, listing)

    assert name == f"{cache._identity}-{listing.digest}{ac._ENTRY_SUFFIX}"
    assert listing.digest in name
    assert "/tmp/alpha.s" not in name
    assert _entry_path(cache, listing).is_file()


def test_stored_payload_is_canonical_record_json_with_a_signed_header(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    raw = _entry_path(cache, listing).read_bytes()

    assert raw.startswith(ac._CACHE_MAGIC)
    assert not raw.startswith(b"\x80")  # never a pickle
    head = ac._ENVELOPE.split_head(raw)
    assert head is not None
    _header_signature, _payload_signature, header_bytes = head
    header = require_json_object(json.loads(header_bytes), path="header")
    assert header["cache_version"] == ACCESS_CACHE_VERSION
    assert header["record_schema_version"] == ACCESS_RECORD_SCHEMA_VERSION
    assert header["gate_schema_version"] == ACCESS_GATE_SCHEMA_VERSION
    assert header["listing_digest"] == listing.digest
    payload_offset = ac._ENVELOPE.payload_offset(header_bytes)
    body = raw[payload_offset:]
    assert body == ac.encode_body(encode_access_record(record))


def test_the_magic_identity_and_directory_are_distinct() -> None:
    assert ACCESS_CACHE_VERSION == 1
    assert ACCESS_RECORD_SCHEMA_VERSION == 2
    assert ACCESS_GATE_SCHEMA_VERSION == 2
    assert ac._CACHE_MAGIC == b"SATTLINE-PARSER-ACCESSES-V1\n"
    assert ac._CACHE_MAGIC != _SEMANTIC_MAGIC
    assert ac._KEY_DIR_NAME == "accesses"
    assert ac._HMAC_KEY_NAME == ".accesses-hmac-key"
    assert ac._IDENTITY_DOMAIN == b"sattline-parser:access-cache\x00"


def test_the_store_directory_is_a_peer_of_the_semantic_store(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    assert cache.cache_dir == tmp_path / "cache" / "accesses"
    assert (cache.cache_dir / ".accesses-hmac-key").is_file()


# ---------------------------------------------------------------------------
# Fail-closed loads: corruption, versions, staleness, ordinary misses
# ---------------------------------------------------------------------------


def test_a_tampered_entry_byte_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    path = _entry_path(cache, listing)
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert cache.load(listing) is None

    assert cache.misses == 1
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_a_garbage_entry_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    _write_raw(cache, _entry_name(cache, listing), b"\x00not an access cache entry")

    assert cache.load(listing) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_foreign_identity_header_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _foreign(meta: dict[str, object]) -> None:
        meta["parser_version"] = "0.0.0"

    _craft_entry(cache, listing, record, meta_mutate=_foreign)

    assert cache.load(listing) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_resigned_shape_error_payload_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _drop_units(payload: JsonObject) -> None:
        del payload["units"]

    _craft_entry(cache, listing, record, payload_mutate=_drop_units)

    assert cache.load(listing) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cache_version", ACCESS_CACHE_VERSION + 1),
        ("record_schema_version", ACCESS_RECORD_SCHEMA_VERSION + 1),
        ("gate_schema_version", ACCESS_GATE_SCHEMA_VERSION + 1),
    ],
)
def test_a_header_schema_version_bump_counts_as_a_version_mismatch(
    tmp_path: Path,
    field: str,
    value: int,
) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _bump(meta: dict[str, object]) -> None:
        meta[field] = value

    _craft_entry(cache, listing, record, meta_mutate=_bump)

    assert cache.load(listing) is None

    assert cache.misses == 1
    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0
    assert cache.stale_candidates == 0


def test_a_payload_schema_version_bump_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _bump(payload: JsonObject) -> None:
        payload["schema_version"] = ACCESS_RECORD_SCHEMA_VERSION + 1

    _craft_entry(cache, listing, record, payload_mutate=_bump)

    assert cache.load(listing) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_different_listing_is_an_ordinary_miss_with_a_different_entry_name(tmp_path: Path) -> None:
    listing, record = _parts()
    other = _make_listing("alpha", "gamma")
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    assert _entry_name(cache, listing) != _entry_name(cache, other)
    assert cache.load(other) is None

    assert cache.misses == 1
    assert cache.hits == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_a_same_name_entry_whose_header_listing_digest_disagrees_is_stale(tmp_path: Path) -> None:
    listing, record = _parts()
    other = _make_listing("alpha", "gamma")
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _wrong_digest(meta: dict[str, object]) -> None:
        meta["listing_digest"] = other.digest

    _craft_entry(cache, listing, record, meta_mutate=_wrong_digest)

    assert cache.load(listing) is None

    assert cache.misses == 1
    assert cache.stale_candidates == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0


def test_a_same_name_entry_whose_record_listing_disagrees_is_stale(tmp_path: Path) -> None:
    listing, record = _parts()
    other = _make_listing("alpha", "gamma")
    other_record = _make_record(other)
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    # The entry keeps this listing's name and header, but the payload is the
    # other listing's record, re-signed with the real key.
    _craft_entry(cache, listing, other_record)

    assert cache.load(listing) is None

    assert cache.misses == 1
    assert cache.stale_candidates == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0


def test_save_refuses_a_record_whose_listing_differs(tmp_path: Path) -> None:
    listing, _record = _parts()
    other = _make_listing("alpha", "gamma")
    other_record = _make_record(other)
    cache = AccessCache(tmp_path / "cache")

    assert cache.save(listing, other_record) is False
    assert cache.saves == 0
    assert _entry_files(cache) == []


# ---------------------------------------------------------------------------
# Read-only, disabled, and closed handles
# ---------------------------------------------------------------------------


def test_a_read_only_handle_reads_without_mutating_and_never_writes(tmp_path: Path) -> None:
    listing, record = _parts()
    writer = AccessCache(tmp_path / "cache")
    assert writer.save(listing, record) is True
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}

    reader = AccessCache(tmp_path / "cache", read_only=True)

    assert reader.enabled
    assert reader.read_only
    loaded = reader.load(listing)
    assert loaded == record
    assert reader.hits == 1
    assert reader.save(listing, record) is False
    assert reader.saves == 0
    reader.prune()
    reader.close()
    reader.close()
    after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}
    assert after == before


def test_a_read_only_handle_never_creates_a_directory_or_key(tmp_path: Path) -> None:
    listing, record = _parts()
    reader = AccessCache(tmp_path / "cache", read_only=True)

    assert not reader.enabled
    assert reader.load(listing) is None
    assert reader.misses == 1
    assert reader.save(listing, record) is False
    reader.prune()
    assert not (tmp_path / "cache").exists()


def test_an_enabled_false_handle_skips_all_reads_and_writes(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache", enabled=False)

    assert not cache.enabled
    assert cache.load(listing) is None
    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.save(listing, record) is False
    assert cache.saves == 0
    cache.prune()
    cache.close()
    cache.close()
    assert not (tmp_path / "cache").exists()


def test_close_is_idempotent_and_fails_closed(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    cache.close()
    cache.close()

    assert not cache.enabled
    assert cache.load(listing) is None
    assert cache.misses == 1
    assert cache.save(listing, record) is False
    cache.prune()
    assert _entry_path(cache, listing).is_file()


# ---------------------------------------------------------------------------
# Entry cap and prune
# ---------------------------------------------------------------------------


def test_prune_evicts_the_least_recently_used_entries_beyond_the_cap(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    assert cache._max_entries == MAX_ACCESS_CACHE_ENTRIES
    listings = [_make_listing("alpha"), _make_listing("beta"), _make_listing("gamma")]
    now = time.time()
    for index, listing in enumerate(listings):
        assert cache.save(listing, _make_record(listing)) is True
        os.utime(_entry_path(cache, listing), (now - 1000 + index, now - 1000 + index))
    assert len(_entry_files(cache)) == 3

    cache._max_entries = 2
    cache.prune()

    assert len(_entry_files(cache)) == 2
    assert not _entry_path(cache, listings[0]).exists()
    assert cache.load(listings[0]) is None
    for listing in listings[1:]:
        assert cache.load(listing) is not None


def test_prune_is_a_no_op_for_read_only_and_disabled_handles(tmp_path: Path) -> None:
    listing, record = _parts()
    writer = AccessCache(tmp_path / "cache")
    assert writer.save(listing, record) is True
    before = sorted(path.name for path in writer.cache_dir.iterdir())

    reader = AccessCache(tmp_path / "cache", read_only=True)
    reader.prune()
    disabled = AccessCache(tmp_path / "cache", enabled=False)
    disabled.prune()

    assert sorted(path.name for path in writer.cache_dir.iterdir()) == before


def test_writes_are_atomic_and_leave_no_temporary_files(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    listings = [_make_listing("alpha"), _make_listing("beta")]
    for listing in listings:
        assert cache.save(listing, _make_record(listing)) is True

    names = os.listdir(cache.cache_dir)
    assert not [name for name in names if name.endswith(".tmp")]
    assert len(_entry_files(cache)) == 2
    for listing in listings:
        assert cache.load(listing) is not None
