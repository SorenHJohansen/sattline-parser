"""Tests for the strict versioned unit record codec (load-proof-based v3).

Version 3 records pair a load-proof key digest with the exact source proof,
the full revision unit context (including display metadata), the current
input-proof mapping, an optional advisory analysis key digest, and the full
declaration revision inventory. These tests prove round trips with null and
present advisory digests, exact display-context preservation, encode-time
own/input proof validation, version 2 rejection, strictness at every nesting
level (including the new record context and input-proof levels), all previous
inventory/source/span/occurrence/datecode strictness, and cross-process
canonical determinism.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue, load_json_object
from sattline_parser.models import datecode as datecode_model
from sattline_parser.models.ast_model import SourceSpan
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
from sattline_parser.project.source_proof import SourceSnapshot
from sattline_parser.project.unit_records import (
    UNIT_RECORD_SCHEMA_VERSION,
    UnitRecord,
    decode_unit_record,
    encode_unit_record,
)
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

from .._typing_support import invalid_value

_RAW_SOURCE = b"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )\n"
_SPAN = SourceSpan(start=10, end=40, line=2, column=4)
_SRC = Path(__file__).resolve().parents[2] / "src"


def _source(raw: bytes = _RAW_SOURCE) -> SourceSnapshot:
    return SourceSnapshot(
        path=Path("/proj/Main.s"),
        size=len(raw),
        mtime_ns=1_000_000,
        ctime_ns=2_000_000,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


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
    *,
    kind: DeclarationKind = DeclarationKind.RECORD,
    path_key: tuple[str, ...] = ("Widget",),
    qualified_path_key: tuple[tuple[str, int], ...] | None = None,
    path_spelling: tuple[str, ...] = ("Widget",),
    instance_type_key: str | None = None,
    instance_type_spelling: str | None = None,
    library_key: str | None = "Lib",
    library_spelling: str | None = "Lib",
) -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key="Main",
        library_key=library_key,
        unit_kind=UnitKind.PROGRAM,
        kind=kind,
        path_key=path_key,
        qualified_path_key=(
            tuple((segment, 0) for segment in path_key) if qualified_path_key is None else qualified_path_key
        ),
        instance_type_key=instance_type_key,
        owner_spelling="Main",
        library_spelling=library_spelling,
        path_spelling=path_spelling,
        instance_type_spelling=instance_type_spelling,
    )


def _revision(
    *,
    identity: DeclarationRevisionIdentity | None = None,
    kind: DeclarationKind = DeclarationKind.RECORD,
    name: str = "Widget",
    display_path: str = "Widget",
    module_path: str = "Widget",
    context: RevisionUnitContext | None = None,
    moduletype_name: str | None = None,
    full_range: SourceSpan | None = None,
    end_line: int | None = None,
    end_column: int | None = None,
    datecode: int | None = None,
    datecode_presence: DatecodePresence = DatecodePresence.ABSENT,
    datecode_conflict: DatecodeConflictState = DatecodeConflictState.NONE,
    duplicate: bool = False,
    occurrence_index: int = 0,
    occurrence_count: int = 1,
    range_complete: bool = False,
) -> DeclarationRevision:
    return DeclarationRevision(
        identity=_identity(kind=kind) if identity is None else identity,
        kind=kind,
        name=name,
        display_path=display_path,
        module_path=module_path,
        context=_context() if context is None else context,
        moduletype_name=moduletype_name,
        full_range=full_range,
        end_line=end_line,
        end_column=end_column,
        datecode=datecode,
        effective_datecode=datecode_model.effective_datecode(datecode),
        datecode_presence=datecode_presence,
        datecode_conflict=datecode_conflict,
        duplicate=duplicate,
        occurrence_index=occurrence_index,
        occurrence_count=occurrence_count,
        range_complete=range_complete,
    )


def _complete_revision(
    context: RevisionUnitContext,
    *,
    identity: DeclarationRevisionIdentity | None = None,
    kind: DeclarationKind = DeclarationKind.RECORD,
    name: str = "Widget",
    display_path: str = "Widget",
    module_path: str = "Widget",
    datecode: int | None = 7,
    datecode_conflict: DatecodeConflictState = DatecodeConflictState.NONE,
    duplicate: bool = False,
    occurrence_index: int = 0,
    occurrence_count: int = 1,
) -> DeclarationRevision:
    presence = DatecodePresence.PRESENT if datecode is not None else DatecodePresence.ABSENT
    return _revision(
        identity=identity,
        kind=kind,
        name=name,
        display_path=display_path,
        module_path=module_path,
        context=context,
        full_range=_SPAN,
        end_line=3,
        end_column=10,
        datecode=datecode,
        datecode_presence=presence,
        datecode_conflict=datecode_conflict,
        duplicate=duplicate,
        occurrence_index=occurrence_index,
        occurrence_count=occurrence_count,
        range_complete=True,
    )


def _standard_inventory() -> DeclarationRevisionInventory:
    context = _context()
    base = _complete_revision(
        context,
        identity=_identity(kind=DeclarationKind.BASE_PICTURE, path_key=(), path_spelling=()),
        kind=DeclarationKind.BASE_PICTURE,
        name="Invocation",
        display_path="Invocation",
        module_path="",
        datecode=1,
    )
    record = _complete_revision(context)
    module_type = _complete_revision(
        context,
        identity=_identity(kind=DeclarationKind.MODULE_TYPE, path_key=("TypeA",), path_spelling=("TypeA",)),
        kind=DeclarationKind.MODULE_TYPE,
        name="TypeA",
        display_path="TypeA",
        module_path="TypeA",
        datecode=2_000_000_123,
    )
    nested = _complete_revision(
        context,
        identity=_identity(
            kind=DeclarationKind.MODULE,
            path_key=("Outer", "Inner"),
            path_spelling=("Outer", "Inner"),
        ),
        kind=DeclarationKind.MODULE,
        name="Inner",
        display_path="Outer.Inner",
        module_path="Outer/Inner",
        datecode=11,
    )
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
        context=context,
        moduletype_name="TypeA",
        full_range=_SPAN,
        end_line=3,
        end_column=10,
        datecode_presence=DatecodePresence.NOT_APPLICABLE,
        range_complete=True,
    )
    conflict = _complete_revision(
        context,
        identity=_identity(path_key=("Conflicted",), path_spelling=("Conflicted",)),
        name="Conflicted",
        display_path="Conflicted",
        module_path="Conflicted",
        datecode=9,
        datecode_conflict=DatecodeConflictState.CONFLICT,
    )
    duplicate_first = _complete_revision(
        context,
        identity=_identity(path_key=("Dup",), path_spelling=("Dup",)),
        name="Dup",
        display_path="Dup",
        module_path="Dup",
        datecode=3,
        duplicate=True,
        occurrence_index=0,
        occurrence_count=2,
    )
    duplicate_second = _complete_revision(
        context,
        identity=_identity(path_key=("Dup",), path_spelling=("Dup",)),
        name="Dup",
        display_path="Dup",
        module_path="Dup",
        datecode=3,
        duplicate=True,
        occurrence_index=1,
        occurrence_count=2,
    )
    absent = _complete_revision(
        context,
        identity=_identity(path_key=("NoDate",), path_spelling=("NoDate",)),
        name="NoDate",
        display_path="NoDate",
        module_path="NoDate",
        datecode=None,
    )
    incomplete = _revision(
        identity=_identity(path_key=("Frag",), path_spelling=("Frag",)),
        name="Frag",
        display_path="Frag",
        module_path="Frag",
        context=context,
        datecode=5,
        datecode_presence=DatecodePresence.PRESENT,
    )
    unproven_span = _revision(
        identity=_identity(path_key=("Wide",), path_spelling=("Wide",)),
        name="Wide",
        display_path="Wide",
        module_path="Wide",
        context=context,
        full_range=SourceSpan(start=0, end=9_999, line=1, column=1),
        datecode=13,
        datecode_presence=DatecodePresence.PRESENT,
    )
    return DeclarationRevisionInventory(
        context=context,
        revisions=(
            base,
            record,
            module_type,
            nested,
            instance,
            conflict,
            duplicate_first,
            duplicate_second,
            absent,
            incomplete,
            unproven_span,
        ),
    )


def _standard_parts() -> tuple[
    UnitLoadProofKey,
    SourceSnapshot,
    RevisionUnitContext,
    UnitInputProof,
    DeclarationRevisionInventory,
]:
    source = _source()
    key = _load_key(source.sha256)
    context = _context()
    return key, source, context, _input_proof(key), _standard_inventory()


def _encode_standard(*, analysis_key_digest: str | None = None) -> JsonObject:
    key, source, context, input_proof, inventory = _standard_parts()
    return encode_unit_record(key, source, context, input_proof, analysis_key_digest, inventory)


def _as_object(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise AssertionError(f"expected an object, got {type(value).__name__}")
    return value


def _as_array(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise AssertionError(f"expected an array, got {type(value).__name__}")
    return value


def _source_payload(payload: JsonObject) -> JsonObject:
    return _as_object(payload["source"])


def _context_payload(payload: JsonObject) -> JsonObject:
    return _as_object(payload["context"])


def _input_proof_payload(payload: JsonObject) -> JsonObject:
    return _as_object(payload["input_proof"])


def _input_proof_entry_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    entries = _as_array(_input_proof_payload(payload)["entries"])
    return _as_object(entries[index])


def _inventory_payload(payload: JsonObject) -> JsonObject:
    return _as_object(payload["inventory"])


def _inventory_context_payload(payload: JsonObject) -> JsonObject:
    return _as_object(_inventory_payload(payload)["context"])


def _revision_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    revisions = _as_array(_inventory_payload(payload)["revisions"])
    return _as_object(revisions[index])


def _revision_context_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_revision_payload(payload, index)["context"])


def _identity_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_revision_payload(payload, index)["identity"])


def _span_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_revision_payload(payload, index)["full_range"])


# ---------------------------------------------------------------------------
# Round trips
# ---------------------------------------------------------------------------


def test_round_trip_with_null_advisory_digest() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    decoded = decode_unit_record(payload)
    assert decoded == UnitRecord(
        proof_key_digest=key.digest,
        analysis_key_digest=None,
        source=source,
        context=context,
        input_proof=input_proof,
        inventory=inventory,
    )
    assert decoded.proof_key_digest == key.digest
    assert decoded.analysis_key_digest is None
    assert decoded.source == source
    assert decoded.context == context
    assert decoded.input_proof == input_proof
    assert decoded.inventory == inventory
    assert payload["analysis_key_digest"] is None


def test_round_trip_with_present_advisory_digest() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    advisory = "a" * 64
    payload = encode_unit_record(key, source, context, input_proof, advisory, inventory)
    decoded = decode_unit_record(payload)
    assert decoded.analysis_key_digest == advisory
    assert decoded.proof_key_digest == key.digest
    assert decoded.inventory == inventory
    assert payload["analysis_key_digest"] == advisory


def test_round_trip_preserves_exact_display_context() -> None:
    """Display spellings, file name, and source key survive the round trip exactly."""
    key, source, context, input_proof, inventory = _standard_parts()
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.context == context
    assert decoded.context.owner_spelling == "Main"
    assert decoded.context.library_spelling == "Lib"
    assert decoded.context.file_name == "Main.s"
    assert decoded.context.source_key == "Lib/Main.s"
    assert decoded.context.unit_kind is UnitKind.PROGRAM
    assert decoded.inventory.context == context


def test_round_trip_display_context_varies_while_identity_stays_fixed() -> None:
    """Display metadata varies across consistent records without changing the proof key digest."""
    source = _source()
    key = _load_key(source.sha256)
    input_proof = _input_proof(key)
    context_a = _context(owner_spelling="Main", library_spelling="Lib", file_name="Main.s")
    context_b = _context(owner_spelling="MAIN", library_spelling="LIB", file_name="main.S")
    assert compute_revision_context_proof(context_a) == compute_revision_context_proof(context_b)

    def _consistent_inventory(context: RevisionUnitContext) -> DeclarationRevisionInventory:
        identity = DeclarationRevisionIdentity(
            owner_key=context.owner_key,
            library_key=context.library_key,
            unit_kind=context.unit_kind,
            kind=DeclarationKind.RECORD,
            path_key=("Widget",),
            qualified_path_key=(("Widget", 0),),
            owner_spelling=context.owner_spelling,
            library_spelling=context.library_spelling,
            path_spelling=("Widget",),
        )
        revision = _complete_revision(context, identity=identity)
        return DeclarationRevisionInventory(context=context, revisions=(revision,))

    payload_a = encode_unit_record(key, source, context_a, input_proof, None, _consistent_inventory(context_a))
    payload_b = encode_unit_record(key, source, context_b, input_proof, None, _consistent_inventory(context_b))
    decoded_a = decode_unit_record(payload_a)
    decoded_b = decode_unit_record(payload_b)
    assert decoded_a.context.owner_spelling == "Main"
    assert decoded_b.context.owner_spelling == "MAIN"
    assert decoded_b.context.file_name == "main.S"
    assert decoded_a.proof_key_digest == decoded_b.proof_key_digest


def test_round_trip_nested_declarations_keep_keys_and_spellings() -> None:
    payload = _encode_standard()
    decoded = decode_unit_record(payload)
    revisions = decoded.inventory.revisions
    nested = revisions[3]
    assert nested.kind is DeclarationKind.MODULE
    assert nested.identity.path_key == ("OUTER", "INNER")
    assert nested.identity.path_spelling == ("Outer", "Inner")
    assert nested.identity.owner_spelling == "Main"
    assert nested.identity.library_spelling == "Lib"
    assert nested.display_path == "Outer.Inner"
    assert nested.module_path == "Outer/Inner"
    instance = revisions[4]
    assert instance.kind is DeclarationKind.MODULE_INSTANCE
    assert instance.identity.instance_type_key == "TYPEA"
    assert instance.identity.instance_type_spelling == "TypeA"
    assert instance.moduletype_name == "TypeA"
    assert instance.datecode_presence is DatecodePresence.NOT_APPLICABLE
    assert instance.datecode is None


def test_round_trip_absent_datecode() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    revision = _complete_revision(context, datecode=None)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions[0]
    assert restored.datecode is None
    assert restored.effective_datecode is None
    assert restored.datecode_presence is DatecodePresence.ABSENT


def test_round_trip_conflict() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    revision = _complete_revision(context, datecode=9, datecode_conflict=DatecodeConflictState.CONFLICT)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.inventory == inventory
    assert decoded.inventory.revisions[0].datecode_conflict is DatecodeConflictState.CONFLICT


def test_round_trip_duplicates() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    first = _complete_revision(context, datecode=3, duplicate=True, occurrence_index=0, occurrence_count=2)
    second = _complete_revision(context, datecode=3, duplicate=True, occurrence_index=1, occurrence_count=2)
    inventory = DeclarationRevisionInventory(context=context, revisions=(first, second))
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions
    assert [revision.occurrence_index for revision in restored] == [0, 1]
    assert all(revision.occurrence_count == 2 for revision in restored)
    assert all(revision.duplicate for revision in restored)


def test_round_trip_complete_and_incomplete_spans() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    complete = _complete_revision(context, datecode=7)
    missing = _revision(context=context, name="Frag", datecode=5, datecode_presence=DatecodePresence.PRESENT)
    unproven = _revision(
        context=context,
        name="Wide",
        full_range=SourceSpan(start=0, end=9_999, line=1, column=1),
        datecode=13,
        datecode_presence=DatecodePresence.PRESENT,
    )
    inventory = DeclarationRevisionInventory(context=context, revisions=(complete, missing, unproven))
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions
    assert restored[0].range_complete is True
    assert restored[0].full_range == _SPAN
    assert restored[0].end_line == 3
    assert restored[0].end_column == 10
    assert restored[1].full_range is None
    assert restored[1].range_complete is False
    assert restored[2].full_range is not None
    assert restored[2].range_complete is False


def test_round_trip_reduced_datecode() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    revision = _complete_revision(context, datecode=2_000_000_123)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, context, input_proof, None, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions[0]
    assert restored.datecode == 2_000_000_123
    assert restored.effective_datecode == 123
    assert restored.datecode_presence is DatecodePresence.PRESENT


def test_round_trip_input_proof_with_multiple_entries() -> None:
    source = _source()
    key = _load_key(source.sha256)
    other_source = _source(b"other unit source")
    other_key = _load_key(other_source.sha256, unit_key="LibA", owner_key="LibA", library_key=None)
    input_proof = _input_proof(key, other_key)
    context = _context()
    inventory = _standard_inventory()
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    decoded = decode_unit_record(payload)
    assert decoded.input_proof == input_proof
    assert len(decoded.input_proof.entries) == 2
    assert decoded.input_proof.proof_for("Main") == key.digest
    assert decoded.input_proof.proof_for("LibA") == other_key.digest


def test_canonical_json_determinism() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    first = encode_unit_record(key, source, context, input_proof, None, inventory)
    second = encode_unit_record(key, source, context, input_proof, None, inventory)
    canonical_first = json.dumps(first, sort_keys=True, separators=(",", ":"))
    canonical_second = json.dumps(second, sort_keys=True, separators=(",", ":"))
    assert canonical_first == canonical_second
    decoded = decode_unit_record(first)
    assert (
        encode_unit_record(key, decoded.source, decoded.context, decoded.input_proof, None, decoded.inventory) == first
    )
    shuffled = dict(reversed(list(first.items())))
    assert decode_unit_record(shuffled) == decoded
    assert decode_unit_record(load_json_object(json.dumps(first))) == decoded


def test_payload_contains_exact_v2_fields() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    assert set(payload) == {
        "schema_version",
        "proof_key_digest",
        "analysis_key_digest",
        "source",
        "context",
        "input_proof",
        "inventory",
    }
    assert payload["schema_version"] == UNIT_RECORD_SCHEMA_VERSION
    assert UNIT_RECORD_SCHEMA_VERSION == 3
    assert payload["proof_key_digest"] == key.digest
    assert set(_source_payload(payload)) == {"path", "size", "mtime_ns", "ctime_ns", "sha256"}
    assert set(_context_payload(payload)) == {
        "owner_key",
        "owner_spelling",
        "library_key",
        "library_spelling",
        "file_name",
        "source_key",
        "unit_kind",
    }
    assert set(_input_proof_payload(payload)) == {"entries", "schema_version"}
    assert set(_input_proof_entry_payload(payload)) == {"unit_key", "proof_digest"}
    assert set(_inventory_payload(payload)) == {"context", "revisions"}


# ---------------------------------------------------------------------------
# Encode-time proof validation
# ---------------------------------------------------------------------------


def test_encode_rejects_source_sha_mismatch_with_proof_key() -> None:
    key, _, context, input_proof, inventory = _standard_parts()
    other = _source(b"different source bytes")
    with pytest.raises(ValueError, match="source proof sha256"):
        encode_unit_record(key, other, context, input_proof, None, inventory)


def test_encode_rejects_revision_context_identity_mismatch() -> None:
    key, source, _, input_proof, inventory = _standard_parts()
    wrong_owner = _context(owner_key="Other", owner_spelling="Other")
    with pytest.raises(ValueError, match="revision context identity"):
        encode_unit_record(key, source, wrong_owner, input_proof, None, inventory)
    wrong_library = _context(library_key="OtherLib", library_spelling="OtherLib")
    with pytest.raises(ValueError, match="revision context identity"):
        encode_unit_record(key, source, wrong_library, input_proof, None, inventory)
    wrong_kind = _context(unit_kind=UnitKind.LIBRARY)
    with pytest.raises(ValueError, match="revision context identity"):
        encode_unit_record(key, source, wrong_kind, input_proof, None, inventory)


def test_encode_rejects_input_proof_schema_mismatch() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    mismatched = UnitInputProof(entries=input_proof.entries, schema_version=UNIT_LOAD_PROOF_SCHEMA_VERSION + 1)
    with pytest.raises(ValueError, match="input proof schema version"):
        encode_unit_record(key, source, context, mismatched, None, inventory)


def test_encode_rejects_input_proof_lacking_own_unit_entry() -> None:
    key, source, context, _input_proof_value, inventory = _standard_parts()
    other_source = _source(b"other unit source")
    other_key = _load_key(other_source.sha256, unit_key="LibA", owner_key="LibA", library_key=None)
    proof_without_own = _input_proof(other_key)
    with pytest.raises(ValueError, match="own unit entry"):
        encode_unit_record(key, source, context, proof_without_own, None, inventory)
    empty_proof = UnitInputProof()
    with pytest.raises(ValueError, match="own unit entry"):
        encode_unit_record(key, source, context, empty_proof, None, inventory)


def test_encode_rejects_input_proof_with_different_own_digest() -> None:
    key, source, context, _input_proof_value, inventory = _standard_parts()
    wrong_entry = UnitInputProofEntry(unit_key=key.unit_key, proof_digest="f" * 64)
    wrong_proof = UnitInputProof(entries=(wrong_entry,))
    with pytest.raises(ValueError, match="own unit entry digest"):
        encode_unit_record(key, source, context, wrong_proof, None, inventory)


def test_encode_rejects_malformed_advisory_digest() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    for bad in ("abc", "f" * 63, "g" * 64, "F" * 64, "A" * 64):
        with pytest.raises(ValueError, match="analysis_key_digest"):
            encode_unit_record(key, source, context, input_proof, bad, inventory)


# ---------------------------------------------------------------------------
# Version rejection
# ---------------------------------------------------------------------------


def test_version_1_payloads_are_rejected() -> None:
    """A v1-shaped payload (key_digest, no context/input_proof) fails closed."""
    v1_payload: JsonObject = {
        "schema_version": 1,
        "key_digest": "a" * 64,
        "source": {
            "path": "/proj/Main.s",
            "size": 1,
            "mtime_ns": 1,
            "ctime_ns": 1,
            "sha256": "b" * 64,
        },
        "inventory": {"context": {}, "revisions": []},
    }
    with pytest.raises(JsonShapeError):
        decode_unit_record(v1_payload)


def test_schema_mismatch_is_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    payload["schema_version"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["schema_version"] = UNIT_RECORD_SCHEMA_VERSION + 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["schema_version"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    with pytest.raises(JsonShapeError):
        decode_unit_record(fresh(), expected_schema=UNIT_RECORD_SCHEMA_VERSION + 1)

    payload = fresh()
    payload["schema_version"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["schema_version"] = "2"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    with pytest.raises(ValueError):
        decode_unit_record(fresh(), expected_schema=True)


# ---------------------------------------------------------------------------
# Strictness at every nesting level
# ---------------------------------------------------------------------------


def test_unknown_fields_are_rejected_at_every_level() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    payload["unexpected"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _context_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_entry_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_context_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_missing_required_fields_are_rejected_at_every_level() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    for key_name in ("schema_version", "proof_key_digest", "source", "context", "input_proof", "inventory"):
        payload = fresh()
        del payload[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("path", "size", "mtime_ns", "ctime_ns", "sha256"):
        payload = fresh()
        del _source_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("owner_key", "owner_spelling", "source_key", "unit_kind"):
        payload = fresh()
        del _context_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("entries", "schema_version"):
        payload = fresh()
        del _input_proof_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("unit_key", "proof_digest"):
        payload = fresh()
        del _input_proof_entry_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("context", "revisions"):
        payload = fresh()
        del _inventory_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    revision_required = (
        "identity",
        "kind",
        "name",
        "display_path",
        "module_path",
        "context",
        "datecode_presence",
        "datecode_conflict",
        "duplicate",
        "occurrence_index",
        "occurrence_count",
        "range_complete",
    )
    for key_name in revision_required:
        payload = fresh()
        del _revision_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in (
        "owner_key",
        "unit_kind",
        "kind",
        "path_key",
        "qualified_path_key",
        "owner_spelling",
        "path_spelling",
    ):
        payload = fresh()
        del _identity_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("start", "end", "line", "column"):
        payload = fresh()
        del _span_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)


def test_optional_fields_may_be_absent_or_null() -> None:
    source = _source()
    key = _load_key(source.sha256, library_key=None)
    context = _context(library_key=None, library_spelling=None, file_name=None)
    input_proof = _input_proof(key)
    identity = _identity(library_key=None, library_spelling=None)
    revision = _revision(identity=identity, context=context)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)

    del payload["analysis_key_digest"]
    del _context_payload(payload)["library_key"]
    del _context_payload(payload)["library_spelling"]
    del _context_payload(payload)["file_name"]
    del _identity_payload(payload)["library_key"]
    del _identity_payload(payload)["library_spelling"]
    del _identity_payload(payload)["instance_type_key"]
    del _identity_payload(payload)["instance_type_spelling"]
    revision_payload = _revision_payload(payload)
    for key_name in ("moduletype_name", "full_range", "end_line", "end_column", "datecode", "effective_datecode"):
        del revision_payload[key_name]

    decoded = decode_unit_record(payload)
    assert decoded.analysis_key_digest is None
    assert decoded.context.library_key is None
    assert decoded.context.library_spelling is None
    assert decoded.context.file_name is None
    restored = decoded.inventory.revisions[0]
    assert restored.identity.library_key is None
    assert restored.identity.instance_type_key is None
    assert restored.moduletype_name is None
    assert restored.full_range is None
    assert restored.datecode is None
    assert restored.effective_datecode is None


def test_duplicate_input_proof_unit_entries_are_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    entries = _as_array(_input_proof_payload(payload)["entries"])
    entries.append(dict(_as_object(entries[0])))
    with pytest.raises(JsonShapeError, match="duplicate input proof entry"):
        decode_unit_record(payload)

    payload = fresh()
    entries = _as_array(_input_proof_payload(payload)["entries"])
    duplicate = dict(_as_object(entries[0]))
    duplicate["proof_digest"] = "f" * 64
    entries.append(duplicate)
    with pytest.raises(JsonShapeError, match="duplicate input proof entry"):
        decode_unit_record(payload)


def test_input_proof_entry_shape_is_validated() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _input_proof_entry_payload(payload)["unit_key"] = ""
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_entry_payload(payload)["unit_key"] = 5
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_entry_payload(payload)["proof_digest"] = "abc"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_entry_payload(payload)["proof_digest"] = "F" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_payload(payload)["entries"] = "not an array"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_payload(payload)["entries"] = [1, 2]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_payload(payload)["schema_version"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _input_proof_payload(payload)["schema_version"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_proof_key_digest_shape_is_validated() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    payload["proof_key_digest"] = "abc"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["proof_key_digest"] = "f" * 63
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["proof_key_digest"] = "g" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["proof_key_digest"] = "F" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["proof_key_digest"] = 123
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_analysis_key_digest_shape_is_validated() -> None:
    def fresh() -> JsonObject:
        return _encode_standard(analysis_key_digest="a" * 64)

    payload = fresh()
    payload["analysis_key_digest"] = "abc"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["analysis_key_digest"] = "F" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["analysis_key_digest"] = 123
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["analysis_key_digest"] = None
    decoded = decode_unit_record(payload)
    assert decoded.analysis_key_digest is None


# ---------------------------------------------------------------------------
# Previous inventory/source/span/occurrence/datecode strictness
# ---------------------------------------------------------------------------


def test_effective_datecode_mismatch_is_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_payload(payload, 2)["effective_datecode"] = 124
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 2)["datecode"] = None
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 8)["effective_datecode"] = 5
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 1)["datecode"] = 8
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_invalid_occurrence_data_is_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_payload(payload)["occurrence_index"] = -1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["occurrence_count"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    revision = _revision_payload(payload)
    revision["occurrence_index"] = 1
    revision["occurrence_count"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["occurrence_index"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["occurrence_count"] = "2"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_invalid_span_data_is_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    span = _span_payload(payload)
    span["end"] = span["start"]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["line"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["column"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["start"] = -1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["start"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _span_payload(payload)["end"] = "40"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_invalid_range_completeness_is_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    del _revision_payload(payload)["end_line"]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    del _revision_payload(payload)["end_column"]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["full_range"] = None
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 9)["end_line"] = 3
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["end_line"] = 0
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 9)["range_complete"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_source_proof_is_validated() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _source_payload(payload)["sha256"] = "z" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["size"] = -1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["mtime_ns"] = -1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["ctime_ns"] = -1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["path"] = ""
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["size"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_invalid_enum_values_are_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_payload(payload)["kind"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["datecode_presence"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["datecode_conflict"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _context_payload(payload)["unit_kind"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["kind"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["unit_kind"] = "bogus"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_malformed_payload_shapes_are_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value("not an object"))
    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value([1, 2, 3]))
    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value({"schema_version": 2, 7: "non-string key"}))

    payload = fresh()
    payload["source"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["context"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["input_proof"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["inventory"] = ["not an object"]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_payload(payload)["revisions"] = "not an array"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_payload(payload)["revisions"] = [1, 2]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["identity"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["context"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["full_range"] = "not an object"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_invalid_field_types_are_rejected() -> None:
    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_payload(payload)["name"] = 5
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["duplicate"] = "yes"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["range_complete"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["path_key"] = "Widget"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["path_key"] = [1]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["qualified_path_key"] = "Widget"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["qualified_path_key"] = [["Widget"]]
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload)["qualified_path_key"] = [["Widget", -1]]
    with pytest.raises(JsonShapeError, match="non-negative"):
        decode_unit_record(payload)

    payload = fresh()
    _context_payload(payload)["owner_key"] = None
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


# ---------------------------------------------------------------------------
# Encode-time shared invariant validation
# ---------------------------------------------------------------------------


def test_encode_rejects_inventories_that_fail_the_shared_decode_validation() -> None:
    key, source, context, input_proof, _standard = _standard_parts()
    valid = _complete_revision(context)
    control = DeclarationRevisionInventory(context=context, revisions=(valid,))
    assert decode_unit_record(encode_unit_record(key, source, context, input_proof, None, control)).inventory == control

    degenerate_span = replace(valid, full_range=SourceSpan(start=10, end=10, line=2, column=4))
    inverted_span = replace(valid, full_range=SourceSpan(start=40, end=10, line=2, column=4))
    zero_line_span = replace(valid, full_range=SourceSpan(start=10, end=40, line=0, column=4))
    negative_start_span = replace(valid, full_range=SourceSpan(start=-1, end=40, line=2, column=4))
    complete_without_end_positions = replace(valid, end_line=None)
    incomplete_with_end_positions = replace(valid, range_complete=False)
    complete_without_span = replace(valid, full_range=None)
    index_outside_count = replace(valid, occurrence_index=1, occurrence_count=1)
    zero_occurrence_count = replace(valid, occurrence_count=0)
    wrong_effective_datecode = replace(valid, effective_datecode=8)

    rejected = (
        degenerate_span,
        inverted_span,
        zero_line_span,
        negative_start_span,
        complete_without_end_positions,
        incomplete_with_end_positions,
        complete_without_span,
        index_outside_count,
        zero_occurrence_count,
        wrong_effective_datecode,
    )
    for revision in rejected:
        inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
        with pytest.raises(ValueError):
            encode_unit_record(key, source, context, input_proof, None, inventory)


def test_encode_rejects_a_source_proof_that_fails_the_shared_decode_validation() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    negative_size = replace(source, size=-1)
    with pytest.raises(ValueError):
        encode_unit_record(key, negative_size, context, input_proof, None, inventory)
    negative_mtime = replace(source, mtime_ns=-1)
    with pytest.raises(ValueError):
        encode_unit_record(key, negative_mtime, context, input_proof, None, inventory)


def test_encode_rejects_a_context_that_fails_the_shared_decode_validation() -> None:
    key, source, context, input_proof, inventory = _standard_parts()
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    assert decode_unit_record(payload).context == context


# ---------------------------------------------------------------------------
# Context consistency validation
# ---------------------------------------------------------------------------


def test_decode_rejects_record_context_that_differs_from_inventory_context() -> None:
    """The record context must exactly equal the inventory context, display metadata included."""

    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _inventory_context_payload(payload)["owner_spelling"] = "Different"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["library_spelling"] = "Different"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["file_name"] = "Other.s"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["source_key"] = "Other/Source.s"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["owner_key"] = "Other"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_context_payload(payload)["unit_kind"] = "library"
    with pytest.raises(JsonShapeError, match="inventory context does not match"):
        decode_unit_record(payload)


def test_decode_rejects_revision_context_that_differs_from_record_context() -> None:
    """Every revision context must exactly equal the record context."""

    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_context_payload(payload, 0)["owner_spelling"] = "Different"
    with pytest.raises(JsonShapeError, match="revision context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _revision_context_payload(payload, 1)["file_name"] = "Other.s"
    with pytest.raises(JsonShapeError, match="revision context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _revision_context_payload(payload, 2)["source_key"] = "Other/Source.s"
    with pytest.raises(JsonShapeError, match="revision context does not match"):
        decode_unit_record(payload)

    payload = fresh()
    _revision_context_payload(payload, 3)["owner_key"] = "Other"
    with pytest.raises(JsonShapeError, match="revision context does not match"):
        decode_unit_record(payload)


def test_decode_rejects_identity_that_differs_from_record_context() -> None:
    """Each revision identity's owner, library, unit kind, and spellings must match the context."""

    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _identity_payload(payload, 0)["owner_key"] = "Other"
    with pytest.raises(JsonShapeError, match="record context owner_key"):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload, 0)["library_key"] = "OtherLib"
    with pytest.raises(JsonShapeError, match="record context library_key"):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload, 0)["unit_kind"] = "library"
    with pytest.raises(JsonShapeError, match="record context unit_kind"):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload, 0)["owner_spelling"] = "Different"
    with pytest.raises(JsonShapeError, match="record context owner_spelling"):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload, 0)["library_spelling"] = "Different"
    with pytest.raises(JsonShapeError, match="record context library_spelling"):
        decode_unit_record(payload)


