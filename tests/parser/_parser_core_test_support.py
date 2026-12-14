"""Shared helpers for the parser-core test modules.

Only helpers that more than one test module actually uses live here. Library
symbols are imported from their real modules by each test, so this module never
becomes a second public surface for the package.

Every helper here exists to be imported by another test module, so Pyright's
unused-name reports do not apply to it.
"""

from __future__ import annotations

from pathlib import Path

from lark.tree import Meta

from sattline_parser.models.ast_model import BasePicture, ModuleHeader
from sattline_parser.transformer._expressions_mixin import ExpressionsMixin
from sattline_parser.transformer._graphics_interact_mixin import GraphicsInteractMixin
from sattline_parser.transformer._module_assembly_mixin import ModuleAssemblyMixin
from sattline_parser.transformer._module_header_mixin import ModuleHeaderMixin
from sattline_parser.transformer._module_layout_mixin import ModuleLayoutMixin
from sattline_parser.transformer._sfc_mixin import SFCMixin
from sattline_parser.transformer._tokens_mixin import TokensMixin

from .._typing_support import parse_picture


def _parse_to_basepicture(text: str) -> BasePicture:
    return parse_picture(text)


def _meta(
    *,
    line: int | None = None,
    column: int | None = None,
    start_pos: int | None = None,
    end_pos: int | None = None,
    end_line: int | None = None,
    end_column: int | None = None,
) -> Meta:
    """Build a Lark ``Meta`` with the requested position fields."""
    meta = Meta()
    if line is not None:
        meta.line = line
    if column is not None:
        meta.column = column
    if start_pos is not None:
        meta.start_pos = start_pos
    if end_pos is not None:
        meta.end_pos = end_pos
    if end_line is not None:
        meta.end_line = end_line
    if end_column is not None:
        meta.end_column = end_column
    return meta


def _repo_path(*parts: str) -> Path:
    return Path(__file__).resolve().parents[2].joinpath(*parts)


class _ModulesHarness(ModuleHeaderMixin, ModuleAssemblyMixin, ModuleLayoutMixin):
    """Direct harness for the composed module mixins."""


class _GraphicsHarness(GraphicsInteractMixin):
    """Direct harness for the graphics/interact mixin."""


class _TokensHarness(TokensMixin):
    pass


class _ExpressionsHarness(ExpressionsMixin):
    pass


class _SFCHarness(SFCMixin):
    pass


def _module_header(name: str = "Module") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


__all__ = [
    "_ExpressionsHarness",
    "_GraphicsHarness",
    "_ModulesHarness",
    "_SFCHarness",
    "_TokensHarness",
    "_meta",
    "_module_header",
    "_parse_to_basepicture",
    "_repo_path",
]
