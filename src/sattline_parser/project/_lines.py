"""Shared CRLF/LF/CR line-break helpers for project-layer text.

Project companion parsers, dependency sidecars, and graphics scanners all use
the same line rule as the source pipeline: a line ends at ``\\r\\n``, ``\\n``, or
a lone ``\\r``. Other ``str.splitlines`` separators such as form feed, vertical
tab, and Unicode line/paragraph separators are ordinary content.
"""

from __future__ import annotations

import re

_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


def line_break_length(text: str, index: int) -> int:
    """Length of the line break starting at *index*, or ``0`` when none starts there."""
    character = text[index]
    if character == "\r":
        return 2 if index + 1 < len(text) and text[index + 1] == "\n" else 1
    if character == "\n":
        return 1
    return 0


def split_lines_keepends(text: str) -> tuple[str, ...]:
    """Split *text* into lines keeping only CRLF, LF, or lone CR terminators."""
    lines: list[str] = []
    start = 0
    for match in _LINE_BREAK_RE.finditer(text):
        lines.append(text[start : match.end()])
        start = match.end()
    if start < len(text):
        lines.append(text[start:])
    return tuple(lines)


def strip_line_ending(raw: str) -> str:
    """Return *raw* without one trailing CRLF, LF, or lone CR terminator."""
    if raw.endswith("\r\n"):
        return raw[:-2]
    if raw.endswith(("\n", "\r")):
        return raw[:-1]
    return raw