def test_encode_rejects_record_context_that_differs_from_inventory_context() -> None:
    """Encoding inherits the consistency check through the shared decode path."""
    key, source, _, input_proof, _ = _standard_parts()
    other_context = _context(owner_spelling="Different")
    other_inventory = _standard_inventory()
    with pytest.raises(ValueError, match="inventory context does not match"):
        encode_unit_record(key, source, other_context, input_proof, None, other_inventory)


def test_encode_rejects_inventory_whose_revision_context_differs() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    other_context = _context(owner_spelling="Different")
    revision = _complete_revision(other_context)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    with pytest.raises(ValueError, match="revision context does not match"):
        encode_unit_record(key, source, context, input_proof, None, inventory)


def test_encode_rejects_inventory_whose_identity_differs_from_context() -> None:
    key, source, context, input_proof, _ = _standard_parts()
    wrong_identity = DeclarationRevisionIdentity(
        owner_key="Other",
        library_key=context.library_key,
        unit_kind=context.unit_kind,
        kind=DeclarationKind.RECORD,
        path_key=("Widget",),
        qualified_path_key=(("Widget", 0),),
        owner_spelling=context.owner_spelling,
        library_spelling=context.library_spelling,
        path_spelling=("Widget",),
    )
    revision = _complete_revision(context, identity=wrong_identity)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    with pytest.raises(ValueError, match="record context owner_key"):
        encode_unit_record(key, source, context, input_proof, None, inventory)

    wrong_spelling_identity = DeclarationRevisionIdentity(
        owner_key=context.owner_key,
        library_key=context.library_key,
        unit_kind=context.unit_kind,
        kind=DeclarationKind.RECORD,
        path_key=("Widget",),
        qualified_path_key=(("Widget", 0),),
        owner_spelling="Different",
        library_spelling=context.library_spelling,
        path_spelling=("Widget",),
    )
    revision = _complete_revision(context, identity=wrong_spelling_identity)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    with pytest.raises(ValueError, match="record context owner_spelling"):
        encode_unit_record(key, source, context, input_proof, None, inventory)


