"""Tests for the strict project-level access record codec.

These tests cover the record round-trip, the strict JSON codec (unknown and
missing keys, bad enums, nullable-optional keys, schema version rejection),
the decode-time row invariants (target key versus unresolved reason
exclusivity, positive line and column, non-negative length, span shape and
span line/column agreement), the canonical derivation row order and dedupe
uniqueness (rejected, never re-sorted), the payload key set equality with the
listing unit keys, and the empty-access unit case. All inputs are synthetic
listings and rows that satisfy the record invariants; no project loader is
involved.
"""

from __future__ import annotations

import copy

import pytest

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
    encode_access_gate_listing,
)
from sattline_parser.project.access_records import (
    ACCESS_RECORD_SCHEMA_VERSION,
    AccessRecord,
    decode_access_record,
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
    owner: str = "Main",
    program: str = "Main",
    source: str = "Main.s",
    file: str | None = "Main.s",
    library: str | None = "libs",
    module_path: tuple[str, ...] = (),
    kind: SymbolKind = SymbolKind.VARIABLE,
    text: str = "Speed",
    state: str | None = None,
    role: AccessRole = AccessRole.READ,
    mode: AccessMode = AccessMode.READ,
    length: int = 5,
    span: SourceSpan | None = None,
    target_key: str | None = "libs/Main.s/Speed",
    unresolved_reason: UnresolvedReason | None = None,
    origin: ReferenceOrigin = ReferenceOrigin.SOURCE,
    line: int = 3,
    column: int = 5,
) -> ResolvedAccess:
    if span is not None:
        # The decode invariant requires the span to agree with the row, so the
        # helper derives line and column from the span whenever one is given.
        line = span.line
        column = span.column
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


def _alpha_rows() -> tuple[ResolvedAccess, ...]:
    """Three rows in canonical derivation order (ascending offset)."""
    return (
        _row(span=SourceSpan(start=10, end=15, line=3, column=5), text="Speed", target_key="libs/Main.s/Speed"),
        _row(span=SourceSpan(start=20, end=25, line=4, column=5), text="Temp", target_key="libs/Main.s/Temp"),
        _row(
            span=SourceSpan(start=30, end=37, line=5, column=5),
            text="Missing",
            target_key=None,
            unresolved_reason=UnresolvedReason.NO_SELECTED_OWNER,
        ),
    )


def _make_record() -> AccessRecord:
    listing = _make_listing("alpha", "beta")
    return AccessRecord(
        listing=listing,
        accesses={
            "ALPHA": _alpha_rows(),
            "BETA": (),
        },
    )


# ---------------------------------------------------------------------------
# Payload navigation helpers
# ---------------------------------------------------------------------------


