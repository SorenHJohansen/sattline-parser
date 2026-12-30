"""AST model definitions and formatting helpers."""

from __future__ import annotations

import contextlib
import dataclasses
import textwrap
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import ClassVar, Literal, Self

from ..names import fold_identifier
from ._ast_model_support import (
    InitValue,
    code_comment_list,
    code_item_list,
    datatype_def_list,
    graph_object_list,
    interact_object_list,
    module_declaration_list,
    module_section_list,
    moduletype_def_list,
    parameter_mapping_list,
    render_base_picture,
    render_datatype,
    render_equation,
    render_frame_module,
    render_module_code,
    render_moduletype_def,
    render_moduletype_instance,
    render_sequence,
    render_single_module,
    sfc_body_list,
    submodule_list,
    variable_list,
)
from ._schema import install_public_schema, model_view, model_view_optional
from .clauses import ClippingClause, ModuleArguments, NestedClipping
from .datecode import effective_datecode
from .expressions import (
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
    SLStmt,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from .freeze import CanonicalFrozenNode, FrozenNode, freeze_ast
from .header import HeaderInfo
from .properties import (
    GraphProperties,
    InteractProperties,
    graph_properties,
    interact_properties,
)
from .tails import Tail, tail_list

__all__ = [
    "Assignment",
    "BasePicture",
    "BinOp",
    "BoolOp",
    "CodeComment",
    "CodeItem",
    "Compare",
    "DataType",
    "Equation",
    "FloatLiteral",
    "FrameModule",
    "FuncCall",
    "FuncCallStmt",
    "GraphObject",
    "GraphicsBinding",
    "IfStmt",
    "IntLiteral",
    "InteractObject",
    "LayerInfo",
    "MappingSource",
    "ModuleCode",
    "ModuleDef",
    "ModuleHeader",
    "ModuleSection",
    "ModuleTypeDef",
    "ModuleTypeInstance",
    "NotOp",
    "ParameterMapping",
    "SFCAlternative",
    "SFCBodyItem",
    "SFCCodeBlocks",
    "SFCFork",
    "SFCParallel",
    "SFCStep",
    "SFCSubsequence",
    "SFCTransition",
    "SFCTransitionSub",
    "SLExpression",
    "SLStmt",
    "ScalarDatatype",
    "Sequence",
    "SingleModule",
    "SourceSpan",
    "TernaryOp",
    "UnaryOp",
    "VarRef",
    "Variable",
]


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A source range in the *original* (un-preprocessed) source text.

    ``start`` and ``end`` are zero-based character offsets into the original
    source, with ``end`` exclusive. ``line`` and ``column`` are one-based and
    describe the start of the span (``line`` starting at 1, ``column`` starting
    at 1). All positions refer to the original source even when the text was
    compressed/decoded before parsing (see ``sattline_parser.source_document``).
    """

    start: int
    end: int
    line: int
    column: int
    _immutable_leaf: ClassVar[bool] = True

    def __reduce__(self) -> tuple[type[Self], tuple[int, int, int, int]]:
        return (type(self), (self.start, self.end, self.line, self.column))


# CodeItem: the element type of Equation.code and SFCCodeBlocks enter/active/exit.
# SFCBodyItem: the element type of Sequence.code (SFC structure nodes + comments).
type CodeItem = Assignment | FuncCallStmt | IfStmt | CodeComment
type SFCBodyItem = (
    SFCStep | SFCTransition | SFCTransitionSub | SFCAlternative | SFCParallel | SFCSubsequence | CodeComment
)


class IntLiteral(int):
    """An integer literal that keeps its source position and written spelling.

    Equality is the inherited numeric one, so ``IntLiteral(1) == 1`` and
    ``IntLiteral(1) == FloatLiteral(1.0)`` are both true. The written form is
    not part of equality: read ``span``, ``written``, or ``type(value)`` when the
    spelling (``1`` versus ``1.0``) matters.

    ``value`` is the value the model keeps. A literal outside the 32-bit range
    is normalised to the nearest bound, so ``2147483648`` is stored as
    ``2147483647`` with ``clamped=True``; ``written`` still holds the text the
    source wrote, which is what a diagnostic quotes. The normalisation is the
    parser's own, not a claim about what the language stores.
    """

    _source_literal = True
    span: SourceSpan | None
    clamped: bool
    written: str | None

    def __new__(
        cls,
        value: int,
        span: SourceSpan | None = None,
        clamped: bool = False,
        written: str | None = None,
    ) -> Self:
        obj = int.__new__(cls, value)
        object.__setattr__(obj, "span", span)
        object.__setattr__(obj, "clamped", clamped)
        object.__setattr__(obj, "written", written)
        return obj

    def __setattr__(self, name: str, value: object) -> None:
        raise dataclasses.FrozenInstanceError(f"cannot assign to field {name!r} on a literal")

    def __delattr__(self, name: str) -> None:
        raise dataclasses.FrozenInstanceError(f"cannot delete field {name!r} on a literal")

    def __reduce__(self) -> tuple[type[Self], tuple[int, SourceSpan | None, bool, str | None]]:
        return (type(self), (int(self), self.span, self.clamped, self.written))


class LayerInfo(IntLiteral):
    """The ``Layer_ = <int>`` value, with the literal's source metadata.

    It stays an ``int`` subclass so existing layer consumers compare and render
    it as a number, while the formatter can still tell a layer clause from a
    literal body value and the validator can report a clamped source token.
    """


class FloatLiteral(float):
    """A real literal that keeps its source position and written spelling.

    Equality is the inherited numeric one, so ``FloatLiteral(1.0) == 1``. The
    written form is not part of equality; read ``span``, ``written``, or
    ``type(value)`` when it matters. ``written`` keeps the source text of a
    literal that was clamped to the language range, so a diagnostic can quote
    what was written rather than the clamped value.
    """

    _source_literal = True
    span: SourceSpan | None
    clamped: bool
    written: str | None

    def __new__(
        cls,
        value: float,
        span: SourceSpan | None = None,
        clamped: bool = False,
        written: str | None = None,
    ) -> Self:
        obj = float.__new__(cls, value)
        object.__setattr__(obj, "span", span)
        object.__setattr__(obj, "clamped", clamped)
        object.__setattr__(obj, "written", written)
        return obj

    def __setattr__(self, name: str, value: object) -> None:
        raise dataclasses.FrozenInstanceError(f"cannot assign to field {name!r} on a literal")

    def __delattr__(self, name: str) -> None:
        raise dataclasses.FrozenInstanceError(f"cannot delete field {name!r} on a literal")

    def __reduce__(self) -> tuple[type[Self], tuple[float, SourceSpan | None, bool, str | None]]:
        return (type(self), (float(self), self.span, self.clamped, self.written))


class ScalarDatatype(Enum):
    """The language's built-in scalar datatypes.

    A recognized datatype name normalizes to a member through :meth:`from_any`
    and :func:`sattline_parser.names.fold_identifier`, so ``INTEGER``,
    ``Integer``, and ``integer`` are one datatype. A user-defined record type
    stays a plain ``str``; the validator resolves its fields through the type
    graph.
    """

    STRING = "string"
    BOOLEAN = "boolean"
    INTEGER = "integer"
    IDENTSTRING = "identstring"
    TAGSTRING = "tagstring"
    TIME = "time"
    DURATION = "duration"
    LINESTRING = "linestring"
    MAXSTRING = "maxstring"
    REAL = "real"

    @classmethod
    def from_any(cls, value: object) -> ScalarDatatype:
        # Use the concrete class in isinstance for proper type narrowing in type checkers.
        if isinstance(value, ScalarDatatype):
            return value
        if not isinstance(value, str):
            raise TypeError("Expected ScalarDatatype or str")
        # Identifiers fold through the same CP1252 table as every other name in
        # the language, so ``INTEGER``/``Integer``/``integer`` are one datatype.
        folded = fold_identifier(value)
        for member in cls:
            if fold_identifier(member.value) == folded:
                return member
        raise ValueError(f"{value!r} is not a built-in datatype")


@dataclass(slots=True)
class Variable(FrozenNode):
    name: str
    datatype: ScalarDatatype | str  # accept either at init; we'll normalize
    global_var: bool | None = False
    const: bool | None = False
    state: bool | None = False
    opsave: bool | None = False
    secure: bool | None = False
    init_value: InitValue | None = None
    has_explicit_default: bool = False
    description: str | None = None
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    init_is_duration: bool = False
    # Declaration modifiers in SOURCE ORDER, lowercased. The order matters:
    # `State OpSave` loads, while `OpSave State` and `OpSave Const` are invalid
    # attribute mixes. The corpus fixtures `OpSaveAndStateCombined.s` and
    # `OpSaveConstCombined.s` pin the invalid forms, so the flags above cannot
    # express the rule and the order has to be kept.
    attribute_order: tuple[str, ...] = ()

    @property
    def datatype_text(self) -> str:
        # Always return a string representation
        return self.datatype.value if isinstance(self.datatype, ScalarDatatype) else str(self.datatype)

    def __post_init__(self) -> None:
        # Accept DataType or any-case string
        try:
            self.datatype = ScalarDatatype.from_any(self.datatype)
        except ValueError:
            if not isinstance(self.datatype, str):
                raise
            # Keep user-defined datatypes (record names) as strings
            self.datatype = str(self.datatype)

    def __str__(self) -> str:
        return (
            f"Name: {self.name!r}, Datatype: {self.datatype!r}, Global: {self.global_var}, "
            f"Const: {self.const}, State: {self.state}, Init_value : {self.init_value!r}, "
            f"ExplicitDefault: {self.has_explicit_default}, Description: {self.description!r}"
        )


@dataclass(slots=True)
class DataType(FrozenNode):
    name: str
    description: str | None
    datecode: int | None
    var_list: list[Variable] = field(default_factory=variable_list)
    origin_file: str | None = None
    origin_lib: str | None = None
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    trailing_comments: list[CodeComment] = field(default_factory=code_comment_list)

    @property
    def effective_datecode(self) -> int | None:
        """The effective reduced datecode; :attr:`datecode` keeps the written value."""
        return effective_datecode(self.datecode)

    def __str__(self) -> str:
        return render_datatype(self)


class MappingSource(StrEnum):
    """Where the value of a parameter mapping comes from.

    ``VARIABLE`` is a variable or dotted field reference. ``VALUE`` is a
    literal or a parsed ``Duration_Value``/``Time_Value`` payload.
    """

    VARIABLE = "variable_name"
    VALUE = "value"


@dataclass(slots=True)
class ParameterMapping(FrozenNode):
    target: VarRef
    source_type: MappingSource
    is_duration: bool
    is_source_global: bool
    source: VarRef | None = None
    source_literal: InitValue | None = None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    def __str__(self) -> str:
        tgt = self.target.name

        if self.is_source_global:
            if self.source is not None:
                return f"{tgt} => GLOBAL {self.source.name}"
            return f"{tgt} => GLOBAL"

        if self.source_type is MappingSource.VARIABLE and self.source:
            return f"{tgt} => {self.source.name}"

        if self.source_literal is not None:
            return f"{tgt} => {self.source_literal!r}"

        return f"{tgt} => <None>"


@dataclass(slots=True)
class GraphObject(FrozenNode):
    type: str
    properties: GraphProperties = field(default_factory=graph_properties)
    #: Source span of the object (its ``graph_object`` rule), when positions are
    #: propagated. Graphics correlation uses it to point at the marker.
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class InteractObject(FrozenNode):
    #: The interactor keyword exactly as written: one of ``ComBut_``,
    #: ``OptBut_``, ``CheckBox_``, ``TextBox_``, ``MenuInteract``,
    #: ``SimpleInteract``, ``ComButProc_``, or ``ProcedureInteract``. The
    #: formatter writes this spelling back, so ``ProcedureInteract`` no longer
    #: collapses to ``ComButProc_``.
    type: str
    properties: InteractProperties = field(default_factory=interact_properties)
    #: Source span of the object rule, when positions are propagated.
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    @property
    def kind(self) -> str:
        """The written spelling folded through the language identifier table.

        One rule for every interactor: compare ``kind`` when the written case
        does not matter. ``ComButProc_`` and ``ProcedureInteract`` stay distinct
        kinds because the source wrote different keywords and their effect is
        not modelled.
        """
        return fold_identifier(self.type)


@dataclass(frozen=True, slots=True)
class GraphicsPayloadPosition:
    """One original file position inside a graphics binding payload."""

    offset: int
    line: int
    column: int
    _immutable_leaf: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class GraphicsPayloadPositionMap:
    """Map normalised payload text back to original companion positions.

    Line breaks in a declared binding payload are normalised to one space for
    parsing. ``positions`` has one entry per character of ``normalized_text``;
    ``end`` is the position immediately after the payload. ``span`` returns a
    source span in original coordinates for a range in the normalised text.
    """

    normalized_text: str
    positions: tuple[GraphicsPayloadPosition, ...]
    end: GraphicsPayloadPosition

    def position(self, index: int) -> GraphicsPayloadPosition:
        """The original position of ``index`` in the normalised text."""
        if index < 0 or index > len(self.positions):
            raise IndexError(index)
        if index == len(self.positions):
            return self.end
        return self.positions[index]

    def offset(self, index: int) -> int:
        """The original character offset of ``index``."""
        return self.position(index).offset

    def line_column(self, index: int) -> tuple[int, int]:
        """The one-based line and column of ``index``."""
        position = self.position(index)
        return position.line, position.column

    def span(self, start: int, end: int) -> SourceSpan:
        """A source span in original coordinates for a normalised range."""
        first = self.position(start)
        last = self.position(end)
        return SourceSpan(
            start=first.offset,
            end=max(first.offset, last.offset),
            line=first.line,
            column=first.column,
        )

    @property
    def is_multiline(self) -> bool:
        """Whether the original payload spanned more than one source line."""
        if not self.positions:
            return self.end.line != self.position(0).line
        first_line = self.positions[0].line
        return any(position.line != first_line for position in self.positions) or self.end.line != first_line


def build_graphics_payload_position_map(
    payload: str,
    *,
    line: int,
    column: int,
    offset: int,
) -> GraphicsPayloadPositionMap:
    """Normalise line breaks in *payload* and map each character back."""
    characters: list[str] = []
    positions: list[GraphicsPayloadPosition] = []
    current_line = line
    current_column = column
    current_offset = offset
    index = 0
    while index < len(payload):
        character = payload[index]
        if character == "\r" and index + 1 < len(payload) and payload[index + 1] == "\n":
            characters.append(" ")
            positions.append(GraphicsPayloadPosition(current_offset, current_line, current_column))
            current_offset += 2
            current_line += 1
            current_column = 1
            index += 2
            continue
        if character in "\r\n":
            characters.append(" ")
            positions.append(GraphicsPayloadPosition(current_offset, current_line, current_column))
            current_offset += 1
            current_line += 1
            current_column = 1
            index += 1
            continue
        characters.append(character)
        positions.append(GraphicsPayloadPosition(current_offset, current_line, current_column))
        current_offset += 1
        current_column += 1
        index += 1
    return GraphicsPayloadPositionMap(
        normalized_text="".join(characters),
        positions=tuple(positions),
        end=GraphicsPayloadPosition(current_offset, current_line, current_column),
    )


@dataclass(slots=True)
class GraphicsBinding(FrozenNode):
    kind: str
    raw_text: str
    value: object | None = None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    stored_value: str | None = None
    declared_length: int | None = None
    separator: str | None = None
    payload: str | None = None
    payload_bytes: bytes | None = None
    effective_text: str | None = None
    expected_datatype: str | None = None
    parsed_value: object | None = None
    conversion: str | None = None
    normalized_payload: str | None = None
    position_map: GraphicsPayloadPositionMap | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class ModuleDef(FrozenNode):
    #: The ``ClippingBounds`` clause, when the source wrote one. It carries
    #: both the resolved corners and the tails attached to them.
    clipping: ClippingClause | None = None
    zoom_limits: tuple[float, float] | None = None
    #: ``Two_Layers_ LayerLimit_ = <real>``. Only a module has layers, and the
    #: value is the zoom level at which it switches from displaying layer 1 to
    #: layer 2. ``None`` means the module has a single layer. Objects carry
    #: their own ``Layer_`` number.
    layer_limit: float | None = None
    #: ``Grid = <real>``. ``None`` means the source wrote no ``Grid`` clause, so
    #: a written ``Grid = 0.2`` is not silently dropped as a default.
    grid: float | None = None
    zoomable: bool = False
    graph_objects: list[GraphObject] = field(default_factory=graph_object_list)
    interact_objects: list[InteractObject] = field(default_factory=interact_object_list)
    #: Source span of the ``ModuleDef`` block, when positions are propagated.
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    @property
    def clipping_bounds(self) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """The resolved corner values, or ``None`` when the source omitted them."""
        return self.clipping.bounds if self.clipping is not None else None

    @property
    def clipping_tails(self) -> tuple[Tail, ...] | None:
        """The tails attached to the clipping corners, in source order."""
        return self.clipping.tails if self.clipping is not None else None

    def __str__(self) -> str:
        lines = [
            f"ClippingBounds : {self.clipping_bounds}",
            f"ZoomLimits     : {self.zoom_limits}",
            f"LayerLimit     : {self.layer_limit}",
            f"Grid           : {self.grid}",
            f"Zoomable       : {self.zoomable}",
            # f"GraphObjects   : {format_list(self.graph_objects)}",
            # f"InteractObjects: {format_list(self.interact_objects)}",
        ]
        return "\n" + textwrap.indent("\n".join(lines), "    ")


@dataclass(slots=True)
class Sequence(FrozenNode):
    name: str | None
    type: str
    #: Quoted description that may follow the name, when written. The inner
    #: string is kept, so an empty description is ``""`` and absence is ``None``.
    description: str | None = None
    position: tuple[float, float] | None = field(default=None, compare=False, metadata={"layout": True})
    size: tuple[float, float] | None = field(default=None, compare=False, metadata={"layout": True})
    #: Option spellings written in the parenthesised list, in source order and
    #: including repetitions. ``seqcontrol`` and ``seqtimer`` are derived flags.
    seq_options: tuple[str, ...] = ()
    seqcontrol: bool = False
    seqtimer: bool = False
    code: list[SFCBodyItem] = field(default_factory=sfc_body_list)
    #: ``Layer_ = <int>`` written after the ``OBJSIZE`` pair, when present.
    #: Absence is preserved as ``None``, matching ``Equation.layer_info``.
    layer_info: int | None = None
    #: Source span of the sequence declaration, when positions are propagated.
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    def __post_init__(self) -> None:
        if not self.seq_options:
            return
        folded = {option.casefold() for option in self.seq_options}
        object.__setattr__(self, "seqcontrol", "seqcontrol" in folded)
        object.__setattr__(self, "seqtimer", "seqtimer" in folded)

    def __str__(self) -> str:
        return render_sequence(self)


@dataclass(slots=True)
class Equation(FrozenNode):
    """``EQUATIONBLOCK`` / ``EQUATIONS`` body.

    The form accepts the keyword, an optional name, optional coordinate/size
    metadata and layer metadata before ``:``: only the statement list is
    required. ``name``/``position``/``size`` are therefore optional, and
    ``None`` means the source omitted them. ``kind`` records which of the two
    keywords was written; they are kept distinct, and their effect is not
    modelled, so only the spelling is preserved.
    """

    kind: Literal["equationblock", "equations"] = "equationblock"
    name: str | None = None
    #: Quoted description that may follow the name, when written.
    description: str | None = None
    position: tuple[float, float] | None = field(default=None, compare=False, metadata={"layout": True})
    size: tuple[float, float] | None = field(default=None, compare=False, metadata={"layout": True})
    code: list[CodeItem] = field(default_factory=code_item_list)
    layer_info: int | None = None
    #: Source span of the equation declaration, when positions are propagated.
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    def __str__(self) -> str:
        return render_equation(self)


@dataclass(frozen=True, slots=True)
class _ModuleCodeSchema:
    items: list[Sequence | Equation] | None = None
    sequences: list[Sequence] | None = None
    equationblocks: list[Equation] | None = None


@dataclass(init=False, eq=False, repr=False)
class ModuleCode(CanonicalFrozenNode):
    """A ``ModuleCode`` section, in written order.

    ``items`` is the canonical ordered store. ``sequences`` and
    ``equationblocks`` are derived per-kind views over it, keeping the
    ``None`` versus empty distinction and the aggregate-only construction form.
    """

    __slots__ = ("_equationblocks_cache", "_equationblocks_present", "_sequences_cache", "_sequences_present", "items")
    items: list[Sequence | Equation] | None
    _sequences_present: bool
    _equationblocks_present: bool
    _sequences_cache: list[Sequence] | None
    _equationblocks_cache: list[Equation] | None
    STATE_SLOTS: ClassVar[tuple[str, ...]] = ("items", "_sequences_present", "_equationblocks_present")

    def __init__(
        self,
        items: list[Sequence | Equation] | None = None,
        sequences: list[Sequence] | None = None,
        equationblocks: list[Equation] | None = None,
    ) -> None:
        object.__setattr__(self, "items", items)
        object.__setattr__(self, "_sequences_present", sequences is not None)
        object.__setattr__(self, "_equationblocks_present", equationblocks is not None)
        if items is None and (sequences is not None or equationblocks is not None):
            combined: list[Sequence | Equation] = [
                *(sequences or ()),
                *(equationblocks or ()),
            ]
            if combined:
                object.__setattr__(self, "items", combined)

    def _kind_view(self, kind: type[Sequence] | type[Equation], present: bool, cache_name: str) -> object:
        frozen = self._is_frozen()
        if frozen:
            try:
                return object.__getattribute__(self, cache_name)
            except AttributeError:
                pass
        items = self.items
        filtered: list[object] = [item for item in items if isinstance(item, kind)] if items else []
        result: object
        if filtered:
            result = tuple(filtered) if frozen else filtered
        elif present:
            result = () if frozen else []
        else:
            result = None
        if frozen:
            object.__setattr__(self, cache_name, result)
        return result

    @property
    def sequences(self) -> list[Sequence] | None:
        """The ``Sequence`` nodes in written relative order, or ``None``."""
        result = self._kind_view(Sequence, self._sequences_present, "_sequences_cache")
        return model_view_optional(result, list[Sequence])

    @sequences.deleter
    def sequences(self) -> None:
        raise AttributeError("'sequences' cannot be deleted from a model node")

    @property
    def equationblocks(self) -> list[Equation] | None:
        """The ``Equation`` nodes in written relative order, or ``None``."""
        result = self._kind_view(Equation, self._equationblocks_present, "_equationblocks_cache")
        return model_view_optional(result, list[Equation])

    @equationblocks.deleter
    def equationblocks(self) -> None:
        raise AttributeError("'equationblocks' cannot be deleted from a model node")

    @property
    def body(self) -> list[Sequence | Equation] | None:
        """Read-only alias for :attr:`items`."""
        return self.items

    def __str__(self) -> str:
        return render_module_code(self)


install_public_schema(ModuleCode, _ModuleCodeSchema)


@dataclass(frozen=True, slots=True)
class _ModuleHeaderSchema:
    name: str
    invoke_coord: tuple[float, float, float, float, float] | None = field(
        default=None, compare=False, metadata={"layout": True}
    )
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    arguments: ModuleArguments = field(default_factory=ModuleArguments)
    invoke_coord_tails: list[Tail] = field(default_factory=tail_list)
    groupconn: VarRef | None = None
    groupconn_global: bool = False
    description_comments: list[CodeComment] = field(default_factory=code_comment_list)
    coordinate_tails: tuple[tuple[Tail, ...], ...] = ()
    coordinate_clippings: tuple[tuple[NestedClipping, ...], ...] = ()


@dataclass(init=False, eq=False, repr=False)
class ModuleHeader(CanonicalFrozenNode):
    """A module invocation header.

    Grouped ``coordinate_tails`` is the canonical layout tail store and
    ``invoke_coord_tails`` is its flat derived view. A header built with only
    flat tails keeps that ungrouped shape so the formatter still refuses to
    place a tail whose coordinate is unknown.
    """

    __slots__ = (
        "_coordinate_tails",
        "_invoke_coord_tails_cache",
        "_ungrouped_tails",
        "arguments",
        "coordinate_clippings",
        "declaration_span",
        "description_comments",
        "groupconn",
        "groupconn_global",
        "invoke_coord",
        "name",
    )
    name: str
    invoke_coord: tuple[float, float, float, float, float] | None
    declaration_span: SourceSpan | None
    arguments: ModuleArguments
    groupconn: VarRef | None
    groupconn_global: bool
    description_comments: list[CodeComment]
    coordinate_clippings: tuple[tuple[NestedClipping, ...], ...]
    _coordinate_tails: tuple[tuple[Tail, ...], ...]
    _ungrouped_tails: list[Tail] | tuple[Tail, ...] | None
    _invoke_coord_tails_cache: list[Tail]
    STATE_SLOTS: ClassVar[tuple[str, ...]] = (
        "name",
        "invoke_coord",
        "declaration_span",
        "arguments",
        "groupconn",
        "groupconn_global",
        "description_comments",
        "_coordinate_tails",
        "_ungrouped_tails",
        "coordinate_clippings",
    )

    def __init__(
        self,
        name: str,
        invoke_coord: tuple[float, float, float, float, float] | None = None,
        declaration_span: SourceSpan | None = None,
        arguments: ModuleArguments | None = None,
        invoke_coord_tails: list[Tail] | None = None,
        groupconn: VarRef | None = None,
        groupconn_global: bool = False,
        description_comments: list[CodeComment] | None = None,
        coordinate_tails: tuple[tuple[Tail, ...], ...] = (),
        coordinate_clippings: tuple[tuple[NestedClipping, ...], ...] = (),
    ) -> None:
        groups = tuple(tuple(group) for group in coordinate_tails)
        flat_provided = invoke_coord_tails is not None
        flat = [] if invoke_coord_tails is None else invoke_coord_tails
        if groups:
            canonical_groups = groups
            derived_flat = [tail for group in groups for tail in group]
            ungrouped: list[Tail] | tuple[Tail, ...] | None = (
                flat if flat_provided and flat and list(flat) != derived_flat else None
            )
        else:
            canonical_groups = ()
            ungrouped = flat if flat else None
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "invoke_coord", invoke_coord)
        object.__setattr__(self, "declaration_span", declaration_span)
        object.__setattr__(self, "arguments", ModuleArguments() if arguments is None else arguments)
        object.__setattr__(self, "groupconn", groupconn)
        object.__setattr__(self, "groupconn_global", groupconn_global)
        object.__setattr__(self, "description_comments", [] if description_comments is None else description_comments)
        object.__setattr__(self, "coordinate_clippings", tuple(tuple(group) for group in coordinate_clippings))
        object.__setattr__(self, "_coordinate_tails", canonical_groups)
        object.__setattr__(self, "_ungrouped_tails", ungrouped)

    @property
    def invoke_coord_tails(self) -> list[Tail]:
        """Only the tails attached to the five ``invoke_coord`` values, in order."""
        ungrouped = self._ungrouped_tails
        if ungrouped is not None:
            return model_view(ungrouped, list[Tail])
        frozen = self._is_frozen()
        if frozen:
            try:
                cached_value: object = object.__getattribute__(self, "_invoke_coord_tails_cache")
                return model_view(cached_value, list[Tail])
            except AttributeError:
                pass
        flat: list[Tail] = [tail for group in self._coordinate_tails for tail in group]
        if frozen:
            cached: object = tuple(flat)
            object.__setattr__(self, "_invoke_coord_tails_cache", cached)
            return model_view(cached, list[Tail])
        return flat

    @invoke_coord_tails.setter
    def invoke_coord_tails(self, value: list[Tail]) -> None:
        object.__setattr__(self, "_ungrouped_tails", value)
        with contextlib.suppress(AttributeError):
            object.__delattr__(self, "_invoke_coord_tails_cache")

    @invoke_coord_tails.deleter
    def invoke_coord_tails(self) -> None:
        raise AttributeError("'invoke_coord_tails' cannot be deleted from a model node")

    @property
    def coordinate_tails(self) -> tuple[tuple[Tail, ...], ...]:
        """The same tails, one group per ``invoke_coord`` value."""
        return self._coordinate_tails

    @coordinate_tails.setter
    def coordinate_tails(self, value: tuple[tuple[Tail, ...], ...]) -> None:
        object.__setattr__(self, "_coordinate_tails", tuple(tuple(group) for group in value))
        with contextlib.suppress(AttributeError):
            object.__delattr__(self, "_invoke_coord_tails_cache")

    @coordinate_tails.deleter
    def coordinate_tails(self) -> None:
        raise AttributeError("'coordinate_tails' cannot be deleted from a model node")

    @property
    def invocation_arguments(self) -> tuple[str, ...]:
        """The kinds of the marker arguments, in source order."""
        return tuple(marker.kind for marker in self.arguments.markers)

    @property
    def layer_info(self) -> int | None:
        """The ``Layer_ = <int>`` argument, when the source wrote one."""
        return self.arguments.layer

    @property
    def enable(self) -> bool | None:
        """The ``Enable_`` value, when the source wrote one."""
        enable = self.arguments.enable
        return enable.enabled if enable is not None else None

    @property
    def enable_tail(self) -> Tail | None:
        """The optional tail of the ``Enable_`` argument."""
        enable = self.arguments.enable
        return enable.tail if enable is not None else None

    @property
    def module_in_view(self) -> bool | None:
        """The ``Module_In_View`` value, distinct from ``Enable_``."""
        clause = self.arguments.module_in_view
        return clause.in_view if clause is not None else None

    @property
    def zoom_limits(self) -> tuple[float, float] | None:
        """The ``ZoomLimits`` pair, when the source wrote one."""
        limits = self.arguments.zoom_limits
        return (limits.minimum, limits.maximum) if limits is not None else None

    @property
    def zoomable(self) -> bool:
        """True when the ``Zoomable`` marker argument is present."""
        return self.arguments.zoomable


install_public_schema(ModuleHeader, _ModuleHeaderSchema)


def _list_arg[T](value: list[T] | None) -> list[T]:
    return [] if value is None else value


class _Unset:
    __slots__ = ()


_UNSET = _Unset()


def _merge_module_code_sections(sections: list[ModuleSection]) -> ModuleCode | None:
    """Merge the ordered module-code sections into the aggregate view."""
    modulecode_sections: list[ModuleCode | None] = []
    for section in sections:
        if section.kind == "modulecode":
            modulecode_sections.append(section.modulecode)
    if len(modulecode_sections) == 1 and modulecode_sections[0] is not None:
        return modulecode_sections[0]
    if not modulecode_sections:
        return None
    items: list[Sequence | Equation] = []
    sequences: list[Sequence] = []
    equations: list[Equation] = []
    for code in modulecode_sections:
        if code is None:
            continue
        if code.items:
            items.extend(code.items)
        if code.sequences:
            sequences.extend(code.sequences)
        if code.equationblocks:
            equations.extend(code.equationblocks)
    return ModuleCode(
        items=items if items else None,
        sequences=sequences if sequences else None,
        equationblocks=equations if equations else None,
    )


@dataclass(frozen=True, slots=True)
class _SingleModuleSchema:
    header: ModuleHeader
    datecode: int | None = None
    moduleparameters: list[Variable] = field(default_factory=variable_list)
    localvariables: list[Variable] = field(default_factory=variable_list)
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = field(default_factory=submodule_list)
    moduledef: ModuleDef | None = None
    modulecode: ModuleCode | None = None
    parametermappings: list[ParameterMapping] = field(default_factory=parameter_mapping_list)
    trailing_comments: list[CodeComment] = field(default_factory=code_comment_list)
    sections: list[ModuleSection] = field(default_factory=module_section_list)
    full_range: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True, slots=True)
class _FrameModuleSchema:
    header: ModuleHeader
    datecode: int | None = None
    moduleparameters: list[Variable] = field(default_factory=variable_list)
    localvariables: list[Variable] = field(default_factory=variable_list)
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = field(default_factory=submodule_list)
    moduledef: ModuleDef | None = None
    modulecode: ModuleCode | None = None
    parametermappings: list[ParameterMapping] = field(default_factory=parameter_mapping_list)
    trailing_comments: list[CodeComment] = field(default_factory=code_comment_list)
    sections: list[ModuleSection] = field(default_factory=module_section_list)
    full_range: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(frozen=True, slots=True)
class _ModuleTypeDefSchema:
    name: str
    datecode: int | None = None
    is_private: bool = False
    moduleparameters: list[Variable] = field(default_factory=variable_list)
    localvariables: list[Variable] = field(default_factory=variable_list)
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = field(default_factory=submodule_list)
    moduledef: ModuleDef | None = None
    modulecode: ModuleCode | None = None
    groupconn: VarRef | None = None
    groupconn_global: bool = False
    origin_file: str | None = None
    origin_lib: str | None = None
    declaration_span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})
    description_comments: list[CodeComment] = field(default_factory=code_comment_list)
    trailing_comments: list[CodeComment] = field(default_factory=code_comment_list)
    sections: list[ModuleSection] = field(default_factory=module_section_list)


@dataclass(frozen=True, slots=True)
class _BasePictureSchema:
    header: ModuleHeader
    name: str = "BasePicture"
    program_name: str | None = None
    header_info: HeaderInfo | None = None
    position: tuple[float, float, float, float, float] | None = field(
        default=None, compare=False, metadata={"layout": True}
    )
    datatype_defs: list[DataType] = field(default_factory=datatype_def_list)
    moduletype_defs: list[ModuleTypeDef] = field(default_factory=moduletype_def_list)
    moduleparameters: list[Variable] = field(default_factory=variable_list)
    localvariables: list[Variable] = field(default_factory=variable_list)
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = field(default_factory=submodule_list)
    moduledef: ModuleDef | None = None
    modulecode: ModuleCode | None = None
    origin_file: str | None = None
    origin_lib: str | None = None
    trailing_comments: list[CodeComment] = field(default_factory=code_comment_list)
    datecode: int | None = None
    is_frame_module: bool = False
    sections: list[ModuleSection] = field(default_factory=module_section_list)
    full_range: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


class _ModuleContainerBase(CanonicalFrozenNode):
    """Canonical section storage shared by the four module containers.

    Sections are the canonical body store. An aggregate-only manual node keeps
    the seven aggregate views in the private state tuple; a sectioned node
    derives them, caching the frozen views in a private slot.
    """

    __slots__ = ("_aggregate_cache", "_aggregate_state", "_sections")
    _sections: list[ModuleSection]
    _aggregate_state: tuple[object, ...] | None
    _aggregate_cache: tuple[object, ...]

    def _init_module_container(
        self, sections: list[ModuleSection] | None, aggregates: tuple[object, ...] | None
    ) -> None:
        actual_sections: list[ModuleSection] = module_section_list() if sections is None else sections
        object.__setattr__(self, "_sections", actual_sections)
        if not actual_sections:
            object.__setattr__(self, "_aggregate_state", aggregates)
            return
        if aggregates is None:
            object.__setattr__(self, "_aggregate_state", None)
            return
        derived = self._derive_aggregates()
        matches_derived = all(provided == expected for provided, expected in zip(aggregates, derived, strict=True))
        object.__setattr__(self, "_aggregate_state", None if matches_derived else aggregates)

    def _derive_aggregates_for(self, sections: list[ModuleSection]) -> tuple[object, ...]:
        datatype_defs: list[DataType] = []
        moduletype_defs: list[ModuleTypeDef] = []
        moduleparameters: list[Variable] = []
        localvariables: list[Variable] = []
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = []
        moduledef: ModuleDef | None = None
        for section in sections:
            if section.kind == "definitions":
                for declaration in section.declarations:
                    if isinstance(declaration, DataType):
                        datatype_defs.append(declaration)
                    else:
                        moduletype_defs.append(declaration)
            elif section.kind == "moduleparameters":
                moduleparameters.extend(section.variables)
            elif section.kind == "localvariables":
                localvariables.extend(section.variables)
            elif section.kind == "submodules":
                submodules.extend(section.submodules)
            elif section.kind == "moduledef" and moduledef is None and section.moduledef is not None:
                moduledef = section.moduledef
        frozen = self._is_frozen()
        modulecode = _merge_module_code_sections(sections)
        if modulecode is not None and frozen:
            modulecode = model_view_optional(freeze_ast(modulecode), ModuleCode)
        return (
            tuple(datatype_defs) if frozen else datatype_defs,
            tuple(moduletype_defs) if frozen else moduletype_defs,
            tuple(moduleparameters) if frozen else moduleparameters,
            tuple(localvariables) if frozen else localvariables,
            tuple(submodules) if frozen else submodules,
            moduledef,
            modulecode,
        )

    def _derive_aggregates(self) -> tuple[object, ...]:
        return self._derive_aggregates_for(self._sections)

    def _aggregate_values(self) -> tuple[object, ...]:
        state = self._aggregate_state
        if state is not None:
            return state
        frozen = self._is_frozen()
        if frozen:
            try:
                cached_value: object = object.__getattribute__(self, "_aggregate_cache")
                return model_view(cached_value, tuple[object, ...])
            except AttributeError:
                pass
        values = self._derive_aggregates()
        if frozen:
            object.__setattr__(self, "_aggregate_cache", values)
        return values

    def _set_aggregate(self, index: int, value: object) -> None:
        state = self._aggregate_state
        if state is None:
            state = self._derive_aggregates()
            object.__setattr__(self, "_sections", [])
        values = list(state)
        values[index] = value
        object.__setattr__(self, "_aggregate_state", tuple(values))
        with contextlib.suppress(AttributeError):
            object.__delattr__(self, "_aggregate_cache")

    @property
    def sections(self) -> list[ModuleSection]:
        """Body sections in source order, keeping section kind and repetitions."""
        return model_view(self._sections, list[ModuleSection])

    @sections.setter
    def sections(self, value: list[ModuleSection]) -> None:
        object.__setattr__(self, "_sections", value)
        if value:
            object.__setattr__(self, "_aggregate_state", None)
        with contextlib.suppress(AttributeError):
            object.__delattr__(self, "_aggregate_cache")

    @sections.deleter
    def sections(self) -> None:
        raise AttributeError("'sections' cannot be deleted from a model node")

    @property
    def moduleparameters(self) -> list[Variable]:
        return model_view(self._aggregate_values()[2], list[Variable])

    @moduleparameters.setter
    def moduleparameters(self, value: list[Variable]) -> None:
        self._set_aggregate(2, value)

    @moduleparameters.deleter
    def moduleparameters(self) -> None:
        raise AttributeError("'moduleparameters' cannot be deleted from a model node")

    @property
    def localvariables(self) -> list[Variable]:
        return model_view(self._aggregate_values()[3], list[Variable])

    @localvariables.setter
    def localvariables(self, value: list[Variable]) -> None:
        self._set_aggregate(3, value)

    @localvariables.deleter
    def localvariables(self) -> None:
        raise AttributeError("'localvariables' cannot be deleted from a model node")

    @property
    def submodules(self) -> list[SingleModule | FrameModule | ModuleTypeInstance]:
        return model_view(self._aggregate_values()[4], list[SingleModule | FrameModule | ModuleTypeInstance])

    @submodules.setter
    def submodules(self, value: list[SingleModule | FrameModule | ModuleTypeInstance]) -> None:
        self._set_aggregate(4, value)

    @submodules.deleter
    def submodules(self) -> None:
        raise AttributeError("'submodules' cannot be deleted from a model node")

    @property
    def moduledef(self) -> ModuleDef | None:
        return model_view_optional(self._aggregate_values()[5], ModuleDef)

    @moduledef.setter
    def moduledef(self, value: ModuleDef | None) -> None:
        self._set_aggregate(5, value)

    @moduledef.deleter
    def moduledef(self) -> None:
        raise AttributeError("'moduledef' cannot be deleted from a model node")

    @property
    def modulecode(self) -> ModuleCode | None:
        return model_view_optional(self._aggregate_values()[6], ModuleCode)

    @modulecode.setter
    def modulecode(self, value: ModuleCode | None) -> None:
        self._set_aggregate(6, value)

    @modulecode.deleter
    def modulecode(self) -> None:
        raise AttributeError("'modulecode' cannot be deleted from a model node")


@dataclass(init=False, eq=False, repr=False)
class SingleModule(_ModuleContainerBase):
    __slots__ = ("datecode", "full_range", "header", "parametermappings", "trailing_comments")
    header: ModuleHeader
    datecode: int | None
    parametermappings: list[ParameterMapping]
    trailing_comments: list[CodeComment]
    full_range: SourceSpan | None
    STATE_SLOTS: ClassVar[tuple[str, ...]] = (
        "header",
        "datecode",
        "parametermappings",
        "trailing_comments",
        "full_range",
        "_sections",
        "_aggregate_state",
    )

    def __init__(
        self,
        header: ModuleHeader,
        datecode: int | None = None,
        moduleparameters: list[Variable] | None = None,
        localvariables: list[Variable] | None = None,
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
        moduledef: ModuleDef | _Unset | None = _UNSET,
        modulecode: ModuleCode | _Unset | None = _UNSET,
        parametermappings: list[ParameterMapping] | None = None,
        trailing_comments: list[CodeComment] | None = None,
        sections: list[ModuleSection] | None = None,
        full_range: SourceSpan | None = None,
    ) -> None:
        object.__setattr__(self, "header", header)
        object.__setattr__(self, "datecode", datecode)
        object.__setattr__(self, "parametermappings", _list_arg(parametermappings))
        object.__setattr__(self, "trailing_comments", _list_arg(trailing_comments))
        object.__setattr__(self, "full_range", full_range)
        omitted = (
            moduleparameters is None
            and localvariables is None
            and submodules is None
            and isinstance(moduledef, _Unset)
            and isinstance(modulecode, _Unset)
        )
        if sections and omitted:
            self._init_module_container(sections, None)
        elif sections:
            derived = self._derive_aggregates_for(sections)
            resolved_moduledef = derived[5] if isinstance(moduledef, _Unset) else moduledef
            resolved_modulecode = derived[6] if isinstance(modulecode, _Unset) else modulecode
            self._init_module_container(
                sections,
                (
                    derived[0],
                    derived[1],
                    derived[2] if moduleparameters is None else moduleparameters,
                    derived[3] if localvariables is None else localvariables,
                    derived[4] if submodules is None else submodules,
                    resolved_moduledef,
                    resolved_modulecode,
                ),
            )
        else:
            self._init_module_container(
                sections,
                (
                    [],
                    [],
                    _list_arg(moduleparameters),
                    _list_arg(localvariables),
                    _list_arg(submodules),
                    None if isinstance(moduledef, _Unset) else moduledef,
                    None if isinstance(modulecode, _Unset) else modulecode,
                ),
            )

    @property
    def effective_datecode(self) -> int | None:
        """The effective reduced datecode; :attr:`datecode` keeps the written value."""
        return effective_datecode(self.datecode)

    def __str__(self) -> str:
        return render_single_module(self)


install_public_schema(SingleModule, _SingleModuleSchema)


@dataclass(init=False, eq=False, repr=False)
class FrameModule(_ModuleContainerBase):
    __slots__ = ("datecode", "full_range", "header", "parametermappings", "trailing_comments")
    header: ModuleHeader
    datecode: int | None
    parametermappings: list[ParameterMapping]
    trailing_comments: list[CodeComment]
    full_range: SourceSpan | None
    STATE_SLOTS: ClassVar[tuple[str, ...]] = (
        "header",
        "datecode",
        "parametermappings",
        "trailing_comments",
        "full_range",
        "_sections",
        "_aggregate_state",
    )

    def __init__(
        self,
        header: ModuleHeader,
        datecode: int | None = None,
        moduleparameters: list[Variable] | None = None,
        localvariables: list[Variable] | None = None,
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
        moduledef: ModuleDef | _Unset | None = _UNSET,
        modulecode: ModuleCode | _Unset | None = _UNSET,
        parametermappings: list[ParameterMapping] | None = None,
        trailing_comments: list[CodeComment] | None = None,
        sections: list[ModuleSection] | None = None,
        full_range: SourceSpan | None = None,
    ) -> None:
        object.__setattr__(self, "header", header)
        object.__setattr__(self, "datecode", datecode)
        object.__setattr__(self, "parametermappings", _list_arg(parametermappings))
        object.__setattr__(self, "trailing_comments", _list_arg(trailing_comments))
        object.__setattr__(self, "full_range", full_range)
        omitted = (
            moduleparameters is None
            and localvariables is None
            and submodules is None
            and isinstance(moduledef, _Unset)
            and isinstance(modulecode, _Unset)
        )
        if sections and omitted:
            self._init_module_container(sections, None)
        elif sections:
            derived = self._derive_aggregates_for(sections)
            resolved_moduledef = derived[5] if isinstance(moduledef, _Unset) else moduledef
            resolved_modulecode = derived[6] if isinstance(modulecode, _Unset) else modulecode
            self._init_module_container(
                sections,
                (
                    derived[0],
                    derived[1],
                    derived[2] if moduleparameters is None else moduleparameters,
                    derived[3] if localvariables is None else localvariables,
                    derived[4] if submodules is None else submodules,
                    resolved_moduledef,
                    resolved_modulecode,
                ),
            )
        else:
            self._init_module_container(
                sections,
                (
                    [],
                    [],
                    _list_arg(moduleparameters),
                    _list_arg(localvariables),
                    _list_arg(submodules),
                    None if isinstance(moduledef, _Unset) else moduledef,
                    None if isinstance(modulecode, _Unset) else modulecode,
                ),
            )

    @property
    def effective_datecode(self) -> int | None:
        """The effective reduced datecode; :attr:`datecode` keeps the written value."""
        return effective_datecode(self.datecode)

    def __str__(self) -> str:
        return render_frame_module(self)


install_public_schema(FrameModule, _FrameModuleSchema)


@dataclass(slots=True)
class ModuleTypeInstance(FrozenNode):
    header: ModuleHeader
    moduletype_name: str
    parametermappings: list[ParameterMapping] = field(default_factory=parameter_mapping_list)
    full_range: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})

    def __str__(self) -> str:
        return render_moduletype_instance(self)


@dataclass(init=False, eq=False, repr=False)
class ModuleTypeDef(_ModuleContainerBase):
    __slots__ = (
        "datecode",
        "declaration_span",
        "description_comments",
        "groupconn",
        "groupconn_global",
        "is_private",
        "name",
        "origin_file",
        "origin_lib",
        "trailing_comments",
    )
    name: str
    datecode: int | None
    is_private: bool
    groupconn: VarRef | None
    groupconn_global: bool
    origin_file: str | None
    origin_lib: str | None
    declaration_span: SourceSpan | None
    description_comments: list[CodeComment]
    trailing_comments: list[CodeComment]
    STATE_SLOTS: ClassVar[tuple[str, ...]] = (
        "name",
        "datecode",
        "is_private",
        "groupconn",
        "groupconn_global",
        "origin_file",
        "origin_lib",
        "declaration_span",
        "description_comments",
        "trailing_comments",
        "_sections",
        "_aggregate_state",
    )

    def __init__(
        self,
        name: str,
        datecode: int | None = None,
        is_private: bool = False,
        moduleparameters: list[Variable] | None = None,
        localvariables: list[Variable] | None = None,
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
        moduledef: ModuleDef | _Unset | None = _UNSET,
        modulecode: ModuleCode | _Unset | None = _UNSET,
        groupconn: VarRef | None = None,
        groupconn_global: bool = False,
        origin_file: str | None = None,
        origin_lib: str | None = None,
        declaration_span: SourceSpan | None = None,
        description_comments: list[CodeComment] | None = None,
        trailing_comments: list[CodeComment] | None = None,
        sections: list[ModuleSection] | None = None,
    ) -> None:
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "datecode", datecode)
        object.__setattr__(self, "is_private", is_private)
        object.__setattr__(self, "groupconn", groupconn)
        object.__setattr__(self, "groupconn_global", groupconn_global)
        object.__setattr__(self, "origin_file", origin_file)
        object.__setattr__(self, "origin_lib", origin_lib)
        object.__setattr__(self, "declaration_span", declaration_span)
        object.__setattr__(self, "description_comments", _list_arg(description_comments))
        object.__setattr__(self, "trailing_comments", _list_arg(trailing_comments))
        omitted = (
            moduleparameters is None
            and localvariables is None
            and submodules is None
            and isinstance(moduledef, _Unset)
            and isinstance(modulecode, _Unset)
        )
        if sections and omitted:
            self._init_module_container(sections, None)
        elif sections:
            derived = self._derive_aggregates_for(sections)
            resolved_moduledef = derived[5] if isinstance(moduledef, _Unset) else moduledef
            resolved_modulecode = derived[6] if isinstance(modulecode, _Unset) else modulecode
            self._init_module_container(
                sections,
                (
                    derived[0],
                    derived[1],
                    derived[2] if moduleparameters is None else moduleparameters,
                    derived[3] if localvariables is None else localvariables,
                    derived[4] if submodules is None else submodules,
                    resolved_moduledef,
                    resolved_modulecode,
                ),
            )
        else:
            self._init_module_container(
                sections,
                (
                    [],
                    [],
                    _list_arg(moduleparameters),
                    _list_arg(localvariables),
                    _list_arg(submodules),
                    None if isinstance(moduledef, _Unset) else moduledef,
                    None if isinstance(modulecode, _Unset) else modulecode,
                ),
            )

    @property
    def effective_datecode(self) -> int | None:
        """The effective reduced datecode; :attr:`datecode` keeps the written value."""
        return effective_datecode(self.datecode)

    def __str__(self) -> str:
        return render_moduletype_def(self)


install_public_schema(ModuleTypeDef, _ModuleTypeDefSchema)


@dataclass(slots=True)
class ModuleSection(FrozenNode):
    """One module-body section in source order.

    The section kind records which construct was written. Only the payload
    fields that belong to that kind are populated: ``declarations`` for a
    definitions section with ``definitions_kind`` naming its homogeneous
    alternative, ``variables`` for parameters or locals,
    ``submodules`` for submodules, ``moduledef`` for a layout block, and
    ``modulecode`` for a code section.
    """

    kind: Literal["definitions", "moduleparameters", "localvariables", "submodules", "moduledef", "modulecode"]
    definitions_kind: Literal["record", "moduletype"] | None = None
    declarations: list[DataType | ModuleTypeDef] = field(default_factory=module_declaration_list)
    variables: list[Variable] = field(default_factory=variable_list)
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = field(default_factory=submodule_list)
    moduledef: ModuleDef | None = None
    modulecode: ModuleCode | None = None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(init=False, eq=False, repr=False)
class BasePicture(_ModuleContainerBase):
    __slots__ = (
        "datecode",
        "full_range",
        "header",
        "header_info",
        "is_frame_module",
        "name",
        "origin_file",
        "origin_lib",
        "position",
        "program_name",
        "trailing_comments",
    )
    header: ModuleHeader
    name: str
    program_name: str | None
    header_info: HeaderInfo | None
    position: tuple[float, float, float, float, float] | None
    origin_file: str | None
    origin_lib: str | None
    trailing_comments: list[CodeComment]
    datecode: int | None
    is_frame_module: bool
    full_range: SourceSpan | None
    STATE_SLOTS: ClassVar[tuple[str, ...]] = (
        "header",
        "name",
        "program_name",
        "header_info",
        "position",
        "origin_file",
        "origin_lib",
        "trailing_comments",
        "datecode",
        "is_frame_module",
        "full_range",
        "_sections",
        "_aggregate_state",
    )

    def __init__(
        self,
        header: ModuleHeader,
        name: str = "BasePicture",
        program_name: str | None = None,
        header_info: HeaderInfo | None = None,
        position: tuple[float, float, float, float, float] | None = None,
        datatype_defs: list[DataType] | None = None,
        moduletype_defs: list[ModuleTypeDef] | None = None,
        moduleparameters: list[Variable] | None = None,
        localvariables: list[Variable] | None = None,
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
        moduledef: ModuleDef | _Unset | None = _UNSET,
        modulecode: ModuleCode | _Unset | None = _UNSET,
        origin_file: str | None = None,
        origin_lib: str | None = None,
        trailing_comments: list[CodeComment] | None = None,
        datecode: int | None = None,
        is_frame_module: bool = False,
        sections: list[ModuleSection] | None = None,
        full_range: SourceSpan | None = None,
    ) -> None:
        object.__setattr__(self, "header", header)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "program_name", program_name)
        object.__setattr__(self, "header_info", header_info)
        object.__setattr__(self, "position", position)
        object.__setattr__(self, "origin_file", origin_file)
        object.__setattr__(self, "origin_lib", origin_lib)
        object.__setattr__(self, "trailing_comments", _list_arg(trailing_comments))
        object.__setattr__(self, "datecode", datecode)
        object.__setattr__(self, "is_frame_module", is_frame_module)
        object.__setattr__(self, "full_range", full_range)
        omitted = (
            datatype_defs is None
            and moduletype_defs is None
            and moduleparameters is None
            and localvariables is None
            and submodules is None
            and isinstance(moduledef, _Unset)
            and isinstance(modulecode, _Unset)
        )
        if sections and omitted:
            self._init_module_container(sections, None)
        elif sections:
            derived = self._derive_aggregates_for(sections)
            resolved_moduledef = derived[5] if isinstance(moduledef, _Unset) else moduledef
            resolved_modulecode = derived[6] if isinstance(modulecode, _Unset) else modulecode
            self._init_module_container(
                sections,
                (
                    derived[0] if datatype_defs is None else datatype_defs,
                    derived[1] if moduletype_defs is None else moduletype_defs,
                    derived[2] if moduleparameters is None else moduleparameters,
                    derived[3] if localvariables is None else localvariables,
                    derived[4] if submodules is None else submodules,
                    resolved_moduledef,
                    resolved_modulecode,
                ),
            )
        else:
            self._init_module_container(
                sections,
                (
                    datatype_def_list() if datatype_defs is None else datatype_defs,
                    moduletype_def_list() if moduletype_defs is None else moduletype_defs,
                    _list_arg(moduleparameters),
                    _list_arg(localvariables),
                    _list_arg(submodules),
                    None if isinstance(moduledef, _Unset) else moduledef,
                    None if isinstance(modulecode, _Unset) else modulecode,
                ),
            )

    @property
    def datatype_defs(self) -> list[DataType]:
        return model_view(self._aggregate_values()[0], list[DataType])

    @datatype_defs.setter
    def datatype_defs(self, value: list[DataType]) -> None:
        self._set_aggregate(0, value)

    @datatype_defs.deleter
    def datatype_defs(self) -> None:
        raise AttributeError("'datatype_defs' cannot be deleted from a model node")

    @property
    def moduletype_defs(self) -> list[ModuleTypeDef]:
        return model_view(self._aggregate_values()[1], list[ModuleTypeDef])

    @moduletype_defs.setter
    def moduletype_defs(self, value: list[ModuleTypeDef]) -> None:
        self._set_aggregate(1, value)

    @moduletype_defs.deleter
    def moduletype_defs(self) -> None:
        raise AttributeError("'moduletype_defs' cannot be deleted from a model node")

    @property
    def effective_datecode(self) -> int | None:
        """The effective reduced datecode; :attr:`datecode` keeps the written value."""
        return effective_datecode(self.datecode)

    def __str__(self) -> str:
        return render_base_picture(self)


install_public_schema(BasePicture, _BasePictureSchema)


@dataclass(slots=True)
class SFCCodeBlocks(FrozenNode):
    enter: list[CodeItem] = field(default_factory=code_item_list)
    active: list[CodeItem] = field(default_factory=code_item_list)
    exit: list[CodeItem] = field(default_factory=code_item_list)


@dataclass(slots=True)
class SFCStep(FrozenNode):
    kind: str  # 'init' or 'step'
    name: str | None
    code: SFCCodeBlocks
    #: ``SEQFORK`` suffix attached to this step, if any.
    fork: SFCFork | None = None
    #: Source span of the element, so position diagnostics can point at it.
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCTransition(FrozenNode):
    name: str | None
    #: Guard expression; ``None`` when the source omits ``WAIT_FOR`` entirely.
    #: The omission is accepted and the compiler lowers it to true, so absence
    #: is preserved rather than synthesized.
    condition: SLExpression | None
    #: ``SEQFORK`` suffix attached to this transition, if any.
    fork: SFCFork | None = None
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCAlternative(FrozenNode):
    branches: list[list[SFCBodyItem]]  # each branch is a list of SFC nodes
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCParallel(FrozenNode):
    branches: list[list[SFCBodyItem]]
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCSubsequence(FrozenNode):
    #: ``SUBSEQUENCE`` / ``SUBSEQSTEP`` name; both are optional.
    name: str | None
    body: list[SFCBodyItem]
    #: ``'sequence'`` for ``SUBSEQUENCE`` (structural position M) or
    #: ``'substep'`` for ``SUBSEQSTEP`` (step position S). The two share a model
    #: shape but occupy different positions in a sequence body.
    kind: str = "sequence"
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCTransitionSub(FrozenNode):
    name: str | None
    body: list[SFCBodyItem]
    span: SourceSpan | None = field(default=None, compare=False, metadata={"layout": True})


@dataclass(slots=True)
class SFCFork(FrozenNode):
    """``SEQFORK`` jump list, optionally closed by ``SEQBREAK``.

    The form takes one or more comma-separated target names followed by an
    optional ``SEQBREAK``, and only ever appears as a suffix of a step or a
    transition. A standalone ``SEQBREAK`` is not a sequence element.
    """

    targets: tuple[str, ...]
    has_break: bool = False
