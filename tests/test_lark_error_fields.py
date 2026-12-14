"""Tests for typed Lark parse-error field extraction."""

from __future__ import annotations

from lark import Token
from lark.exceptions import UnexpectedCharacters, UnexpectedEOF, UnexpectedToken

from sattline_parser._lark_errors import (
    ParseErrorFields,
    parse_error_fields,
    set_parse_error_context,
    set_parse_error_position,
)
from sattline_parser.errors import SourceTooDeepError


class _TokenLike:
    def __init__(self, token_type: object) -> None:
        self.type = token_type


class _PlainError(Exception):
    token: object = None
    expected: object = None
    allowed: object = None
    line: object = None
    column: object = None
    pos_in_stream: object = None
    char: object = None
    limit: object = None


class _EmptyError(Exception):
    pass


def test_unexpected_token_fields_include_token_and_expectations() -> None:
    token = Token("NAME", "value")
    exc = UnexpectedToken(token, {"END", "NAME"})

    fields = parse_error_fields(exc)

    assert fields.line == exc.line
    assert fields.column == exc.column
    assert fields.pos_in_stream == token.start_pos
    assert fields.token is token
    assert fields.token_type == "NAME"
    assert set(fields.expected) == {"END", "NAME"}
    assert len(fields.expected) == 2
    assert fields.allowed == ()
    assert fields.char is None
    assert fields.limit is None


def test_unexpected_characters_fields_include_char_and_allowed() -> None:
    exc = UnexpectedCharacters("abc", 1, 1, 2, allowed={"NAME", "REAL"})

    fields = parse_error_fields(exc)

    assert fields.line == 1
    assert fields.column == 2
    assert fields.pos_in_stream == 1
    assert fields.token is None
    assert fields.token_type is None
    assert fields.expected == ()
    assert set(fields.allowed) == {"NAME", "REAL"}
    assert len(fields.allowed) == 2
    assert fields.char == "b"
    assert fields.limit is None


def test_unexpected_characters_without_allowed_returns_empty_tuple() -> None:
    exc = UnexpectedCharacters("abc", 0, 1, 1, allowed=None)

    fields = parse_error_fields(exc)

    assert fields.allowed == ()
    assert fields.char == "a"


def test_unexpected_eof_fields_use_its_default_token() -> None:
    exc = UnexpectedEOF(["NAME"])

    fields = parse_error_fields(exc)

    assert fields.token_type == "<EOF>"
    assert fields.token is exc.token
    assert fields.expected == ("NAME",)
    assert (fields.line, fields.column, fields.pos_in_stream) == (-1, -1, -1)


def test_source_too_deep_extracts_limit_and_optional_position() -> None:
    positioned = parse_error_fields(SourceTooDeepError(256, line=4, column=7, pos_in_stream=11))
    unpositioned = parse_error_fields(SourceTooDeepError(256))

    assert positioned == ParseErrorFields(
        line=4,
        column=7,
        pos_in_stream=11,
        limit=256,
    )
    assert unpositioned == ParseErrorFields(limit=256)


def test_plain_exception_with_compatible_attributes_is_extracted() -> None:
    token = Token("NAME", "x")
    plain = _PlainError("failure")
    plain.token = token
    plain.expected = ["A", 2]
    plain.allowed = ("B",)
    plain.line = True
    plain.column = "?"
    plain.pos_in_stream = 12
    plain.char = 7
    plain.limit = False

    fields = parse_error_fields(plain)

    assert fields.token is token
    assert fields.token_type == "NAME"
    assert fields.expected == ("A", "2")
    assert fields.allowed == ("B",)
    assert fields.line is None
    assert fields.column is None
    assert fields.pos_in_stream == 12
    assert fields.char is None
    assert fields.limit is None


def test_token_like_object_and_missing_token_type_are_preserved() -> None:
    with_type = _PlainError("failure")
    with_type.token = _TokenLike("NAME")
    without_type = _PlainError("failure")
    without_type.token = _TokenLike(None)

    assert parse_error_fields(with_type).token_type == "NAME"
    assert parse_error_fields(with_type).token is with_type.token
    fields = parse_error_fields(without_type)
    assert fields.token is without_type.token
    assert fields.token_type is None


def test_non_collection_and_missing_fields_become_empty_or_none() -> None:
    exc = _PlainError("failure")
    exc.expected = 4
    exc.allowed = None

    fields = parse_error_fields(exc)

    assert fields == ParseErrorFields()


def test_missing_attributes_become_none_and_empty() -> None:
    fields = parse_error_fields(_EmptyError("failure"))

    assert fields == ParseErrorFields()


def test_set_parse_error_position_writes_all_three_fields() -> None:
    exc = UnexpectedToken(Token("NAME", "x"), [])

    set_parse_error_position(exc, line=8, column=4, pos_in_stream=21)
    assert (exc.line, exc.column, exc.pos_in_stream) == (8, 4, 21)

    set_parse_error_position(exc, line=1, column=1, pos_in_stream=None)
    assert (exc.line, exc.column, exc.pos_in_stream) == (1, 1, None)


def test_set_parse_error_context_writes_char_and_private_context() -> None:
    exc = UnexpectedCharacters("abc", 1, 1, 2)

    set_parse_error_context(exc, char="z", context="ctx")

    char: object = exc.__dict__.get("char")
    assert char == "z"
    assert exc._context == "ctx"
