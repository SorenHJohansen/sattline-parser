"""Graphics and interact mixin for SLTransformer.

Handles graphics object construction, coordinate handling, interact object building,
and layout specification.
"""

from __future__ import annotations

from typing import Literal, TypeGuard

from lark import Token, Tree
from lark.tree import Meta

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import CodeComment, GraphObject, InteractObject, IntLiteral, LayerInfo, SourceSpan
from sattline_parser.models.clauses import (
    Alignment,
    AssignClause,
    ColourSpec,
    CoordBox,
    CoordPair,
    EnableClause,
    FlagClause,
    ModuleInViewClause,
    NestedClipping,
    PickButton,
    PolygonPoint,
    ProcedureCall,
    ScaleSelector,
    TailedClause,
)
from sattline_parser.models.expressions import SLExpression, VarRef
from sattline_parser.models.properties import GraphProperties, InteractBodyEntry, InteractProperties
from sattline_parser.models.tails import Tail
from sattline_parser.names import fold_identifier

from ._comments_mixin import code_comments_from_run, is_comment_tree
from ._module_shared import (
    InterimCoords,
    TextContent,
    TransformerItem,
    TransformerTree,
    TransformSharingMixin,
    is_item_list,
    is_object_tuple,
    is_tail,
    is_tree,
    require_expression,
    require_tail,
    tree_children,
    v_args,
)
from ._module_shared import (
    is_coord_box as _is_coord_box,
)
from ._module_shared import (
    is_coord_pair as _is_coord_pair,
)
from ._payloads import CommonProperties

#: The folded spellings the colour and text-object clauses compare their keys
#: against. A source may write ``Width_`` or ``WIDTH_``; the model keeps the
#: written spelling, so the comparison has to fold through the identifier table.
_WIDTH_KEY_FOLDED = fold_identifier(const.GRAMMAR_VALUE_WIDTH_KEY)
_VALUE_FRACTION_FOLDED = fold_identifier(const.GRAMMAR_VALUE_VALUEFRACTION)
_FORMAT_STRING_FOLDED = fold_identifier(const.GRAMMAR_VALUE_FORMAT_STRING)
_COLOUR_STYLE_FOLDED = fold_identifier(const.GRAMMAR_VALUE_COLOURSTYLE)
#: The two terminals the ``combutproc_item`` rule accepts.
_PROCEDURE_INTERACTOR_TOKENS = frozenset({"COMBUTPROC", "PROCEDUREINTERACT"})


def _is_string_list(value: object) -> TypeGuard[list[str]]:
    if not is_item_list(value):
        return False
    return all(isinstance(item, str) for item in value)


def _is_interact_body_entry(value: object) -> TypeGuard[InteractBodyEntry]:
    return isinstance(
        value,
        (
            Alignment,
            AssignClause,
            ColourSpec,
            EnableClause,
            FlagClause,
            PickButton,
            ScaleSelector,
            TailedClause,
            CodeComment,
        ),
    ) or is_tail(value)


def _require_interact_body_entry(value: TransformerItem, context: str) -> InteractBodyEntry:
    if not _is_interact_body_entry(value):
        raise ValueError(f"{context} expected an interact body entry; got {type(value).__name__}: {value!r}")
    return value


def _require_tailed_clauses(values: tuple[object, ...], context: str) -> tuple[TailedClause, ...]:
    clauses: list[TailedClause] = []
    for value in values:
        if not isinstance(value, TailedClause):
            raise ValueError(f"{context} expected TailedClause entries; got {type(value).__name__}")
        clauses.append(value)
    return tuple(clauses)


def _as_float(value: object) -> float:
    if isinstance(value, float):
        return value
    if isinstance(value, (int, str)):
        return float(value)
    raise ValueError(f"Expected a numeric coordinate value; got {type(value).__name__}")


def _coords_value(coords: object) -> CoordPair | CoordBox:
    if _is_coord_pair(coords):
        return coords
    if _is_coord_box(coords):
        return coords
    raise ValueError(f"Expected a coordinate pair or box; got {type(coords).__name__}")


def _tails_of(node: object, *, bare_literals: bool = False) -> list[Tail]:
    """Collect every tail carried by a clause, coordinate, or nested tree.

    ``bare_literals`` admits a direct value entry such as an interactor body
    line. Structural type-name lists (for example a polygon's ``Polyline``) use
    the default and do not turn their spellings into tails.
    """
    if isinstance(node, Token):
        return []
    if isinstance(node, (TailedClause, EnableClause, ModuleInViewClause, AssignClause, FlagClause)):
        return [node.tail] if node.tail is not None else []
    if isinstance(node, ProcedureCall):
        return list(node.args)
    if isinstance(node, (ColourSpec, CommonProperties)):
        return list(node.tails)
    if isinstance(node, InterimCoords):
        return list(node.tails or ())
    if is_tree(node):
        tails: list[Tail] = []
        for child in tree_children(node):
            tails.extend(_tails_of(child, bare_literals=bare_literals))
        return tails
    if is_item_list(node):
        tails = []
        for child in node:
            tails.extend(_tails_of(child, bare_literals=bare_literals))
        return tails
    if not bare_literals:
        return []
    if isinstance(node, LayerInfo):
        return []
    if type(node) is int:
        # A bare ``int`` in an interactor body is ``layer_info``, not a value.
        return []
    if is_tail(node):
        return [node]
    return []


