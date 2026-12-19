"""Role-tagged comment handling for the SattLine transformer.

The grammar exposes comments through role-specific nodes (``code_comment``,
``module_description_comment``, ``module_end_comment``). This mixin converts
each role node into a :class:`CodeComment` and provides helpers so consumers
can keep code comments inline in code lists or convert a generic ``comments``
run in a context that models it, such as an interactor body.

The module-level helpers are also used by mixins that receive a raw
``comments`` tree and must turn it into ``CodeComment`` values without
inheriting this mixin.
"""

from __future__ import annotations

from collections.abc import Callable

from lark import Token

from sattline_parser.models.ast_model import CodeComment, SourceSpan

from ._module_shared import TransformerItem, TransformerTree, TransformSharingMixin, is_tree, tree_children
from ._tokens_mixin import token_span

#: Tree data names of the generic (discard) comment rules. Role rules transform
#: to CodeComment; these stay as Trees outside code/description/end contexts.
COMMENT_TREE_NAMES = frozenset({"comment", "comments"})


def is_comment_tree(value: object) -> bool:
    """Return True when *value* is a generic comment tree that must be skipped.

    Used to keep comments from corrupting position-sensitive transformer rules
    (e.g. ``seqtransition``) in contexts where they are discarded from the AST.
    """
    return is_tree(value) and value.data in COMMENT_TREE_NAMES


def comment_pieces(comment_tree: TransformerTree) -> list[Token]:
    """Return the token stream of a structural ``comment`` tree, in order.

    Nested comment trees are unwrapped so the concatenation of token values
    reconstructs the exact comment source text including delimiters. The
    traversal uses an explicit stack: comment nesting is structural and is
    not capped by the lexer, so a recursive helper would overflow on a
    deeply nested comment.
    """
    pieces: list[Token] = []
    stack: list[object] = list(reversed(tree_children(comment_tree)))
    while stack:
        child = stack.pop()
        if isinstance(child, Token):
            pieces.append(child)
        elif is_tree(child):
            stack.extend(reversed(tree_children(child)))
    return pieces


def build_code_comment(
    comment_tree: object,
    span_builder: Callable[[int, int, int, int], SourceSpan] | None = None,
) -> CodeComment:
    """Build a :class:`CodeComment` from one structural ``comment`` tree."""
    if not is_tree(comment_tree):
        raise ValueError(f"comment rule expected a structural comment tree; got {type(comment_tree).__name__}")
    pieces = comment_pieces(comment_tree)
    text = "".join(str(tok) for tok in pieces)
    span: SourceSpan | None = None
    if pieces:
        first_span = token_span(pieces[0])
        last_span = token_span(pieces[-1])
        if first_span is not None and last_span is not None:
            start = first_span.start
            end = last_span.end
            line = first_span.line
            column = first_span.column
            span = (
                span_builder(start, end, line, column)
                if span_builder is not None
                else SourceSpan(start=start, end=end, line=line, column=column)
            )
    return CodeComment(text=text, span=span)


def code_comments_from_run(
    value: object,
    span_builder: Callable[[int, int, int, int], SourceSpan] | None = None,
) -> list[CodeComment]:
    """Expand a ``comments`` or ``comment`` tree into ``CodeComment`` values.

    Every other value yields an empty list, so a caller can offer a raw comment
    tree to this helper without deciding which comment rule produced it.
    """
    if not is_tree(value):
        return []
    tree = value
    if tree.data == "comments":
        return [build_code_comment(child, span_builder) for child in tree_children(tree)]
    if tree.data == "comment":
        return [build_code_comment(tree, span_builder)]
    return []


class CommentsMixin(TransformSharingMixin):
    """Mixin providing role-tagged comment transformation methods."""

    def _build_code_comment(self, items: list[TransformerItem]) -> CodeComment:
        """Build a CodeComment from a single structural ``comment`` tree."""
        if not items:
            raise ValueError("comment rule expected a structural comment tree; got no items")
        return build_code_comment(items[0], self._shared_span_values)

    def code_comment(self, items: list[TransformerItem]) -> CodeComment:
        """Grammar code_comment -> CodeComment kept inline in ModuleCode lists."""
        return self._build_code_comment(items)

    def module_typedescription(self, items: list[TransformerItem]) -> CodeComment:
        """Grammar module_typedescription -> CodeComment (module type description)."""
        return self._build_code_comment(items)

    def module_end_comment(self, items: list[TransformerItem]) -> CodeComment:
        """Grammar module_end_comment -> CodeComment (trailing ENDDEF marker)."""
        return self._build_code_comment(items)

    def comment_stmt(self, items: list[TransformerItem]) -> CodeComment:
        """Grammar comment_stmt -> CodeComment (comment used as a null statement)."""
        return self._build_code_comment(items)


__all__ = ["CommentsMixin", "build_code_comment", "code_comments_from_run", "comment_pieces", "is_comment_tree"]
