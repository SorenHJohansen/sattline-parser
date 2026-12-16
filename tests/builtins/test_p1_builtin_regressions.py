"""Focused regressions for builtin string and catalogue remediation items."""

from __future__ import annotations

from sattline_parser.builtins import (
    BUILTIN_DECLARED_DATATYPE_NAMES,
    BUILTIN_FUNCTIONS,
    BUILTIN_RECORD_SPECS,
)
from sattline_parser.builtins.records import SYSTEM_DATATYPE_NAMES
from sattline_parser.builtins.strings import (
    STRING_STATUS_INVALID,
    STRING_STATUS_SUCCESS,
    StringValue,
    real_to_string,
    string_match,
    string_to_integer,
    string_to_real,
)
from sattline_parser.validation.builtins import builtin_datatype_typo


def test_string_match_handles_pathological_stars() -> None:
    pattern = "*a" * 30 + "b"
    searched = "a" * 100

    outcome = string_match(
        StringValue(text=pattern, capacity=140),
        StringValue(text=searched, capacity=140),
        True,
    )

    assert outcome.result is False
    assert outcome.status_code == STRING_STATUS_SUCCESS


def test_string_match_keeps_match_cursor_semantics() -> None:
    matched = string_match(
        StringValue(text="b*", capacity=4),
        StringValue(text="xxbcdyy", cursor=3, capacity=10),
        True,
    )
    assert matched.result is True
    searchstring = matched.state("Searchstring")
    assert searchstring is not None
    assert searchstring.cursor == 8

    empty = string_match(
        StringValue(text="*", capacity=2),
        StringValue(text="a", cursor=2, capacity=4),
        True,
    )
    assert empty.result is True


def test_string_to_numeric_bounds_digits_before_conversion() -> None:
    huge_integer = string_to_integer(StringValue(text="9" * 5000, capacity=5000))
    assert huge_integer.status_code == STRING_STATUS_INVALID
    assert huge_integer.result == 0

    above_real_max = string_to_real(StringValue(text="1e39", capacity=8))
    assert above_real_max.status_code == STRING_STATUS_INVALID
    assert above_real_max.result == 0.0

    in_range = string_to_real(StringValue(text="1.5e38", capacity=10))
    assert in_range.status_code == STRING_STATUS_SUCCESS
    assert in_range.result == 1.5e38


def test_real_to_string_accepts_the_documented_fraction_argument() -> None:
    outcome = real_to_string(StringValue(capacity=10), 1.5, 0, 1)
    assert outcome.status_code == STRING_STATUS_SUCCESS
    assert outcome.state("String") == StringValue(text="1.5", cursor=4, capacity=10)

    invalid_width = real_to_string(StringValue(capacity=10), 1.5, 999, 1)
    assert invalid_width.status_code == STRING_STATUS_INVALID


def test_builtin_declared_names_include_system_datatypes() -> None:
    for name in ("AnyType", "TextFile", "Window"):
        assert name in SYSTEM_DATATYPE_NAMES
        assert name in BUILTIN_DECLARED_DATATYPE_NAMES


def test_builtin_record_and_system_names_are_typo_candidates() -> None:
    assert builtin_datatype_typo("BooleanSignl") == "BooleanSignal"
    assert builtin_datatype_typo("AnyTyp") == "AnyType"
    assert builtin_datatype_typo("TextFil") == "TextFile"
    assert builtin_datatype_typo("Windw") == "Window"


def test_builtin_record_and_catalogue_transcriptions_have_no_duplicate_names() -> None:
    pres_formats = [name for name, _datatype in BUILTIN_RECORD_SPECS["PresFormatsType"]]
    assert "EventLogPrint" in pres_formats
    assert "EventLogPrin" not in pres_formats

    copyjournal = BUILTIN_FUNCTIONS["copyjournal"]
    parameter_names = [parameter.name for parameter in copyjournal.parameters]
    assert len(parameter_names) == len(set(parameter_names))
