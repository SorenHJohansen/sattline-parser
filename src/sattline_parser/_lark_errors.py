"""Typed extraction of common fields from parse failures.

Lark attaches positions, tokens, expectations, and characters to different
exception classes, and some of those attributes are unannotated in Lark's
package typing. Callers such as the error formatter, the source remapper, and
the project worker boundary need the same subset of fields. This module reads
them once into a typed snapshot and centralizes the one dynamic attribute
probe and the position-field write boundary.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Protocol, cast

from lark import Token
from lark.exceptions import UnexpectedCharacters, UnexpectedInput

__all__ = [
    "ParseErrorFields",
    "parse_error_fields",
    "set_parse_error_context",
    "set_parse_error_position",
]


@dataclass(frozen=True, slots=True)
class ParseErrorFields:
    """A typed snapshot of the common fields on a parse failure.

    ``token`` is the raw token-like object Lark attached, when present, and
    ``token_type`` is its terminal name. ``expected`` and ``allowed`` preserve
    the order and duplicate-free set/list contents Lark provided as strings.
    Position values are accepted only when they are real integers, excluding
    booleans, so a missing or sentinel field becomes ``None``.
    """

    line: int | None = None
    column: int | None = None
    pos_in_stream: int | None = None
    token: object | None = None
    token_type: str | None = None
    expected: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()
    char: str | None = None
    limit: int | None = None


class _PositionedError(Protocol):
    """Writable position fields shared by Lark's ``UnexpectedInput``."""

    line: int
    column: int
    pos_in_stream: int | None


def _attribute(target: object, name: str) -> object:
    """Read one optional attribute from *target* as ``object``."""
    value: object = getattr(target, name, None)
    return value


def _int_field(value: object) -> int | None:
    """Keep an integer field, rejecting booleans and other values."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _str_field(value: object) -> str | None:
    """Keep a string field and drop other values."""
    if isinstance(value, str):
        return value
    return None


def _string_items(value: object) -> tuple[str, ...]:
    """Convert a collection of expected or allowed names to strings."""
    if isinstance(value, Collection):
        items = cast("Collection[object]", value)
        return tuple(str(item) for item in items)
    return ()


def _token_fields(exc: BaseException) -> tuple[object | None, str | None]:
    """Return the raw token object and its terminal name when present."""
    raw_token = _attribute(exc, "token")
    if raw_token is None:
        return None, None
    if isinstance(raw_token, Token):
        return raw_token, raw_token.type
    token_type = _attribute(raw_token, "type")
    return raw_token, token_type if isinstance(token_type, str) else None


def parse_error_fields(exc: BaseException) -> ParseErrorFields:
    """Extract the common position and expectation fields from *exc*.

    Works for Lark's ``UnexpectedInput`` family as well as custom parse
    exceptions such as ``SourceTooDeepError`` that supply the same fields.
    """
    token, token_type = _token_fields(exc)
    return ParseErrorFields(
        line=_int_field(_attribute(exc, "line")),
        column=_int_field(_attribute(exc, "column")),
        pos_in_stream=_int_field(_attribute(exc, "pos_in_stream")),
        token=token,
        token_type=token_type,
        expected=_string_items(_attribute(exc, "expected")),
        allowed=_string_items(_attribute(exc, "allowed")),
        char=_str_field(_attribute(exc, "char")),
        limit=_int_field(_attribute(exc, "limit")),
    )


def set_parse_error_position(
    exc: UnexpectedInput,
    *,
    line: int,
    column: int,
    pos_in_stream: int | None,
) -> None:
    """Write *line*, *column*, and *pos_in_stream* onto a Lark error.

    Lark declares ``pos_in_stream = None`` as a class attribute, so the field
    is not assignable through its public annotation. This is the single typed
    boundary that writes all three position fields together.
    """
    positioned = cast("_PositionedError", exc)
    positioned.line = line
    positioned.column = column
    positioned.pos_in_stream = pos_in_stream


def set_parse_error_context(exc: UnexpectedCharacters, *, char: str, context: str) -> None:
    """Write the offending character and its rendered context onto a Lark error.

    Lark keeps the rendered context in a private attribute and exposes no
    setter, so this is the single boundary that updates both together.
    """
    exc.char = char
    object.__setattr__(exc, "_context", context)
