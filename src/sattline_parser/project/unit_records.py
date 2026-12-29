"""Strict versioned JSON codec for persisted unit analysis records.

A unit record pairs one analysis key digest with the exact source proof and
the full declaration revision inventory the record was produced from. The
payload is plain JSON with frozen schema names: every field is written
explicitly, the key graph itself is never serialized, and the store compares
the key digest and the current source proof after decoding.

Decoding is strict at every nesting level. Unknown keys and missing required
keys are rejected, optional (nullable) keys may be absent or null, every
enumeration is rebuilt through its constructor, and occurrence indices and
counts, span shape, range completeness, and optional end positions are
validated. The effective datecode is recomputed from the written datecode and
a mismatch is rejected. Any malformed input raises :class:`JsonShapeError`
(a :class:`ValueError` subclass) and never yields a partial record. The
record schema is versioned: a payload written with a different schema version
is rejected instead of being decoded into the current model.

Encoding shares that one invariant path: the finished payload is validated
through :func:`decode_unit_record` before it is returned, so inputs that
would decode as corrupt are refused at write time rather than persisted and
missed on every load. Nothing is normalized away silently.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue, require_json_object
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.datecode import effective_datecode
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

from .snapshot_keys import UnitAnalysisKey
from .source_proof import SourceSnapshot

__all__ = [
    "UNIT_RECORD_SCHEMA_VERSION",
    "UnitRecord",
    "decode_unit_record",
    "encode_unit_record",
]

UNIT_RECORD_SCHEMA_VERSION: Final = 1

_HEX_DIGITS: Final = frozenset("0123456789abcdef")

# Frozen schema key sets. ``*_KEYS`` is the allowed key set of one nesting
# level; ``*_REQUIRED`` is the subset that must be present. Nullable fields
# are optional: they may be absent or null and decode to ``None``.
_RECORD_KEYS: Final = frozenset({"schema_version", "key_digest", "source", "inventory"})
_SOURCE_KEYS: Final = frozenset({"path", "size", "mtime_ns", "ctime_ns", "sha256"})
_INVENTORY_KEYS: Final = frozenset({"context", "revisions"})
_SPAN_KEYS: Final = frozenset({"start", "end", "line", "column"})
_CONTEXT_KEYS: Final = frozenset(
    {"owner_key", "owner_spelling", "library_key", "library_spelling", "file_name", "source_key", "unit_kind"}
)
_CONTEXT_REQUIRED: Final = frozenset({"owner_key", "owner_spelling", "source_key", "unit_kind"})
_IDENTITY_KEYS: Final = frozenset(
    {
        "owner_key",
        "library_key",
        "unit_kind",
        "kind",
        "path_key",
        "instance_type_key",
        "owner_spelling",
        "library_spelling",
        "path_spelling",
        "instance_type_spelling",
    }
)
_IDENTITY_REQUIRED: Final = frozenset({"owner_key", "unit_kind", "kind", "path_key", "owner_spelling", "path_spelling"})
_REVISION_KEYS: Final = frozenset(
    {
        "identity",
        "kind",
        "name",
        "display_path",
        "module_path",
        "context",
        "moduletype_name",
        "full_range",
        "end_line",
        "end_column",
        "datecode",
        "effective_datecode",
        "datecode_presence",
        "datecode_conflict",
        "duplicate",
        "occurrence_index",
        "occurrence_count",
        "range_complete",
    }
)
_REVISION_REQUIRED: Final = frozenset(
    {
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
    }
)


@dataclass(frozen=True, slots=True)
class UnitRecord:
    """One persisted unit analysis record.

    ``key_digest`` is the analysis key digest the store compares after
    decode, ``source`` is the exact source proof the record was written
    from, and ``inventory`` is the full declaration revision inventory. The
    key graph itself is never part of the record.
    """

    key_digest: str
    source: SourceSnapshot
    inventory: DeclarationRevisionInventory


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _json_list(values: Iterable[JsonValue]) -> list[JsonValue]:
    return list(values)


def _encode_span(span: SourceSpan) -> JsonObject:
    return {"start": span.start, "end": span.end, "line": span.line, "column": span.column}


def _encode_source(source: SourceSnapshot) -> JsonObject:
    return {
        "path": str(source.path),
        "size": source.size,
        "mtime_ns": source.mtime_ns,
        "ctime_ns": source.ctime_ns,
        "sha256": source.sha256,
    }


def _encode_context(context: RevisionUnitContext) -> JsonObject:
    return {
        "owner_key": context.owner_key,
        "owner_spelling": context.owner_spelling,
        "library_key": context.library_key,
        "library_spelling": context.library_spelling,
        "file_name": context.file_name,
        "source_key": context.source_key,
        "unit_kind": context.unit_kind.value,
    }


def _encode_identity(identity: DeclarationRevisionIdentity) -> JsonObject:
    return {
        "owner_key": identity.owner_key,
        "library_key": identity.library_key,
        "unit_kind": identity.unit_kind.value,
        "kind": identity.kind.value,
        "path_key": _json_list(identity.path_key),
        "instance_type_key": identity.instance_type_key,
        "owner_spelling": identity.owner_spelling,
        "library_spelling": identity.library_spelling,
        "path_spelling": _json_list(identity.path_spelling),
        "instance_type_spelling": identity.instance_type_spelling,
    }


def _encode_revision(revision: DeclarationRevision) -> JsonObject:
    full_range = revision.full_range
    return {
        "identity": _encode_identity(revision.identity),
        "kind": revision.kind.value,
        "name": revision.name,
        "display_path": revision.display_path,
        "module_path": revision.module_path,
        "context": _encode_context(revision.context),
        "moduletype_name": revision.moduletype_name,
        "full_range": None if full_range is None else _encode_span(full_range),
        "end_line": revision.end_line,
        "end_column": revision.end_column,
        "datecode": revision.datecode,
        "effective_datecode": revision.effective_datecode,
        "datecode_presence": revision.datecode_presence.value,
        "datecode_conflict": revision.datecode_conflict.value,
        "duplicate": revision.duplicate,
        "occurrence_index": revision.occurrence_index,
        "occurrence_count": revision.occurrence_count,
        "range_complete": revision.range_complete,
    }


def _encode_inventory(inventory: DeclarationRevisionInventory) -> JsonObject:
    return {
        "context": _encode_context(inventory.context),
        "revisions": _json_list(_encode_revision(revision) for revision in inventory.revisions),
    }


def encode_unit_record(
    key: UnitAnalysisKey,
    source: SourceSnapshot,
    inventory: DeclarationRevisionInventory,
) -> JsonObject:
    """Encode one unit record payload from its analysis key and proven inputs.

    The key must be usable (a complete, trusted referenced boundary) and the
    source proof must match the key's unit snapshot digest; either violation
    raises :class:`ValueError`. The payload carries the record schema version,
    the key digest, the exact source proof, and the full declaration
    inventory. The key graph is not serialized.

    The finished payload is validated through :func:`decode_unit_record`
    before it is returned: one shared invariant path, so a source proof or
    inventory that the strict decode would reject as corrupt is refused with
    :class:`ValueError` here instead of being written and missed on every
    later load. Input is never normalized or repaired.
    """
    if not key.usable:
        raise ValueError("cannot encode a unit record for an unusable analysis key")
    if source.sha256 != key.unit_snapshot.source_sha256:
        raise ValueError("source proof sha256 does not match the analysis key unit snapshot")
    payload: JsonObject = {
        "schema_version": UNIT_RECORD_SCHEMA_VERSION,
        "key_digest": key.digest,
        "source": _encode_source(source),
        "inventory": _encode_inventory(inventory),
    }
    try:
        decode_unit_record(payload)
    except ValueError as exc:
        raise ValueError(f"unit record inputs violate the record invariants: {exc}") from exc
    return payload


# ---------------------------------------------------------------------------
# Decoding helpers
# ---------------------------------------------------------------------------


def _as_object(value: JsonValue, *, path: str) -> JsonObject:
    if not isinstance(value, dict):
        raise JsonShapeError(f"{path}: expected an object, got {type(value).__name__}")
    return value


def _as_list(value: JsonValue, *, path: str) -> list[JsonValue]:
    if not isinstance(value, list):
        raise JsonShapeError(f"{path}: expected an array, got {type(value).__name__}")
    return value


def _as_str(value: JsonValue, *, path: str) -> str:
    if not isinstance(value, str):
        raise JsonShapeError(f"{path}: expected a string, got {type(value).__name__}")
    return value


def _as_int(value: JsonValue, *, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise JsonShapeError(f"{path}: expected an integer, got {type(value).__name__}")
    return value


def _as_bool(value: JsonValue, *, path: str) -> bool:
    if not isinstance(value, bool):
        raise JsonShapeError(f"{path}: expected a boolean, got {type(value).__name__}")
    return value


def _as_enum[T: StrEnum](value: JsonValue, enum_type: type[T], *, path: str) -> T:
    text = _as_str(value, path=path)
    try:
        return enum_type(text)
    except ValueError as exc:
        raise JsonShapeError(f"{path}: unknown {enum_type.__name__} value {text!r}") from exc


def _as_digest(value: JsonValue, *, path: str) -> str:
    text = _as_str(value, path=path)
    if len(text) != 64 or any(character not in _HEX_DIGITS for character in text):
        raise JsonShapeError(f"{path}: expected a lowercase SHA-256 hexadecimal digest")
    return text


def _check_keys(data: JsonObject, *, allowed: frozenset[str], required: frozenset[str], path: str) -> None:
    unknown = sorted(key for key in data if key not in allowed)
    if unknown:
        raise JsonShapeError(f"{path}: unknown keys {unknown!r}")
    missing = sorted(key for key in required if key not in data)
    if missing:
        raise JsonShapeError(f"{path}: missing required keys {missing!r}")


def _required(data: JsonObject, key: str, *, path: str) -> JsonValue:
    if key not in data:
        raise JsonShapeError(f"{path}: missing required key {key!r}")
    return data[key]


def _req_str(data: JsonObject, key: str, *, path: str) -> str:
    return _as_str(_required(data, key, path=path), path=f"{path}.{key}")


def _req_int(data: JsonObject, key: str, *, path: str) -> int:
    return _as_int(_required(data, key, path=path), path=f"{path}.{key}")


def _req_bool(data: JsonObject, key: str, *, path: str) -> bool:
    return _as_bool(_required(data, key, path=path), path=f"{path}.{key}")


def _req_str_tuple(data: JsonObject, key: str, *, path: str) -> tuple[str, ...]:
    items = _as_list(_required(data, key, path=path), path=f"{path}.{key}")
    return tuple(_as_str(item, path=f"{path}.{key}[{index}]") for index, item in enumerate(items))


def _opt_str(data: JsonObject, key: str, *, path: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_str(value, path=f"{path}.{key}")


def _opt_int(data: JsonObject, key: str, *, path: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_int(value, path=f"{path}.{key}")


# ---------------------------------------------------------------------------
# Decoding builders
# ---------------------------------------------------------------------------


def _decode_span(value: JsonValue, *, path: str) -> SourceSpan:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_SPAN_KEYS, required=_SPAN_KEYS, path=path)
    start = _req_int(data, "start", path=path)
    end = _req_int(data, "end", path=path)
    line = _req_int(data, "line", path=path)
    column = _req_int(data, "column", path=path)
    if start < 0 or end <= start or line < 1 or column < 1:
        raise JsonShapeError(f"{path}: malformed source span")
    return SourceSpan(start=start, end=end, line=line, column=column)


def _decode_source(value: JsonValue, *, path: str) -> SourceSnapshot:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_SOURCE_KEYS, required=_SOURCE_KEYS, path=path)
    source_path = _req_str(data, "path", path=path)
    if not source_path:
        raise JsonShapeError(f"{path}.path: must be a non-empty string")
    size = _req_int(data, "size", path=path)
    mtime_ns = _req_int(data, "mtime_ns", path=path)
    ctime_ns = _req_int(data, "ctime_ns", path=path)
    if size < 0 or mtime_ns < 0 or ctime_ns < 0:
        raise JsonShapeError(f"{path}: size, mtime_ns, and ctime_ns must be non-negative integers")
    sha256 = _as_digest(_required(data, "sha256", path=path), path=f"{path}.sha256")
    return SourceSnapshot(
        path=Path(source_path),
        size=size,
        mtime_ns=mtime_ns,
        ctime_ns=ctime_ns,
        sha256=sha256,
    )


def _decode_context(value: JsonValue, *, path: str) -> RevisionUnitContext:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_CONTEXT_KEYS, required=_CONTEXT_REQUIRED, path=path)
    return RevisionUnitContext(
        owner_key=_req_str(data, "owner_key", path=path),
        owner_spelling=_req_str(data, "owner_spelling", path=path),
        library_key=_opt_str(data, "library_key", path=path),
        library_spelling=_opt_str(data, "library_spelling", path=path),
        file_name=_opt_str(data, "file_name", path=path),
        source_key=_req_str(data, "source_key", path=path),
        unit_kind=_as_enum(_required(data, "unit_kind", path=path), UnitKind, path=f"{path}.unit_kind"),
    )


def _decode_identity(value: JsonValue, *, path: str) -> DeclarationRevisionIdentity:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_IDENTITY_KEYS, required=_IDENTITY_REQUIRED, path=path)
    return DeclarationRevisionIdentity(
        owner_key=_req_str(data, "owner_key", path=path),
        library_key=_opt_str(data, "library_key", path=path),
        unit_kind=_as_enum(_required(data, "unit_kind", path=path), UnitKind, path=f"{path}.unit_kind"),
        kind=_as_enum(_required(data, "kind", path=path), DeclarationKind, path=f"{path}.kind"),
        path_key=_req_str_tuple(data, "path_key", path=path),
        instance_type_key=_opt_str(data, "instance_type_key", path=path),
        owner_spelling=_req_str(data, "owner_spelling", path=path),
        library_spelling=_opt_str(data, "library_spelling", path=path),
        path_spelling=_req_str_tuple(data, "path_spelling", path=path),
        instance_type_spelling=_opt_str(data, "instance_type_spelling", path=path),
    )


def _decode_occurrence(data: JsonObject, *, path: str) -> tuple[int, int]:
    occurrence_index = _req_int(data, "occurrence_index", path=path)
    occurrence_count = _req_int(data, "occurrence_count", path=path)
    if occurrence_index < 0:
        raise JsonShapeError(f"{path}.occurrence_index: must be a non-negative integer")
    if occurrence_count < 1:
        raise JsonShapeError(f"{path}.occurrence_count: must be a positive integer")
    if occurrence_index >= occurrence_count:
        raise JsonShapeError(
            f"{path}: occurrence_index {occurrence_index} is outside occurrence_count {occurrence_count}"
        )
    return occurrence_index, occurrence_count


def _decode_range(data: JsonObject, *, path: str) -> tuple[SourceSpan | None, int | None, int | None, bool]:
    range_complete = _req_bool(data, "range_complete", path=path)
    raw_span = data.get("full_range")
    full_range = None if raw_span is None else _decode_span(raw_span, path=f"{path}.full_range")
    end_line = _opt_int(data, "end_line", path=path)
    end_column = _opt_int(data, "end_column", path=path)
    if end_line is not None and end_line < 1:
        raise JsonShapeError(f"{path}.end_line: must be a positive integer or null")
    if end_column is not None and end_column < 1:
        raise JsonShapeError(f"{path}.end_column: must be a positive integer or null")
    if range_complete:
        if full_range is None:
            raise JsonShapeError(f"{path}: a complete range requires full_range")
        if end_line is None or end_column is None:
            raise JsonShapeError(f"{path}: a complete range requires end_line and end_column")
    elif end_line is not None or end_column is not None:
        raise JsonShapeError(f"{path}: an incomplete range cannot carry end positions")
    return full_range, end_line, end_column, range_complete


def _decode_datecode(data: JsonObject, *, path: str) -> tuple[int | None, int | None]:
    datecode = _opt_int(data, "datecode", path=path)
    written_effective = _opt_int(data, "effective_datecode", path=path)
    recomputed = effective_datecode(datecode)
    if written_effective != recomputed:
        raise JsonShapeError(
            f"{path}.effective_datecode: expected {recomputed} for datecode {datecode}, got {written_effective}"
        )
    return datecode, written_effective


def _decode_revision(value: JsonValue, *, path: str) -> DeclarationRevision:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_REVISION_KEYS, required=_REVISION_REQUIRED, path=path)
    identity = _decode_identity(_required(data, "identity", path=path), path=f"{path}.identity")
    context = _decode_context(_required(data, "context", path=path), path=f"{path}.context")
    occurrence_index, occurrence_count = _decode_occurrence(data, path=path)
    full_range, end_line, end_column, range_complete = _decode_range(data, path=path)
    datecode, written_effective = _decode_datecode(data, path=path)
    return DeclarationRevision(
        identity=identity,
        kind=_as_enum(_required(data, "kind", path=path), DeclarationKind, path=f"{path}.kind"),
        name=_req_str(data, "name", path=path),
        display_path=_req_str(data, "display_path", path=path),
        module_path=_req_str(data, "module_path", path=path),
        context=context,
        moduletype_name=_opt_str(data, "moduletype_name", path=path),
        full_range=full_range,
        end_line=end_line,
        end_column=end_column,
        datecode=datecode,
        effective_datecode=written_effective,
        datecode_presence=_as_enum(
            _required(data, "datecode_presence", path=path),
            DatecodePresence,
            path=f"{path}.datecode_presence",
        ),
        datecode_conflict=_as_enum(
            _required(data, "datecode_conflict", path=path),
            DatecodeConflictState,
            path=f"{path}.datecode_conflict",
        ),
        duplicate=_req_bool(data, "duplicate", path=path),
        occurrence_index=occurrence_index,
        occurrence_count=occurrence_count,
        range_complete=range_complete,
    )


def _decode_inventory(value: JsonValue, *, path: str) -> DeclarationRevisionInventory:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_INVENTORY_KEYS, required=_INVENTORY_KEYS, path=path)
    context = _decode_context(_required(data, "context", path=path), path=f"{path}.context")
    items = _as_list(_required(data, "revisions", path=path), path=f"{path}.revisions")
    revisions = tuple(_decode_revision(item, path=f"{path}.revisions[{index}]") for index, item in enumerate(items))
    return DeclarationRevisionInventory(context=context, revisions=revisions)


def decode_unit_record(payload: JsonObject, *, expected_schema: int = UNIT_RECORD_SCHEMA_VERSION) -> UnitRecord:
    """Decode and strictly validate one unit record payload.

    The payload schema version must equal *expected_schema* exactly. Every
    nesting level rejects unknown keys and missing required keys; optional
    nullable keys may be absent or null. All values are rebuilt through their
    model constructors, occurrence and span data is validated, and the
    effective datecode is recomputed from the written datecode. Any mismatch
    raises :class:`JsonShapeError`; no partial record is ever returned.
    """
    if isinstance(expected_schema, bool) or expected_schema < 1:
        raise ValueError("expected_schema must be a positive integer")
    data = require_json_object(payload, path="unit record")
    _check_keys(data, allowed=_RECORD_KEYS, required=_RECORD_KEYS, path="unit record")
    schema = _req_int(data, "schema_version", path="unit record")
    if schema != expected_schema:
        raise JsonShapeError(f"unit record.schema_version: expected {expected_schema}, got {schema}")
    key_digest = _as_digest(_required(data, "key_digest", path="unit record"), path="unit record.key_digest")
    source = _decode_source(_required(data, "source", path="unit record"), path="unit record.source")
    inventory = _decode_inventory(_required(data, "inventory", path="unit record"), path="unit record.inventory")
    return UnitRecord(key_digest=key_digest, source=source, inventory=inventory)
