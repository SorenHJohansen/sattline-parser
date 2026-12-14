from collections.abc import Callable

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedInput
from lark.tree import Meta

from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser._json_types import require_json_list, require_json_object
from sattline_parser.api import parse_source_text
from sattline_parser.ast import walk
from sattline_parser.formatting import format_source
from sattline_parser.grammar import constants as parser_const
from sattline_parser.models.ast_model import CodeComment, GraphObject, InteractObject
from sattline_parser.models.clauses import (
    Alignment,
    AssignClause,
    ColourSpec,
    EnableClause,
    FlagClause,
    ModuleInViewClause,
    PickButton,
    PolygonPoint,
    ProcedureCall,
    ScaleSelector,
    TailedClause,
)
from sattline_parser.models.expressions import Compare, VarRef
from sattline_parser.models.properties import GraphProperties, InteractBodyEntry
from sattline_parser.models.tails import VarTail
from sattline_parser.serialization import to_jsonable
from sattline_parser.transformer._module_shared import InterimCoords, TextContent, TransformerItem
from sattline_parser.transformer._payloads import CommonProperties

from ._parser_core_test_support import _GraphicsHarness, _repo_path


def test_graphics_interact_mixin_keeps_graph_object_enable_tail() -> None:
    mixin = _GraphicsHarness()
    tail = VarTail("in", "Flag")
    graph_object = mixin.rectangle_object(
        [
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            CommonProperties(enable=EnableClause(True, tail)),
        ]
    )

    assert graph_object.properties.get(parser_const.KEY_ENABLE) is True
    assert graph_object.properties.get(parser_const.KEY_ENABLE_TAIL) == tail


def test_graphics_interact_mixin_builds_graph_objects_and_lists() -> None:
    mixin = _GraphicsHarness()
    coords = ((1.0, 2.0), (3.0, 4.0))
    coord_tail = VarTail("in", "CoordTail")
    payload_tail = VarTail("out", "PayloadTail")

    text_object = mixin.text_object(
        [
            TextContent("Caption"),
            Token(parser_const.TOKEN_VARNAME, "TextVar"),
            InterimCoords(coords=coords, tails=[coord_tail, payload_tail]),
        ]
    )

    assert text_object.type == parser_const.GRAMMAR_VALUE_TEXTOBJECT
    assert text_object.properties.get(parser_const.KEY_COORDS) == coords
    assert text_object.properties.get(parser_const.KEY_TAILS) == [coord_tail, payload_tail]
    assert text_object.properties.get("text_vars") == [VarRef("Caption")]

    skipped_empty_text = mixin.text_object(
        [
            TextContent("Caption"),
            TextContent(""),
            Token(parser_const.TOKEN_VARNAME, "FallbackTextVar"),
            InterimCoords(coords=coords),
        ]
    )

    # The marker binds the text written immediately before it, even when that
    # text is empty; it must not reach back to an earlier caption.
    assert skipped_empty_text.properties.get("text_vars") == [VarRef("")]
    assert mixin.text_content(Meta(), ["Visible text"]) == TextContent("Visible text")

    # A marker with no text before it is grammar-legal: it is kept as an empty
    # label instead of raising or misbinding.
    bare_marker = mixin.text_object([InterimCoords(coords=coords), Token(parser_const.TOKEN_VARNAME, "Broken")])
    assert bare_marker.properties.get("text_vars") == [VarRef("")]

    builders: tuple[tuple[Callable[[list[TransformerItem]], GraphObject], str, bool], ...] = (
        (mixin.rectangle_object, parser_const.GRAMMAR_VALUE_RECTANGLEOBJECT, True),
        (mixin.line_object, parser_const.GRAMMAR_VALUE_LINEOBJECT, True),
        (mixin.oval_object, parser_const.GRAMMAR_VALUE_OVALOBJECT, True),
        (mixin.polygon_object, parser_const.GRAMMAR_VALUE_POLYGONOBJECT, False),
        (mixin.segment_object, parser_const.GRAMMAR_VALUE_SEGMENTOBJECT, True),
    )
    for builder, expected_type, keeps_coords in builders:
        graph_object = builder([InterimCoords(coords=coords, tails=[coord_tail])])
        assert graph_object.type == expected_type
        if keeps_coords:
            assert graph_object.properties.get(parser_const.KEY_COORDS) == coords
        assert graph_object.properties.get(parser_const.KEY_TAILS) == [coord_tail]

    # The composite marker takes only the layer clause.
    composite = mixin.composite_object([7])
    assert composite.type == parser_const.GRAMMAR_VALUE_COMPOSITEOBJECT
    assert composite.properties == {"layer": 7}
    assert mixin.composite_object([]).properties == {}

    wrapped = mixin.graph_object(Meta(), [text_object, 7])
    interact_child = InteractObject(type="Button_", properties={})

    # A ``Layer_`` arrives on the object through ``common_properties``, never as
    # a child of the ``graph_object`` rule, so a stray child is not applied.
    assert "layer" not in wrapped.properties
    assert wrapped is text_object
    assert mixin.graph_objects([text_object, "ignored", GraphObject(type="Rect", properties={})]) == [
        text_object,
        GraphObject(type="Rect", properties={}),
    ]
    assert mixin.interact_objects([interact_child, Tree("wrapper", [interact_child, "ignored"])]) == [
        interact_child,
        interact_child,
    ]

    with pytest.raises(ValueError, match="graph_object expected a GraphObject"):
        mixin.graph_object(Meta(), ["bad"])
    with pytest.raises(ValueError, match="text_content expected a str"):
        mixin.text_content(Meta(), [1, 2])


