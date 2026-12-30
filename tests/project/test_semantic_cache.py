"""Tests for the proof-based semantic cache (``project/semantic_cache.py``).

All inputs are synthetic but fully proven: real source files under ``tmp_path``
with real :class:`SourceSnapshot` proofs, synthetic load proof keys, revision
contexts, input-proof mappings, and declaration revision inventories that
satisfy the version 3 record invariants. The store is exercised through direct
``save``/``load``/``prune`` calls only; no project loader is involved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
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
    UNIT_LOAD_PROOF_SCHEMA_VERSION,
    CompanionProof,
    DependencyEdgesFingerprint,
    LoadProofMode,
    RegistryCompositionProof,
    RevisionContextProof,
    SidecarFingerprint,
    UnitInputProof,
    UnitInputProofEntry,
    UnitLoadProofKey,
    compute_revision_context_proof,
    compute_unit_input_proof,
)
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot
from sattline_parser.project.unit_records import UNIT_RECORD_SCHEMA_VERSION, UnitRecord, encode_unit_record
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
_ADVISORY_DIGEST = "a" * 64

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


def _load_key(
    source_sha256: str,
    *,
    unit_key: str = "Main",
    owner_key: str = "Main",
    library_key: str | None = "Lib",
    unit_kind: UnitKind = UnitKind.PROGRAM,
) -> UnitLoadProofKey:
    return UnitLoadProofKey(
        unit_key=unit_key,
        source_sha256=source_sha256,
        sidecar_fingerprint=SidecarFingerprint(sha256="1" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION),
        dependency_edges_fingerprint=DependencyEdgesFingerprint(
            sha256="2" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION
        ),
        graphics=CompanionProof(present=False),
        distribution=CompanionProof(present=False),
        mode=LoadProofMode.DRAFT,
        revision_context=RevisionContextProof(owner_key=owner_key, library_key=library_key, unit_kind=unit_kind),
        registry=RegistryCompositionProof(view_key="main"),
    )


def _context(
    *,
    owner_key: str = "Main",
    owner_spelling: str = "Main",
    library_key: str | None = "Lib",
    library_spelling: str | None = "Lib",
    file_name: str | None = "Main.s",
    source_key: str = "Lib/Main.s",
    unit_kind: UnitKind = UnitKind.PROGRAM,
) -> RevisionUnitContext:
    return RevisionUnitContext(
        owner_key=owner_key,
        owner_spelling=owner_spelling,
        library_key=library_key,
        library_spelling=library_spelling,
        file_name=file_name,
        source_key=source_key,
        unit_kind=unit_kind,
    )


def _input_proof(*keys: UnitLoadProofKey) -> UnitInputProof:
    return compute_unit_input_proof(keys)


def _identity(
    context: RevisionUnitContext,
    *,
    kind: DeclarationKind = DeclarationKind.RECORD,
    path_key: tuple[str, ...] = ("Widget",),
    qualified_path_key: tuple[tuple[str, int], ...] | None = None,
    path_spelling: tuple[str, ...] = ("Widget",),
    instance_type_key: str | None = None,
    instance_type_spelling: str | None = None,
) -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key=context.owner_key,
        library_key=context.library_key,
        unit_kind=context.unit_kind,
        kind=kind,
        path_key=path_key,
        qualified_path_key=(
            tuple((segment, 0) for segment in path_key) if qualified_path_key is None else qualified_path_key
        ),
        instance_type_key=instance_type_key,
        owner_spelling=context.owner_spelling,
        library_spelling=context.library_spelling,
        path_spelling=path_spelling,
        instance_type_spelling=instance_type_spelling,
    )


def _revision(
    context: RevisionUnitContext,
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
        context=context,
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


def _inventory(context: RevisionUnitContext) -> DeclarationRevisionInventory:
    record = _revision(context, identity=_identity(context))
    instance = _revision(
        context,
        identity=_identity(
            context,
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
        context,
        identity=_identity(context, path_key=("NoDate",), path_spelling=("NoDate",)),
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
    return DeclarationRevisionInventory(context=context, revisions=(record, instance, absent))


def _parts(
    root: Path,
    name: str = "Main.s",
    raw: bytes = _RAW_SOURCE,
) -> tuple[
    UnitLoadProofKey,
    SourceSnapshot,
    RevisionUnitContext,
    UnitInputProof,
    DeclarationRevisionInventory,
]:
    source = _snapshot(_write_source(root, name, raw))
    key = _load_key(source.sha256)
    context = _context()
    return key, source, context, _input_proof(key), _inventory(context)


# ---------------------------------------------------------------------------
# Direct store helpers
# ---------------------------------------------------------------------------


def _entry_name(cache: UnitSemanticCache, key: UnitLoadProofKey) -> str:
    return cache._entry_name(key)


def _entry_path(cache: UnitSemanticCache, key: UnitLoadProofKey) -> Path:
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
    key: UnitLoadProofKey,
    source: SourceSnapshot,
    context: RevisionUnitContext,
    input_proof: UnitInputProof,
    inventory: DeclarationRevisionInventory,
    *,
    meta_mutate: Callable[[dict[str, object]], None] | None = None,
    payload_mutate: Callable[[JsonObject], None] | None = None,
    body: bytes | None = None,
) -> None:
    """Write one signed entry with deliberately mutated metadata or payload."""
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(key, source, input_proof)
    if meta_mutate is not None:
        meta_mutate(meta)
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    if payload_mutate is not None:
        payload_mutate(payload)
    encoded_body = sc._encode_body(payload) if body is None else body
    _write_raw(cache, _entry_name(cache, key), sc._encode_entry(meta, encoded_body, key_bytes))


def _entry_files(cache: UnitSemanticCache) -> list[Path]:
    return sorted(cache.cache_dir.glob(f"*{sc._ENTRY_SUFFIX}"))


# ---------------------------------------------------------------------------
# Round trip, canonical payload, and counters
# ---------------------------------------------------------------------------


def test_save_then_load_returns_the_full_equal_record(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    assert not cache.read_only

    assert cache.save(key, source, context, input_proof, _ADVISORY_DIGEST, inventory) is True
    assert cache.saves == 1

    record = cache.load(key, source, context, input_proof)

    assert record is not None
    assert record.proof_key_digest == key.digest
    assert record.analysis_key_digest == _ADVISORY_DIGEST
    assert record.source == source
    assert record.context == context
    assert record.input_proof == input_proof
    assert record.inventory == inventory
    assert [revision.name for revision in record.inventory.revisions] == ["Widget", "InstA", "NoDate"]
    assert cache.hits == 1
    assert cache.misses == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_missing_entry_is_a_plain_miss_without_other_counters(tmp_path: Path) -> None:
    key, source, context, input_proof, _inventory_value = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")

    assert cache.load(key, source, context, input_proof) is None

    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_stored_entry_uses_the_identity_prefix_plus_proof_digest_name(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    name = _entry_name(cache, key)

    assert name == f"{cache._identity}-{key.digest}{sc._ENTRY_SUFFIX}"
    assert key.digest in name
    assert str(source.path) not in name
    assert _entry_path(cache, key).is_file()


def test_stored_payload_is_canonical_record_json_with_a_signed_v2_header(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, _ADVISORY_DIGEST, inventory) is True

    raw = _entry_path(cache, key).read_bytes()

    assert raw.startswith(sc._CACHE_MAGIC)
    assert not raw.startswith(b"\x80")  # never a pickle
    head = sc._split_head(raw)
    assert head is not None
    _header_signature, _payload_signature, header_bytes = head
    header = require_json_object(json.loads(header_bytes), path="header")
    assert header["cache_version"] == SEMANTIC_CACHE_VERSION
    assert header["record_schema_version"] == UNIT_RECORD_SCHEMA_VERSION
    assert header["load_proof_schema_version"] == key.schema_version
    assert header["proof_key_digest"] == key.digest
    assert header["input_proof_digest"] == input_proof.digest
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
    payload = encode_unit_record(key, source, context, input_proof, _ADVISORY_DIGEST, inventory)
    expected = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    assert body == expected
    assert body == sc._encode_body(payload)


def test_the_v2_magic_identity_and_directory_are_distinct() -> None:
    assert SEMANTIC_CACHE_VERSION == 2
    assert UNIT_RECORD_SCHEMA_VERSION == 3
    assert UNIT_LOAD_PROOF_SCHEMA_VERSION == 1
    assert sc._CACHE_MAGIC == b"SATTLINE-PARSER-SEMANTIC-V2\n"
    assert sc._CACHE_MAGIC not in (
        _ast_cache._CACHE_MAGIC,
        _fragment_cache._CACHE_MAGIC,
        b"SATTLINE-PARSER-SEMANTIC-V1\n",
    )
    assert sc._HMAC_KEY_NAME not in (_ast_cache._HMAC_KEY_NAME, _fragment_cache._HMAC_KEY_NAME)
    assert sc._KEY_DIR_NAME == "semantic"
    identity_text = sc._identity_text_for("f" * 64)
    assert "2\n" in identity_text
    assert str(UNIT_LOAD_PROOF_SCHEMA_VERSION) in identity_text


def test_the_advisory_analysis_key_digest_is_recorded_but_never_a_gate(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")

    assert cache.save(key, source, context, input_proof, None, inventory) is True
    record = cache.load(key, source, context, input_proof)
    assert record is not None
    assert record.analysis_key_digest is None

    assert cache.save(key, source, context, input_proof, _ADVISORY_DIGEST, inventory) is True
    record = cache.load(key, source, context, input_proof)
    assert record is not None
    assert record.analysis_key_digest == _ADVISORY_DIGEST
    assert cache.hits == 2
    assert cache.misses == 0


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
key = t._load_key(source.sha256)
context = t._context()
input_proof = t._input_proof(key)
inventory = t._inventory(context)
cache = UnitSemanticCache(Path(sys.argv[3]))
loaded = cache.load(key, source, context, input_proof) if cache.enabled else None
if not cache.enabled:
    print("DISABLED")
elif loaded is None:
    print("MISS")
else:
    print("HIT")
    same = (
        loaded.proof_key_digest == key.digest
        and loaded.analysis_key_digest == t._ADVISORY_DIGEST
        and loaded.context == context
        and loaded.input_proof == input_proof
        and loaded.inventory == inventory
        and loaded.source.path == source.path
        and loaded.source.sha256 == source.sha256
    )
    print("EQUAL" if same else "DIFFERENT")
print(f"hits={cache.hits} misses={cache.misses} stale={cache.stale_candidates}")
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


def test_a_fresh_interpreter_loads_the_saved_record_equal(tmp_path: Path) -> None:
    source_path = _write_source(tmp_path)
    source = _snapshot(source_path)
    key = _load_key(source.sha256)
    context = _context()
    input_proof = _input_proof(key)
    inventory = _inventory(context)
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.enabled
    assert writer.save(key, source, context, input_proof, _ADVISORY_DIGEST, inventory) is True
    writer.close()

    result = _run_fresh_process(tmp_path / "cache", source_path)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "HIT"
    assert lines[1] == "EQUAL"
    assert lines[2] == "hits=1 misses=0 stale=0"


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
    assert lines[1] == "hits=0 misses=1 stale=0"


# ---------------------------------------------------------------------------
# Proof verification and staleness
# ---------------------------------------------------------------------------


def test_changed_proof_digest_misses_then_the_new_key_replaces(tmp_path: Path) -> None:
    key_a, source_a, context, input_proof_a, inventory_a = _parts(tmp_path, "Main.s", _RAW_SOURCE)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key_a, source_a, context, input_proof_a, None, inventory_a) is True

    _write_source(tmp_path, "Main.s", _RAW_SOURCE_B)
    source_b = _snapshot(tmp_path / "Main.s")
    key_b = _load_key(source_b.sha256)
    input_proof_b = _input_proof(key_b)
    assert key_b.digest != key_a.digest

    assert cache.load(key_b, source_b, context, input_proof_b) is None
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0

    inventory_b = _inventory(context)
    assert cache.save(key_b, source_b, context, input_proof_b, None, inventory_b) is True
    record_b = cache.load(key_b, source_b, context, input_proof_b)
    assert record_b is not None
    assert record_b.inventory == inventory_b
    record_a = cache.load(key_a, source_a, context, input_proof_a)
    assert record_a is not None
    assert record_a.inventory == inventory_a

    replacement = DeclarationRevisionInventory(context=context, revisions=inventory_b.revisions[:1])
    assert cache.save(key_b, source_b, context, input_proof_b, None, replacement) is True
    record = cache.load(key_b, source_b, context, input_proof_b)
    assert record is not None
    assert record.inventory == replacement
    assert cache.saves == 3


def test_a_source_proof_that_does_not_match_the_proof_key_is_an_ordinary_miss(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path, "Main.s", _RAW_SOURCE)
    other_source = _snapshot(_write_source(tmp_path, "Other.s", _RAW_SOURCE_B))
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    assert cache.load(key, other_source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.save(key, other_source, context, input_proof, None, inventory) is False
    assert cache.saves == 1


def test_a_context_whose_folded_identity_differs_from_the_proof_key_is_an_ordinary_miss(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    other_context = _context(owner_key="Other", owner_spelling="Other")

    assert compute_revision_context_proof(other_context) != key.revision_context
    assert cache.load(key, source, other_context, input_proof) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.save(key, source, other_context, input_proof, None, inventory) is False
    assert cache.saves == 1


def test_an_input_proof_missing_the_own_unit_entry_is_an_ordinary_miss(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    other_key = _load_key("b" * 64, unit_key="Lib", owner_key="Lib", library_key=None)
    foreign_input_proof = _input_proof(other_key)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    assert foreign_input_proof.proof_for(key.unit_key) is None
    assert cache.load(key, source, context, foreign_input_proof) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.save(key, source, context, foreign_input_proof, None, inventory) is False
    assert cache.saves == 1


def test_an_input_proof_with_a_wrong_own_digest_is_an_ordinary_miss(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    changed_key = _load_key("c" * 64)
    assert changed_key.unit_key == key.unit_key
    assert changed_key.digest != key.digest
    wrong_own = _input_proof(changed_key)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    assert cache.load(key, source, context, wrong_own) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.save(key, source, context, wrong_own, None, inventory) is False
    assert cache.saves == 1


def test_an_input_proof_with_a_mismatched_schema_version_is_an_ordinary_miss(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    wrong_schema = UnitInputProof(
        entries=(UnitInputProofEntry(unit_key=key.unit_key, proof_digest=key.digest),),
        schema_version=key.schema_version + 1,
    )
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    assert cache.load(key, source, context, wrong_schema) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.version_mismatches == 0
    assert cache.save(key, source, context, wrong_schema, None, inventory) is False
    assert cache.saves == 1


def test_a_stale_input_proof_counts_as_a_stale_candidate(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    other_key = _load_key("b" * 64, unit_key="Lib", owner_key="Lib", library_key=None)
    stale_input_proof = _input_proof(key, other_key)
    assert stale_input_proof.proof_for(key.unit_key) == key.digest
    assert stale_input_proof.digest != input_proof.digest
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    assert cache.load(key, source, context, stale_input_proof) is None

    assert cache.misses == 1
    assert cache.stale_candidates == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.hits == 0
    # The original input proof still hits.
    assert cache.load(key, source, context, input_proof) is not None
    assert cache.hits == 1


def test_an_exact_display_context_mismatch_counts_as_a_stale_candidate(tmp_path: Path) -> None:
    source = _snapshot(_write_source(tmp_path))
    key = _load_key(source.sha256)
    context_a = _context(owner_spelling="Main")
    input_proof = _input_proof(key)
    inventory = _inventory(context_a)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context_a, input_proof, None, inventory) is True

    context_b = _context(owner_spelling="MAIN")
    assert context_b != context_a
    assert compute_revision_context_proof(context_b) == key.revision_context

    assert cache.load(key, source, context_b, input_proof) is None

    assert cache.misses == 1
    assert cache.stale_candidates == 1
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.load(key, source, context_a, input_proof) is not None
    assert cache.hits == 1


def test_same_content_at_a_different_path_is_an_ordinary_miss(tmp_path: Path) -> None:
    path_a = _write_source(tmp_path, "A.s", _RAW_SOURCE)
    path_b = _write_source(tmp_path, "B.s", _RAW_SOURCE)
    source_a = _snapshot(path_a)
    source_b = _snapshot(path_b)
    assert source_a.sha256 == source_b.sha256
    assert source_a.path != source_b.path
    key = _load_key(source_a.sha256)
    context = _context()
    input_proof = _input_proof(key)
    inventory = _inventory(context)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source_a, context, input_proof, None, inventory) is True

    assert cache.load(key, source_b, context, input_proof) is None

    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.corrupt_records == 0
    assert cache.version_mismatches == 0
    assert cache.load(key, source_a, context, input_proof) is not None
    assert cache.hits == 1


# ---------------------------------------------------------------------------
# Corrupt and tampered entries
# ---------------------------------------------------------------------------


def test_a_garbage_entry_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    _write_raw(cache, _entry_name(cache, key), b"\x00not a semantic cache entry")

    assert cache.load(key, source, context, input_proof) is None

    assert cache.misses == 1
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_a_tampered_header_signature_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    path = _entry_path(cache, key)
    raw = bytearray(path.read_bytes())
    raw[len(sc._CACHE_MAGIC) + 2] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_tampered_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    path = _entry_path(cache, key)
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_truncated_entry_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    path = _entry_path(cache, key)
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) * 3 // 5])

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_resigned_malformed_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    _craft_entry(cache, key, source, context, input_proof, inventory, body=b"{not json")

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_resigned_shape_error_payload_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _drop_inventory(payload: JsonObject) -> None:
        del payload["inventory"]

    _craft_entry(cache, key, source, context, input_proof, inventory, payload_mutate=_drop_inventory)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_header_proof_digest_mismatch_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _wrong_digest(meta: dict[str, object]) -> None:
        meta["proof_key_digest"] = "0" * 64

    _craft_entry(cache, key, source, context, input_proof, inventory, meta_mutate=_wrong_digest)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_payload_proof_digest_mismatch_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _wrong_digest(payload: JsonObject) -> None:
        payload["proof_key_digest"] = "f" * 64

    _craft_entry(cache, key, source, context, input_proof, inventory, payload_mutate=_wrong_digest)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_foreign_identity_header_counts_as_corrupt(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _foreign(meta: dict[str, object]) -> None:
        meta["parser_version"] = "0.0.0"

    _craft_entry(cache, key, source, context, input_proof, inventory, meta_mutate=_foreign)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


# ---------------------------------------------------------------------------
# Version mismatches
# ---------------------------------------------------------------------------


def test_a_cache_version_mismatch_counts_separately_from_corruption(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["cache_version"] = SEMANTIC_CACHE_VERSION + 1

    _craft_entry(cache, key, source, context, input_proof, inventory, meta_mutate=_bump)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.misses == 1
    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0
    assert cache.stale_candidates == 0


def test_a_header_record_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["record_schema_version"] = UNIT_RECORD_SCHEMA_VERSION + 1

    _craft_entry(cache, key, source, context, input_proof, inventory, meta_mutate=_bump)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_header_load_proof_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _bump(meta: dict[str, object]) -> None:
        meta["load_proof_schema_version"] = key.schema_version + 1

    _craft_entry(cache, key, source, context, input_proof, inventory, meta_mutate=_bump)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_payload_record_schema_version_mismatch_counts_as_a_version_mismatch(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    def _bump(payload: JsonObject) -> None:
        payload["schema_version"] = UNIT_RECORD_SCHEMA_VERSION + 1

    _craft_entry(cache, key, source, context, input_proof, inventory, payload_mutate=_bump)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.version_mismatches == 1
    assert cache.corrupt_records == 0


def test_a_v1_magic_entry_is_never_decoded(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    path = _entry_path(cache, key)
    raw = path.read_bytes()
    assert raw.startswith(b"SATTLINE-PARSER-SEMANTIC-V2\n")
    v1_shaped = raw.replace(b"SATTLINE-PARSER-SEMANTIC-V2\n", b"SATTLINE-PARSER-SEMANTIC-V1\n", 1)
    path.write_bytes(v1_shaped)

    assert cache.load(key, source, context, input_proof) is None

    assert cache.corrupt_records == 1
    assert cache.hits == 0


# ---------------------------------------------------------------------------
# Read-only, disabled, and closed handles
# ---------------------------------------------------------------------------


def test_a_read_only_handle_reads_without_mutating_and_never_writes(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.save(key, source, context, input_proof, None, inventory) is True
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}

    reader = UnitSemanticCache(tmp_path / "cache", read_only=True)

    assert reader.enabled
    assert reader.read_only
    record = reader.load(key, source, context, input_proof)
    assert record is not None
    assert record.inventory == inventory
    assert reader.hits == 1
    assert reader.save(key, source, context, input_proof, None, inventory) is False
    assert reader.saves == 0
    reader.prune()
    reader.close()
    reader.close()
    after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}
    assert after == before


def test_a_read_only_handle_never_creates_a_directory_or_key(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    reader = UnitSemanticCache(tmp_path / "cache", read_only=True)

    assert not reader.enabled
    assert reader.load(key, source, context, input_proof) is None
    assert reader.misses == 1
    assert reader.save(key, source, context, input_proof, None, inventory) is False
    reader.prune()
    assert not (tmp_path / "cache").exists()


def test_an_enabled_false_handle_skips_all_reads_and_writes(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache", enabled=False)

    assert not cache.enabled
    assert cache.load(key, source, context, input_proof) is None
    assert cache.hits == 0
    assert cache.misses == 1
    assert cache.save(key, source, context, input_proof, None, inventory) is False
    assert cache.saves == 0
    cache.prune()
    cache.close()
    cache.close()
    assert not (tmp_path / "cache").exists()


def test_close_is_idempotent_and_disables_the_handle(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True

    cache.close()
    cache.close()

    assert not cache.enabled
    assert cache.load(key, source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.save(key, source, context, input_proof, None, inventory) is False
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
    key, source, context, input_proof, inventory = _parts(tmp_path)

    cache = UnitSemanticCache(tmp_path / "cache")

    assert not cache.enabled
    assert cache.load(key, source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.save(key, source, context, input_proof, None, inventory) is False
    cache.prune()
    assert not (tmp_path / "cache").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits drive the refusal")
def test_a_loose_cache_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    root.chmod(0o755)
    key, source, context, input_proof, inventory = _parts(tmp_path)

    cache = UnitSemanticCache(root)

    assert not cache.enabled
    assert cache.load(key, source, context, input_proof) is None
    assert cache.save(key, source, context, input_proof, None, inventory) is False
    assert not (root / "semantic").exists()


def test_a_write_failure_returns_false_and_never_exposes_a_partial_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")

    def _boom(self: PrivateDirectory, name: str, data: bytes) -> None:
        del self, name, data
        raise OSError("boom")

    monkeypatch.setattr(PrivateDirectory, "write_atomic", _boom)

    assert cache.save(key, source, context, input_proof, None, inventory) is False
    assert cache.saves == 0
    assert cache.load(key, source, context, input_proof) is None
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
    for key, source, context, input_proof, inventory in parts:
        assert cache.save(key, source, context, input_proof, None, inventory) is True

    names = os.listdir(cache.cache_dir)
    assert not [name for name in names if name.endswith(TEMP_SUFFIX)]
    assert len(_entry_files(cache)) == 4
    for key, source, context, input_proof, inventory in parts:
        raw = _entry_path(cache, key).read_bytes()
        assert sc._split_head(raw) is not None
        record = cache.load(key, source, context, input_proof)
        assert record is not None
        assert record.inventory == inventory


def test_the_entry_cap_evicts_the_least_recently_used_entries(tmp_path: Path) -> None:
    cache = UnitSemanticCache(tmp_path / "cache")
    cache._max_entries = 2
    parts = [_parts(tmp_path, f"Unit{index}.s", bytes([index]) + _RAW_SOURCE) for index in range(3)]
    now = time.time()
    for index, (key, source, context, input_proof, inventory) in enumerate(parts):
        assert cache.save(key, source, context, input_proof, None, inventory) is True
        os.utime(_entry_path(cache, key), (now - 1000 + index, now - 1000 + index))

    assert len(_entry_files(cache)) == 2
    first = parts[0]
    assert cache.load(first[0], first[1], first[2], first[3]) is None
    for part in parts[1:]:
        record = cache.load(part[0], part[1], part[2], part[3])
        assert record is not None
        assert record.inventory == part[4]


def test_prune_enforces_the_entry_cap(tmp_path: Path) -> None:
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache._max_entries == MAX_SEMANTIC_CACHE_ENTRIES
    parts = [_parts(tmp_path, f"Unit{index}.s", bytes([index]) + _RAW_SOURCE) for index in range(3)]
    for key, source, context, input_proof, inventory in parts:
        assert cache.save(key, source, context, input_proof, None, inventory) is True
    assert len(_entry_files(cache)) == 3

    cache._max_entries = 1
    cache.prune()

    assert len(_entry_files(cache)) == 1


# ---------------------------------------------------------------------------
# Pruning
# ---------------------------------------------------------------------------


def test_prune_removes_only_abandoned_foreign_identity_entries(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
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
    assert cache.load(key, source, context, input_proof) is not None


def test_prune_removes_abandoned_temporary_files_only(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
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
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    entry = _entry_path(cache, key)
    assert entry.is_file()

    source.path.unlink()
    cache.prune()

    assert not entry.exists()
    assert cache.load(key, source, context, input_proof) is None


def test_prune_is_a_no_op_for_read_only_and_disabled_handles(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    writer = UnitSemanticCache(tmp_path / "cache")
    assert writer.save(key, source, context, input_proof, None, inventory) is True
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
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    cache.close()

    cache.prune()

    assert _entry_path(cache, key).is_file()


# ---------------------------------------------------------------------------
# Key material handling
# ---------------------------------------------------------------------------


def test_a_wrong_length_hmac_key_disables_reads_without_replacing_it(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    key_path = cache.cache_dir / sc._HMAC_KEY_NAME
    key_path.write_bytes(b"k" * 16)

    fresh = UnitSemanticCache(tmp_path / "cache")

    assert fresh.enabled
    assert fresh.load(key, source, context, input_proof) is None
    assert fresh.misses == 1
    assert fresh.corrupt_records == 0
    assert fresh.save(key, source, context, input_proof, None, inventory) is False
    assert key_path.read_bytes() == b"k" * 16


def test_the_hmac_key_is_shared_across_handles_in_one_directory(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    first = UnitSemanticCache(tmp_path / "cache")
    assert first.save(key, source, context, input_proof, None, inventory) is True
    key_bytes = _read_key_bytes(first)
    first.close()

    second = UnitSemanticCache(tmp_path / "cache")

    assert _read_key_bytes(second) == key_bytes
    record = second.load(key, source, context, input_proof)
    assert record is not None
    assert record.inventory == inventory


def test_load_returns_the_full_unit_record_type(tmp_path: Path) -> None:
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, _ADVISORY_DIGEST, inventory) is True

    record = cache.load(key, source, context, input_proof)

    assert isinstance(record, UnitRecord)
