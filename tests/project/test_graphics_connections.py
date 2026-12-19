"""Authoritative graphical connection facts over source graphics and companions."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser._json_types import JsonObject, JsonValue, require_json_list, require_json_object
from sattline_parser.models.ast_model import GraphObject, ModuleTypeDef, ModuleTypeInstance
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.project import (
    LoadMode,
    ProgramFormat,
    ProjectIndex,
    ReferenceOrigin,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    query_facts,
)
from sattline_parser.project import facts as facts_module
from sattline_parser.project import graphics_connections as connections_module
from sattline_parser.project.graphics_connections import (
    COMPANION_CONNECTION_RECORD_SHAPE,
    GRAPHICS_COMPANION_WIRE_RECORD_SHAPE_PROVEN,
    SOURCE_CONNECTION_WIRE_SHAPE,
    GraphicsConnectionEndpointRole,
    GraphicsConnectionRecordShape,
    GraphicsConnectionShapeStatus,
    GraphicsConnectionSupply,
    GraphicsConnectionTargetKind,
    _Affine,
    _child_affine,
    _coord_pair,
    build_graphics_connections,
    query_graphics_connections,
)
from sattline_parser.project.graphics_cursor import GraphicsParseMode
from sattline_parser.project.graphics_parsing import parse_graphics_text

GRAPHICS_CONNECTION_SOURCE = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Main"

BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Leaf = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      InParam: real;
      OutParam: real;
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )
         "InParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
      TextObject ( 1.0 , 0.5 ) ( 1.2 , 0.6 )
         "OutParam" VarName
         ConnectionNode ( 1.0 , 0.5 )
   ENDDEF (*Leaf*);
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;
   Second Invocation ( 2.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf (
      InParam => 1.0);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
GraphObjects :
   PolygonObject ( 0.0 , 0.0 ) ( 1.0 , 0.0 )
   PolygonObject Polyline ( 0.0 , 0.0 ) ( 1.0 , 0.0 )
   PolygonObject Polyline Connection ( 1.0 , 0.5 ) ( 2.0 , 0.5 )
ENDDEF (*BasePicture*);
"""

_HEADER = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Main"
"""

_LEAF_NODES = """\
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )
         "InParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
      TextObject ( 1.0 , 0.5 ) ( 1.2 , 0.6 )
         "OutParam" VarName
         ConnectionNode ( 1.0 , 0.5 )
