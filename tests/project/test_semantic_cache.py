"""Tests for the signed semantic cache store (``project/semantic_cache.py``).

All inputs are synthetic but fully proven: real source files under ``tmp_path``
with real :class:`SourceSnapshot` proofs, synthetic snapshot-key fingerprints,
and synthetic declaration revision inventories. The store is exercised through
direct ``save``/``load``/``prune`` calls only; no project loader is involved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.models import datecode as datecode_model
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import ast_cache as _ast_cache
from sattline_parser.project import fragment_cache as _fragment_cache
from sattline_parser.project import semantic_cache as sc
from sattline_parser.project._atomic import TEMP_FILE_MAX_AGE_SECONDS, TEMP_SUFFIX, PrivateDirectory
from sattline_parser.project.semantic_cache import (
    MAX_SEMANTIC_CACHE_ENTRIES,
    SEMANTIC_CACHE_VERSION,
    UnitSemanticCache,
)
from sattline_parser.project.snapshot_keys import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    DependencyEdgesFingerprint,
    ExportFingerprint,
    ReferencedBoundaryFingerprint,
    SidecarFingerprint,
    UnitAnalysisKey,
    UnitSnapshotKey,
)
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot
from sattline_parser.project.unit_records import UNIT_RECORD_SCHEMA_VERSION, encode_unit_record
from sattline_parser.revisions import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionIdentity,
    DeclarationRevisionInventory,
    RevisionUnitContext,
    UnitKind,
)

_RAW_SOURCE = b"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )\n"
_RAW_SOURCE_B = b"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 2.0 , 2.0 )\n"
_SPAN = SourceSpan(start=10, end=40, line=2, column=4)

_TEST_DIR = Path(__file__).resolve().parent
_SRC = _TEST_DIR.parents[1] / "src"


# ---------------------------------------------------------------------------
# Synthetic proven inputs
# ---------------------------------------------------------------------------


def _write_source(root: Path, name: str = "Main.s", raw: bytes = _RAW_SOURCE) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


def _snapshot(path: Path) -> SourceSnapshot:
    snapshot = source_snapshot(path)
    assert snapshot is not None
    return snapshot


def _unit_snapshot(source_sha256: str) -> UnitSnapshotKey:
    return UnitSnapshotKey(
        unit_key="Main",
        source_sha256=source_sha256,
        sidecar_fingerprint=SidecarFingerprint(sha256="1" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION),
        dependency_edges_fingerprint=DependencyEdgesFingerprint(
            sha256="2" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION
        ),
        export_fingerprint=ExportFingerprint(sha256="3" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION),
        schema_version=SNAPSHOT_KEY_SCHEMA_VERSION,
    )


def _analysis_key(
    source_sha256: str,
    *,
    missing: tuple[str, ...] = (),
    untrusted: tuple[str, ...] = (),
) -> UnitAnalysisKey:
    return UnitAnalysisKey(
        unit_snapshot=_unit_snapshot(source_sha256),
        referenced_boundary=ReferencedBoundaryFingerprint(
            sha256="4" * 64,
            schema_version=SNAPSHOT_KEY_SCHEMA_VERSION,
            missing_definition_keys=missing,
            untrusted_definition_keys=untrusted,
        ),
    )


def _context() -> RevisionUnitContext:
    return RevisionUnitContext(
        owner_key="Main",
        owner_spelling="Main",
        library_key="Lib",
        library_spelling="Lib",
        file_name="Main.s",
        source_key="Lib/Main.s",
        unit_kind=UnitKind.PROGRAM,
    )


def _identity(
    *,
    kind: DeclarationKind = DeclarationKind.RECORD,
    path_key: tuple[str, ...] = ("Widget",),
    path_spelling: tuple[str, ...] = ("Widget",),
    instance_type_key: str | None = None,
    instance_type_spelling: str | None = None,
) -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key="Main",
        library_key="Lib",
        unit_kind=UnitKind.PROGRAM,
        kind=kind,
        path_key=path_key,
        instance_type_key=instance_type_key,
        owner_spelling="Main",
        library_spelling="Lib",
        path_spelling=path_spelling,
        instance_type_spelling=instance_type_spelling,
    )


def _revision(
    *,
    identity: DeclarationRevisionIdentity,
    kind: DeclarationKind = DeclarationKind.RECORD,
    name: str = "Widget",
    display_path: str = "Widget",
    module_path: str = "Widget",
    moduletype_name: str | None = None,
    full_range: SourceSpan | None = _SPAN,
    end_line: int | None = 3,
    end_column: int | None = 10,
    datecode: int | None = 7,
    datecode_presence: DatecodePresence = DatecodePresence.PRESENT,
    range_complete: bool = True,
) -> DeclarationRevision:
    return DeclarationRevision(
        identity=identity,
        kind=kind,
        name=name,
        display_path=display_path,
        module_path=module_path,
        context=_context(),
        moduletype_name=moduletype_name,
        full_range=full_range,
        end_line=end_line,
        end_column=end_column,
        datecode=datecode,
        effective_datecode=datecode_model.effective_datecode(datecode),
        datecode_presence=datecode_presence,
        datecode_conflict=DatecodeConflictState.NONE,
        duplicate=False,
        occurrence_index=0,
        occurrence_count=1,
        range_complete=range_complete,
    )


def _inventory() -> DeclarationRevisionInventory:
    record = _revision(identity=_identity())
    instance = _revision(
        identity=_identity(
            kind=DeclarationKind.MODULE_INSTANCE,
            path_key=("Outer", "InstA"),
            path_spelling=("Outer", "InstA"),
            instance_type_key="TypeA",
            instance_type_spelling="TypeA",
        ),
        kind=DeclarationKind.MODULE_INSTANCE,
        name="InstA",
        display_path="Outer.InstA",
        module_path="Outer/InstA",
        moduletype_name="TypeA",
        datecode=None,
        datecode_presence=DatecodePresence.NOT_APPLICABLE,
    )
    absent = _revision(
        identity=_identity(path_key=("NoDate",), path_spelling=("NoDate",)),
        name="NoDate",
        display_path="NoDate",
        module_path="NoDate",
        full_range=None,
        end_line=None,
        end_column=None,
        datecode=None,
        datecode_presence=DatecodePresence.ABSENT,
        range_complete=False,
    )
    return DeclarationRevisionInventory(context=_context(), revisions=(record, instance, absent))


def _parts(
    root: Path,
    name: str = "Main.s",
    raw: bytes = _RAW_SOURCE,
) -> tuple[UnitAnalysisKey, SourceSnapshot, DeclarationRevisionInventory]:
    source = _snapshot(_write_source(root, name, raw))
    return _analysis_key(source.sha256), source, _inventory()


# ---------------------------------------------------------------------------
# Direct store helpers
# ---------------------------------------------------------------------------


def _entry_name(cache: UnitSemanticCache, key: UnitAnalysisKey) -> str:
    return cache._entry_name(key)


def _entry_path(cache: UnitSemanticCache, key: UnitAnalysisKey) -> Path:
    return cache.cache_dir / _entry_name(cache, key)


def _read_key_bytes(cache: UnitSemanticCache) -> bytes:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        key = sc._read_key(directory)
        assert key is not None
        return key
    finally:
        directory.close()


def _write_raw(cache: UnitSemanticCache, name: str, data: bytes) -> None:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        directory.write_atomic(name, data)
    finally:
        directory.close()


def _craft_entry(
    cache: UnitSemanticCache,
    key: UnitAnalysisKey,
    source: SourceSnapshot,
    inventory: DeclarationRevisionInventory,
    *,
    meta_mutate: Callable[[dict[str, object]], None] | None = None,
    payload_mutate: Callable[[JsonObject], None] | None = None,
    body: bytes | None = None,
) -> None:
    """Write one signed entry with deliberately mutated metadata or payload."""
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(key, source)
    if meta_mutate is not None:
        meta_mutate(meta)
    payload = encode_unit_record(key, source, inventory)
    if payload_mutate is not None:
        payload_mutate(payload)
    encoded_body = sc._encode_body(payload) if body is None else body
    _write_raw(cache, _entry_name(cache, key), sc._encode_entry(meta, encoded_body, key_bytes))


def _entry_files(cache: UnitSemanticCache) -> list[Path]:
    return sorted(cache.cache_dir.glob(f"*{sc._ENTRY_SUFFIX}"))


# ---------------------------------------------------------------------------
# Round trip, canonical payload, and counters
# ---------------------------------------------------------------------------


def test_save_then_load_returns_the_equal_inventory(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    assert not cache.read_only

    assert cache.save(key, source, inventory) is True
    assert cache.saves == 1

    loaded = cache.load(key, source)

    assert loaded == inventory
    assert loaded is not None
    assert [revision.name for revision in loaded.revisions] == ["Widget", "InstA", "NoDate"]
    assert cache.hits == 1
    assert cache.misses == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0


def test_missing_entry_is_a_plain_miss_without_corrupt_or_version_counters(tmp_path: Path) -> None:
    key, source, _inventory_value = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")

    assert cache.load(key, source) is None

    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0


def test_stored_entry_uses_the_identity_prefix_plus_key_digest_name(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    name = _entry_name(cache, key)

    assert name == f"{cache._identity}-{key.digest}{sc._ENTRY_SUFFIX}"
    assert key.digest in name
    assert str(source.path) not in name
    assert _entry_path(cache, key).is_file()


def test_stored_payload_is_canonical_unit_record_json_with_a_signed_header(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    raw = _entry_path(cache, key).read_bytes()

    assert raw.startswith(sc._CACHE_MAGIC)
    assert not raw.startswith(b"\x80")  # never a pickle
    head = sc._split_head(raw)
    assert head is not None
    _header_signature, _payload_signature, header_bytes = head
    header = require_json_object(json.loads(header_bytes), path="header")
    assert header["cache_version"] == SEMANTIC_CACHE_VERSION
    assert header["record_schema_version"] == UNIT_RECORD_SCHEMA_VERSION
    assert header["key_schema_version"] == key.schema_version
    assert header["key_digest"] == key.digest
    assert header["path"] == str(source.path)
    assert header["sha256"] == source.sha256
    payload_offset = (
        len(sc._CACHE_MAGIC)
        + sc._SIGNATURE_SIZE
        + 1
        + sc._SIGNATURE_SIZE
        + 1
        + sc._HEADER_LENGTH_WIDTH
        + len(header_bytes)
    )
    body = raw[payload_offset:]
    payload = encode_unit_record(key, source, inventory)
    expected = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    assert body == expected
    assert body == sc._encode_body(payload)


def test_the_semantic_magic_key_name_and_directory_are_distinct_from_the_siblings() -> None:
    assert SEMANTIC_CACHE_VERSION == 1
    assert sc._CACHE_MAGIC not in (_ast_cache._CACHE_MAGIC, _fragment_cache._CACHE_MAGIC)
    assert sc._HMAC_KEY_NAME not in (_ast_cache._HMAC_KEY_NAME, _fragment_cache._HMAC_KEY_NAME)
    assert sc._KEY_DIR_NAME == "semantic"
    assert sc._IDENTITY_DOMAIN != b"sattline-parser:project-snapshot\x00"


# ---------------------------------------------------------------------------
# Fresh-process restart
# ---------------------------------------------------------------------------

_FRESH_PROCESS_SCRIPT = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])

import test_semantic_cache as t
from sattline_parser.project.semantic_cache import UnitSemanticCache
from sattline_parser.project.source_proof import source_snapshot

source = source_snapshot(Path(sys.argv[4]))
assert source is not None
key = t._analysis_key(source.sha256)
inventory = t._inventory()
cache = UnitSemanticCache(Path(sys.argv[3]))
loaded = cache.load(key, source) if cache.enabled else None
if not cache.enabled:
    print("DISABLED")
elif loaded is None:
    print("MISS")
else:
    print("HIT")
    print("EQUAL" if loaded == inventory else "DIFFERENT")
print(f"hits={cache.hits} misses={cache.misses}")
"""


