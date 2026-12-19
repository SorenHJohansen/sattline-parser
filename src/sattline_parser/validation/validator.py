"""Strict single-source validation of a parsed SattLine BasePicture.

Walks the transformed AST and reports intra-file, well-formedness diagnostics
that a SattLine compiler would reject at its "validation" stage. Project-graph
concerns (contract mismatches, graphics correlation, datecode conflicts) are
deliberately out of scope and are added by the project loader.

Use :func:`validate_basepicture` directly, or the ``parse_and_validate`` entry
point in :mod:`sattline_parser.api`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeGuard

from sattline_parser.errors import SourceTooDeepError
from sattline_parser.models._reflection import dataclass_field_values, is_dataclass_instance, is_immutable_leaf
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FloatLiteral,
    FrameModule,
    IntLiteral,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.walk import walk
from sattline_parser.names import fold_identifier
from sattline_parser.validation.annotations import check_annotation_tails
from sattline_parser.validation.code import (
    ValidationContext,
    check_generated_sequence_field,
    walk_module_code,
)
from sattline_parser.validation.context import ValidationLoadContext
from sattline_parser.validation.declarations import (
    check_duplicate_declarations,
    check_duplicate_moduletypes,
    check_formal_parameters,
    check_identifiers,
    check_moduletype_identifiers,
    check_record_fields,
    check_sibling_submodules,
    check_variable_declarations,
)
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.mapping_storage import MappingStorage, resolve_mapping_bindings
from sattline_parser.validation.parameter_mappings import check_resolved_parameter_mappings
from sattline_parser.validation.rules import filter_diagnostics
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.transfers import check_resolved_parameter_transfers
from sattline_parser.validation.type_graph import OwnerKey, RecordResolver, TypeGraph

Submodule = SingleModule | FrameModule | ModuleTypeInstance


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_list_or_tuple(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


#: Deepest AST node nesting :func:`validate_basepicture` accepts.
#:
#: The expression and statement rules of this pass are recursive, and a
#: hand-built tree can be deeper than the Python call stack allows. Parsed input
#: is already capped by ``source_io.MAX_SOURCE_DEPTH`` (256), so the same bound
#: is used here: anything the parser accepts validates, and a manual tree past
#: the bound is rejected with the documented nesting error instead of raising a
#: bare ``RecursionError``. ``tests/parser/test_validation_depth.py`` pins the
#: equality with the parser bound.
MAX_VALIDATED_DEPTH = 256


@dataclass(frozen=True)
class _ValidationContext:
    records: Mapping[str, DataType]
    moduletypes: Mapping[str, ModuleTypeDef]
    type_graph: TypeGraph
    allow_unresolved_external_datatypes: bool
    scopes: ScopeBuilder
    ambiguous_local_moduletypes: frozenset[str]
    declared_datatypes: frozenset[str]


def _code_context(scope: Scope, context: _ValidationContext, errors: list[Diagnostic]) -> ValidationContext:
    return ValidationContext(
        scope=scope,
        records=context.records,
        type_graph=context.type_graph,
        errors=errors,
        sequence_declarations=scope.sequence_declarations,
    )


def _check_annotation_tails(
    container: ModuleHeader | ModuleDef,
    scope: Scope,
    context: _ValidationContext,
    errors: list[Diagnostic],
) -> None:
    """Check annotation tails for a header or module definition in ``scope``."""
    check_annotation_tails(
        container,
        scope,
        context.records,
        context.type_graph,
        errors,
    )


def _check_mapping_source_sfc(
    mappings: list[ParameterMapping],
    resolved: tuple[tuple[MappingStorage, object], ...],
    scope: Scope,
    context: _ValidationContext,
    errors: list[Diagnostic],
) -> None:
    """Report capability-gated generated SFC fields in live mapping sources."""
    sfc_context = _code_context(scope, context, errors)
    for storage, _binding in resolved:
        if not storage.selected:
            continue
        mapping = mappings[storage.occurrence_index]
        source = mapping.source
        if isinstance(source, VarRef):
            check_generated_sequence_field(source, sfc_context)


def _scope_storages(scope: Scope) -> tuple[MappingStorage, ...]:
    return tuple(item for item in scope.mappings if isinstance(item, MappingStorage))


def _check_parameter_contract(
    mappings: list[ParameterMapping],
    parameters: list[Variable],
    subject: str,
    scope: Scope,
    context: _ValidationContext,
    errors: list[Diagnostic],
    *,
    storages: tuple[MappingStorage, ...] = (),
) -> None:
    """Run the transfer and mapping rules for one declaration's formals.

    ``scope`` is the scope the mapping sources resolve in: the invoking scope for
    a submodule, the file scope for a module-type definition.
    """
    if not mappings and not storages:
        return
    expected = {fold_identifier(parameter.name): parameter for parameter in parameters}
    resolved = resolve_mapping_bindings(
        mappings,
        parameters,
        scope,
        context.records,
        context.type_graph,
        declaring_module=subject,
        caller_module=scope.owner,
        storages=storages or None,
    )
    _check_mapping_source_sfc(mappings, resolved, scope, context, errors)
    check_resolved_parameter_transfers(
        mappings, parameters, subject, context.records, context.type_graph, errors, resolved
    )
    check_resolved_parameter_mappings(mappings, expected, scope, context.type_graph, errors, resolved)


_PLAIN_SCALAR_TYPES: frozenset[type] = frozenset({bool, int, float, str, bytes, type(None)})


def _numeric_literal_diagnostic(value: IntLiteral | FloatLiteral) -> Diagnostic | None:
    """The range diagnostic for a clamped literal, or ``None`` when in range."""
    if not value.clamped:
        return None
    # ``value`` holds the clamped number, so the sentence quotes the text the
    # source wrote instead. A hand-built literal may carry no written text;
    # then the stored value is the only spelling there is.
    written = value.written if value.written is not None else str(value)
    return Diagnostic(
        code=DiagnosticCode.NUMERIC_LITERAL_OUT_OF_RANGE,
        message=(
            f"The numeric literal {written} is outside the supported 32-bit integer or real range and was clamped"
        ),
        span=value.span,
    )


def _scan_numeric_literals(root: object) -> list[Diagnostic]:
    """Report literals the transformer had to clamp to the language range."""
    diagnostics: list[Diagnostic] = []
    stack: list[object] = [root]
    seen: set[int] = set()
    while stack:
        value = stack.pop()
        if isinstance(value, (IntLiteral, FloatLiteral)):
            identity = id(value)
            if identity in seen:
                continue
            seen.add(identity)
            diagnostic = _numeric_literal_diagnostic(value)
            if diagnostic is not None:
                diagnostics.append(diagnostic)
            continue
        if type(value) in _PLAIN_SCALAR_TYPES or is_immutable_leaf(value):
            continue
        if _is_object_mapping(value):
            stack.extend(value.values())
        elif _is_list_or_tuple(value):
            stack.extend(value)
        elif is_dataclass_instance(value):
            identity = id(value)
            if identity in seen:
                continue
            seen.add(identity)
            for child in dataclass_field_values(value):
                if child is not None and type(child) not in _PLAIN_SCALAR_TYPES and not is_immutable_leaf(child):
                    stack.append(child)
    return diagnostics


def _is_tree_node(value: object, node_types: dict[type, bool]) -> bool:
    """Whether the public walker treats *value*'s type as an AST node."""
    value_type = type(value)
    cached = node_types.get(value_type)
    if cached is not None:
        return cached
    is_node = next(walk(value), None) is not None
    node_types[value_type] = is_node
    return is_node


