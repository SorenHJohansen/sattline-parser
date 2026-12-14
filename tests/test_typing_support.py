"""Tests for the shared typing helpers used across the test suite."""

from __future__ import annotations

import pytest
from lark import Lark
from lark.exceptions import UnexpectedInput

from sattline_parser.models.ast_model import BasePicture, ScalarDatatype
from sattline_parser.transformer.sl_transformer import SLTransformer

from ._typing_support import assert_isinstance, invalid_value, parse_picture

_SOURCE = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_parse_picture_returns_a_base_picture() -> None:
    picture = parse_picture(_SOURCE)

    assert isinstance(picture, BasePicture)
    assert picture.name == "BasePicture"


def test_parse_picture_accepts_explicit_parser_and_transformer(
    parser: Lark,
    transformer: SLTransformer,
) -> None:
    picture = parse_picture(_SOURCE, parser=parser, transformer=transformer)

    assert isinstance(picture, BasePicture)


def test_parse_picture_raises_parse_errors() -> None:
    with pytest.raises(UnexpectedInput):
        parse_picture("garbage input")


def test_assert_isinstance_returns_the_same_narrowed_object() -> None:
    value: object = "text"

    narrowed = assert_isinstance(value, str)

    assert narrowed is value
    assert narrowed == "text"


def test_assert_isinstance_rejects_a_value_of_another_type() -> None:
    with pytest.raises(AssertionError, match=r"expected str, got int: 3"):
        assert_isinstance(3, str)


def test_assert_isinstance_uses_a_custom_message() -> None:
    with pytest.raises(AssertionError, match=r"wrong value: expected str, got int: 3"):
        assert_isinstance(3, str, message="wrong value")


def test_invalid_value_returns_the_supplied_value_unchanged() -> None:
    marker = object()

    assert invalid_value(marker) is marker
    assert invalid_value(123) == 123
    assert invalid_value(None) is None


def test_invalid_value_supports_deliberately_invalid_calls() -> None:
    with pytest.raises(TypeError, match="Expected ScalarDatatype or str"):
        ScalarDatatype.from_any(invalid_value(123))