def test_graph_objects_collects_objects_and_takes_no_section_layer() -> None:
    mixin = _GraphicsHarness()
    rect = mixin.rectangle_object([InterimCoords(coords=((0.0, 0.0), (1.0, 1.0)))])
    text = mixin.text_object(["Caption"])
    explicit = mixin.rectangle_object([InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))), CommonProperties(layer=9)])

    # ``graph_objects`` has no section-level layer production, so only the
    # objects are collected and each keeps its own layer.
    result = mixin.graph_objects([rect, text, explicit])
    assert result == [rect, text, explicit]
    assert "layer" not in rect.properties
    assert "layer" not in text.properties
    assert explicit.properties.get("layer") == 9


def test_graph_object_layer_is_per_object_not_section_level() -> None:
    # The real parser rejects a section-level layer clause. A layer belongs to
    # the object that declares it, so there is nothing to propagate.
    bp = parser_core_parse_source_text(
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "GraphObjects :\n"
        "   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
        "      Layer_ = 2\n"
        "   TextObject ( -0.8 , 0.5 ) ( 0.8 , -0.5 )\n"
        '      "DisplayValue"\n'
        "      Layer_ = 3\n"
        "ENDDEF (*BasePicture*);\n"
    )
    assert bp.moduledef is not None
    assert [go.properties.get("layer") for go in bp.moduledef.graph_objects] == [2, 3]


def test_graphobjects_section_layer_clause_is_rejected() -> None:
    with pytest.raises(UnexpectedInput):
        parser_core_parse_source_text(
            '"SyntaxVersion"\n'
            '"OriginalFileDate"\n'
            '"ProgramDate"\n'
            "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
            "ModuleDef\n"
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "GraphObjects : Layer_ = 2\n"
            "   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
            "ENDDEF (*BasePicture*);\n"
        )


def _composite_source(graph_body: str) -> str:
    return (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "GraphObjects :\n"
        f"{graph_body}\n"
        "ENDDEF (*BasePicture*);\n"
    )


def test_composite_marker_takes_only_the_layer_clause() -> None:
    """Reads `CompositeObject [Layer_ = <int>]` and nothing else."""
    bare = parser_core_parse_source_text(_composite_source("   CompositeObject"))
    assert bare.moduledef is not None
    assert bare.moduledef.graph_objects[0].properties == {}

    layered = parser_core_parse_source_text(_composite_source("   CompositeObject Layer_ = 2"))
    assert layered.moduledef is not None
    assert layered.moduledef.graph_objects[0].properties == {"layer": 2}

    commented = parser_core_parse_source_text(_composite_source("   CompositeObject (* note *) Layer_ = 3"))
    assert commented.moduledef is not None
    assert commented.moduledef.graph_objects[0].properties == {"layer": 3}


def test_composite_marker_rejects_other_object_properties() -> None:
    for body in (
        "   CompositeObject Enable_ = True",
        "   CompositeObject OutlineColour : Colour0 = 2",
    ):
        with pytest.raises(UnexpectedInput):
            parser_core_parse_source_text(_composite_source(body))


def test_graphics_property_readers_accept_on_off() -> None:
    """`On`/`Off` are equivalent to `True`/`False` in a property reader."""
    on = parser_core_parse_source_text(
        _composite_source("   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 ) Enable_ = On")
    )
    off = parser_core_parse_source_text(
        _composite_source("   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 ) Enable_ = Off")
    )

    assert on.moduledef is not None
    assert on.moduledef.graph_objects[0].properties.get(parser_const.KEY_ENABLE) is True
    assert off.moduledef is not None
    assert off.moduledef.graph_objects[0].properties.get(parser_const.KEY_ENABLE) is False


def test_graph_object_handles_standalone_and_attached_connection_nodes() -> None:
    mixin = _GraphicsHarness()

    bare_object = mixin.connection_node_bare([])
    assert bare_object.type == parser_const.GRAMMAR_VALUE_CONNECTIONNODE
    assert bare_object.properties == {}

    positioned = mixin.connection_node([Token("LPAR", "("), 0.25, Token("COMMA", ","), 0.25])
    assert positioned.type == parser_const.GRAMMAR_VALUE_CONNECTIONNODE
    assert positioned.properties.get(parser_const.KEY_COORDS) == (0.25, 0.25)

    with pytest.raises(ValueError, match="connection_node expected two REAL coordinates"):
        mixin.connection_node([0.25])

    merged = mixin.common_properties(
        [
            3,
            GraphObject(parser_const.GRAMMAR_VALUE_CONNECTIONNODE),
            EnableClause(False, VarTail("in", "Enabled")),
            ColourSpec("outline"),
        ]
    )
    # The bare marker used to be dropped here; it is modelled now, so the
    # payload keeps it instead of losing the written construct.
    assert merged == CommonProperties(
        layer=3,
        enable=EnableClause(False, VarTail("in", "Enabled")),
        colours=(ColourSpec("outline"),),
        connection_node=GraphObject(parser_const.GRAMMAR_VALUE_CONNECTIONNODE),
    )
    assert merged.layer == 3