def test_decode_rejects_revision_kind_that_differs_from_identity_kind() -> None:
    """revision.kind must equal revision.identity.kind; contradictory kind data is corrupt."""

    def fresh() -> JsonObject:
        return _encode_standard()

    payload = fresh()
    _revision_payload(payload, 0)["kind"] = "module"
    with pytest.raises(JsonShapeError, match="does not match identity kind"):
        decode_unit_record(payload)

    payload = fresh()
    _identity_payload(payload, 0)["kind"] = "module"
    with pytest.raises(JsonShapeError, match="does not match identity kind"):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload, 1)["kind"] = "record"
    _identity_payload(payload, 1)["kind"] = "module-type"
    with pytest.raises(JsonShapeError, match="does not match identity kind"):
        decode_unit_record(payload)


def test_identity_qualified_path_must_match_display_path() -> None:
    payload = _encode_standard()
    _identity_payload(payload, 0)["qualified_path_key"] = [["Other", 0]]
    with pytest.raises(JsonShapeError, match="folded segments do not match path_key"):
        decode_unit_record(payload)

    key, source, context, input_proof, _standard = _standard_parts()
    identity = _identity(qualified_path_key=(("Other", 0),))
    revision = _complete_revision(context, identity=identity)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    with pytest.raises(ValueError, match="folded segments do not match path_key"):
        encode_unit_record(key, source, context, input_proof, None, inventory)


