"""Shared typing helpers for the test suite.

These helpers keep the few deliberate typing escape hatches in one place so
test modules can stay fully annotated and strict-clean.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from lark import Lark

from sattline_parser.api import parse_source_text
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.transformer.sl_transformer import SLTransformer


def parse_picture(
    source: str,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    source_path: Path | None = None,
    log_failures: bool = False,
) -> BasePicture:
    """Parse *source* into a :class:`BasePicture` for one test case.

    Expected failures stay out of the test log unless the caller asks for them.
    """
    return parse_source_text(
        source,
        parser=parser,
        transformer=transformer,
        source_path=source_path,
        log_failures=log_failures,
    )


def assert_isinstance[T](value: object, expected: type[T], *, message: str | None = None) -> T:
    """Assert that *value* is an instance of *expected* and return it narrowed."""
    if not isinstance(value, expected):
        detail = f"expected {expected.__name__}, got {type(value).__name__}: {value!r}"
        raise AssertionError(detail if message is None else f"{message}: {detail}")
    return value


def invalid_value(value: object) -> Any:
    """Return *value* for a test that deliberately passes an invalid runtime value.

    This is the single allowlisted escape hatch for negative tests: it preserves
    the value at runtime while hiding its static type from the called code.
    """
    return cast(Any, value)


__all__ = [
    "assert_isinstance",
    "invalid_value",
    "parse_picture",
]