def test_interact_simple_item_extracts_type_from_grammar_tree() -> None:
    # The real grammar yields interact_type_simple as the type name; the type
    # must be extracted, never defaulted to "Interact".
    mixin = _GraphicsHarness()
    simple = mixin.interact_simple_item(
        Meta(),
        [
            "ComBut_",
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            [EnableClause(True)],
        ],
    )
    assert simple.type == "ComBut_"
    with pytest.raises(ValueError, match="interact_simple_item expected an interactor type"):
        mixin.interact_simple_item(Meta(), [InterimCoords(coords=((0.0, 0.0), (1.0, 1.0)))])
    with pytest.raises(ValueError, match="interact_type_simple expected an interactor token"):
        mixin.interact_type_simple([])
    assert mixin.interact_type_simple([Token("COMBUT", "ComBut_")]) == "ComBut_"


def test_interact_scale_selector_maps_relative_and_abs() -> None:
    mixin = _GraphicsHarness()
    assert mixin.interact_scale_selector(Meta(), [Token("RELATIVE_KW", "Relative_")]) == ScaleSelector("relative")
    assert mixin.interact_scale_selector(Meta(), [Token("ABS_KW", "Abs_")]) == ScaleSelector("abs")
    with pytest.raises(ValueError, match="interact_scale_selector expected"):
        mixin.interact_scale_selector(Meta(), [Token("NAME", "Other")])


def test_interact_alignment_and_body_rules_return_typed_payloads() -> None:
    mixin = _GraphicsHarness()

    assert mixin.alignment(Meta(), [Token("LEFTALIGNED", "LeftAligned")]) == Alignment("left")
    assert mixin.alignment(Meta(), [Token("CENTERALIGNED", "CenterAligned")]) == Alignment("center")
    assert mixin.alignment(Meta(), [Token("RIGHTALIGNED", "RightAligned")]) == Alignment("right")
    with pytest.raises(ValueError, match="alignment expected"):
        mixin.alignment(Meta(), [Token("NAME", "Middle")])
    with pytest.raises(ValueError, match="alignment expected"):
        mixin.alignment(Meta(), [])

    clause = EnableClause(True, None)
    assert mixin.interact_body([clause]) is clause
    with pytest.raises(ValueError, match="interact_body expected"):
        mixin.interact_body([])

    comment = Tree(
        "comments",
        [Tree("comment", [Token("COMMENT_START", "(*"), Token("COMMENT_TEXT", " note "), Token("COMMENT_END", "*)")])],
    )
    body = mixin.interact_body_seq([clause, comment])

    assert body[0] is clause
    assert isinstance(body[1], CodeComment)
    assert body[1].text == "(* note *)"


def test_interact_pick_button_models_literal_and_reference() -> None:
    """`IntObjPickButton "=" STRING [VarName]`; VarName is a postfix marker."""
    mixin = _GraphicsHarness()

    literal = mixin.interact_pick_button(Meta(), [Token("INTOBJPICKBUTTON_KW", "IntObjPickButton"), "Pick me"])
    assert literal == PickButton("Pick me")

    reference = mixin.interact_pick_button(
        Meta(), [Token("INTOBJPICKBUTTON_KW", "IntObjPickButton"), "PickVar", Token("VARNAME", "VarName")]
    )
    assert reference == PickButton("PickVar", reference=VarRef("PickVar"))

    with pytest.raises(ValueError, match="interact_pick_button expected"):
        mixin.interact_pick_button(Meta(), [Token("INTOBJPICKBUTTON_KW", "IntObjPickButton")])


def test_interactor_body_accepts_pick_button_and_scale_selector() -> None:
    bp = parser_core_parse_source_text(
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "InteractObjects :\n"
        "   TextBox_ ( -0.8 , 0.9 ) ( 0.8 , 0.7 )\n"
        "      Int_Value\n"
        '      IntObjPickButton = "Pick me"\n'
        '      IntObjPickButton = "PickVar" VarName\n'
        "      RightAligned Relative_\n"
        "ENDDEF (*BasePicture*);\n"
    )

    assert bp.moduledef is not None
    payloads = _body_payloads(bp.moduledef.interact_objects[0])
    assert PickButton("Pick me") in payloads
    assert PickButton("PickVar", reference=VarRef("PickVar")) in payloads
    assert ScaleSelector("relative") in payloads


def test_interact_flag_captures_plain_string_name() -> None:
    # NAME terminals arrive as plain strings after token coercion; the name
    # must land in "name", not in "tail".
    mixin = _GraphicsHarness()
    assert mixin.interact_flag(Meta(), ["Int_Value"]) == FlagClause("Int_Value")
    assert mixin.interact_flag(Meta(), [Token("TEXTOBJECT", "TextObject")]) == FlagClause("TextObject")


def test_common_properties_preserves_layer_enable_and_colour_content() -> None:
    mixin = _GraphicsHarness()
    colour = ColourSpec("outline")
    enable = EnableClause(False, VarTail("in", "Enabled"))
    merged = mixin.common_properties(
        [
            Tree("comment", [Token("COMMENT_START", "(*")]),
            7,
            enable,
            colour,
        ]
    )
    assert merged == CommonProperties(layer=7, enable=enable, colours=(colour,))

    obj = mixin.rectangle_object(
        [
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            merged,
        ]
    )
    assert obj.properties.get("layer") == 7
    assert obj.properties.get(parser_const.KEY_ENABLE) is False
    assert obj.properties.get("colours") == [colour]


