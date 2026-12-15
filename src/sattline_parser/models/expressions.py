"""Typed AST nodes for SattLine expressions, statements, and comments.

All nodes are frozen dataclasses, so they are safe to hash, compare, and
serialise. Every node carries an optional ``span`` (:class:`SourceSpan`)
recording the source position of the construct's first token; parsed nodes
always have it set, manually constructed nodes default to ``None``.

``CodeComment`` lives here rather than in ``ast_model`` so the property maps
can refer to it without importing the module that owns the root nodes.
``ast_model`` re-exports it, so ``BasePicture`` and the ``CodeItem`` alias
keep one canonical class.

Expression type hierarchy
--------------------------
SLExpression = VarRef | bool | IntLiteral | FloatLiteral | str
             | BoolOp | NotOp | Compare | BinOp | UnaryOp | FuncCall | TernaryOp

  Primitive leaves (already typed):
    bool, IntLiteral, FloatLiteral, str (string literal)

  VarRef        — variable or dotted field reference, e.g. "Pump.State"
  BoolOp        — n-ary OR / AND: BoolOp("OR", (a, b, c))
  NotOp         — logical NOT
  Compare       — single binary comparison: a < b
  BinOp         — single binary arithmetic: a + b  (left-associative fold)
  UnaryOp       — unary + or -
  FuncCall      — built-in or user call: GetTime(Arg1, Arg2)
  TernaryOp     — IF cond THEN e (ELSIF cond THEN e)* ELSE e ENDIF

Statement type hierarchy
-------------------------
SLStmt = Assignment | FuncCallStmt | IfStmt

  A preserved ``CodeComment`` is a code item, not a statement; see ``CodeItem``
  in ``ast_model``.

  Assignment    — variable = expression
  FuncCallStmt  — call as standalone statement (no assignment target)
  IfStmt        — IF / ELSIF / ELSE / ENDIF control flow
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from .identifiers import IdentifierSegment, parse_identifier_segments

if TYPE_CHECKING:
    from .ast_model import SourceSpan

__all__ = [
    "Assignment",
    "BinOp",
    "BoolOp",
    "CodeComment",
    "Compare",
    "FuncCall",
    "FuncCallStmt",
    "IfStmt",
    "NotOp",
    "SLExpression",
    "SLStmt",
    "TernaryOp",
    "UnaryOp",
    "VarRef",
]


# ---------------------------------------------------------------------------
# Preserved comments
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CodeComment:
    """A preserved SattLine ``(* ... *)`` comment classified by syntactic role.

    ``text`` holds the full lossless comment text including the ``(*`` and
    ``*)`` delimiters; ``content`` is the inner text without the delimiters.
    """

    text: str
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    @property
    def content(self) -> str:
        inner = self.text
        if inner.startswith("(*"):
            inner = inner[2:]
        if inner.endswith("*)"):
            inner = inner[:-2]
        return inner

    def __str__(self) -> str:
        return self.text


# ---------------------------------------------------------------------------
# Variable reference
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VarRef:
    """A variable or dotted field reference, optionally with :Old / :New suffix.

    ``name`` is the full dotted path, e.g. ``"Sensor.Calibrated"`` or
    ``"Counter"``; ``state`` is ``"old"``, ``"new"``, or ``None``.  ``span``
    is the source position of the reference's first token (set by the
    transformer for parsed references).
    """

    name: str
    state: str | None = None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    #: The dotted path split into segments, keeping quoted spellings intact.
    segments: tuple[IdentifierSegment, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.segments:
            if self.name:
                object.__setattr__(self, "segments", parse_identifier_segments(self.name))
        elif not self.name:
            object.__setattr__(self, "name", ".".join(segment.spelling for segment in self.segments))


# ---------------------------------------------------------------------------
# Expression nodes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BoolOp:
    """N-ary logical OR or AND.  ``operands`` always contains ≥ 2 items."""

    op: Literal["OR", "AND"]
    operands: tuple[SLExpression, ...]
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class NotOp:
    """Logical NOT."""

    operand: SLExpression
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class Compare:
    """Binary comparison: left op right."""

    left: SLExpression
    op: str  # one of "<", ">", "==", "<>", "<=", ">="
    right: SLExpression
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class BinOp:
    """Binary arithmetic or bitwise operator (left-associative fold).

    ``a + b - c`` becomes ``BinOp(BinOp(a, "+", b), "-", c)``.
    """

    left: SLExpression
    op: str  # one of "+", "-", "*", "/"
    right: SLExpression
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class UnaryOp:
    """Unary plus or minus."""

    op: Literal["+", "-"]
    operand: SLExpression
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class FuncCall:
    """Function or built-in call.  ``args`` may be empty."""

    name: str
    args: tuple[SLExpression, ...]
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class TernaryOp:
    """Expression-context IF / ELSIF / ELSE / ENDIF.

    ``branches`` is a tuple of (condition, then_expression) pairs; the first
    branch covers the ``IF`` clause, subsequent branches cover ``ELSIF``
    clauses.  ``else_expr`` is the ``ELSE`` expression (always present for a
    valid SattLine program).
    """

    branches: tuple[tuple[SLExpression, SLExpression], ...]
    else_expr: SLExpression | None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


# Convenience type alias covering every possible expression value.
type SLExpression = (
    VarRef | bool | int | float | str | BoolOp | NotOp | Compare | BinOp | UnaryOp | FuncCall | TernaryOp
)


# ---------------------------------------------------------------------------
# Statement nodes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Assignment:
    """Variable assignment: ``target = value``."""

    target: VarRef
    value: SLExpression
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class FuncCallStmt:
    """A function call used as a statement (no assignment target)."""

    call: FuncCall
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True)
class IfStmt:
    """Imperative IF / ELSIF / ELSE / ENDIF.

    ``branches`` — tuple of (condition, body) pairs.  First pair = ``IF``
    clause; subsequent = ``ELSIF`` clauses.  Body items are
    ``Assignment | FuncCallStmt | IfStmt | CodeComment``.
    ``else_block`` — the ``ELSE`` body, or ``None`` if absent.
    """

    branches: tuple[tuple[SLExpression, tuple[Assignment | FuncCallStmt | IfStmt | CodeComment, ...]], ...]
    else_block: tuple[Assignment | FuncCallStmt | IfStmt | CodeComment, ...] | None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


# Convenience type alias for statement nodes. ``CodeComment`` is deliberately
# absent: a comment is a code item, not a statement. Use ``CodeItem`` from
# ``ast_model`` for the full set of items a code list can hold.
type SLStmt = Assignment | FuncCallStmt | IfStmt
