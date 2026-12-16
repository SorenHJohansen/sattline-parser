"""Focused coverage tests for numeric string conversion bounds and wildcard paths."""

from __future__ import annotations

from sattline_parser.builtins.strings import (
    STRING_STATUS_INVALID,
    STRING_STATUS_SUCCESS,
    StringValue,
    string_match,
    string_to_integer,
    string_to_real,
)


def test_string_to_real_rejects_a_mantissa_with_more_than_400_significant_digits() -> None:
    text = "1" * 401
    result = string_to_real(StringValue(text=text, cursor=1, capacity=500))

    assert result.status_code == STRING_STATUS_INVALID
    assert result.result == 0.0


def test_string_to_integer_rejects_a_ten_digit_value_outside_int32() -> None:
    result = string_to_integer(StringValue(text="9999999999", cursor=1, capacity=12))

    assert result.status_code == STRING_STATUS_INVALID
    assert result.result == 0


def test_string_match_wildcard_pattern_crosses_and_fails_segments() -> None:
    pattern = StringValue(text="a*b", cursor=1, capacity=8)
    matched = string_match(pattern, StringValue(text="xxaxxbyy", cursor=1, capacity=10), True)
    assert matched.result is True
    assert matched.status_code == STRING_STATUS_SUCCESS

    missed = string_match(pattern, StringValue(text="xxaxxc", cursor=1, capacity=10), True)
    assert missed.result is False
    assert missed.status_code == STRING_STATUS_SUCCESS
