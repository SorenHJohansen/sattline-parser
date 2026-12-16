"""Sequential cursor for graphics companion text.

The cursor is the single positioning primitive for record parsing. It tracks
the source offset, line and column while reading lines, words, typed numbers,
booleans, and exact-length payloads. Record readers consume the cursor in
file order and never slice fixed line positions or rescan the source text.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models.ast_model import SourceSpan

from ._lines import split_lines_keepends, strip_line_ending

#: Upper bound on a numeric token accepted by the graphics cursor. Longer
#: tokens are refused before Python's integer conversion limit can raise.
MAX_GRAPHICS_NUMBER_TOKEN_LENGTH = 64


class GraphicsParseMode(StrEnum):
    """How a graphics reader treats a record whose position became uncertain."""

    STRICT = "strict"
    INSPECTION = "inspection"


class GraphicsCursorError(ValueError):
    """A typed cursor read failed at a source position."""

    def __init__(self, message: str, *, offset: int, line: int, column: int) -> None:
        self.message = message
        self.offset = offset
        self.line = line
        self.column = column
        super().__init__(f"{message} at {line}:{column}")


@dataclass(frozen=True, slots=True)
class CursorMark:
    """A saved source position for span construction and progress checks."""

    offset: int
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class _Line:
    content: str
    start_offset: int
    terminator: str


def _split_lines(text: str) -> tuple[_Line, ...]:
    lines: list[_Line] = []
    offset = 0
    for raw in split_lines_keepends(text):
        content = strip_line_ending(raw)
        lines.append(_Line(content=content, start_offset=offset, terminator=raw[len(content) :]))
        offset += len(raw)
    return tuple(lines)


class GraphicsCursor:
    """Source-positioned sequential reader over graphics companion text."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._lines = _split_lines(text)
        self._line_index = 0
        self._position = 0

    def _line(self) -> _Line | None:
        if self._line_index >= len(self._lines):
            return None
        return self._lines[self._line_index]

    def _raise(self, message: str) -> GraphicsCursorError:
        return GraphicsCursorError(message, offset=self.offset, line=self.line, column=self.column)

    @property
    def offset(self) -> int:
        line = self._line()
        if line is None:
            return len(self.text)
        return line.start_offset + self._position

    @property
    def line(self) -> int:
        if not self._lines:
            return 1
        if self._line_index >= len(self._lines):
            return len(self._lines) + 1
        return self._line_index + 1

    @property
    def column(self) -> int:
        if self._line() is None:
            return 1
        return self._position + 1

    @property
    def line_offset(self) -> int:
        line = self._line()
        return len(self.text) if line is None else line.start_offset

    def at_end(self) -> bool:
        if self._line_index >= len(self._lines):
            return True
        if self._line_index != len(self._lines) - 1:
            return False
        line = self._lines[self._line_index]
        return self._position >= len(line.content)

    def mark(self) -> CursorMark:
        return CursorMark(offset=self.offset, line=self.line, column=self.column)

    def span_from(self, start: CursorMark, end: CursorMark | None = None) -> SourceSpan:
        finish = self.mark() if end is None else end
        return SourceSpan(
            start=start.offset,
            end=max(start.offset, finish.offset),
            line=start.line,
            column=start.column,
        )

    def peek_line(self) -> str | None:
        line = self._line()
        return None if line is None else line.content

    def read_line(self) -> str:
        line = self._line()
        if line is None:
            raise self._raise("unexpected end of graphics companion")
        content = line.content
        self._line_index += 1
        self._position = 0
        return content

    def read_rest_of_line(self) -> str:
        line = self._line()
        if line is None:
            raise self._raise("unexpected end of graphics companion")
        rest = line.content[self._position :]
        self._position = len(line.content)
        return rest

    def skip_spaces(self) -> int:
        line = self._line()
        if line is None:
            return 0
        content = line.content
        start = self._position
        while self._position < len(content) and content[self._position] in " \t":
            self._position += 1
        return self._position - start

    def at_line_end(self) -> bool:
        line = self._line()
        if line is None:
            return True
        return not line.content[self._position :].strip(" \t")

    def consume_line_end(self) -> None:
        if not self.at_line_end():
            raise self._raise("unexpected text at end of line")
        self._line_index += 1
        self._position = 0

    def expect_line(self, expected: str) -> str:
        content = self.peek_line()
        if content is None:
            raise self._raise(f"expected {expected!r} line")
        if content.strip() != expected:
            raise self._raise(f"expected {expected!r} line")
        return self.read_line()

    def read_word(self) -> str:
        line = self._line()
        if line is None:
            raise self._raise("unexpected end of graphics companion")
        self.skip_spaces()
        content = line.content
        start = self._position
        while self._position < len(content) and content[self._position] not in " \t":
            self._position += 1
        if self._position == start:
            raise self._raise("expected a word")
        return content[start : self._position]

    def _read_number_text(self) -> str:
        line = self._line()
        if line is None:
            raise self._raise("unexpected end of graphics companion")
        self.skip_spaces()
        content = line.content
        start = self._position
        position = start
        if position < len(content) and content[position] in "+-":
            position += 1
        digits_before = 0
        while position < len(content) and content[position].isdigit():
            position += 1
            digits_before += 1
        digits_after = 0
        if position < len(content) and content[position] == ".":
            position += 1
            while position < len(content) and content[position].isdigit():
                position += 1
                digits_after += 1
        if digits_before == 0 and digits_after == 0:
            raise self._raise("expected a number")
        if position < len(content) and content[position] in "eE":
            exponent_mark = position
            position += 1
            if position < len(content) and content[position] in "+-":
                position += 1
            exponent_digits = 0
            while position < len(content) and content[position].isdigit():
                position += 1
                exponent_digits += 1
            if exponent_digits == 0:
                position = exponent_mark
        if position - start > MAX_GRAPHICS_NUMBER_TOKEN_LENGTH:
            raise self._raise("numeric token is too long")
        self._position = position
        return content[start:position]

    def read_int(self) -> int:
        text = self._read_number_text()
        if not text or text in {"+", "-"} or any(character in text for character in ".eE"):
            raise self._raise(f"expected an integer, got {text!r}")
        try:
            return int(text)
        except (ValueError, OverflowError) as exc:
            raise self._raise(f"integer token is out of range: {text[:32]!r}") from exc

    def read_real(self) -> float:
        text = self._read_number_text()
        try:
            value = float(text)
        except (ValueError, OverflowError) as exc:
            raise self._raise(f"real token is out of range: {text[:32]!r}") from exc
        if not math.isfinite(value):
            raise self._raise(f"real token is not finite: {text[:32]!r}")
        return value

    def read_bool(self) -> bool:
        text = self.read_word().casefold()
        if text in {"t", "true"}:
            return True
        if text in {"f", "false"}:
            return False
        raise self._raise(f"expected a boolean, got {text!r}")

    def read_exact(self, length: int) -> str:
        if length < 0:
            raise self._raise(f"invalid payload length {length}")
        line = self._line()
        if line is None:
            raise self._raise("unexpected end of graphics companion while reading payload")
        start = self._position
        end = start + length
        if end > len(line.content):
            raise self._raise(f"payload length {length} exceeds the current line")
        self._position = end
        return line.content[start:end]

    def read_payload(self, length: int) -> str:
        """Consume exactly *length* payload characters, including line breaks.

        A declared binding payload may contain embedded newlines. The payload
        text is returned exactly as written so the caller can build its
        normalised position map while the cursor still consumes every declared
        character.
        """
        if length < 0:
            raise self._raise(f"invalid payload length {length}")
        if length == 0:
            return ""
        pieces: list[str] = []
        remaining = length
        while remaining > 0:
            line = self._line()
            if line is None:
                raise self._raise("unexpected end of graphics companion while reading payload")
            available = len(line.content) - self._position
            take = min(remaining, available)
            if take > 0:
                pieces.append(line.content[self._position : self._position + take])
                self._position += take
                remaining -= take
            if remaining == 0:
                break
            terminator = line.terminator
            if not terminator:
                raise self._raise("unexpected end of graphics companion while reading payload")
            if remaining < len(terminator):
                pieces.append(terminator[:remaining])
                self._position = len(line.content) + remaining
                remaining = 0
                break
            pieces.append(terminator)
            remaining -= len(terminator)
            self._line_index += 1
            self._position = 0
        return "".join(pieces)

    def remaining_text(self) -> str:
        return self.text[self.offset :]


__all__ = [
    "CursorMark",
    "GraphicsCursor",
    "GraphicsCursorError",
    "GraphicsParseMode",
]
