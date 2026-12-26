"""Fragment parsing with the canonical start rules and immutable span rebasing."""

from __future__ import annotations

import dataclasses
import pickle
import re
from bisect import bisect_right
from collections.abc import Collection, Iterator, Mapping
from typing import cast

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedInput, VisitError

from sattline_parser import (
    MAX_SOURCE_DEPTH,
    SourceTooDeepError,
    parse_source_text,
    semantic_fingerprint,
    walk,
)
from sattline_parser.ast import BasePicture, IntLiteral
from sattline_parser.incremental.fragment import (
    DeclarationFragment,
    _depth_position,
    _first_too_deep,
    _reject_depth,
    _transform_tree,
    parse_declaration_fragment,
    parse_fragment_source,
)
from sattline_parser.incremental.rebase import map_ast_spans, rebase_ast, rebase_ast_with_map
from sattline_parser.models._reflection import dataclass_field_items, is_dataclass_instance
from sattline_parser.models.ast_model import (
    Assignment,
    CodeComment,
    DataType,
    Equation,
    FloatLiteral,
    FrameModule,
    LayerInfo,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SLExpression,
    SourceSpan,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.tails import VarTail
from sattline_parser.revisions import DeclarationKind
from sattline_parser.transformer.sl_transformer import SLTransformer

from .._typing_support import assert_isinstance

_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")

_SOURCE_LINES = (
    '"Syntax version 2.23"',
    '"Original file date: ---"',
    '"Program date: ---, name: FragmentRebase"',
    "(* change description *)",
    "BasePicture Invocation ( 0.0 : InVar_ 1.0 , 0.0 , 0.0 , 1.0 , 1.0 Layer_ = 2 "
    'Enable_ = True : InVar_ "RootEnable" Module_In_View = True : OutVar_ "Shown" '
    "SymbolModule ZoomLimits = 0.5 2.0 ) : MODULEDEFINITION DateCode_ 1",
    "TYPEDEFINITIONS",
    '   RecA "Record A" = RECORD DateCode_ 2',
    "      Field: integer := 7;",
    "      Big: integer := 2147483648;",
    "      Huge: real := 1.0E+300;",
    '      TextVar: string := "x";',
    "   ENDDEF (* record end *);",
    "TYPEDEFINITIONS",
    "   TypeA (* type desc *) = PRIVATE_ MODULEDEFINITION DateCode_ 3 (GroupConn = GLOBAL Source)",
    "      MODULEPARAMETERS",
    "         P: integer;",
    "         Q: integer := 5;",
    "      LOCALVARIABLES",
    "         LocalCount: integer := 0;",
    "         Flag: boolean := False;",
    "      TYPEDEFINITIONS",
    "         NestedRec = RECORD DateCode_ 4",
    "            NestedField: integer;",
    "         ENDDEF (* nested record *);",
    "      SUBMODULES",
    "         (* submodule comment *)",
    "         NestedSingle Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 5",
    "         LOCALVARIABLES",
    "            InnerCounter: integer := 0;",
    "         ModuleDef",
    "         ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
    "         ModuleCode",
    "            EQUATIONBLOCK InnerEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2 :",
    "               (* inner equation comment *)",
    "               InnerCounter = 2147483647 + 1;",
    "         ENDDEF (* nested single *);",
    "         NestedInst Invocation : TypeA (P => GLOBAL Source, Q => 7);",
    "      ModuleDef",
    "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
    "      ModuleCode",
    "         SEQUENCE Flow (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 1",
    "            (* sequence comment *)",
    "            SEQINITSTEP Init",
    "               ENTERCODE",
    "                  LocalCount = 0;",
    "            SEQTRANSITION Start WAIT_FOR Flag",
    "            SEQSTEP Run",
    "               ACTIVECODE",
    "                  IF Flag THEN",
    "                     LocalCount = LocalCount + 1;",
    "                  ELSE",
    "                     LocalCount = LocalCount - 1;",
    "                  ENDIF",
    "            SEQTRANSITION Done WAIT_FOR LocalCount >= 10",
    "               SEQFORK EndA, EndB SEQBREAK",
    "         ENDSEQUENCE",
    "         EQUATIONS EqB COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2 :",
    "            Flag = NOT Flag;",
    "            LocalCount = Func(1, 2.5);",
    "      ENDDEF (* TypeA end *);",
    "SUBMODULES",
    "   (* root submodule comment *)",
    '   SingleA Invocation (* header desc *) ( 0.1 : InVar_ 1.0 , 0.1 : OutVar_ "Y", '
    "0.0 , 0.4 , 0.4 : InVar_ 2 Layer_ = 2147483648 Enable_ = True : (EnableFlag) ) : "
    "MODULEDEFINITION DateCode_ 6",
    "   MODULEPARAMETERS",
    "      ParamA: integer := 1;",
    "   LOCALVARIABLES",
    "      StateVar: integer := 0;",
    "      EnableFlag: boolean := False;",
    "      LocalForMap: integer := 0;",
    '      Wait: Time_Value := Time_Value "1h";',
    "   TYPEDEFINITIONS",
    "      DeepRec = RECORD DateCode_ 7",
    "         Value: integer;",
    "      ENDDEF (* deep record *);",
    "   SUBMODULES",
    "      DeepInst Invocation : TypeA (P => 1, Q => LocalForMap);",
    "      FrameA Invocation ( 0.2 , 0.2 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 8 (Frame_Module)",
    "      ModuleDef",
    "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
    "      ENDDEF (* frame nested *);",
    "   ModuleDef",
    '   ClippingBounds = ( -1.0 , -1.0 : InVar_ "ClipTail" ) ( 1.0 , 1.0 )',
    "   Two_Layers_ LayerLimit_ = 3.0",
    "   ZoomLimits = 0.5 2.0",
    "   Grid = 0.2",
    "   Zoomable",
    "   GraphObjects :",
    "      (* graph comment *)",
    "      RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )",
    "         Layer_ = 2147483648",
    '         Enable_ = True : InVar_ "GraphFlag"',
    "         OutlineColour :",
    '            Width_ = 2 : OutVar_ "WidthVar"',
    "      TextObject ( 0.5 , 0.5 ) ( 1.5 , 1.5 )",
    '         "Label text"',
    "         LeftAligned",
    '         Format_String_ = "Fmt" : InVar_ LitString "FmtSym"',
    "         ConnectionNode ( 0.25 , 0.25 )",
    "      PolygonObject Polyline",
    "         ( 0.0 , 0.0 )",
    '         ( 0.1 , 0.1 : InVar_ "PointTail" )',
    "         ( 0.2 , 0.2 )",
    "   InteractObjects :",
    "      TextBox_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )",
    "         (* interact comment *)",
    "         RightAligned",
    '         Enable_ = True : InVar_ "EnableFlag"',
    "         Custom_Flag",
    '         Format_String_ = "Fmt" : InVar_ LitString "FmtSym"',
    '         IntObjPickButton = "PickVar" VarName',
    "         Relative_",
    "         Value = 0 : InVar_ 2",
    "      ComButProc_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )",
    "         ToggleWindow 1",
    "   ModuleCode",
    "      SEQUENCE Rich",
    "         SEQINITSTEP Init",
    "         SEQTRANSITION Gate WAIT_FOR Flag",
    "         ALTERNATIVESEQ",
    "            SEQSTEP A",
    "            SEQTRANSITION EndA WAIT_FOR Flag",
    "         ALTERNATIVEBRANCH",
    "            SEQSTEP B",
    "            SEQTRANSITION EndB WAIT_FOR Flag",
    "         ENDALTERNATIVE",
    "         PARALLELSEQ",
    "            SEQSTEP P1",
    "            SEQTRANSITION EndP1 WAIT_FOR Flag",
    "         PARALLELBRANCH",
    "            SEQSTEP P2",
    "            SEQTRANSITION EndP2 WAIT_FOR Flag",
    "         ENDPARALLEL",
    "         SUBSEQUENCE Work",
    "            SEQSTEP WorkStep",
    "            SEQTRANSITION WorkEnd WAIT_FOR Flag",
    "         ENDSUBSEQUENCE",
    "         SUBSEQTRANSITION Group",
    "            SEQSTEP GroupStep",
    "            SEQTRANSITION GroupEnd WAIT_FOR Flag",
    "         ENDSUBSEQTRANSITION",
    "         SEQTRANSITION Finish WAIT_FOR Flag",
    "      ENDSEQUENCE",
    "   ENDDEF (* SingleA end *);",
    "ENDDEF (*BasePicture*);",
)


def _source(line_ending: str = "\n") -> str:
    return line_ending.join(_SOURCE_LINES) + line_ending


def _line_starts(text: str) -> tuple[int, ...]:
    starts = [0]
    starts.extend(match.end() for match in _LINE_BREAK_RE.finditer(text))
    return tuple(starts)


def _expected_line_col(text: str, offset: int) -> tuple[int, int]:
    starts = _line_starts(text)
    index = bisect_right(starts, offset) - 1
    return index + 1, offset - starts[index] + 1


def _iter_spans(value: object) -> Iterator[SourceSpan]:
    seen: set[int] = set()

    def visit(current: object) -> Iterator[SourceSpan]:
        if isinstance(current, SourceSpan):
            yield current
            return
        if isinstance(current, (IntLiteral, FloatLiteral)):
            if current.span is not None:
                yield current.span
            return
        if current is None or isinstance(current, (bool, int, float, str, bytes)):
            return
        identity = id(current)
        if identity in seen:
            return
        seen.add(identity)
        if isinstance(current, Mapping):
            mapping = cast(Mapping[object, object], current)
            for item in mapping.values():
                yield from visit(item)
        elif isinstance(current, (list, tuple)):
            sequence = cast(Collection[object], current)
            for item in sequence:
                yield from visit(item)
        elif is_dataclass_instance(current):
            for _name, item in dataclass_field_items(current):
                yield from visit(item)

    yield from visit(value)


def _assert_local_spans(node: object, fragment: str) -> None:
    spans = list(_iter_spans(node))
    assert spans
    for span in spans:
        assert 0 <= span.start <= span.end <= len(fragment)
        line, column = _expected_line_col(fragment, span.start)
        assert (span.line, span.column) == (line, column), (span, fragment[span.start : span.end])


def _assert_nodes_equal(
    left: object,
    right: object,
    *,
    path: str = "root",
    source_text: str | None = None,
    offset: int = 0,
) -> None:
    if isinstance(left, SourceSpan) or isinstance(right, SourceSpan):
        assert isinstance(left, SourceSpan) and isinstance(right, SourceSpan), (path, left, right)
        if source_text is None:
            expected = left
        else:
            start = left.start + offset
            end = left.end + offset
            line, column = _expected_line_col(source_text, start)
            expected = SourceSpan(start=start, end=end, line=line, column=column)
        assert right == expected, (path, left, right, expected)
        return
    if isinstance(left, (IntLiteral, FloatLiteral)) or isinstance(right, (IntLiteral, FloatLiteral)):
        assert isinstance(left, (IntLiteral, FloatLiteral)) and isinstance(right, (IntLiteral, FloatLiteral))
        assert type(right) is type(left), (path, type(left), type(right))
        if isinstance(left, IntLiteral):
            assert isinstance(right, IntLiteral)
            assert (int(right), right.clamped, right.written) == (int(left), left.clamped, left.written), (
                path,
                left,
                right,
            )
        else:
            assert isinstance(right, FloatLiteral)
            assert (float(right), right.clamped, right.written) == (
                float(left),
                left.clamped,
                left.written,
            ), (path, left, right)
        _assert_nodes_equal(left.span, right.span, path=f"{path}.span", source_text=source_text, offset=offset)
        return
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        assert isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)), path
        left_items = cast("list[object] | tuple[object, ...]", left)
        right_items = cast("list[object] | tuple[object, ...]", right)
        assert type(left_items) is type(right_items), (path, type(left_items), type(right_items))
        assert len(left_items) == len(right_items), (path, len(left_items), len(right_items))
        for index, (left_item, right_item) in enumerate(zip(left_items, right_items, strict=True)):
            _assert_nodes_equal(
                left_item,
                right_item,
                path=f"{path}[{index}]",
                source_text=source_text,
                offset=offset,
            )
        return
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        assert isinstance(left, Mapping) and isinstance(right, Mapping), path
        left_map = cast(Mapping[object, object], left)
        right_map = cast(Mapping[object, object], right)
        assert type(left_map) is type(right_map), (path, type(left_map), type(right_map))
        assert left_map.keys() == right_map.keys(), (path, left_map.keys(), right_map.keys())
        for key, left_value in left_map.items():
            _assert_nodes_equal(
                left_value,
                right_map[key],
                path=f"{path}.{key!s}",
                source_text=source_text,
                offset=offset,
            )
        return
    if is_dataclass_instance(left) or is_dataclass_instance(right):
        assert is_dataclass_instance(left) and is_dataclass_instance(right), (path, type(left), type(right))
        assert type(left) is type(right), (path, type(left), type(right))
        left_fields = dataclass_field_items(left)
        right_fields = dataclass_field_items(right)
        assert [name for name, _ in left_fields] == [name for name, _ in right_fields], (
            path,
            left_fields,
            right_fields,
        )
        for (name, left_value), (_, right_value) in zip(left_fields, right_fields, strict=True):
            _assert_nodes_equal(
                left_value,
                right_value,
                path=f"{path}.{name}",
                source_text=source_text,
                offset=offset,
            )
        return
    assert type(left) is type(right), (path, type(left), type(right))
    assert left == right, (path, left, right)


