"""Strict versioned JSON codec for persisted unit analysis records.

A version 3 unit record pairs one load-proof key digest with the exact source
proof, the full revision unit context, the current input-proof mapping, an
optional advisory analysis key digest, and the full declaration revision
inventory the record was produced from. The payload is plain JSON with frozen
schema names: every field is written explicitly, no key graph is serialized,
and the store compares the proof key digest, the current input proofs, and the
exact display context after decoding.

The record-level ``context`` carries the full :class:`RevisionUnitContext`,
including display spellings, the source file name, and the source key. Those
display-varying fields never enter a digest; they are serialized so the store
can compare them later as exact record-proof metadata. Only the folded
identity inputs of the context are validated against the load proof key at
encode time, through :func:`compute_revision_context_proof`.

The ``input_proof`` mapping records the full load-proof digest of every
current input unit, keyed by canonical unit key. Encoding requires the mapping
to contain the proof key's own unit entry with the proof key's own digest, so
a record never claims inputs it was not built from. The optional
``analysis_key_digest`` is advisory metadata only: it may be null for a
pre-validation save and is never a serving gate.

Decoding is strict at every nesting level. Unknown keys and missing required
keys are rejected, optional (nullable) keys may be absent or null, every
enumeration is rebuilt through its constructor, duplicate input-proof unit
entries are rejected, and occurrence indices and counts, span shape, range
completeness, and optional end positions are validated. The effective
datecode is recomputed from the written datecode and a mismatch is rejected.
The folded qualified path segments must also match the display path key.
Any malformed input raises :class:`JsonShapeError` (a :class:`ValueError`
subclass) and never yields a partial record. The record schema is versioned:
a payload written with a different schema version is rejected instead of
being decoded into the current model. Version 2 payloads are discarded; there
is no compatibility shim.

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

from .snapshot_keys import (
    UnitInputProof,
    UnitInputProofEntry,
    UnitLoadProofKey,
    compute_revision_context_proof,
)
from .source_proof import SourceSnapshot

__all__ = [
    "UNIT_RECORD_SCHEMA_VERSION",
    "UnitRecord",
    "decode_unit_record",
    "encode_unit_record",
]

UNIT_RECORD_SCHEMA_VERSION: Final = 3

_HEX_DIGITS: Final = frozenset("0123456789abcdef")

# Frozen schema key sets. ``*_KEYS`` is the allowed key set of one nesting
# level; ``*_REQUIRED`` is the subset that must be present. Nullable fields
# are optional: they may be absent or null and decode to ``None``.
_RECORD_KEYS: Final = frozenset(
    {
        "schema_version",
        "proof_key_digest",
        "analysis_key_digest",
        "source",
        "context",
        "input_proof",
        "inventory",
    }
)
_RECORD_REQUIRED: Final = frozenset(
    {"schema_version", "proof_key_digest", "source", "context", "input_proof", "inventory"}
)
_SOURCE_KEYS: Final = frozenset({"path", "size", "mtime_ns", "ctime_ns", "sha256"})
_INPUT_PROOF_KEYS: Final = frozenset({"entries", "schema_version"})
_INPUT_PROOF_ENTRY_KEYS: Final = frozenset({"unit_key", "proof_digest"})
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
        "qualified_path_key",
        "instance_type_key",
        "owner_spelling",
        "library_spelling",
        "path_spelling",
        "instance_type_spelling",
    }
)
_IDENTITY_REQUIRED: Final = frozenset(
    {"owner_key", "unit_kind", "kind", "path_key", "qualified_path_key", "owner_spelling", "path_spelling"}
)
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

    ``proof_key_digest`` is the load-proof key digest the store compares
    after decode, ``analysis_key_digest`` is advisory metadata only (null for
    a pre-validation save) and never a serving gate, ``source`` is the exact
    source proof the record was written from, ``context`` is the full revision
    unit context including display metadata the store compares later as exact
    record-proof metadata, ``input_proof`` maps every current input unit key
    to its full load-proof digest, and ``inventory`` is the full declaration
    revision inventory. No key graph is ever part of the record.
    """

    proof_key_digest: str
    analysis_key_digest: str | None
    source: SourceSnapshot
    context: RevisionUnitContext
    input_proof: UnitInputProof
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


