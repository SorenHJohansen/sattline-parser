"""Identifier segment model for dotted and quoted SattLine names.

A variable reference is a sequence of segments separated by ``.``. A quoted
segment keeps its surrounding single quotes as part of its spelling, so a
period or space inside the quotes belongs to the segment content rather than
splitting the reference.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from ..names import fold_identifier

__all__ = [
    "IdentifierSegment",
    "encode_identifier_bytes",
    "folded_segment_path",
    "parse_identifier_segments",
]


#: A quoted identifier segment as the grammar spells it. A leading quote enters
#: quoted mode only when the whole quoted-name pattern matches there; otherwise
#: the apostrophe is an ordinary name character, as the grammar allows.
_QUOTED_SEGMENT_RE = re.compile(r"'[^'\r\n]+'")


def encode_identifier_bytes(text: str) -> bytes:
    """Encode identifier text in the CP1252 byte profile."""
    return text.encode("cp1252", errors="replace")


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
    _immutable_leaf: ClassVar[bool] = True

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
    def encoded_bytes(self) -> bytes:
        """The CP1252 encoded bytes of the written spelling, quotes included."""
        return encode_identifier_bytes(self.spelling)

    @property
    def byte_length(self) -> int:
        """The CP1252 byte length of the written spelling, quotes included."""
        return len(self.encoded_bytes)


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

    index = 0
    while index < len(text):
        char = text[index]
        if char == "'":
            if in_quotes:
                in_quotes = False
                current.append(char)
            elif not current and _QUOTED_SEGMENT_RE.match(text, index) is not None:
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
        index += 1

    segments.append(IdentifierSegment("".join(current), quoted))
    return tuple(segments)


def folded_segment_path(segments: str | Sequence[IdentifierSegment]) -> tuple[str, ...]:
    """Fold each non-empty segment of an identifier path into its key tuple.

    A string argument is split with :func:`parse_identifier_segments`, so a
    period inside a quoted segment remains part of that segment's key.
    """
    parsed = parse_identifier_segments(segments) if isinstance(segments, str) else segments
    return tuple(segment.folded for segment in parsed if segment.spelling)