def _declaration_nodes(
    picture: BasePicture,
) -> list[tuple[DeclarationFragment, DeclarationKind, SourceSpan]]:
    nodes: list[tuple[DeclarationFragment, DeclarationKind, SourceSpan]] = []
    for event in walk(picture):
        node = event.node
        if isinstance(node, DataType):
            assert node.declaration_span is not None
            nodes.append((node, DeclarationKind.RECORD, node.declaration_span))
        elif isinstance(node, ModuleTypeDef):
            assert node.declaration_span is not None
            nodes.append((node, DeclarationKind.MODULE_TYPE, node.declaration_span))
        elif isinstance(node, SingleModule):
            assert node.full_range is not None
            nodes.append((node, DeclarationKind.MODULE, node.full_range))
        elif isinstance(node, FrameModule):
            assert node.full_range is not None
            nodes.append((node, DeclarationKind.FRAME_MODULE, node.full_range))
        elif isinstance(node, ModuleTypeInstance):
            assert node.full_range is not None
            nodes.append((node, DeclarationKind.MODULE_INSTANCE, node.full_range))
    return nodes


def _node_by_name(picture: BasePicture, name: str) -> DeclarationFragment:
    for node, _kind, _span in _declaration_nodes(picture):
        if isinstance(node, (DataType, ModuleTypeDef)):
            if node.name == name:
                return node
        elif node.header.name == name:
            return node
    raise AssertionError(f"no declaration named {name!r}")


