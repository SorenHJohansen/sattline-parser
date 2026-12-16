"""Regression tests for release-audit string byte handling."""

from __future__ import annotations

from sattline_parser.builtins.strings import (
    STRING_STATUS_INVALID,
    STRING_STATUS_SUCCESS,
    StringValue,
    insert_ascii,
)

UNSUPPORTED_CP1252_BYTES = frozenset({0x81, 0x8D, 0x8F, 0x90, 0x9D})


def test_insert_ascii_handles_every_byte_without_leaking_decoder_errors() -> None:
    original = StringValue(text="A", cursor=2, capacity=4)

    for code in range(256):
        outcome = insert_ascii(original, code)

        assert outcome.operation == "insert_ascii"
        if code in UNSUPPORTED_CP1252_BYTES:
            assert outcome.is_unsupported_ascii_byte is True
            assert outcome.unsupported_ascii_code == code
            assert outcome.status_code == STRING_STATUS_INVALID
            assert outcome.status_code != STRING_STATUS_SUCCESS
            assert outcome.state("Str") == original
            assert outcome.state("Str") == StringValue(text="A", cursor=2, capacity=4)
            continue

        assert outcome.is_unsupported_ascii_byte is False
        assert outcome.unsupported_ascii_code is None
        assert outcome.status_code == STRING_STATUS_SUCCESS
        expected_text = "A" + bytes((code,)).decode("cp1252")
        assert outcome.state("Str") == StringValue(text=expected_text, cursor=3, capacity=4)


def test_insert_ascii_unsupported_byte_preserves_cursor_and_text_when_full() -> None:
    original = StringValue(text="ABCD", cursor=2, capacity=4)

    for code in sorted(UNSUPPORTED_CP1252_BYTES):
        outcome = insert_ascii(original, code)

        assert outcome.is_unsupported_ascii_byte is True
        assert outcome.unsupported_ascii_code == code
        assert outcome.status_code == STRING_STATUS_INVALID
        assert outcome.state("Str") == original