def _as_object(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise AssertionError(f"expected an object, got {type(value).__name__}")
    return value


def _as_array(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise AssertionError(f"expected an array, got {type(value).__name__}")
    return value


def _unit_payload(payload: JsonObject, index: int) -> JsonObject:
    return _as_object(_as_array(payload["units"])[index])


def _row_payload(payload: JsonObject, unit: int, row: int) -> JsonObject:
    return _as_object(_as_array(_unit_payload(payload, unit)["accesses"])[row])


# ---------------------------------------------------------------------------
# Round trip
# ---------------------------------------------------------------------------


def test_codec_round_trip() -> None:
    record = _make_record()
    payload = encode_access_record(record)
    assert set(payload) == {"schema_version", "listing", "units"}
    assert payload["schema_version"] == ACCESS_RECORD_SCHEMA_VERSION
    decoded = decode_access_record(payload)
    assert decoded == record
    assert decoded.listing == record.listing
    assert decoded.listing.digest == record.listing.digest
    assert decoded.accesses["ALPHA"] == _alpha_rows()
    assert decoded.accesses["BETA"] == ()


def test_codec_listing_embeds_through_the_gate_codec() -> None:
    record = _make_record()
    payload = encode_access_record(record)
    assert payload["listing"] == encode_access_gate_listing(record.listing)


def test_codec_units_are_written_in_ascending_unit_key_order() -> None:
    record = _make_record()
    payload = encode_access_record(record)
    unit_keys = [_as_object(unit)["unit_key"] for unit in _as_array(payload["units"])]
    assert unit_keys == ["ALPHA", "BETA"]


def test_empty_access_unit_round_trip() -> None:
    listing = _make_listing("alpha", "beta")
    record = AccessRecord(listing=listing, accesses={"ALPHA": (), "BETA": ()})
    decoded = decode_access_record(encode_access_record(record))
    assert decoded == record
    assert decoded.accesses["ALPHA"] == ()
    assert decoded.accesses["BETA"] == ()


def test_codec_nullable_keys_may_be_absent_or_null() -> None:
    listing = _make_listing("alpha")
    row = _row(
        span=None,
        file=None,
        library=None,
        state=None,
        target_key=None,
        unresolved_reason=UnresolvedReason.UNKNOWN_FIELD,
        line=7,
        column=2,
    )
    record = AccessRecord(listing=listing, accesses={"ALPHA": (row,)})
    payload = encode_access_record(record)
    row_payload = _row_payload(payload, 0, 0)
    assert row_payload["file"] is None
    assert row_payload["span"] is None
    assert row_payload["target_key"] is None
    for key in ("file", "library", "state", "span", "target_key"):
        del row_payload[key]
    decoded = decode_access_record(payload)
    assert decoded == record


def test_offset_reconstructs_from_the_span_exactly() -> None:
    listing = _make_listing("alpha")
    without_span = _row(span=None, text="Other", target_key="libs/Main.s/Other", line=9, column=1)
    with_span = _row(span=SourceSpan(start=42, end=47, line=3, column=5))
    # Canonical order puts the absent span first: its offset is -1.
    record = AccessRecord(listing=listing, accesses={"ALPHA": (without_span, with_span)})
    decoded = decode_access_record(encode_access_record(record))
    rows = decoded.accesses["ALPHA"]
    assert rows[0].offset == -1
    assert rows[1].offset == 42


def test_length_need_not_match_the_span_width() -> None:
    listing = _make_listing("alpha")
    row = _row(span=SourceSpan(start=10, end=15, line=3, column=5), length=99)
    record = AccessRecord(listing=listing, accesses={"ALPHA": (row,)})
    decoded = decode_access_record(encode_access_record(record))
    assert decoded.accesses["ALPHA"][0].length == 99


def test_rows_with_equal_sort_keys_keep_their_relative_order() -> None:
    listing = _make_listing("alpha")
    first = _row(span=SourceSpan(start=10, end=15, line=3, column=5), state="Running")
    second = _row(span=SourceSpan(start=10, end=15, line=3, column=5), state="Stopped")
    for rows in ((first, second), (second, first)):
        record = AccessRecord(listing=listing, accesses={"ALPHA": rows})
        decoded = decode_access_record(encode_access_record(record))
        assert decoded.accesses["ALPHA"] == rows


# ---------------------------------------------------------------------------
# Strict shape: unknown and missing keys, enums, schema version
# ---------------------------------------------------------------------------


def test_codec_rejects_unknown_top_level_key() -> None:
    payload = encode_access_record(_make_record())
    payload["extra"] = True
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_record(payload)


def test_codec_rejects_unknown_unit_key() -> None:
    payload = encode_access_record(_make_record())
    _unit_payload(payload, 0)["bogus"] = 1
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_record(payload)


def test_codec_rejects_unknown_row_key() -> None:
    payload = encode_access_record(_make_record())
    _row_payload(payload, 0, 0)["bogus"] = 1
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_record(payload)


def test_codec_rejects_missing_top_level_key() -> None:
    payload = encode_access_record(_make_record())
    del payload["units"]
    with pytest.raises(JsonShapeError, match="missing required keys"):
        decode_access_record(payload)


def test_codec_rejects_missing_listing_key() -> None:
    payload = encode_access_record(_make_record())
    del payload["listing"]
    with pytest.raises(JsonShapeError, match="missing required keys"):
        decode_access_record(payload)


def test_codec_rejects_missing_row_key() -> None:
    payload = encode_access_record(_make_record())
    del _row_payload(payload, 0, 0)["owner"]
    with pytest.raises(JsonShapeError, match="missing required keys"):
        decode_access_record(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "bogus"),
        ("role", "bogus"),
        ("mode", "bogus"),
        ("origin", "bogus"),
        ("unresolved_reason", "bogus"),
    ],
)
def test_codec_rejects_bad_enum(field: str, value: str) -> None:
    payload = encode_access_record(_make_record())
    _row_payload(payload, 0, 0)[field] = value
    with pytest.raises(JsonShapeError, match="unknown"):
        decode_access_record(payload)