def test_every_nested_declaration_fragment_matches_full_parse() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    declarations = _declaration_nodes(picture)
    assert {kind for _node, kind, _span in declarations} == {
        DeclarationKind.RECORD,
        DeclarationKind.MODULE_TYPE,
        DeclarationKind.MODULE,
        DeclarationKind.FRAME_MODULE,
        DeclarationKind.MODULE_INSTANCE,
    }
    assert len(declarations) >= 9
    for node, kind, span in declarations:
        fragment = source[span.start : span.end]
        local = parse_declaration_fragment(fragment, kind)
        _assert_local_spans(local, fragment)
        root_span = local.declaration_span if isinstance(local, (DataType, ModuleTypeDef)) else local.full_range
        assert root_span == SourceSpan(start=0, end=len(fragment), line=1, column=1)
        assert parse_fragment_source(fragment, kind) == local
        rebased = rebase_ast(local, source_text=source, offset=span.start)
        _assert_nodes_equal(node, rebased)
        assert type(rebased) is type(local)


def test_rich_declaration_features_are_exercised() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    record = assert_isinstance(_node_by_name(picture, "RecA"), DataType)
    assert any(
        isinstance(variable.init_value, IntLiteral)
        and variable.init_value.clamped
        and variable.init_value.written == "2147483648"
        for variable in record.var_list
    )
    assert any(
        isinstance(variable.init_value, FloatLiteral)
        and variable.init_value.clamped
        and variable.init_value.written == "1.0E+300"
        for variable in record.var_list
    )
    single = assert_isinstance(_node_by_name(picture, "SingleA"), SingleModule)
    layer = single.header.arguments.layer
    assert isinstance(layer, LayerInfo)
    assert layer.clamped is True
    assert layer.written == "2147483648"
    assert [len(group) for group in single.header.coordinate_tails] == [1, 1, 0, 0, 1]
    assert len(single.header.invoke_coord_tails) == 3
    assert single.moduledef is not None
    rectangle = single.moduledef.graph_objects[0]
    graph_layer = rectangle.properties.get("layer")
    assert isinstance(graph_layer, LayerInfo)
    assert graph_layer.clamped is True
    assert graph_layer.written == "2147483648"
    tails = rectangle.properties.get("tails")
    assert tails is not None
    assert rectangle.properties.get("enable_tail") is tails[0]
    assert any(
        isinstance(event.node, CodeComment) and event.node.text == "(* sequence comment *)" for event in walk(picture)
    )