def _encode_input_proof_entry(entry: UnitInputProofEntry) -> JsonObject:
    return {"unit_key": entry.unit_key, "proof_digest": entry.proof_digest}


def _encode_input_proof(proof: UnitInputProof) -> JsonObject:
    return {
        "entries": _json_list(_encode_input_proof_entry(entry) for entry in proof.entries),
        "schema_version": proof.schema_version,
    }


def _encode_identity(identity: DeclarationRevisionIdentity) -> JsonObject:
    return {
        "owner_key": identity.owner_key,
        "library_key": identity.library_key,
        "unit_kind": identity.unit_kind.value,
        "kind": identity.kind.value,
        "path_key": _json_list(identity.path_key),
        "qualified_path_key": _json_list(
            _json_list((segment, occurrence)) for segment, occurrence in identity.qualified_path_key
        ),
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


def _require_digest_text(value: str, field: str) -> str:
    if len(value) != 64 or any(character not in _HEX_DIGITS for character in value):
        raise ValueError(f"{field} must be a lowercase SHA-256 hexadecimal digest")
    return value


def encode_unit_record(
    proof_key: UnitLoadProofKey,
    source: SourceSnapshot,
    context: RevisionUnitContext,
    input_proof: UnitInputProof,
    analysis_key_digest: str | None,
    inventory: DeclarationRevisionInventory,
) -> JsonObject:
    """Encode one unit record payload from its load proof key and proven inputs.

    The source proof SHA-256 must match the proof key's own source digest, the
    folded identity inputs of *context* must match the proof key's revision
    context proof, the input-proof schema version must match the proof key
    schema version, and *input_proof* must contain the proof key's own unit
    entry with the proof key's own digest; either violation raises
    :class:`ValueError`. *analysis_key_digest* may be ``None`` for a
    pre-validation save or a lowercase SHA-256 hexadecimal digest recorded as
    advisory metadata only. The payload carries the record schema version, the
    proof key digest, the advisory analysis key digest, the exact source
    proof, the full revision unit context, the input-proof mapping, and the
    full declaration inventory. No key graph is serialized.

    The finished payload is validated through :func:`decode_unit_record`
    before it is returned: one shared invariant path, so a source proof,
    context, input proof, or inventory that the strict decode would reject as
    corrupt is refused with :class:`ValueError` here instead of being written
    and missed on every later load. Input is never normalized or repaired.
    """
    if source.sha256 != proof_key.source_sha256:
        raise ValueError("source proof sha256 does not match the load proof key source sha256")
    if compute_revision_context_proof(context) != proof_key.revision_context:
        raise ValueError("revision context identity does not match the load proof key revision context")
    if input_proof.schema_version != proof_key.schema_version:
        raise ValueError("input proof schema version does not match the load proof key schema version")
    own_digest = input_proof.proof_for(proof_key.unit_key)
    if own_digest is None:
        raise ValueError("input proof lacks the load proof key own unit entry")
    if own_digest != proof_key.digest:
        raise ValueError("input proof own unit entry digest does not match the load proof key digest")
    if analysis_key_digest is not None:
        _require_digest_text(analysis_key_digest, "analysis_key_digest")
    payload: JsonObject = {
        "schema_version": UNIT_RECORD_SCHEMA_VERSION,
        "proof_key_digest": proof_key.digest,
        "analysis_key_digest": analysis_key_digest,
        "source": _encode_source(source),
        "context": _encode_context(context),
        "input_proof": _encode_input_proof(input_proof),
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


def _req_qualified_path_tuple(data: JsonObject, key: str, *, path: str) -> tuple[tuple[str, int], ...]:
    items = _as_list(_required(data, key, path=path), path=f"{path}.{key}")
    result: list[tuple[str, int]] = []
    for index, item in enumerate(items):
        item_path = f"{path}.{key}[{index}]"
        pair = _as_list(item, path=item_path)
        if len(pair) != 2:
            raise JsonShapeError(f"{item_path}: expected a name and occurrence pair")
        occurrence = _as_int(pair[1], path=f"{item_path}[1]")
        if occurrence < 0:
            raise JsonShapeError(f"{item_path}[1]: occurrence index must be non-negative")
        result.append((_as_str(pair[0], path=f"{item_path}[0]"), occurrence))
    return tuple(result)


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


def _opt_digest(data: JsonObject, key: str, *, path: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_digest(value, path=f"{path}.{key}")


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


def _decode_input_proof_entry(value: JsonValue, *, path: str) -> UnitInputProofEntry:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_INPUT_PROOF_ENTRY_KEYS, required=_INPUT_PROOF_ENTRY_KEYS, path=path)
    unit_key = _req_str(data, "unit_key", path=path)
    if not unit_key:
        raise JsonShapeError(f"{path}.unit_key: must be a non-empty string")
    proof_digest = _as_digest(_required(data, "proof_digest", path=path), path=f"{path}.proof_digest")
    try:
        return UnitInputProofEntry(unit_key=unit_key, proof_digest=proof_digest)
    except ValueError as exc:
        raise JsonShapeError(f"{path}: {exc}") from exc


def _decode_input_proof(value: JsonValue, *, path: str) -> UnitInputProof:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_INPUT_PROOF_KEYS, required=_INPUT_PROOF_KEYS, path=path)
    schema_version = _req_int(data, "schema_version", path=path)
    if not 0 < schema_version <= 0xFFFFFFFF:
        raise JsonShapeError(f"{path}.schema_version: must be an integer between 1 and 2^32-1")
    items = _as_list(_required(data, "entries", path=path), path=f"{path}.entries")
    entries: list[UnitInputProofEntry] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        entry = _decode_input_proof_entry(item, path=f"{path}.entries[{index}]")
        if entry.unit_key in seen:
            raise JsonShapeError(f"{path}.entries[{index}]: duplicate input proof entry for unit {entry.unit_key!r}")
        seen.add(entry.unit_key)
        entries.append(entry)
    try:
        return UnitInputProof(entries=tuple(entries), schema_version=schema_version)
    except ValueError as exc:
        raise JsonShapeError(f"{path}: {exc}") from exc


def _decode_identity(value: JsonValue, *, path: str) -> DeclarationRevisionIdentity:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_IDENTITY_KEYS, required=_IDENTITY_REQUIRED, path=path)
    return DeclarationRevisionIdentity(
        owner_key=_req_str(data, "owner_key", path=path),
        library_key=_opt_str(data, "library_key", path=path),
        unit_kind=_as_enum(_required(data, "unit_kind", path=path), UnitKind, path=f"{path}.unit_kind"),
        kind=_as_enum(_required(data, "kind", path=path), DeclarationKind, path=f"{path}.kind"),
        path_key=_req_str_tuple(data, "path_key", path=path),
        qualified_path_key=_req_qualified_path_tuple(data, "qualified_path_key", path=path),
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


def _validate_context_consistency(
    context: RevisionUnitContext,
    inventory: DeclarationRevisionInventory,
    *,
    path: str,
) -> None:
    """Validate that the record context, inventory context, and every revision agree.

    The record-level context must exactly equal the inventory context, every
    revision context must exactly equal the record context, and each revision
    identity's owner_key, library_key, unit_kind, owner_spelling, and
    library_spelling must exactly match that context. Each revision's kind
    must equal its identity's kind: the two are read independently from the
    payload and a contradiction between them is corrupt. The folded segments
    of ``qualified_path_key`` must exactly match ``path_key`` so display and
    matching identities cannot diverge. Display metadata is compared exactly:
    a payload that pairs proof context A with inventory
    context B is corrupt even when the folded identity inputs agree, because
    the store would later compare A and serve B.
    """
    if inventory.context != context:
        raise JsonShapeError(f"{path}.context: inventory context does not match the record context")
    for index, revision in enumerate(inventory.revisions):
        revision_path = f"{path}.revisions[{index}]"
        if revision.context != context:
            raise JsonShapeError(f"{revision_path}.context: revision context does not match the record context")
        identity = revision.identity
        if revision.kind != identity.kind:
            raise JsonShapeError(
                f"{revision_path}.kind: revision kind {revision.kind.value!r} "
                f"does not match identity kind {identity.kind.value!r}"
            )
        qualified_names = tuple(segment for segment, _occurrence in identity.qualified_path_key)
        if qualified_names != identity.path_key:
            raise JsonShapeError(f"{revision_path}.identity.qualified_path_key: folded segments do not match path_key")
        if identity.owner_key != context.owner_key:
            raise JsonShapeError(f"{revision_path}.identity.owner_key: does not match the record context owner_key")
        if identity.library_key != context.library_key:
            raise JsonShapeError(f"{revision_path}.identity.library_key: does not match the record context library_key")
        if identity.unit_kind != context.unit_kind:
            raise JsonShapeError(f"{revision_path}.identity.unit_kind: does not match the record context unit_kind")
        if identity.owner_spelling != context.owner_spelling:
            raise JsonShapeError(
                f"{revision_path}.identity.owner_spelling: does not match the record context owner_spelling"
            )
        if identity.library_spelling != context.library_spelling:
            raise JsonShapeError(
                f"{revision_path}.identity.library_spelling: does not match the record context library_spelling"
            )


def decode_unit_record(payload: JsonObject, *, expected_schema: int = UNIT_RECORD_SCHEMA_VERSION) -> UnitRecord:
    """Decode and strictly validate one unit record payload.

    The payload schema version must equal *expected_schema* exactly. Every
    nesting level rejects unknown keys and missing required keys; optional
    nullable keys may be absent or null. All values are rebuilt through their
    model constructors, duplicate input-proof unit entries are rejected,
    occurrence and span data is validated, and the effective datecode is
    recomputed from the written datecode. The record context must exactly
    equal the inventory context, every revision context must exactly equal
    the record context, each revision identity's owner, library, unit kind,
    and display spellings must exactly match that context, each revision's
    kind must equal its identity's kind, and each identity's qualified path
    segments must match its display path key. Any mismatch raises
    :class:`JsonShapeError`; no partial record is ever returned.
    """
    if isinstance(expected_schema, bool) or expected_schema < 1:
        raise ValueError("expected_schema must be a positive integer")
    data = require_json_object(payload, path="unit record")
    _check_keys(data, allowed=_RECORD_KEYS, required=_RECORD_REQUIRED, path="unit record")
    schema = _req_int(data, "schema_version", path="unit record")
    if schema != expected_schema:
        raise JsonShapeError(f"unit record.schema_version: expected {expected_schema}, got {schema}")
    proof_key_digest = _as_digest(
        _required(data, "proof_key_digest", path="unit record"), path="unit record.proof_key_digest"
    )
    analysis_key_digest = _opt_digest(data, "analysis_key_digest", path="unit record")
    source = _decode_source(_required(data, "source", path="unit record"), path="unit record.source")
    context = _decode_context(_required(data, "context", path="unit record"), path="unit record.context")
    input_proof = _decode_input_proof(
        _required(data, "input_proof", path="unit record"), path="unit record.input_proof"
    )
    inventory = _decode_inventory(_required(data, "inventory", path="unit record"), path="unit record.inventory")
    _validate_context_consistency(context, inventory, path="unit record")
    return UnitRecord(
        proof_key_digest=proof_key_digest,
        analysis_key_digest=analysis_key_digest,
        source=source,
        context=context,
        input_proof=input_proof,
        inventory=inventory,
    )
