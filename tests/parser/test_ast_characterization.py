"""Characterization tests for AST values before canonical storage changes.

These pin observable model behaviour: equality and hashing, freezing, copy and
pickle protocols, walker order, JSON keys and order, semantic fingerprint bytes,
formatter round trips, literal metadata, and the documented construction calls.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import pickle

import pytest

from sattline_parser import parse_source_text, to_json, to_jsonable, walk
from sattline_parser._json_types import require_json_object
from sattline_parser.ast import (
    Assignment,
    BasePicture,
    BinOp,
    ClippingClause,
    DataType,
    EnableClause,
    Equation,
    FloatLiteral,
    FrameModule,
    IdentifierSegment,
    IntLiteral,
    LayerInfo,
    MappingSource,
    ModuleArguments,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Sequence,
    SingleModule,
    SourceSpan,
    Variable,
    VarRef,
    VarTail,
    semantic_fingerprint,
)
from sattline_parser.formatting import UnsupportedFormattingError, format_source
from sattline_parser.formatting import formatter as expr_formatter
from sattline_parser.models._reflection import dataclass_field_names
from sattline_parser.models.freeze import copy_frozen_ast, freeze_ast
from sattline_parser.models.semantics import _FIELD_ROLES

from ._parser_core_test_support import _module_header

_SOURCE = """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Characterization"
BasePicture Invocation ( 0.0 : InVar_ "PosX" , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Reading = RECORD DateCode_ 2
      Value: integer := 1;
   ENDDEF (*Reading*);
TYPEDEFINITIONS
   Worker = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      P: integer;
   LOCALVARIABLES
      L: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*Worker*);
LOCALVARIABLES
   A: integer := 1;
   B: integer := 2;
SUBMODULES
   Child Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : Worker ( P => A );
ModuleDef
ClippingBounds = ( -1.0 , -1.0 : InVar_ "Clip" ) ( 1.0 , 1.0 )
Grid = 0.2
GraphObjects :
   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
ENDDEF (*Characterization*);
"""

_EQUATION_SOURCE = """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: EquationOrder"
BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Flag: boolean := False;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK First COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Flag = True;
   SEQUENCE Seq COORD 0.0, 1.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Init
      SEQTRANSITION Done WAIT_FOR Flag
   ENDSEQUENCE