def test_combutproc_item_preserves_assignments_flags_enables_layers_and_colours() -> None:
    mixin = _GraphicsHarness()
    assign = AssignClause("Variable", 0, VarTail("out", "AssignTail"))
    enable = EnableClause(True, VarTail("in", "En"))
    flag = FlagClause("Abs_")
    colour = ColourSpec("outline", assignments=(TailedClause("Colour0", 2),))
    item = mixin.combutproc_item(
        Meta(),
        [
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            mixin.combutproc_tail([3]),
            mixin.combutproc_tail([assign]),
            mixin.combutproc_tail([enable]),
            mixin.combutproc_tail([flag]),
            mixin.combutproc_tail([colour]),
        ],
    )
    assert item.properties.get("layers") == [3]
    assert item.properties.get("assigns") == [assign]
    assert item.properties.get("enables") == [enable]
    assert item.properties.get("flags") == [flag]
    assert item.properties.get("colours") == [colour]
    assert item.properties.get("tails") == [VarTail("out", "AssignTail"), VarTail("in", "En")]

    with pytest.raises(ValueError, match="combutproc_tail expected a tail item"):
        mixin.combutproc_tail([])


def test_procedure_call_keeps_name_out_of_args() -> None:
    mixin = _GraphicsHarness()
    assert mixin.procedure_call(Meta(), ["OpenValve", 42]) == ProcedureCall("OpenValve", (42,))
    assert mixin.procedure_args([1, Token("COMMA", ","), VarTail("in", "Arg")]) == [1, VarTail("in", "Arg")]
    with pytest.raises(ValueError, match="procedure_call missing name"):
        mixin.procedure_call(Meta(), [42])


def test_tailed_clause_handlers_build_typed_plain_and_tailed_clauses() -> None:
    mixin = _GraphicsHarness()
    tail = VarTail("in", "T")
    width = TailedClause(parser_const.GRAMMAR_VALUE_WIDTH_KEY, 2, tail)
    style = TailedClause(parser_const.GRAMMAR_VALUE_COLOURSTYLE, 1.5, tail)
    colour0 = TailedClause(parser_const.GRAMMAR_VALUE_COLOUR0, 1, tail)
    colour1 = TailedClause(parser_const.GRAMMAR_VALUE_COLOUR1, 3)

    assert mixin.format_string_tailed(
        Meta(), [Token("FORMATSTRING", parser_const.GRAMMAR_VALUE_FORMAT_STRING), "%d", tail]
    ) == TailedClause(parser_const.GRAMMAR_VALUE_FORMAT_STRING, "%d", tail)
    assert mixin.format_string_plain(
        Meta(), [Token("FORMATSTRING", parser_const.GRAMMAR_VALUE_FORMAT_STRING), 5]
    ) == TailedClause(parser_const.GRAMMAR_VALUE_FORMAT_STRING, 5)
    assert mixin.format_string([TailedClause(parser_const.GRAMMAR_VALUE_FORMAT_STRING, 5)]) == TailedClause(
        parser_const.GRAMMAR_VALUE_FORMAT_STRING, 5
    )
    assert mixin.value_fraction_tailed(
        Meta(), [Token("VALUEFRACTION", parser_const.GRAMMAR_VALUE_VALUEFRACTION), 2, tail]
    ) == (TailedClause(parser_const.GRAMMAR_VALUE_VALUEFRACTION, 2, tail))
    assert mixin.value_fraction_plain(
        Meta(), [Token("VALUEFRACTION", parser_const.GRAMMAR_VALUE_VALUEFRACTION), 2]
    ) == (TailedClause(parser_const.GRAMMAR_VALUE_VALUEFRACTION, 2))
    assert mixin.value_fraction([TailedClause(parser_const.GRAMMAR_VALUE_VALUEFRACTION, 2)]) == TailedClause(
        parser_const.GRAMMAR_VALUE_VALUEFRACTION, 2
    )
    assert mixin.width_tailed(Meta(), [Token("WIDTH_KEY", parser_const.GRAMMAR_VALUE_WIDTH_KEY), 2, tail]) == width
    assert mixin.width_plain(Meta(), [Token("WIDTH_KEY", parser_const.GRAMMAR_VALUE_WIDTH_KEY), 2]) == TailedClause(
        parser_const.GRAMMAR_VALUE_WIDTH_KEY, 2
    )
    assert mixin.width([width]) == width
    assert (
        mixin.assign_colour_tailed(Meta(), [Token("COLOUR0", parser_const.GRAMMAR_VALUE_COLOUR0), 1, tail]) == colour0
    )
    assert mixin.assign_colour_plain(Meta(), [Token("COLOUR0", parser_const.GRAMMAR_VALUE_COLOUR0), 1]) == TailedClause(
        parser_const.GRAMMAR_VALUE_COLOUR0, 1
    )
    assert mixin.assign_colour([colour0]) == colour0
    assert (
        mixin.colour_style_tailed(Meta(), [Token("COLOURSTYLE", parser_const.GRAMMAR_VALUE_COLOURSTYLE), 1.5, tail])
        == style
    )
    assert mixin.colour_style_plain(Meta(), [Token("COLOURSTYLE", parser_const.GRAMMAR_VALUE_COLOURSTYLE), 1.5]) == (
        TailedClause(parser_const.GRAMMAR_VALUE_COLOURSTYLE, 1.5)
    )
    assert mixin.colour_style([style]) == style
    assert mixin.colour_assignments([colour0, Token("JUNK", ","), colour1]) == (colour0, colour1)
    assert mixin.outline_colour(Meta(), [width, (colour0, colour1), style]) == ColourSpec(
        "outline", width=width, assignments=(colour0, colour1), style=style
    )
    assert mixin.fill_colour(Meta(), [(colour0,)]) == ColourSpec("fill", assignments=(colour0,))
    assert mixin.color_properties([ColourSpec("fill")]) == ColourSpec("fill")

    with pytest.raises(ValueError, match="tailed clause expected a keyword and a value"):
        mixin._tailed_clause([Token("JUNK", ",")])
    with pytest.raises(ValueError, match="expected a tailed clause"):
        mixin.format_string([])
    with pytest.raises(ValueError, match="color_properties expected a colour block"):
        mixin.color_properties([])


