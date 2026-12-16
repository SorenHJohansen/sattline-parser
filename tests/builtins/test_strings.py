"""Tests for string value facts and the confirmed core string operation table."""

from __future__ import annotations

import pytest

from sattline_parser.builtins.strings import (
    ASCII_MAX,
    ASCII_MIN,
    CORE_STRING_OPERATIONS,
    STRING_CAPACITIES,
    STRING_STATUS_INVALID,
    STRING_STATUS_RANGE,
    STRING_STATUS_SUCCESS,
    STRING_STATUS_TRUNCATED,
    StringOperationKind,
    StringValue,
    _lower_case_cp1252,
    clear_string,
    concatenate,
    copy_string,
    cp1252_byte_length,
    cp1252_decode,
    cp1252_encode,
    cut_string,
    equal_strings,
    extract_string,
    get_ascii,
    get_string_operation,
    get_string_pos,
    insert_ascii,
    insert_string,
    integer_to_string,
    max_string_length,
    national_lowercase,
    national_uppercase,
    put_blanks,
    real_to_string,
    set_string_pos,
    string_capacity,
    string_length,
    string_match,
    string_to_integer,
    string_to_real,
)


def test_capacities_match_the_confirmed_native_string_defaults() -> None:
    assert dict(STRING_CAPACITIES) == {
        "String": 40,
        "IdentString": 10,
        "TagString": 30,
        "LineString": 80,
        "MaxString": 140,
    }
    assert string_capacity("identstring") == 10
    assert string_capacity("MAXSTRING") == 140
    assert string_capacity("Integer") is None


def test_cp1252_length_counts_single_byte_mappings() -> None:
    assert cp1252_byte_length("abc") == 3
    assert cp1252_byte_length("€é") == 2
    assert cp1252_encode("A") == b"A"
    assert cp1252_decode(b"\x80") == "€"


def test_string_value_validates_capacity_length_and_cursor() -> None:
    value = StringValue.for_datatype("IdentString", text="abc")
    assert value.capacity == 10
    assert value.byte_length == 3
    assert value.length == 3
    assert value.max_position == 11
    assert value.encode() == b"abc"
    assert value.with_bytes(b"xy", cursor=2) == StringValue(text="xy", cursor=2, capacity=10)
    with pytest.raises(ValueError, match="capacity"):
        StringValue(capacity=-1)
    with pytest.raises(ValueError, match="exceeds its capacity"):
        StringValue(text="12345", capacity=4)
    with pytest.raises(ValueError, match="cursor"):
        StringValue(cursor=0, capacity=4)
    with pytest.raises(ValueError, match="native string"):
        StringValue.for_datatype("Integer")


def test_position_get_set_rules() -> None:
    value = StringValue(text="abc", cursor=2, capacity=4)
    got = get_string_pos(value)
    assert got.result == 2
    assert got.status is None
    assert got.status_code is None
    assert got.effects == ()

    moved = set_string_pos(value, 5)
    assert moved.status_code == STRING_STATUS_SUCCESS
    assert moved.state("String") == StringValue(text="abc", cursor=5, capacity=4)

    invalid = set_string_pos(value, 6)
    assert invalid.status_code == STRING_STATUS_RANGE == -70
    assert invalid.state("String") == value

    zero = set_string_pos(value, 0)
    assert zero.status_code == STRING_STATUS_INVALID
    assert zero.state("String") == value
    assert set_string_pos(value, 1).state("STRING") is not None
    assert set_string_pos(value, 1).state("Other") is None
    assert got.state("String") is None


def test_position_limit_caps_capacity_plus_one() -> None:
    huge = StringValue(capacity=65000)
    assert set_string_pos(huge, 65000).status_code == STRING_STATUS_SUCCESS
    assert set_string_pos(huge, 65001).status_code == STRING_STATUS_INVALID