def _run_fresh_process(cache_dir: Path, source_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _FRESH_PROCESS_SCRIPT,
            str(_TEST_DIR),
            str(_SRC),
            str(cache_dir),
            str(source_path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_fresh_interpreter_loads_the_saved_inventory_equal(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path)
    source = _snapshot(source_path)
    key = _analysis_key(source.sha256)
    inventory = _inventory()
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.enabled
    assert writer.save(key, source, inventory) is True
    writer.close()

    result = _run_fresh_process(tmp_path / "cache", source_path)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "HIT"
    assert lines[1] == "EQUAL"
    assert lines[2] == "hits=1 misses=0"


def test_a_fresh_interpreter_misses_when_nothing_was_saved(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path)
    cache_dir = tmp_path / "cache"
    writer = UnitSemanticCache(cache_dir)
    assert writer.enabled
    writer.close()

    result = _run_fresh_process(cache_dir, source_path)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "MISS"
    assert lines[1] == "hits=0 misses=1"


# ---------------------------------------------------------------------------
# Source proof validation
# ---------------------------------------------------------------------------


def test_changed_source_digest_misses_then_the_new_key_replaces(tmp_path: Path) -> None:
    key_a, source_a, inventory_a = _parts(tmp_path, "Main.s", _RAW_SOURCE)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key_a, source_a, inventory_a) is True

    _write_source(tmp_path, "Main.s", _RAW_SOURCE_B)
    source_b = _snapshot(tmp_path / "Main.s")
    key_b = _analysis_key(source_b.sha256)
    assert key_b.digest != key_a.digest

    assert cache.load(key_b, source_b) is None
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0

    inventory_b = _inventory()
    assert cache.save(key_b, source_b, inventory_b) is True
    assert cache.load(key_b, source_b) == inventory_b
    assert cache.load(key_a, source_a) == inventory_a

    replacement = DeclarationRevisionInventory(context=_context(), revisions=inventory_b.revisions[:1])
    assert cache.save(key_b, source_b, replacement) is True
    assert cache.load(key_b, source_b) == replacement
    assert cache.saves == 3


def test_a_source_proof_that_does_not_match_the_key_is_a_miss_and_never_saves(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path, "Main.s", _RAW_SOURCE)
    other_source = _snapshot(_write_source(tmp_path, "Other.s", _RAW_SOURCE_B))
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    assert cache.load(key, other_source) is None
    assert cache.misses == 1
    assert cache.hits == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.save(key, other_source, inventory) is False
    assert cache.saves == 1


def test_same_content_at_a_different_path_is_a_miss_for_this_inventory_family(tmp_path: Path) -> None:
    path_a = _write_source(tmp_path, "A.s", _RAW_SOURCE)
    path_b = _write_source(tmp_path, "B.s", _RAW_SOURCE)
    source_a = _snapshot(path_a)
    source_b = _snapshot(path_b)
    assert source_a.sha256 == source_b.sha256
    assert source_a.path != source_b.path
    key = _analysis_key(source_a.sha256)
    inventory = _inventory()
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source_a, inventory) is True

    assert cache.load(key, source_b) is None

    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.load(key, source_a) == inventory
    assert cache.hits == 1


