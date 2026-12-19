"""Shared helpers and type aliases for module transformer mixins."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Final, Literal, ParamSpec, TypeGuard, TypeVar, cast

from lark import Token, Tree
from lark.tree import Meta
from lark.visitors import v_args as _lark_v_args  # pyright: ignore[reportUnknownVariableType]

from sattline_parser._json_types import JsonShapeError, require_json_object
from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import CodeItem, FrameModule, ModuleTypeInstance, SingleModule, SourceSpan, VarRef
from sattline_parser.models.clauses import CoordBox, CoordPair, ModuleArguments, NestedClipping
from sattline_parser.models.expressions import SLExpression
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.models.tails import LitStringTail, Tail, VarTail, is_expression_tail

TransformerTree = Tree[object]
TransformerItem = object
ModuleInvocation = SingleModule | FrameModule | ModuleTypeInstance

#: Terminal types the shared transformer helpers inspect by name.
OUTVAR_TOKEN: Final = "OUTVAR_PREFIX"  # nosec B105 - grammar token literal, not a credential
INVAR_TOKEN: Final = "INVAR_PREFIX"
PREFIX_TOKENS: Final = (INVAR_TOKEN, OUTVAR_TOKEN)

_P = ParamSpec("_P")
_R = TypeVar("_R")


@dataclass(frozen=True, slots=True)
class CoordTail:
    """One ``coord_invar_tail`` payload: a tail after a coordinate REAL.

    Lark drops the anonymous commas, so a rule that reads several coordinates
    cannot tell a coordinate REAL from a numeric literal tail by position alone.
    Wrapping every ``coord_invar_tail`` result makes the split structural: the
    remaining bare numbers are exactly the coordinate values.
    """

    value: Tail


@dataclass(frozen=True, slots=True)
class InterimCoords:
    """Coordinate payload passed between layout/graphics transformer rules.

    A rule that produces coordinates (:func:`coordinates`,
    :func:`origo_size_pair`, :func:`invoke_coord`) returns an ``InterimCoords``
    that downstream rules unpack. ``coords`` is a coordinate pair ``(x, y)``, a
    coordinate box ``((x, y), (w, h))``, or a five-value invocation coordinate.
    """

    coords: CoordPair | CoordBox | tuple[float, float, float, float, float]
    #: Every tail the coordinate run carried, flattened. This is the flat view
    #: the graph object keeps under ``tails``.
    tails: list[Tail] | None = None
    #: Per-coordinate tails, index-aligned with the numbers in ``coords`` when the
    #: run spells one coordinate pair. ``None`` means the rule did not record the
    #: split, as for a five-value invocation coordinate.
    coord_tails: tuple[tuple[Tail, ...], ...] | None = None
    #: Nested ``ClippingBounds`` annotations on each value, index-aligned with
    #: ``coord_tails``. ``None`` mirrors an unrecorded split.
    coord_clippings: tuple[tuple[NestedClipping, ...], ...] | None = None


@dataclass(frozen=True, slots=True)
class PrivateMarker:
    """The ``PRIVATE_`` keyword on a module type definition."""


@dataclass(frozen=True, slots=True)
class GlobalKeyword:
    """The written ``GLOBAL`` keyword.

    A dedicated payload, not the boolean ``True``: a literal source value is also
    a bool, so a shared representation would let ``Name => True`` be read as the
    keyword and lose the value. Identity comparison keeps the two apart.
    """


#: The one ``GLOBAL`` payload every keyword occurrence produces.
GLOBAL_KEYWORD = GlobalKeyword()


@dataclass(frozen=True, slots=True)
class GroupConnInfo:
    """``scan_group`` payload: an optional group connection and its global flag."""

    groupconn: VarRef | None
    is_global: bool


@dataclass(frozen=True, slots=True)
class CodeBlockPayload:
    """One SFC code block (enter/active/exit) with its flattened statements."""

    kind: Literal["enter", "active", "exit"]
    items: tuple[CodeItem, ...]


@dataclass(frozen=True, slots=True)
class TextContent:
    """One ``text_content`` payload and the source span of its STRING token.

    The text is not stored on the graph object; it only spells the following
    ``VarName`` reference. Keeping the span here lets that reference carry a
    real position.
    """

    text: str
    span: SourceSpan | None = None


@dataclass(frozen=True, slots=True)
class QuotedDescription:
    """The unquoted text of a ``quoted_description`` rule."""

    text: str


@dataclass(frozen=True, slots=True)
class LayoutPayload:
    """The required coordinate/size pair of a ``layout`` rule."""

    position: CoordPair
    size: CoordPair


@dataclass(frozen=True, slots=True)
class ModuleHeaderLayout:
    """The optional graphical layout of a module header."""

    coords: InterimCoords | None
    arguments: ModuleArguments


def v_args(*args: object, **kwargs: object) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Typed passthrough for Lark's ``v_args`` decorator factory.

    Lark annotates the decorated value as ``Callable[[object], object]``, which
    erases the decorated method's signature, so a wrong ``(meta, children)``
    order or a wrong return type would pass strict mode. ``ParamSpec`` keeps the
    declared signature, which is exactly how the ``meta=True`` rule methods are
    written.
    """
    factory = cast(Callable[..., Callable[[Callable[_P, _R]], Callable[_P, _R]]], _lark_v_args)
    return factory(*args, **kwargs)


