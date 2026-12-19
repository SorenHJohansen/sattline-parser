"""Lark transformer that builds the SattLine AST.

Split into responsibility-based mixins for maintainability.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeGuard

from lark import Token, Tree
from lark.visitors import Transformer_NonRecursive

from sattline_parser.models.ast_model import BasePicture, CodeComment, SourceSpan
from sattline_parser.models.header import HeaderInfo

from . import _module_shared as _module_shared
from ._comments_mixin import CommentsMixin, build_code_comment
from ._expressions_mixin import ExpressionsMixin
from ._graphics_interact_mixin import GraphicsInteractMixin
from ._module_assembly_mixin import ModuleAssemblyMixin
from ._module_header_mixin import ModuleHeaderMixin
from ._module_layout_mixin import ModuleLayoutMixin
from ._module_shared import TransformerItem, TransformerTree, is_tree, tree_children
from ._sfc_mixin import SFCMixin
from ._tokens_mixin import TokensMixin

__all__ = [
    "SLTransformer",
    "flatten_items",
    "meta_span",
]

flatten_items = _module_shared.flatten_items
meta_span = _module_shared.meta_span


def _is_tree(node: object) -> TypeGuard[TransformerTree]:
    """Check if node is a Lark Tree."""
    return is_tree(node)


def _iter_tree_children(node: object) -> tuple[TransformerItem, ...]:
    """Yield tree children when given a Tree-like node, otherwise return an empty tuple."""
    if not _is_tree(node):
        return ()
    return tuple(tree_children(node))


def _header_line_text(tree: TransformerTree) -> str:
    """The unquoted text of one ``syntax_version_line``-style header tree.

    ``TokensMixin.STRING`` already strips the quotes, so the child is a plain
    ``str`` here even though the parse tree holds a ``STRING`` token.
    """
    for child in _iter_tree_children(tree):
        if isinstance(child, str):
            return str(child)
    return ""


def _header_description(
    tree: TransformerTree,
    span_builder: Callable[[int, int, int, int], SourceSpan] | None = None,
) -> CodeComment | None:
    """The ``CodeComment`` a ``change_description`` tree carries, when present."""
    for child in tree_children(tree):
        if _is_tree(child) and child.data == "comment":
            return build_code_comment(child, span_builder)
    return None


class SLTransformer(
    TokensMixin,
    CommentsMixin,
    ExpressionsMixin,
    SFCMixin,
    ModuleHeaderMixin,
    ModuleAssemblyMixin,
    ModuleLayoutMixin,
    GraphicsInteractMixin,
    Transformer_NonRecursive[Token, BasePicture],
):
    """Lark transformer building SattLine AST from parsed grammar.

    The base is Lark's non-recursive transformer, so a deeply parenthesized
    parse tree is reduced with an explicit post-order stack. The mixin methods
    and their bottom-up call order are unchanged.

    Mixins provide grouped method implementations by responsibility:
    - TokensMixin: token coercion and literal conversion
    - ExpressionsMixin: expressions, values, and statements
    - SFCMixin: sequence function chart nodes
    - ModuleHeaderMixin: module headers and invocation argument metadata
    - ModuleAssemblyMixin: module-body normalization and AST assembly
    - ModuleLayoutMixin: layout, coordinates, and ModuleDef parsing
    - GraphicsInteractMixin: graphics and interact object handling
    """

    def __init__(self) -> None:
        super().__init__()

    def transform(self, tree: Tree[Token]) -> BasePicture:
        """Transform one parse tree into its ``BasePicture`` root."""
        self._begin_sharing()
        try:
            return super().transform(tree)
        finally:
            self._end_sharing()

    def header_lines(self, items: list[TransformerItem]) -> HeaderInfo:
        """Grammar header_lines -> the three quoted lines and the description."""
        lines: dict[str, str] = {}
        description: CodeComment | None = None
        for item in items:
            if not _is_tree(item):
                continue
            tree = item
            if tree.data == "change_description":
                description = _header_description(tree, self._shared_span_values)
            else:
                lines[str(tree.data)] = _header_line_text(tree)
        return HeaderInfo(
            syntax_version_line=lines.get("syntax_version_line", ""),
            original_file_date_line=lines.get("original_file_date_line", ""),
            program_date_line=lines.get("program_date_line", ""),
            description=description,
        )

    def start(self, items: list[TransformerItem]) -> BasePicture:
        """Grammar start -> BasePicture root from parsed program."""
        header_info: HeaderInfo | None = None
        base_picture: BasePicture | None = None
        for item in items:
            if isinstance(item, HeaderInfo):
                header_info = item
            elif isinstance(item, BasePicture):
                base_picture = item
        if base_picture is not None:
            base_picture.header_info = header_info
            base_picture.program_name = None if header_info is None else header_info.program_name
            return base_picture
        types = ", ".join(type(item).__name__ for item in items)
        raise ValueError(f"start expected a BasePicture; got: {types}")