def test_fragment_moved_to_new_midline_position_recomputes_spans() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    node = assert_isinstance(_node_by_name(picture, "FrameA"), FrameModule)
    assert node.full_range is not None
    fragment = source[node.full_range.start : node.full_range.end]
    local = parse_declaration_fragment(fragment, DeclarationKind.FRAME_MODULE)
    prefix = "leading text on one line\nsecond line\n    "
    moved_source = prefix + fragment + "\n"
    offset = len(prefix)
    moved = rebase_ast(local, source_text=moved_source, offset=offset)
    _assert_nodes_equal(local, moved, source_text=moved_source, offset=offset)
    assert moved.full_range is not None
    assert moved.full_range.start == offset
    assert moved.full_range.line == 3
    assert moved.full_range.column == 5
    midline_prefix = "midline prefix "
    midline_source = midline_prefix + fragment
    midline = rebase_ast(local, source_text=midline_source, offset=len(midline_prefix))
    _assert_nodes_equal(local, midline, source_text=midline_source, offset=len(midline_prefix))
    assert midline.full_range is not None
    assert midline.full_range.line == 1
    assert midline.full_range.column == len(midline_prefix) + 1


@pytest.mark.parametrize("line_ending", ["\n", "\r\n", "\r"])
def test_fragment_roundtrip_and_local_spans_across_line_endings(line_ending: str) -> None:
    source = _source(line_ending)
    picture = parse_source_text(source, log_failures=False)
    declarations = _declaration_nodes(picture)
    assert len(declarations) >= 9
    for node, kind, span in declarations:
        fragment = source[span.start : span.end]
        local = parse_declaration_fragment(fragment, kind)
        _assert_local_spans(local, fragment)
        rebased = rebase_ast(local, source_text=source, offset=span.start)
        _assert_nodes_equal(node, rebased)


