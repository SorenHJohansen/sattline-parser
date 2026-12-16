"""Graphics binding and expression parsing helpers.

The binding scanner reads the written kind, stored value, declared length,
separator, exact payload bytes, and effective native prefix. Literals are
parsed from the expected property datatype, and expression keywords are
tokenised without rewriting quoted identifiers. Expression source spans are
placed in companion-file coordinates through the normalised payload map.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import TYPE_CHECKING, TypeGuard

from lark import Tree
from lark.exceptions import LarkError

from sattline_parser.models._reflection import dataclass_field_items, is_dataclass_instance
from sattline_parser.models.ast_model import (
    FloatLiteral,
    GraphicsBinding,
    GraphicsPayloadPositionMap,
    IntLiteral,
    ScalarDatatype,
    SourceSpan,
    build_graphics_payload_position_map,
)
from sattline_parser.source_io import build_lark_parser
from sattline_parser.transformer.sl_transformer import SLTransformer

from ._lines import split_lines_keepends
from .graphics_cursor import MAX_GRAPHICS_NUMBER_TOKEN_LENGTH
from .models import GraphicsMessage

BINDING_LINE_RE = re.compile(r"(?<!\S)(Var|Expr|Lit)[ \t]+(\S+)[ \t]+(-?\d+)([ \t]+)")
#: A native graphics binding text buffer is 100 bytes. Longer declared
#: payloads are still consumed in full; this limit only bounds the effective
#: native text.
MAX_GRAPHICS_BINDING_TEXT_BYTES = 100

#: Resource limits for scanning untrusted companion text.
MAX_GRAPHICS_BINDING_PAYLOAD_BYTES = 1 << 20
MAX_GRAPHICS_BINDINGS_PER_TEXT = 10_000
MAX_GRAPHICS_MESSAGES_PER_TEXT = 1_000
MAX_GRAPHICS_MESSAGE_TEXT = 200

#: Failures a graphics expression may raise. They are the same shape the source
#: parser treats as a failed parse: a grammar error, a runaway recursion, or a
#: transformer value/type/index error. All of them become a ``GraphicsMessage``
#: on the binding, so scanning a companion never raises for its content.
_EXPRESSION_FAILURES = (LarkError, RecursionError, ValueError, TypeError, IndexError)
_GRAPHICS_EXPR_KEYWORDS = {
    "and": "AND",
    "or": "OR",
    "not": "NOT",
    "if": "IF",
    "then": "THEN",
    "else": "ELSE",
    "elsif": "ELSIF",
    "endif": "ENDIF",
    "true": "True",
    "false": "False",
}
_INTEGER_RE = re.compile(r"[+-]?\d(?:_?\d)*\Z")
_REAL_RE = re.compile(r"[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[Ee][+-]?\d(?:_?\d)*)?\Z")

type _RebaseContainer = dict[object, object] | list[object] | tuple[object, ...] | Tree[object]


def _is_object_tree(value: object) -> TypeGuard[Tree[object]]:
    return isinstance(value, Tree)


def _is_rebase_container(value: object) -> TypeGuard[_RebaseContainer]:
    return isinstance(value, (dict, list, tuple, Tree))


if TYPE_CHECKING:
    from typing import Protocol

    from lark import Token

    class _ExpressionParser(Protocol):
        """The subset of ``Lark`` the graphics-expression parser needs."""

        def parse(self, text: str) -> Tree[Token]: ...


@lru_cache(maxsize=1)
def _graphics_expression_parser() -> _ExpressionParser:
    return build_lark_parser(start="expression")


def _unwrap_expression_root(node: object) -> object:
    if _is_object_tree(node):
        children = node.children
        if node.data == "expression" and len(children) == 1:
            return children[0]
        return node
    return node


@dataclass(frozen=True, slots=True)
class _SpanRebase:
    """Rewrite expression-local spans into companion coordinates.

    The expression text is parsed on its own, so its spans start at line 1,
    column 1, offset 0. ``line``, ``column``, and ``start`` are the companion
    position of the expression's first character. When a payload crossed source
    lines, ``position_map`` maps each normalised character offset back to its
    original line, column, and offset.
    """

    line: int
    column: int
    start: int
    position_map: GraphicsPayloadPositionMap | None = None

    def apply(self, span: SourceSpan) -> SourceSpan:
        if self.position_map is not None:
            return self.position_map.span(span.start, span.end)
        return SourceSpan(
            start=self.start + span.start,
            end=self.start + span.end,
            line=self.line + span.line - 1,
            column=(self.column + span.column - 1) if span.line == 1 else span.column,
        )

    def literal(self, value: IntLiteral | FloatLiteral) -> IntLiteral | FloatLiteral:
        """Rebase a literal's own span.

        The literal classes are ``int``/``float`` subclasses, so they fall
        through every structural branch and would keep their expression-local
        span.
        """
        literal_span = value.span
        if literal_span is None:
            return value
        rebased = self.apply(literal_span)
        if isinstance(value, IntLiteral):
            return IntLiteral(int(value), rebased, value.clamped, value.written)
        return FloatLiteral(float(value), rebased, value.clamped, value.written)

    def container(self, value: _RebaseContainer) -> object:
        if isinstance(value, dict):
            for key, item in value.items():
                value[key] = self.convert(item)
            return value
        if isinstance(value, list):
            for index, item in enumerate(value):
                value[index] = self.convert(item)
            return value
        if isinstance(value, tuple):
            return tuple(self.convert(item) for item in value)
        for index, item in enumerate(value.children):
            value.children[index] = self.convert(item)
        return value

    def convert(self, value: object) -> object:
        if isinstance(value, SourceSpan):
            return self.apply(value)
        if isinstance(value, (IntLiteral, FloatLiteral)):
            return self.literal(value)
        if _is_rebase_container(value):
            return self.container(value)
        if is_dataclass_instance(value):
            changes = {name: self.convert(item) for name, item in dataclass_field_items(value)}
            return replace(value, **changes)
        return value


def _rebase_expression_spans(
    node: object,
    *,
    line: int,
    column: int,
    start: int,
    position_map: GraphicsPayloadPositionMap | None = None,
) -> object:
    """Rewrite expression spans from expression-local to companion coordinates."""
    return _SpanRebase(line=line, column=column, start=start, position_map=position_map).convert(node)


def _bounded_integer(raw: str) -> int | None:
    cleaned = raw.replace("_", "")
    if len(cleaned) > MAX_GRAPHICS_NUMBER_TOKEN_LENGTH:
        return None
    try:
        return int(cleaned)
    except (ValueError, OverflowError):
        return None


def _bounded_real(raw: str) -> float | None:
    cleaned = raw.replace("_", "")
    if len(cleaned) > MAX_GRAPHICS_NUMBER_TOKEN_LENGTH:
        return None
    try:
        value = float(cleaned)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _coerce_graphics_literal(payload: str) -> object:
    lowered = payload.casefold()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if _INTEGER_RE.fullmatch(payload):
        value = _bounded_integer(payload)
        return payload if value is None else value
    if _REAL_RE.fullmatch(payload):
        value = _bounded_real(payload)
        return payload if value is None else value
    return payload


def _encode_payload_with_codec(text: str) -> tuple[bytes, str]:
    try:
        return text.encode("cp1252"), "cp1252"
    except UnicodeEncodeError:
        return text.encode("utf-8"), "utf-8"


def encode_payload_bytes(text: str) -> bytes:
    raw, _codec = _encode_payload_with_codec(text)
    return raw


def effective_native_text(payload: str) -> str:
    raw, codec = _encode_payload_with_codec(payload)
    if len(raw) <= MAX_GRAPHICS_BINDING_TEXT_BYTES:
        return payload
    prefix = raw[:MAX_GRAPHICS_BINDING_TEXT_BYTES]
    if codec == "cp1252":
        return prefix.decode("cp1252")
    return prefix.decode("utf-8", errors="ignore")


def datatype_name(datatype: ScalarDatatype | str | None) -> str | None:
    """The canonical lower-case spelling of an expected datatype."""
    if datatype is None:
        return None
    if isinstance(datatype, ScalarDatatype):
        return datatype.value
    return datatype


def _resolve_expected_datatype(expected_datatype: ScalarDatatype | str) -> ScalarDatatype | None:
    if isinstance(expected_datatype, ScalarDatatype):
        return expected_datatype
    try:
        return ScalarDatatype.from_any(expected_datatype)
    except ValueError:
        return None


def _parse_boolean_literal(_payload: str, text: str) -> tuple[object | None, str]:
    lowered = text.casefold()
    if lowered in {"true", "t", "on"}:
        return True, "boolean"
    if lowered in {"false", "f", "off"}:
        return False, "boolean"
    return None, "unparsed"


def _parse_integer_literal(_payload: str, text: str) -> tuple[object | None, str]:
    if _INTEGER_RE.fullmatch(text):
        value = _bounded_integer(text)
        if value is not None:
            return value, "integer"
    return None, "unparsed"


def _parse_real_literal(_payload: str, text: str) -> tuple[object | None, str]:
    if _REAL_RE.fullmatch(text):
        value = _bounded_real(text)
        if value is not None:
            return value, "real"
    return None, "unparsed"


def _parse_string_literal(payload: str, _text: str) -> tuple[object | None, str]:
    return payload, "string"


def _parse_time_literal(_payload: str, text: str) -> tuple[object | None, str]:
    return (text, "time") if text else (None, "unparsed")


def _parse_duration_literal(_payload: str, text: str) -> tuple[object | None, str]:
    return (text, "duration") if text else (None, "unparsed")


_LITERAL_PARSERS = {
    ScalarDatatype.BOOLEAN: _parse_boolean_literal,
    ScalarDatatype.INTEGER: _parse_integer_literal,
    ScalarDatatype.REAL: _parse_real_literal,
    ScalarDatatype.STRING: _parse_string_literal,
    ScalarDatatype.IDENTSTRING: _parse_string_literal,
    ScalarDatatype.TAGSTRING: _parse_string_literal,
    ScalarDatatype.LINESTRING: _parse_string_literal,
    ScalarDatatype.MAXSTRING: _parse_string_literal,
    ScalarDatatype.TIME: _parse_time_literal,
    ScalarDatatype.DURATION: _parse_duration_literal,
}


def parse_graphics_literal_payload(
    payload: str,
    expected_datatype: ScalarDatatype | str | None,
) -> tuple[object | None, str]:
    """Parse a literal payload according to its expected property datatype.

    Returns the parsed value and a conversion label. A value that cannot be
    parsed from the expected datatype stays ``None`` and keeps ``unparsed`` so
    callers preserve the original payload instead of guessing.
    """
    if expected_datatype is None:
        return None, "unparsed"
    datatype = _resolve_expected_datatype(expected_datatype)
    if datatype is None:
        return None, "unparsed"
    text = payload.strip()
    return _LITERAL_PARSERS[datatype](payload, text)


def _is_identifier_character(character: str) -> bool:
    return character.isalnum() or character in "_$"


def _normalize_graphics_expression(payload: str) -> str:
    """Tokenise expression keywords while preserving quoted text byte-for-byte."""
    pieces: list[str] = []
    index = 0
    while index < len(payload):
        character = payload[index]
        if character in {"'", '"'}:
            quote = character
            end = index + 1
            while end < len(payload):
                if payload[end] == quote:
                    end += 1
                    break
                end += 1
            pieces.append(payload[index:end])
            index = end
            continue
        if _is_identifier_character(character):
            end = index + 1
            while end < len(payload) and _is_identifier_character(payload[end]):
                end += 1
            token = payload[index:end]
            pieces.append(_GRAPHICS_EXPR_KEYWORDS.get(token.casefold(), token))
            index = end
            continue
        pieces.append(character)
        index += 1
    return "".join(pieces)


@dataclass(frozen=True, slots=True)
class _ParsedExpression:
    value: object
    conversion: str
    messages: tuple[GraphicsMessage, ...]


def parse_graphics_expression_payload(
    payload: str,
    *,
    line: int,
    column: int,
    start: int,
    position_map: GraphicsPayloadPositionMap | None = None,
) -> _ParsedExpression:
    """Parse one graphics expression payload with companion coordinates."""
    try:
        normalized_payload = _normalize_graphics_expression(payload)
        parsed = _unwrap_expression_root(
            SLTransformer().transform(_graphics_expression_parser().parse(normalized_payload))
        )
        parsed = _rebase_expression_spans(
            parsed,
            line=line,
            column=column,
            start=start,
            position_map=position_map,
        )
    except _EXPRESSION_FAILURES as exc:
        return _ParsedExpression(
            value=payload,
            conversion="unparsed",
            messages=(
                GraphicsMessage(
                    severity="warning",
                    message=(
                        f"Could not parse graphics expression {_bounded_repr(payload)}: "
                        f"{str(exc)[:MAX_GRAPHICS_MESSAGE_TEXT]}"
                    ),
                    line=line,
                    column=column,
                    length=len(payload),
                ),
            ),
        )
    return _ParsedExpression(value=parsed, conversion="expression", messages=())


def _bounded_repr(text: str, limit: int = MAX_GRAPHICS_MESSAGE_TEXT) -> str:
    if len(text) <= limit:
        return repr(text)
    return repr(text[:limit]) + "..."


def _line_start_offsets(text: str) -> tuple[int, ...]:
    offsets: list[int] = []
    offset = 0
    for raw_line in split_lines_keepends(text):
        offsets.append(offset)
        offset += len(raw_line)
    if not offsets:
        offsets.append(0)
    return tuple(offsets)


def _offset_position(offset: int, line_starts: tuple[int, ...]) -> tuple[int, int]:
    line_index = bisect_right(line_starts, offset) - 1
    return line_index + 1, offset - line_starts[line_index] + 1


def _build_binding(
    *,
    kind: str,
    stored_value: str,
    declared_length: int,
    separator: str,
    raw_payload: str,
    line: int,
    column: int,
    offset: int,
    expected_datatype: ScalarDatatype | str | None,
) -> tuple[GraphicsBinding | None, tuple[GraphicsMessage, ...]]:
    position_map = build_graphics_payload_position_map(
        raw_payload,
        line=line,
        column=column,
        offset=offset,
    )
    normalized_payload = position_map.normalized_text
    display_payload = normalized_payload.rstrip()
    if not display_payload:
        return None, ()
    span = position_map.span(0, len(display_payload))
    expected_name = datatype_name(expected_datatype)
    payload_bytes = encode_payload_bytes(raw_payload)
    effective_text = effective_native_text(raw_payload)
    if kind == "lit":
        if expected_datatype is None:
            parsed_value = _coerce_graphics_literal(display_payload)
            conversion = "inferred"
        else:
            parsed_value, conversion = parse_graphics_literal_payload(display_payload, expected_datatype)
        return (
            GraphicsBinding(
                kind=kind,
                raw_text=display_payload,
                value=parsed_value,
                span=span,
                stored_value=stored_value,
                declared_length=declared_length,
                separator=separator,
                payload=raw_payload,
                payload_bytes=payload_bytes,
                effective_text=effective_text,
                expected_datatype=expected_name,
                parsed_value=parsed_value,
                conversion=conversion,
                normalized_payload=normalized_payload,
                position_map=position_map,
            ),
            (),
        )
    if kind == "var":
        var_value: dict[str, object] = {"var_name": display_payload, "span": span}
        return (
            GraphicsBinding(
                kind=kind,
                raw_text=display_payload,
                value=var_value,
                span=span,
                stored_value=stored_value,
                declared_length=declared_length,
                separator=separator,
                payload=raw_payload,
                payload_bytes=payload_bytes,
                effective_text=effective_text,
                expected_datatype=expected_name,
                parsed_value=var_value,
                conversion="target",
                normalized_payload=normalized_payload,
                position_map=position_map,
            ),
            (),
        )
    parsed = parse_graphics_expression_payload(
        display_payload,
        line=span.line,
        column=span.column,
        start=span.start,
        position_map=position_map,
    )
    return (
        GraphicsBinding(
            kind=kind,
            raw_text=display_payload,
            value=parsed.value,
            span=span,
            stored_value=stored_value,
            declared_length=declared_length,
            separator=separator,
            payload=raw_payload,
            payload_bytes=payload_bytes,
            effective_text=effective_text,
            expected_datatype=expected_name,
            parsed_value=parsed.value,
            conversion=parsed.conversion,
            normalized_payload=normalized_payload,
            position_map=position_map,
        ),
        parsed.messages,
    )


def _payload_length_overflow_message(
    *,
    declared_length: int,
    available: int,
    line: int,
    column: int,
) -> GraphicsMessage:
    return GraphicsMessage(
        severity="error",
        message=f"declared binding payload length {declared_length} exceeds the {available} available bytes",
        line=line,
        column=column,
    )


def _parse_declared_length(token: str) -> int | None:
    digits = token[1:] if token.startswith("-") else token
    if len(digits) > MAX_GRAPHICS_NUMBER_TOKEN_LENGTH:
        return None
    try:
        return int(token)
    except (ValueError, OverflowError):
        return None


def _invalid_length_message(token: str, *, line: int, column: int) -> GraphicsMessage:
    return GraphicsMessage(
        severity="error",
        message=f"invalid binding payload length {_bounded_repr(token)}",
        line=line,
        column=column,
    )


def _payload_limit_message(*, declared_length: int, line: int, column: int) -> GraphicsMessage:
    return GraphicsMessage(
        severity="error",
        message=(
            f"declared binding payload length {declared_length} exceeds the "
            f"{MAX_GRAPHICS_BINDING_PAYLOAD_BYTES} byte limit"
        ),
        line=line,
        column=column,
    )


def _append_message(messages: list[GraphicsMessage], message: GraphicsMessage) -> None:
    if len(messages) < MAX_GRAPHICS_MESSAGES_PER_TEXT:
        messages.append(message)


def parse_graphics_binding_match(
    row_text: str,
    *,
    line: int,
    match: re.Match[str],
    line_start_offset: int | None = None,
    expected_datatype: ScalarDatatype | str | None = None,
) -> tuple[GraphicsBinding | None, tuple[GraphicsMessage, ...]]:
    if line_start_offset is None:
        # No file context: assume each preceding line is one character long.
        line_start_offset = line - 1
    kind = match.group(1).casefold()
    stored_value = match.group(2)
    length_token = match.group(3)
    raw_length = _parse_declared_length(length_token)
    if raw_length is None:
        return None, (_invalid_length_message(length_token, line=line, column=match.start(3) + 1),)
    separator = match.group(4)
    if raw_length < 0:
        return None, ()

    payload_start = match.end()
    available = len(row_text) - payload_start
    if raw_length > available:
        return None, (
            _payload_length_overflow_message(
                declared_length=raw_length,
                available=available,
                line=line,
                column=payload_start + 1,
            ),
        )
    if raw_length > MAX_GRAPHICS_BINDING_PAYLOAD_BYTES:
        return None, (_payload_limit_message(declared_length=raw_length, line=line, column=payload_start + 1),)
    raw_payload = row_text[payload_start : payload_start + raw_length]
    payload_column = match.end() + 1
    payload_start = line_start_offset + match.end()
    return _build_binding(
        kind=kind,
        stored_value=stored_value,
        declared_length=raw_length,
        separator=separator,
        raw_payload=raw_payload,
        line=line,
        column=payload_column,
        offset=payload_start,
        expected_datatype=expected_datatype,
    )


def parse_graphics_binding_line(
    row_text: str,
    *,
    line: int,
    line_start_offset: int | None = None,
) -> tuple[tuple[GraphicsBinding, ...], tuple[GraphicsMessage, ...]]:
    bindings: list[GraphicsBinding] = []
    messages: list[GraphicsMessage] = []
    position = 0
    while (
        position <= len(row_text)
        and len(bindings) < MAX_GRAPHICS_BINDINGS_PER_TEXT
        and len(messages) < MAX_GRAPHICS_MESSAGES_PER_TEXT
    ):
        match = BINDING_LINE_RE.search(row_text, position)
        if match is None:
            break
        length_token = match.group(3)
        raw_length = _parse_declared_length(length_token)
        if raw_length is None:
            _append_message(
                messages,
                _invalid_length_message(length_token, line=line, column=match.start(3) + 1),
            )
            position = match.end()
            continue
        if raw_length < 0:
            position = match.end()
            continue
        tail_length = len(row_text) - match.end()
        if raw_length > tail_length:
            _append_message(
                messages,
                _payload_length_overflow_message(
                    declared_length=raw_length,
                    available=tail_length,
                    line=line,
                    column=match.end() + 1,
                ),
            )
            break
        if raw_length > MAX_GRAPHICS_BINDING_PAYLOAD_BYTES:
            _append_message(
                messages,
                _payload_limit_message(declared_length=raw_length, line=line, column=match.end() + 1),
            )
            position = match.end() + raw_length
            continue
        binding, binding_messages = parse_graphics_binding_match(
            row_text,
            line=line,
            match=match,
            line_start_offset=line_start_offset,
        )
        if binding is not None:
            bindings.append(binding)
        for message in binding_messages:
            _append_message(messages, message)
        position = match.end() + raw_length
        if raw_length == 0:
            position = match.end()
    return tuple(bindings), tuple(messages)


def parse_graphics_bindings_text(
    text: str,
    *,
    expected_datatype: ScalarDatatype | str | None = None,
) -> tuple[tuple[GraphicsBinding, ...], tuple[GraphicsMessage, ...]]:
    """Scan a whole companion text for bindings, including multiline payloads."""
    line_starts = _line_start_offsets(text)
    bindings: list[GraphicsBinding] = []
    messages: list[GraphicsMessage] = []
    position = 0
    while (
        position < len(text)
        and len(bindings) < MAX_GRAPHICS_BINDINGS_PER_TEXT
        and len(messages) < MAX_GRAPHICS_MESSAGES_PER_TEXT
    ):
        match = BINDING_LINE_RE.search(text, position)
        if match is None:
            break
        kind = match.group(1).casefold()
        stored_value = match.group(2)
        length_token = match.group(3)
        payload_start = match.end()
        line, column = _offset_position(payload_start, line_starts)
        raw_length = _parse_declared_length(length_token)
        if raw_length is None:
            _append_message(
                messages,
                _invalid_length_message(length_token, line=line, column=match.start(3) + 1),
            )
            position = match.end()
            continue
        separator = match.group(4)
        if raw_length < 0:
            position = match.end()
            continue
        available = len(text) - payload_start
        if raw_length > available:
            _append_message(
                messages,
                _payload_length_overflow_message(
                    declared_length=raw_length,
                    available=available,
                    line=line,
                    column=column,
                ),
            )
            position = match.end()
            continue
        if raw_length > MAX_GRAPHICS_BINDING_PAYLOAD_BYTES:
            _append_message(
                messages,
                _payload_limit_message(declared_length=raw_length, line=line, column=column),
            )
            position = payload_start + raw_length
            continue
        raw_payload = text[payload_start : payload_start + raw_length]
        binding, binding_messages = _build_binding(
            kind=kind,
            stored_value=stored_value,
            declared_length=raw_length,
            separator=separator,
            raw_payload=raw_payload,
            line=line,
            column=column,
            offset=payload_start,
            expected_datatype=expected_datatype,
        )
        if binding is not None:
            bindings.append(binding)
        for message in binding_messages:
            _append_message(messages, message)
        position = payload_start + max(raw_length, 0)
        if raw_length == 0:
            position = match.end()
    return tuple(bindings), tuple(messages)


__all__: tuple[str, ...] = (
    "BINDING_LINE_RE",
    "MAX_GRAPHICS_BINDINGS_PER_TEXT",
    "MAX_GRAPHICS_BINDING_PAYLOAD_BYTES",
    "MAX_GRAPHICS_BINDING_TEXT_BYTES",
    "MAX_GRAPHICS_MESSAGES_PER_TEXT",
    "MAX_GRAPHICS_MESSAGE_TEXT",
    "_coerce_graphics_literal",
    "_graphics_expression_parser",
    "_normalize_graphics_expression",
    "_rebase_expression_spans",
    "_unwrap_expression_root",
    "datatype_name",
    "effective_native_text",
    "encode_payload_bytes",
    "parse_graphics_binding_line",
    "parse_graphics_binding_match",
    "parse_graphics_bindings_text",
    "parse_graphics_expression_payload",
    "parse_graphics_literal_payload",
)