def test_codec_rejects_schema_version_mismatch() -> None:
    payload = encode_access_record(_make_record())
    payload["schema_version"] = ACCESS_RECORD_SCHEMA_VERSION + 1
    with pytest.raises(JsonShapeError, match="schema_version"):
        decode_access_record(payload)


def test_codec_rejects_units_out_of_ascending_order() -> None:
    payload = encode_access_record(_make_record())
    units = _as_array(payload["units"])
    units[0], units[1] = units[1], units[0]
    with pytest.raises(JsonShapeError, match="ascending unit_key"):
        decode_access_record(payload)


def test_codec_rejects_duplicate_unit_entries() -> None:
    payload = encode_access_record(_make_record())
    units = _as_array(payload["units"])
    units.append(copy.deepcopy(units[0]))
    with pytest.raises(JsonShapeError, match="ascending unit_key"):
        decode_access_record(payload)


# ---------------------------------------------------------------------------
# Row invariants
# ---------------------------------------------------------------------------


def test_codec_rejects_both_target_key_and_unresolved_reason() -> None:
    payload = encode_access_record(_make_record())
    _row_payload(payload, 0, 0)["unresolved_reason"] = "no-selected-owner"
    with pytest.raises(JsonShapeError, match="exactly one of target_key and unresolved_reason"):
        decode_access_record(payload)


def test_codec_rejects_neither_target_key_nor_unresolved_reason() -> None:
    payload = encode_access_record(_make_record())
    row_payload = _row_payload(payload, 0, 2)
    assert row_payload["target_key"] is None
    row_payload["unresolved_reason"] = None
    with pytest.raises(JsonShapeError, match="exactly one of target_key and unresolved_reason"):
        decode_access_record(payload)


def test_codec_rejects_empty_target_key() -> None:
    payload = encode_access_record(_make_record())
    _row_payload(payload, 0, 0)["target_key"] = ""
    with pytest.raises(JsonShapeError, match="target_key"):
        decode_access_record(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("line", 0),
        ("column", 0),
        ("length", -1),
    ],
)
def test_codec_rejects_out_of_range_positions(field: str, value: int) -> None:
    payload = encode_access_record(_make_record())
    _row_payload(payload, 0, 0)[field] = value
    with pytest.raises(JsonShapeError, match=field):
        decode_access_record(payload)


def test_codec_rejects_bad_span_shape() -> None:
    payload = encode_access_record(_make_record())
    span = _as_object(_row_payload(payload, 0, 0)["span"])
    span["end"] = span["start"]
    with pytest.raises(JsonShapeError, match="malformed source span"):
        decode_access_record(payload)


def test_codec_rejects_span_with_unknown_key() -> None:
    payload = encode_access_record(_make_record())
    span = _as_object(_row_payload(payload, 0, 0)["span"])
    span["bogus"] = 1
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_record(payload)


def test_codec_rejects_span_line_mismatch() -> None:
    payload = encode_access_record(_make_record())
    span = _as_object(_row_payload(payload, 0, 0)["span"])
    span["line"] = 99
    with pytest.raises(JsonShapeError, match="span line and column"):
        decode_access_record(payload)


def test_codec_rejects_span_column_mismatch() -> None:
    payload = encode_access_record(_make_record())
    row_payload = _row_payload(payload, 0, 0)
    row_payload["column"] = 99
    with pytest.raises(JsonShapeError, match="span line and column"):
        decode_access_record(payload)