def test_frozen_input_stays_immutable_and_output_is_mutable_with_shared_objects() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    original = assert_isinstance(_node_by_name(picture, "SingleA"), SingleModule)
    assert original.full_range is not None
    fragment = source[original.full_range.start : original.full_range.end]
    local = parse_declaration_fragment(fragment, DeclarationKind.MODULE)
    frozen = assert_isinstance(freeze_ast(local), SingleModule)
    snapshot = pickle.dumps(frozen)
    frozen_span = frozen.full_range
    with pytest.raises(dataclasses.FrozenInstanceError):
        frozen.header.name = "Changed"

    rebased = rebase_ast(frozen, source_text=source, offset=original.full_range.start)
    assert pickle.dumps(frozen) == snapshot
    assert frozen.full_range == frozen_span
    _assert_nodes_equal(original, rebased)

    first = rebase_ast(local, source_text=source, offset=original.full_range.start)
    second = rebase_ast(local, source_text=source, offset=original.full_range.start)
    assert first is not second
    assert first.header is not second.header
    assert local.full_range == frozen.full_range
    first.header.name = "Renamed"
    assert local.header.name == "SingleA"

    uniform = assert_isinstance(rebased, SingleModule)
    assert isinstance(uniform.sections, list)
    assert isinstance(uniform.header.description_comments, list)
    assert uniform.moduledef is not None
    assert isinstance(uniform.moduledef.graph_objects, list)
    rectangle = uniform.moduledef.graph_objects[0]
    tails = rectangle.properties.get("tails")
    assert tails is not None
    assert rectangle.properties.get("enable_tail") is tails[0]
    uniform.header.name = "MutatedOutput"