"""


def _source(*, moduletype_body: str, submodules: str = "", root_objects: str) -> str:
    return (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "   Leaf = MODULEDEFINITION DateCode_ 1\n"
        + "   MODULEPARAMETERS\n"
        + "      InParam: real;\n"
        + "      OutParam: real;\n"
        + moduletype_body
        + "   ENDDEF (*Leaf*);\n"
        + (f"SUBMODULES\n{submodules}" if submodules else "")
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + root_objects
        + "ENDDEF (*BasePicture*);\n"
    )


def _program(name: str, source: str) -> SattLineProgram:
    return SattLineProgram(name=name, code=parse_source_text(source))


def _project(program: SattLineProgram) -> SattLineProject:
    return SattLineProject.from_programs({program.name: program})


def _index(program: SattLineProgram) -> ProjectIndex:
    return _project(program).index


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _dict(value: object) -> JsonObject:
    return require_json_object(value)


def test_source_and_companion_shape_evidence_are_explicit() -> None:
    assert SOURCE_CONNECTION_WIRE_SHAPE.status is GraphicsConnectionShapeStatus.PROVEN
    assert COMPANION_CONNECTION_RECORD_SHAPE.status is GraphicsConnectionShapeStatus.UNPROVEN
    assert COMPANION_CONNECTION_RECORD_SHAPE.source == "companion-record"
    assert GRAPHICS_COMPANION_WIRE_RECORD_SHAPE_PROVEN is False
    assert GraphicsConnectionRecordShape.UNPROVEN.value == "unproven"


def test_coord_pair_accepts_pairs_rejects_boxes_and_none() -> None:
    assert _coord_pair(None) is None
    assert _coord_pair((1.0, 2.0)) == (1.0, 2.0)
    assert _coord_pair(((0.0, 0.0), (1.0, 1.0))) is None


def test_parsed_wire_projects_common_fields_and_family_payload() -> None:
    project = _project(_program("Main", GRAPHICS_CONNECTION_SOURCE))
    result = query_facts(project, "graphics-connections")
    assert result.family.value == "graphics-connections"
    assert result.count == 1
    row = result.rows[0]
    assert row.kind == "connections"
    assert (row.owner, row.program, row.source, row.file) == ("MAIN", "Main", "Main", "Main")
    assert row.line is not None and row.column is not None and row.span is not None
    payload = row.to_json()
    assert payload["wire_kind"] == "connection"
    assert payload["connection_source"] == "source-graphics"
    assert payload["shape_status"] == "proven"
    assert payload["companion_record_shape"] == "unproven"
    assert payload["polygon_type"] == ["Polyline", "Connection"]
    assert payload["points"] == [[1.0, 0.5], [2.0, 0.5]]
    assert payload["endpoint_instance_paths"] == [["Main", "First"], ["Main", "Second"]]
    assert payload["endpoint_module_paths"] == [["Main", "TypeDef:Leaf"], ["Main", "TypeDef:Leaf"]]
    assert payload["graphical_only"] is True
    assert payload["textual_mapping_present"] is True
    assert payload["supplied_by"] == "graphics"
    assert row.to_text().startswith("graphics-connections connections")


def test_parsed_wire_resolves_concrete_instance_parameters_and_spans() -> None:
    project = _project(_program("Main", GRAPHICS_CONNECTION_SOURCE))
    row = query_facts(project, "graphics-connections").rows[0]
    fact = query_graphics_connections(project)[0]
    assert fact.owner == "MAIN"
    assert fact.companion_source is None
    assert fact.companion_file is None
    assert fact.span == row.span
    assert fact.shape_status is GraphicsConnectionShapeStatus.PROVEN
    assert fact.shape_outcome.kind is OutcomeKind.RESOLVED
    assert fact.companion_record_shape is GraphicsConnectionRecordShape.UNPROVEN
    assert fact.outcome.kind is OutcomeKind.RESOLVED
    assert len(fact.endpoints) == 2
    start, end = fact.endpoints
    assert (start.role, end.role) == (GraphicsConnectionEndpointRole.START, GraphicsConnectionEndpointRole.END)
    assert (start.point, end.point) == ((1.0, 0.5), (2.0, 0.5))
    assert start.node_name == "OutParam" and start.node_span is not None
    assert start.module_path == ("Main", "TypeDef:Leaf")
    assert start.instance_path == ("Main", "First")
    assert start.target_kind is GraphicsConnectionTargetKind.PARAMETER
    assert start.target_name == "OutParam" and start.definition_key is not None
    assert start.datatype == "real"
    assert start.textual_mapping_present is False
    assert start.binding_supply is GraphicsConnectionSupply.GRAPHICAL_ONLY
    assert start.textual_binding_outcome is None
    assert start.outcome.kind is OutcomeKind.RESOLVED
    assert end.node_name == "InParam"
    assert end.instance_path == ("Main", "Second")
    assert end.textual_mapping_present is True
    assert end.binding_supply is GraphicsConnectionSupply.GRAPHICAL_AND_TEXTUAL
    assert end.textual_binding_outcome is not None
    assert end.textual_binding_outcome.kind in {OutcomeKind.INHERITED, OutcomeKind.RESOLVED}


def test_graphically_supplied_binding_is_distinct_from_a_missing_textual_mapping() -> None:
    project = _project(_program("Main", GRAPHICS_CONNECTION_SOURCE))
    bindings = query_facts(project, "parameter-bindings")
    first_bindings = [row for row in bindings if row.fields.get("formal_name") == "OutParam"]
    second_bindings = [row for row in bindings if row.fields.get("formal_name") == "InParam"]
    assert first_bindings == []
    assert {tuple(_list(row.to_json()["instance_path"])) for row in second_bindings} == {("Main", "Second")}

    connection = query_facts(project, "graphics-connections").rows[0].to_json()
    assert connection["graphical_only"] is True
    assert connection["textual_mapping_present"] is True
    endpoints = _list(connection["endpoints"])
    start = _dict(endpoints[0])
    end = _dict(endpoints[1])
    assert start["textual_mapping_present"] is False
    assert start["binding_supply"] == "graphical-only"
    assert start["target_name"] == "OutParam"
    assert end["textual_mapping_present"] is True
    assert end["binding_supply"] == "graphical-and-textual"


def test_wire_inside_unused_moduletype_definition_reports_template_fact() -> None:
    source = _source(
        moduletype_body=(_LEAF_NODES + "      PolygonObject Polyline Connection ( 1.0 , 0.5 ) ( 0.0 , 0.5 )\n"),
        root_objects="   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n",
    )
    facts = build_graphics_connections(_index(_program("Main", source)))
    assert len(facts) == 1
    fact = facts[0]
    assert fact.module_path == ("Main", "TypeDef:Leaf")
    assert fact.instance_path is None
    assert fact.display_path == "Main.TypeDef:Leaf"
    assert fact.outcome.kind is OutcomeKind.RESOLVED
    assert all(endpoint.instance_path is None for endpoint in fact.endpoints)
    assert all(endpoint.outcome.kind is OutcomeKind.RESOLVED for endpoint in fact.endpoints)


def test_resolved_wire_inside_moduletype_definition_expands_to_instances() -> None:
    source = _source(
        moduletype_body=(
            _LEAF_NODES.replace(
                "   GraphObjects :",
                "   GraphObjects :\n      PolygonObject Polyline Connection ( 1.0 , 0.5 ) ( 0.0 , 0.5 )",
            )
        ),
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n",
    )
    facts = build_graphics_connections(_index(_program("Main", source)))
    assert len(facts) == 1
    fact = facts[0]
    assert fact.module_path == ("Main", "TypeDef:Leaf")
    assert fact.instance_path == ("Main", "First")
    assert fact.outcome.kind is OutcomeKind.RESOLVED
    assert [endpoint.target_name for endpoint in fact.endpoints] == ["OutParam", "InParam"]
    assert all(endpoint.binding_supply is GraphicsConnectionSupply.GRAPHICAL_ONLY for endpoint in fact.endpoints)


def test_unknown_endpoint_and_unknown_node_label_are_unresolved() -> None:
    no_node = _source(
        moduletype_body=_LEAF_NODES,
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   PolygonObject Polyline Connection ( 0.0 , 0.0 ) ( 0.25 , 0.25 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", no_node)))[0]
    assert fact.outcome.kind is OutcomeKind.UNRESOLVED
    assert fact.outcome.reason is OutcomeReason.UNKNOWN_TARGET
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNRESOLVED
    assert fact.endpoints[0].target_kind is None

    unknown_label = _source(
        moduletype_body="""\
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )
         "MissingParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