def _record_depth(depth_seen: dict[int, int], key: int, depth: int) -> bool:
    """Record *depth* for *key* and report whether it is deeper than before."""
    previous = depth_seen.get(key)
    deeper = previous is None or depth > previous
    if deeper:
        depth_seen[key] = depth
    return deeper


def _scan_depth_and_numeric_literals(root: object) -> list[Diagnostic]:
    """One traversal for both the depth bound and clamped numeric literals.

    Numeric diagnostics are emitted in the same order as the numeric-only scan
    while node depth is tracked for the walker's node types. A shared node is
    revisited only to propagate a deeper ancestor path, never to repeat a
    diagnostic.
    """
    diagnostics: list[Diagnostic] = []
    stack: list[tuple[object, int, bool]] = [(root, 0, True)]
    numeric_seen: set[int] = set()
    depth_seen: dict[int, int] = {}
    node_types: dict[type, bool] = {}
    max_depth = 0
    while stack:
        value, parent_depth, numeric = stack.pop()
        if isinstance(value, (IntLiteral, FloatLiteral)):
            if not numeric:
                continue
            identity = id(value)
            if identity in numeric_seen:
                continue
            numeric_seen.add(identity)
            diagnostic = _numeric_literal_diagnostic(value)
            if diagnostic is not None:
                diagnostics.append(diagnostic)
            continue
        if type(value) in _PLAIN_SCALAR_TYPES or is_immutable_leaf(value):
            continue
        if _is_object_mapping(value) or _is_list_or_tuple(value):
            deeper = _record_depth(depth_seen, id(value), parent_depth)
            if numeric or deeper:
                items = value.values() if _is_object_mapping(value) else value
                for item in items:
                    stack.append((item, parent_depth, numeric))
            continue
        if is_dataclass_instance(value):
            is_node = _is_tree_node(value, node_types)
            node_depth = parent_depth + 1 if is_node else parent_depth
            if is_node and node_depth > max_depth:
                max_depth = node_depth
            key = id(value)
            deeper = _record_depth(depth_seen, key, node_depth)
            first_numeric = numeric and key not in numeric_seen
            if first_numeric:
                numeric_seen.add(key)
            if not first_numeric and not deeper:
                continue
            for child in dataclass_field_values(value):
                if child is not None and type(child) not in _PLAIN_SCALAR_TYPES and not is_immutable_leaf(child):
                    stack.append((child, node_depth, first_numeric))
    if max_depth > MAX_VALIDATED_DEPTH:
        raise SourceTooDeepError(MAX_VALIDATED_DEPTH)
    return diagnostics