def test_module_code_presence_flags_and_header_tail_grouping() -> None:
    empty = ModuleCode()
    rebased_empty = rebase_ast(empty, source_text="", offset=0)
    assert rebased_empty.items is None
    assert rebased_empty.sequences is None
    assert rebased_empty.equationblocks is None

    sequence_present = ModuleCode(sequences=[])
    rebased_sequence = rebase_ast(sequence_present, source_text="", offset=0)
    assert rebased_sequence.items is None
    assert rebased_sequence.sequences == []
    assert rebased_sequence.equationblocks is None

    equation_present = ModuleCode(equationblocks=[])
    rebased_equation = rebase_ast(equation_present, source_text="", offset=0)
    assert rebased_equation.items is None
    assert rebased_equation.sequences is None
    assert rebased_equation.equationblocks == []

    both_present = ModuleCode(items=[], sequences=[], equationblocks=[])
    rebased_both = rebase_ast(both_present, source_text="", offset=0)
    assert rebased_both.items == []
    assert rebased_both.sequences == []
    assert rebased_both.equationblocks == []

    source = _source()
    picture = parse_source_text(source, log_failures=False)
    single = assert_isinstance(_node_by_name(picture, "SingleA"), SingleModule)
    assert single.full_range is not None
    local_single = parse_declaration_fragment(
        source[single.full_range.start : single.full_range.end],
        DeclarationKind.MODULE,
    )
    assert isinstance(local_single, SingleModule)
    assert [list(group) for group in local_single.header.coordinate_tails] == [
        list(group) for group in single.header.coordinate_tails
    ]
    assert [len(group) for group in local_single.header.coordinate_tails] == [1, 1, 0, 0, 1]

    tail = VarTail("in", "T", SourceSpan(start=0, end=1, line=1, column=1))
    ungrouped = ModuleHeader("Ungrouped", invoke_coord_tails=[tail])
    rebased_header = rebase_ast(ungrouped, source_text="x", offset=0)
    assert rebased_header.coordinate_tails == ()
    assert len(rebased_header.invoke_coord_tails) == 1
    assert rebased_header.invoke_coord_tails[0] is not tail


def test_map_ast_spans_variants_rebase_without_touching_input() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    record = assert_isinstance(_node_by_name(picture, "RecA"), DataType)
    assert record.declaration_span is not None
    fragment = source[record.declaration_span.start : record.declaration_span.end]
    local = parse_declaration_fragment(fragment, DeclarationKind.RECORD)
    before = pickle.dumps(local)

    target = " " * 10 + fragment
    offset = 10

    def shift(span: SourceSpan) -> SourceSpan:
        start = span.start + offset
        end = span.end + offset
        line, column = _expected_line_col(target, start)
        return SourceSpan(start, end, line, column)

    mapped = map_ast_spans(local, shift)
    mapped_variant = rebase_ast_with_map(local, shift)
    _assert_nodes_equal(mapped, mapped_variant)
    _assert_nodes_equal(local, mapped, source_text=target, offset=offset)
    _assert_nodes_equal(mapped, rebase_ast(local, source_text=target, offset=offset))
    assert mapped.declaration_span is not None
    assert mapped.declaration_span.column == offset + 1
    assert pickle.dumps(local) == before
    assert semantic_fingerprint(mapped) == semantic_fingerprint(local)


def test_container_and_scalar_roots_rebase_with_shared_memo() -> None:
    span = SourceSpan(0, 1, 1, 1)
    original: dict[str, object] = {"first": span, "second": span, "blob": b"raw", "items": (span, 1)}
    rebased = rebase_ast(original, source_text="abc", offset=0)
    assert rebased is not original
    assert rebased["blob"] is original["blob"]
    first = assert_isinstance(rebased["first"], SourceSpan)
    assert first is rebased["second"]
    assert type(rebased["items"]) is tuple
    items = cast("tuple[object, ...]", rebased["items"])
    assert items[0] is first
    assert original["first"] is span
    assert rebase_ast(b"raw", source_text="abc") == b"raw"
    assert rebase_ast("text", source_text="abc") == "text"
    assert rebase_ast(7, source_text="abc") == 7


def test_full_base_picture_rebase_moves_header_comments_and_ranges() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    before = pickle.dumps(picture)
    prefix = "first line\nsecond line\n"
    rebased_source = prefix + source
    rebased = rebase_ast(picture, source_text=rebased_source, offset=len(prefix))
    _assert_nodes_equal(picture, rebased, source_text=rebased_source, offset=len(prefix))
    assert rebased.header_info is not None
    assert rebased.header_info.description is not None
    assert rebased.header_info.description.span is not None
    assert picture.header_info is not None
    assert picture.header_info.description is not None
    assert picture.header_info.description.span is not None
    assert rebased.header_info.description.span.line == picture.header_info.description.span.line + 2
    assert rebased.full_range is not None
    assert rebased.full_range.line == 7
    assert pickle.dumps(picture) == before