# ---------------------------------------------------------------------------
# Unusable keys
# ---------------------------------------------------------------------------


def test_unusable_boundaries_never_hit_or_save(tmp_path: Path) -> None:
    source = _snapshot(_write_source(tmp_path))
    inventory = _inventory()
    cache = UnitSemanticCache(tmp_path / "cache")
    missing_key = _analysis_key(source.sha256, missing=("def:missing",))
    untrusted_key = _analysis_key(source.sha256, untrusted=("def:untrusted",))
    assert not missing_key.usable
    assert not untrusted_key.usable

    assert cache.save(missing_key, source, inventory) is False
    assert cache.save(untrusted_key, source, inventory) is False
    assert cache.saves == 0
    assert cache.load(missing_key, source) is None
    assert cache.load(untrusted_key, source) is None
    assert cache.hits == 0
    assert cache.misses == 2
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert _entry_files(cache) == []


# ---------------------------------------------------------------------------
# Invalid inventories (rejected by the shared encode/decode invariant path)
# ---------------------------------------------------------------------------


def test_a_degenerate_full_range_inventory_never_saves_and_never_counts_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled

    degenerate = _revision(identity=_identity(), full_range=SourceSpan(start=10, end=10, line=2, column=4))
    bad_inventory = DeclarationRevisionInventory(context=inventory.context, revisions=(degenerate,))

    assert cache.save(key, source, bad_inventory) is False
    assert cache.saves == 0
    assert _entry_files(cache) == []
    assert not _entry_path(cache, key).exists()

    assert cache.load(key, source) is None
    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0

    # The rejection is about the inventory, not the key or the source proof.
    assert cache.save(key, source, inventory) is True
    assert cache.saves == 1
    assert cache.load(key, source) == inventory


