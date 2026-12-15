"""Fast-path checks for annotation containers with and without expression tails."""

from __future__ import annotations

from sattline_parser.models.ast_model import GraphObject, InteractObject, ModuleDef, ModuleHeader
from sattline_parser.models.clauses import (
    Alignment,
    AssignClause,
    ColourSpec,
    EnableClause,
    FlagClause,
    PolygonPoint,
    ProcedureCall,
    TailedClause,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.tails import VarTail
from sattline_parser.validation.annotations import (
    _graph_object_may_have_tail,
    _interact_object_may_have_tail,
    check_annotation_tails,
)
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph

from .._typing_support import invalid_value


def test_graph_object_fast_path_detects_each_tail_source() -> None:
    tail = VarRef("Flag")
    assert _graph_object_may_have_tail(GraphObject("Text", properties={})) is False
    assert _graph_object_may_have_tail(GraphObject("Text", properties={"width": TailedClause("Width_", 1, tail)}))
    assert _graph_object_may_have_tail(
        GraphObject(
            "Text",
            properties={"colours": [ColourSpec("outline", assignments=(TailedClause("Colour0", 1, tail),))]},
        )
    )
    assert _graph_object_may_have_tail(
        GraphObject("Polygon", properties={"points": [PolygonPoint(0.0, 0.0, x_tails=(tail,))]})
    )
    assert not _graph_object_may_have_tail(GraphObject("Polygon", properties={"points": [PolygonPoint(0.0, 0.0)]}))
    assert not _graph_object_may_have_tail(GraphObject("Text", properties={"colours": [ColourSpec("outline")]}))
    assert _graph_object_may_have_tail(
        GraphObject(
            "Text",
            properties={"connection_node": GraphObject("Anchor", properties={"enable_tail": tail})},
        )
    )
    assert not _graph_object_may_have_tail(GraphObject("Text", properties={"connection_node": GraphObject("Anchor")}))


def test_interact_object_fast_path_detects_each_tail_source() -> None:
    tail = VarRef("Flag")
    assert _interact_object_may_have_tail(InteractObject("ComBut", properties={})) is False
    assert _interact_object_may_have_tail(InteractObject("ComBut", properties={"tails": [tail]}))
    assert _interact_object_may_have_tail(
        InteractObject("ComBut", properties={"assigns": [AssignClause("A", 1, tail)]})
    )
    assert not _interact_object_may_have_tail(InteractObject("ComBut", properties={"assigns": [AssignClause("A", 1)]}))
    assert _interact_object_may_have_tail(InteractObject("ComBut", properties={"enables": [EnableClause(True, tail)]}))
    assert _interact_object_may_have_tail(InteractObject("ComBut", properties={"flags": [FlagClause("Flag", tail)]}))
    assert _interact_object_may_have_tail(
        InteractObject(
            "ComBut",
            properties={"colours": [ColourSpec("outline", assignments=(TailedClause("Colour0", 1, tail),))]},
        )
    )
    assert not _interact_object_may_have_tail(InteractObject("ComBut", properties={"colours": [ColourSpec("outline")]}))
    assert _interact_object_may_have_tail(
        InteractObject("ComBut", properties={"procedure": ProcedureCall("Proc", (tail,))})
    )
    assert not _interact_object_may_have_tail(
        InteractObject("ComBut", properties={"procedure": ProcedureCall("Proc", (VarTail("in", "Flag"),))})
    )
    assert _interact_object_may_have_tail(
        InteractObject("ComBut", properties={"body": [TailedClause("Width_", 1, tail)]})
    )
    assert _interact_object_may_have_tail(
        InteractObject(
            "ComBut",
            properties={"body": [ColourSpec("fill", assignments=(TailedClause("Colour0", 1, tail),))]},
        )
    )
    assert _interact_object_may_have_tail(
        InteractObject("ComBut", properties={"body": invalid_value([ProcedureCall("Proc", (tail,))])})
    )
    assert _interact_object_may_have_tail(InteractObject("ComBut", properties={"body": [VarRef("Flag")]}))
    assert not _interact_object_may_have_tail(
        InteractObject(
            "ComBut",
            properties={
                "body": invalid_value(
                    [
                        AssignClause("A", 1),
                        ColourSpec("fill"),
                        ProcedureCall("Proc", (VarTail("in", "Flag"),)),
                        Alignment("left"),
                        1,
                    ]
                )
            },
        )
    )


def test_annotation_fast_path_returns_for_empty_containers() -> None:
    scope = Scope(parent=None, declarations={})
    graph = TypeGraph.from_datatypes([])
    errors: list[Diagnostic] = []
    check_annotation_tails(ModuleHeader(name="Empty"), scope, {}, graph, errors)
    check_annotation_tails(ModuleDef(), scope, {}, graph, errors)
    assert errors == []
