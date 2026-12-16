"""Parameter mapping rules for submodule declarations and module-type instances.

A mapping connects an actual source (a variable, a literal, or a global) to a
formal module parameter. This module stores every occurrence once, resolves one
effective binding per live entry, and checks the target side (unknown targets
and hand-built field paths), the source side (undefined sources and state
suffixes), const aliases, and literal datatypes. The same checks run for a
module-type instance, a plain submodule declaration, and a frame module.

An absent mapping target is silent: SattLine keeps a mapping after its formal
parameter is deleted from the definition, so the clause is inert and its source
is not checked either. A repeated target keeps its first entry; later entries
are inert and neither their source nor their datatype is checked. A live
mapping source must resolve in the invoking scope, and a variable source may
follow selected aliases to its final storage with accumulated field offsets.
"""

from __future__ import annotations

from collections.abc import Mapping

from sattline_parser.models.ast_model import (
    DataType,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.names import fold_identifier
from sattline_parser.validation.code import check_old_new
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    EffectiveBinding,
    MappingSourceKind,
    MappingStorage,
    resolve_mapping_bindings,
)
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import (
    extract_time_literal,
    format_datatype,
    has_time_literal_marker,
    infer_literal_datatype,
    is_valid_duration_literal,
    is_valid_time_literal,
    resolve_variable_field_datatype,
    unresolved_reference_is_a_defect,
)


def check_parameter_mappings(
    mappings: list[ParameterMapping],
    expected_parameters: dict[str, Variable] | None,
    scope: Scope,
    type_graph: TypeGraph,
    errors: list[Diagnostic],
    *,
    records: Mapping[str, DataType] | None = None,
) -> None:
    """Check targets, hand-built field paths, const aliases, and value datatypes.

    A mapping whose target the known formal list does not declare is a deleted
    formal, not a typo. SattLine keeps the mapping after the parameter is
    removed, so the whole clause is inert and its source is not checked either.
    ``expected_parameters=None`` means the formals come from a definition that
    is not loaded, so the target stays unproven while a source is still checked.
    """
    formals = None if expected_parameters is None else list(expected_parameters.values())
    resolved = resolve_mapping_bindings(
        mappings,
        formals,
        scope,
        records,
        type_graph,
        declaring_module=scope.owner,
        caller_module=scope.owner,
    )
    check_resolved_parameter_mappings(mappings, expected_parameters, scope, type_graph, errors, resolved)


def check_resolved_parameter_mappings(
    mappings: list[ParameterMapping],
    expected_parameters: dict[str, Variable] | None,
    scope: Scope,
    type_graph: TypeGraph,
    errors: list[Diagnostic],
    resolved: tuple[tuple[MappingStorage, EffectiveBinding], ...],
) -> None:
    """Run the mapping checks over bindings already resolved once."""
    seen_targets: set[str] = set()
    for storage, binding in resolved:
        mapping = mappings[storage.occurrence_index]
        target_key = fold_identifier(mapping.target.name)
        if target_key in seen_targets:
            errors.append(
                Diagnostic(
                    code=DiagnosticCode.PARAMETER_MAPPING_DUPLICATE_TARGET,
                    message=f"Parameter mapping target {mapping.target.name!r} is mapped more than once",
                    span=mapping.span,
                )
            )
        else:
            seen_targets.add(target_key)
        if not storage.selected:
            continue
        if storage.formals_known and storage.target is None:
            continue
        _check_source(storage, mapping, binding, scope, type_graph, errors)
        if expected_parameters is None or storage.target is None:
            continue
        _check_const_binding(mapping, binding, errors)
        target_datatype = _check_target_field(storage, mapping, type_graph, errors)
        if target_datatype is None:
            continue
        if mapping.source_literal is not None:
            _check_literal_target(mapping, binding, target_datatype, errors)


_GLOBAL_SOURCE_DEFECT_REASONS = frozenset(
    {
        BindingReason.GLOBAL_TOP,
        BindingReason.SOURCE_MISSING,
        BindingReason.SOURCE_UNRESOLVED,
        BindingReason.FIELD_UNKNOWN,
        BindingReason.FIELD_UNRESOLVED,
    }
)


