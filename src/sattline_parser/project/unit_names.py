"""Validation of bare SattLine unit names without filesystem checks."""

from __future__ import annotations

import os

import regex

from sattline_parser.grammar import constants as grammar_constants

__all__ = ["is_unit_name", "is_windows_reserved_name"]

_NAME_CHARSET = grammar_constants.GRAMMAR_CHARSET_NAME
_UNIT_NAME_RE = regex.compile(rf"[{_NAME_CHARSET}]+\Z")
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{number}" for number in range(1, 10)),
        *(f"LPT{number}" for number in range(1, 10)),
    }
)


def is_windows_reserved_name(name: str) -> bool:
    """Whether *name* is a Windows device name even though its charset is legal."""
    return name.upper() in _WINDOWS_RESERVED_NAMES


def is_unit_name(name: str, *, windows: bool | None = None) -> bool:
    """Whether *name* is a bare unit name that can resolve inside a lookup base.

    The resolver, the dependency model, and default target discovery share this
    one rule, so a file whose stem cannot be a unit name is never offered as a
    target. The same predicate refuses separators, drive or alternate-stream
    colons, UNC prefixes, parent references, control characters, and the
    Windows-invalid filename characters on every platform.
    """
    if _UNIT_NAME_RE.fullmatch(name) is None:
        return False
    # Windows reserves device names even when the identifier itself is legal.
    # A POSIX unit named CON is a normal file and must keep resolving there.
    use_windows = os.name == "nt" if windows is None else windows
    return not use_windows or not is_windows_reserved_name(name)
