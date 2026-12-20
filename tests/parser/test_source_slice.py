"""``sattline_parser.source_slice``: exact span and surrounding-line slices."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.expressions import Assignment
from sattline_parser.models.walk import walk
from sattline_parser.review import review_source_text
from sattline_parser.source_document import split_source_lines
from sattline_parser.source_slice import (
    ALL_LINES,
    SourceSliceRequest,
    SourceSliceResult,
    clamped_span_offsets,
    source_slice,
)

from .._typing_support import invalid_value, parse_picture

_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Counter: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      Counter = Counter + 1;\n"
    "ENDDEF (*BasePicture*);\n"
)


def _span(start: int, end: int) -> SourceSpan:
    return SourceSpan(start=start, end=end, line=1, column=1)


def test_zero_lines_returns_the_exact_span_substring() -> None:
    text = "alpha\r\nbeta\ngamma\rdelta"
    result = source_slice(text, _span(2, 9))

    assert result.span_text == "pha\r\nbe"
    assert result.slice_text == "pha\r\nbe"
    assert result.span_start_offset == 2
    assert result.span_end_offset == 9
    assert result.slice_start_offset == 2
    assert result.slice_end_offset == 9
    assert result.span_start_line == 1
    assert result.span_end_line == 2
    assert result.start_line == 1
    assert result.end_line == 2
    assert result.starts_at_file_start is False
    assert result.ends_at_file_end is False
    assert result.span_clamped is False
    assert result.truncated_before is False
    assert result.truncated_after is False


def test_parsed_span_round_trips_through_source_slice_and_review_rows() -> None:
    picture = parse_picture(_PROGRAM)
    assignment = next(
        event.node
        for event in walk(picture, emit_leave=True)
        if event.phase == "enter" and isinstance(event.node, Assignment)
    )
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    result = source_slice(_PROGRAM, assignment.span)
    document = review_source_text(_PROGRAM, log_failures=False)
    row = next(row for row in document.rows if row.kind == "statement" and row.name == "Counter")

    assert result.span_text == "Counter = Counter + 1"
    assert result.span_text == _PROGRAM[assignment.span.start : assignment.span.end]
    assert row.source == result.span_text
    assert row.start == result.span_start_offset
    assert row.end == result.span_end_offset
    assert row.line == assignment.span.line
    assert row.column == assignment.span.column


def test_line_context_preserves_crlf_lf_and_lone_cr() -> None:
    text = "one\r\ntwo\nthree\rfour"
    result = source_slice(text, _span(10, 12), lines=1)

    assert result.span_text == "hr"
    assert result.slice_text == "two\nthree\rfour"
    assert result.slice_start_offset == 5
    assert result.slice_end_offset == len(text)
    assert result.start_line == 2
    assert result.end_line == 4
    assert result.span_start_line == 3
    assert result.span_end_line == 3
    assert result.starts_at_file_start is False
    assert result.ends_at_file_end is True
    assert result.truncated_before is False
    assert result.truncated_after is False

    clamped = source_slice(text, _span(10, 12), lines=2)
    assert clamped.slice_text == text
    assert clamped.start_line == 1
    assert clamped.end_line == 4
    assert clamped.truncated_before is False
    assert clamped.truncated_after is True
    assert clamped.starts_at_file_start is True
    assert clamped.ends_at_file_end is True


def test_multi_line_span_includes_full_lines_before_and_after() -> None:
    text = "l1\nl2\nl3\nl4\nl5\n"
    result = source_slice(text, _span(4, 8), lines=1)

    assert result.span_text == "2\nl3"
    assert result.slice_text == "l1\nl2\nl3\nl4\n"
    assert result.span_start_line == 2
    assert result.span_end_line == 3
    assert result.start_line == 1
    assert result.end_line == 4
    assert result.starts_at_file_start is True
    assert result.ends_at_file_end is False
    assert result.truncated_before is False
    assert result.truncated_after is False

    clamped = source_slice(text, _span(4, 8), lines=2)
    assert clamped.slice_text == text
    assert clamped.start_line == 1
    assert clamped.end_line == 5
    assert clamped.truncated_before is True
    assert clamped.truncated_after is False


def test_span_ending_at_eof_uses_the_closed_trailing_lines() -> None:
    text = "a\nb\n"
    result = source_slice(text, _span(4, 4))

    assert split_source_lines(text) == ("a", "b", "")
    assert result.span_text == ""
    assert result.slice_text == ""
    assert result.span_start_line == 3
    assert result.span_end_line == 3
    assert result.start_line == 3
    assert result.end_line == 3
    assert result.ends_at_file_end is True
    assert result.span_clamped is False

    context = source_slice(text, _span(4, 4), lines=1)
    assert context.span_text == ""
    assert context.slice_text == "b\n"
    assert context.start_line == 2
    assert context.end_line == 3
    assert context.truncated_before is False
    assert context.truncated_after is True
    assert context.ends_at_file_end is True


def test_eof_span_without_trailing_newline_is_on_the_last_line() -> None:
    text = "a\nb"
    result = source_slice(text, _span(3, 3), lines=1)

    assert result.span_text == ""
    assert result.slice_text == "a\nb"
    assert result.span_start_line == 2
    assert result.span_end_line == 2
    assert result.start_line == 1
    assert result.end_line == 2
    assert result.truncated_before is False
    assert result.truncated_after is True
    assert result.ends_at_file_end is True


def test_empty_span_mid_line_keeps_its_position_and_expands_to_full_lines() -> None:
    text = "abc\ndef"
    result = source_slice(text, _span(5, 5), lines=1)

    assert result.span_text == ""
    assert result.slice_text == text
    assert result.span_start_line == 2
    assert result.span_end_line == 2
    assert result.start_line == 1
    assert result.end_line == 2
    assert result.truncated_before is False
    assert result.truncated_after is True


def test_all_lines_returns_the_whole_text_unchanged() -> None:
    text = "one\r\ntwo\nthree\rfour"
    result = source_slice(text, _span(4, 6), lines=ALL_LINES)

    assert result.span_text == text[4:6]
    assert result.slice_text == text
    assert result.slice_start_offset == 0
    assert result.slice_end_offset == len(text)
    assert result.start_line == 1
    assert result.end_line == len(split_source_lines(text))
    assert result.span_start_line == 1
    assert result.span_end_line == 2
    assert result.starts_at_file_start is True
    assert result.ends_at_file_end is True
    assert result.truncated_before is False
    assert result.truncated_after is False


def test_empty_source_slices_to_an_empty_line() -> None:
    for lines in (0, 1, ALL_LINES):
        result = source_slice("", _span(0, 0), lines=lines)
        assert result.span_text == ""
        assert result.slice_text == ""
        assert result.start_line == 1
        assert result.end_line == 1
        assert result.span_start_line == 1
        assert result.span_end_line == 1
        assert result.starts_at_file_start is True
        assert result.ends_at_file_end is True
        assert result.span_clamped is False
        requested_context = lines == 1
        assert result.truncated_before is requested_context
        assert result.truncated_after is requested_context


def test_out_of_bounds_spans_are_clamped_with_flags() -> None:
    text = "abc"

    left = source_slice(text, _span(-5, 2))
    assert left.span_text == "ab"
    assert left.span_start_offset == 0
    assert left.span_end_offset == 2
    assert left.span_clamped is True
    assert left.starts_at_file_start is True
    assert left.ends_at_file_end is False

    right = source_slice(text, _span(1, 99))
    assert right.span_text == "bc"
    assert right.span_start_offset == 1
    assert right.span_end_offset == 3
    assert right.span_clamped is True
    assert right.starts_at_file_start is False
    assert right.ends_at_file_end is True

    inverted = source_slice(text, _span(2, 1))
    assert inverted.span_text == ""
    assert inverted.span_start_offset == 2
    assert inverted.span_end_offset == 2
    assert inverted.span_clamped is True

    negative_empty = source_slice(text, _span(-2, -1))
    assert negative_empty.span_text == ""
    assert negative_empty.span_start_offset == 0
    assert negative_empty.span_end_offset == 0
    assert negative_empty.span_clamped is True

    assert clamped_span_offsets(text, _span(-5, 2)) == (0, 2)
    assert clamped_span_offsets(text, _span(1, 99)) == (1, 3)
    assert clamped_span_offsets(text, _span(2, 1)) == (2, 2)


@pytest.mark.parametrize("lines", [-1, True, False, 1.5, "ALL", "full", "", None])
def test_invalid_lines_values_raise_value_error(lines: object) -> None:
    with pytest.raises(ValueError, match="lines must be"):
        source_slice("abc", _span(0, 1), lines=invalid_value(lines))
    with pytest.raises(ValueError, match="lines must be"):
        SourceSliceRequest(source_text="abc", span=_span(0, 1), lines=invalid_value(lines))


def test_request_and_result_are_immutable() -> None:
    request = SourceSliceRequest(source_text="abc", span=_span(0, 1), lines=1)
    result = source_slice(request.source_text, request.span, lines=request.lines)

    assert isinstance(result, SourceSliceResult)
    with pytest.raises(FrozenInstanceError):
        invalid_value(request).lines = 0
    with pytest.raises(FrozenInstanceError):
        invalid_value(result).slice_text = "x"