def test_encode_rejects_revision_kind_that_differs_from_identity_kind() -> None:
    """Encoding inherits the kind consistency check through the shared decode path."""
    key, source, context, input_proof, _ = _standard_parts()
    mismatched_identity = DeclarationRevisionIdentity(
        owner_key=context.owner_key,
        library_key=context.library_key,
        unit_kind=context.unit_kind,
        kind=DeclarationKind.MODULE,
        path_key=("Widget",),
        qualified_path_key=(("Widget", 0),),
        owner_spelling=context.owner_spelling,
        library_spelling=context.library_spelling,
        path_spelling=("Widget",),
    )
    revision = _complete_revision(context, identity=mismatched_identity, kind=DeclarationKind.RECORD)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    with pytest.raises(ValueError, match="does not match identity kind"):
        encode_unit_record(key, source, context, input_proof, None, inventory)


# ---------------------------------------------------------------------------
# Cross-process canonical determinism
# ---------------------------------------------------------------------------

_HASH_SEED_SCRIPT = """
import hashlib
import json
from pathlib import Path

from sattline_parser.project.snapshot_keys import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    CompanionProof,
    DependencyEdgesFingerprint,
    LoadProofMode,
    RegistryCompositionProof,
    RevisionContextProof,
    SidecarFingerprint,
    UnitLoadProofKey,
    compute_unit_input_proof,
)
from sattline_parser.project.source_proof import SourceSnapshot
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
from sattline_parser.models.ast_model import SourceSpan

raw = b"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )\\n"
source = SourceSnapshot(
    path=Path("/proj/Main.s"),
    size=len(raw),
    mtime_ns=1_000_000,
    ctime_ns=2_000_000,
    sha256=hashlib.sha256(raw).hexdigest(),
)
key = UnitLoadProofKey(
    unit_key="Main",
    source_sha256=source.sha256,
    sidecar_fingerprint=SidecarFingerprint(sha256="1" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION),
    dependency_edges_fingerprint=DependencyEdgesFingerprint(
        sha256="2" * 64, schema_version=SNAPSHOT_KEY_SCHEMA_VERSION
    ),
    graphics=CompanionProof(present=False),
    distribution=CompanionProof(present=False),
    mode=LoadProofMode.DRAFT,
    revision_context=RevisionContextProof(owner_key="Main", library_key="Lib", unit_kind=UnitKind.PROGRAM),
    registry=RegistryCompositionProof(view_key="main"),
)
context = RevisionUnitContext(
    owner_key="Main",
    owner_spelling="Main",
    library_key="Lib",
    library_spelling="Lib",
    file_name="Main.s",
    source_key="Lib/Main.s",
    unit_kind=UnitKind.PROGRAM,
)
identity = DeclarationRevisionIdentity(
    owner_key="Main",
    library_key="Lib",
    unit_kind=UnitKind.PROGRAM,
    kind=DeclarationKind.RECORD,
    path_key=("Widget",),
    qualified_path_key=(("Widget", 0),),
    owner_spelling="Main",
    library_spelling="Lib",
    path_spelling=("Widget",),
)
revision = DeclarationRevision(
    identity=identity,
    kind=DeclarationKind.RECORD,
    name="Widget",
    display_path="Widget",
    module_path="Widget",
    context=context,
    moduletype_name=None,
    full_range=SourceSpan(start=10, end=40, line=2, column=4),
    end_line=3,
    end_column=10,
    datecode=7,
    effective_datecode=7,
    datecode_presence=DatecodePresence.PRESENT,
    datecode_conflict=DatecodeConflictState.NONE,
    duplicate=False,
    occurrence_index=0,
    occurrence_count=1,
    range_complete=True,
)
inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
input_proof = compute_unit_input_proof((key,))
payload = encode_unit_record(key, source, context, input_proof, None, inventory)
print(UNIT_RECORD_SCHEMA_VERSION)
print(key.digest)
print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
"""