def test_inventories_violating_record_invariants_never_save_or_count_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled

    valid = inventory.revisions[0]
    wrong_effective_datecode = replace(valid, effective_datecode=8)
    index_outside_count = replace(valid, occurrence_index=1)
    incomplete_with_end_positions = replace(valid, range_complete=False)
    for revision in (wrong_effective_datecode, index_outside_count, incomplete_with_end_positions):
        bad_inventory = DeclarationRevisionInventory(context=inventory.context, revisions=(revision,))
        assert cache.save(key, source, bad_inventory) is False

    assert cache.saves == 0
    assert _entry_files(cache) == []
    assert not _entry_path(cache, key).exists()

    assert cache.load(key, source) is None
    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0


# ---------------------------------------------------------------------------
# Corrupt and tampered entries
# ---------------------------------------------------------------------------


def test_a_garbage_entry_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    _write_raw(cache, _entry_name(cache, key), b"\x00not a semantic cache entry")

    assert cache.load(key, source) is None

    assert cache.misses == 1
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_tampered_header_signature_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    path = _entry_path(cache, key)
    raw = bytearray(path.read_bytes())
    raw[len(sc._CACHE_MAGIC) + 2] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_tampered_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    path = _entry_path(cache, key)
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_truncated_entry_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    path = _entry_path(cache, key)
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) * 3 // 5])

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_resigned_malformed_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    _craft_entry(cache, key, source, inventory, body=b"{not json")

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_resigned_shape_error_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _drop_inventory(payload: JsonObject) -> None:
        del payload["inventory"]

    _craft_entry(cache, key, source, inventory, payload_mutate=_drop_inventory)

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_header_key_digest_mismatch_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _wrong_digest(meta: dict[str, object]) -> None:
        meta["key_digest"] = "0" * 64

    _craft_entry(cache, key, source, inventory, meta_mutate=_wrong_digest)

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_payload_key_digest_mismatch_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _wrong_digest(payload: JsonObject) -> None:
        payload["key_digest"] = "f" * 64

    _craft_entry(cache, key, source, inventory, payload_mutate=_wrong_digest)

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_foreign_identity_header_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _foreign(meta: dict[str, object]) -> None:
        meta["parser_version"] = "0.0.0"

    _craft_entry(cache, key, source, inventory, meta_mutate=_foreign)

    assert cache.load(key, source) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


