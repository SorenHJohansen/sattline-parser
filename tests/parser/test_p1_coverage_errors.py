"""Focused coverage for parse-error edge branches."""

from __future__ import annotations

from lark import Token
from lark.exceptions import UnexpectedToken

from sattline_parser import errors as parser_errors


def _failure_with_token(token: Token, expected: set[str]) -> UnexpectedToken:
    class _Failure(UnexpectedToken):
        def __init__(self) -> None:
            object.__setattr__(self, "token", token)
            object.__setattr__(self, "line", 1)
            object.__setattr__(self, "column", 1)
            object.__setattr__(self, "expected", expected)

        def __str__(self) -> str:
            return "raw lark text"

    return _Failure()


def test_an_empty_token_text_is_reported_as_no_found_value() -> None:
    sentence, hint, labels, found = parser_errors._unexpected_description(
        _failure_with_token(Token("NAME", ""), {"ENDDEF_KW"})
    )

    assert found is None
    assert sentence == "unexpected end of file; expected 'ENDDEF'"
    assert hint == "the unit ends unexpectedly; the last construct is incomplete"
    assert labels == ("'ENDDEF'",)
