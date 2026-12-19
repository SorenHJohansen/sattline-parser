"""Parameter-transfer type validation for submodules and module types.

A submodule declaration or module-type instance is rejected when its parameter
transfer supplies a variable that is not compatible with the declared parameter
datatype, for example mapping an integer counter into a boolean parameter yields
``Submodule Child, parameter EnableFlag: Variable CounterValue is an invalid
type``. The mapping is stored once and resolved once through the effective
binding table in :mod:`sattline_parser.validation.mapping_storage`, so typed
variables use equal resolved types in both directions and aliases resolve to
their final source storage.
"""

from __future__ import annotations

from collections.abc import Mapping

from sattline_parser.models.ast_model import (
    DataType,
    ParameterMapping,
    Variable,
)
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.mapping_storage import (
    BindingStatus,
    EffectiveBinding,
    MappingSourceKind,
    MappingStorage,
    resolve_mapping_bindings,
)
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import (
    format_datatype,
    resolve_variable_field_datatype,
)


def check_parameter_transfers(
    mappings: list[ParameterMapping],
    parameters: list[Variable],
    subject: str,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> None:
    """Flag parameter transfers whose variable type mismatches the declared type.

    ``parameters`` are the formals the mappings target, ``subject`` names the
    declaration in the sentence (``Submodule Child`` or ``Module type T``), and
    ``scope`` is the scope the mapping sources resolve in. A mapping target is
    one formal identifier; a hand-built dotted target still resolves through
    the type graph.
    """
    resolved = resolve_mapping_bindings(
        mappings,
        parameters,
        scope,
        records,
        type_graph,
        declaring_module=subject,
        caller_module=scope.owner,
    )
    check_resolved_parameter_transfers(mappings, parameters, subject, records, type_graph, errors, resolved)


def check_resolved_parameter_transfers(
    mappings: list[ParameterMapping],
    parameters: list[Variable],
    subject: str,
    records: Mapping[str, DataType],
    type_graph: TypeGraph,
    errors: list[Diagnostic],
    resolved: tuple[tuple[MappingStorage, EffectiveBinding], ...],
) -> None:
    """Run transfer checks over bindings already resolved once."""
    del parameters, records
    for storage, binding in resolved:
        if not storage.selected or storage.target is None:
            continue
        if storage.source_kind not in {MappingSourceKind.VARIABLE, MappingSourceKind.GLOBAL}:
            continue
        formal = storage.target
        if storage.field_offset:
            target_datatype = resolve_variable_field_datatype(
                formal,
                storage.field_offset.folded_segments,
                type_graph,
            )
        else:
            target_datatype = formal.datatype
        if target_datatype is None:
            # An unresolved field is the mapping-target rule's finding.
            continue
        if binding.status is not BindingStatus.TYPE_MISMATCH:
            continue
        source_type = binding.resolved_source_datatype or binding.source_datatype
        fallback_name = storage.source_root.spelling if storage.source_root is not None else "value"
        source_name = binding.source_name or fallback_name
        errors.append(
            Diagnostic(
                code=DiagnosticCode.PARAM_TRANSFER_TYPE_MISMATCH,
                message=(
                    f"{subject}, parameter {formal.name}: "
                    f"Variable {source_name} is an invalid type "
                    f"({format_datatype(source_type)} for {format_datatype(target_datatype)})"
                ),
                span=mappings[storage.occurrence_index].span,
            )
        )


__all__ = ["check_parameter_transfers", "check_resolved_parameter_transfers"]