def _body_payloads(interactor: InteractObject) -> list[InteractBodyEntry]:
    """Return one interactor's typed body entries."""
    return list(interactor.properties.get("body") or ())


def test_polygon_object_keeps_points_and_per_coordinate_tails() -> None:
    mixin = _GraphicsHarness()
    bound = VarTail("in", "PointToggle")

    polygon = mixin.polygon_object(
        [
            ["Polyline"],
            InterimCoords(coords=(0.0, 1.0)),
            InterimCoords(coords=(1.0, 1.0), tails=[bound], coord_tails=((), (bound,))),
        ]
    )

    assert polygon.properties.get(parser_const.KEY_POINTS) == [
        PolygonPoint(0.0, 1.0),
        PolygonPoint(1.0, 1.0, y_tails=(bound,)),
    ]
    # The flat view keeps the same tail object, and the walk emits it once.
    assert polygon.properties.get(parser_const.KEY_TAILS) == [bound]


def test_text_object_keeps_its_typed_clauses_and_connection_node() -> None:
    mixin = _GraphicsHarness()
    width = TailedClause("Width_", 6)
    fraction = TailedClause("ValueFraction", 2)
    format_string = TailedClause("Format_String_", "%g")
    alignment = Alignment("right")
    node = GraphObject("ConnectionNode", {"coords": (0.6, 0.2)})

    text = mixin.text_object(
        [
            TextContent("LabelValue"),
            Token(parser_const.TOKEN_VARNAME, "LabelValue"),
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            width,
            fraction,
            format_string,
            alignment,
            node,
        ]
    )
    properties = text.properties

    assert properties.get(parser_const.KEY_WIDTH) is width
    assert properties.get(parser_const.KEY_VALUE_FRACTION) is fraction
    assert properties.get(parser_const.KEY_FORMAT_STRING) is format_string
    assert properties.get(parser_const.KEY_ALIGNMENTS) == [alignment]
    assert properties.get(parser_const.KEY_CONNECTION_NODE) is node
    assert properties.get(parser_const.KEY_TEXT_VARS) == [VarRef("LabelValue")]


def test_common_properties_keeps_a_bare_connection_node() -> None:
    """The bare marker is modelled, not skipped, so its presence survives."""
    mixin = _GraphicsHarness()
    bare = mixin.connection_node_bare([])

    payload = mixin.common_properties([bare, CommonProperties(connection_node=bare)])

    assert payload.connection_node is bare
    rectangle = mixin.rectangle_object([InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))), payload])
    assert rectangle.properties.get(parser_const.KEY_CONNECTION_NODE) is bare
    assert parser_const.KEY_COORDS not in bare.properties


def test_a_second_bare_connection_node_marker_is_rejected() -> None:
    mixin = _GraphicsHarness()

    with pytest.raises(ValueError, match="more than one bare ConnectionNode"):
        mixin.common_properties([mixin.connection_node_bare([]), mixin.connection_node_bare([])])


def test_a_text_object_with_both_connection_node_forms_is_rejected() -> None:
    """One property key holds both shapes, so the ambiguous pair is refused."""
    mixin = _GraphicsHarness()
    positioned = GraphObject("ConnectionNode", {"coords": (0.5, 0.5)})
    bare = mixin.connection_node_bare([])

    with pytest.raises(ValueError, match="more than one ConnectionNode"):
        mixin.text_object(
            [
                InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
                positioned,
                CommonProperties(connection_node=bare),
            ]
        )


def test_applying_a_bare_connection_node_twice_is_rejected() -> None:
    """The property key is singular, so a second application refuses to overwrite."""
    mixin = _GraphicsHarness()
    properties = GraphProperties()
    payload = mixin.common_properties([mixin.connection_node_bare([])])
    mixin._apply_common_properties(properties, [payload])

    with pytest.raises(ValueError, match="more than one ConnectionNode"):
        mixin._apply_common_properties(properties, [payload])