def test_length_capacity_clear_and_cursor_preservation() -> None:
    value = StringValue(text="Aé", cursor=2, capacity=40)
    length = string_length(value)
    capacity = max_string_length(value)
    assert (length.result, length.status) == (2, None)
    assert (capacity.result, capacity.status) == (40, None)
    cleared = set_string_pos(value, 2)
    assert cleared.state("String") is not None
    cleared_out = get_string_pos(value)
    assert cleared_out.result == 2

    result = clear_string(value)
    assert result.status is None
    assert result.state("String") == StringValue(text="", cursor=1, capacity=40)


def test_get_ascii_reads_advances_and_reports_error() -> None:
    value = StringValue(text="AB", cursor=1, capacity=4)
    first = get_ascii(value)
    assert (first.result, first.status_code) == (ord("A"), STRING_STATUS_SUCCESS)
    assert first.state("Str") == StringValue(text="AB", cursor=2, capacity=4)

    at_end_of_text = StringValue(text="AB", cursor=3, capacity=4)
    padding = get_ascii(at_end_of_text)
    assert (padding.result, padding.status_code) == (32, STRING_STATUS_SUCCESS)
    assert padding.state("Str") == StringValue(text="AB", cursor=4, capacity=4)

    at_capacity = StringValue(text="ABCD", cursor=4, capacity=4)
    stayed = get_ascii(at_capacity)
    assert (stayed.result, stayed.status_code) == (ord("D"), STRING_STATUS_SUCCESS)
    assert stayed.state("Str") == at_capacity

    out_of_range = StringValue(text="ABCD", cursor=5, capacity=4)
    failed = get_ascii(out_of_range)
    assert (failed.result, failed.status_code) == (32, STRING_STATUS_INVALID)
    assert failed.state("Str") == out_of_range


def test_insert_ascii_shifts_pads_truncates_and_reports_errors() -> None:
    value = StringValue(text="AC", cursor=2, capacity=4)
    shifted = insert_ascii(value, ord("B"))
    assert shifted.status_code == STRING_STATUS_SUCCESS
    assert shifted.state("Str") == StringValue(text="ABC", cursor=3, capacity=4)

    padded = insert_ascii(StringValue(cursor=4, capacity=4), ord("X"))
    assert padded.status_code == STRING_STATUS_SUCCESS
    assert padded.state("Str") == StringValue(text="   X", cursor=4, capacity=4)

    truncated = insert_ascii(StringValue(text="ABCD", cursor=2, capacity=4), ord("X"))
    assert truncated.status_code == STRING_STATUS_TRUNCATED
    assert truncated.state("Str") == StringValue(text="AXBC", cursor=3, capacity=4)

    bad = insert_ascii(StringValue(text="A", cursor=1, capacity=2), ASCII_MAX + 1)
    assert bad.status_code == STRING_STATUS_INVALID
    assert bad.state("Str") == StringValue(text="A", cursor=2, capacity=2)
    at_max = StringValue(text="AB", cursor=3, capacity=2)
    assert at_max.cursor == at_max.max_position
    bad_at_max = insert_ascii(at_max, ASCII_MAX + 1)
    assert bad_at_max.status_code == STRING_STATUS_INVALID
    assert bad_at_max.state("Str") == at_max
    assert ASCII_MIN == 0

    full = insert_ascii(StringValue(text="AB", cursor=3, capacity=2), ord("X"))
    assert full.status_code == STRING_STATUS_INVALID
    assert full.state("Str") == StringValue(text="AB", cursor=3, capacity=2)


def test_put_blanks_rejects_before_edit_and_pads_zero_count() -> None:
    value = StringValue(text="AB", cursor=2, capacity=4)
    inserted = put_blanks(value, 2)
    assert inserted.status_code == STRING_STATUS_SUCCESS
    assert inserted.state("String") == StringValue(text="A  B", cursor=4, capacity=4)

    zero_pad = put_blanks(StringValue(text="A", cursor=4, capacity=6), 0)
    assert zero_pad.status_code == STRING_STATUS_SUCCESS
    assert zero_pad.state("String") == StringValue(text="A  ", cursor=4, capacity=6)

    negative = put_blanks(value, -1)
    assert negative.status_code == STRING_STATUS_INVALID
    assert negative.state("String") == value

    overflow = put_blanks(value, 3)
    assert overflow.status_code == STRING_STATUS_INVALID
    assert overflow.state("String") == value