def _combutproc_tails(items: list[TransformerItem], procedure: ProcedureCall | None) -> list[Tail]:
    """Collect combutproc tails, keeping only the stored procedure's arguments."""
    tails: list[Tail] = []
    for item in items:
        if isinstance(item, ProcedureCall):
            if item is procedure:
                tails.extend(item.args)
            continue
        tails.extend(_tails_of(item))
    return tails


def _coordinate_groups(items: list[TransformerItem]) -> tuple[tuple[Tail, ...], ...]:
    """Every coordinate group among *items*, in written order.

    Interactors take one or more ``origo_size_pair`` runs, so their groups are
    the concatenation of each run's groups. Returns an empty tuple when any run
    did not record its split, because a partial grouping would be a guess.
    """
    groups: list[tuple[Tail, ...]] = []
    for item in items:
        if not isinstance(item, InterimCoords):
            continue
        if item.coord_tails is None:
            return ()
        groups.extend(item.coord_tails)
    return tuple(groups)


def _coordinate_clipping_groups(items: list[TransformerItem]) -> tuple[tuple[NestedClipping, ...], ...]:
    """Every nested ``ClippingBounds`` group among *items*, in written order.

    The same concatenation rule as ``_coordinate_groups``: a run that did not
    record its split makes the whole grouping unknown.
    """
    groups: list[tuple[NestedClipping, ...]] = []
    for item in items:
        if not isinstance(item, InterimCoords):
            continue
        if item.coord_clippings is None:
            return ()
        groups.extend(item.coord_clippings)
    return tuple(groups)


def _box_item(items: list[TransformerItem]) -> tuple[InterimCoords, CoordBox] | None:
    """The coordinate box payload among *items*, with its typed coordinate box."""
    for item in items:
        if isinstance(item, InterimCoords) and _is_coord_box(item.coords):
            return item, item.coords
    return None


def _polygon_points(items: list[TransformerItem]) -> list[PolygonPoint]:
    """Every polygon coordinate pair, with the tails and clippings after each value."""
    points: list[PolygonPoint] = []
    for item in items:
        if not isinstance(item, InterimCoords) or not _is_coord_pair(item.coords):
            continue
        x, y = item.coords
        x_tails, y_tails = item.coord_tails or ((), ())
        x_clippings, y_clippings = item.coord_clippings or ((), ())
        points.append(PolygonPoint(x, y, x_tails, y_tails, x_clippings=x_clippings, y_clippings=y_clippings))
    return points


def _text_object_properties(go: GraphObject, items: list[TransformerItem]) -> None:
    """Collect the typed text-object clauses a ``TextObject`` line carries.

    Each clause keeps its own value and tail, so a literal and its binding are
    one payload. The object's flat ``tails`` view still lists the same tail
    objects, and the walk emits each of them once.

    The rule repeats, but ``Width_``, ``ValueFraction``, ``Format_String_``, and
    ``ConnectionNode`` are singular properties: a second one is ambiguous, so it
    is rejected instead of silently overwriting the first and losing its tail.
    Keys are compared through the identifier fold table, because the model keeps
    the written spelling and a source may write ``WIDTH_``.
    """
    alignments: list[Alignment] = []
    for item in items:
        if isinstance(item, TailedClause):
            folded = fold_identifier(item.key)
            if folded == _WIDTH_KEY_FOLDED:
                if const.KEY_WIDTH in go.properties:
                    raise ValueError("text object has more than one Width_ clause")
                go.properties[const.KEY_WIDTH] = item
            elif folded == _VALUE_FRACTION_FOLDED:
                if const.KEY_VALUE_FRACTION in go.properties:
                    raise ValueError("text object has more than one ValueFraction clause")
                go.properties[const.KEY_VALUE_FRACTION] = item
            elif folded == _FORMAT_STRING_FOLDED:
                if const.KEY_FORMAT_STRING in go.properties:
                    raise ValueError("text object has more than one Format_String_ clause")
                go.properties[const.KEY_FORMAT_STRING] = item
        elif isinstance(item, Alignment):
            alignments.append(item)
        elif isinstance(item, GraphObject) and item.type == const.GRAMMAR_VALUE_CONNECTIONNODE:
            if const.KEY_CONNECTION_NODE in go.properties:
                raise ValueError(
                    "text object has more than one ConnectionNode: the text-object clause "
                    "and the common_properties marker are both singular"
                )
            go.properties[const.KEY_CONNECTION_NODE] = item
    if alignments:
        go.properties[const.KEY_ALIGNMENTS] = alignments