""",
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", unknown_label)))[0]
    endpoint = fact.endpoints[0]
    assert endpoint.node_name == "MissingParam"
    assert endpoint.outcome.kind is OutcomeKind.UNRESOLVED
    assert endpoint.outcome.reason is OutcomeReason.UNKNOWN_TARGET
    assert fact.outcome.kind is OutcomeKind.UNRESOLVED


def test_ambiguous_endpoint_from_two_nodes_and_from_multiple_labels() -> None:
    duplicate_nodes = _source(
        moduletype_body="""\
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      TextObject ( 0.0 , 0.5 ) ( 0.1 , 0.6 )
         "InParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
      TextObject ( 0.0 , 0.5 ) ( 0.1 , 0.6 )
         "OutParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
""",
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", duplicate_nodes)))[0]
    endpoint = fact.endpoints[0]
    assert endpoint.outcome.kind is OutcomeKind.AMBIGUOUS
    assert endpoint.outcome.reason is OutcomeReason.AMBIGUOUS_CANDIDATES
    assert len(endpoint.outcome.candidates) == 2
    assert fact.outcome.kind is OutcomeKind.AMBIGUOUS
    assert [candidate.target for candidate in fact.outcome.candidates] == [
        candidate.target for candidate in endpoint.outcome.candidates
    ]

    duplicate_labels = _source(
        moduletype_body="""\
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )
         "InParam" VarName
         "OutParam" VarName
         ConnectionNode ( 0.0 , 0.5 )
