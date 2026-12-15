"""Extra regression coverage for Wave 3 review fixes."""

from __future__ import annotations

from sattline_parser.models.ast_model import MappingSource, ParameterMapping, Variable
from sattline_parser.models.expressions import VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.mapping_storage import (
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    MappingStorage,
    build_mapping_storage,
    resolve_source_binding,
)
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.transfers import check_parameter_transfers
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import format_datatype


def _var(name: str, datatype: str) -> Variable:
    return Variable(name=name, datatype=datatype)


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source),
    )


def test_raw_target_mapping_field_prefix_mismatch_is_skipped() -> None:
    record = _var("Rec", "Rec")
    raw_mapping = _mapping("Rec.A", "Actual")
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("Rec"): record, fold_identifier("Actual"): _var("Actual", "integer")},
        mappings=(raw_mapping,),
    )
    storage = build_mapping_storage([_mapping("Target", "Rec.B")], [_var("Target", "integer")])[0]
    binding = resolve_source_binding(storage, scope, None, TypeGraph.from_datatypes([]))
    assert binding.status is BindingStatus.UNRESOLVED
    assert binding.reason is not None


def test_alias_literal_with_unmodelled_target_type_keeps_actual_type() -> None:
    formal = _var("Rec", "UnknownRecord")
    literal_storage = MappingStorage(
        target=formal,
        target_name="Rec.A",
        occurrence_index=0,
        source_kind=MappingSourceKind.LITERAL,
        source_segments=(),
        source_literal=7,
        declaring_module="Root",
        caller_module="Root",
        field_offset=FieldPath((fold_identifier("A"),)),
        selected=True,
        is_duration=False,
        formals_known=True,
    )
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("Rec"): formal},
        mappings=(literal_storage,),
    )
    storage = build_mapping_storage([_mapping("Target", "Rec.A")], [_var("Target", "integer")])[0]
    binding = resolve_source_binding(storage, scope, None, None)
    assert binding.status is BindingStatus.RESOLVED
    assert format_datatype(binding.effective_datatype) == "integer"


def test_checks_resolve_bindings_when_called_directly() -> None:
    formal = _var("Target", "integer")
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("Actual"): _var("Actual", "integer")},
    )
    graph = TypeGraph.from_datatypes([])
    mapping_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Target", "Actual")],
        {fold_identifier("Target"): formal},
        scope,
        graph,
        mapping_errors,
        records={},
    )
    assert mapping_errors == []
    transfer_errors: list[Diagnostic] = []
    check_parameter_transfers(
        [_mapping("Target", "Actual")],
        [formal],
        "Submodule Child",
        scope,
        {},
        graph,
        transfer_errors,
    )
    assert transfer_errors == []