class _GraphicsInteractMixin(TransformSharingMixin):
    """Mixin providing graphics and interact object transformation methods."""

    def polygon_type(self, items: list[TransformerItem]) -> list[str]:
        """Grammar polygon_type -> list of polygon type strings (Polyline, Spline, Connection)."""
        return [str(item) for item in items if isinstance(item, Token)]

    def common_properties(self, items: list[TransformerItem]) -> CommonProperties:
        """Grammar common_properties -> layer/enable/colour/connection content.

        A bare ``ConnectionNode`` marker is kept, not dropped: it is a
        ``GraphObject`` with no coordinates, the same node shape a text object's
        positioned ``ConnectionNode (x, y)`` clause uses. The rule repeats, but
        ``Layer_``, ``Enable_``, and the bare marker are singular properties, so
        a second one is ambiguous and is rejected instead of overwriting the
        first silently.
        """
        layer: int | None = None
        enable: EnableClause | None = None
        colours: list[ColourSpec] = []
        ordered_tails: list[Tail] = []
        connection_node: GraphObject | None = None
        for item in items:
            if is_comment_tree(item):
                continue
            if isinstance(item, GraphObject):
                if connection_node is not None:
                    raise ValueError("graph object has more than one bare ConnectionNode marker")
                connection_node = item
                continue
            if isinstance(item, int) and not isinstance(item, bool):
                if layer is not None:
                    raise ValueError("graph object has more than one Layer_ clause")
                layer = item
            elif isinstance(item, EnableClause):
                if enable is not None:
                    raise ValueError("graph object has more than one Enable_ clause")
                enable = item
                if item.tail is not None:
                    ordered_tails.append(item.tail)
            elif isinstance(item, ColourSpec):
                colours.append(item)
                ordered_tails.extend(item.tails)
        return CommonProperties(
            layer=layer,
            enable=enable,
            colours=tuple(colours),
            connection_node=connection_node,
            ordered_tails=tuple(ordered_tails),
        )

    @staticmethod
    def _apply_common_properties(properties: GraphProperties, items: list[TransformerItem]) -> None:
        for item in items:
            if not isinstance(item, CommonProperties):
                continue
            if item.layer is not None:
                properties[const.KEY_LAYER] = item.layer
            if item.enable is not None:
                properties[const.KEY_ENABLE] = item.enable.enabled
                if item.enable.tail is not None:
                    properties[const.KEY_ENABLE_TAIL] = item.enable.tail
            if item.colours:
                properties[const.KEY_COLOURS] = list(item.colours)
            if item.connection_node is not None:
                if const.KEY_CONNECTION_NODE in properties:
                    raise ValueError(
                        "graph object has more than one ConnectionNode: a text-object clause "
                        "and a common_properties marker are both singular"
                    )
                properties[const.KEY_CONNECTION_NODE] = item.connection_node

    def _tailed_clause(self, items: list[TransformerItem], span: SourceSpan | None = None) -> TailedClause:
        """Build the typed ``Keyword = value [tail]`` clause a rule produced."""
        key: str | None = None
        value: SLExpression | None = None
        tail: Tail | None = None
        for item in items:
            if isinstance(item, Token):
                if key is None:
                    key = str(item)
                continue
            if value is None:
                value = require_expression(item, "tailed clause")
            else:
                tail = require_tail(item, "tailed clause")
        if key is None or value is None:
            raise ValueError(f"tailed clause expected a keyword and a value; got: {items!r}")
        return TailedClause(key=key, value=value, tail=tail, span=span)

    @staticmethod
    def _single_clause(items: list[TransformerItem]) -> TailedClause:
        for item in items:
            if isinstance(item, TailedClause):
                return item
        raise ValueError(f"expected a tailed clause; got: {items!r}")

    @v_args(meta=True)
    def format_string_tailed(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar format_string_tailed -> the format string clause and its tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def format_string_plain(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar format_string_plain -> the format string clause without a tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    def format_string(self, items: list[TransformerItem]) -> TailedClause:
        """Grammar format_string -> pass through the typed clause."""
        return self._single_clause(items)

    @v_args(meta=True)
    def value_fraction_tailed(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar value_fraction_tailed -> the fraction clause and its tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def value_fraction_plain(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar value_fraction_plain -> the fraction clause without a tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    def value_fraction(self, items: list[TransformerItem]) -> TailedClause:
        """Grammar value_fraction -> pass through the typed clause."""
        return self._single_clause(items)

    @v_args(meta=True)
    def width_tailed(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar width_tailed -> the width clause and its tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def width_plain(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar width_plain -> the width clause without a tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    def width(self, items: list[TransformerItem]) -> TailedClause:
        """Grammar width -> pass through the typed clause."""
        return self._single_clause(items)

    @v_args(meta=True)
    def assign_colour_tailed(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar assign_colour_tailed -> the colour assignment and its tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def assign_colour_plain(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar assign_colour_plain -> the colour assignment without a tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    def assign_colour(self, items: list[TransformerItem]) -> TailedClause:
        """Grammar assign_colour -> pass through the typed clause."""
        return self._single_clause(items)

    @v_args(meta=True)
    def colour_style_tailed(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar colour_style_tailed -> the style clause and its tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def colour_style_plain(self, meta: Meta, items: list[TransformerItem]) -> TailedClause:
        """Grammar colour_style_plain -> the style clause without a tail."""
        return self._tailed_clause(items, self._shared_meta_span(meta))

    def colour_style(self, items: list[TransformerItem]) -> TailedClause:
        """Grammar colour_style -> pass through the typed clause."""
        return self._single_clause(items)

    def colour_assignments(self, items: list[TransformerItem]) -> tuple[TailedClause, ...]:
        """Grammar colour_assignments -> every colour assignment in order."""
        return tuple(item for item in items if isinstance(item, TailedClause))

    def _colour_spec(
        self,
        kind: Literal["outline", "fill"],
        items: list[TransformerItem],
        span: SourceSpan | None = None,
    ) -> ColourSpec:
        """Build the colour block from its width, assignments, and style clauses.

        Clause keys are compared through the identifier fold table, because the
        model keeps the written spelling and a source may write ``WIDTH_``. The
        grammar allows one ``Width_`` and one ``ColourStyle``; a repeat is
        rejected rather than silently overwriting the earlier clause and losing
        its tail.
        """
        width: TailedClause | None = None
        assignments: tuple[TailedClause, ...] = ()
        style: TailedClause | None = None
        for item in items:
            if isinstance(item, TailedClause):
                folded = fold_identifier(item.key)
                if folded == _WIDTH_KEY_FOLDED:
                    if width is not None:
                        raise ValueError("colour block has more than one Width_ clause")
                    width = item
                elif folded == _COLOUR_STYLE_FOLDED:
                    if style is not None:
                        raise ValueError("colour block has more than one ColourStyle clause")
                    style = item
            elif is_object_tuple(item):
                assignments = _require_tailed_clauses(item, "colour block")
        return ColourSpec(kind=kind, width=width, assignments=assignments, style=style, span=span)

    @v_args(meta=True)
    def outline_colour(self, meta: Meta, items: list[TransformerItem]) -> ColourSpec:
        """Grammar outline_colour -> the typed outline colour block."""
        return self._colour_spec("outline", items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def fill_colour(self, meta: Meta, items: list[TransformerItem]) -> ColourSpec:
        """Grammar fill_colour -> the typed fill colour block."""
        return self._colour_spec("fill", items, self._shared_meta_span(meta))

    def color_properties(self, items: list[TransformerItem]) -> ColourSpec:
        """Grammar color_properties -> pass through the single colour block."""
        for item in items:
            if isinstance(item, ColourSpec):
                return item
        raise ValueError(f"color_properties expected a colour block; got: {items!r}")

    def _box_graph_object(self, object_type: str, items: list[TransformerItem]) -> GraphObject:
        go = GraphObject(object_type)
        boxed = _box_item(items)
        if boxed is not None:
            box, coords = boxed
            go.properties[const.KEY_COORDS] = coords
            if box.coord_tails:
                go.properties[const.KEY_COORD_TAILS] = box.coord_tails
            if box.coord_clippings and any(box.coord_clippings):
                go.properties[const.KEY_COORD_CLIPPINGS] = box.coord_clippings
        tails = _tails_of(items)
        if tails:
            go.properties[const.KEY_TAILS] = tails
        self._apply_common_properties(go.properties, items)
        return go

    def _text_vars(self, items: list[TransformerItem]) -> list[VarRef]:
        """Bind each ``VarName`` marker to the text written immediately before it.

        A marker is a postfix of one ``text_content``. Binding the nearest
        earlier non-empty text let a marker reach past an empty string and take a
        caption it was not written after, so the rule is positional: the
        immediately preceding item (comments carry no text and are skipped) must
        be the text. A marker with no text before it is a grammar-legal shape;
        it is kept as an empty label instead of raising, because the transformer
        does not validate and the formatter can write it back.
        """
        text_vars: list[VarRef] = []
        for index, item in enumerate(items):
            if not (isinstance(item, Token) and item.type == const.TOKEN_VARNAME):
                continue
            previous = index - 1
            while previous >= 0 and is_comment_tree(items[previous]):
                previous -= 1
            candidate = items[previous] if previous >= 0 else None
            if isinstance(candidate, TextContent):
                text_vars.append(self._shared_varref(candidate.text, span=candidate.span))
            else:
                text_vars.append(self._shared_varref("", span=self._shared_token_span(item)))
        return text_vars

    def text_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar text_object -> GraphObject (TEXTOBJECT with its typed clauses)."""
        go = GraphObject(const.GRAMMAR_VALUE_TEXTOBJECT)
        boxed = _box_item(items)
        if boxed is not None:
            box, coords = boxed
            go.properties[const.KEY_COORDS] = coords
            if box.coord_tails:
                go.properties[const.KEY_COORD_TAILS] = box.coord_tails
            if box.coord_clippings and any(box.coord_clippings):
                go.properties[const.KEY_COORD_CLIPPINGS] = box.coord_clippings
        tails = _tails_of(items)
        if tails:
            go.properties[const.KEY_TAILS] = tails
        self._apply_common_properties(go.properties, items)
        _text_object_properties(go, items)
        text_vars = self._text_vars(items)
        if text_vars:
            go.properties[const.KEY_TEXT_VARS] = text_vars
        return go

    @v_args(meta=True)
    def text_content(self, meta: Meta, items: list[TransformerItem]) -> TextContent:
        """Grammar text_content -> the text and the span of its STRING token."""
        for it in items:
            if isinstance(it, str):
                return TextContent(it, self._shared_meta_span(meta))
        types = ", ".join(type(x).__name__ for x in items)
        raise ValueError(f"text_content expected a str; got: {types}")

    def rectangle_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar rectangle_object -> GraphObject (RECTANGLEOBJECT)."""
        return self._box_graph_object(const.GRAMMAR_VALUE_RECTANGLEOBJECT, items)

    def line_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar line_object -> GraphObject (LINEOBJECT)."""
        return self._box_graph_object(const.GRAMMAR_VALUE_LINEOBJECT, items)

    def oval_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar oval_object -> GraphObject (OVALOBJECT)."""
        return self._box_graph_object(const.GRAMMAR_VALUE_OVALOBJECT, items)

    def polygon_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar polygon_object -> GraphObject (POLYGONOBJECT)."""
        go = GraphObject(const.GRAMMAR_VALUE_POLYGONOBJECT)
        for it in items:
            if _is_string_list(it):
                go.properties[const.KEY_POLYGON_TYPE] = it
                break
        points = _polygon_points(items)
        if points:
            go.properties[const.KEY_POINTS] = points
        tails = _tails_of(items)
        if tails:
            go.properties[const.KEY_TAILS] = tails
        self._apply_common_properties(go.properties, items)
        return go

    def segment_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar segment_object -> GraphObject (SEGMENTOBJECT).

        A segment is one coordinate pair followed by a second one, so its
        per-value tail groups are the concatenation of both pairs'. The flat
        ``coords``/``segment_point`` keys keep the same split as before.
        """
        go = GraphObject(const.GRAMMAR_VALUE_SEGMENTOBJECT)
        groups: list[tuple[Tail, ...]] = []
        clipping_groups: list[tuple[NestedClipping, ...]] = []
        complete = True
        for item in items:
            if not isinstance(item, InterimCoords):
                continue
            if _is_coord_box(item.coords):
                go.properties[const.KEY_COORDS] = item.coords
            elif _is_coord_pair(item.coords) and const.KEY_SEGMENT_POINT not in go.properties:
                go.properties[const.KEY_SEGMENT_POINT] = item.coords
            if item.coord_tails is None or item.coord_clippings is None:
                complete = False
            else:
                groups.extend(item.coord_tails)
                clipping_groups.extend(item.coord_clippings)
        if complete and groups:
            go.properties[const.KEY_COORD_TAILS] = tuple(groups)
        if complete and any(clipping_groups):
            go.properties[const.KEY_COORD_CLIPPINGS] = tuple(clipping_groups)
        tails = _tails_of(items)
        if tails:
            go.properties[const.KEY_TAILS] = tails
        self._apply_common_properties(go.properties, items)
        return go

    def composite_object(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar composite_object -> GraphObject (COMPOSITEOBJECT).

        The marker takes only the layer clause (``Layer_ = <int>``); the layer is
        stored under the same key ``common_properties`` uses for other objects.
        """
        go = GraphObject(const.GRAMMAR_VALUE_COMPOSITEOBJECT)
        for it in items:
            if isinstance(it, int) and not isinstance(it, bool):
                go.properties[const.KEY_LAYER] = it
        return go

    def connection_node(self, items: list[TransformerItem]) -> GraphObject:
        """Grammar connection_node -> positioned ConnectionNode graph object."""
        values = [
            item if isinstance(item, float) else float(item)
            for item in items
            if isinstance(item, (int, float)) and not isinstance(item, bool)
        ]
        if len(values) < 2:
            types = ", ".join(type(x).__name__ for x in items)
            raise ValueError(f"connection_node expected two REAL coordinates; got: {types}")
        go = GraphObject(const.GRAMMAR_VALUE_CONNECTIONNODE)
        go.properties[const.KEY_COORDS] = (values[0], values[1])
        return go

    def connection_node_bare(self, _items: list[TransformerItem]) -> GraphObject:
        """Grammar connection_node_bare -> standalone ConnectionNode object."""
        return GraphObject(const.GRAMMAR_VALUE_CONNECTIONNODE)

    @v_args(meta=True)
    def graph_object(self, meta: Meta, items: list[TransformerItem]) -> GraphObject:
        """Grammar graph_object -> GraphObject with its span.

        The rule wraps one concrete object rule. A ``Layer_`` is written inside
        that rule's ``common_properties`` and arrives on the object, never as a
        separate child here, so there is no layer to apply.
        """
        for item in items:
            if isinstance(item, GraphObject):
                item.span = self._shared_meta_span(meta)
                return item
        types = ", ".join(type(x).__name__ for x in items)
        raise ValueError(f"graph_object expected a GraphObject in items; got: {types}")

    def graph_objects(self, items: list[TransformerItem]) -> list[GraphObject]:
        """Grammar graph_objects -> list of GraphObjects.

        ``graph_objects: GRAPHOBJECTS ":" (comments | graph_object)+`` takes no
        section-level layer: each object's layer comes from its own
        ``common_properties``, which is where the source writes it.
        """
        return [item for item in items if isinstance(item, GraphObject)]

    def interact_objects(self, items: list[TransformerItem]) -> list[InteractObject]:
        """Grammar interact_objects -> list of InteractObjects."""
        out: list[InteractObject] = []
        for it in items:
            if isinstance(it, InteractObject):
                out.append(it)
            elif is_tree(it):
                for child in tree_children(it):
                    if isinstance(child, InteractObject):
                        out.append(child)
        return out

    def combutproc_tail(self, items: list[TransformerItem]) -> TransformerItem:
        """Grammar combutproc_tail -> pass through the single tail item.

        Without this unwrap, every tail would stay a raw ``combutproc_tail``
        Tree and the assignment/flag/enable/layer content would be silently lost.
        """
        for item in items:
            return item
        raise ValueError("combutproc_tail expected a tail item; got no items")

    @v_args(meta=True)
    def combutproc_item(self, meta: Meta, items: list[TransformerItem]) -> InteractObject:
        """Grammar combutproc_item -> InteractObject (procedure interactor).

        The rule accepts ``ComButProc_`` and ``ProcedureInteract``, and the two
        are kept as written: ``InteractObject.type`` is the written spelling for
        every interactor, so the formatter can write the keyword back and
        ``InteractObject.kind`` provides the folded comparison.
        """
        itype = const.GRAMMAR_VALUE_COMBUTPROC
        coords: list[CoordPair | CoordBox] = []
        procedure: ProcedureCall | None = None
        layers: list[int] = []
        assigns: list[AssignClause] = []
        enables: list[EnableClause] = []
        flags: list[FlagClause] = []
        colours: list[ColourSpec] = []
        for item in items:
            if isinstance(item, Token):
                if item.type in _PROCEDURE_INTERACTOR_TOKENS:
                    itype = str(item)
                continue
            if isinstance(item, InterimCoords):
                coords.append(_coords_value(item.coords))
            elif isinstance(item, ProcedureCall):
                procedure = item
            elif isinstance(item, int) and not isinstance(item, bool):
                layers.append(item)
            elif isinstance(item, AssignClause):
                assigns.append(item)
            elif isinstance(item, EnableClause):
                enables.append(item)
            elif isinstance(item, FlagClause):
                flags.append(item)
            elif isinstance(item, ColourSpec):
                colours.append(item)

        properties: InteractProperties = {const.KEY_COORDS: coords or None}
        groups = _coordinate_groups(items)
        if groups:
            properties[const.KEY_COORD_TAILS] = groups
        clipping_groups = _coordinate_clipping_groups(items)
        if any(clipping_groups):
            properties[const.KEY_COORD_CLIPPINGS] = clipping_groups
        if procedure is not None:
            properties[const.KEY_PROCEDURE] = procedure
        if layers:
            properties[const.KEY_LAYERS] = layers
        if assigns:
            properties[const.KEY_ASSIGNS] = assigns
        if enables:
            properties[const.KEY_ENABLES] = enables
        if flags:
            properties[const.KEY_FLAGS] = flags
        if colours:
            properties[const.KEY_COLOURS] = colours
        tails = _combutproc_tails(items, procedure)
        if tails:
            properties[const.KEY_TAILS] = tails
        return InteractObject(
            type=itype,
            properties=properties,
            span=self._shared_meta_span(meta),
        )

    def procedure_args(self, items: list[TransformerItem]) -> list[Tail]:
        """Grammar procedure_args -> one procedure argument per ``proc_atom``."""
        return [require_tail(item, "procedure_args") for item in items if not isinstance(item, Token)]

    @v_args(meta=True)
    def procedure_call(self, meta: Meta, items: list[TransformerItem]) -> ProcedureCall:
        """Grammar procedure_call -> procedure name and its argument list."""
        name: str | None = None
        args: list[Tail] = []
        for it in items:
            if name is None and isinstance(it, str):
                name = str(it)
            elif is_item_list(it):
                args.extend(require_tail(arg, "procedure_call") for arg in it)
            else:
                args.append(require_tail(it, "procedure_call"))
        if name is None:
            raise ValueError(f"procedure_call missing name; got: {items!r}")
        return ProcedureCall(name=name, args=tuple(args), span=self._shared_meta_span(meta))

    def _enable_clause(self, items: list[TransformerItem], span: SourceSpan | None = None) -> EnableClause:
        enabled = True
        saw_flag = False
        tail: Tail | None = None
        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, bool) and not saw_flag:
                enabled = item
                saw_flag = True
            else:
                tail = require_tail(item, "enable")
        return EnableClause(enabled=enabled, tail=tail, span=span)

    @v_args(meta=True)
    def enable(self, meta: Meta, items: list[TransformerItem]) -> EnableClause:
        """Grammar enable -> ENABLE_PREFIX '=' BOOL (invar | enable_expression)?

        The tail is optional: `Enable_ = True` is legal on a graph object. When
        present it is either an InVar_/OutVar_ tail or a parenthesised
        expression, the latter written by the compressor as
        `Enable_ = True : ( NOT EnableVar)`.
        """
        return self._enable_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def enable_interact(self, meta: Meta, items: list[TransformerItem]) -> EnableClause:
        """Grammar enable_interact -> ENABLE_PREFIX '=' BOOL invar.

        Interact objects require the InVar_/OutVar_ tail and reject a
        parenthesised one with AliasSym Expected, which is why this is a
        separate rule from `enable`.
        """
        return self._enable_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def enable_combut(self, meta: Meta, items: list[TransformerItem]) -> EnableClause:
        """Grammar enable_combut -> ENABLE_PREFIX '=' BOOL enable_expression."""
        return self._enable_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def module_in_view(self, meta: Meta, items: list[TransformerItem]) -> ModuleInViewClause:
        """Grammar module_in_view -> MODULE_IN_VIEW_KW '=' BOOL [tail].

        The value accepts True/False only and is stored in a field of its own:
        Module_In_View and Enable_ are distinct properties.
        """
        in_view = False
        saw_flag = False
        tail: Tail | None = None
        for item in items:
            if isinstance(item, Token):
                continue
            if isinstance(item, bool) and not saw_flag:
                in_view = item
                saw_flag = True
            else:
                tail = require_tail(item, "module_in_view")
        return ModuleInViewClause(in_view=in_view, tail=tail, span=self._shared_meta_span(meta))

    def enable_expression(self, items: list[TransformerItem]) -> Tail:
        """Grammar enable_expression -> expression within enable context."""
        for it in items:
            if not isinstance(it, Token):
                return require_tail(it, "enable_expression")
        raise ValueError(f"enable_expression expected an expression child; got: {items}")

    def interact_type_simple(self, items: list[TransformerItem]) -> str:
        """Grammar interact_type_simple -> the interactor type name."""
        for item in items:
            if isinstance(item, Token):
                return str(item)
        for item in items:
            if isinstance(item, str):
                return item
        raise ValueError(f"interact_type_simple expected an interactor token; got: {items!r}")

    def interact_body(self, items: list[TransformerItem]) -> InteractBodyEntry:
        """Grammar interact_body -> the one typed payload the line produced."""
        for item in items:
            if not isinstance(item, Token):
                return _require_interact_body_entry(item, "interact_body")
        raise ValueError(f"interact_body expected a non-Token child; got: {items!r}")

    def interact_body_seq(self, items: list[TransformerItem]) -> list[InteractBodyEntry]:
        """Grammar interact_body_seq -> typed body entries in source order.

        A ``comments`` run becomes one ``CodeComment`` per comment, and every
        other line is already a typed payload when this rule runs.
        """
        body: list[InteractBodyEntry] = []
        for item in items:
            if is_comment_tree(item):
                body.extend(code_comments_from_run(item, self._shared_span_values))
            else:
                body.append(_require_interact_body_entry(item, "interact_body_seq"))
        return body

    @v_args(meta=True)
    def interact_simple_item(self, meta: Meta, items: list[TransformerItem]) -> InteractObject:
        """Grammar interact_simple_item -> InteractObject (button, checkbox, textbox, etc.)."""
        itype: str | None = None
        coords: list[CoordPair | CoordBox] = []
        body: list[InteractBodyEntry] = []
        for index, item in enumerate(items):
            if index == 0 and isinstance(item, str):
                itype = item
            elif isinstance(item, InterimCoords):
                coords.append(_coords_value(item.coords))
            elif is_item_list(item):
                body.extend(_require_interact_body_entry(entry, "interact_simple_item") for entry in item)
        if itype is None:
            types = ", ".join(type(x).__name__ for x in items)
            raise ValueError(f"interact_simple_item expected an interactor type token; got: {types}")
        properties: InteractProperties = {
            const.KEY_COORDS: coords or None,
            const.KEY_BODY: body or None,
        }
        groups = _coordinate_groups(items)
        if groups:
            properties[const.KEY_COORD_TAILS] = groups
        clipping_groups = _coordinate_clipping_groups(items)
        if any(clipping_groups):
            properties[const.KEY_COORD_CLIPPINGS] = clipping_groups
        tails = _tails_of(items[1:], bare_literals=True)
        if tails:
            properties[const.KEY_TAILS] = tails
        return InteractObject(type=itype, properties=properties, span=self._shared_meta_span(meta))

    def _assign_clause(self, items: list[TransformerItem], span: SourceSpan | None = None) -> AssignClause:
        name: str | None = None
        value: SLExpression | None = None
        tail: Tail | None = None
        for item in items:
            if name is None and isinstance(item, str):
                name = str(item)
            elif value is None:
                value = require_expression(item, "interact assignment")
            else:
                tail = require_tail(item, "interact assignment")
        if name is None or value is None:
            raise ValueError(f"interact assignment expected a name and a value; got: {items!r}")
        return AssignClause(name=name, value=value, tail=tail, span=span)

    @v_args(meta=True)
    def interact_assign_variable_tailed(self, meta: Meta, items: list[TransformerItem]) -> AssignClause:
        """Grammar interact_assign_variable_tailed -> variable assignment with tail."""
        return self._assign_clause(items, self._shared_meta_span(meta))

    @v_args(meta=True)
    def interact_assign_variable_plain(self, meta: Meta, items: list[TransformerItem]) -> AssignClause:
        """Grammar interact_assign_variable_plain -> variable assignment without tail."""
        return self._assign_clause(items, self._shared_meta_span(meta))

    def interact_assign_variable(self, items: list[TransformerItem]) -> AssignClause:
        """Grammar interact_assign_variable -> the typed assignment payload."""
        for it in items:
            if isinstance(it, AssignClause):
                return it
        raise ValueError(f"interact_assign_variable expected an assignment payload; got: {items}")

    @v_args(meta=True)
    def interact_flag(self, meta: Meta, items: list[TransformerItem]) -> FlagClause:
        """Grammar interact_flag -> flag with a name and an optional tail.

        The flag name is the leading NAME terminal (or the bare ``TextObject``
        keyword), which arrives as a ``str`` after token coercion and must land
        in ``name`` rather than ``tail``. The grammar accepts no literal after
        the flag, so nothing else is stored.
        """
        name: str | None = None
        tail: Tail | None = None
        for it in items:
            if name is None and isinstance(it, str):
                name = str(it)
            elif not isinstance(it, Token):
                tail = require_tail(it, "interact_flag")
        if name is None:
            raise ValueError(f"interact_flag expected a flag name; got: {items!r}")
        return FlagClause(name=name, tail=tail, span=self._shared_meta_span(meta))

    @v_args(meta=True)
    def interact_scale_selector(self, meta: Meta, items: list[TransformerItem]) -> ScaleSelector:
        """Grammar interact_scale_selector -> scale mode."""
        for it in items:
            if isinstance(it, Token):
                folded = str(it).casefold()
                if folded == const.GRAMMAR_VALUE_RELATIVE.casefold():
                    return ScaleSelector("relative", self._shared_meta_span(meta))
                if folded == const.GRAMMAR_VALUE_ABS.casefold():
                    return ScaleSelector("abs", self._shared_meta_span(meta))
        raise ValueError(f"interact_scale_selector expected Relative_/Abs_; got: {items!r}")

    @v_args(meta=True)
    def alignment(self, meta: Meta, items: list[TransformerItem]) -> Alignment:
        """Grammar alignment -> the left, centre, or right body marker."""
        token = next((item for item in items if isinstance(item, Token)), None)
        if token is None:
            raise ValueError(f"alignment expected LeftAligned/CenterAligned/RightAligned; got: {items!r}")
        folded = str(token).casefold()
        if folded == const.GRAMMAR_VALUE_LEFTALIGNED.casefold():
            return Alignment("left", self._shared_meta_span(meta))
        if folded == const.GRAMMAR_VALUE_CENTERALIGNED.casefold():
            return Alignment("center", self._shared_meta_span(meta))
        if folded == const.GRAMMAR_VALUE_RIGHTALIGNED.casefold():
            return Alignment("right", self._shared_meta_span(meta))
        raise ValueError(f"alignment expected LeftAligned/CenterAligned/RightAligned; got: {token}")

    @v_args(meta=True)
    def interact_pick_button(self, meta: Meta, items: list[TransformerItem]) -> PickButton:
        """Grammar interact_pick_button -> pick-button clause.

        `VarName` is a postfix marker, so the string is a reference when it is
        present and a literal otherwise.
        """
        text: str | None = None
        has_reference = False
        for it in items:
            # Lark tokens subclass ``str``, so the token check must come first.
            if isinstance(it, Token):
                if it.type == const.TOKEN_VARNAME:
                    has_reference = True
                continue
            if isinstance(it, str) and text is None:
                text = it
        if text is None:
            raise ValueError(f"interact_pick_button expected a STRING; got: {items!r}")
        reference = self._shared_varref(text, span=self._shared_meta_span(meta)) if has_reference else None
        return PickButton(value=text, reference=reference, span=self._shared_meta_span(meta))

    def interact_value_line(self, items: list[TransformerItem]) -> Tail:
        """Grammar interact_value_line -> the single value or bound tail."""
        for item in items:
            if not isinstance(item, Token):
                return require_tail(item, "interact_value_line")
        raise ValueError(f"interact_value_line expected a value; got: {items!r}")

    def layer_info(self, items: list[TransformerItem]) -> int:
        """Grammar layer_info -> int layer number with literal metadata.

        The value is a :class:`LayerInfo`, an ``IntLiteral`` subclass, so a
        formatter can still tell a ``Layer_ = 2`` line from a literal ``2``
        body value while a clamped source token keeps its span and written text.
        """
        for it in items:
            if isinstance(it, IntLiteral):
                if it.clamped:
                    return LayerInfo(int(it), it.span, it.clamped, it.written)
                return int(it)
            if isinstance(it, int) and not isinstance(it, bool):
                return int(it)
        raise ValueError(f"layer_info expected an int; got: {items}")

    def seq_control_opt(self, items: list[TransformerItem]) -> TransformerTree:
        """Grammar seq_control_opt -> Tree of optional SEQ_CONTROL/SEQTIMER."""
        return Tree[object](const.KEY_SEQ_CONTROL_OPS, items)

    def codeblock_coord(self, items: list[TransformerItem]) -> tuple[float, float]:
        """Grammar codeblock_coord -> (x, y) coordinate pair."""
        items_filtered: list[object] = [v for v in items if not isinstance(v, Token)]
        if len(items_filtered) < 2:
            raise ValueError(f"codeblock_coord expected 2 coordinate values; got {len(items_filtered)}")
        return (_as_float(items_filtered[0]), _as_float(items_filtered[1]))

    def objsizedef(self, items: list[TransformerItem]) -> tuple[float, float]:
        """Grammar objsizedef -> (width, height) size pair."""
        items_filtered: list[object] = [v for v in items if not isinstance(v, Token)]
        if len(items_filtered) < 2:
            raise ValueError(f"objsizedef expected 2 size values; got {len(items_filtered)}")
        return (_as_float(items_filtered[0]), _as_float(items_filtered[1]))


GraphicsInteractMixin = _GraphicsInteractMixin

__all__ = ["GraphicsInteractMixin"]
