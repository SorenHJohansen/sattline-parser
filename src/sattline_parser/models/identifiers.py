"""Identifier segment model for dotted and quoted SattLine names.

A variable reference is a sequence of segments separated by ``.``. A quoted
segment keeps its surrounding single quotes as part of its spelling, so a
period or space inside the quotes belongs to the segment content rather than
splitting the reference.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..names import fold_identifier

__all__ = ["IdentifierSegment", "parse_identifier_segments"]


@dataclass(frozen=True, slots=True)
class IdentifierSegment:
    """One segment of an identifier path.

    ``spelling`` is the segment exactly as written, including the single quote
    delimiters when ``quoted`` is true. ``content`` removes those delimiters,
    while ``folded`` and ``byte_length`` use the written spelling including the
    delimiters.
    """

    spelling: str
    quoted: bool = False

    @property
    def content(self) -> str:
        """The segment text without its quote delimiters."""
        if self.quoted and len(self.spelling) >= 2 and self.spelling[0] == "'" and self.spelling[-1] == "'":
            return self.spelling[1:-1]
        return self.spelling

    @property
    def folded(self) -> str:
        """The folded identity key of the written spelling, quotes included."""
        return fold_identifier(self.spelling)

    @property
    def byte_length(self) -> int:
        """The CP1252 byte length of the written spelling, quotes included."""
        return len(self.spelling.encode("cp1252", errors="replace"))


def parse_identifier_segments(text: str) -> tuple[IdentifierSegment, ...]:
    """Split an identifier path on periods outside single quotes.

    A quoted segment ``'...'`` starts at the beginning of a segment and ends at
    its closing quote, so periods and spaces inside it stay in one segment. The
    returned spelling includes the quote delimiters.
    """
    if not text:
        return ()

    segments: list[IdentifierSegment] = []
    current: list[str] = []
    quoted = False
    in_quotes = False

    for char in text:
        if char == "'":
            if in_quotes:
                in_quotes = False
                current.append(char)
            elif not current:
                in_quotes = True
                quoted = True
                current.append(char)
            else:
                current.append(char)
        elif char == "." and not in_quotes:
            segments.append(IdentifierSegment("".join(current), quoted))
            current = []
            quoted = False
        else:
            current.append(char)

    segments.append(IdentifierSegment("".join(current), quoted))
    return tuple(segments)
