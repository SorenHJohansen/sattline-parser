"""Module layout and module-definition helpers for the SattLine transformer."""

from __future__ import annotations

from typing import Literal

from lark import Token
from lark.tree import Meta

from sattline_parser.models.ast_model import GraphObject, InteractObject, ModuleDef
from sattline_parser.models.clauses import (
    ClippingClause,
    CoordPair,
    NestedClipping,
    NestedClippingValue,
    ZoomLimits,
)
from sattline_parser.models.tails import LitStringTail, Tail, VarTail

from ._module_shared import (
    OUTVAR_TOKEN,
    PREFIX_TOKENS,
    CoordTail,
    InterimCoords,
    TransformerItem,
    TransformSharingMixin,
    coord_pair,
    is_coord_box,
    is_item_list,
    require_tail,
    v_args,
)
from ._payloads import (
    ClipValue,
    CoordinateClipping,
    Grid,
    ModuleOptions,
    TwoLayers,
    Zoomable,
)


def _module_options(items: list[TransformerItem]) -> ModuleOptions:
    """Merge every option payload that reached a ``moduledef_option(s)`` rule."""
    merged = ModuleOptions()
    for payload in items:
        if isinstance(payload, ModuleOptions):
            merged = merged.merge(payload)
        else:
            merged = merged.merge(ModuleOptions.from_option(payload))
    return merged


def _split_coordinate_items(items: list[TransformerItem]) -> tuple[list[float], list[Tail]]:
    """Split a ``coordinates``/``invoke_coord`` run into numbers and tails.

    ``CoordTail`` wrappers keep numeric literal tails out of the coordinate
    values, which matters because Lark drops the separating commas.
    """
    values: list[float] = []
    tails: list[Tail] = []
    for item in items:
        if isinstance(item, CoordTail):
            tails.append(item.value)
        elif isinstance(item, CoordinateClipping):
            tails.extend(item.tails)
        elif isinstance(item, (int, float)):
            values.append(item if isinstance(item, float) else float(item))
    return values, tails


def _coordinate_tail_groups(items: list[TransformerItem]) -> tuple[tuple[Tail, ...], ...]:
    """The tails that follow each coordinate value, index-aligned with the values.

    ``CoordTail`` wrappers are positional: a tail that appears after one REAL and
    before the next belongs to that value. A nested ``ClippingBounds`` annotation
    contributes its tails to the value it follows, the same way it contributes to
    the flat view. The result always has one group per REAL, so a caller can place
    every tail where it was written.
    """
    groups: list[list[Tail]] = []
    for item in items:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            groups.append([])
        elif isinstance(item, CoordTail):
            if groups:
                groups[-1].append(item.value)
        elif isinstance(item, CoordinateClipping) and groups:
            groups[-1].extend(item.tails)
    return tuple(tuple(group) for group in groups)


def _coordinate_clipping_groups(items: list[TransformerItem]) -> tuple[tuple[NestedClipping, ...], ...]:
    """The nested ``ClippingBounds`` annotations that follow each coordinate value.

    Index-aligned with the REAL values the same way ``_coordinate_tail_groups``
    is. An annotation keeps the values it carries, including each value's own
    tail, so a formatter can write the annotation back instead of dropping it.
    """
    groups: list[list[NestedClipping]] = []
    for item in items:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            groups.append([])
        elif isinstance(item, CoordinateClipping) and groups:
            groups[-1].append(
                NestedClipping(tuple(NestedClippingValue(value.value, value.tail) for value in item.values))
            )
    return tuple(tuple(group) for group in groups)


def _float_values(items: list[TransformerItem]) -> list[float]:
    return [item if isinstance(item, float) else float(item) for item in items if isinstance(item, (int, float))]


def _require_all[T](items: list[TransformerItem], expected: type[T], context: str) -> list[T]:
    values: list[T] = []
    for item in items:
        if not isinstance(item, expected):
            raise ValueError(f"{context} expected {expected.__name__} items; got {type(item).__name__}")
        values.append(item)
    return values