def _scan_validation_tree(root: object, *, check_depth: bool) -> list[Diagnostic]:
    """Scan numeric literals, combining the depth walk when it is requested."""
    if check_depth:
        return _scan_depth_and_numeric_literals(root)
    return _scan_numeric_literals(root)


def _reject_over_deep_tree(bp: BasePicture) -> None:
    """Refuse a tree the recursive expression rules cannot visit.

    ``walk`` is iterative and exposes the ancestor chain length, so the check
    itself cannot exhaust the call stack and costs one linear pass.
    """
    depth = max((len(event.parents) + 1 for event in walk(bp)), default=0)
    if depth > MAX_VALIDATED_DEPTH:
        raise SourceTooDeepError(MAX_VALIDATED_DEPTH)


def _validation_context(
    bp: BasePicture,
    external_datatypes: Sequence[DataType],
    external_moduletype_defs: Sequence[ModuleTypeDef],
    allow_unresolved_external_datatypes: bool,
    *,
    owner_of: Callable[[DataType, bool], OwnerKey] | None = None,
    record_resolver: RecordResolver | None = None,
    load_context: ValidationLoadContext,
    unit_key: str | None,
    partial_unit_keys: Collection[str] = (),
) -> _ValidationContext:
    # A transcription cannot state a State, Const, or OpSave modifier, so a
    # declared record of the same name replaces it. The local file wins over a
    # dependency definition, and both win over the builtin fallback. A local
    # duplicate is malformed and removed from binding rather than falling back
    # to a same-named dependency definition.
    unit_context = load_context.context_for(
        bp,
        unit_key=unit_key,
        external_datatypes=external_datatypes,
        external_moduletype_defs=external_moduletype_defs,
        owner_of=owner_of,
        record_resolver=record_resolver,
        partial_unit_keys=partial_unit_keys,
    )
    return _ValidationContext(
        records=unit_context.records,
        moduletypes=unit_context.moduletypes,
        type_graph=unit_context.type_graph,
        allow_unresolved_external_datatypes=allow_unresolved_external_datatypes,
        scopes=unit_context.scopes,
        ambiguous_local_moduletypes=unit_context.ambiguous_local_moduletypes,
        declared_datatypes=unit_context.declared_datatypes,
    )