# ---------------------------------------------------------------------------
# Version mismatches
# ---------------------------------------------------------------------------


def test_a_cache_version_mismatch_counts_separately_from_corruption(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["cache_version"] = SEMANTIC_CACHE_VERSION + 1

    _craft_entry(cache, key, source, inventory, meta_mutate=_bump)

    assert cache.load(key, source) is None

    assert cache.misses == 1
    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_header_record_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["record_schema_version"] = UNIT_RECORD_SCHEMA_VERSION + 1

    _craft_entry(cache, key, source, inventory, meta_mutate=_bump)

    assert cache.load(key, source) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_payload_record_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _bump(payload: JsonObject) -> None:
        payload["schema_version"] = UNIT_RECORD_SCHEMA_VERSION + 1

    _craft_entry(cache, key, source, inventory, payload_mutate=_bump)

    assert cache.load(key, source) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_key_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["key_schema_version"] = key.schema_version + 1

    _craft_entry(cache, key, source, inventory, meta_mutate=_bump)

    assert cache.load(key, source) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


# ---------------------------------------------------------------------------
# Read-only, disabled, and closed handles
# ---------------------------------------------------------------------------


def test_a_read_only_handle_reads_without_mutating_and_never_writes(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.save(key, source, inventory) is True
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}

    reader = UnitSemanticCache(tmp_path / "cache", read_only=True)

    assert reader.enabled
    assert reader.read_only
    assert reader.load(key, source) == inventory
    assert reader.hits == 1
    assert reader.save(key, source, inventory) is False
    assert reader.saves == 0
    reader.prune()
    reader.close()
    reader.close()
    after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}
    assert after == before