def is_tree(node: object) -> TypeGuard[TransformerTree]:
    """Return True when *node* is a Lark Tree."""
    return isinstance(node, Tree)


def is_token(node: object) -> TypeGuard[Token]:
    """Return True when *node* is a Lark Token."""
    return isinstance(node, Token)


def is_item_list(node: object) -> TypeGuard[list[TransformerItem]]:
    """Return True when *node* is a nested item list produced by a rule."""
    return isinstance(node, list)


def is_object_tuple(node: object) -> TypeGuard[tuple[object, ...]]:
    """Return True when *node* is a tuple of arbitrary items."""
    return isinstance(node, tuple)


def tree_children(tree: TransformerTree) -> list[TransformerItem]:
    """Return the children of *tree* as a flat item list."""
    children: list[TransformerItem] = []
    children.extend(tree.children)
    return children


def submodule_children(children: Iterable[TransformerItem]) -> list[ModuleInvocation]:
    submodules: list[ModuleInvocation] = []
    for child in children:
        if is_item_list(child):
            submodules.extend(
                [item for item in child if isinstance(item, (SingleModule, FrameModule, ModuleTypeInstance))]
            )
        elif isinstance(child, (SingleModule, FrameModule, ModuleTypeInstance)):
            submodules.append(child)
    return submodules


def float_tuple(raw: object, size: Literal[2, 5]) -> tuple[float, ...] | None:
    if not is_object_tuple(raw):
        return None
    if len(raw) < size:
        return None
    values: list[float] = []
    for value in raw[:size]:
        if not isinstance(value, (int, float)):
            return None
        values.append(value if isinstance(value, float) else float(value))
    return tuple(values)


def groupconn_value(info: GroupConnInfo | None) -> VarRef | None:
    if info is None:
        return None
    return info.groupconn


def coord_pair(raw: object) -> tuple[float, float] | None:
    values = float_tuple(raw, 2)
    if values is None:
        return None
    return (values[0], values[1])


def is_coord_pair(value: object) -> TypeGuard[CoordPair]:
    """True when *value* is a numeric ``(x, y)`` pair."""
    if not is_object_tuple(value):
        return False
    return len(value) == 2 and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)


def is_coord_box(value: object) -> TypeGuard[CoordBox]:
    """True when *value* is a ``((x, y), (w, h))`` coordinate box."""
    if not is_object_tuple(value):
        return False
    return len(value) == 2 and all(is_coord_pair(item) for item in value)


def is_tail(value: object) -> TypeGuard[Tail]:
    """True when *value* is an expression, bound tail, or literal string tail."""
    return isinstance(value, (VarTail, LitStringTail)) or is_expression_tail(value)


def require_expression(value: TransformerItem, context: str) -> SLExpression:
    """Return *value* as an expression or fail with a typed boundary error."""
    if not is_expression_tail(value):
        raise ValueError(f"{context} expected an expression; got {type(value).__name__}: {value!r}")
    return value


def require_tail(value: TransformerItem, context: str) -> Tail:
    """Return *value* as a tail or fail with a typed boundary error."""
    if not is_tail(value):
        raise ValueError(f"{context} expected a tail; got {type(value).__name__}: {value!r}")
    return value


def is_time_value_mapping(value: object) -> TypeGuard[dict[str, str | None]]:
    """True when *value* is one ``time_value`` mapping with text or ``None``."""
    try:
        mapping = require_json_object(value)
    except JsonShapeError:
        return False
    if const.GRAMMAR_VALUE_TIME_VALUE not in mapping:
        return False
    if len(mapping) != 1:
        return False
    raw_time = mapping[const.GRAMMAR_VALUE_TIME_VALUE]
    return raw_time is None or isinstance(raw_time, str)


def _meta_field(meta: Meta, name: str) -> object:
    """Read one dynamically populated Lark ``Meta`` field, or ``None`` when absent."""
    return getattr(meta, name, None)


def meta_span_values(meta: Meta | None) -> tuple[int, int, int, int] | None:
    """Extract ``(start, end, line, column)`` from a Lark meta, when present."""
    if meta is None:
        return None
    line = _meta_field(meta, "line")
    column = _meta_field(meta, "column")
    start_pos = _meta_field(meta, "start_pos")
    end_pos = _meta_field(meta, "end_pos")
    if not isinstance(line, int) or not isinstance(column, int):
        return None
    if not isinstance(start_pos, int) or not isinstance(end_pos, int):
        return None
    return (start_pos, end_pos, line, column)


