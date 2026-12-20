"""Exact source slices with optional surrounding source lines.

A :class:`~sattline_parser.models.ast_model.SourceSpan` names a half-open
``[start, end)`` range in the original text whose coordinates the parser used.
This module turns a source text and a span into an immutable request/result
pair: the exact span substring and, optionally, the surrounding source lines.
The text is never normalized and no ellipsis is inserted. A requested line
context keeps every original line ending and is clamped to the file bounds.
Line breaks follow the package-wide rule: CRLF, LF, or a lone CR. A trailing
terminator produces a final empty line, exactly like
:func:`sattline_parser.source_document.split_source_lines`.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Final, Literal

from sattline_parser.models.ast_model import SourceSpan

__all__ = [
    "ALL_LINES",
    "SourceSliceRequest",
    "SourceSliceResult",
    "clamped_span_offsets",
    "source_slice",
]

#: The ``lines`` choice that returns the whole source text.
ALL_LINES: Final[Literal["all"]] = "all"

#: One line break: CRLF, LF, or a lone CR, matching ``split_source_lines``.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True, slots=True)
class _LineBounds:
    """One line's half-open range, including its terminator when present."""

    start: int
    end: int


def clamped_span_offsets(source_text: str, span: SourceSpan) -> tuple[int, int]:
    """Return the in-bounds ``(start, end)`` offsets of *span* in *source_text*.

    A negative start clamps to ``0``, an end past the text clamps to its length,
    and an end before the clamped start collapses to a zero-width range at the
    start, preserving the slice rule review rows have always used.
    """
    start = min(max(span.start, 0), len(source_text))
    end = min(max(span.end, start), len(source_text))
    return start, end


def _validate_lines(lines: object) -> int | Literal["all"]:
    if lines == ALL_LINES:
        return ALL_LINES
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < 0:
        raise ValueError(f"lines must be 0, a nonnegative integer, or {ALL_LINES!r}; got {lines!r}")
    return lines


@dataclass(frozen=True, slots=True)
class SourceSliceRequest:
    """One immutable slice request over *source_text* at *span*.

    ``lines`` is ``0`` for the exact span substring, a nonnegative integer
    ``N`` to include ``N`` full lines before and after the lines containing the
    span, or :data:`ALL_LINES` for the whole source text.
    """

    source_text: str
    span: SourceSpan
    lines: int | Literal["all"] = 0

    def __post_init__(self) -> None:
        _validate_lines(self.lines)


@dataclass(frozen=True, slots=True)
class SourceSliceResult:
    """One immutable slice result with line bounds and boundary flags.

    ``start_line`` and ``end_line`` are the one-based bounds of the returned
    slice. ``span_start_line`` and ``span_end_line`` are the one-based bounds of
    the lines containing the span. All offsets are character offsets into the
    original source text. ``truncated_before`` and ``truncated_after`` record
    that a requested line context was clamped at the corresponding file
    boundary. ``starts_at_file_start`` and ``ends_at_file_end`` record where
    the returned slice itself sits. ``span_clamped`` records that the span
    offsets were outside the source text and had to be clamped.
    """

    span_text: str
    slice_text: str
    start_line: int
    end_line: int
    span_start_line: int
    span_end_line: int
    slice_start_offset: int
    slice_end_offset: int
    span_start_offset: int
    span_end_offset: int
    starts_at_file_start: bool
    ends_at_file_end: bool
    span_clamped: bool
    truncated_before: bool
    truncated_after: bool


def _line_bounds(text: str) -> tuple[_LineBounds, ...]:
    bounds: list[_LineBounds] = []
    line_start = 0
    for match in _LINE_BREAK_RE.finditer(text):
        bounds.append(_LineBounds(line_start, match.end()))
        line_start = match.end()
    bounds.append(_LineBounds(line_start, len(text)))
    return tuple(bounds)


def _line_index(starts: tuple[int, ...], offset: int) -> int:
    return bisect_right(starts, offset) - 1


def source_slice(
    source_text: str,
    span: SourceSpan,
    *,
    lines: int | Literal["all"] = 0,
) -> SourceSliceResult:
    """Slice *source_text* at *span* with optional surrounding source lines.

    ``lines=0`` returns the exact span substring. A nonnegative integer ``N``
    includes ``N`` full lines before and after the lines containing the span,
    preserving every original line ending and clamping to the file bounds.
    ``lines=ALL_LINES`` returns the whole source text. An invalid ``lines``
    value raises :class:`ValueError`.
    """
    request = SourceSliceRequest(source_text=source_text, span=span, lines=lines)
    text = request.source_text
    selected_lines = _validate_lines(request.lines)
    span_start, span_end = clamped_span_offsets(text, request.span)
    span_text = text[span_start:span_end]

    bounds = _line_bounds(text)
    starts = tuple(bound.start for bound in bounds)
    span_start_index = _line_index(starts, span_start)
    span_end_index = _line_index(starts, span_end - 1) if span_end > span_start else span_start_index

    truncated_before = False
    truncated_after = False
    if selected_lines == ALL_LINES:
        slice_start = 0
        slice_end = len(text)
        slice_start_index = 0
        slice_end_index = len(bounds) - 1
    elif selected_lines == 0:
        slice_start = span_start
        slice_end = span_end
        slice_start_index = span_start_index
        slice_end_index = span_end_index
    else:
        requested_start = span_start_index - selected_lines
        requested_end = span_end_index + selected_lines
        truncated_before = requested_start < 0
        truncated_after = requested_end >= len(bounds)
        slice_start_index = max(0, requested_start)
        slice_end_index = min(len(bounds) - 1, requested_end)
        slice_start = bounds[slice_start_index].start
        slice_end = bounds[slice_end_index].end

    return SourceSliceResult(
        span_text=span_text,
        slice_text=text[slice_start:slice_end],
        start_line=slice_start_index + 1,
        end_line=slice_end_index + 1,
        span_start_line=span_start_index + 1,
        span_end_line=span_end_index + 1,
        slice_start_offset=slice_start,
        slice_end_offset=slice_end,
        span_start_offset=span_start,
        span_end_offset=span_end,
        starts_at_file_start=slice_start == 0,
        ends_at_file_end=slice_end == len(text),
        span_clamped=span_start != request.span.start or span_end != request.span.end,
        truncated_before=truncated_before,
        truncated_after=truncated_after,
    )