def test_a_read_only_handle_never_creates_a_directory_or_key(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    reader = UnitSemanticCache(tmp_path / "cache", read_only=True)

    assert not reader.enabled
    assert reader.load(key, source) is None
    assert reader.misses == 1
    assert reader.save(key, source, inventory) is False
    reader.prune()
    assert not (tmp_path / "cache").exists()


def test_an_enabled_false_handle_skips_all_reads_and_writes(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache", enabled=False)

    assert not cache.enabled
    assert cache.load(key, source) is None
    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.save(key, source, inventory) is False
    assert cache.saves == 0
    cache.prune()
    cache.close()
    cache.close()
    assert not (tmp_path / "cache").exists()


def test_close_is_idempotent_and_disables_the_handle(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True

    cache.close()
    cache.close()

    assert not cache.enabled
    assert cache.load(key, source) is None
    assert cache.misses == 1
    assert cache.save(key, source, inventory) is False
    cache.prune()
    assert _entry_path(cache, key).is_file()


# ---------------------------------------------------------------------------
# Privacy refusal and cache failures
# ---------------------------------------------------------------------------


def test_a_privacy_refusal_disables_the_handle_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sattline_parser.source_io._IS_WINDOWS", False)
    monkeypatch.setattr("sattline_parser.source_io._getuid", lambda: -1)
    key, source, inventory = _parts(tmp_path)

    cache = UnitSemanticCache(tmp_path / "cache")

    assert not cache.enabled
    assert cache.load(key, source) is None
    assert cache.misses == 1
    assert cache.save(key, source, inventory) is False
    cache.prune()
    assert not (tmp_path / "cache").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits drive the refusal")
def test_a_loose_cache_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    root.chmod(0o755)
    key, source, inventory = _parts(tmp_path)

    cache = UnitSemanticCache(root)

    assert not cache.enabled
    assert cache.load(key, source) is None
    assert cache.save(key, source, inventory) is False
    assert not (root / "semantic").exists()


def test_a_write_failure_returns_false_and_never_exposes_a_partial_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")

    def _boom(self: PrivateDirectory, name: str, data: bytes) -> None:
        del self, name, data
        raise OSError("boom")

    monkeypatch.setattr(PrivateDirectory, "write_atomic", _boom)

    assert cache.save(key, source, inventory) is False
    assert cache.saves == 0
    assert cache.load(key, source) is None
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert _entry_files(cache) == []
    assert not [name for name in os.listdir(cache.cache_dir) if name.endswith(TEMP_SUFFIX)]


# ---------------------------------------------------------------------------
# Atomic writes and entry bounds
# ---------------------------------------------------------------------------


def test_writes_are_atomic_and_leave_no_temporary_files(tmp_path: Path) -> None:
    cache = UnitSemanticCache(tmp_path / "cache")
    parts = [_parts(tmp_path, f"Unit{index}.s", bytes([index]) + _RAW_SOURCE) for index in range(4)]
    for key, source, inventory in parts:
        assert cache.save(key, source, inventory) is True

    names = os.listdir(cache.cache_dir)
    assert not [name for name in names if name.endswith(TEMP_SUFFIX)]
    assert len(_entry_files(cache)) == 4
    for key, source, inventory in parts:
        raw = _entry_path(cache, key).read_bytes()
        assert sc._split_head(raw) is not None
        assert cache.load(key, source) == inventory


def test_the_entry_cap_evicts_the_least_recently_used_entries(tmp_path: Path) -> None:
    cache = UnitSemanticCache(tmp_path / "cache")
    cache._max_entries = 2
    parts = [_parts(tmp_path, f"Unit{index}.s", bytes([index]) + _RAW_SOURCE) for index in range(3)]
    now = time.time()
    for index, (key, source, inventory) in enumerate(parts):
        assert cache.save(key, source, inventory) is True
        os.utime(_entry_path(cache, key), (now - 1000 + index, now - 1000 + index))

    assert len(_entry_files(cache)) == 2
    assert cache.load(parts[0][0], parts[0][1]) is None
    assert cache.load(parts[1][0], parts[1][1]) == parts[1][2]
    assert cache.load(parts[2][0], parts[2][1]) == parts[2][2]


def test_prune_enforces_the_entry_cap(tmp_path: Path) -> None:
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache._max_entries == MAX_SEMANTIC_CACHE_ENTRIES
    parts = [_parts(tmp_path, f"Unit{index}.s", bytes([index]) + _RAW_SOURCE) for index in range(3)]
    for key, source, inventory in parts:
        assert cache.save(key, source, inventory) is True
    assert len(_entry_files(cache)) == 3

    cache._max_entries = 1
    cache.prune()

    assert len(_entry_files(cache)) == 1


# ---------------------------------------------------------------------------
# Pruning
# ---------------------------------------------------------------------------


def test_prune_removes_only_abandoned_foreign_identity_entries(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    foreign_old = cache.cache_dir / f"{'0' * 64}-foreign{sc._ENTRY_SUFFIX}"
    foreign_fresh = cache.cache_dir / f"{'1' * 64}-foreign{sc._ENTRY_SUFFIX}"
    foreign_old.write_bytes(b"foreign")
    foreign_fresh.write_bytes(b"foreign")
    old = time.time() - 2 * sc._FOREIGN_IDENTITY_MAX_AGE_SECONDS
    os.utime(foreign_old, (old, old))

    cache.prune()

    assert not foreign_old.exists()
    assert foreign_fresh.exists()
    assert _entry_path(cache, key).is_file()
    assert cache.load(key, source) == inventory


def test_prune_removes_abandoned_temporary_files_only(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    temp_old = cache.cache_dir / f"stale{sc._ENTRY_SUFFIX}.1234.deadbeef{TEMP_SUFFIX}"
    temp_fresh = cache.cache_dir / f"inflight{sc._ENTRY_SUFFIX}.1234.cafebabe{TEMP_SUFFIX}"
    temp_old.write_bytes(b"partial")
    temp_fresh.write_bytes(b"partial")
    old = time.time() - 2 * TEMP_FILE_MAX_AGE_SECONDS
    os.utime(temp_old, (old, old))

    cache.prune()

    assert not temp_old.exists()
    assert temp_fresh.exists()
    assert _entry_path(cache, key).is_file()


def test_prune_removes_entries_whose_source_path_vanished(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    entry = _entry_path(cache, key)
    assert entry.is_file()

    source.path.unlink()
    cache.prune()

    assert not entry.exists()
    assert cache.load(key, source) is None


def test_prune_is_a_no_op_for_read_only_and_disabled_handles(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.save(key, source, inventory) is True
    foreign = writer.cache_dir / f"{'0' * 64}-foreign{sc._ENTRY_SUFFIX}"
    foreign.write_bytes(b"foreign")
    old = time.time() - 2 * sc._FOREIGN_IDENTITY_MAX_AGE_SECONDS
    os.utime(foreign, (old, old))
    before = sorted(path.name for path in writer.cache_dir.iterdir())

    reader = UnitSemanticCache(tmp_path / "cache", read_only=True)
    reader.prune()
    disabled = UnitSemanticCache(tmp_path / "cache", enabled=False)
    disabled.prune()

    assert sorted(path.name for path in writer.cache_dir.iterdir()) == before
    assert foreign.exists()


def test_prune_after_close_is_a_no_op(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    cache.close()

    cache.prune()

    assert _entry_path(cache, key).is_file()


# ---------------------------------------------------------------------------
# Key material handling
# ---------------------------------------------------------------------------


def test_a_wrong_length_hmac_key_disables_reads_without_replacing_it(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, inventory) is True
    key_path = cache.cache_dir / sc._HMAC_KEY_NAME
    key_path.write_bytes(b"k" * 16)

    fresh = UnitSemanticCache(tmp_path / "cache")

    assert fresh.enabled
    assert fresh.load(key, source) is None
    assert fresh.misses == 1
    assert fresh.corrupt_records == 0
    assert fresh.save(key, source, inventory) is False
    assert key_path.read_bytes() == b"k" * 16


def test_the_hmac_key_is_shared_across_handles_in_one_directory(tmp_path: Path) -> None:
    key, source, inventory = _parts(tmp_path)
    first = UnitSemanticCache(tmp_path / "cache")
    assert first.save(key, source, inventory) is True
    key_bytes = _read_key_bytes(first)
    first.close()

    second = UnitSemanticCache(tmp_path / "cache")

    assert _read_key_bytes(second) == key_bytes
    assert second.load(key, source) == inventory