def test_fragment_parse_transform_and_depth_failures_propagate() -> None:
    with pytest.raises(UnexpectedInput):
        parse_declaration_fragment("RecA = RECORD DateCode_ 1", DeclarationKind.RECORD)

    duplicate_argument = (
        "Child Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 "
        "Enable_ = True Enable_ = False ) : MODULEDEFINITION DateCode_ 1 ENDDEF ;"
    )
    with pytest.raises(ValueError, match="more than one Enable_"):
        parse_declaration_fragment(duplicate_argument, DeclarationKind.MODULE)

    deep_chain = " + ".join(["StateVar"] * (MAX_SOURCE_DEPTH + 20))
    deep_fragment = (
        "Deep Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   StateVar: real := 1.0;\n"
        "   Result: real := 0.0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Deep :\n"
        f"      Result = {deep_chain};\n"
        "ENDDEF ;\n"
    )
    with pytest.raises(SourceTooDeepError) as deep_error:
        parse_declaration_fragment(deep_fragment, DeclarationKind.MODULE)
    assert deep_error.value.limit == MAX_SOURCE_DEPTH
    assert deep_error.value.line is not None
    assert deep_error.value.column is not None


def test_fragment_kind_mismatch_and_unsupported_kind_raise_clear_errors() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    frame = assert_isinstance(_node_by_name(picture, "FrameA"), FrameModule)
    assert frame.full_range is not None
    frame_fragment = source[frame.full_range.start : frame.full_range.end]
    with pytest.raises(ValueError, match="expected SingleModule; got FrameModule"):
        parse_declaration_fragment(frame_fragment, DeclarationKind.MODULE)

    single = assert_isinstance(_node_by_name(picture, "SingleA"), SingleModule)
    assert single.full_range is not None
    single_fragment = source[single.full_range.start : single.full_range.end]
    with pytest.raises(ValueError, match="expected FrameModule; got SingleModule"):
        parse_declaration_fragment(single_fragment, DeclarationKind.FRAME_MODULE)

    with pytest.raises(ValueError, match="has no fragment start rule"):
        parse_declaration_fragment("BasePicture Invocation : MODULEDEFINITION ;", DeclarationKind.BASE_PICTURE)


class _ExplodingTransformer(SLTransformer):
    def transform(self, tree: Tree[Token]) -> BasePicture:
        raise VisitError("rule", tree, RuntimeError("boom"))


@dataclasses.dataclass(frozen=True, slots=True)
class _ForeignSpan:
    line: object = "one"
    column: object = None
    start: object = "zero"


@dataclasses.dataclass(frozen=True, slots=True)
class _SpanCarrier:
    span: object = None


def test_transform_tree_reraises_non_parse_visit_errors() -> None:
    tree: Tree[Token] = Tree("start", [])
    with pytest.raises(VisitError) as error:
        _transform_tree(_ExplodingTransformer(), tree)
    assert isinstance(error.value.orig_exc, RuntimeError)


def test_depth_position_ignores_missing_and_non_integer_span_fields() -> None:
    assert _depth_position(_SpanCarrier()) == {}
    assert _depth_position(_SpanCarrier(_ForeignSpan())) == {}


def test_fragment_depth_counts_immutable_leaf_segments_inside_containers() -> None:
    def module_type_with_unary_chain(wrappers: int) -> ModuleTypeDef:
        expression: SLExpression = VarRef("Source")
        for _ in range(wrappers):
            expression = UnaryOp("-", expression)
        assignment = Assignment(VarRef("Result"), expression)
        equation = Equation(code=[assignment])
        code = ModuleCode(items=[equation])
        return ModuleTypeDef("Rec", modulecode=code)

    too_deep = module_type_with_unary_chain(MAX_SOURCE_DEPTH - 8)
    deepest = _first_too_deep(too_deep, MAX_SOURCE_DEPTH)
    assert isinstance(deepest, IdentifierSegment)
    with pytest.raises(SourceTooDeepError):
        _reject_depth(too_deep)

    at_limit = module_type_with_unary_chain(MAX_SOURCE_DEPTH - 9)
    assert _first_too_deep(at_limit, MAX_SOURCE_DEPTH) is None
    _reject_depth(at_limit)