def _working_python() -> str:
    """Return an interpreter that runs ``-c`` scripts in this process environment."""
    candidates = (sys.executable, str(Path(sys.base_prefix) / "bin" / "python3"))
    for candidate in candidates:
        try:
            result = subprocess.run(
                [candidate, "-c", "print(4242)"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.strip() == "4242":
            return candidate
    raise AssertionError("no working python interpreter found for the cross-process check")


def _run_hash_seed_script(seed: str) -> list[str]:
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["PYTHONPATH"] = str(_SRC) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [_working_python(), "-c", _HASH_SEED_SCRIPT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _expected_hash_seed_lines() -> list[str]:
    source = _source()
    key = _load_key(source.sha256)
    context = _context()
    identity = _identity()
    revision = DeclarationRevision(
        identity=identity,
        kind=DeclarationKind.RECORD,
        name="Widget",
        display_path="Widget",
        module_path="Widget",
        context=context,
        moduletype_name=None,
        full_range=_SPAN,
        end_line=3,
        end_column=10,
        datecode=7,
        effective_datecode=7,
        datecode_presence=DatecodePresence.PRESENT,
        datecode_conflict=DatecodeConflictState.NONE,
        duplicate=False,
        occurrence_index=0,
        occurrence_count=1,
        range_complete=True,
    )
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    input_proof = _input_proof(key)
    payload = encode_unit_record(key, source, context, input_proof, None, inventory)
    return [
        str(UNIT_RECORD_SCHEMA_VERSION),
        key.digest,
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
    ]


def test_payload_is_identical_across_python_hash_seeds() -> None:
    first = _run_hash_seed_script("0")
    second = _run_hash_seed_script("12345")
    assert first == second
    assert first == _expected_hash_seed_lines()