def validate_basepicture(
    bp: BasePicture,
    *,
    external_datatypes: Sequence[DataType] = (),
    external_moduletype_defs: Sequence[ModuleTypeDef] = (),
    allow_unresolved_external_datatypes: bool = False,
    check_depth: bool = True,
    rules: Collection[str] | None = None,
    owner_of: Callable[[DataType, bool], OwnerKey] | None = None,
    record_resolver: RecordResolver | None = None,
    validation_context: ValidationLoadContext | None = None,
    unit_key: str | None = None,
    partial_unit_keys: Collection[str] = (),
) -> tuple[Diagnostic, ...]:
    """Validate a transformed BasePicture; returns all findings (empty when valid).

    ``external_datatypes`` and ``external_moduletype_defs`` are the definitions
    visible from already-loaded dependencies. The project loader passes them and
    leaves ``allow_unresolved_external_datatypes`` off. The flag exists for the
    standalone single-file path, where an unknown name may genuinely be external;
    it suppresses only the unknown-name findings, not typo suggestions or local
    rules.

    A declared record wins over a builtin transcription of the same name, and a
    file definition wins over a same-named dependency definition.

    Raises :class:`~sattline_parser.errors.SourceTooDeepError` when the node
    nesting is deeper than :data:`MAX_VALIDATED_DEPTH`. Parsed input never
    reaches that bound, because the parser rejects it first; a hand-built tree
    does, and the recursive expression rules cannot visit it safely. A caller
    that already ran the parser's own depth check, such as the project loader,
    can pass ``check_depth=False`` to skip the second full traversal. The depth
    walk and numeric range scan share one traversal, so no separate numeric pass
    remains.

    ``rules`` optionally selects active rules by id or enum name; ``None``
    keeps every finding. Unknown or inactive names raise
    :class:`~sattline_parser.validation.rules.UnknownRuleError`.

    ``owner_of`` and ``record_resolver`` let a project caller keep record field
    datatypes owner-aware: a field's record type resolves in its defining
    unit's visibility instead of only in the referencing unit's visible table.
    The project loader also passes its per-load ``validation_context`` and
    ``unit_key`` so validation inputs are shared across units in one load;
    standalone validation builds a fresh context for this call.
    """
    load_context = ValidationLoadContext() if validation_context is None else validation_context
    local_datatypes, local_moduletypes = load_context.declarations_for(bp)
    numeric_diagnostics = _scan_validation_tree(bp, check_depth=check_depth)
    errors: list[Diagnostic] = []
    context = _validation_context(
        bp,
        external_datatypes,
        external_moduletype_defs,
        allow_unresolved_external_datatypes,
        owner_of=owner_of,
        record_resolver=record_resolver,
        load_context=load_context,
        unit_key=unit_key,
        partial_unit_keys=partial_unit_keys,
    )

    check_identifiers(bp, errors)
    check_duplicate_declarations(bp, errors)
    check_formal_parameters(bp.moduleparameters, errors)
    errors.extend(numeric_diagnostics)
    base_scope = context.scopes.build()
    check_variable_declarations(
        [*bp.moduleparameters, *bp.localvariables],
        context.records,
        errors,
        allow_unresolved_external_datatypes=allow_unresolved_external_datatypes,
        declared_datatypes=tuple(context.declared_datatypes),
    )
    check_record_fields(
        context.records,
        errors,
        owned_records=list(local_datatypes),
        allow_unresolved_external_datatypes=allow_unresolved_external_datatypes,
        declared_datatypes=tuple(context.declared_datatypes),
    )
    check_sibling_submodules(bp.submodules, errors)
    _check_annotation_tails(bp.header, base_scope, context, errors)
    if bp.moduledef is not None:
        _check_annotation_tails(bp.moduledef, base_scope, context, errors)

    if bp.modulecode is not None:
        walk_module_code(
            bp.modulecode,
            _code_context(base_scope, context, errors),
        )
    for child in bp.submodules:
        _walk_submodule(child, base_scope, context, errors)
    for moduletype in local_moduletypes:
        _walk_moduletype_def(moduletype, context, errors)

    return filter_diagnostics(errors, rules)


def validate_moduletype_definitions(
    bp: BasePicture,
    selected: BasePicture,
    *,
    external_datatypes: Sequence[DataType] = (),
    external_moduletype_defs: Sequence[ModuleTypeDef] = (),
    check_depth: bool = True,
    owner_of: Callable[[DataType, bool], OwnerKey] | None = None,
    record_resolver: RecordResolver | None = None,
    validation_context: ValidationLoadContext | None = None,
    unit_key: str | None = None,
    partial_unit_keys: Collection[str] = (),
) -> tuple[Diagnostic, ...]:
    """Validate selected module types using the containing picture's type shapes."""
    load_context = ValidationLoadContext() if validation_context is None else validation_context
    if check_depth:
        _reject_over_deep_tree(bp)
    numeric_diagnostics = _scan_validation_tree(selected.moduletype_defs, check_depth=False)
    context = _validation_context(
        bp,
        external_datatypes,
        external_moduletype_defs,
        False,
        owner_of=owner_of,
        record_resolver=record_resolver,
        load_context=load_context,
        unit_key=unit_key,
        partial_unit_keys=partial_unit_keys,
    )
    errors: list[Diagnostic] = []
    for moduletype in selected.moduletype_defs:
        check_moduletype_identifiers(moduletype, errors)
    check_duplicate_moduletypes(selected.moduletype_defs, errors)
    errors.extend(numeric_diagnostics)
    for moduletype in selected.moduletype_defs:
        _walk_moduletype_def(moduletype, context, errors)
    return tuple(errors)