def test_insert_string_preserves_source_and_handles_truncation() -> None:
    destination = StringValue(text="BD", cursor=2, capacity=4)
    source = StringValue(text="AC", cursor=2, capacity=4)
    inserted = insert_string(destination, source, 1)
    assert inserted.status_code == STRING_STATUS_SUCCESS
    assert inserted.state("String") == StringValue(text="BAD", cursor=3, capacity=4)
    assert source.cursor == 2
    # Source cursor is preserved because no effect is reported for String2.

    truncated = insert_string(StringValue(text="AB", cursor=2, capacity=3), source, 2)
    assert truncated.status_code == STRING_STATUS_TRUNCATED
    assert truncated.state("String") == StringValue(text="AAC", cursor=2, capacity=3)

    invalid = insert_string(destination, source, -1)
    assert invalid.status_code == STRING_STATUS_INVALID
    assert invalid.state("String") == destination


def test_cut_string_shifts_keeps_position_and_checks_range() -> None:
    value = StringValue(text="ABCD", cursor=2, capacity=4)
    cut = cut_string(value, 2)
    assert cut.status_code == STRING_STATUS_SUCCESS
    assert cut.state("String") == StringValue(text="AD", cursor=2, capacity=4)

    at_end = StringValue(text="AB", cursor=3, capacity=4)
    zero = cut_string(at_end, 0)
    assert zero.status_code == STRING_STATUS_SUCCESS
    assert zero.state("String") == at_end

    too_many = cut_string(at_end, 1)
    assert too_many.status_code == STRING_STATUS_INVALID
    assert too_many.state("String") == at_end

    negative = cut_string(value, -1)
    assert negative.status_code == STRING_STATUS_INVALID
    assert negative.state("String") == value


def test_extract_string_replaces_destination_and_preserves_source_cursor() -> None:
    source = StringValue(text="ABCD", cursor=2, capacity=4)
    destination = StringValue(text="old", cursor=2, capacity=3)
    extracted = extract_string(destination, source, 2)
    assert extracted.status_code == STRING_STATUS_SUCCESS
    assert extracted.state("String") == StringValue(text="BC", cursor=1, capacity=3)
    assert source.cursor == 2

    negative = extract_string(destination, source, -1)
    assert negative.status_code == STRING_STATUS_INVALID
    assert negative.state("String") == destination

    oversize = extract_string(destination, source, 4)
    assert oversize.status_code == STRING_STATUS_INVALID
    assert oversize.state("String") == destination

    short_source = StringValue(text="ABCD", cursor=3, capacity=4)
    beyond_source = extract_string(destination, short_source, 3)
    assert beyond_source.status_code == STRING_STATUS_INVALID
    assert beyond_source.state("String") == destination


def test_copy_string_fits_or_truncates_and_resets_destination_cursor() -> None:
    source = StringValue(text="ABCD", cursor=3, capacity=8)
    destination = StringValue(text="x", cursor=2, capacity=3)
    overflow = copy_string(source, destination)
    assert overflow.status_code == STRING_STATUS_TRUNCATED
    assert overflow.state("Destination") == StringValue(text="ABC", cursor=1, capacity=3)
    assert source.cursor == 3

    fits = copy_string(StringValue(text="AB", cursor=2, capacity=4), destination)
    assert fits.status_code == STRING_STATUS_SUCCESS
    assert fits.state("Destination") == StringValue(text="AB", cursor=1, capacity=3)


def test_concatenate_reads_cursors_writes_prefix_and_truncates() -> None:
    first = StringValue(text="ABCD", cursor=3, capacity=8)
    second = StringValue(text="WXYZ", cursor=2, capacity=8)
    result = StringValue(text="P", cursor=4, capacity=10)
    combined = concatenate(first, second, result)
    assert combined.status_code == STRING_STATUS_SUCCESS
    assert combined.state("Result") == StringValue(text="P  CDXYZ", cursor=9, capacity=10)

    truncated = concatenate(
        StringValue(text="ABCD", cursor=1, capacity=8),
        StringValue(text="EFGH", cursor=1, capacity=8),
        StringValue(cursor=1, capacity=4),
    )
    assert truncated.status_code == STRING_STATUS_TRUNCATED
    assert truncated.state("Result") == StringValue(text="ABCD", cursor=5, capacity=4)