# ---------------------------------------------------------------------------
# Canonical row order and dedupe uniqueness
# ---------------------------------------------------------------------------


def test_codec_rejects_rows_out_of_canonical_order() -> None:
    payload = encode_access_record(_make_record())
    rows = _as_array(_unit_payload(payload, 0)["accesses"])
    rows[0], rows[1] = rows[1], rows[0]
    with pytest.raises(JsonShapeError, match="canonical sort order"):
        decode_access_record(payload)


def test_codec_rejects_duplicate_rows() -> None:
    payload = encode_access_record(_make_record())
    rows = _as_array(_unit_payload(payload, 0)["accesses"])
    rows[1] = copy.deepcopy(rows[0])
    with pytest.raises(JsonShapeError, match="duplicate access row"):
        decode_access_record(payload)


def test_encode_refuses_rows_out_of_canonical_order() -> None:
    listing = _make_listing("alpha", "beta")
    record = AccessRecord(
        listing=listing,
        accesses={
            "ALPHA": tuple(reversed(_alpha_rows())),
            "BETA": (),
        },
    )
    with pytest.raises(ValueError, match="violate the record invariants"):
        encode_access_record(record)


def test_encode_refuses_duplicate_rows() -> None:
    listing = _make_listing("alpha")
    rows = _alpha_rows()
    record = AccessRecord(listing=listing, accesses={"ALPHA": (rows[0], rows[0])})
    with pytest.raises(ValueError, match="violate the record invariants"):
        encode_access_record(record)


def test_encode_refuses_a_row_with_neither_target_nor_reason() -> None:
    listing = _make_listing("alpha")
    row = _row(target_key=None, unresolved_reason=None)
    record = AccessRecord(listing=listing, accesses={"ALPHA": (row,)})
    with pytest.raises(ValueError, match="violate the record invariants"):
        encode_access_record(record)


# ---------------------------------------------------------------------------
# Payload key set equality with the listing
# ---------------------------------------------------------------------------


def test_record_rejects_a_payload_missing_a_listing_unit() -> None:
    listing = _make_listing("alpha", "beta")
    with pytest.raises(ValueError, match="missing"):
        AccessRecord(listing=listing, accesses={"ALPHA": _alpha_rows()})


def test_record_rejects_a_payload_with_an_extra_unit() -> None:
    listing = _make_listing("alpha", "beta")
    with pytest.raises(ValueError, match="extra"):
        AccessRecord(
            listing=listing,
            accesses={"ALPHA": _alpha_rows(), "BETA": (), "GAMMA": ()},
        )


def test_record_rejects_a_listing_with_duplicate_unit_keys() -> None:
    listing = AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=(
            _make_entry("alpha"),
            UnitAccessGateEntry(
                view_key="beta",
                unit_key="ALPHA",
                name="beta",
                mode="draft",
                source_path="/tmp/beta.s",
                source_sha256=_SHA,
                sidecar_sha256=_SHA,
                file="beta.s",
                library="libs",
                source_key="libs/beta.s",
                stem="beta",
                graphics_source=None,
                graphics_file=None,
                graphics_library=None,
                graphics_loaded=False,
                graphics_sha256=None,
            ),
        ),
        identity_views=(("ALPHA", "alpha"), ("BETA", "beta")),
    )
    with pytest.raises(ValueError, match="unique"):
        AccessRecord(listing=listing, accesses={"ALPHA": ()})


def test_codec_rejects_a_payload_missing_a_listing_unit() -> None:
    payload = encode_access_record(_make_record())
    units = _as_array(payload["units"])
    del units[1]
    with pytest.raises(JsonShapeError, match="payload keys"):
        decode_access_record(payload)


def test_codec_rejects_a_payload_with_an_extra_unit() -> None:
    payload = encode_access_record(_make_record())
    units = _as_array(payload["units"])
    units.append({"unit_key": "GAMMA", "accesses": []})
    with pytest.raises(JsonShapeError, match="payload keys"):
        decode_access_record(payload)