def test_a_bare_connection_node_survives_parse_walk_and_format() -> None:
    source = (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: BareNode"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "GraphObjects :\n"
        "   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) ConnectionNode\n"
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(source)
    assert bp.moduledef is not None
    rectangle = bp.moduledef.graph_objects[0]
    node = rectangle.properties.get(parser_const.KEY_CONNECTION_NODE)
    assert isinstance(node, GraphObject)
    assert node.type == parser_const.GRAMMAR_VALUE_CONNECTIONNODE
    assert node.properties == {}
    assert any(event.node is node for event in walk(bp))

    # The serializer is structural, so the modelled marker appears in the data
    # view without a serializer change.
    payload = require_json_object(to_jsonable(bp))
    module_def = require_json_object(payload["moduledef"])
    objects = require_json_list(module_def["graph_objects"])
    first = require_json_object(objects[0])
    properties = require_json_object(first["properties"])
    assert properties["connection_node"] == {"type": "ConnectionNode", "properties": {}, "span": None}

    formed = format_source(bp)

    assert formed.count("ConnectionNode") == 1
    assert parse_source_text(formed) == bp


def test_graph_object_geometry_fixture_keeps_every_property_it_spells() -> None:
    """End to end: a polygon's points and a text object's clauses reach the AST."""
    source = _repo_path("tests", "fixtures", "corpus", "valid", "GraphObjectGeometry.s").read_text(encoding="utf-8")
    bp = parser_core_parse_source_text(source)
    assert bp.moduledef is not None
    objects = {graph_object.type: graph_object for graph_object in bp.moduledef.graph_objects}

    polygon = objects[parser_const.GRAMMAR_VALUE_POLYGONOBJECT]
    points = polygon.properties.get(parser_const.KEY_POINTS)
    assert points is not None
    assert [(point.x, point.y) for point in points] == [
        (-0.9, 0.9),
        (-0.5, 0.9),
        (0.5, 0.9),
        (0.5, 0.4),
        (-0.5, 0.4),
    ]
    # The bound coordinate is the fourth point's y, and the flat view holds the
    # same tail object rather than a copy.
    assert polygon.properties.get(parser_const.KEY_TAILS) == [points[3].y_tails[0]]
    bound = points[3].y_tails[0]
    assert isinstance(bound, VarTail) and bound.value == "PointToggle"
    assert [point.x_tails for point in points] == [(), (), (), (), ()]

    text = objects[parser_const.GRAMMAR_VALUE_TEXTOBJECT]
    width = text.properties.get(parser_const.KEY_WIDTH)
    assert width is not None
    assert (width.key, width.value) == ("Width_", 6)
    assert isinstance(width.tail, VarTail) and width.tail.value == "LabelWidth"
    tails = text.properties.get(parser_const.KEY_TAILS)
    assert tails is not None
    assert width.tail is tails[0]
    value_fraction = text.properties.get(parser_const.KEY_VALUE_FRACTION)
    assert value_fraction is not None
    assert value_fraction.value == 2
    format_string = text.properties.get(parser_const.KEY_FORMAT_STRING)
    assert format_string is not None
    assert format_string.value == "%g"
    alignments = text.properties.get(parser_const.KEY_ALIGNMENTS)
    assert alignments is not None
    assert [alignment.value for alignment in alignments] == ["right"]
    connection_node = text.properties.get(parser_const.KEY_CONNECTION_NODE)
    assert connection_node is not None
    assert connection_node.properties.get(parser_const.KEY_COORDS) == (0.6, 0.2)


def test_interact_widgets_fixture_preserves_types_names_and_assignments() -> None:
    # End-to-end regression: parsing InteractWidgets.s must not silently drop
    # interactor types, flag names, or assignment lines.
    source = _repo_path("tests", "fixtures", "corpus", "valid", "InteractWidgets.s").read_text(encoding="utf-8")
    bp = parser_core_parse_source_text(source)
    assert bp.moduledef is not None
    interactors = {io.type: io for io in bp.moduledef.interact_objects}

    assert set(interactors) == {"TextBox_", "ComBut_", "ComButProc_"}
    text_box = interactors["TextBox_"]
    body_text = " ".join(repr(item) for item in text_box.properties.get("body") or [])
    assert "Int_Value" in body_text and "Digits_" in body_text
    # ``Abs_``/``Relative_`` are modelled as a distinct scale-mode selector now.
    assert ScaleSelector("abs") in _body_payloads(text_box)
    assert ScaleSelector("abs") in _body_payloads(interactors["ComBut_"])

    proc_item = interactors["ComButProc_"]
    assigns = proc_item.properties.get("assigns")
    assert assigns is not None
    assert "Variable" in repr(assigns)


def test_interact_body_is_typed_and_keeps_alignment_and_comments() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "InteractObjects :\n"
        "    TextBox_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
        "        (* body comment *)\n"
        "        RightAligned\n"
        '        IntObjPickButton = "PickVar" VarName\n'
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(code)
    assert bp.moduledef is not None

    body = bp.moduledef.interact_objects[0].properties.get(parser_const.KEY_BODY)
    assert body is not None
    assert any(isinstance(entry, Alignment) and entry.value == "right" for entry in body)
    assert any(isinstance(entry, CodeComment) and "body comment" in entry.text for entry in body)
    assert any(isinstance(entry, PickButton) and entry.value == "PickVar" for entry in body)
    assert not any(isinstance(entry, Tree) for entry in body)


def test_interact_body_entries_are_typed_payloads() -> None:
    source = _repo_path("tests", "fixtures", "corpus", "valid", "InteractWidgets.s").read_text(encoding="utf-8")
    bp = parser_core_parse_source_text(source)
    assert bp.moduledef is not None

    bodies = [item.properties.get(parser_const.KEY_BODY) for item in bp.moduledef.interact_objects]
    non_empty = [body for body in bodies if body is not None]
    assert non_empty
    for body in non_empty:
        assert all(not isinstance(entry, Tree) for entry in body)


def test_moduledef_options_fixture_preserves_grid_zoom_and_layers() -> None:
    source = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ZoomLimits = 0.5 2.0\n"
        "Zoomable\n"
        "Grid = 10.0\n"
        "Two_Layers_ LayerLimit_ = 3.0\n"
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(source)
    assert bp.moduledef is not None
    assert bp.moduledef.zoom_limits == (0.5, 2.0)
    assert bp.moduledef.zoomable is True
    assert bp.moduledef.grid == 10.0
    # 3.0 is the zoom level at which the module switches to layer 2.
    assert bp.moduledef.layer_limit == 3.0


def test_graphics_interact_mixin_cover_interact_helpers_and_validation_errors() -> None:
    mixin = _GraphicsHarness()
    coords = ((0.0, 0.0), (1.0, 1.0))
    coord_tail = VarTail("in", "CoordTail")
    proc = mixin.procedure_call(Meta(), [Token("NAME", "ToggleWindow"), "arg1", 2])
    assert proc.name == "ToggleWindow"
    # A plain-string name (the real NAME->str coercion) must land in name, not args.
    assert mixin.procedure_call(Meta(), ["OpenValve", "argA"]) == ProcedureCall("OpenValve", ("argA",))
    combut = mixin.combutproc_item(
        Meta(),
        [
            InterimCoords(coords=coords, tails=[coord_tail]),
            proc,
            ProcedureCall("OtherProc"),
        ],
    )
    enable_body = EnableClause(True, VarTail("in", "EnableVar"))
    simple = mixin.interact_simple_item(
        Meta(),
        [
            "Button_",
            InterimCoords(coords=coords),
            [enable_body],
        ],
    )

    assert combut.type == parser_const.GRAMMAR_VALUE_COMBUTPROC
    assert combut.properties.get(parser_const.KEY_COORDS) == [coords]
    assert combut.properties.get(parser_const.KEY_PROCEDURE) == ProcedureCall("OtherProc")
    assert combut.properties.get(parser_const.KEY_TAILS) == [coord_tail]
    assert simple.type == "Button_"
    assert simple.properties.get(parser_const.KEY_COORDS) == [coords]
    assert simple.properties.get(parser_const.KEY_BODY) == [enable_body]
    assert simple.properties.get(parser_const.KEY_TAILS) == [VarTail("in", "EnableVar")]

    without_body = mixin.interact_simple_item(Meta(), ["Button_", InterimCoords(coords=coords)])
    assert without_body.properties.get(parser_const.KEY_BODY) is None

    assert mixin.enable(Meta(), [False, VarTail("in", "EnableExpr")]) == EnableClause(
        False, VarTail("in", "EnableExpr")
    )
    assert mixin.enable_combut(Meta(), [False, Compare(VarRef("Flag"), "==", 1)]) == EnableClause(
        False, Compare(VarRef("Flag"), "==", 1)
    )
    assert mixin.enable_expression([Token("JUNK", "="), "Expr"]) == "Expr"
    assert mixin.module_in_view(Meta(), [True, VarTail("out", "Visible")]) == ModuleInViewClause(
        True, VarTail("out", "Visible")
    )
    assert mixin.interact_assign_variable_tailed(Meta(), ["Setpoint", 5, VarTail("out", "OutVar")]) == AssignClause(
        "Setpoint", 5, VarTail("out", "OutVar")
    )
    assert mixin.interact_assign_variable_plain(Meta(), ["Setpoint", 5]) == AssignClause("Setpoint", 5)
    assert mixin.interact_assign_variable([AssignClause("Setpoint", 5)]) == AssignClause("Setpoint", 5)
    assert mixin.interact_flag(Meta(), [Token(parser_const.KEY_NAME, "Abs_"), VarTail("in", "InVar")]) == FlagClause(
        "Abs_", VarTail("in", "InVar")
    )
    # The grammar accepts no literal after the flag, so a stray STRING or
    # SIGNED_INT token is not stored anywhere on the clause.
    assert mixin.interact_flag(Meta(), ["Abs_", Token(parser_const.KEY_STRING, "label")]) == FlagClause("Abs_")
    assert mixin.interact_flag(Meta(), ["Abs_", Token(parser_const.KEY_SIGNED_INT, "1")]) == FlagClause("Abs_")
    assert mixin.interact_value_line([1]) == 1
    assert mixin.layer_info([Token("JUNK", ":"), 4]) == 4
    assert mixin.seq_control_opt(["SEQ_CONTROL", "SEQTIMER"]).data == parser_const.KEY_SEQ_CONTROL_OPS
    assert mixin.codeblock_coord([Token("LPAR", "("), 1, 2]) == (1.0, 2.0)
    assert mixin.objsizedef([Token("LPAR", "("), 3, 4]) == (3.0, 4.0)

    with pytest.raises(ValueError, match="enable_expression expected"):
        mixin.enable_expression([Token("JUNK", "=")])
    with pytest.raises(ValueError, match="interact_assign_variable expected"):
        mixin.interact_assign_variable(["bad"])
    with pytest.raises(ValueError, match="interact assignment expected a name and a value"):
        mixin.interact_assign_variable_plain(Meta(), [])
    with pytest.raises(ValueError, match="interact_flag expected a flag name"):
        mixin.interact_flag(Meta(), [])
    with pytest.raises(ValueError, match="interact_value_line expected a value"):
        mixin.interact_value_line([])
    with pytest.raises(ValueError, match="layer_info expected"):
        mixin.layer_info(["bad"])
    with pytest.raises(ValueError, match="codeblock_coord expected 2 coordinate values"):
        mixin.codeblock_coord([1])
    with pytest.raises(ValueError, match="objsizedef expected 2 size values"):
        mixin.objsizedef([1])


def test_a_repeated_singular_graph_clause_is_rejected() -> None:
    mixin = _GraphicsHarness()

    with pytest.raises(ValueError, match="Layer_"):
        mixin.common_properties([1, 2])
    with pytest.raises(ValueError, match="Enable_"):
        mixin.common_properties([EnableClause(True), EnableClause(False)])


def test_colour_clause_keys_are_compared_through_the_identifier_fold() -> None:
    mixin = _GraphicsHarness()

    colour = mixin._colour_spec(
        "outline",
        [
            TailedClause("WIDTH_", 2),
            (TailedClause("COLOUR0", 1),),
            TailedClause("COLOURSTYLE", 1.0),
        ],
    )

    assert colour.width is not None and colour.width.key == "WIDTH_"
    assert colour.style is not None and colour.style.key == "COLOURSTYLE"
    assert [assignment.key for assignment in colour.assignments] == ["COLOUR0"]

    with pytest.raises(ValueError, match="Width_"):
        mixin._colour_spec("outline", [TailedClause("Width_", 1), TailedClause("WIDTH_", 2)])
    with pytest.raises(ValueError, match="ColourStyle"):
        mixin._colour_spec("outline", [TailedClause("ColourStyle", 1.0), TailedClause("COLOURSTYLE", 2.0)])


def test_a_procedure_interactor_keeps_the_written_keyword_and_exposes_a_folded_kind() -> None:
    mixin = _GraphicsHarness()
    coords = ((0.0, 0.0), (1.0, 1.0))
    proc = ProcedureCall("ToggleWindow")

    procedure_interact = mixin.combutproc_item(
        Meta(), [Token("PROCEDUREINTERACT", "ProcedureInteract"), InterimCoords(coords=coords), proc]
    )
    combutproc = mixin.combutproc_item(Meta(), [Token("COMBUTPROC", "ComButProc_"), InterimCoords(coords=coords), proc])

    assert procedure_interact.type == "ProcedureInteract"
    assert procedure_interact.kind == "PROCEDUREINTERACT"
    assert combutproc.type == "ComButProc_"
    assert combutproc.kind == "COMBUTPROC_"
    # Hand-built items without the keyword keep the historical default.
    assert mixin.combutproc_item(Meta(), [InterimCoords(coords=coords), proc]).type == (
        parser_const.GRAMMAR_VALUE_COMBUTPROC
    )


def test_a_var_name_marker_does_not_reach_past_another_marker() -> None:
    mixin = _GraphicsHarness()
    coords = ((0.0, 0.0), (1.0, 1.0))

    graph_object = mixin.text_object(
        [
            TextContent("Caption"),
            Token(parser_const.TOKEN_VARNAME, "First"),
            Token(parser_const.TOKEN_VARNAME, "Second"),
            InterimCoords(coords=coords),
        ]
    )

    # The first marker takes the caption; the second has no text of its own.
    assert graph_object.properties.get("text_vars") == [VarRef("Caption"), VarRef("")]


def test_a_repeated_singular_text_object_clause_is_rejected() -> None:
    mixin = _GraphicsHarness()

    cases: list[tuple[list[TransformerItem], str]] = [
        ([TailedClause("Width_", 6), TailedClause("Width_", 7)], "Width_"),
        ([TailedClause("ValueFraction", 2), TailedClause("ValueFraction", 3)], "ValueFraction"),
        ([TailedClause("Format_String_", "%g"), TailedClause("Format_String_", "%f")], "Format_String_"),
        (
            [GraphObject("ConnectionNode", {"coords": (0.0, 0.0)}), GraphObject("ConnectionNode", {})],
            "ConnectionNode",
        ),
    ]
    for items, label in cases:
        with pytest.raises(ValueError, match=label):
            mixin.text_object(items)


def test_text_object_clause_keys_are_compared_through_the_identifier_fold() -> None:
    mixin = _GraphicsHarness()

    text = mixin.text_object(
        [
            TailedClause("WIDTH_", 6),
            TailedClause("VALUEFRACTION", 2),
            TailedClause("FORMAT_STRING_", "%g"),
        ]
    )

    width = text.properties.get(parser_const.KEY_WIDTH)
    assert width is not None
    assert width.key == "WIDTH_"
    value_fraction = text.properties.get(parser_const.KEY_VALUE_FRACTION)
    assert value_fraction is not None
    assert value_fraction.key == "VALUEFRACTION"
    format_string = text.properties.get(parser_const.KEY_FORMAT_STRING)
    assert format_string is not None
    assert format_string.key == "FORMAT_STRING_"

    # A mixed-case repeat is the same clause, so it is rejected too.
    with pytest.raises(ValueError, match="Width_"):
        mixin.text_object([TailedClause("Width_", 6), TailedClause("WIDTH_", 7)])