def test_numeric_to_string_width_bounds_and_cursor_advance() -> None:
    destination = StringValue(capacity=8)
    unpadded = integer_to_string(destination, 42, 0)
    assert unpadded.status_code == STRING_STATUS_SUCCESS
    assert unpadded.state("String") == StringValue(text="42", cursor=3, capacity=8)

    padded = integer_to_string(StringValue(capacity=8), 7, 3)
    assert padded.state("String") == StringValue(text="  7", cursor=4, capacity=8)

    invalid_width = integer_to_string(destination, 1, -1)
    assert invalid_width.status_code == STRING_STATUS_INVALID
    assert invalid_width.state("String") == destination

    overflow = integer_to_string(StringValue(capacity=1), 1234, 0)
    assert overflow.status_code == STRING_STATUS_INVALID
    assert overflow.state("String") == StringValue(text="", cursor=1, capacity=1)

    real = real_to_string(StringValue(capacity=10), 1.5, 0, 1)
    assert real.status_code == STRING_STATUS_SUCCESS
    assert real.state("String") == StringValue(text="1.5", cursor=4, capacity=10)
    bad_real = real_to_string(StringValue(capacity=10), 1.5, 999, 1)
    assert bad_real.status_code == STRING_STATUS_INVALID


def test_string_to_numeric_commits_cursor_and_reports_errors() -> None:
    value = StringValue(text="+42tail", cursor=1, capacity=12)
    integer = string_to_integer(value)
    assert (integer.result, integer.status_code) == (42, STRING_STATUS_SUCCESS)
    assert integer.state("String") == StringValue(text="+42tail", cursor=4, capacity=12)

    real = string_to_real(StringValue(text="-3.5x", cursor=1, capacity=12))
    assert (real.result, real.status_code) == (-3.5, STRING_STATUS_SUCCESS)
    assert real.state("String") == StringValue(text="-3.5x", cursor=5, capacity=12)

    failed = string_to_integer(StringValue(text="x1", cursor=1, capacity=4))
    assert (failed.result, failed.status_code) == (0, STRING_STATUS_INVALID)
    assert failed.state("String") == StringValue(text="x1", cursor=1, capacity=4)

    overflow = string_to_integer(StringValue(text="999999999999999999999", cursor=1, capacity=30))
    assert overflow.status_code == STRING_STATUS_INVALID
    assert overflow.result == 0

    empty = string_to_real(StringValue(cursor=1, capacity=4))
    assert empty.status_code == STRING_STATUS_INVALID
    assert empty.result == 0.0

    nonfinite = string_to_real(StringValue(text="1e999", cursor=1, capacity=8))
    assert nonfinite.status_code == STRING_STATUS_INVALID

    at_end = string_to_integer(StringValue(text="1", cursor=2, capacity=4))
    assert at_end.status_code == STRING_STATUS_INVALID


def test_string_to_numeric_at_end_has_no_remaining_text() -> None:
    value = StringValue(text="", cursor=1, capacity=4)
    result = string_to_integer(value)
    assert result.status_code == STRING_STATUS_INVALID