class ModuleLayoutMixin(TransformSharingMixin):
    """Mixin providing module layout and ModuleDef transformation methods."""

    def origo_coord(self, items: list[TransformerItem]) -> list[TransformerItem]:
        """Grammar origo_coord -> coordinate values list."""
        return items

    def size(self, items: list[TransformerItem]) -> list[TransformerItem]:
        """Grammar size -> size values list."""
        return items

    def coordinates(self, items: list[TransformerItem]) -> InterimCoords:
        """Grammar coordinates -> (x, y) with optional coordinate tails.

        The per-coordinate split is kept as well as the flat tail list, so a
        polygon point can say which of its two values a tail belongs to.
        """
        nums, tails = _split_coordinate_items(items)
        if len(nums) < 2:
            raise ValueError(f"coordinates missing REAL values (got {len(nums)})")
        return InterimCoords(
            (nums[0], nums[1]),
            tails or None,
            coord_tails=_coordinate_tail_groups(items)[:2],
            coord_clippings=_coordinate_clipping_groups(items)[:2],
        )

    def origo_size_pair(self, items: list[TransformerItem]) -> InterimCoords:
        """Grammar origo_size_pair -> ((x, y), (w, h)) with coordinate tails.

        The per-corner split is kept as well as the flat list, so a clipping
        clause can say which of its four values a tail belongs to.
        """
        coords: list[CoordPair] = []
        tails: list[Tail] = []
        corner_groups: list[tuple[Tail, ...]] = []
        clipping_groups: list[tuple[NestedClipping, ...]] = []
        complete = True
        for item in items:
            if not isinstance(item, InterimCoords):
                continue
            pair = coord_pair(item.coords)
            if pair is not None:
                coords.append(pair)
                if item.tails:
                    tails.extend(item.tails)
                if item.coord_tails is None or item.coord_clippings is None:
                    complete = False
                else:
                    corner_groups.extend(item.coord_tails)
                    clipping_groups.extend(item.coord_clippings)
        if len(coords) != 2:
            raise ValueError(f"origo_size_pair expected 2 coordinate pairs, found {len(coords)}")
        return InterimCoords(
            (coords[0], coords[1]),
            tails or None,
            coord_tails=tuple(corner_groups) if complete and len(corner_groups) == 4 else None,
            coord_clippings=tuple(clipping_groups) if complete and len(clipping_groups) == 4 else None,
        )

    def invoke_coord(self, items: list[TransformerItem]) -> InterimCoords:
        """Grammar invoke_coord -> five-value invocation coordinate with tails."""
        nums, tails = _split_coordinate_items(items)
        if len(nums) < 5:
            raise ValueError(f"invoke_coord expected 5 REALs, found {len(nums)}")
        return InterimCoords(
            (nums[0], nums[1], nums[2], nums[3], nums[4]),
            tails or None,
            coord_tails=_coordinate_tail_groups(items),
            coord_clippings=_coordinate_clipping_groups(items),
        )

    @v_args(meta=True)
    def coord_invar_tail(self, meta: Meta, items: list[TransformerItem]) -> CoordTail:
        """Grammar coord_invar_tail -> one bound or computed coordinate tail."""
        saw_prefix = False
        direction: Literal["in", "out"] = "in"
        value: object | None = None
        for item in items:
            if isinstance(item, Token):
                if item.type == OUTVAR_TOKEN:
                    direction = "out"
                if item.type in PREFIX_TOKENS:
                    saw_prefix = True
                continue
            if value is None:
                value = item
        if value is None:
            raise ValueError("coord_invar_tail expected connected variable or value")
        if not saw_prefix:
            return CoordTail(require_tail(value, "coord_invar_tail"))
        if not isinstance(value, (str, bool, int, float, LitStringTail)):
            raise ValueError(f"coord_invar_tail expected a literal after InVar_/OutVar_; got: {value!r}")
        return CoordTail(VarTail(direction, value, self._shared_meta_span(meta)))

    def coord_clippingbounds(self, items: list[TransformerItem]) -> CoordinateClipping:
        """Grammar coord_clippingbounds -> the nested clipping specification."""
        for item in items:
            if isinstance(item, CoordinateClipping):
                return item
        raise ValueError("coord_clippingbounds expected clip values; got no payload")

    def clip_value_tailed(self, items: list[TransformerItem]) -> ClipValue:
        """Grammar clip_value_tailed -> a numeric value and its coordinate tail."""
        raw = next((item for item in items if isinstance(item, (int, float))), None)
        if not isinstance(raw, (int, float)):
            raise ValueError("clip_value_tailed expected a REAL value")
        value = raw if isinstance(raw, float) else float(raw)
        tail = next((item.value for item in items if isinstance(item, CoordTail)), None)
        return ClipValue(value, tail)

    def clip_value_plain(self, items: list[TransformerItem]) -> ClipValue:
        """Grammar clip_value_plain -> a numeric value without a tail."""
        raw = next((item for item in items if isinstance(item, (int, float))), None)
        if not isinstance(raw, (int, float)):
            raise ValueError("clip_value_plain expected a REAL value")
        value = raw if isinstance(raw, float) else float(raw)
        return ClipValue(value)

    def clip_value(self, items: list[TransformerItem]) -> ClipValue:
        """Grammar clip_value -> pass through the single clip value."""
        for item in items:
            if isinstance(item, ClipValue):
                return item
        raise ValueError("clip_value expected a clip value payload")

    def clip_values(self, items: list[TransformerItem]) -> CoordinateClipping:
        """Grammar clip_values -> every nested clipping value."""
        return CoordinateClipping(tuple(item for item in items if isinstance(item, ClipValue)))

    @v_args(meta=True)
    def clippingbounds(self, meta: Meta, items: list[TransformerItem]) -> ClippingClause:
        """Grammar clippingbounds -> the resolved corners and their corner tails."""
        for item in items:
            if isinstance(item, InterimCoords):
                if not is_coord_box(item.coords):
                    raise ValueError("clippingbounds expected a coordinate box payload")
                return ClippingClause(
                    item.coords,
                    tuple(item.tails or ()),
                    self._shared_meta_span(meta),
                    corner_tails=item.coord_tails or (),
                    corner_clippings=item.coord_clippings or (),
                )
        raise ValueError("clippingbounds expected a payload; got no items")

    @v_args(meta=True)
    def zoomlimits(self, meta: Meta, items: list[TransformerItem]) -> ZoomLimits:
        """Grammar zoomlimits -> min/max zoom values."""
        values = _float_values(items)
        if len(values) < 2:
            raise ValueError(f"zoomlimits expected two REAL values; got: {items!r}")
        return ZoomLimits(values[-2], values[-1], self._shared_meta_span(meta))

    def ZOOMABLE(self, _: object) -> Zoomable:
        """Grammar ZOOMABLE -> the module's zoomable marker."""
        return Zoomable()

    def grid(self, items: list[TransformerItem]) -> Grid:
        """Grammar grid -> the grid spacing value."""
        nums: list[float] = []
        for value in items:
            if isinstance(value, Token):
                continue
            if isinstance(value, (int, float, str)):
                try:
                    nums.append(value if isinstance(value, float) else float(value))
                except ValueError as exc:
                    raise ValueError(f"grid expected a numeric value; got {type(value).__name__}: {value!r}") from exc
                continue
            raise ValueError(f"grid expected a numeric value; got {type(value).__name__}: {value!r}")

        if not nums:
            types = ", ".join(type(x).__name__ for x in items)
            raise ValueError(f"grid expected at least one numeric value; got: {types}")

        return Grid(nums[-1])

    def two_layers(self, items: list[TransformerItem]) -> TwoLayers:
        """Grammar two_layers -> the zoom level that switches to layer 2.

        The rule is ``TWO_LAYERS LAYERLIMIT "=" REAL``; the value is the zoom
        level at which the module switches from displaying layer 1 to layer 2.
        It must never be dropped (it feeds ``ModuleDef.layer_limit``).
        """
        values = _float_values(items)
        if not values:
            types = ", ".join(type(x).__name__ for x in items)
            raise ValueError(f"two_layers expected a numeric layer value; got: {types}")
        return TwoLayers(values[-1])

    def moduledef_option(self, items: list[TransformerItem]) -> ModuleOptions:
        """Grammar moduledef_option -> the option as a ``ModuleOptions`` delta."""
        return _module_options(items)

    def moduledef_opts(self, items: list[TransformerItem]) -> ModuleOptions:
        """Grammar moduledef_opts -> every module option merged into one payload."""
        return _module_options(items)

    @staticmethod
    def _apply_clipping_bounds(module_def: ModuleDef, clause: ClippingClause) -> None:
        """Record the ``ClippingBounds`` clause on the module definition.

        The clause keeps both the resolved corners and the tails attached to
        them, so no parallel ``tails`` view is written.
        """
        module_def.clipping = clause

    @staticmethod
    def _apply_module_options(module_def: ModuleDef, options: ModuleOptions) -> None:
        if options.layer_limit is not None:
            module_def.layer_limit = options.layer_limit
        if options.zoom_limits is not None:
            module_def.zoom_limits = (options.zoom_limits.minimum, options.zoom_limits.maximum)
        if options.zoomable:
            module_def.zoomable = True
        if options.grid is not None:
            module_def.grid = options.grid

    @v_args(meta=True)
    def moduledef(self, meta: Meta, items: list[TransformerItem]) -> ModuleDef:
        """Grammar moduledef -> ModuleDef with graphics, layout, and interact objects."""
        module_def = ModuleDef()
        module_def.span = self._shared_meta_span(meta)
        for it in items:
            if isinstance(it, ClippingClause):
                self._apply_clipping_bounds(module_def, it)
            elif isinstance(it, ModuleOptions):
                self._apply_module_options(module_def, it)
            elif is_item_list(it) and it:
                if isinstance(it[0], GraphObject):
                    module_def.graph_objects = _require_all(it, GraphObject, "moduledef graph objects")
                elif isinstance(it[0], InteractObject):
                    module_def.interact_objects = _require_all(it, InteractObject, "moduledef interact objects")
        return module_def


__all__ = ["ModuleLayoutMixin"]