def _check_source(
    storage: MappingStorage,
    mapping: ParameterMapping,
    binding: EffectiveBinding,
    scope: Scope,
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> None:
    if mapping.source is None:
        return
    if storage.source_kind is MappingSourceKind.GLOBAL:
        if binding.status is BindingStatus.UNRESOLVED and binding.reason in _GLOBAL_SOURCE_DEFECT_REASONS:
            errors.append(
                Diagnostic(
                    code=DiagnosticCode.UNDEFINED_VARIABLE,
                    message=f"Parameter mapping source {mapping.source.name!r} is not a defined variable",
                    span=mapping.span,
                )
            )
        check_old_new(mapping.source, binding.source_state, errors)
        return
    if storage.source_kind is not MappingSourceKind.VARIABLE:
        return
    if (
        binding.status is BindingStatus.UNRESOLVED
        and binding.reason is not BindingReason.ALIAS_CYCLE
        and unresolved_reference_is_a_defect(mapping.source, scope, type_graph)
    ):
        errors.append(
            Diagnostic(
                code=DiagnosticCode.UNDEFINED_VARIABLE,
                message=f"Parameter mapping source {mapping.source.name!r} is not a defined variable",
                span=mapping.span,
            )
        )
    check_old_new(mapping.source, binding.source_state, errors)


def _check_target_field(
    storage: MappingStorage,
    mapping: ParameterMapping,
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> ScalarDatatype | str | None:
    target_variable = storage.target
    if target_variable is None:
        return None
    if not storage.field_offset:
        return target_variable.datatype
    target_datatype = resolve_variable_field_datatype(
        target_variable,
        storage.field_offset.folded_segments,
        type_graph,
    )
    if target_datatype is not None:
        return target_datatype
    target_name = mapping.target.name
    if isinstance(target_variable.datatype, ScalarDatatype):
        errors.append(
            Diagnostic(
                code=DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN,
                message=(
                    f"Parameter mapping target {target_name!r} uses field access on "
                    f"non-record parameter {target_variable.name!r}"
                ),
                span=mapping.span,
            )
        )
    elif type_graph.has_known_fields(str(target_variable.datatype)):
        errors.append(
            Diagnostic(
                code=DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN,
                message=(
                    f"Parameter mapping target {target_name!r} is not a field in the resolved "
                    f"definition of parameter {target_variable.name!r}"
                ),
                span=mapping.span,
            )
        )
    return None


def _check_literal_target(
    mapping: ParameterMapping,
    binding: EffectiveBinding,
    target_datatype: ScalarDatatype | str,
    errors: list[Diagnostic],
) -> None:
    if binding.status is not BindingStatus.TYPE_MISMATCH:
        return
    literal = mapping.source_literal
    if literal is None:
        return
    if binding.reason is BindingReason.LITERAL_INVALID:
        if mapping.is_duration and isinstance(literal, str) and not is_valid_duration_literal(literal):
            message = f"Maps invalid duration literal {literal!r} to parameter target {mapping.target.name!r}"
        elif has_time_literal_marker(literal) and not is_valid_time_literal(extract_time_literal(literal)):
            message = (
                f"Maps invalid time literal {extract_time_literal(literal)!r} "
                f"to parameter target {mapping.target.name!r}"
            )
        else:
            message = _literal_mismatch_message(mapping, binding, target_datatype)
        errors.append(
            Diagnostic(
                code=DiagnosticCode.PARAMETER_MAPPING_TYPE_MISMATCH,
                message=message,
                span=mapping.span,
            )
        )
        return
    errors.append(
        Diagnostic(
            code=DiagnosticCode.PARAMETER_MAPPING_TYPE_MISMATCH,
            message=_literal_mismatch_message(mapping, binding, target_datatype),
            span=mapping.span,
        )
    )


def _literal_mismatch_message(
    mapping: ParameterMapping,
    binding: EffectiveBinding,
    target_datatype: ScalarDatatype | str,
) -> str:
    literal = mapping.source_literal
    actual = binding.resolved_source_datatype
    if actual is None and literal is not None:
        actual = infer_literal_datatype(literal, is_duration=mapping.is_duration)
    return (
        f"Maps {repr(literal) if literal is not None else 'value'} with datatype "
        f"{format_datatype(actual)!r} to parameter target {mapping.target.name!r} "
        f"with datatype {format_datatype(target_datatype)!r}"
    )


def _check_const_binding(
    mapping: ParameterMapping,
    binding: EffectiveBinding,
    errors: list[Diagnostic],
) -> None:
    if not binding.source_const or binding.source_storage is None:
        return
    source_name = binding.source_name or (mapping.source.name if mapping.source is not None else "value")
    errors.append(
        Diagnostic(
            code=DiagnosticCode.WRITE_TO_CONST_VARIABLE,
            message=(f"Cannot write through parameter mapping {mapping.target.name!r} to Const variable {source_name}"),
            span=mapping.span,
        )
    )


__all__ = ["check_parameter_mappings", "check_resolved_parameter_mappings"]
