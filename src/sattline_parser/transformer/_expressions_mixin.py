"""Expression and statement mixin for SLTransformer.

Handles expression parsing, operator handling, statements, and value unwrapping.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, cast

from lark import Token
from lark.tree import Meta

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import CodeItem, SourceSpan
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.tails import LitStringTail, Tail, VarTail

from ._module_shared import (
    OUTVAR_TOKEN,
    TransformerItem,
    TransformSharingMixin,
    is_item_list,
    require_expression,
    require_tail,
    v_args,
)

__all__ = ["ExpressionsMixin", "_ExpressionsMixin"]

type BoundValue = str | bool | int | float | LitStringTail


def _as_code_item(value: TransformerItem) -> CodeItem:
    """Return a statement-body child as a code item.

    The grammar contract guarantees every non-Token child of ``if_statement``
    is a ``CodeItem``; synthetic branch tests also place raw strings there.
    """
    return cast(CodeItem, value)


def _bound_tail(items: list[TransformerItem], span: SourceSpan | None = None) -> VarTail:
    """Build the ``VarTail`` written by an ``invar``/``invar_tail`` rule."""
    direction: Literal["in", "out"] = "in"
    value: BoundValue | None = None
    for item in items:
        if isinstance(item, Token):
            if item.type == OUTVAR_TOKEN:
                direction = "out"
            continue
        if value is None and isinstance(item, (str, bool, int, float, LitStringTail)):
            value = item
    if value is None:
        raise ValueError(f"invar tail expected a value after InVar_/OutVar_; got: {items!r}")
    return VarTail(direction, value, span)


def _passthrough(items: list[TransformerItem], rule: str) -> object:
    """Return the single non-Token child a wrapper rule carries."""
    for item in items:
        if not isinstance(item, Token):
            return item
    raise ValueError(f"{rule} expected a non-Token child; got: {items!r}")


def _boolean_chain(
    items: list[TransformerItem],
    span: SourceSpan | None,
    op: Literal["OR", "AND"],
) -> SLExpression:
    """Build one n-ary ``BoolOp``, or pass a single expression through."""
    exprs = [require_expression(it, "boolean expression") for it in items if not isinstance(it, Token)]
    if len(exprs) == 1:
        return exprs[0]
    return BoolOp(op=op, operands=tuple(exprs), span=span)


def _fold_binary(items: list[TransformerItem], span: SourceSpan | None) -> SLExpression | None:
    """Fold an additive or multiplicative chain left-associatively into ``BinOp``."""
    values = [
        require_expression(it, "binary expression") for it in items if it is not None and not isinstance(it, Token)
    ]
    operators = [str(it) for it in items if isinstance(it, Token)]
    if len(values) <= 1:
        return values[0] if values else None
    result = values[0]
    for op, rhs in zip(operators, values[1:], strict=False):
        result = BinOp(left=result, op=op, right=rhs, span=span)
    return result


class _ExpressionsMixin(TransformSharingMixin):
    """Mixin providing expression and statement transformation methods."""

    def value(self, items: list[TransformerItem]) -> SLExpression:
        """Grammar value rule -> the base value (BOOL | REAL | STRING | SIGNED_INT)."""
        if not items:
            raise ValueError("value expected one item (BOOL|REAL|STRING|SIGNED_INT); got empty list")
        if len(items) != 1:
            raise ValueError(f"value expected exactly one item; got {len(items)}: {items!r}")
        v = items[0]
        if v is None:
            raise ValueError("value item is None")
        return require_expression(v, "value")

    def connected_variable(self, items: list[TransformerItem]) -> SLExpression:
        """Grammar connected_variable rule -> variable or variable reference."""
        for it in items:
            if not isinstance(it, Token):
                return require_expression(it, "connected_variable")
        raise ValueError(f"connected_variable expected a non-Token child; got: {items}")

    @v_args(meta=True)
    def invar(self, meta: Meta, items: list[TransformerItem]) -> VarTail:
        """Grammar invar -> the bound ``InVar_``/``OutVar_`` tail."""
        return _bound_tail(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def invar_tail(self, meta: Meta, items: list[TransformerItem]) -> VarTail:
        """Grammar invar_tail -> the bound ``InVar_``/``OutVar_`` tail."""
        return _bound_tail(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def litstring_tail(self, meta: Meta, items: list[TransformerItem]) -> LitStringTail:
        """Grammar litstring_tail -> the quoted-symbol tail."""
        text: str | None = None
        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, str):
                text = item
        if text is None:
            raise ValueError(f"litstring_tail expected a STRING; got: {items!r}")
        return LitStringTail(keyword=const.GRAMMAR_VALUE_LITSTRING, text=text, span=self._shared_meta_span(meta))

    def plain_value(self, items: list[TransformerItem]) -> SLExpression:
        """Grammar plain_value -> the literal without tail detection."""
        return require_expression(_passthrough(items, "plain_value"), "plain_value")

    def value_or_invar(self, items: list[TransformerItem]) -> Tail:
        """Grammar value_or_invar -> a value or a bound tail."""
        return require_tail(_passthrough(items, "value_or_invar"), "value_or_invar")

    def proc_atom(self, items: list[TransformerItem]) -> Tail:
        """Grammar proc_atom -> one procedure-call argument."""
        return require_tail(_passthrough(items, "proc_atom"), "proc_atom")

    @v_args(meta=True)
    def or_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression:
        """Grammar or_expression -> BoolOp("OR", ...) | single expression."""
        return _boolean_chain(items, self._shared_meta_span(meta), "OR")

    @v_args(meta=True)
    def and_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression:
        """Grammar and_expression -> BoolOp("AND", ...) | single expression."""
        return _boolean_chain(items, self._shared_meta_span(meta), "AND")

    @v_args(meta=True)
    def not_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression:
        """Grammar not_expression -> NotOp(...) | single expression."""
        if len(items) == 1:
            return require_expression(items[0], "not_expression")
        expr: SLExpression | None = None
        for it in items:
            if not isinstance(it, Token):
                expr = require_expression(it, "not_expression")
        if expr is not None:
            return NotOp(operand=expr, span=self._shared_meta_span(meta))
        return require_expression(items[-1], "not_expression")

    @v_args(meta=True)
    def compare(self, meta: Meta, items: list[TransformerItem]) -> SLExpression | None:
        """Grammar compare -> Compare(left, op, right) | single expression.

        The grammar allows at most one comparison operator per expression,
        so items is always 0-2 values + 0-1 operator token.
        """
        values = [require_expression(it, "compare") for it in items if it is not None and not isinstance(it, Token)]
        operators = [str(it) for it in items if isinstance(it, Token)]
        if len(values) <= 1:
            return values[0] if values else None
        return Compare(left=values[0], op=operators[0], right=values[1], span=self._shared_meta_span(meta))

    @v_args(meta=True)
    def additive_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression | None:
        """Grammar additive_expression -> BinOp (left-associative) | single expression."""
        return _fold_binary(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def multiplicative_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression | None:
        """Grammar multiplicative_expression -> BinOp (left-associative) | single expression."""
        return _fold_binary(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def unary_expression(self, meta: Meta, items: list[TransformerItem]) -> SLExpression:
        """Grammar unary_expression -> UnaryOp | single expression."""
        if len(items) == 1:
            return require_expression(items[0], "unary_expression")
        op: Token | None = None
        expr: SLExpression | None = None
        for it in items:
            if isinstance(it, Token):
                op = it
            else:
                expr = require_expression(it, "unary_expression")
        if op is None or expr is None:
            raise ValueError(f"unary_expression expected operator and expression; got: {items}")
        op_str = "-" if op.type == const.KEY_MINUS else "+"
        return UnaryOp(op=op_str, operand=expr, span=self._shared_meta_span(meta))

    @v_args(meta=True)
    def function_call(self, meta: Meta, items: list[TransformerItem]) -> FuncCall:
        """Grammar function_call -> FuncCall(name, args)."""
        fn_name: str | None = None
        args: list[SLExpression] = []
        for it in items:
            if isinstance(it, str) and not isinstance(it, Token) and fn_name is None:
                fn_name = it
            elif not isinstance(it, Token):
                if is_item_list(it):
                    args.extend(require_expression(entry, "function_call") for entry in it)
                else:
                    args.append(require_expression(it, "function_call"))
        if fn_name is None:
            raise ValueError(f"function_call missing name; got: {items}")
        return FuncCall(name=fn_name, args=tuple(args), span=self._shared_meta_span(meta))

    def argument_list(self, items: list[TransformerItem]) -> list[SLExpression]:
        """Grammar argument_list -> expression (COMMA expression)*."""
        return [require_expression(it, "argument_list") for it in items if not isinstance(it, Token)]

    @v_args(meta=True)
    def ternary_if(self, meta: Meta, items: Sequence[TransformerItem]) -> TernaryOp:
        """Grammar ternary_if -> TernaryOp(branches, else_expr)."""
        branches: list[tuple[SLExpression, SLExpression]] = []
        else_expr: SLExpression | None = None
        i = 0
        while i < len(items):
            tok = items[i]
            if isinstance(tok, Token) and tok.type == const.GRAMMAR_VALUE_IF:
                cond = require_expression(items[i + 1], "ternary_if")
                then_expr = require_expression(items[i + 3], "ternary_if")  # skip THEN at i+2
                branches.append((cond, then_expr))
                i += 4
            elif isinstance(tok, Token) and tok.type == const.GRAMMAR_VALUE_ELSIF:
                cond = require_expression(items[i + 1], "ternary_if")
                then_expr = require_expression(items[i + 3], "ternary_if")  # skip THEN
                branches.append((cond, then_expr))
                i += 4
            elif isinstance(tok, Token) and tok.type == const.GRAMMAR_VALUE_ELSE:
                else_expr = require_expression(items[i + 1], "ternary_if")
                i += 2
            else:
                i += 1
        return TernaryOp(branches=tuple(branches), else_expr=else_expr, span=self._shared_meta_span(meta))

    @v_args(meta=True)
    def assignment_statement(self, meta: Meta, items: list[TransformerItem]) -> Assignment:
        """Grammar assignment_statement -> Assignment(target, value)."""
        target_raw, expr = (items[0], items[-1]) if len(items) != 2 else items
        if not isinstance(target_raw, VarRef):
            raise ValueError(f"assignment_statement target must be a VarRef; got: {target_raw!r}")
        return Assignment(
            target=target_raw,
            value=require_expression(expr, "assignment_statement"),
            span=self._shared_meta_span(meta),
        )

    @v_args(meta=True)
    def if_statement(self, meta: Meta, items: Sequence[TransformerItem]) -> IfStmt:
        """Grammar if_statement -> IfStmt(branches, else_block)."""
        branches: list[tuple[SLExpression, tuple[CodeItem, ...]]] = []
        else_block: tuple[CodeItem, ...] | None = None
        i = 0
        while i < len(items):
            tok = items[i]
            if isinstance(tok, Token) and tok.type in (
                const.GRAMMAR_VALUE_IF,
                const.GRAMMAR_VALUE_ELSIF,
            ):
                cond = require_expression(items[i + 1], "if_statement")
                i += 3  # skip cond + THEN
                stmts: list[CodeItem] = []
                while i < len(items):
                    t = items[i]
                    if isinstance(t, Token) and t.type in (
                        const.GRAMMAR_VALUE_ELSIF,
                        const.GRAMMAR_VALUE_ELSE,
                        const.GRAMMAR_VALUE_ENDIF,
                    ):
                        break
                    if is_item_list(t):
                        stmts.extend(_as_code_item(child) for child in t)
                    elif not isinstance(t, Token):
                        stmts.append(_as_code_item(t))
                    i += 1
                branches.append((cond, tuple(stmts)))
            elif isinstance(tok, Token) and tok.type == const.GRAMMAR_VALUE_ELSE:
                i += 1
                elst: list[CodeItem] = []
                while i < len(items):
                    t = items[i]
                    if isinstance(t, Token) and t.type == const.GRAMMAR_VALUE_ENDIF:
                        i += 1
                        break
                    if is_item_list(t):
                        elst.extend(_as_code_item(child) for child in t)
                    elif not isinstance(t, Token):
                        elst.append(_as_code_item(t))
                    i += 1
                else_block = tuple(elst)
            else:
                i += 1
        return IfStmt(branches=tuple(branches), else_block=else_block, span=self._shared_meta_span(meta))

    @v_args(meta=True)
    def statement(self, meta: Meta, items: list[TransformerItem]) -> CodeItem:
        """Grammar statement -> Assignment | FuncCallStmt | IfStmt | CodeComment."""
        for it in items:
            if isinstance(it, Token):
                continue
            # Wrap a bare FuncCall in FuncCallStmt; everything else is already
            # a code item.
            if isinstance(it, FuncCall):
                return FuncCallStmt(call=it, span=self._shared_meta_span(meta))
            if isinstance(it, (Assignment, FuncCallStmt, IfStmt, CodeComment)):
                return it
            raise ValueError(f"statement expected a code item; got: {type(it).__name__}: {it!r}")
        types = ", ".join(type(x).__name__ for x in items)
        raise ValueError(
            f"statement expected a non-Token child "
            f"(assignment_statement | function_call | if_statement); got only tokens: {types}"
        )


ExpressionsMixin = _ExpressionsMixin
