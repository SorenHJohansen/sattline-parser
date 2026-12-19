"""Parameter-mapping storage, effective aliases, and GLOBAL resolution.

This module owns the immutable language facts for parameter mappings. A mapping
is stored once in :class:`MappingStorage` and resolved once into an
:class:`EffectiveBinding` before any validation rule reads it. The binding keeps
the declared formal constraint, the final source storage, the accumulated field
offset, const and state facts, and a deterministic shared-actual identity.

Field offsets use folded field names in source order. A path ``Root.'x.y'`` has
one folded field segment, while ``Rec.Sub.Field`` has two. The identity token is
a frozen dataclass of owner, module path, folded source segments, and field
offset tuple, so equal tokens mean the same actual storage and path without
relying on object identity or a process-global cache.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    DataType,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.names import fold_identifier
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import OwnerKey, TypeGraph
from sattline_parser.validation.type_rules import TypeOutcome, mapped_literal_outcome, mapped_variable_outcome
from sattline_parser.validation.typing import (
    FieldGraph,
    extract_time_literal,
    has_time_literal_marker,
    infer_literal_datatype,
    is_anytype_datatype,
    is_string_simple_type,
    is_valid_duration_literal,
    is_valid_time_literal,
    literal_matches_expected_datatype,
    normalize_builtin_datatype,
)


class MappingSourceKind(StrEnum):
    """Where a mapping value comes from."""

    VARIABLE = "variable"
    LITERAL = "literal"
    GLOBAL = "global"


class BindingStatus(StrEnum):
    """Outcome of resolving one mapping entry."""

    RESOLVED = "resolved"
    LITERAL_CONVERSION = "literal_conversion"
    TYPE_MISMATCH = "type_mismatch"
    UNRESOLVED = "unresolved"
    UNPROVEN = "unproven"
    STALE = "stale"


class BindingReason(StrEnum):
    """Typed reason paired with :class:`BindingStatus`."""

    NONE = "none"
    UNKNOWN_TARGET = "unknown_target"
    DUPLICATE_TARGET = "duplicate_target"
    FORMALS_UNKNOWN = "formals_unknown"
    TARGET_FIELD_UNKNOWN = "target_field_unknown"
    SOURCE_MISSING = "source_missing"
    SOURCE_UNRESOLVED = "source_unresolved"
    FIELD_UNKNOWN = "field_unknown"
    FIELD_UNRESOLVED = "field_unresolved"
    LITERAL_INVALID = "literal_invalid"
    LITERAL_TYPE_MISMATCH = "literal_type_mismatch"
    TYPE_MISMATCH = "type_mismatch"
    UNKNOWN_DATATYPE = "unknown_datatype"
    ALIAS_CYCLE = "alias_cycle"
    GLOBAL_CYCLE = "global_cycle"
    GLOBAL_NO_CAPABILITY = "global_no_capability"
    GLOBAL_TOP = "global_top"


@dataclass(frozen=True, slots=True)
class FieldPath:
    """Ordered folded field names below a storage root."""

    folded_segments: tuple[str, ...] = ()

    def extend(self, segments: Iterable[str]) -> FieldPath:
        return FieldPath((*self.folded_segments, *segments))

    def __bool__(self) -> bool:
        return bool(self.folded_segments)

    def __len__(self) -> int:
        return len(self.folded_segments)


@dataclass(frozen=True, slots=True)
class StorageIdentity:
    """Deterministic identity of one source storage and field offset."""

    owner: str
    module_path: tuple[str, ...]
    folded_segments: tuple[str, ...]
    field_offset: FieldPath

    @property
    def actual_identity(self) -> StorageIdentity:
        return self

    def append_fields(self, fields: tuple[str, ...]) -> StorageIdentity:
        if not fields:
            return self
        return StorageIdentity(
            owner=self.owner,
            module_path=self.module_path,
            folded_segments=(*self.folded_segments, *fields),
            field_offset=self.field_offset.extend(fields),
        )


@dataclass(frozen=True, slots=True)
class MappingStorage:
    """One ordered mapping occurrence with its resolved formal target."""

    target: Variable | None
    target_name: str
    occurrence_index: int
    source_kind: MappingSourceKind
    source_segments: tuple[IdentifierSegment, ...]
    source_literal: InitValue | None
    declaring_module: str
    caller_module: str
    field_offset: FieldPath
    selected: bool
    is_duration: bool = False
    formals_known: bool = True

    @property
    def target_key(self) -> str:
        return fold_identifier(self.target_name)

    @property
    def source_root(self) -> IdentifierSegment | None:
        return self.source_segments[0] if self.source_segments else None


@dataclass(frozen=True, slots=True)
class EffectiveBinding:
    """One resolved mapping entry shared by every validation check."""

    storage: MappingStorage
    status: BindingStatus
    reason: BindingReason
    formal: Variable | None
    formal_datatype: ScalarDatatype | str | None
    source_storage: StorageIdentity | None
    source_datatype: ScalarDatatype | str | None
    resolved_source_datatype: ScalarDatatype | str | None
    source_const: bool
    source_state: bool | None
    writable: bool
    alias_chain: tuple[MappingStorage, ...]
    field_offset: FieldPath
    source_name: str | None
    literal_value: InitValue | None = None
    converted: bool = False
    detail: str | None = None

    @property
    def actual_identity(self) -> StorageIdentity | None:
        return self.source_storage

    @property
    def effective_datatype(self) -> ScalarDatatype | str | None:
        return self.source_datatype

    @property
    def resolved(self) -> bool:
        return self.status in {BindingStatus.RESOLVED, BindingStatus.LITERAL_CONVERSION}

    @property
    def target(self) -> Variable | None:
        return self.storage.target


@dataclass(frozen=True, slots=True)
class ResolvedVariableStorage:
    """Resolved final storage for one variable reference.

    The identity follows selected alias mappings to the final storage and
    accumulates field offsets, using the same resolver as mapping validation.
    """

    status: BindingStatus
    reason: BindingReason
    identity: StorageIdentity | None
    datatype: ScalarDatatype | str | None
    const: bool
    state: bool | None
    writable: bool
    alias_chain: tuple[MappingStorage, ...]
    field_offset: FieldPath
    source_name: str | None
    literal_value: InitValue | None = None

    @property
    def resolved(self) -> bool:
        """Whether the reference resolved to a storage identity or literal."""
        return self.status in {BindingStatus.RESOLVED, BindingStatus.LITERAL_CONVERSION}


@dataclass(frozen=True, slots=True)
class GlobalResolution:
    """Result of a GLOBAL source lookup across declaration scopes."""

    status: BindingStatus
    reason: BindingReason
    source_segments: tuple[IdentifierSegment, ...]
    source_storage: StorageIdentity | None
    source_datatype: ScalarDatatype | str | None
    source_const: bool
    source_state: bool | None
    writable: bool
    field_offset: FieldPath
    root_variable: Variable | None
    root_datatype: ScalarDatatype | str | None
    alias_chain: tuple[MappingStorage, ...] = ()
    detail: str | None = None
    root_scope: Scope | None = None

    @property
    def actual_identity(self) -> StorageIdentity | None:
        return self.source_storage

    @property
    def resolved(self) -> bool:
        return self.status is BindingStatus.RESOLVED


def build_mapping_storage(
    mappings: Sequence[ParameterMapping],
    formals: Sequence[Variable] | None,
    *,
    declaring_module: object | None = None,
    caller_module: object | None = None,
) -> tuple[MappingStorage, ...]:
    """Build ordered immutable mapping storage for a declaration.

    A known formal list selects the first occurrence for each folded target.
    Later duplicates and targets absent from the formal list are inert, with
    ``selected=False``. An unknown formal list (``formals=None``) keeps the first
    occurrence per target selectable as unproven while duplicate later entries
    stay inert.
    """
    formal_by_key: dict[str, Variable] = {}
    if formals is not None:
        for formal in formals:
            formal_by_key.setdefault(fold_identifier(formal.name), formal)
    seen_targets: set[str] = set()
    storages: list[MappingStorage] = []
    for index, mapping in enumerate(mappings):
        target_segments = mapping.target.segments or parse_identifier_segments(mapping.target.name)
        base_segment = target_segments[0] if target_segments else IdentifierSegment(mapping.target.name)
        target_fields = FieldPath(tuple(segment.folded for segment in target_segments[1:]))
        target_key = fold_identifier(mapping.target.name)
        formal: Variable | None = None
        selected = False
        if formals is None:
            selected = target_key not in seen_targets
            if selected:
                seen_targets.add(target_key)
        else:
            formal = formal_by_key.get(fold_identifier(base_segment.spelling))
            if formal is not None:
                if target_key not in seen_targets:
                    selected = True
                    seen_targets.add(target_key)
            elif target_key not in seen_targets:
                # Keep the stale occurrence ordered but unselectable.
                seen_targets.add(target_key)
        source_kind = _source_kind(mapping)
        source_segments = mapping.source.segments if mapping.source is not None else ()
        storages.append(
            MappingStorage(
                target=formal,
                target_name=mapping.target.name,
                occurrence_index=index,
                source_kind=source_kind,
                source_segments=source_segments,
                source_literal=mapping.source_literal,
                declaring_module=_owner_key(declaring_module),
                caller_module=_owner_key(caller_module),
                field_offset=target_fields,
                selected=selected,
                is_duration=mapping.is_duration,
                formals_known=formals is not None,
            )
        )
    return tuple(storages)


def _source_kind(mapping: ParameterMapping) -> MappingSourceKind:
    if mapping.is_source_global:
        return MappingSourceKind.GLOBAL
    if mapping.source_literal is not None:
        return MappingSourceKind.LITERAL
    return MappingSourceKind.VARIABLE


def _owner_key(owner: object | None) -> str:
    if owner is None:
        return ""
    if isinstance(owner, str):
        return owner
    return str(owner)


def _find_alias_mapping(
    scope: Scope,
    folded_name: str,
    variable: Variable,
    field_segments: Sequence[IdentifierSegment],
) -> tuple[MappingStorage, tuple[IdentifierSegment, ...]] | None:
    folded_fields = tuple(segment.folded for segment in field_segments)
    for item in scope.mappings:
        if isinstance(item, MappingStorage):
            if not item.selected:
                continue
            if item.target is not None and fold_identifier(item.target.name) != folded_name:
                continue
            if item.target is None and fold_identifier(item.target_name) != folded_name:
                continue
            offset = item.field_offset.folded_segments
            if len(offset) > len(folded_fields) or folded_fields[: len(offset)] != offset:
                continue
            return item, tuple(field_segments[len(offset) :])
        elif isinstance(item, ParameterMapping):
            segments = item.target.segments or parse_identifier_segments(item.target.name)
            if not segments or fold_identifier(segments[0].spelling) != folded_name:
                continue
            target_fields = tuple(segment.folded for segment in segments[1:])
            if len(target_fields) > len(folded_fields) or folded_fields[: len(target_fields)] != target_fields:
                continue
            built = build_mapping_storage(
                [item],
                [variable],
                declaring_module=_owner_key(scope.owner),
                caller_module=_owner_key(scope.owner),
            )
            if built and built[0].selected:
                return built[0], tuple(field_segments[len(target_fields) :])
    return None


def _mapping_source_scope(scope: Scope) -> Scope:
    caller = scope.caller_scope
    if caller is not None:
        return caller
    parent = scope.parent
    return parent if parent is not None else scope


def _mapping_variable_scope(storage: MappingStorage, caller_scope: Scope) -> Scope:
    """The scope that resolves a variable mapping source.

    A mapping source may name a formal declared in the module-type instance or
    a caller variable supplied to it. The instance is checked explicitly first;
    only an absent root name falls through to the caller scope.
    """
    if caller_scope.kind is not ScopeKind.MODULE_TYPE_INSTANCE:
        return caller_scope
    segments = storage.source_segments
    if segments and segments[0].folded in caller_scope.declarations:
        return caller_scope
    return _mapping_source_scope(caller_scope)


def _is_parameter_declaration(scope: Scope, variable: Variable) -> bool:
    return fold_identifier(variable.name) in scope.parameters


def _coerce_graph(
    records: Mapping[str, DataType] | None,
    type_graph: FieldGraph | None,
) -> FieldGraph | None:
    if type_graph is not None:
        return type_graph
    if records is not None:
        return TypeGraph.from_datatypes(records.values())
    return None


@dataclass(frozen=True, slots=True)
class _WalkResult:
    datatype: ScalarDatatype | str
    state: bool | None
    const: bool
    leaf_name: str


def _walk_type_fields(
    start_type: ScalarDatatype | str,
    start_state: bool | None,
    start_const: bool,
    start_name: str,
    field_segments: Sequence[IdentifierSegment],
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    *,
    owner: OwnerKey | None = None,
) -> tuple[_WalkResult | None, BindingReason | None]:
    current_type: ScalarDatatype | str = start_type
    current_state = start_state
    const = start_const
    leaf_name = start_name
    current_owner: OwnerKey | None = owner
    for segment in field_segments:
        if isinstance(current_type, ScalarDatatype):
            return None, BindingReason.FIELD_UNKNOWN
        if graph is None:
            return None, BindingReason.FIELD_UNRESOLVED
        if isinstance(graph, TypeGraph):
            record = graph.record_in_context(str(current_type), current_owner)
            if record is None or not record.shape_known:
                return None, BindingReason.FIELD_UNRESOLVED
            field = record.fields_by_key.get(fold_identifier(segment.spelling))
            if field is None:
                return None, BindingReason.FIELD_UNKNOWN
            current_owner = record.owner
        else:
            field = graph.field(str(current_type), segment.spelling)
            if field is None:
                if _graph_has_known_fields(graph, current_type):
                    return None, BindingReason.FIELD_UNKNOWN
                return None, BindingReason.FIELD_UNRESOLVED
        next_type: ScalarDatatype | str = field.datatype
        current_state = field.state
        const = const or bool(field.const)
        current_type = next_type
        leaf_name = segment.spelling
    return _WalkResult(current_type, current_state, const, leaf_name), None


def _context_owner(graph: FieldGraph | None) -> OwnerKey | None:
    if isinstance(graph, TypeGraph):
        return graph.context_owner
    return None


def _walk_source_fields(
    root: Variable,
    field_segments: Sequence[IdentifierSegment],
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    *,
    owner: OwnerKey | None = None,
) -> tuple[_WalkResult | None, BindingReason | None]:
    return _walk_type_fields(
        root.datatype,
        root.state,
        bool(root.const),
        root.name,
        field_segments,
        records,
        graph,
        owner=owner,
    )


def _graph_has_known_fields(graph: FieldGraph, datatype: ScalarDatatype | str) -> bool:
    if isinstance(graph, TypeGraph):
        return graph.has_known_fields(str(datatype))
    # A custom FieldGraph does not expose shape knowledge; a missing field is
    # therefore unproven rather than provably absent.
    return False


def _normalize_type(datatype: ScalarDatatype | str) -> ScalarDatatype | str:
    if isinstance(datatype, ScalarDatatype):
        return datatype
    return normalize_builtin_datatype(datatype)


def _anytype(datatype: ScalarDatatype | str) -> bool:
    return is_anytype_datatype(datatype)


@dataclass(frozen=True, slots=True)
class _Compatibility:
    status: BindingStatus
    reason: BindingReason
    effective_datatype: ScalarDatatype | str | None
    converted: bool = False


def _variable_compatibility(
    actual: ScalarDatatype | str,
    expected: ScalarDatatype | str,
) -> _Compatibility:
    actual_norm = _normalize_type(actual)
    expected_norm = _normalize_type(expected)
    outcome = mapped_variable_outcome(expected_norm, actual_norm)
    if outcome in {TypeOutcome.ACCEPT, TypeOutcome.UNPROVEN}:
        return _Compatibility(BindingStatus.RESOLVED, BindingReason.NONE, actual)
    return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.TYPE_MISMATCH, actual)


def _literal_compatibility(
    literal: InitValue,
    expected: ScalarDatatype | str,
    *,
    is_duration: bool,
) -> _Compatibility:
    if has_time_literal_marker(literal) and not is_valid_time_literal(extract_time_literal(literal)):
        return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.LITERAL_INVALID, None)
    if is_duration and isinstance(literal, str) and not is_valid_duration_literal(literal):
        return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.LITERAL_INVALID, None)
    actual = infer_literal_datatype(literal, is_duration=is_duration)
    if actual is None:
        return _Compatibility(BindingStatus.UNRESOLVED, BindingReason.UNKNOWN_DATATYPE, None)
    if _anytype(actual) or _anytype(expected):
        return _Compatibility(BindingStatus.RESOLVED, BindingReason.NONE, actual)
    actual_norm = _normalize_type(actual)
    expected_norm = _normalize_type(expected)
    outcome = mapped_literal_outcome(expected_norm, actual_norm)
    if outcome is TypeOutcome.ACCEPT:
        return _Compatibility(BindingStatus.RESOLVED, BindingReason.NONE, actual)
    if outcome is TypeOutcome.CONVERT:
        return _Compatibility(BindingStatus.LITERAL_CONVERSION, BindingReason.NONE, expected_norm, converted=True)
    if actual_norm is ScalarDatatype.REAL and expected_norm is ScalarDatatype.INTEGER:
        return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.LITERAL_TYPE_MISMATCH, actual)
    if actual_norm is ScalarDatatype.STRING and expected_norm is ScalarDatatype.IDENTSTRING:
        return _Compatibility(BindingStatus.RESOLVED, BindingReason.NONE, actual)
    if (
        isinstance(actual_norm, ScalarDatatype)
        and isinstance(expected_norm, ScalarDatatype)
        and is_string_simple_type(actual_norm)
        and is_string_simple_type(expected_norm)
    ):
        if literal_matches_expected_datatype(literal, expected_norm, is_duration=is_duration):
            return _Compatibility(
                BindingStatus.LITERAL_CONVERSION,
                BindingReason.NONE,
                expected_norm,
                converted=True,
            )
        return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.LITERAL_TYPE_MISMATCH, actual)
    if literal_matches_expected_datatype(literal, expected_norm, is_duration=is_duration):
        return _Compatibility(BindingStatus.LITERAL_CONVERSION, BindingReason.NONE, expected_norm, converted=True)
    return _Compatibility(BindingStatus.TYPE_MISMATCH, BindingReason.LITERAL_TYPE_MISMATCH, actual)


def _target_field_datatype(
    formal: Variable,
    field_offset: FieldPath,
    graph: FieldGraph | None,
) -> ScalarDatatype | str | None:
    if graph is None:
        return formal.datatype if not field_offset.folded_segments else None
    if isinstance(graph, TypeGraph):
        if not field_offset.folded_segments:
            return formal.datatype
        chain = graph.resolve_field_path(formal.datatype, field_offset.folded_segments)
        return None if chain is None else chain[-1].datatype
    current: ScalarDatatype | str = formal.datatype
    for field_name in field_offset.folded_segments:
        if isinstance(current, ScalarDatatype):
            return None
        field = graph.field(str(current), field_name)
        if field is None:
            return None
        current = field.datatype
    return current


@dataclass(frozen=True, slots=True)
class _SourceResolution:
    status: BindingStatus
    reason: BindingReason
    identity: StorageIdentity | None
    datatype: ScalarDatatype | str | None
    const: bool
    state: bool | None
    writable: bool
    alias_chain: tuple[MappingStorage, ...]
    field_offset: FieldPath
    source_name: str | None
    literal_value: InitValue | None = None


type _AliasKey = tuple[int, str, int]


def _alias_key(scope: Scope, alias: MappingStorage) -> _AliasKey:
    return (id(scope), alias.target_key, alias.occurrence_index)


def _resolve_variable_source(
    segments: tuple[IdentifierSegment, ...],
    scope: Scope,
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    active_aliases: frozenset[_AliasKey],
    *,
    owner: OwnerKey | None = None,
) -> _SourceResolution:
    if not segments:
        return _unresolved_source(BindingReason.SOURCE_MISSING)
    root = segments[0]
    field_segments = segments[1:]
    match = scope.lookup_declaration(root.spelling)
    if match is None:
        return _unresolved_source(BindingReason.SOURCE_UNRESOLVED)
    declaring_scope, variable = match
    alias_match = _find_alias_mapping(declaring_scope, root.folded, variable, field_segments)
    if alias_match is not None:
        alias, remaining_fields = alias_match
        key = _alias_key(declaring_scope, alias)
        if key in active_aliases:
            return _unresolved_source(BindingReason.ALIAS_CYCLE)
        return _resolve_alias_source(alias, declaring_scope, remaining_fields, records, graph, active_aliases | {key})
    walked, failure = _walk_source_fields(variable, field_segments, records, graph, owner=owner)
    if walked is None:
        return _unresolved_source(failure or BindingReason.FIELD_UNRESOLVED)
    field_offset = FieldPath(tuple(segment.folded for segment in field_segments))
    identity = StorageIdentity(
        owner=_owner_key(declaring_scope.owner),
        module_path=declaring_scope.module_path,
        folded_segments=(root.folded, *field_offset.folded_segments),
        field_offset=field_offset,
    )
    is_parameter = _is_parameter_declaration(declaring_scope, variable)
    const = False if is_parameter else walked.const
    return _SourceResolution(
        status=BindingStatus.RESOLVED,
        reason=BindingReason.NONE,
        identity=identity,
        datatype=walked.datatype,
        const=const,
        state=walked.state,
        writable=not const,
        alias_chain=(),
        field_offset=field_offset,
        source_name=walked.leaf_name,
    )


def _resolve_alias_source(
    alias: MappingStorage,
    scope: Scope,
    outer_fields: Sequence[IdentifierSegment],
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    active_aliases: frozenset[_AliasKey],
) -> _SourceResolution:
    mapping_scope = _mapping_source_scope(scope)
    outer_folded = tuple(segment.folded for segment in outer_fields)
    caller_owner = _context_owner(graph)
    if alias.source_kind is MappingSourceKind.LITERAL:
        return _resolve_alias_literal(alias, outer_fields, graph)
    if alias.source_kind is MappingSourceKind.GLOBAL:
        global_result = resolve_global(mapping_scope, alias.source_segments, records, graph)
        global_chain = (alias, *global_result.alias_chain)
        if not global_result.resolved:
            return _SourceResolution(
                status=global_result.status,
                reason=global_result.reason,
                identity=global_result.source_storage,
                datatype=global_result.source_datatype,
                const=global_result.source_const,
                state=global_result.source_state,
                writable=global_result.writable,
                alias_chain=global_chain,
                field_offset=global_result.field_offset.extend(outer_folded),
                source_name=(global_result.source_segments[-1].spelling if global_result.source_segments else None),
            )
        global_name = global_result.source_segments[-1].spelling if global_result.source_segments else ""
        datatype: ScalarDatatype | str | None
        if outer_fields:
            if global_result.source_datatype is None:
                return _unresolved_source(BindingReason.UNKNOWN_DATATYPE)
            walked, failure = _walk_type_fields(
                global_result.source_datatype,
                global_result.source_state,
                global_result.source_const,
                global_name,
                outer_fields,
                records,
                graph,
                owner=caller_owner,
            )
            if walked is None:
                return _unresolved_source(
                    failure or BindingReason.FIELD_UNRESOLVED,
                    alias_chain=global_chain,
                    field_offset=global_result.field_offset.extend(outer_folded),
                    source_name=global_name,
                )
            datatype = walked.datatype
            const = walked.const
            state: bool | None = walked.state
            source_name = walked.leaf_name
        else:
            datatype = global_result.source_datatype
            const = global_result.source_const
            state = global_result.source_state
            source_name = global_name
        identity = (
            global_result.source_storage.append_fields(outer_folded)
            if global_result.source_storage is not None
            else None
        )
        return _SourceResolution(
            status=BindingStatus.RESOLVED,
            reason=BindingReason.NONE,
            identity=identity,
            datatype=datatype,
            const=const,
            state=state,
            writable=not const,
            alias_chain=global_chain,
            field_offset=global_result.field_offset.extend(outer_folded),
            source_name=source_name,
        )
    nested = _resolve_variable_source(
        alias.source_segments,
        mapping_scope,
        records,
        graph,
        active_aliases,
        owner=caller_owner,
    )
    nested_chain = (alias, *nested.alias_chain)
    if nested.status not in {BindingStatus.RESOLVED, BindingStatus.LITERAL_CONVERSION}:
        return _SourceResolution(
            status=nested.status,
            reason=nested.reason,
            identity=nested.identity,
            datatype=nested.datatype,
            const=nested.const,
            state=nested.state,
            writable=nested.writable,
            alias_chain=nested_chain,
            field_offset=nested.field_offset.extend(outer_folded),
            source_name=nested.source_name,
            literal_value=nested.literal_value,
        )
    datatype: ScalarDatatype | str | None
    if outer_fields:
        if nested.literal_value is not None or nested.datatype is None:
            return _unresolved_source(
                BindingReason.FIELD_UNKNOWN if nested.literal_value is not None else BindingReason.UNKNOWN_DATATYPE
            )
        walked, failure = _walk_type_fields(
            nested.datatype,
            nested.state,
            nested.const,
            nested.source_name or "",
            outer_fields,
            records,
            graph,
            owner=caller_owner,
        )
        if walked is None:
            return _unresolved_source(
                failure or BindingReason.FIELD_UNRESOLVED,
                alias_chain=nested_chain,
                field_offset=nested.field_offset.extend(outer_folded),
                source_name=nested.source_name,
            )
        datatype = walked.datatype
        const = walked.const
        state_value: bool | None = walked.state
        source_name = walked.leaf_name
    else:
        datatype = nested.datatype
        const = nested.const
        state_value = nested.state
        source_name = nested.source_name
    identity = nested.identity.append_fields(outer_folded) if nested.identity is not None else None
    return _SourceResolution(
        status=nested.status,
        reason=nested.reason,
        identity=identity,
        datatype=datatype,
        const=const,
        state=state_value,
        writable=not const,
        alias_chain=nested_chain,
        field_offset=nested.field_offset.extend(outer_folded),
        source_name=source_name,
        literal_value=nested.literal_value,
    )


def _resolve_alias_literal(
    alias: MappingStorage,
    outer_fields: Sequence[IdentifierSegment],
    graph: FieldGraph | None,
) -> _SourceResolution:
    literal = alias.source_literal
    if literal is None:
        return _unresolved_source(BindingReason.SOURCE_MISSING)
    if outer_fields:
        return _unresolved_source(BindingReason.FIELD_UNKNOWN, alias_chain=(alias,))
    actual = infer_literal_datatype(literal, is_duration=alias.is_duration)
    if actual is None:
        return _SourceResolution(
            status=BindingStatus.UNRESOLVED,
            reason=BindingReason.UNKNOWN_DATATYPE,
            identity=None,
            datatype=None,
            const=False,
            state=False,
            writable=True,
            alias_chain=(alias,),
            field_offset=FieldPath(),
            source_name=repr(literal),
            literal_value=literal,
        )
    effective = actual
    target_datatype = (
        _target_field_datatype(alias.target, alias.field_offset, graph) if alias.target is not None else None
    )
    if target_datatype is not None:
        compatibility = _literal_compatibility(literal, target_datatype, is_duration=alias.is_duration)
        if compatibility.status is BindingStatus.TYPE_MISMATCH:
            return _SourceResolution(
                status=BindingStatus.TYPE_MISMATCH,
                reason=compatibility.reason,
                identity=None,
                datatype=compatibility.effective_datatype or actual,
                const=False,
                state=False,
                writable=True,
                alias_chain=(alias,),
                field_offset=FieldPath(),
                source_name=repr(literal),
                literal_value=literal,
            )
        effective = compatibility.effective_datatype or actual
    return _SourceResolution(
        status=BindingStatus.RESOLVED,
        reason=BindingReason.NONE,
        identity=None,
        datatype=effective,
        const=False,
        state=False,
        writable=True,
        alias_chain=(alias,),
        field_offset=FieldPath(),
        source_name=repr(literal),
        literal_value=literal,
    )


def _unresolved_source(
    reason: BindingReason,
    *,
    alias_chain: tuple[MappingStorage, ...] = (),
    field_offset: FieldPath | None = None,
    source_name: str | None = None,
) -> _SourceResolution:
    return _SourceResolution(
        status=BindingStatus.UNRESOLVED,
        reason=reason,
        identity=None,
        datatype=None,
        const=False,
        state=None,
        writable=False,
        alias_chain=alias_chain,
        field_offset=FieldPath() if field_offset is None else field_offset,
        source_name=source_name,
    )


def resolve_bindings(
    storages: Sequence[MappingStorage],
    caller_scope: Scope,
    records: Mapping[str, DataType] | None = None,
    type_graph: FieldGraph | None = None,
) -> tuple[EffectiveBinding, ...]:
    """Resolve every selected storage once for all validation checks."""
    graph = _coerce_graph(records, type_graph)
    return tuple(
        resolve_source_binding(storage, caller_scope, records, graph) for storage in storages if storage.selected
    )


def resolve_mapping_bindings(
    mappings: Sequence[ParameterMapping],
    formals: Sequence[Variable] | None,
    caller_scope: Scope,
    records: Mapping[str, DataType] | None = None,
    type_graph: FieldGraph | None = None,
    *,
    declaring_module: object | None = None,
    caller_module: object | None = None,
    storages: Sequence[MappingStorage] | None = None,
) -> tuple[tuple[MappingStorage, EffectiveBinding], ...]:
    """Build mapping storage once and resolve each entry into one binding.

    Validation rules share the returned pairs, so later entries never feed a
    binding check and no mapping source is resolved a second time.
    """
    graph = _coerce_graph(records, type_graph)
    active_storages = (
        storages
        if storages is not None
        else build_mapping_storage(
            mappings,
            formals,
            declaring_module=declaring_module,
            caller_module=caller_module,
        )
    )
    resolved: list[tuple[MappingStorage, EffectiveBinding]] = []
    for storage in active_storages:
        formal_datatype: ScalarDatatype | str | None = None
        if storage.selected and storage.target is not None:
            formal_datatype = _target_field_datatype(storage.target, storage.field_offset, graph)
        binding = resolve_source_binding(
            storage,
            caller_scope,
            records,
            graph,
            formal_datatype=formal_datatype,
        )
        resolved.append((storage, binding))
    return tuple(resolved)


def resolve_source_binding(
    storage: MappingStorage,
    caller_scope: Scope,
    records: Mapping[str, DataType] | None = None,
    type_graph: FieldGraph | None = None,
    *,
    formal_datatype: ScalarDatatype | str | None = None,
) -> EffectiveBinding:
    """Resolve one mapping storage into its effective binding.

    Variable and parameter chains follow selected aliases through the caller
    scope until they reach the final storage, accumulating field offsets.
    Literal sources become generated initialized values and follow literal
    conversion rules. Inert, stale, and duplicate entries never resolve their
    sources.
    """
    graph = _coerce_graph(records, type_graph)
    if not storage.selected:
        duplicate = storage.target is not None or (not storage.formals_known and storage.occurrence_index > 0)
        reason = BindingReason.DUPLICATE_TARGET if duplicate else BindingReason.UNKNOWN_TARGET
        return _inert_binding(storage, reason)
    formal = storage.target
    declared_type = formal_datatype
    if declared_type is None and formal is not None:
        declared_type = _target_field_datatype(formal, storage.field_offset, graph)
    if storage.source_kind is MappingSourceKind.LITERAL:
        return _resolve_literal_binding(storage, formal, declared_type)
    source_scope = (
        _mapping_source_scope(caller_scope) if caller_scope.kind is ScopeKind.MODULE_TYPE_INSTANCE else caller_scope
    )
    if storage.source_kind is MappingSourceKind.GLOBAL:
        return _resolve_global_binding(storage, source_scope, records, graph, formal, declared_type)
    variable_scope = _mapping_variable_scope(storage, caller_scope)
    return _resolve_variable_binding(storage, variable_scope, records, graph, formal, declared_type)


def resolve_variable_storage(
    source: tuple[IdentifierSegment, ...] | VarRef | str | None,
    scope: Scope,
    records: Mapping[str, DataType] | None = None,
    type_graph: FieldGraph | None = None,
) -> ResolvedVariableStorage:
    """Resolve one variable reference through aliases to its final storage.

    This is the same resolver mapping validation uses; callers that inspect
    call arguments or event registration variables share its field offsets and
    alias identity instead of building a second resolution path.
    """
    segments = _normalize_global_segments(source)
    graph = _coerce_graph(records, type_graph)
    resolved = _resolve_variable_source(segments, scope, records, graph, frozenset())
    return ResolvedVariableStorage(
        status=resolved.status,
        reason=resolved.reason,
        identity=resolved.identity,
        datatype=resolved.datatype,
        const=resolved.const,
        state=resolved.state,
        writable=resolved.writable,
        alias_chain=resolved.alias_chain,
        field_offset=resolved.field_offset,
        source_name=resolved.source_name,
        literal_value=resolved.literal_value,
    )


def _inert_binding(storage: MappingStorage, reason: BindingReason) -> EffectiveBinding:
    return EffectiveBinding(
        storage=storage,
        status=BindingStatus.STALE,
        reason=reason,
        formal=storage.target,
        formal_datatype=None,
        source_storage=None,
        source_datatype=None,
        resolved_source_datatype=None,
        source_const=False,
        source_state=None,
        writable=False,
        alias_chain=(),
        field_offset=FieldPath(),
        source_name=None,
    )


def _resolve_literal_binding(
    storage: MappingStorage,
    formal: Variable | None,
    formal_datatype: ScalarDatatype | str | None,
) -> EffectiveBinding:
    literal = storage.source_literal
    if literal is None:
        return EffectiveBinding(
            storage=storage,
            status=BindingStatus.UNRESOLVED,
            reason=BindingReason.SOURCE_MISSING,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=None,
            source_datatype=None,
            resolved_source_datatype=None,
            source_const=False,
            source_state=None,
            writable=False,
            alias_chain=(),
            field_offset=FieldPath(),
            source_name=None,
        )
    raw_type = infer_literal_datatype(literal, is_duration=storage.is_duration)
    if formal is None or formal_datatype is None:
        return EffectiveBinding(
            storage=storage,
            status=BindingStatus.UNPROVEN,
            reason=BindingReason.FORMALS_UNKNOWN if formal is None else BindingReason.TARGET_FIELD_UNKNOWN,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=None,
            source_datatype=raw_type,
            resolved_source_datatype=raw_type,
            source_const=False,
            source_state=None,
            writable=True,
            alias_chain=(),
            field_offset=FieldPath(),
            source_name=repr(literal),
            literal_value=literal,
        )
    compatibility = _literal_compatibility(literal, formal_datatype, is_duration=storage.is_duration)
    source_type = compatibility.effective_datatype if compatibility.effective_datatype is not None else raw_type
    status = compatibility.status
    reason = compatibility.reason
    return EffectiveBinding(
        storage=storage,
        status=status,
        reason=reason,
        formal=formal,
        formal_datatype=formal_datatype,
        source_storage=None,
        source_datatype=source_type,
        resolved_source_datatype=raw_type,
        source_const=False,
        source_state=None,
        writable=True,
        alias_chain=(),
        field_offset=FieldPath(),
        source_name=repr(literal),
        literal_value=literal,
        converted=compatibility.converted,
    )


def _resolve_variable_binding(
    storage: MappingStorage,
    caller_scope: Scope,
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    formal: Variable | None,
    formal_datatype: ScalarDatatype | str | None,
) -> EffectiveBinding:
    source = _resolve_variable_source(storage.source_segments, caller_scope, records, graph, frozenset())
    if source.status is not BindingStatus.RESOLVED:
        return EffectiveBinding(
            storage=storage,
            status=source.status,
            reason=source.reason,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=source.identity,
            source_datatype=source.datatype,
            resolved_source_datatype=source.datatype,
            source_const=source.const,
            source_state=source.state,
            writable=source.writable,
            alias_chain=source.alias_chain,
            field_offset=source.field_offset,
            source_name=source.source_name,
            literal_value=source.literal_value,
        )
    if formal is None or formal_datatype is None:
        return EffectiveBinding(
            storage=storage,
            status=BindingStatus.UNPROVEN,
            reason=BindingReason.FORMALS_UNKNOWN if formal is None else BindingReason.TARGET_FIELD_UNKNOWN,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=source.identity,
            source_datatype=source.datatype,
            resolved_source_datatype=source.datatype,
            source_const=source.const,
            source_state=source.state,
            writable=source.writable,
            alias_chain=source.alias_chain,
            field_offset=source.field_offset,
            source_name=source.source_name,
            literal_value=source.literal_value,
        )
    if source.datatype is None:
        return EffectiveBinding(
            storage=storage,
            status=BindingStatus.UNPROVEN,
            reason=BindingReason.UNKNOWN_DATATYPE,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=source.identity,
            source_datatype=None,
            resolved_source_datatype=None,
            source_const=source.const,
            source_state=source.state,
            writable=source.writable,
            alias_chain=source.alias_chain,
            field_offset=source.field_offset,
            source_name=source.source_name,
        )
    compatibility = _variable_compatibility(source.datatype, formal_datatype)
    return EffectiveBinding(
        storage=storage,
        status=compatibility.status,
        reason=compatibility.reason,
        formal=formal,
        formal_datatype=formal_datatype,
        source_storage=source.identity,
        source_datatype=compatibility.effective_datatype,
        resolved_source_datatype=source.datatype,
        source_const=source.const,
        source_state=source.state,
        writable=source.writable,
        alias_chain=source.alias_chain,
        field_offset=source.field_offset,
        source_name=source.source_name,
        literal_value=source.literal_value,
        converted=compatibility.converted,
    )


def _resolve_global_binding(
    storage: MappingStorage,
    caller_scope: Scope,
    records: Mapping[str, DataType] | None,
    graph: FieldGraph | None,
    formal: Variable | None,
    formal_datatype: ScalarDatatype | str | None,
) -> EffectiveBinding:
    global_result = resolve_global(caller_scope, storage.source_segments, records, graph)
    if not global_result.resolved:
        return EffectiveBinding(
            storage=storage,
            status=global_result.status,
            reason=global_result.reason,
            formal=formal,
            formal_datatype=formal_datatype,
            source_storage=global_result.source_storage,
            source_datatype=global_result.source_datatype,
            resolved_source_datatype=global_result.source_datatype,
            source_const=global_result.source_const,
            source_state=global_result.source_state,
            writable=global_result.writable,
            alias_chain=global_result.alias_chain,
            field_offset=global_result.field_offset,
            source_name=(global_result.source_segments[-1].spelling if global_result.source_segments else None),
        )
    source_datatype = global_result.source_datatype
    status = BindingStatus.RESOLVED
    reason = BindingReason.NONE
    effective_type = source_datatype
    converted = False
    if formal is not None and formal_datatype is not None and source_datatype is not None:
        compatibility = _variable_compatibility(source_datatype, formal_datatype)
        status = compatibility.status
        reason = compatibility.reason
        effective_type = compatibility.effective_datatype
        converted = compatibility.converted
    return EffectiveBinding(
        storage=storage,
        status=status,
        reason=reason,
        formal=formal,
        formal_datatype=formal_datatype,
        source_storage=global_result.source_storage,
        source_datatype=effective_type,
        resolved_source_datatype=source_datatype,
        source_const=global_result.source_const,
        source_state=global_result.source_state,
        writable=global_result.writable,
        alias_chain=global_result.alias_chain,
        field_offset=global_result.field_offset,
        source_name=global_result.source_segments[-1].spelling if global_result.source_segments else None,
        converted=converted,
    )


def _normalize_global_segments(
    source: tuple[IdentifierSegment, ...] | VarRef | str | None,
) -> tuple[IdentifierSegment, ...]:
    if source is None:
        return ()
    if isinstance(source, VarRef):
        return source.segments or parse_identifier_segments(source.name)
    if isinstance(source, str):
        return parse_identifier_segments(source)
    return source


def _global_unresolved(
    segments: tuple[IdentifierSegment, ...],
    reason: BindingReason,
    *,
    root_variable: Variable | None = None,
    root_datatype: ScalarDatatype | str | None = None,
    detail: str | None = None,
    root_scope: Scope | None = None,
) -> GlobalResolution:
    return GlobalResolution(
        status=BindingStatus.UNRESOLVED,
        reason=reason,
        source_segments=segments,
        source_storage=None,
        source_datatype=None,
        source_const=False,
        source_state=None,
        writable=False,
        field_offset=FieldPath(),
        root_variable=root_variable,
        root_datatype=root_datatype,
        detail=detail,
        root_scope=root_scope,
    )


def resolve_global(
    scope: Scope,
    source: tuple[IdentifierSegment, ...] | VarRef | str | None,
    records: Mapping[str, DataType] | None = None,
    type_graph: FieldGraph | None = None,
) -> GlobalResolution:
    """Resolve a GLOBAL source from a module scope up its declaration scopes.

    The first declaration found stops the climb even when its field is unknown.
    Aliases are never followed. An unavailable module capability, a repeated
    declaration scope, or reaching the top without a match returns an explicit
    unresolved result.
    """
    segments = _normalize_global_segments(source)
    if not segments:
        return _global_unresolved(segments, BindingReason.SOURCE_MISSING)
    root = segments[0]
    field_segments = segments[1:]
    graph = _coerce_graph(records, type_graph)
    parent_chain: set[int] = set()
    current: Scope | None = scope
    while current is not None:
        if id(current) in parent_chain:
            return _global_unresolved(segments, BindingReason.GLOBAL_CYCLE)
        parent_chain.add(id(current))
        current = current.parent
    try:
        levels = tuple(scope.declaration_scopes())
    except (AttributeError, TypeError):
        return _global_unresolved(segments, BindingReason.GLOBAL_NO_CAPABILITY)
    if not levels:
        return _global_unresolved(segments, BindingReason.GLOBAL_NO_CAPABILITY)
    if len({id(level) for level in levels}) != len(levels):
        return _global_unresolved(segments, BindingReason.GLOBAL_CYCLE)
    for level in levels:
        if str(level.kind) == "frame":
            continue
        variable = level.declarations.get(root.folded)
        if variable is None:
            continue
        walked, _failure = _walk_source_fields(variable, field_segments, records, graph)
        if walked is None:
            return _global_unresolved(
                segments,
                BindingReason.FIELD_UNKNOWN,
                root_variable=variable,
                root_datatype=variable.datatype,
                detail=f"GLOBAL root {variable.name!r} found at this module level has an unknown field path",
                root_scope=level,
            )
        field_offset = FieldPath(tuple(segment.folded for segment in field_segments))
        is_parameter = _is_parameter_declaration(level, variable)
        const = False if is_parameter else walked.const
        storage = StorageIdentity(
            owner=_owner_key(level.owner),
            module_path=level.module_path,
            folded_segments=(root.folded, *field_offset.folded_segments),
            field_offset=field_offset,
        )
        return GlobalResolution(
            status=BindingStatus.RESOLVED,
            reason=BindingReason.NONE,
            source_segments=segments,
            source_storage=storage,
            source_datatype=walked.datatype,
            source_const=const,
            source_state=walked.state,
            writable=not const,
            field_offset=field_offset,
            root_variable=variable,
            root_datatype=variable.datatype,
            root_scope=level,
        )
    return _global_unresolved(segments, BindingReason.GLOBAL_TOP)


__all__ = [
    "BindingReason",
    "BindingStatus",
    "EffectiveBinding",
    "FieldPath",
    "GlobalResolution",
    "MappingSourceKind",
    "MappingStorage",
    "ResolvedVariableStorage",
    "Scope",
    "StorageIdentity",
    "build_mapping_storage",
    "resolve_bindings",
    "resolve_global",
    "resolve_mapping_bindings",
    "resolve_source_binding",
    "resolve_variable_storage",
]