ENDDEF (*EquationOrder*);
"""


def _parsed_source(source: str = _SOURCE) -> BasePicture:
    return parse_source_text(source, log_failures=False)


def _walk_relations(value: object) -> list[tuple[str, str]]:
    return [(type(event.node).__name__, event.relation) for event in walk(value)]


def test_varref_construction_derives_name_and_segments_in_both_directions() -> None:
    named = VarRef("Sensor.Calibrated", state="old", span=SourceSpan(1, 4, 1, 2))
    from_segments = VarRef(
        "",
        segments=(
            IdentifierSegment("Sensor", False),
            IdentifierSegment("Calibrated", False),
        ),
        state="old",
    )

    assert named.name == "Sensor.Calibrated"
    assert named.segments == (
        IdentifierSegment("Sensor", False),
        IdentifierSegment("Calibrated", False),
    )
    assert from_segments.name == "Sensor.Calibrated"
    assert from_segments == named
    assert hash(from_segments) == hash(named)
    assert VarRef("'A.B'.C").segments == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )
    assert VarRef("").segments == ()
    assert VarRef("").name == ""


def test_varref_and_expression_equality_hashing_and_span_presentation() -> None:
    first = VarRef("X", span=SourceSpan(0, 1, 1, 1))
    second = VarRef("X", span=SourceSpan(10, 12, 2, 3))
    other = VarRef("Y")

    assert first == second
    assert hash(first) == hash(second)
    assert first != other
    assert expr_formatter.format_expr(first) == "X"
    assert expr_formatter.format_expr(BinOp(first, "+", IntLiteral(1))) == "(X + 1)"
    assert len({first, second, other}) == 2


def test_literal_metadata_equality_and_pickle_round_trip() -> None:
    span = SourceSpan(2, 12, 1, 3)
    integer = IntLiteral(2147483647, span, True, "2147483648")
    real = FloatLiteral(1.5, span, True, "1.500")
    layer = LayerInfo(2, span, False, "2")

    assert integer == 2147483647
    assert real == 1.5
    assert layer == 2
    assert integer.span == span and integer.clamped is True and integer.written == "2147483648"
    assert real.span == span and real.clamped is True and real.written == "1.500"
    assert isinstance(layer, LayerInfo)
    restored = pickle.loads(pickle.dumps(integer))
    assert type(restored) is IntLiteral
    assert restored == integer
    assert type(restored) is IntLiteral
    restored_layer = pickle.loads(pickle.dumps(layer))
    assert type(restored_layer) is LayerInfo
    assert restored_layer.written == "2"
    with pytest.raises(dataclasses.FrozenInstanceError):
        integer.written = "changed"
    with pytest.raises(dataclasses.FrozenInstanceError):
        del layer.span


def test_documented_manual_model_construction_calls() -> None:
    mapping = ParameterMapping(
        target=VarRef("P"),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source_literal=2,
    )
    variable = Variable(name="V", datatype="integer", init_value=IntLiteral(2))
    sequence = Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    equation = Equation(name="E", code=[Assignment(VarRef("V"), IntLiteral(1))])
    module_code = ModuleCode(items=[equation, sequence])
    header = ModuleHeader(
        name="Header",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        arguments=ModuleArguments(enable=EnableClause(True)),
        invoke_coord_tails=[VarTail("in", "PosX")],
        coordinate_tails=((), (), (), (), (VarTail("in", "PosX"),)),
        groupconn=VarRef("Group"),
    )
    module_def = ModuleDef(clipping=ClippingClause(((0.0, 0.0), (1.0, 1.0))), grid=0.2)
    child = ModuleTypeInstance(header=_module_header("Child"), moduletype_name="Worker")
    single = SingleModule(header=header, moduleparameters=[variable], submodules=[child], modulecode=module_code)
    frame = FrameModule(header=_module_header("Frame"), moduledef=module_def)
    moduletype = ModuleTypeDef(name="MT", localvariables=[variable], moduledef=module_def)
    picture = BasePicture(
        header=_module_header("Root"),
        datatype_defs=[DataTypeFixture.build()],
        moduletype_defs=[moduletype],
        localvariables=[variable],
        submodules=[single, frame],
        modulecode=module_code,
    )

    assert str(mapping) == "P => 2"
    assert variable.datatype_text == "integer"
    assert sequence.position == (0.0, 0.0)
    assert equation.code == [Assignment(VarRef("V"), IntLiteral(1))]
    assert module_code.items == [equation, sequence]
    assert module_code.sequences == [sequence]
    assert module_code.equationblocks == [equation]
    assert module_code.body is module_code.items
    assert header.enable is True
    assert header.invoke_coord_tails == [VarTail("in", "PosX")]
    assert module_def.grid == 0.2
    assert child.moduletype_name == "Worker"
    assert single.moduledef is None
    assert frame.moduledef is module_def
    assert moduletype.name == "MT"
    assert picture.name == "BasePicture"
    assert picture.sections == []


class DataTypeFixture:
    @staticmethod
    def build() -> DataType:
        return DataType(name="Reading", description=None, datecode=2)


def test_module_code_none_versus_empty_semantics_and_aggregate_construction() -> None:
    sequence = Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    equation = Equation(name="E", code=[])

    empty = ModuleCode()
    assert empty.items is None and empty.sequences is None and empty.equationblocks is None
    assert empty.body is None

    empty_items = ModuleCode(items=[])
    assert empty_items.items == []
    assert empty_items.sequences is None and empty_items.equationblocks is None

    empty_aggregates = ModuleCode(sequences=[], equationblocks=[])
    assert empty_aggregates.items is None
    assert empty_aggregates.sequences == []
    assert empty_aggregates.equationblocks == []

    from_aggregates = ModuleCode(sequences=[sequence], equationblocks=[equation])
    assert from_aggregates.items == [sequence, equation]
    assert from_aggregates.sequences == [sequence]
    assert from_aggregates.equationblocks == [equation]

    from_items = ModuleCode(items=[equation, sequence])
    assert from_items.items == [equation, sequence]
    assert from_items.sequences == [sequence]
    assert from_items.equationblocks == [equation]

    only_sequence = ModuleCode(items=[sequence])
    assert only_sequence.sequences == [sequence]
    assert only_sequence.equationblocks is None
    only_equation = ModuleCode(items=[equation])
    assert only_equation.sequences is None
    assert only_equation.equationblocks == [equation]


def test_manual_aggregate_only_module_construction_and_mutation() -> None:
    variable = Variable(name="A", datatype="integer")
    child = TypeInstanceFixture.build("Child")
    picture = BasePicture(header=_module_header("Manual"), localvariables=[variable])
    assert picture.sections == []
    assert picture.localvariables == [variable]

    picture.submodules = [child]
    picture.localvariables.append(Variable(name="B", datatype="integer"))
    picture.modulecode = ModuleCode(equationblocks=[Equation(name="E", code=[])])

    assert [item.name for item in picture.localvariables] == ["A", "B"]
    assert picture.submodules == [child]
    assert picture.modulecode is not None
    assert picture.sections == []
    text = format_source(picture)
    assert "LOCALVARIABLES" in text
    assert "SUBMODULES" in text
    assert "Child Invocation" in text
    assert "EQUATIONBLOCK" in text


class TypeInstanceFixture:
    @staticmethod
    def build(name: str) -> ModuleTypeInstance:
        return ModuleTypeInstance(header=_module_header(name), moduletype_name="Type")


def test_module_header_grouped_and_ungrouped_tail_views() -> None:
    tail = VarTail("in", "PosX")
    grouped = parse_source_text(_SOURCE, log_failures=False).header
    assert grouped.coordinate_tails[0] == (tail,)
    assert grouped.invoke_coord_tails == [tail]
    assert grouped.coordinate_clippings[1:] == ((), (), (), ())

    ungrouped = ModuleHeader(
        name="Header",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        invoke_coord_tails=[VarTail("in", "Loose")],
    )
    assert ungrouped.coordinate_tails == ()
    assert ungrouped.invoke_coord_tails == [VarTail("in", "Loose")]

    picture = parse_source_text(
        """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Ungrouped"
BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
""",
        log_failures=False,
    )
    picture.header.invoke_coord_tails = [VarTail("in", "Loose")]
    picture.header.coordinate_tails = ((), (), (), (), ())
    with pytest.raises(UnsupportedFormattingError, match="coordinate tails"):
        format_source(picture)


def test_equality_hash_and_unhashable_containers() -> None:
    first = ModuleHeader(name="Header")
    second = ModuleHeader(name="Header", invoke_coord=(9.0, 9.0, 9.0, 9.0, 9.0))
    assert first == second
    with pytest.raises(TypeError):
        hash(first)

    assert BasePicture(header=first) == BasePicture(header=second)
    assert ModuleCode(items=[]) == ModuleCode(items=[])
    assert ModuleCode(items=[]) != ModuleCode()
    with pytest.raises(TypeError):
        hash(BasePicture(header=first))
    with pytest.raises(TypeError):
        hash(ModuleCode())


def test_frozen_tree_keeps_immutability_and_round_trips_copy_pickle_deepcopy() -> None:
    picture = _parsed_source()
    frozen = freeze_ast(picture)
    assert isinstance(frozen, BasePicture)
    assert frozen is picture

    assert isinstance(frozen.sections, tuple)
    assert isinstance(frozen.localvariables, tuple)
    assert isinstance(frozen.header.invoke_coord_tails, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        frozen.name = "Renamed"
    with pytest.raises(dataclasses.FrozenInstanceError):
        frozen.header.coordinate_tails = ()
    with pytest.raises(AttributeError):
        frozen.localvariables.append(frozen.localvariables[0])
    assert freeze_ast(frozen) is frozen

    for copied in (
        copy.deepcopy(frozen),
        pickle.loads(pickle.dumps(frozen)),
        copy_frozen_ast(picture),
    ):
        assert isinstance(copied, BasePicture)
        assert copied == frozen
        assert to_jsonable(copied) == to_jsonable(frozen)
        assert semantic_fingerprint(copied) == semantic_fingerprint(frozen)
        with pytest.raises(dataclasses.FrozenInstanceError):
            copied.name = "Changed"


def test_mutable_tree_deepcopy_and_pickle_round_trip() -> None:
    picture = _parsed_source()
    for restored in (copy.deepcopy(picture), pickle.loads(pickle.dumps(picture))):
        assert restored == picture
        assert restored is not picture
        assert to_jsonable(restored) == to_jsonable(picture)
        assert sensitive_fingerprint(restored) == sensitive_fingerprint(picture)
        assert _walk_relations(restored) == _walk_relations(picture)


def sensitive_fingerprint(value: object) -> str:
    return hashlib.sha256(semantic_fingerprint(value)).hexdigest()


def test_walker_order_is_stable_for_sections_and_interleaved_module_code() -> None:
    picture = _parsed_source(_EQUATION_SOURCE)

    relations = _walk_relations(picture)

    assert relations == _walk_relations(_parsed_source(_EQUATION_SOURCE))
    assert ("ModuleSection", "sections[0]") in relations
    assert ("ModuleSection", "sections[1]") in relations
    assert ("Sequence", "items[1]") in relations
    assert ("Equation", "items[0]") in relations
    assert ("CodeComment", "trailing_comments[0]") in relations
    assert relations.index(("Equation", "items[0]")) < relations.index(("Sequence", "items[1]"))


def test_serializer_key_order_and_payload_are_stable() -> None:
    picture = _parsed_source(_EQUATION_SOURCE)
    payload = require_json_object(to_jsonable(picture))
    assert list(payload) == [
        "header",
        "name",
        "program_name",
        "header_info",
        "position",
        "datatype_defs",
        "moduletype_defs",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "origin_file",
        "origin_lib",
        "trailing_comments",
        "datecode",
        "is_frame_module",
        "sections",
        "full_range",
    ]
    header_payload = require_json_object(payload["header"])
    assert list(header_payload) == [
        "name",
        "invoke_coord",
        "declaration_span",
        "arguments",
        "invoke_coord_tails",
        "groupconn",
        "groupconn_global",
        "description_comments",
        "coordinate_tails",
        "coordinate_clippings",
    ]
    reference_payload = require_json_object(to_jsonable(VarRef("'A.B'.C", state="new")))
    assert list(reference_payload) == ["name", "state", "span", "segments"]
    module_code = ModuleCode(items=[Equation(name="E", code=[])])
    module_code_payload = require_json_object(to_jsonable(module_code))
    assert list(module_code_payload) == ["items", "sequences", "equationblocks"]
    assert json.loads(to_json(picture, compact=True)) == payload


def test_semantic_fingerprint_bytes_are_stable_for_parsed_and_manual_models() -> None:
    picture = _parsed_source(_EQUATION_SOURCE)
    frozen = freeze_ast(_parsed_source(_EQUATION_SOURCE))

    assert semantic_fingerprint(picture) == semantic_fingerprint(frozen)
    assert sensitive_fingerprint(picture) == "5aa85c46354d0cbbd6d7a3239d4627bc54013bcd9a4151adc5ed70ac4cd925cf"
    assert sensitive_fingerprint(frozen) == sensitive_fingerprint(picture)
    assert (
        sensitive_fingerprint(VarRef("'A.B'.C", state="new"))
        == "16604179f311cab88748666bbbfe291cc4b0518a53584f19f5326f06d2027304"
    )
    assert sensitive_fingerprint(ModuleCode()) == "9d7bac931a500fcbbf91c34e708637e789aac3f448a5065f07989cb0e6edf003"
    assert (
        sensitive_fingerprint(
            ModuleHeader(
                name="Header",
                invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
                arguments=ModuleArguments(),
                invoke_coord_tails=[VarTail("in", "X")],
                coordinate_tails=((), (), (), (), (VarTail("in", "X"),)),
            )
        )
        == "a3805c0f58a03b1cc0168ed260d7b63e8d697f6cf53caa114e7a8742a5a186c4"
    )
    assert semantic_fingerprint(VarRef("A.B")) == semantic_fingerprint(
        VarRef("", segments=(IdentifierSegment("A", False), IdentifierSegment("B", False)))
    )
    assert semantic_fingerprint(VarRef("A.B", state="old")) != semantic_fingerprint(VarRef("A.B"))
    assert semantic_fingerprint(
        ModuleCode(sequences=[Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0))])
    ) != semantic_fingerprint(ModuleCode())


def test_formatter_round_trip_preserves_sections_tails_and_literals() -> None:
    picture = _parsed_source()
    formatted = format_source(picture)
    reparsed = parse_source_text(formatted, log_failures=False)

    assert reparsed == picture
    assert format_source(reparsed) == formatted
    assert "TYPEDEFINITIONS" in formatted
    assert "Clip" in formatted
    assert "Grid = 0.2" in formatted
    assert "Child Invocation" in formatted
    assert valid_header_comments(formatted) == ["(*Reading*)", "(*Worker*)", "(*Characterization*)"]


def valid_header_comments(text: str) -> list[str]:
    return ["(*" + part.split(")")[0] + ")" for part in text.split("(*")[1:]]


def test_field_role_registry_still_covers_public_model_fields() -> None:
    assert dataclass_field_names(VarRef("A.B")) == ("name", "state", "span", "segments")
    picture_fields = dataclass_field_names(BasePicture(header=_module_header("Root")))
    assert picture_fields[-2:] == ("sections", "full_range")
    assert _FIELD_ROLES[VarRef]["name"].value == "semantic"