""",
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", duplicate_labels)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.AMBIGUOUS
    assert [candidate.target for candidate in fact.endpoints[0].outcome.candidates] == ["InParam", "OutParam"]


def test_ambiguous_endpoint_from_duplicate_parameter_declaration() -> None:
    source = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "MODULEPARAMETERS\n   Dup: real;\n   Dup: real;\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + '   TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )\n      "Dup" VarName\n      ConnectionNode ( 0.0 , 0.5 )\n'
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    endpoint = fact.endpoints[0]
    assert endpoint.outcome.kind is OutcomeKind.AMBIGUOUS
    assert len(endpoint.outcome.candidates) == 2


def test_variable_endpoint_resolves_without_parameter_binding_supply() -> None:
    source = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "LOCALVARIABLES\n   LocalVar: real;\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + '   TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )\n      "LocalVar" VarName\n      ConnectionNode ( 0.0 , 0.5 )\n'
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    endpoint = fact.endpoints[0]
    assert endpoint.target_kind is GraphicsConnectionTargetKind.VARIABLE
    assert endpoint.target_name == "LocalVar"
    assert endpoint.textual_mapping_present is False
    assert endpoint.binding_supply is None
    assert endpoint.outcome.kind is OutcomeKind.RESOLVED
    assert endpoint.outcome.reason is OutcomeReason.NONE


def test_explicitly_unproven_wire_shape_and_missing_node_label() -> None:
    dynamic_wire = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + '   PolygonObject Polyline Connection ( 0.0 : InVar_ "DX" , 0.5 ) ( 0.25 , 0.25 )\n'
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", dynamic_wire)))[0]
    assert fact.shape_status is GraphicsConnectionShapeStatus.UNPROVEN
    assert fact.shape_outcome.kind is OutcomeKind.UNPROVEN
    assert fact.shape_outcome.reason is OutcomeReason.UNPROVEN_SHAPE
    assert fact.outcome.kind is OutcomeKind.UNPROVEN
    assert fact.outcome.reason is OutcomeReason.UNPROVEN_SHAPE
    assert all(endpoint.outcome.kind is OutcomeKind.UNPROVEN for endpoint in fact.endpoints)

    single_point = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", single_point)))[0]
    assert fact.shape_status is GraphicsConnectionShapeStatus.UNPROVEN
    assert fact.endpoints[0].point == (0.0, 0.5)
    assert fact.endpoints[1].point is None

    missing_label = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + '   TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )\n      "PlainNodeLabel"\n      ConnectionNode ( 0.0 , 0.5 )\n'
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", missing_label)))[0]
    endpoint = fact.endpoints[0]
    assert endpoint.outcome.kind is OutcomeKind.UNPROVEN
    assert endpoint.outcome.reason is OutcomeReason.UNPROVEN_SHAPE
    assert endpoint.node_name is None
    assert fact.outcome.kind is OutcomeKind.UNPROVEN


def test_bare_connection_node_is_unproven_geometry_and_unproven_match() -> None:
    source = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + "   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) ConnectionNode\n"
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN
    assert fact.endpoints[0].outcome.reason is OutcomeReason.UNPROVEN_SHAPE


def test_standalone_connection_node_without_coords_and_label_is_unproven() -> None:
    source = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + "   ConnectionNode ( 0.0 , 0.5 )\n"
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN

    bare = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + "   ConnectionNode\n"
        + "   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", bare)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN


def test_unproven_child_transform_makes_endpoint_unproven() -> None:
    source = _source(
        moduletype_body=_LEAF_NODES,
        submodules=('   First Invocation ( 0.0 : InVar_ "DX" , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n'),
        root_objects="   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN
    assert fact.endpoints[0].outcome.reason is OutcomeReason.UNPROVEN_SHAPE


def test_unresolved_moduletype_instance_and_cycle_are_unproven() -> None:
    missing_type = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "SUBMODULES\n   Broken Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MissingType;\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n   PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    fact = build_graphics_connections(_index(_program("Main", missing_type)))[0]
    assert fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN

    cyclic = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "   Loop = MODULEDEFINITION DateCode_ 1\n"
        + "   SUBMODULES\n      Self Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Loop;\n"
        + "   ModuleDef\n   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + '   GraphObjects :\n      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )\n         "InParam" VarName\n'
        + "         ConnectionNode ( 0.0 , 0.5 )\n"
        + "   ENDDEF (*Loop*);\n"
        + "SUBMODULES\n   Top Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Loop;\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "GraphObjects :\n"
        + "   PolygonObject Polyline Connection ( 0.25 , 0.25 ) ( 0.3 , 0.3 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    facts = build_graphics_connections(_index(_program("Main", cyclic)))
    assert any(fact.endpoints[0].outcome.kind is OutcomeKind.UNPROVEN for fact in facts)


def test_inline_single_module_child_scope_and_its_wire() -> None:
    source = (
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "SUBMODULES\n"
        + "   Inner Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "   LOCALVARIABLES\n      Local: real;\n"
        + "   ModuleDef\n   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   GraphObjects :\n"
        + '      TextObject ( 0.0 , 0.5 ) ( 0.2 , 0.6 )\n         "Local" VarName\n'
        + "         ConnectionNode ( 0.0 , 0.5 )\n"
        + "      PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 0.25 , 0.25 )\n"
        + "   ENDDEF (*Inner*);\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    facts = build_graphics_connections(_index(_program("Main", source)))
    assert len(facts) == 1
    fact = facts[0]
    assert fact.module_path == ("Main", "Inner")
    assert fact.instance_path == ("Main", "Inner")
    assert fact.endpoints[0].target_name == "Local"


def test_module_without_moduledef_is_ignored() -> None:
    source = _source(
        moduletype_body=_LEAF_NODES,
        root_objects="   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n",
    )
    program = _program("Main", source)
    stripped = SattLineProgram(name="Main", code=replace(program.code, moduledef=None))
    assert build_graphics_connections(_index(stripped)) == ()


def test_companion_content_is_never_authoritative_and_root_references_unchanged() -> None:
    companion_text = (
        '" Syntax version 2.23, date: 2026-01-01-00:00:00.000 N "\n'
        " Var 0 12 OprPathIndex  Lit 0 2 -1     2\n"
        " Display text: PolygonObject Polyline Connection ( 0.0 , 0.5 ) ( 1.0 , 0.5 )\n"
        " 99\n"
        " Var 0 15 HiddenAfterLoss\n"
    )
    graphics_inspection = parse_graphics_text(companion_text, mode=GraphicsParseMode.INSPECTION)
    assert graphics_inspection.position_lost is True
    assert graphics_inspection.inspection_bindings
    assert any(binding.raw_text == "HiddenAfterLoss" for binding in graphics_inspection.inspection_bindings)

    boundary = parse_graphics_text('" Syntax version 2.23 "\n 99\n 0\n')
    assert boundary.position_lost is True
    assert boundary.errors

    source = _source(
        moduletype_body=_LEAF_NODES,
        submodules="   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n",
        root_objects="   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n",
    )
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(source),
        graphics=parse_graphics_text('" Syntax version 2.23 "\n Var 0 12 OprPathIndex  Lit 0 2 -1     2\n'),
        source_path=Path("Main.s"),
        format=ProgramFormat(mode=LoadMode.DRAFT, code_ext=".s", graphics_ext=".g"),
    )
    project = _project(program)
    assert query_facts(project, "graphics-connections").rows == ()
    refs = [ref for ref in project.index.references if ref.origin is ReferenceOrigin.GRAPHICS]
    assert [ref.text for ref in refs] == ["OprPathIndex"]
    assert build_graphics_connections(project.index) == ()
    assert query_graphics_connections(project, unit="Main") == ()


def test_loaded_source_with_companion_records_companion_origin_fields(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    (root / "Main.s").write_text(GRAPHICS_CONNECTION_SOURCE, encoding="cp1252")
    (root / "Main.g").write_text('" Syntax version 2.23, date: 2026-01-01-00:00:00.000 N "\n', encoding="cp1252")
    project = SattLineProject.load(roots=[root], mode=LoadMode.DRAFT, targets=["Main"])
    fact = build_graphics_connections(project.index, unit="Main")[0]
    assert fact.companion_file == "Main.g"
    assert fact.companion_source is not None
    assert fact.companion_source.endswith("Main.g")


def test_facts_selectors_and_errors_for_graphics_connections() -> None:
    source = _source(
        moduletype_body=_LEAF_NODES,
        submodules=(
            "   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n"
            "   Second Invocation ( 2.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf (\n      InParam => 1.0);\n"
        ),
        root_objects="   PolygonObject Polyline Connection ( 1.0 , 0.5 ) ( 2.0 , 0.5 )\n",
    )
    project = _project(_program("Main", source))
    all_rows = query_facts(project, "graphics-connections")
    assert all_rows.count == 1
    assert query_facts(project, "graphics-connections", unit="Main").count == 1
    assert query_facts(project, "graphics-connections", module="Main/TypeDef:Leaf").count == 1
    assert query_facts(project, "graphics-connections", module="Main/TypeDef:Leaf", name="InParam").count == 1
    assert query_facts(project, "graphics-connections", instance="Main/First").count == 1
    assert query_facts(project, "graphics-connections", instance="Main/Second", name="InParam").count == 1
    assert query_facts(project, "graphics-connections", unresolved_only=True).rows == ()
    assert query_facts(project, "graphics-connections", name="NoSuchName").rows == ()
    assert query_facts(project, "graphics-connections", module="Main/NoSuchModule").rows == ()
    assert query_facts(project, "graphics-connections", limit=1).count == 1
    with pytest.raises(facts_module.FactQueryError):
        query_facts(project, "graphics-connections", unit="Missing")
    with pytest.raises(facts_module.FactQueryError):
        query_facts(project, "graphics-connections", instance="Main/Missing")
    with pytest.raises(facts_module.FactQueryError):
        query_facts(project, "graphics-connections", formal="InParam")


def test_graphics_connections_wrapper_accepts_project_and_index() -> None:
    program = _program("Main", GRAPHICS_CONNECTION_SOURCE)
    project = _project(program)
    index = project.index
    assert len(query_graphics_connections(project)) == 1
    assert len(query_graphics_connections(index)) == 1
    assert len(build_graphics_connections(index, unit="Main")) == 1
    assert len(build_graphics_connections(index, unit="MAIN")) == 1


def test_companion_identity_branches_for_missing_path_and_other_suffixes() -> None:
    code = parse_source_text(
        _HEADER
        + "\nBasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nENDDEF (*BasePicture*);\n"
    )
    assert connections_module._graphics_companion_identity(SattLineProgram(name="A", code=code)) == (None, None)
    draft = SattLineProgram(name="Draft", code=code, source_path=Path("Draft.s"))
    assert connections_module._graphics_companion_identity(draft) == ("Draft.g", "Draft.g")
    official = SattLineProgram(name="Official", code=code, source_path=Path("Official.x"))
    assert connections_module._graphics_companion_identity(official) == ("Official.y", "Official.y")
    other = SattLineProgram(name="Other", code=code, source_path=Path("Other.txt"))
    assert connections_module._graphics_companion_identity(other) == (None, None)


def test_private_helper_branches() -> None:
    program = _program("Main", GRAPHICS_CONNECTION_SOURCE)
    project = _project(program)
    index = project.index
    builder = connections_module._ConnectionBuilder(index, unit="MAIN", budget=None)
    info = builder.infos["MAIN"]

    unproven = _Affine(0.0, 0.0, 0.0, 0.0, False)
    assert _child_affine(unproven, object()).proven is False
    assert _child_affine(_Affine.identity(), object()).proven is False

    assert connections_module._find_moduletype_ast(info, "MissingType") is None
    assert connections_module._find_moduletype_ast(info, "Leaf") is not None

    root = program.code
    no_def = replace(root, moduledef=None)
    sphere = builder._collect_nodes(
        no_def,
        info,
        info.tree.root.path,
        info.root_concrete_path,
        _Affine.identity(),
        depth=0,
        active_moduletypes=frozenset(),
    )
    assert sphere.has_unproven_geometry is False
    deep = builder._collect_nodes(
        root,
        info,
        info.tree.root.path,
        info.root_concrete_path,
        _Affine.identity(),
        depth=connections_module._MAX_NODE_DEPTH,
        active_moduletypes=frozenset(),
    )
    assert deep.has_unproven_geometry is True

    moduletype = next(iter(root.moduletype_defs or ()))
    assert moduletype.moduledef is not None
    node_object = next(obj for obj in moduletype.moduledef.graph_objects or () if obj.properties.get("connection_node"))
    record, unproven_geometry = builder._node_record(
        node_object,
        info,
        ("Main", "TypeDef:Leaf"),
        ("Main", "First"),
        unproven,
    )
    assert record is not None
    assert record.point is None
    assert unproven_geometry is True
    assert connections_module._node_candidate_text(record, 0) == "Main.First:InParam#0"
    unlabeled = connections_module._NodeRecord(
        point=(0.0, 0.0),
        geometry_proven=True,
        labels=("Only",),
        span=None,
        declaration_owner="MAIN",
        declaration_module_path=("Main",),
        instance_path=("Main", "First"),
    )
    assert "@0,0" in connections_module._node_candidate_text(unlabeled, 1)

    assert connections_module._is_connection_wire(GraphObject("Other", {})) is False
    assert connections_module._is_connection_wire(GraphObject("PolygonObject", {})) is False
    assert (
        connections_module._is_connection_wire(
            GraphObject("PolygonObject", {"polygon_type": ["Polyline", "Connection"]})
        )
        is True
    )

    submodule = next(iter(root.submodules or ()))
    assert isinstance(submodule, ModuleTypeInstance)
    missing_info_builder = connections_module._ConnectionBuilder(index, unit="MAIN", budget=None)
    missing_info_builder.infos = {}
    assert (
        missing_info_builder._collect_nodes_for_instance(
            submodule,
            root,
            info,
            info.tree.root.path,
            ("Main", "First"),
            _Affine.identity(),
            depth=0,
            active_moduletypes=frozenset(),
        ).has_unproven_geometry
        is True
    )


def test_private_definition_and_moduletype_miss_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    program = _program("Main", GRAPHICS_CONNECTION_SOURCE)
    project = _project(program)
    index = project.index
    builder = connections_module._ConnectionBuilder(index, unit="MAIN", budget=None)
    info = builder.infos["MAIN"]
    submodule = next(iter(program.code.submodules or ()))
    assert isinstance(submodule, ModuleTypeInstance)

    def missing_definition(_key: str) -> ResolvedDefinition | None:
        return None

    monkeypatch.setattr(index, "definition", missing_definition)
    assert (
        builder._collect_nodes_for_instance(
            submodule,
            program.code,
            info,
            info.tree.root.path,
            ("Main", "First"),
            _Affine.identity(),
            depth=0,
            active_moduletypes=frozenset(),
        ).has_unproven_geometry
        is True
    )
    monkeypatch.undo()

    def missing_moduletype(_info: object, _name: str) -> ModuleTypeDef | None:
        return None

    monkeypatch.setattr(connections_module, "_find_moduletype_ast", missing_moduletype)
    assert (
        builder._collect_nodes_for_instance(
            submodule,
            program.code,
            info,
            info.tree.root.path,
            ("Main", "First"),
            _Affine.identity(),
            depth=0,
            active_moduletypes=frozenset(),
        ).has_unproven_geometry
        is True
    )


def test_textual_binding_loop_mismatch_on_instance_with_other_formal() -> None:
    source = _source(
        moduletype_body=_LEAF_NODES,
        submodules=(
            "   First Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf;\n"
            "   Second Invocation ( 2.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Leaf (\n      InParam => 1.0);\n"
        ),
        root_objects="   PolygonObject Polyline Connection ( 1.0 , 0.5 ) ( 3.0 , 0.5 )\n",
    )
    fact = build_graphics_connections(_index(_program("Main", source)))[0]
    end = fact.endpoints[1]
    assert end.instance_path == ("Main", "Second")
    assert end.target_name == "OutParam"
    assert end.textual_mapping_present is False
    assert end.binding_supply is GraphicsConnectionSupply.GRAPHICAL_ONLY