def token_span_values(tok: Token) -> tuple[int, int, int, int] | None:
    """Extract ``(start, end, line, column)`` from a positioned token."""
    line = tok.line
    column = tok.column
    start_pos = tok.start_pos
    end_pos = tok.end_pos
    if (
        isinstance(line, int)
        and isinstance(column, int)
        and line > 0
        and column > 0
        and isinstance(start_pos, int)
        and isinstance(end_pos, int)
    ):
        return (start_pos, end_pos, line, column)
    return None


class TransformSharingMixin:
    """Per-transform sharing for immutable spans and identifier segments.

    The caches exist only between ``_begin_sharing`` and ``_end_sharing`` of a
    single transform call, so sharing never crosses coordinate systems and no
    process-global table survives a transform. Direct harness calls without an
    active sharing window allocate fresh values.
    """

    _span_cache: dict[tuple[int, int, int, int], SourceSpan]
    _segment_cache: dict[tuple[str, bool], IdentifierSegment]

    def _begin_sharing(self) -> None:
        object.__setattr__(self, "_span_cache", {})
        object.__setattr__(self, "_segment_cache", {})

    def _end_sharing(self) -> None:
        object.__delattr__(self, "_span_cache")
        object.__delattr__(self, "_segment_cache")

    def _shared_span_values(self, start: int, end: int, line: int, column: int) -> SourceSpan:
        try:
            cache = self._span_cache
        except AttributeError:
            return SourceSpan(start=start, end=end, line=line, column=column)
        key = (start, end, line, column)
        span = cache.get(key)
        if span is None:
            span = SourceSpan(start=start, end=end, line=line, column=column)
            cache[key] = span
        return span

    def _shared_meta_span(self, meta: Meta | None) -> SourceSpan | None:
        values = meta_span_values(meta)
        if values is None:
            return None
        return self._shared_span_values(*values)

    def _shared_token_span(self, tok: Token) -> SourceSpan | None:
        values = token_span_values(tok)
        if values is None:
            return None
        return self._shared_span_values(*values)

    def _shared_segment(self, spelling: str, quoted: bool) -> IdentifierSegment:
        try:
            cache = self._segment_cache
        except AttributeError:
            return IdentifierSegment(spelling, quoted)
        key = (spelling, quoted)
        segment = cache.get(key)
        if segment is None:
            segment = IdentifierSegment(spelling, quoted)
            cache[key] = segment
        return segment

    def _shared_varref(
        self,
        name: str,
        *,
        state: str | None = None,
        span: SourceSpan | None = None,
    ) -> VarRef:
        segments = (
            tuple(self._shared_segment(segment.spelling, segment.quoted) for segment in parse_identifier_segments(name))
            if name
            else ()
        )
        return VarRef("", state=state, span=span, segments=segments)


def meta_span(meta: Meta | None) -> SourceSpan | None:
    """Extract source span from Lark meta.

    Returns a span carrying character offsets (``start``/``end``) plus the
    one-based line/column of the span start. Requires ``start_pos``/``end_pos``,
    which Lark populates when ``propagate_positions`` is enabled; returns
    ``None`` when the meta is absent or lacks them.
    """
    values = meta_span_values(meta)
    if values is None:
        return None
    return SourceSpan(*values)


def flatten_items(items: Iterable[TransformerItem]) -> Iterator[TransformerItem]:
    """Yield flat stream of items from possibly nested lists and Trees."""
    for it in items:
        if is_item_list(it):
            yield from flatten_items(it)
        elif is_tree(it) and it.data in (
            const.TREE_TAG_BASE_MODULE_BODY,
            const.TREE_TAG_MODULE_BODY,
        ):
            yield from flatten_items(tree_children(it))
        else:
            yield it


__all__ = [
    "GLOBAL_KEYWORD",
    "CodeBlockPayload",
    "CoordBox",
    "CoordPair",
    "CoordTail",
    "GlobalKeyword",
    "GroupConnInfo",
    "InterimCoords",
    "LayoutPayload",
    "ModuleHeaderLayout",
    "ModuleInvocation",
    "QuotedDescription",
    "TransformSharingMixin",
    "TransformerItem",
    "TransformerTree",
    "coord_pair",
    "flatten_items",
    "float_tuple",
    "groupconn_value",
    "is_coord_box",
    "is_coord_pair",
    "is_item_list",
    "is_object_tuple",
    "is_tail",
    "is_time_value_mapping",
    "is_token",
    "is_tree",
    "meta_span",
    "meta_span_values",
    "require_expression",
    "require_tail",
    "submodule_children",
    "token_span_values",
    "tree_children",
    "v_args",
]
