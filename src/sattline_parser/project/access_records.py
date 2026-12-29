"""Strict versioned JSON codec for persisted project-level access records.

A version 1 access record pairs one exact
:class:`~sattline_parser.project.access_gate.AccessGateListing` with the
per-unit resolved-access payload derived from that exact project state: a
mapping from canonical unit key (the listing's ``unit_key`` values, which are
``program.identity.key``) to the tuple of
:class:`~sattline_parser.project.introspection.ResolvedAccess` rows the index
derivation produced for that unit. One signed record serves one project state,
and the serving gate is exact equality of the listing, so the payload key set
must equal the listing's unit keys exactly: no missing keys, no extra keys,
and a unit with zero accesses carries an empty tuple.

The JSON codec is strict at every nesting level, mirroring
:mod:`sattline_parser.project.unit_records` and
:mod:`sattline_parser.project.access_gate`: unknown and missing keys are
rejected, nullable-optional keys may be absent or null, every enumeration is
rebuilt through its constructor, and any malformed input raises
:class:`~sattline_parser._json_types.JsonShapeError`. The listing embeds
through the :mod:`~sattline_parser.project.access_gate` codec, and the
per-unit entries must stand in ascending unit-key order with no duplicates,
the same canonical-order discipline the listing applies to its units.

Each access row carries every :class:`ResolvedAccess` field. Decoding enforces
the derivation invariants instead of trusting them: exactly one of
``target_key`` and ``unresolved_reason`` is non-null, ``line`` and ``column``
are positive, ``length`` is non-negative, an optional ``span`` follows the
same shape rules :mod:`sattline_parser.project.unit_records` uses for spans
and agrees with the row's own line and column, and the rows of each unit
already stand in the canonical sort order of ``ProjectIndex`` access
derivation (owner, offset, target key or ``""``, text, source, role value,
mode value) with no dedupe-key duplicates. A payload that violates any of
this is rejected, never re-sorted, deduplicated, or normalized silently.
``length`` is deliberately not checked against the span width: derivation
does not guarantee they agree. The ``offset`` property needs no separate
field because it derives from the span start, or ``-1`` when the span is
absent, so the encoded span reconstructs it exactly.

Encoding shares that one invariant path: the finished payload is validated
through :func:`decode_access_record` before it is returned, so a record that
would decode as corrupt is refused with :class:`ValueError` at write time
instead of being persisted and missed on every later load.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue, require_json_object
from sattline_parser.models.ast_model import SourceSpan

from .access_gate import AccessGateListing, decode_access_gate_listing, encode_access_gate_listing
from .introspection import (
    AccessMode,
    AccessRole,
    ReferenceOrigin,
    ResolvedAccess,
    SymbolKind,
    UnresolvedReason,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "ACCESS_RECORD_SCHEMA_VERSION",
    "AccessRecord",
    "decode_access_record",
    "encode_access_record",
]

ACCESS_RECORD_SCHEMA_VERSION: Final = 1

# Frozen schema key sets. ``*_KEYS`` is the allowed key set of one nesting
# level; ``*_REQUIRED`` is the subset that must be present. Nullable fields
# are optional: they may be absent or null and decode to ``None``.
_RECORD_KEYS: Final = frozenset({"schema_version", "listing", "units"})
_RECORD_REQUIRED: Final = frozenset({"schema_version", "listing", "units"})
_UNIT_KEYS: Final = frozenset({"unit_key", "accesses"})
_UNIT_REQUIRED: Final = frozenset({"unit_key", "accesses"})
_ROW_KEYS: Final = frozenset(
    {
        "owner",
        "program",
        "source",
        "file",
        "library",
        "module_path",
        "kind",
        "text",
        "state",
        "role",
        "mode",
        "line",
        "column",
        "length",
        "span",
        "target_key",
        "unresolved_reason",
        "origin",
    }
)
_ROW_REQUIRED: Final = frozenset(
    {
        "owner",
        "program",
        "source",
        "module_path",
        "kind",
        "text",
        "role",
        "mode",
        "line",
        "column",
        "length",
        "origin",
    }
)
_SPAN_KEYS: Final = frozenset({"start", "end", "line", "column"})


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessRecord:
    """One persisted project-level resolved-access record.

    ``listing`` is the exact gate listing the record was derived from and the
    serving gate the store compares after decode. ``accesses`` maps each
    canonical unit key of the listing (its ``unit_key`` values, which are
    ``program.identity.key``) to the tuple of resolved-access rows derived for
    that unit, already in the canonical derivation order. The payload key set
    must equal the listing's unit keys exactly: no missing keys, no extra
    keys, and a unit with zero accesses carries an empty tuple. The mapping is
    held immutably. A listing whose unit keys are not unique cannot be
    represented by a key-keyed payload and is refused, because such a record
    could serve one unit's rows for another.
    """

    listing: AccessGateListing
    accesses: Mapping[str, tuple[ResolvedAccess, ...]]

    def __post_init__(self) -> None:
        unit_keys = [entry.unit_key for entry in self.listing.units]
        if len(set(unit_keys)) != len(unit_keys):
            raise ValueError("access record listing unit keys must be unique")
        payload = {unit_key: tuple(rows) for unit_key, rows in self.accesses.items()}
        expected = set(unit_keys)
        if set(payload) != expected:
            missing = sorted(expected - set(payload))
            extra = sorted(set(payload) - expected)
            raise ValueError(
                "access record payload keys must equal the listing unit keys exactly: "
                f"missing {missing!r}, extra {extra!r}"
            )
        object.__setattr__(self, "accesses", MappingProxyType(payload))


# ---------------------------------------------------------------------------
# Canonical derivation order, mirroring index.py
# ---------------------------------------------------------------------------


def _access_sort_key(access: ResolvedAccess) -> tuple[str, int, str, str, str, str, str]:
    """The canonical derivation sort key, mirroring ``_accesses_from_references``."""
    return (
        access.owner,
        access.offset,
        access.target_key or "",
        access.text,
        access.source,
        access.role.value,
        access.mode.value,
    )


def _access_dedupe_key(access: ResolvedAccess) -> tuple[object, ...]:
    """The canonical derivation dedupe key, mirroring ``_access_dedupe_key``."""
    return (
        access.owner,
        access.source,
        access.kind,
        access.text,
        access.span.start if access.span is not None else -1,
        access.span.end if access.span is not None else -1,
        access.state,
        access.module_path,
        access.target_key,
        access.unresolved_reason,
        access.role,
        access.mode,
    )


def _validate_unit_rows(unit_key: str, rows: tuple[ResolvedAccess, ...], *, path: str) -> None:
    """Reject rows that are out of canonical order or carry duplicates.

    The rows must already stand in the canonical derivation sort order (ties
    keep whatever relative order they arrive in, exactly like the stable sort
    the derivation runs) and be free of dedupe-key duplicates. Nothing is
    re-sorted or normalized here: a payload that violates the order is
    corrupt, not merely unsorted.
    """
    seen: set[tuple[object, ...]] = set()
    previous: tuple[str, int, str, str, str, str, str] | None = None
    for index, access in enumerate(rows):
        row_path = f"{path}[{index}]"
        dedupe_key = _access_dedupe_key(access)
        if dedupe_key in seen:
            raise JsonShapeError(f"{row_path}: duplicate access row for unit {unit_key!r}")
        seen.add(dedupe_key)
        sort_key = _access_sort_key(access)
        if previous is not None and sort_key < previous:
            raise JsonShapeError(f"{row_path}: access rows for unit {unit_key!r} are not in canonical sort order")
        previous = sort_key


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _encode_span(span: SourceSpan) -> JsonObject:
    return {"start": span.start, "end": span.end, "line": span.line, "column": span.column}


def _encode_access_row(access: ResolvedAccess) -> JsonObject:
    return {
        "owner": access.owner,
        "program": access.program,
        "source": access.source,
        "file": access.file,
        "library": access.library,
        "module_path": list(access.module_path),
        "kind": access.kind.value,
        "text": access.text,
        "state": access.state,
        "role": access.role.value,
        "mode": access.mode.value,
        "line": access.line,
        "column": access.column,
        "length": access.length,
        "span": None if access.span is None else _encode_span(access.span),
        "target_key": access.target_key,
        "unresolved_reason": None if access.unresolved_reason is None else access.unresolved_reason.value,
        "origin": access.origin.value,
    }


def encode_access_record(record: AccessRecord) -> JsonObject:
    """Encode one access record payload.

    Every field of every row is written explicitly, with ``None`` for
    nullable-optional fields, and the per-unit entries are written in
    ascending unit-key order. The finished payload is validated through
    :func:`decode_access_record` before it is returned, so a record whose rows
    violate the derivation invariants (canonical order, dedupe uniqueness,
    target or reason exclusivity, span agreement) is refused with
    :class:`ValueError` here instead of being persisted and missed on every
    later load.
    """
    payload: JsonObject = {
        "schema_version": ACCESS_RECORD_SCHEMA_VERSION,
        "listing": encode_access_gate_listing(record.listing),
        "units": [
            {
                "unit_key": unit_key,
                "accesses": [_encode_access_row(row) for row in record.accesses[unit_key]],
            }
            for unit_key in sorted(record.accesses)
        ],
    }
    try:
        decode_access_record(payload)
    except ValueError as exc:
        raise ValueError(f"access record inputs violate the record invariants: {exc}") from exc
    return payload


# ---------------------------------------------------------------------------
# Decoding helpers (mirroring unit_records.py conventions)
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


def _as_enum[T: StrEnum](value: JsonValue, enum_type: type[T], *, path: str) -> T:
    text = _as_str(value, path=path)
    try:
        return enum_type(text)
    except ValueError as exc:
        raise JsonShapeError(f"{path}: unknown {enum_type.__name__} value {text!r}") from exc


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


def _req_str_tuple(data: JsonObject, key: str, *, path: str) -> tuple[str, ...]:
    items = _as_list(_required(data, key, path=path), path=f"{path}.{key}")
    return tuple(_as_str(item, path=f"{path}.{key}[{index}]") for index, item in enumerate(items))


def _opt_str(data: JsonObject, key: str, *, path: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_str(value, path=f"{path}.{key}")


def _opt_enum[T: StrEnum](data: JsonObject, key: str, enum_type: type[T], *, path: str) -> T | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_enum(value, enum_type, path=f"{path}.{key}")


def _require_non_empty(value: str, *, path: str) -> None:
    if not value:
        raise JsonShapeError(f"{path}: must be a non-empty string")


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _decode_span(value: JsonValue, *, path: str) -> SourceSpan:
    """Decode one span with the same shape rules unit_records.py uses."""
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_SPAN_KEYS, required=_SPAN_KEYS, path=path)
    start = _req_int(data, "start", path=path)
    end = _req_int(data, "end", path=path)
    line = _req_int(data, "line", path=path)
    column = _req_int(data, "column", path=path)
    if start < 0 or end <= start or line < 1 or column < 1:
        raise JsonShapeError(f"{path}: malformed source span")
    return SourceSpan(start=start, end=end, line=line, column=column)


def _decode_access_row(value: JsonValue, *, path: str) -> ResolvedAccess:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_ROW_KEYS, required=_ROW_REQUIRED, path=path)
    owner = _req_str(data, "owner", path=path)
    program = _req_str(data, "program", path=path)
    source = _req_str(data, "source", path=path)
    file = _opt_str(data, "file", path=path)
    library = _opt_str(data, "library", path=path)
    module_path = _req_str_tuple(data, "module_path", path=path)
    kind = _as_enum(_required(data, "kind", path=path), SymbolKind, path=f"{path}.kind")
    text = _req_str(data, "text", path=path)
    state = _opt_str(data, "state", path=path)
    role = _as_enum(_required(data, "role", path=path), AccessRole, path=f"{path}.role")
    mode = _as_enum(_required(data, "mode", path=path), AccessMode, path=f"{path}.mode")
    line = _req_int(data, "line", path=path)
    column = _req_int(data, "column", path=path)
    length = _req_int(data, "length", path=path)
    target_key = _opt_str(data, "target_key", path=path)
    unresolved_reason = _opt_enum(data, "unresolved_reason", UnresolvedReason, path=path)
    origin = _as_enum(_required(data, "origin", path=path), ReferenceOrigin, path=f"{path}.origin")
    raw_span = data.get("span")
    span = None if raw_span is None else _decode_span(raw_span, path=f"{path}.span")
    _require_non_empty(owner, path=f"{path}.owner")
    _require_non_empty(program, path=f"{path}.program")
    _require_non_empty(source, path=f"{path}.source")
    _require_non_empty(text, path=f"{path}.text")
    if file is not None:
        _require_non_empty(file, path=f"{path}.file")
    if library is not None:
        _require_non_empty(library, path=f"{path}.library")
    if state is not None:
        _require_non_empty(state, path=f"{path}.state")
    if line < 1:
        raise JsonShapeError(f"{path}.line: must be a positive integer")
    if column < 1:
        raise JsonShapeError(f"{path}.column: must be a positive integer")
    if length < 0:
        raise JsonShapeError(f"{path}.length: must be a non-negative integer")
    if (target_key is None) == (unresolved_reason is None):
        raise JsonShapeError(f"{path}: exactly one of target_key and unresolved_reason must be non-null")
    if target_key is not None:
        _require_non_empty(target_key, path=f"{path}.target_key")
    if span is not None and (span.line != line or span.column != column):
        raise JsonShapeError(f"{path}.span: span line and column must equal the row line and column")
    return ResolvedAccess(
        owner=owner,
        program=program,
        source=source,
        file=file,
        library=library,
        module_path=module_path,
        kind=kind,
        text=text,
        state=state,
        role=role,
        mode=mode,
        line=line,
        column=column,
        length=length,
        span=span,
        target_key=target_key,
        unresolved_reason=unresolved_reason,
        origin=origin,
    )


def _decode_unit_entry(value: JsonValue, *, path: str) -> tuple[str, tuple[ResolvedAccess, ...]]:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_UNIT_KEYS, required=_UNIT_REQUIRED, path=path)
    unit_key = _req_str(data, "unit_key", path=path)
    _require_non_empty(unit_key, path=f"{path}.unit_key")
    items = _as_list(_required(data, "accesses", path=path), path=f"{path}.accesses")
    rows = tuple(_decode_access_row(item, path=f"{path}.accesses[{index}]") for index, item in enumerate(items))
    _validate_unit_rows(unit_key, rows, path=f"{path}.accesses")
    return unit_key, rows


def decode_access_record(
    payload: JsonObject,
    *,
    expected_schema: int = ACCESS_RECORD_SCHEMA_VERSION,
) -> AccessRecord:
    """Decode and strictly validate one access record payload.

    The payload schema version must equal *expected_schema* exactly. Every
    nesting level rejects unknown keys and missing required keys; optional
    nullable keys may be absent or null. The listing is rebuilt through the
    :mod:`~sattline_parser.project.access_gate` codec, every row enumeration
    through its constructor, and each unit's rows must already stand in the
    canonical derivation sort order with no dedupe-key duplicates. The
    per-unit entries must stand in ascending unit-key order with no
    duplicates, and the decoded payload key set must equal the listing's unit
    keys exactly, which :class:`AccessRecord` enforces. Any malformed input
    raises :class:`JsonShapeError`; no partial record is ever returned.
    """
    if isinstance(expected_schema, bool) or expected_schema < 1:
        raise ValueError("expected_schema must be a positive integer")
    data = require_json_object(payload, path="access record")
    _check_keys(data, allowed=_RECORD_KEYS, required=_RECORD_REQUIRED, path="access record")
    schema = _req_int(data, "schema_version", path="access record")
    if schema != expected_schema:
        raise JsonShapeError(f"access record.schema_version: expected {expected_schema}, got {schema}")
    listing = decode_access_gate_listing(
        _as_object(_required(data, "listing", path="access record"), path="access record.listing")
    )
    items = _as_list(_required(data, "units", path="access record"), path="access record.units")
    accesses: dict[str, tuple[ResolvedAccess, ...]] = {}
    previous: str | None = None
    for index, item in enumerate(items):
        path = f"access record.units[{index}]"
        unit_key, rows = _decode_unit_entry(item, path=path)
        if previous is not None and unit_key <= previous:
            raise JsonShapeError(f"{path}: units must be sorted by ascending unit_key with no duplicates")
        previous = unit_key
        accesses[unit_key] = rows
    try:
        return AccessRecord(listing=listing, accesses=accesses)
    except ValueError as exc:
        raise JsonShapeError(f"access record: {exc}") from exc
