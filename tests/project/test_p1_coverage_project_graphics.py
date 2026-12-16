"""Focused coverage tests for graphics companion scanning and cursor reads."""

from __future__ import annotations

import pytest

from sattline_parser.models.ast_model import ScalarDatatype
from sattline_parser.project import (
    GraphicsCursor,
    GraphicsCursorError,
    GraphicsMessage,
    parse_graphics_bindings_text,
    parse_graphics_literal_payload,
)
from sattline_parser.project import graphics_bindings as bindings
from sattline_parser.project import graphics_parsing as parsing


def test_bounded_literal_helpers_cover_invalid_and_oversized_tokens() -> None:
    assert bindings._bounded_integer("not-a-number") is None
    assert bindings._bounded_real("not-a-number") is None
    assert bindings._bounded_integer("1" * 65) is None
    assert bindings._bounded_real("1" * 65) is None
    assert parse_graphics_literal_payload("1" * 65, ScalarDatatype.REAL) == (None, "unparsed")


def test_invalid_declared_length_tokens_are_reported_everywhere() -> None:
    long_token = "1" * 65
    row = f" Var 0 {long_token} x"
    match = bindings.BINDING_LINE_RE.search(row)
    assert match is not None
    binding, match_messages = bindings.parse_graphics_binding_match(
        row,
        line=1,
        match=match,
        line_start_offset=0,
    )
    assert binding is None
    assert len(match_messages) == 1
    assert match_messages[0].severity == "error"
    assert "invalid binding payload length" in match_messages[0].message

    line_bindings, line_messages = bindings.parse_graphics_binding_line(row, line=1, line_start_offset=0)
    assert line_bindings == ()
    assert len(line_messages) == 1
    assert "invalid binding payload length" in line_messages[0].message

    text_bindings, text_messages = parse_graphics_bindings_text(row + "\n")
    assert text_bindings == ()
    assert len(text_messages) == 1
    assert "invalid binding payload length" in text_messages[0].message

    assert bindings._parse_declared_length("not-a-number") is None


def test_payload_overflow_and_limit_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    overflow_row = " Var 0 99 x"
    line_bindings, line_messages = bindings.parse_graphics_binding_line(overflow_row, line=1)
    assert line_bindings == ()
    assert len(line_messages) == 1
    assert "exceeds the 1 available bytes" in line_messages[0].message

    monkeypatch.setattr(bindings, "MAX_GRAPHICS_BINDING_PAYLOAD_BYTES", 10)
    row = " Var 0 11 " + "x" * 11
    match = bindings.BINDING_LINE_RE.search(row)
    assert match is not None
    binding, match_messages = bindings.parse_graphics_binding_match(row, line=1, match=match)
    assert binding is None
    assert len(match_messages) == 1
    assert "10 byte limit" in match_messages[0].message

    limited_bindings, limited_messages = bindings.parse_graphics_binding_line(row, line=1)
    assert limited_bindings == ()
    assert len(limited_messages) == 1
    assert "10 byte limit" in limited_messages[0].message

    text_bindings, text_messages = parse_graphics_bindings_text(row + "\n")
    assert text_bindings == ()
    assert len(text_messages) == 1
    assert "10 byte limit" in text_messages[0].message


def test_append_message_stops_at_the_message_limit() -> None:
    messages = [
        GraphicsMessage(severity="error", message="existing", line=1, column=1)
        for _ in range(bindings.MAX_GRAPHICS_MESSAGES_PER_TEXT)
    ]
    extra = GraphicsMessage(severity="error", message="extra", line=2, column=1)
    bindings._append_message(messages, extra)
    assert len(messages) == bindings.MAX_GRAPHICS_MESSAGES_PER_TEXT
    assert messages[-1].message == "existing"


def test_cursor_reports_conversion_failures_for_unicode_digits() -> None:
    with pytest.raises(GraphicsCursorError, match="integer token is out of range"):
        GraphicsCursor("²").read_int()
    with pytest.raises(GraphicsCursorError, match="real token is out of range"):
        GraphicsCursor("²").read_real()


def test_history_group_size_rejects_a_digit_that_is_not_an_integer() -> None:
    assert parsing._is_history_group_size("²") is False
    assert parsing._is_history_group_size("1") is True