def _walk_submodule(
    child: Submodule,
    parent: Scope,
    context: _ValidationContext,
    errors: list[Diagnostic],
) -> None:
    _check_annotation_tails(child.header, parent, context, errors)
    scope = context.scopes.scope_for(child) or parent
    storages = _scope_storages(scope)
    if isinstance(child, ModuleTypeInstance):
        moduletype = context.moduletypes.get(fold_identifier(child.moduletype_name))
        if moduletype is None:
            folded_name = fold_identifier(child.moduletype_name)
            if folded_name in context.ambiguous_local_moduletypes:
                pass
            elif not context.allow_unresolved_external_datatypes:
                errors.append(
                    Diagnostic(
                        code=DiagnosticCode.UNKNOWN_MODULETYPE_NAME,
                        message=(
                            f"Module type {child.moduletype_name!r} is neither declared in this file "
                            "nor visible from a loaded dependency"
                        ),
                        span=child.header.declaration_span,
                    )
                )
            # The formals are unknown, so the target side needs the formal
            # list and stays silent; a live source is still checked.
            if child.parametermappings or storages:
                resolved = resolve_mapping_bindings(
                    child.parametermappings,
                    None,
                    parent,
                    context.records,
                    context.type_graph,
                    declaring_module=f"Submodule {child.header.name}",
                    caller_module=parent.owner,
                    storages=storages or None,
                )
                _check_mapping_source_sfc(child.parametermappings, resolved, parent, context, errors)
                check_resolved_parameter_mappings(
                    child.parametermappings,
                    None,
                    parent,
                    context.type_graph,
                    errors,
                    resolved,
                )
            return
        _check_parameter_contract(
            child.parametermappings,
            moduletype.moduleparameters,
            f"Submodule {child.header.name}",
            parent,
            context,
            errors,
            storages=storages,
        )
        return
    # A single module and a frame module both declare formals and carry a
    # mapping tail, so both get the transfer and mapping contract.
    _check_parameter_contract(
        child.parametermappings,
        child.moduleparameters,
        f"Submodule {child.header.name}",
        parent,
        context,
        errors,
        storages=storages,
    )
    _walk_definition(child, scope, context, errors)


def _walk_moduletype_def(
    moduletype: ModuleTypeDef,
    context: _ValidationContext,
    errors: list[Diagnostic],
) -> None:
    # A module type definition carries no parameter mapping: the grammar has no
    # ``moduletype_par_list`` on ``moduletype_definition``, and a mapping belongs
    # to the submodule or module-type instance that invokes it.
    scope = context.scopes.scope_for(moduletype) or context.scopes.build()
    check_formal_parameters(moduletype.moduleparameters, errors)
    check_variable_declarations(
        [*moduletype.moduleparameters, *moduletype.localvariables],
        context.records,
        errors,
        allow_unresolved_external_datatypes=context.allow_unresolved_external_datatypes,
        declared_datatypes=tuple(context.declared_datatypes),
    )
    check_sibling_submodules(moduletype.submodules, errors)
    if moduletype.moduledef is not None:
        _check_annotation_tails(moduletype.moduledef, scope, context, errors)
    if moduletype.modulecode is not None:
        walk_module_code(
            moduletype.modulecode,
            _code_context(scope, context, errors),
        )
    for child in moduletype.submodules:
        _walk_submodule(child, scope, context, errors)


def _module_parameters(child: SingleModule | FrameModule) -> list[Variable]:
    return child.moduleparameters


def _local_variables(child: SingleModule | FrameModule) -> list[Variable]:
    return child.localvariables


def _walk_definition(
    child: SingleModule | FrameModule,
    scope: Scope,
    context: _ValidationContext,
    errors: list[Diagnostic],
) -> None:
    parameters = _module_parameters(child)
    notes = _local_variables(child)
    check_formal_parameters(parameters, errors)
    check_variable_declarations(
        [*parameters, *notes],
        context.records,
        errors,
        allow_unresolved_external_datatypes=context.allow_unresolved_external_datatypes,
        declared_datatypes=tuple(context.declared_datatypes),
    )
    check_sibling_submodules(child.submodules, errors)
    if child.moduledef is not None:
        _check_annotation_tails(child.moduledef, scope, context, errors)
    if child.modulecode is not None:
        walk_module_code(
            child.modulecode,
            _code_context(scope, context, errors),
        )
    for sub in child.submodules:
        _walk_submodule(sub, scope, context, errors)
