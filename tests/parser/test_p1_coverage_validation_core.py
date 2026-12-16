"""Focused coverage tests for parameter mappings and the type graph."""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    DataType,
    MappingSource,
    ParameterMapping,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import OwnerKey, TypeGraph


def test_parameter_mapping_with_a_literal_source_returns_without_variable_checks() -> None:
    target = Variable(name="Target", datatype="integer")
    mapping = ParameterMapping(
        target=VarRef("Target"),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source=VarRef("Ignored"),
        source_literal=5,
    )
    errors: list[Diagnostic] = []
    scope = Scope(parent=None, declarations={})
    graph = TypeGraph.from_datatypes([])

    check_parameter_mappings(
        [mapping],
        {fold_identifier("Target"): target},
        scope,
        graph,
        errors,
    )

    assert errors == []


def test_type_graph_owner_key_for_unit_checks_local_and_owner_records() -> None:
    record = DataType(name="Rec", description=None, datecode=None)

    def owner(_datatype: DataType, local: bool) -> OwnerKey:
        if local:
            return ("unit", "main", None)
        return ("unit", "dep", None)

    local_graph = TypeGraph.from_datatypes([record], owner_of=owner)
    assert local_graph.owner_key_for_unit("main") == ("unit", "main", None)

    fallback_graph = TypeGraph.from_datatypes([], fallback=[record], owner_of=owner)
    assert fallback_graph.owner_key_for_unit("dep") == ("unit", "dep", None)
    assert fallback_graph.owner_key_for_unit("missing") is None
