"""Focused coverage tests for annotation tail validation branches."""

from __future__ import annotations

from sattline_parser.models.ast_model import DataType, GraphObject, InteractObject, ModuleDef, ModuleHeader
from sattline_parser.models.clauses import (
    AssignClause,
    ColourSpec,
    EnableClause,
    ModuleArguments,
    NestedClipping,
    NestedClippingValue,
    PolygonPoint,
    ProcedureCall,
    TailedClause,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.validation.annotations import check_annotation_tails
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph

from .._typing_support import invalid_value


def _context() -> tuple[Scope, dict[str, DataType], TypeGraph, list[Diagnostic]]:
    return Scope(parent=None, declarations={}), {}, TypeGraph.from_datatypes([]), []


def _messages(errors: list[Diagnostic]) -> str:
    return "\n".join(error.message for error in errors)


def test_point_and_coordinate_clipping_tails_are_walked() -> None:
    point = PolygonPoint(
        0.0,
        0.0,
        x_clippings=(
            NestedClipping(
                values=(NestedClippingValue(0.0, VarRef("MissingPointClip")),),
            ),
        ),
    )
    coord_clipping = NestedClipping(
        values=(NestedClippingValue(0.0, VarRef("MissingCoordClip")),),
    )
    node = GraphObject(
        "PolygonObject",
        properties={
            "points": [point],
            "coord_clippings": ((), (coord_clipping,)),
        },
    )
    scope, records, graph, errors = _context()
    check_annotation_tails(node, scope, records, graph, errors)
    text = _messages(errors)
    assert "MissingPointClip" in text
    assert "MissingCoordClip" in text

    errors.clear()
    check_annotation_tails(ModuleDef(graph_objects=[node]), scope, records, graph, errors)
    assert "MissingPointClip" in _messages(errors)


def test_interact_object_colour_and_body_tails_are_walked() -> None:
    first_colour = ColourSpec(
        kind="outline",
        assignments=(TailedClause(key="Colour0", value=1, tail=VarRef("InteractColour1")),),
    )
    second_colour = ColourSpec(
        kind="fill",
        assignments=(TailedClause(key="Colour1", value=2, tail=VarRef("InteractColour2")),),
    )
    body_colour = ColourSpec(
        kind="fill",
        assignments=(TailedClause(key="Colour0", value=1, tail=VarRef("InteractBodyColour")),),
    )
    obj = InteractObject(
        "ComBut_",
        properties=invalid_value(
            {
                "colours": [first_colour, second_colour],
                "body": [
                    EnableClause(True, None),
                    TailedClause(key="Width_", value=1, tail=VarRef("InteractBodyWidth")),
                    body_colour,
                    ProcedureCall("Proc", (VarRef("InteractArgA"), VarRef("InteractArgB"))),
                    VarRef("InteractBodyTail"),
                ],
            }
        ),
    )
    scope, records, graph, errors = _context()
    check_annotation_tails(obj, scope, records, graph, errors)
    text = _messages(errors)
    for name in (
        "InteractColour1",
        "InteractColour2",
        "InteractBodyColour",
        "InteractBodyWidth",
        "InteractArgA",
        "InteractArgB",
        "InteractBodyTail",
    ):
        assert name in text


def test_module_header_coordinate_fallback_and_assign_tail() -> None:
    header = ModuleHeader(
        name="Base",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        invoke_coord_tails=[],
        coordinate_tails=((VarRef("HeaderCoordFallback"),),),
        arguments=ModuleArguments(
            assigns=(
                AssignClause("First", 1, None),
                AssignClause("Second", 2, VarRef("HeaderAssignTail")),
            ),
        ),
    )
    scope, records, graph, errors = _context()
    check_annotation_tails(header, scope, records, graph, errors)
    text = _messages(errors)
    assert "HeaderCoordFallback" in text
    assert "HeaderAssignTail" in text


def test_module_def_fast_path_accepts_an_interact_object_tail() -> None:
    interact = InteractObject(
        "ComBut_",
        properties={"tails": [VarRef("InteractFromModuleDef")]},
    )
    module_def = ModuleDef(interact_objects=[interact])
    scope, records, graph, errors = _context()
    check_annotation_tails(module_def, scope, records, graph, errors)
    assert "InteractFromModuleDef" in _messages(errors)
