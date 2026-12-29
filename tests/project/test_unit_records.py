"""Tests for the strict versioned unit record codec."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue, load_json_object
from sattline_parser.models import datecode as datecode_model
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project.snapshot_keys import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    DependencyEdgesFingerprint,
    ExportFingerprint,
    ReferencedBoundaryFingerprint,
    SidecarFingerprint,
    UnitAnalysisKey,
    UnitSnapshotKey,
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


def _source(raw: bytes = _RAW_SOURCE) -> SourceSnapshot:
    return SourceSnapshot(
        path=Path("/proj/Main.s"),
        size=len(raw),
        mtime_ns=1_000_000,
        ctime_ns=2_000_000,
        sha256=hashlib.sha256(raw).hexdigest(),
    )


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


def _context(
    *,
    library_key: str | None = "Lib",
    library_spelling: str | None = "Lib",
    file_name: str | None = "Main.s",
) -> RevisionUnitContext:
    return RevisionUnitContext(
        owner_key="Main",
        owner_spelling="Main",
        library_key=library_key,
        library_spelling=library_spelling,
        file_name=file_name,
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
    library_key: str | None = "Lib",
    library_spelling: str | None = "Lib",
) -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key="Main",
        library_key=library_key,
        unit_kind=UnitKind.PROGRAM,
        kind=kind,
        path_key=path_key,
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


def _standard_parts() -> tuple[UnitAnalysisKey, SourceSnapshot, DeclarationRevisionInventory]:
    source = _source()
    key = _analysis_key(source.sha256)
    return key, source, _standard_inventory()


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


def _inventory_payload(payload: JsonObject) -> JsonObject:
    return _as_object(payload["inventory"])


def _context_payload(payload: JsonObject) -> JsonObject:
    return _as_object(_inventory_payload(payload)["context"])


def _revision_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    revisions = _as_array(_inventory_payload(payload)["revisions"])
    return _as_object(revisions[index])


def _identity_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_revision_payload(payload, index)["identity"])


def _span_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_revision_payload(payload, index)["full_range"])


def test_round_trip_preserves_the_full_standard_record() -> None:
    key, source, inventory = _standard_parts()
    payload = encode_unit_record(key, source, inventory)
    decoded = decode_unit_record(payload)
    assert decoded == UnitRecord(key_digest=key.digest, source=source, inventory=inventory)
    assert decoded.key_digest == key.digest
    assert decoded.source == source
    assert decoded.inventory == inventory
    assert [revision.name for revision in decoded.inventory.revisions] == [
        revision.name for revision in inventory.revisions
    ]


def test_round_trip_nested_declarations_keep_keys_and_spellings() -> None:
    key, source, inventory = _standard_parts()
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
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
    context = decoded.inventory.context
    assert context.owner_spelling == "Main"
    assert context.library_spelling == "Lib"
    assert context.file_name == "Main.s"
    assert context.unit_kind is UnitKind.PROGRAM


def test_round_trip_absent_datecode() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    context = _context()
    revision = _complete_revision(context, datecode=None)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions[0]
    assert restored.datecode is None
    assert restored.effective_datecode is None
    assert restored.datecode_presence is DatecodePresence.ABSENT


def test_round_trip_conflict() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    context = _context()
    revision = _complete_revision(context, datecode=9, datecode_conflict=DatecodeConflictState.CONFLICT)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
    assert decoded.inventory == inventory
    assert decoded.inventory.revisions[0].datecode_conflict is DatecodeConflictState.CONFLICT


def test_round_trip_duplicates() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    context = _context()
    first = _complete_revision(context, datecode=3, duplicate=True, occurrence_index=0, occurrence_count=2)
    second = _complete_revision(context, datecode=3, duplicate=True, occurrence_index=1, occurrence_count=2)
    inventory = DeclarationRevisionInventory(context=context, revisions=(first, second))
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions
    assert [revision.occurrence_index for revision in restored] == [0, 1]
    assert all(revision.occurrence_count == 2 for revision in restored)
    assert all(revision.duplicate for revision in restored)


def test_round_trip_complete_and_incomplete_spans() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    context = _context()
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
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions
    assert restored[0].range_complete is True
    assert restored[0].full_range == _SPAN
    assert restored[0].end_line == 3
    assert restored[0].end_column == 10
    assert restored[1].full_range is None
    assert restored[1].range_complete is False
    assert restored[1].end_line is None
    assert restored[1].end_column is None
    assert restored[2].full_range is not None
    assert restored[2].range_complete is False
    assert restored[2].end_line is None
    assert restored[2].end_column is None


def test_round_trip_reduced_datecode() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    context = _context()
    revision = _complete_revision(context, datecode=2_000_000_123)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    decoded = decode_unit_record(encode_unit_record(key, source, inventory))
    assert decoded.inventory == inventory
    restored = decoded.inventory.revisions[0]
    assert restored.datecode == 2_000_000_123
    assert restored.effective_datecode == 123
    assert restored.datecode_presence is DatecodePresence.PRESENT


def test_canonical_json_determinism() -> None:
    key, source, inventory = _standard_parts()
    first = encode_unit_record(key, source, inventory)
    second = encode_unit_record(key, source, inventory)
    canonical_first = json.dumps(first, sort_keys=True, separators=(",", ":"))
    canonical_second = json.dumps(second, sort_keys=True, separators=(",", ":"))
    assert canonical_first == canonical_second
    decoded = decode_unit_record(first)
    assert encode_unit_record(key, decoded.source, decoded.inventory) == first
    shuffled = dict(reversed(list(first.items())))
    assert decode_unit_record(shuffled) == decoded
    assert decode_unit_record(load_json_object(json.dumps(first))) == decoded


def test_payload_contains_schema_digest_source_and_inventory_only() -> None:
    key, source, inventory = _standard_parts()
    payload = encode_unit_record(key, source, inventory)
    assert set(payload) == {"schema_version", "key_digest", "source", "inventory"}
    assert payload["schema_version"] == UNIT_RECORD_SCHEMA_VERSION
    assert UNIT_RECORD_SCHEMA_VERSION == 1
    assert payload["key_digest"] == key.digest
    assert set(_source_payload(payload)) == {"path", "size", "mtime_ns", "ctime_ns", "sha256"}
    assert set(_inventory_payload(payload)) == {"context", "revisions"}


def test_unknown_fields_are_rejected_at_every_level() -> None:
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

    payload = fresh()
    payload["unexpected"] = True
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _source_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _inventory_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _context_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _revision_payload(payload)["unexpected"] = 1
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    _as_object(_revision_payload(payload)["context"])["unexpected"] = 1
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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

    for key_name in ("schema_version", "key_digest", "source", "inventory"):
        payload = fresh()
        del payload[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("path", "size", "mtime_ns", "ctime_ns", "sha256"):
        payload = fresh()
        del _source_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("context", "revisions"):
        payload = fresh()
        del _inventory_payload(payload)[key_name]
        with pytest.raises(JsonShapeError):
            decode_unit_record(payload)

    for key_name in ("owner_key", "owner_spelling", "source_key", "unit_kind"):
        payload = fresh()
        del _context_payload(payload)[key_name]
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

    for key_name in ("owner_key", "unit_kind", "kind", "path_key", "owner_spelling", "path_spelling"):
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
    key = _analysis_key(source.sha256)
    context = _context(library_key=None, library_spelling=None, file_name=None)
    identity = _identity(library_key=None, library_spelling=None)
    revision = _revision(identity=identity, context=context)
    inventory = DeclarationRevisionInventory(context=context, revisions=(revision,))
    payload = encode_unit_record(key, source, inventory)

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
    assert decoded.inventory == inventory
    assert decoded.inventory.context.library_key is None
    assert decoded.inventory.context.library_spelling is None
    assert decoded.inventory.context.file_name is None
    restored = decoded.inventory.revisions[0]
    assert restored.identity.library_key is None
    assert restored.identity.instance_type_key is None
    assert restored.moduletype_name is None
    assert restored.full_range is None
    assert restored.datecode is None
    assert restored.effective_datecode is None


def test_schema_mismatch_is_rejected() -> None:
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    payload["schema_version"] = "1"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    with pytest.raises(ValueError):
        decode_unit_record(fresh(), expected_schema=True)


def test_effective_datecode_mismatch_is_rejected() -> None:
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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


def test_unusable_analysis_key_is_rejected() -> None:
    source = _source()
    inventory = _standard_inventory()
    missing_key = _analysis_key(source.sha256, missing=("def:missing",))
    with pytest.raises(ValueError):
        encode_unit_record(missing_key, source, inventory)
    untrusted_key = _analysis_key(source.sha256, untrusted=("def:untrusted",))
    with pytest.raises(ValueError):
        encode_unit_record(untrusted_key, source, inventory)


def test_source_proof_must_match_the_key_unit_snapshot() -> None:
    source = _source()
    other = _source(b"different source bytes")
    key = _analysis_key(source.sha256)
    inventory = _standard_inventory()
    with pytest.raises(ValueError):
        encode_unit_record(key, other, inventory)
    payload = encode_unit_record(key, source, inventory)
    assert decode_unit_record(payload).source == source


def test_encode_rejects_inventories_that_fail_the_shared_decode_validation() -> None:
    key, source, _standard = _standard_parts()
    context = _context()
    valid = _complete_revision(context)
    control = DeclarationRevisionInventory(context=context, revisions=(valid,))
    assert decode_unit_record(encode_unit_record(key, source, control)).inventory == control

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
            encode_unit_record(key, source, inventory)


def test_encode_rejects_a_source_proof_that_fails_the_shared_decode_validation() -> None:
    source = _source()
    key = _analysis_key(source.sha256)
    inventory = _standard_inventory()
    negative_size = replace(source, size=-1)
    with pytest.raises(ValueError):
        encode_unit_record(key, negative_size, inventory)
    negative_mtime = replace(source, mtime_ns=-1)
    with pytest.raises(ValueError):
        encode_unit_record(key, negative_mtime, inventory)


def test_key_digest_shape_is_validated() -> None:
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

    payload = fresh()
    payload["key_digest"] = "abc"
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["key_digest"] = "f" * 63
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["key_digest"] = "g" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["key_digest"] = "F" * 64
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)

    payload = fresh()
    payload["key_digest"] = 123
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)


def test_source_proof_is_validated() -> None:
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value("not an object"))
    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value([1, 2, 3]))
    with pytest.raises(JsonShapeError):
        decode_unit_record(invalid_value({"schema_version": 1, 7: "non-string key"}))

    payload = fresh()
    payload["source"] = "not an object"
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
    key, source, inventory = _standard_parts()

    def fresh() -> JsonObject:
        return encode_unit_record(key, source, inventory)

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
    _context_payload(payload)["owner_key"] = None
    with pytest.raises(JsonShapeError):
        decode_unit_record(payload)