def test_string_match_wildcard_updates_search_cursor() -> None:
    pattern = StringValue(text="b*", cursor=1, capacity=4)
    search = StringValue(text="xxbcdyy", cursor=3, capacity=10)
    matched = string_match(pattern, search, True)
    assert (matched.result, matched.status_code) == (True, STRING_STATUS_SUCCESS)
    assert matched.state("Searchstring") == StringValue(text="xxbcdyy", cursor=8, capacity=10)

    case_insensitive = string_match(
        StringValue(text="B*", capacity=4),
        StringValue(text="abcd", capacity=8),
        False,
    )
    assert case_insensitive.result is True
    assert case_insensitive.state("Searchstring") == StringValue(text="abcd", cursor=5, capacity=8)

    no_match = string_match(pattern, StringValue(text="ac", capacity=8), True)
    assert (no_match.result, no_match.status_code) == (False, STRING_STATUS_SUCCESS)
    assert no_match.state("Searchstring") == StringValue(text="ac", capacity=8)

    at_end = string_match(
        StringValue(text="*", capacity=2),
        StringValue(text="a", cursor=2, capacity=4),
        True,
    )
    assert at_end.result is True

    oversized = string_match(
        StringValue(text="a" * 141, capacity=141),
        StringValue(text="a", capacity=4),
        True,
    )
    assert oversized.status_code == STRING_STATUS_INVALID
    assert oversized.result is False


def test_equal_strings_full_bytes_and_case_folding_preserve_cursors() -> None:
    left = StringValue(text="Straße", cursor=2, capacity=10)
    right = StringValue(text="Straße", cursor=3, capacity=10)
    equal = equal_strings(left, right, True)
    assert equal.result is True
    assert equal.status is None
    assert equal.effects == ()

    assert equal_strings(StringValue(text="ABC", capacity=4), StringValue(text="abc", capacity=4), True).result is False
    assert equal_strings(StringValue(text="ABC", capacity=4), StringValue(text="abc", capacity=4), False).result is True
    assert equal_strings(StringValue(text="ÄÖ", capacity=4), StringValue(text="äö", capacity=4), False).result is True


def test_cp1252_lowercase_mapping_covers_each_byte_family() -> None:
    assert _lower_case_cp1252("AZ") == "az"
    assert _lower_case_cp1252("ŠŒŸ") == "šœÿ"
    assert _lower_case_cp1252("ÀÞ") == "àþ"
    assert _lower_case_cp1252("é") == "é"


def test_national_case_conversion_checks_nation_code_and_truncates() -> None:
    source = StringValue(text="AbcDe", cursor=3, capacity=8)
    destination = StringValue(text="old", cursor=2, capacity=5)
    lowered = national_lowercase(source, destination, 0)
    assert lowered.status_code == STRING_STATUS_SUCCESS
    assert lowered.state("DestinationString") == StringValue(text="cde", cursor=3, capacity=5)
    assert source.cursor == 3

    upper = national_uppercase(source, destination, 0)
    assert upper.state("DestinationString") == StringValue(text="CDE", cursor=3, capacity=5)

    small = StringValue(capacity=2)
    truncated = national_uppercase(StringValue(text="ABCD", cursor=1, capacity=4), small, 0)
    assert truncated.status_code == STRING_STATUS_TRUNCATED
    assert truncated.state("DestinationString") == StringValue(text="AB", cursor=1, capacity=2)

    at_end = national_lowercase(StringValue(text="A", cursor=2, capacity=2), destination, 0)
    assert at_end.status_code == STRING_STATUS_SUCCESS
    assert at_end.state("DestinationString") == StringValue(text="", cursor=1, capacity=5)

    invalid = national_lowercase(source, destination, -1)
    assert invalid.status_code == STRING_STATUS_INVALID
    assert invalid.state("DestinationString") == destination


def test_core_operation_table_has_separate_status_and_effect_facts() -> None:
    assert len(CORE_STRING_OPERATIONS) == len({spec.name for spec in CORE_STRING_OPERATIONS})
    spec = get_string_operation("SetStringPos")
    assert spec is not None
    assert spec.operation is StringOperationKind.POSITION_SET
    assert spec.kind == "procedure"
    assert spec.statuses == (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID)
    assert spec.status_parameter == "Status"
    assert spec.arguments[0].effects == ("reads_cursor", "writes_cursor")
    assert spec.arguments[2].effects == ("writes_status",)

    alias = get_string_operation("EqualString")
    assert alias is not None and alias.name == "equalstrings"
    assert get_string_operation("NotAStringOperation") is None

    # Unknown conversions and partial operations stay outside the confirmed table.
    assert get_string_operation("OctalStringToInteger") is None
    assert get_string_operation("DurationToString") is None
