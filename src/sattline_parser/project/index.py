"""Resolved project-wide introspection over an immutable snapshot.

:class:`ProjectIndex` builds every definition, reference, call, target view, and
module tree once from the loaded project snapshot. Definitions carry a stable
declaration key, references resolve through the shared ordered ``DefinitionResolver``
and Wave 3 scopes, and calls carry the selected builtin signature and argument
facts. Unresolved facts keep a typed reason; ordered lookup never reports an
ambiguity.

The index owns its caches. Nothing is stored in a process-global table, and the
immutable project snapshot that supplied the trees makes the derived index safe
to keep for the lifetime of the project.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import MappingProxyType

from sattline_parser.builtins.functions import BuiltinFunction, get_function_signature
from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FloatLiteral,
    FrameModule,
    IntLiteral,
    ModuleCode,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.models.tails import EXPRESSION_NODE_TYPES
from sattline_parser.models.walk import WalkEvent, unit_declarations, walk
from sattline_parser.names import fold_identifier
from sattline_parser.validation.mapping_storage import resolve_global
from sattline_parser.validation.public_scope import ScopeGraph, scope_graph_from_builder
from sattline_parser.validation.scope_builder import ModuleTypeLookup, ScopeBuilder
from sattline_parser.validation.sequence_declarations import collect_sequence_declarations
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import (
    OwnerKey,
    RecordDef,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    TypeGraph,
    make_record_def,
    record_graph_from_core,
    variable_modifiers,
)
from sattline_parser.validation.typing import format_datatype, infer_expression_datatype

from .identity import UnitIdentity
from .instance_scope import ConcreteInstanceScopes
from .instance_semantics import build_instance_call_sites
from .instantiation import (
    ModuleInstantiationGraph,
    build_instantiation_graph,
    build_moduletype_instantiation_graph,
)
from .introspection import (
    AccessMode,
    AccessRole,
    ArgumentKind,
    CallArgumentFact,
    CallKind,
    IndexFamily,
    ModuleNode,
    ModuleNodeKind,
    ModuleTree,
    OrderedMergeEntry,
    OrderedMergeView,
    ReferenceOrigin,
    ResolvedAccess,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedReference,
    SymbolKind,
    UnresolvedReason,
)
from .models import GraphicsModel, SattLineProgram
from .ownership import graphics_origin, program_library_name, program_ownership
from .resolution import (
    DefinitionNamespace,
    DefinitionResolver,
    datatype_resolver,
    dependency_entries_from_programs,
    moduletype_resolver,
)
from .semantic_facts import (
    EventFacts,
    JournalFacts,
    SemanticCallRelationship,
    SemanticCallSite,
    SemanticFacts,
    SemanticUnitContext,
    build_semantic_facts,
)
from .storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageBudget,
    StorageExpansion,
    StorageExpansionScope,
    StorageInventory,
    StorageLocation,
    StorageUnitInput,
    StorageUnresolvedFact,
    build_storage_expansion,
)

__all__ = [
    "BUILTIN_DEFINITION_OWNER",
    "IndexFamily",
    "ProjectIndex",
    "TargetView",
]

_EXPRESSION_WITH_SPAN = (
    VarRef,
    BoolOp,
    NotOp,
    Compare,
    BinOp,
    UnaryOp,
    FuncCall,
    TernaryOp,
)
_MODULE_CONTAINERS = (BasePicture, SingleModule, FrameModule, ModuleTypeDef)
_STRUCTURAL_CONTAINERS = (BasePicture, SingleModule, FrameModule, ModuleTypeDef, DataType, ModuleTypeInstance)
_DECLARATION_WALK_CONTAINERS = (BasePicture, SingleModule, FrameModule, ModuleTypeDef, DataType, ModuleSection)
BUILTIN_DEFINITION_OWNER = "<builtin>"
_WRITE_ACCESS_MODES = frozenset({AccessMode.WRITE, AccessMode.READ_WRITE})
_READ_ACCESS_MODES = frozenset({AccessMode.READ, AccessMode.READ_WRITE})


def _prune_declaration_walk(node: object) -> bool:
    """Keep only nodes that can declare a definition in a declaration-only walk."""
    return not isinstance(node, _DECLARATION_WALK_CONTAINERS)


type _BuiltinRecordFields = tuple[str, dict[str, tuple[str, ScalarDatatype | str]]]


def _project_owner_key(mapping_key: str) -> OwnerKey:
    """Type-graph owner key carrying the project mapping key of a definition."""
    return ("unit", mapping_key, None)


@cache
def _builtin_record_fields(record_type: str) -> _BuiltinRecordFields | None:
    """A builtin record's canonical spelling and folded field table."""
    folded = fold_identifier(record_type)
    for canonical, specs in BUILTIN_RECORD_SPECS.items():
        if fold_identifier(canonical) != folded:
            continue
        fields: dict[str, tuple[str, ScalarDatatype | str]] = {}
        for field_name, datatype in specs:
            fields.setdefault(fold_identifier(field_name), (field_name, datatype))
        return canonical, fields
    return None


def _builtin_field_spec(
    record: _BuiltinRecordFields,
    segment: IdentifierSegment,
) -> tuple[str, str, ScalarDatatype | str] | None:
    """The canonical record, field spelling, and datatype for one segment."""
    canonical, fields = record
    for key in (segment.folded, fold_identifier(segment.content)):
        found = fields.get(key)
        if found is not None:
            return canonical, found[0], found[1]
    return None


def _datatype_owner_lookup(owner_by_id: Mapping[int, OwnerKey]) -> Callable[[DataType, bool], OwnerKey]:
    """A TypeGraph owner callback for one unit's local and fallback datatypes."""

    def owner_of(datatype: DataType, local: bool) -> OwnerKey:
        owner_key = owner_by_id.get(id(datatype))
        if owner_key is not None:
            return owner_key
        kind = "local" if local else "external"
        return (kind, datatype.origin_file, datatype.origin_lib)

    return owner_of


def _normalize_file_key(key: str) -> str:
    normalized = key.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return fold_identifier(normalized)


def _allocate_definition_key(
    unit_key: str,
    key_counts: dict[tuple[str, str, str], int],
    *,
    namespace: DefinitionNamespace,
    kind: SymbolKind,
    name: str,
    module_path: tuple[str, ...],
    field_path: tuple[str, ...],
) -> str:
    counter_key = (
        kind.value,
        fold_identifier(name),
        "/".join(fold_identifier(segment) for segment in (*module_path, *field_path)),
    )
    ordinal = key_counts.get(counter_key, 0)
    key_counts[counter_key] = ordinal + 1
    return _definition_key(
        owner=unit_key,
        namespace=namespace,
        kind=kind,
        name=name,
        module_path=module_path,
        field_path=field_path,
        ordinal=ordinal,
    )


def _definition_key(
    *,
    owner: str,
    namespace: DefinitionNamespace,
    kind: SymbolKind,
    name: str,
    module_path: tuple[str, ...],
    field_path: tuple[str, ...],
    ordinal: int,
) -> str:
    module_key = "/".join(fold_identifier(segment) for segment in module_path)
    field_key = "/".join(fold_identifier(segment) for segment in field_path)
    declaration = f"{kind.value}:{fold_identifier(name)}"
    return "|".join((owner, namespace.value, declaration, module_key, field_key, str(ordinal)))


def _modifiers(variable: Variable) -> tuple[str, ...]:
    return variable_modifiers(variable)


def _variable_segments(name: str, segments: Sequence[IdentifierSegment]) -> tuple[IdentifierSegment, ...]:
    parsed = tuple(segment for segment in segments if segment.spelling)
    if parsed:
        return parsed
    return tuple(segment for segment in parse_identifier_segments(name) if segment.spelling)


def _parse_index_family(value: IndexFamily | str) -> IndexFamily:
    if isinstance(value, IndexFamily):
        return value
    try:
        return IndexFamily(value)
    except ValueError:
        folded = value.casefold()
        for member in IndexFamily:
            if member.name.casefold() == folded or member.value.casefold() == folded:
                return member
        raise ValueError(f"unknown index family {value!r}") from None


def _parse_access_role(value: AccessRole | str) -> AccessRole:
    if isinstance(value, AccessRole):
        return value
    try:
        return AccessRole(value)
    except ValueError:
        folded = value.casefold()
        for member in AccessRole:
            if member.name.casefold() == folded:
                return member
        raise ValueError(f"unknown access role {value!r}") from None


def _column_in_span(span: SourceSpan, column: int) -> bool:
    length = max(1, span.end - span.start)
    return span.column <= column < span.column + length


def _parse_query_limit(limit: int | None) -> int | None:
    if limit is None:
        return None
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    return limit


@dataclass(frozen=True, slots=True)
class _SpanEntry[T]:
    item: T
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class _SourceLocationIndex[T]:
    lines: tuple[int, ...]
    by_line: Mapping[int, tuple[_SpanEntry[T], ...]]

    def at(
        self,
        line: int,
        column: int | None,
        limit: int | None,
    ) -> tuple[T, ...]:
        position = bisect_left(self.lines, line)
        if position >= len(self.lines) or self.lines[position] != line:
            return ()
        entries = self.by_line[line]
        if column is None:
            matches = tuple(entry.item for entry in entries)
        else:
            matches = tuple(entry.item for entry in entries if _column_in_span(entry.span, column))
        return matches if limit is None else matches[:limit]


class _LocationIndex[T]:
    __slots__ = ("_by_source",)

    def __init__(self, by_source: Mapping[str, _SourceLocationIndex[T]] | None = None) -> None:
        self._by_source = MappingProxyType({} if by_source is None else dict(by_source))

    def at(
        self,
        source: str,
        line: int,
        column: int | None,
        limit: int | None,
    ) -> tuple[T, ...]:
        index = self._by_source.get(source)
        if index is None:
            return ()
        return index.at(line, column, limit)


def _build_location_index[T](
    items: Sequence[T],
    *,
    source_of: Callable[[T], str],
    span_of: Callable[[T], SourceSpan | None],
) -> _LocationIndex[T]:
    grouped: dict[str, dict[int, list[_SpanEntry[T]]]] = {}
    for item in items:
        span = span_of(item)
        if span is None:
            continue
        grouped.setdefault(source_of(item), {}).setdefault(span.line, []).append(_SpanEntry(item, span))
    by_source: dict[str, _SourceLocationIndex[T]] = {}
    for source, lines in grouped.items():
        by_source[source] = _SourceLocationIndex(
            lines=tuple(sorted(lines)),
            by_line={line: tuple(entries) for line, entries in lines.items()},
        )
    return _LocationIndex(by_source)


@dataclass(frozen=True, slots=True)
class _DefinitionSuffixIndex:
    definitions: tuple[ResolvedDefinition, ...]
    name_keys: tuple[str, ...]
    name_entries: Mapping[str, tuple[int, ...]]
    path_keys: tuple[str, ...]
    path_entries: Mapping[str, tuple[int, ...]]

    @classmethod
    def build(cls, definitions: Sequence[ResolvedDefinition]) -> _DefinitionSuffixIndex:
        ordered = tuple(definitions)
        names: dict[str, list[int]] = {}
        paths: dict[str, list[int]] = {}
        for position, definition in enumerate(ordered):
            names.setdefault(fold_identifier(definition.name)[::-1], []).append(position)
            paths.setdefault(fold_identifier(definition.display_path)[::-1], []).append(position)
        return cls(
            definitions=ordered,
            name_keys=tuple(sorted(names)),
            name_entries={key: tuple(value) for key, value in names.items()},
            path_keys=tuple(sorted(paths)),
            path_entries={key: tuple(value) for key, value in paths.items()},
        )

    def matching(
        self,
        folded_suffix: str,
        kind: SymbolKind | None,
        limit: int | None,
    ) -> tuple[ResolvedDefinition, ...]:
        prefix = folded_suffix[::-1]
        matched: set[int] = set()
        for keys, entries in ((self.name_keys, self.name_entries), (self.path_keys, self.path_entries)):
            position = bisect_left(keys, prefix)
            while position < len(keys) and keys[position].startswith(prefix):
                matched.update(entries[keys[position]])
                position += 1
        result = tuple(
            self.definitions[position]
            for position in sorted(matched)
            if kind is None or self.definitions[position].kind is kind
        )
        return result if limit is None else result[:limit]


@dataclass(frozen=True, slots=True)
class _DefinitionQueryIndex:
    definitions: tuple[ResolvedDefinition, ...]
    by_name: Mapping[str, tuple[ResolvedDefinition, ...]]
    suffix: _DefinitionSuffixIndex
    locations: _LocationIndex[ResolvedDefinition]

    @classmethod
    def build(cls, definitions: Sequence[ResolvedDefinition]) -> _DefinitionQueryIndex:
        ordered = tuple(definitions)
        grouped: dict[str, list[ResolvedDefinition]] = {}
        for definition in ordered:
            grouped.setdefault(fold_identifier(definition.name), []).append(definition)
        return cls(
            definitions=ordered,
            by_name={key: tuple(value) for key, value in grouped.items()},
            suffix=_DefinitionSuffixIndex.build(ordered),
            locations=_build_location_index(
                ordered,
                source_of=lambda definition: definition.source,
                span_of=lambda definition: definition.span,
            ),
        )


def _new_record_children() -> list[_TreeRecord]:
    return []


@dataclass(slots=True)
class _TreeRecord:
    kind: ModuleNodeKind
    name: str
    path: tuple[str, ...]
    owner: str
    origin: str
    node_id: int | None
    parent: _TreeRecord | None
    children: list[_TreeRecord] = field(default_factory=_new_record_children)
    definition_key: str | None = None
    target_key: str | None = None


@dataclass(slots=True)
class _RawReference:
    unit_key: str
    mapping_key: str
    kind: SymbolKind
    text: str
    span: SourceSpan | None
    state: str | None
    module_path: tuple[str, ...]
    origin: ReferenceOrigin
    ref: VarRef | None = None
    scope: Scope | None = None
    global_start_scope: Scope | None = None
    target_name: str | None = None
    namespace: DefinitionNamespace | None = None
    tree_record: _TreeRecord | None = None
    mapping_target: bool = False
    access_role: AccessRole = AccessRole.READ
    access_mode: AccessMode | None = None


@dataclass(slots=True)
class _RawCall:
    unit_key: str
    mapping_key: str
    call: FuncCall
    scope: Scope | None
    module_path: tuple[str, ...]
    origin: ReferenceOrigin


@dataclass(frozen=True, slots=True)
class _UnitDeclarationKeys:
    """Definition keys computed from a unit's declarations without a full context."""

    node_keys: Mapping[int, str]
    location_keys: Mapping[tuple[tuple[str, ...], str], str]


class _DeclarationKeyCollector:
    """Collect one unit's declaration keys without building a full unit context."""

    def __init__(self, unit_key: str, program: SattLineProgram) -> None:
        self._unit_key = unit_key
        self._program = program
        self._key_counts: dict[tuple[str, str, str], int] = {}
        self._node_keys: dict[int, str] = {}
        self._location_keys: dict[tuple[tuple[str, ...], str], str] = {}
        self._record_paths: dict[int, tuple[str, ...]] = {id(program.code): (program.name,)}
        self._record_kinds: dict[int, ModuleNodeKind] = {id(program.code): ModuleNodeKind.ROOT}
        self._parameter_ids: set[int] = set()
        self._defined_nodes: set[int] = set()
        self._generated_seen: set[tuple[tuple[str, ...], str]] = set()

    def collect(self) -> _UnitDeclarationKeys:
        self._node_keys[id(self._program.code)] = self._define_key(
            namespace=DefinitionNamespace.PROGRAM,
            kind=SymbolKind.PROGRAM,
            name=self._program.name,
            module_path=(self._program.name,),
            field_path=(),
        )
        for event in walk(self._program.code, prune=_prune_declaration_walk):
            self._visit(event)
        return _UnitDeclarationKeys(node_keys=self._node_keys, location_keys=self._location_keys)

    def _define_key(
        self,
        *,
        namespace: DefinitionNamespace,
        kind: SymbolKind,
        name: str,
        module_path: tuple[str, ...],
        field_path: tuple[str, ...],
    ) -> str:
        return _allocate_definition_key(
            self._unit_key,
            self._key_counts,
            namespace=namespace,
            kind=kind,
            name=name,
            module_path=module_path,
            field_path=field_path,
        )

    def _nearest_record(self, parents: Sequence[object]) -> tuple[tuple[str, ...], ModuleNodeKind]:
        for parent in reversed(parents):
            path = self._record_paths.get(id(parent))
            if path is not None:
                return path, self._record_kinds[id(parent)]
        return (self._program.name,), ModuleNodeKind.ROOT

    def _record_container(self, node: object, path: tuple[str, ...], kind: ModuleNodeKind) -> None:
        self._record_paths[id(node)] = path
        self._record_kinds[id(node)] = kind

    def _visit(self, event: WalkEvent) -> None:
        node = event.node
        if isinstance(node, BasePicture):
            self._parameter_ids.update(id(parameter) for parameter in node.moduleparameters)
        elif isinstance(node, (SingleModule, FrameModule)):
            self._visit_module(node, tuple(event.parents))
        elif isinstance(node, ModuleTypeDef):
            self._visit_moduletype(node, tuple(event.parents))
        elif isinstance(node, DataType):
            self._visit_datatype(node, tuple(event.parents))
        elif isinstance(node, Variable):
            self._visit_variable(node, event, tuple(event.parents))
        elif isinstance(node, ModuleCode):
            self._visit_modulecode(node, tuple(event.parents))

    def _visit_module(self, node: SingleModule | FrameModule, parents: tuple[object, ...]) -> None:
        if id(node) in self._record_paths:
            return
        parent_path, _parent_kind = self._nearest_record(parents)
        kind = ModuleNodeKind.MODULE if isinstance(node, SingleModule) else ModuleNodeKind.FRAME
        self._record_container(node, (*parent_path, node.header.name), kind)
        self._parameter_ids.update(id(parameter) for parameter in node.moduleparameters)

    def _visit_moduletype(self, node: ModuleTypeDef, parents: tuple[object, ...]) -> None:
        if id(node) in self._record_paths:
            return
        parent_path, _parent_kind = self._nearest_record(parents)
        path = (*parent_path, f"TypeDef:{node.name}")
        key = self._define_key(
            namespace=DefinitionNamespace.MODULETYPE,
            kind=SymbolKind.MODULETYPE,
            name=node.name,
            module_path=path,
            field_path=(),
        )
        self._node_keys.setdefault(id(node), key)
        self._record_container(node, path, ModuleNodeKind.MODULE_TYPE)
        self._parameter_ids.update(id(parameter) for parameter in node.moduleparameters)

    def _visit_datatype(self, node: DataType, parents: tuple[object, ...]) -> None:
        if id(node) in self._record_paths:
            return
        parent_path, _parent_kind = self._nearest_record(parents)
        path = (*parent_path, f"TypeDef:{node.name}")
        key = self._define_key(
            namespace=DefinitionNamespace.DATATYPE,
            kind=SymbolKind.DATATYPE,
            name=node.name,
            module_path=path,
            field_path=(),
        )
        self._node_keys.setdefault(id(node), key)
        self._record_container(node, path, ModuleNodeKind.RECORD)

    def _visit_variable(self, node: Variable, event: WalkEvent, parents: tuple[object, ...]) -> None:
        if id(node) in self._defined_nodes:
            return
        self._defined_nodes.add(id(node))
        parent_path, parent_kind = self._nearest_record(parents)
        is_field = parent_kind is ModuleNodeKind.RECORD
        if is_field:
            namespace = DefinitionNamespace.FIELD
            kind = SymbolKind.FIELD
            field_path: tuple[str, ...] = (node.name,)
        else:
            is_parameter = id(node) in self._parameter_ids or event.field == "moduleparameters"
            namespace = DefinitionNamespace.PARAMETER if is_parameter else DefinitionNamespace.VARIABLE
            kind = SymbolKind.PARAMETER if is_parameter else SymbolKind.VARIABLE
            field_path = ()
        key = self._define_key(
            namespace=namespace,
            kind=kind,
            name=node.name,
            module_path=parent_path,
            field_path=field_path,
        )
        self._node_keys.setdefault(id(node), key)
        if not is_field:
            self._location_keys.setdefault((parent_path, fold_identifier(node.name)), key)

    def _visit_modulecode(self, node: ModuleCode, parents: tuple[object, ...]) -> None:
        owner_path: tuple[str, ...] | None = None
        for candidate in reversed(parents):
            if isinstance(candidate, (BasePicture, SingleModule, ModuleTypeDef)):
                path = self._record_paths.get(id(candidate))
                if path is not None:
                    owner_path = path
                    break
        if owner_path is None:
            owner_path, _parent_kind = self._nearest_record(parents)
        for declaration in collect_sequence_declarations(node):
            folded = fold_identifier(declaration.name)
            generated_key = (owner_path, folded)
            if generated_key in self._generated_seen:
                continue
            self._generated_seen.add(generated_key)
            key = self._define_key(
                namespace=DefinitionNamespace.VARIABLE,
                kind=SymbolKind.VARIABLE,
                name=declaration.name,
                module_path=owner_path,
                field_path=(),
            )
            self._location_keys.setdefault(generated_key, key)


@dataclass(slots=True)
class _UnitContext:
    unit_key: str
    mapping_key: str
    program: SattLineProgram
    file: str
    library: str | None
    source: str
    builder: ScopeBuilder
    type_graph: TypeGraph
    root: _TreeRecord
    records_by_id: dict[int, _TreeRecord] = field(default_factory=dict[int, _TreeRecord])
    tree_records: list[_TreeRecord] = field(default_factory=list[_TreeRecord])
    scope_paths: dict[int, tuple[str, ...]] = field(default_factory=dict[int, tuple[str, ...]])
    parameter_ids: set[int] = field(default_factory=set[int])
    defined_nodes: set[int] = field(default_factory=set[int])
    generated_seen: set[tuple[tuple[str, ...], str]] = field(default_factory=set[tuple[tuple[str, ...], str]])
    key_counts: dict[tuple[str, str, str], int] = field(default_factory=dict[tuple[str, str, str], int])
    raw_references: list[_RawReference] = field(default_factory=list[_RawReference])
    raw_calls: list[_RawCall] = field(default_factory=list[_RawCall])
    definitions: list[ResolvedDefinition] = field(default_factory=list[ResolvedDefinition])
    graphics_source: str | None = None
    graphics_file: str | None = None
    graphics_library: str | None = None


class _LazyDefinitionNodeKeys(Mapping[int, str]):
    """Node-id declaration keys that resolve lazy owners through callbacks."""

    def __init__(
        self,
        *,
        lookup: Callable[[int], str | None],
        node_keys: Callable[[], Mapping[int, str]],
    ) -> None:
        self._lookup = lookup
        self._node_keys = node_keys

    def __getitem__(self, key: int) -> str:
        value = self._lookup(key)
        if value is None:
            raise KeyError(key)
        return value

    def __iter__(self) -> Iterator[int]:
        return iter(self._node_keys())

    def __len__(self) -> int:
        return len(self._node_keys())


class TargetView:
    """Ordered, target-visible definition lookup for one unit.

    The view implements the Wave 3 scope-builder protocol through
    :meth:`lookup_datatype` and :meth:`lookup_moduletype`. Selection uses the
    index's shared ``DefinitionResolver`` pair in the target unit's effective
    direct dependency order; the transitive loading closure never grants
    visibility. The view also exposes resolved target-visible definitions and
    the ordered merge view over the target and its directly visible owners.
    """

    def __init__(
        self,
        *,
        unit_key: str,
        unit_name: str,
        mapping_key: str,
        datatype_resolver: DefinitionResolver[DataType],
        moduletype_resolver: DefinitionResolver[ModuleTypeDef],
        merge_view: Callable[[str], OrderedMergeView],
        owner_details: Mapping[str, tuple[str, str | None]],
    ) -> None:
        self._unit_key = unit_key
        self._unit_name = unit_name
        self._mapping_key = mapping_key
        self._datatype_resolver = datatype_resolver
        self._moduletype_resolver = moduletype_resolver
        self._merge_view = merge_view
        self._owner_details = owner_details

    @property
    def unit(self) -> str:
        """The stable unit identity key of this view."""
        return self._unit_key

    @property
    def unit_name(self) -> str:
        """The display name of the target unit."""
        return self._unit_name

    def lookup_datatype(self, name: str) -> DataType | None:
        """Selected record datatype visible to the target, or ``None``."""
        selection = self._datatype_resolver.select(
            self._mapping_key,
            name,
            namespace=DefinitionNamespace.DATATYPE,
        )
        if not selection.found or selection.definition is None:
            return None
        return selection.definition

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None:
        """Selected module type visible to the target, or ``None``."""
        lookup = self.lookup_moduletype_origin(name)
        return None if lookup is None else lookup.moduletype

    def lookup_moduletype_origin(self, name: str) -> ModuleTypeLookup | None:
        """Selected module type with its defining unit and library."""
        selection = self._moduletype_resolver.select(
            self._mapping_key,
            name,
            namespace=DefinitionNamespace.MODULETYPE,
        )
        if not selection.found or selection.definition is None:
            return None
        selected_mapping = self._mapping_key if selection.owner is None else selection.owner
        owner, library = self._owner_details.get(selected_mapping, (None, None))
        return ModuleTypeLookup(
            requested_name=name,
            moduletype=selection.definition,
            source="target_view",
            owner=owner,
            library=library,
        )

    @property
    def datatypes(self) -> tuple[DataType, ...]:
        """Selected visible record datatype definitions, name sorted."""
        return tuple(
            definition for _owner, definition in self._datatype_resolver.selected_definitions(self._mapping_key)
        )

    @property
    def moduletypes(self) -> tuple[ModuleTypeDef, ...]:
        """Selected visible module-type definitions, name sorted."""
        return tuple(
            definition for _owner, definition in self._moduletype_resolver.selected_definitions(self._mapping_key)
        )

    @property
    def merge_view(self) -> OrderedMergeView:
        """The ordered merge view for this target unit."""
        return self._merge_view(self._unit_key)

    @property
    def visible_definitions(self) -> tuple[ResolvedDefinition, ...]:
        """Winning resolved definitions visible to this target."""
        return self.merge_view.selected


class ProjectIndex:
    """Resolved definitions, references, calls, target views, and module trees.

    Build it from the project's immutable program snapshot;
    :attr:`SattLineProject.index` constructs it once. Queries compare names with
    :func:`sattline_parser.names.fold_identifier` and return stable tuples
    sorted by unit key and source offset, then the stable declaration key.
    """

    def __init__(
        self,
        programs: Mapping[str, SattLineProgram],
        *,
        resolve_spelling: Callable[[str], str | None] | None = None,
    ) -> None:
        self._programs = dict(programs)
        ordered = sorted(
            self._programs.items(),
            key=lambda item: (UnitIdentity.of(item[1].name).key, item[0], item[1].name),
        )
        self._initialize_unit_maps(ordered)
        self._initialize_resolvers(resolve_spelling)
        self._initialize_lazy_state(ordered)

    def _initialize_unit_maps(self, ordered: Sequence[tuple[str, SattLineProgram]]) -> None:
        self._unit_by_mapping: dict[str, str] = {}
        self._mapping_by_unit: dict[str, str] = {}
        self._program_by_unit: dict[str, SattLineProgram] = {}
        self._unit_by_folded: dict[str, str] = {}
        self._public_owners_by_key: dict[OwnerKey, RecordOwner] = {}
        self._owner_details_by_mapping: dict[str, tuple[str, str | None]] = {}
        for mapping_key, program in ordered:
            unit_key = UnitIdentity.of(program.name).key
            if unit_key in self._program_by_unit:
                unit_key = f"{unit_key}\x00{mapping_key}"
            library = program_library_name(program)
            self._unit_by_mapping[mapping_key] = unit_key
            self._mapping_by_unit[unit_key] = mapping_key
            self._program_by_unit[unit_key] = program
            self._unit_by_folded.setdefault(fold_identifier(unit_key), unit_key)
            self._unit_by_folded.setdefault(fold_identifier(program.name), unit_key)
            self._owner_details_by_mapping[mapping_key] = (unit_key, library)
            self._public_owners_by_key[_project_owner_key(mapping_key)] = RecordOwner(
                unit=unit_key,
                library=library,
                kind=RecordOwnerKind.UNIT,
            )
        canonical_units: dict[str, list[str]] = {}
        for unit_key, program in self._program_by_unit.items():
            canonical_units.setdefault(program.identity.key, []).append(unit_key)
        self._unit_key_by_canonical: dict[str, str] = {
            canonical: units[0] for canonical, units in canonical_units.items() if len(units) == 1
        }

    def _initialize_resolvers(self, resolve_spelling: Callable[[str], str | None] | None) -> None:
        self._merge_view_cache: dict[str, OrderedMergeView] = {}
        self._loading_closure_cache: dict[str, frozenset[str]] = {}
        self._definition_suffix_cache: dict[tuple[str, SymbolKind | None], tuple[ResolvedDefinition, ...]] = {}
        self._dependency_entries = dependency_entries_from_programs(
            self._programs,
            resolve_spelling=resolve_spelling,
        )
        self._lookup_dependencies = {key: tuple(owners) for key, owners in self._dependency_entries.items()}
        self._datatype_resolver: DefinitionResolver[DataType] = datatype_resolver(
            self._programs,
            self._lookup_dependencies,
            dependency_entries=self._dependency_entries,
        )
        self._moduletype_resolver: DefinitionResolver[ModuleTypeDef] = moduletype_resolver(
            self._programs,
            self._lookup_dependencies,
            dependency_entries=self._dependency_entries,
        )

    def _initialize_lazy_state(self, ordered: Sequence[tuple[str, SattLineProgram]]) -> None:
        self._target_views: dict[str, TargetView] = {}
        for mapping_key, program in ordered:
            unit_key = self._unit_by_mapping[mapping_key]
            self._target_views[unit_key] = TargetView(
                unit_key=unit_key,
                unit_name=program.name,
                mapping_key=mapping_key,
                datatype_resolver=self._datatype_resolver,
                moduletype_resolver=self._moduletype_resolver,
                merge_view=self.ordered_merge_view,
                owner_details=self._owner_details_by_mapping,
            )
        self._contexts: dict[str, _UnitContext] = {}
        self._scoped_storage_cache: dict[tuple[str | None, StorageExpansionScope], StorageExpansion] = {}
        self._instance_scopes_cache: dict[
            tuple[str | None, StorageExpansionScope | None],
            ConcreteInstanceScopes,
        ] = {}
        self._init_type_graph_caches()
        self._ordered_unit_keys: tuple[str, ...] = tuple(
            self._unit_by_mapping[mapping_key] for mapping_key, _program in ordered
        )
        self._init_per_unit_state()
        self._init_family_state()
        self._module_trees: dict[str, ModuleTree] = {}
        self._unit_semantic_sites: dict[str, tuple[SemanticCallSite, ...]] = {}
        self._semantic_units: dict[str, SemanticUnitContext] = {}
        self._semantic_facts = SemanticFacts()
        self._semantic_facts_by_unit: dict[str, SemanticFacts] = {}
        self._storage_expansion_cache: dict[str, StorageExpansion] = {}
        self._full_storage_expansion: StorageExpansion | None = None
        self._definitions_built = False
        self._definitions_finalized = False
        self._definitions_dirty = False
        self._references_built = False
        self._calls_built = False
        self._module_trees_built = False
        self._accesses_built = False
        self._semantic_facts_built = False
        self._initialize_source_state(ordered)

    def _init_family_state(self) -> None:
        self._definitions_by_key: dict[str, ResolvedDefinition] = {}
        self._definitions_by_node_id: dict[int, str] = {}
        self._definitions_by_location: dict[tuple[str, tuple[str, ...], str], str] = {}
        self._definitions_list: list[ResolvedDefinition] = []
        self._definitions: tuple[ResolvedDefinition, ...] = ()
        self._definition_query_index = _DefinitionQueryIndex.build(())
        self._references: tuple[ResolvedReference, ...] = ()
        self._calls: tuple[ResolvedCall, ...] = ()
        self._accesses: tuple[ResolvedAccess, ...] = ()

    def _initialize_source_state(self, ordered: Sequence[tuple[str, SattLineProgram]]) -> None:
        self._source_aliases: dict[str, str] = {}
        self._canonical_sources: dict[str, str] = {}
        self._source_units: dict[str, tuple[str, ...]] = {}
        self._reverse_dependency_units: dict[str, tuple[str, ...]] = {}
        self._reference_candidate_units_cache: dict[str, tuple[str, ...]] = {}
        for mapping_key, program in ordered:
            self._register_program_aliases(mapping_key, program)
        for source in self._source_aliases.values():
            self._canonical_sources.setdefault(_normalize_file_key(source), source)
        self._initialize_source_unit_maps()

    def _initialize_source_unit_maps(self) -> None:
        source_groups: dict[str, list[str]] = {}
        for unit_key in self._ordered_unit_keys:
            program = self._program_by_unit[unit_key]
            source = program_ownership(program)[2]
            sources = {source}
            if program.graphics is not None:
                origin = self._graphics_origin(program)
                if origin is not None:
                    sources.add(origin[0])
            for candidate in sources:
                source_groups.setdefault(candidate, []).append(unit_key)
        self._source_units = {source: tuple(sorted(units)) for source, units in source_groups.items()}
        reverse_dependencies: dict[str, set[str]] = {}
        for mapping_key, dependency_mappings in self._lookup_dependencies.items():
            unit_key = self._unit_by_mapping[mapping_key]
            for dependency_mapping in dependency_mappings:
                dependency_unit = self._unit_by_mapping[dependency_mapping]
                reverse_dependencies.setdefault(dependency_unit, set()).add(unit_key)
        self._reverse_dependency_units = {
            unit_key: tuple(sorted(dependents)) for unit_key, dependents in reverse_dependencies.items()
        }

    def _init_per_unit_state(self) -> None:
        self._unit_definitions: dict[str, tuple[ResolvedDefinition, ...]] = {}
        self._unit_references: dict[str, tuple[ResolvedReference, ...]] = {}
        self._unit_calls: dict[str, tuple[ResolvedCall, ...]] = {}
        self._unit_accesses: dict[str, tuple[ResolvedAccess, ...]] = {}
        self._access_derivation_count = 0
        self._unit_definition_query_indexes: dict[str, _DefinitionQueryIndex] = {}
        self._unit_reference_location_indexes: dict[str, _LocationIndex[ResolvedReference]] = {}
        self._unit_access_location_indexes: dict[str, _LocationIndex[ResolvedAccess]] = {}
        self._declaration_owner_by_node_id: dict[int, str] = {}
        self._definition_node_keys = _LazyDefinitionNodeKeys(
            lookup=self._lookup_definition_node_key,
            node_keys=lambda: self._definitions_by_node_id,
        )

    def _lookup_definition_node_key(self, node_id: int) -> str | None:
        value = self._definitions_by_node_id.get(node_id)
        if value is not None:
            return value
        owner_mapping = self._declaration_owner_by_node_id.get(node_id)
        if owner_mapping is None:
            return None
        owner_unit = self._unit_by_mapping.get(owner_mapping)
        if owner_unit is None:
            return None
        return self._unit_declaration_keys(owner_unit).node_keys.get(node_id)

    def _register_program_aliases(self, mapping_key: str, program: SattLineProgram) -> None:
        unit_key = self._unit_by_mapping[mapping_key]
        file, library, source = program_ownership(program)
        stem = Path(file).stem
        for alias in (source, file, stem, program.name, unit_key, mapping_key):
            self._register_alias(alias, source)
        if library:
            for alias in (f"{library}/{file}", f"{library}/{stem}", f"{library}/{program.name}"):
                self._register_alias(alias, source)
        self._register_alias(file, source)
        if program.graphics is None:
            return
        origin = self._graphics_origin(program)
        if origin is None:
            return
        graphics_source, graphics_file, graphics_library = origin
        for alias in (graphics_source, graphics_file, Path(graphics_file).stem):
            self._register_alias(alias, graphics_source)
        if graphics_library:
            self._register_alias(f"{graphics_library}/{graphics_file}", graphics_source)

    def ensure_family(self, family: IndexFamily | str, *, unit: str | None = None) -> None:
        """Build one lazy fact family, optionally scoped to one loaded unit."""
        resolved_family = _parse_index_family(family)
        unit_key = self._optional_unit_key(unit)
        if resolved_family is IndexFamily.DEFINITIONS:
            if unit_key is None:
                self._ensure_definitions()
                self._ensure_references()
            else:
                self._ensure_unit_context(unit_key)
        elif resolved_family is IndexFamily.REFERENCES:
            if unit_key is None:
                self._ensure_references()
            else:
                self._ensure_unit_references(unit_key)
        elif resolved_family is IndexFamily.CALLS:
            if unit_key is None:
                self._ensure_calls()
            else:
                self._ensure_unit_calls(unit_key)
        elif resolved_family is IndexFamily.MODULE_TREES:
            if unit_key is None:
                self._ensure_module_trees()
            else:
                self._ensure_unit_module_tree(unit_key)
        elif resolved_family is IndexFamily.ACCESSES:
            if unit_key is None:
                self._ensure_accesses()
            else:
                self._ensure_unit_accesses(unit_key)
        elif resolved_family is IndexFamily.STORAGE:
            if unit_key is None:
                self._ensure_storage()
            else:
                self._ensure_scoped_storage(unit_key)
        elif resolved_family is IndexFamily.SEMANTIC_FACTS:
            if unit_key is None:
                self._ensure_semantic_facts()
            else:
                self._semantic_facts_scoped(unit_key, budget=None)
        else:
            if unit_key is None:
                self._ensure_storage()
            else:
                self._ensure_scoped_storage(unit_key)

    def _register_datatype_declaration_owner(self, datatype: DataType, owner_mapping: str) -> None:
        self._declaration_owner_by_node_id.setdefault(id(datatype), owner_mapping)
        for field_variable in datatype.var_list:
            self._declaration_owner_by_node_id.setdefault(id(field_variable), owner_mapping)

    def _register_moduletype_declaration_owner(self, moduletype: ModuleTypeDef, owner_mapping: str) -> None:
        self._declaration_owner_by_node_id.setdefault(id(moduletype), owner_mapping)
        for variable in (*moduletype.moduleparameters, *moduletype.localvariables):
            self._declaration_owner_by_node_id.setdefault(id(variable), owner_mapping)

    def _ensure_unit_type_graph(self, unit_key: str) -> TypeGraph:
        existing = self._type_graphs.get(unit_key)
        if existing is not None:
            return existing
        mapping_key = self._mapping_by_unit[unit_key]
        program = self._program_by_unit[unit_key]
        selected_datatypes = tuple(
            (owner, definition)
            for owner, definition in self._datatype_resolver.selected_definitions(mapping_key)
            if owner is not None and owner != mapping_key
        )
        local_datatypes, local_moduletypes = unit_declarations(program.code)
        for datatype in local_datatypes:
            self._register_datatype_declaration_owner(datatype, mapping_key)
        for moduletype in local_moduletypes:
            self._register_moduletype_declaration_owner(moduletype, mapping_key)
        owner_by_id: dict[int, OwnerKey] = {
            id(datatype): _project_owner_key(mapping_key) for datatype in local_datatypes
        }
        fallback_datatypes: list[DataType] = []
        for selected_owner, definition in selected_datatypes:
            owner_by_id[id(definition)] = _project_owner_key(selected_owner)
            self._register_datatype_declaration_owner(definition, selected_owner)
            fallback_datatypes.append(definition)
        type_graph = TypeGraph.from_datatypes(
            local_datatypes,
            fallback=fallback_datatypes,
            owner_of=_datatype_owner_lookup(owner_by_id),
            record_resolver=self._project_record_resolver,
            extra_owners=(_project_owner_key(mapping_key),),
            public_owners=self._public_owners_by_key,
        )
        self._type_graphs[unit_key] = type_graph
        return type_graph

    def _unit_declaration_keys(self, unit_key: str) -> _UnitDeclarationKeys:
        cached = self._declaration_keys_cache.get(unit_key)
        if cached is not None:
            return cached
        mapping_key = self._mapping_by_unit[unit_key]
        result = _DeclarationKeyCollector(unit_key, self._program_by_unit[unit_key]).collect()
        self._declaration_keys_cache[unit_key] = result
        for node_id in result.node_keys:
            self._declaration_owner_by_node_id.setdefault(node_id, mapping_key)
        return result

    def _ensure_unit_context(self, unit_key: str) -> _UnitContext:
        existing = self._contexts.get(unit_key)
        if existing is not None:
            return existing
        mapping_key = self._mapping_by_unit[unit_key]
        program = self._program_by_unit[unit_key]
        file, library, source = program_ownership(program)
        view = self._target_views[unit_key]
        builder = ScopeBuilder(program.code, target_view=view, owner=unit_key)
        root_scope = builder.build()
        type_graph = self._ensure_unit_type_graph(unit_key)
        root = _TreeRecord(
            kind=ModuleNodeKind.ROOT,
            name=program.name,
            path=(program.name,),
            owner=unit_key,
            origin=source,
            node_id=id(program.code),
            parent=None,
        )
        ctx = _UnitContext(
            unit_key=unit_key,
            mapping_key=mapping_key,
            program=program,
            file=file,
            library=library,
            source=source,
            builder=builder,
            type_graph=type_graph,
            root=root,
        )
        self._semantic_units[unit_key] = SemanticUnitContext(
            owner=unit_key,
            program=program.name,
            file=file,
            library=library,
            source=source,
            type_graph=type_graph,
            program_code=program.code,
        )
        ctx.records_by_id[id(program.code)] = root
        ctx.tree_records.append(root)
        ctx.scope_paths[id(root_scope)] = root.path
        self._contexts[unit_key] = ctx
        program_definition = self._define(
            ctx,
            namespace=DefinitionNamespace.PROGRAM,
            kind=SymbolKind.PROGRAM,
            name=program.name,
            module_path=root.path,
            field_path=(),
            display_path=program.name,
            span=program.code.header.declaration_span,
            datatype=None,
            initializer=None,
            modifiers=(),
            node_id=id(program.code),
        )
        root.definition_key = program_definition.key
        self._walk_program(ctx)
        self._collect_graphics(ctx)
        self._unit_definitions[unit_key] = tuple(
            sorted(ctx.definitions, key=lambda definition: (definition.owner, definition.offset, definition.key))
        )
        return ctx

    def _ensure_definitions(self) -> None:
        if not self._definitions_built:
            for unit_key in self._ordered_unit_keys:
                self._ensure_unit_context(unit_key)
            self._definitions_built = True
            self._finalize_definitions()
        elif self._definitions_dirty:
            self._finalize_definitions()

    def _unit_definitions_for(self, unit_key: str) -> tuple[ResolvedDefinition, ...]:
        cached = self._unit_definitions.get(unit_key)
        if cached is not None:
            return cached
        ctx = self._ensure_unit_context(unit_key)
        result = tuple(
            sorted(ctx.definitions, key=lambda definition: (definition.owner, definition.offset, definition.key))
        )
        self._unit_definitions[unit_key] = result
        self._unit_definition_query_indexes.pop(unit_key, None)
        return result

    def _unit_definition_query_index(self, unit_key: str) -> _DefinitionQueryIndex:
        cached = self._unit_definition_query_indexes.get(unit_key)
        if cached is None:
            cached = _DefinitionQueryIndex.build(self._unit_definitions_for(unit_key))
            self._unit_definition_query_indexes[unit_key] = cached
        return cached

    def _finalize_definitions(self) -> None:
        self._definitions = self._sorted_definitions()
        self._finalize_definition_indexes()
        self._definitions_finalized = True
        self._definitions_dirty = False
        self._definition_suffix_cache.clear()

    def _refresh_definitions_if_finalized(self) -> None:
        if self._definitions_finalized:
            self._definitions_dirty = True

    def _ensure_unit_references(self, unit_key: str) -> tuple[ResolvedReference, ...]:
        cached = self._unit_references.get(unit_key)
        if cached is not None:
            return cached
        ctx = self._ensure_unit_context(unit_key)
        resolved: list[ResolvedReference] = []
        for raw in ctx.raw_references:
            resolved.append(self._resolve_reference(ctx, raw))
        finalized = self._finalize_unit_references(resolved)
        self._unit_references[unit_key] = finalized
        return finalized

    def _ensure_references(self) -> None:
        if self._references_built:
            return
        self._ensure_definitions()
        for unit_key in self._ordered_unit_keys:
            self._ensure_unit_references(unit_key)
        self._references_built = True
        self._finalize_references()
        if self._definitions_dirty:
            self._finalize_definitions()

    def _ensure_unit_calls(self, unit_key: str) -> tuple[ResolvedCall, ...]:
        cached = self._unit_calls.get(unit_key)
        if cached is not None:
            return cached
        ctx = self._ensure_unit_context(unit_key)
        resolved: list[ResolvedCall] = []
        sites: list[SemanticCallSite] = []
        for raw_call in ctx.raw_calls:
            call, site = self._resolve_call(ctx, raw_call)
            resolved.append(call)
            sites.append(site)
        finalized = self._finalize_unit_calls(resolved)
        self._unit_calls[unit_key] = finalized
        self._unit_semantic_sites[unit_key] = tuple(sites)
        return finalized

    def _ensure_calls(self) -> None:
        if self._calls_built:
            return
        self._ensure_definitions()
        for unit_key in self._ordered_unit_keys:
            self._ensure_unit_calls(unit_key)
        self._calls_built = True
        self._finalize_calls()

    def _ensure_unit_module_tree(self, unit_key: str) -> ModuleTree:
        cached = self._module_trees.get(unit_key)
        if cached is not None:
            return cached
        self._ensure_unit_references(unit_key)
        ctx = self._contexts[unit_key]
        tree = self._finalize_tree(ctx)
        self._module_trees[unit_key] = tree
        return tree

    def _ensure_module_trees(self) -> None:
        if self._module_trees_built:
            return
        self._ensure_definitions()
        self._ensure_references()
        self._module_trees_built = True
        for unit_key in self._ordered_unit_keys:
            self._ensure_unit_module_tree(unit_key)

    @staticmethod
    def _access_dedupe_key(access: ResolvedAccess) -> tuple[object, ...]:
        return (
            access.owner,
            access.source,
            access.kind,
            access.text,
            access.span.start if access.span is not None else -1,
            access.span.end if access.span is not None else -1,
            access.state,
            access.module_path,
            access.target_key,
            access.unresolved_reason,
            access.role,
            access.mode,
        )

    @classmethod
    def _accesses_from_references(
        cls,
        references: Sequence[ResolvedReference],
    ) -> tuple[ResolvedAccess, ...]:
        unique_accesses: dict[tuple[object, ...], ResolvedAccess] = {}
        for ref in references:
            access = ResolvedAccess(
                owner=ref.owner,
                program=ref.program,
                source=ref.source,
                file=ref.file,
                library=ref.library,
                module_path=ref.module_path,
                kind=ref.kind,
                text=ref.text,
                state=ref.state,
                role=ref.access_role,
                mode=ref.mode,
                line=ref.line,
                column=ref.column,
                length=ref.length,
                span=ref.span,
                target_key=ref.target_key,
                unresolved_reason=ref.unresolved_reason,
                origin=ref.origin,
            )
            unique_accesses[cls._access_dedupe_key(access)] = access
        return tuple(
            sorted(
                unique_accesses.values(),
                key=lambda access: (
                    access.owner,
                    access.offset,
                    access.target_key or "",
                    access.text,
                    access.source,
                    access.role.value,
                    access.mode.value,
                ),
            )
        )

    def _ensure_unit_accesses(self, unit_key: str) -> tuple[ResolvedAccess, ...]:
        cached = self._unit_accesses.get(unit_key)
        if cached is not None:
            return cached
        references = self._ensure_unit_references(unit_key)
        accesses = self._accesses_from_references(references)
        self._access_derivation_count += 1
        self._unit_accesses[unit_key] = accesses
        return accesses

    def _unit_reference_location_index(self, unit_key: str) -> _LocationIndex[ResolvedReference]:
        cached = self._unit_reference_location_indexes.get(unit_key)
        if cached is None:
            cached = _build_location_index(
                self._ensure_unit_references(unit_key),
                source_of=lambda reference: reference.source,
                span_of=lambda reference: reference.span,
            )
            self._unit_reference_location_indexes[unit_key] = cached
        return cached

    def _unit_access_location_index(self, unit_key: str) -> _LocationIndex[ResolvedAccess]:
        cached = self._unit_access_location_indexes.get(unit_key)
        if cached is None:
            cached = _build_location_index(
                self._ensure_unit_accesses(unit_key),
                source_of=lambda access: access.source,
                span_of=lambda access: access.span,
            )
            self._unit_access_location_indexes[unit_key] = cached
        return cached

    def _reference_candidate_units(self, key: str) -> tuple[str, ...]:
        cached = self._reference_candidate_units_cache.get(key)
        if cached is not None:
            return cached
        owner, separator, _rest = key.partition("|")
        if not separator:
            result: tuple[str, ...] = ()
        elif owner == BUILTIN_DEFINITION_OWNER:
            result = tuple(sorted(self._ordered_unit_keys))
        elif owner not in self._program_by_unit:
            result = ()
        else:
            candidates = {owner}
            pending = [owner]
            while pending:
                current = pending.pop()
                new_dependents = set(self._reverse_dependency_units.get(current, ())) - candidates
                candidates.update(new_dependents)
                pending.extend(new_dependents)
            result = tuple(sorted(candidates))
        self._reference_candidate_units_cache[key] = result
        return result

    def _collect_references(
        self,
        unit_keys: Sequence[str],
        *,
        predicate: Callable[[ResolvedReference], bool],
        limit: int | None = None,
    ) -> tuple[ResolvedReference, ...]:
        collected: list[ResolvedReference] = []
        for unit_key in unit_keys:
            for reference in self._ensure_unit_references(unit_key):
                if not predicate(reference):
                    continue
                collected.append(reference)
                if limit is not None and len(collected) >= limit:
                    return tuple(collected)
        return tuple(collected)

    def _collect_calls(
        self,
        unit_keys: Sequence[str],
        *,
        predicate: Callable[[ResolvedCall], bool],
        limit: int | None = None,
    ) -> tuple[ResolvedCall, ...]:
        collected: list[ResolvedCall] = []
        for unit_key in unit_keys:
            for call in self._ensure_unit_calls(unit_key):
                if not predicate(call):
                    continue
                collected.append(call)
                if limit is not None and len(collected) >= limit:
                    return tuple(collected)
        return tuple(collected)

    def _collect_accesses(
        self,
        unit_keys: Sequence[str],
        *,
        predicate: Callable[[ResolvedAccess], bool],
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        collected: list[ResolvedAccess] = []
        for unit_key in unit_keys:
            for access in self._ensure_unit_accesses(unit_key):
                if not predicate(access):
                    continue
                collected.append(access)
                if limit is not None and len(collected) >= limit:
                    return tuple(collected)
        return tuple(collected)

    def _collect_reference_locations(
        self,
        unit_keys: Sequence[str],
        source: str,
        line: int,
        column: int | None,
        limit: int | None,
    ) -> tuple[ResolvedReference, ...]:
        collected: list[ResolvedReference] = []
        for unit_key in unit_keys:
            remaining = None if limit is None else limit - len(collected)
            matches = self._unit_reference_location_index(unit_key).at(source, line, column, remaining)
            collected.extend(matches)
            if limit is not None and len(collected) >= limit:
                break
        return tuple(collected)

    def _collect_access_locations(
        self,
        unit_keys: Sequence[str],
        source: str,
        line: int,
        column: int | None,
        limit: int | None,
    ) -> tuple[ResolvedAccess, ...]:
        collected: list[ResolvedAccess] = []
        for unit_key in unit_keys:
            remaining = None if limit is None else limit - len(collected)
            matches = self._unit_access_location_index(unit_key).at(source, line, column, remaining)
            collected.extend(matches)
            if limit is not None and len(collected) >= limit:
                break
        return tuple(collected)

    def _finalize_accesses(self) -> None:
        unique_accesses: dict[tuple[object, ...], ResolvedAccess] = {}
        for unit_key in self._ordered_unit_keys:
            for access in self._unit_accesses.get(unit_key, ()):
                unique_accesses[self._access_dedupe_key(access)] = access
        self._accesses = tuple(
            sorted(
                unique_accesses.values(),
                key=lambda access: (
                    access.owner,
                    access.offset,
                    access.target_key or "",
                    access.text,
                    access.source,
                    access.role.value,
                    access.mode.value,
                ),
            )
        )

    def _ensure_accesses(self) -> None:
        if self._accesses_built:
            return
        self._ensure_references()
        for unit_key in self._ordered_unit_keys:
            self._ensure_unit_accesses(unit_key)
        self._accesses_built = True
        self._finalize_accesses()

    def _ensure_storage(self) -> StorageExpansion:
        if self._full_storage_expansion is None:
            expansion = self._build_storage_expansion(targets=None, budget=None)
            self._full_storage_expansion = expansion
            self._storage_inventory = expansion.inventory
        return self._full_storage_expansion

    def _ensure_scoped_storage(self, unit_key: str) -> StorageExpansion:
        cached = self._storage_expansion_cache.get(unit_key)
        if cached is not None:
            return cached
        expansion = self._build_storage_expansion(targets=(unit_key,), budget=None)
        self._storage_expansion_cache[unit_key] = expansion
        return expansion

    def _ensure_semantic_facts(self) -> None:
        if self._semantic_facts_built:
            return
        self._ensure_references()
        self._ensure_calls()
        expansion = self._ensure_storage()
        self._semantic_facts_built = True
        self._semantic_facts = self._compose_semantic_facts(expansion, scope_units=None)

    def _definitions_for_scope(self, scope_units: frozenset[str]) -> tuple[ResolvedDefinition, ...]:
        definitions: list[ResolvedDefinition] = []
        for unit_key in self._ordered_unit_keys:
            if unit_key not in scope_units:
                continue
            context = self._ensure_unit_context(unit_key)
            definitions.extend(context.definitions)
        definitions.extend(self._builtin_field_definitions.values())
        return tuple(sorted(definitions, key=lambda definition: (definition.owner, definition.offset, definition.key)))

    def _compose_semantic_facts(
        self,
        expansion: StorageExpansion,
        *,
        scope_units: frozenset[str] | None,
        definitions: Sequence[ResolvedDefinition] | None = None,
    ) -> SemanticFacts:
        if definitions is None:
            self._ensure_definitions()
            definitions = self._definitions
        instance_sites = build_instance_call_sites(
            expansion,
            definition_key_for_location=self._storage_definition_key,
            definition_key_for_node=self._definition_node_keys,
            definition_lookup=lambda key: self._definitions_by_key.get(key),
        )
        generic_sites = tuple(
            site
            for unit_key in self._ordered_unit_keys
            for site in self._unit_semantic_sites.get(unit_key, ())
            if not _inside_moduletype_call(site.call) and (scope_units is None or site.call.owner in scope_units)
        )
        units = tuple(
            context
            for unit_key, context in sorted(self._semantic_units.items())
            if scope_units is None or unit_key in scope_units
        )
        return build_semantic_facts(
            units=units,
            call_sites=(*generic_sites, *instance_sites),
            definitions=tuple(definitions),
            instance_calls=tuple(site.call for site in instance_sites),
            expanded_code_blocks=tuple(
                (block.owner, block.module_path, block.modulecode) for block in expansion.code_blocks
            ),
        )

    def _semantic_facts_scoped(self, unit_key: str, *, budget: StorageBudget | None) -> SemanticFacts:
        if budget is None:
            cached = self._semantic_facts_by_unit.get(unit_key)
            if cached is not None:
                return cached
        scope_units = self.loading_closure(unit_key)
        scoped_unit_keys = tuple(unit for unit in self._ordered_unit_keys if unit in scope_units)
        for scoped_unit in scoped_unit_keys:
            self._ensure_unit_context(scoped_unit)
        for scoped_unit in scoped_unit_keys:
            self._ensure_unit_references(scoped_unit)
            self._ensure_unit_calls(scoped_unit)
        expansion = self.storage_expansion(unit_key, budget=budget)
        facts = self._compose_semantic_facts(
            expansion,
            scope_units=scope_units,
            definitions=self._definitions_for_scope(scope_units),
        )
        if budget is None:
            self._semantic_facts_by_unit[unit_key] = facts
        return facts

    @staticmethod
    def _finalize_unit_references(references: Sequence[ResolvedReference]) -> tuple[ResolvedReference, ...]:
        unique_references = {
            (
                ref.owner,
                ref.source,
                ref.kind,
                ref.text,
                ref.span.start if ref.span is not None else -1,
                ref.span.end if ref.span is not None else -1,
                ref.state,
                ref.module_path,
                ref.target_key,
                ref.unresolved_reason,
                ref.access_role,
                ref.access_mode,
            ): ref
            for ref in references
        }
        return tuple(
            sorted(
                unique_references.values(),
                key=lambda ref: (
                    ref.owner,
                    ref.offset,
                    ref.target_key or "",
                    ref.text,
                    ref.source,
                ),
            )
        )

    def _finalize_references(self) -> None:
        combined: list[ResolvedReference] = []
        for unit_key in self._ordered_unit_keys:
            combined.extend(self._unit_references.get(unit_key, ()))
        self._references = self._finalize_unit_references(combined)

    @staticmethod
    def _finalize_unit_calls(calls: Sequence[ResolvedCall]) -> tuple[ResolvedCall, ...]:
        unique_calls = {
            (
                call.owner,
                call.source,
                call.name,
                call.span.start if call.span is not None else -1,
                call.span.end if call.span is not None else -1,
                call.module_path,
                call.target,
            ): call
            for call in calls
        }
        return tuple(
            sorted(
                unique_calls.values(),
                key=lambda call: (call.owner, call.offset, call.target or "", call.name, call.source),
            )
        )

    def _finalize_calls(self) -> None:
        combined: list[ResolvedCall] = []
        for unit_key in self._ordered_unit_keys:
            combined.extend(self._unit_calls.get(unit_key, ()))
        self._calls = self._finalize_unit_calls(combined)

    def _finalize_definition_indexes(self) -> None:
        self._definition_query_index = _DefinitionQueryIndex.build(self._definitions)

    def _init_type_graph_caches(self) -> None:
        self._type_graphs: dict[str, TypeGraph] = {}
        self._record_graphs: dict[str, RecordGraph] = {}
        self._scope_graphs: dict[str, ScopeGraph] = {}
        self._record_defs_cache: dict[tuple[OwnerKey, str], RecordDef] = {}
        self._builtin_field_definitions: dict[tuple[str, str], ResolvedDefinition] = {}
        self._storage_inventory = StorageInventory(instances=(), locations=(), unresolved=())
        self._declaration_keys_cache: dict[str, _UnitDeclarationKeys] = {}
        self._moduletype_reachable_cache: dict[str, frozenset[str]] = {}

    def _resolve_unit(self, unit: str) -> str | None:
        if unit in self._program_by_unit:
            return unit
        folded = fold_identifier(unit)
        found = self._unit_by_folded.get(folded)
        if found is not None:
            return found
        return self._unit_by_mapping.get(unit)

    def _register_alias(self, alias: str, canonical: str) -> None:
        self._source_aliases.setdefault(_normalize_file_key(alias), canonical)

    def _moduletype_reachable_unit_keys(self, unit_key: str) -> set[str]:
        """Units whose module-type bodies one expansion of *unit_key* can reach."""
        cached = self._moduletype_reachable_cache.get(unit_key)
        if cached is not None:
            return set(cached)
        mapping_key = self._mapping_by_unit[unit_key]
        needed = {unit_key}
        visited_definitions: set[int] = set()
        pending: list[tuple[str, BasePicture | ModuleTypeDef]] = [(mapping_key, self._program_by_unit[unit_key].code)]
        while pending:
            requester_mapping, container = pending.pop()
            stack: list[SingleModule | FrameModule | ModuleTypeInstance] = list(reversed(container.submodules))
            while stack:
                child = stack.pop()
                if isinstance(child, (SingleModule, FrameModule)):
                    stack.extend(reversed(child.submodules))
                    continue
                selection = self._moduletype_resolver.select(
                    requester_mapping,
                    child.moduletype_name,
                    namespace=DefinitionNamespace.MODULETYPE,
                )
                if not selection.found or selection.definition is None:
                    continue
                definition = selection.definition
                if id(definition) in visited_definitions:
                    continue
                visited_definitions.add(id(definition))
                owner_mapping = selection.owner or requester_mapping
                owner_unit = self._unit_by_mapping.get(owner_mapping)
                if owner_unit is not None:
                    needed.add(owner_unit)
                pending.append((owner_mapping, definition))
        self._moduletype_reachable_cache[unit_key] = frozenset(needed)
        return needed

    def _storage_unit_keys_for_targets(self, targets: Sequence[str]) -> tuple[str, ...]:
        needed: set[str] = set()
        for target in targets:
            unit_key = self._resolve_unit(target)
            if unit_key is None:
                raise ValueError(f"unknown storage expansion target {target!r}")
            needed.update(self._moduletype_reachable_unit_keys(unit_key))
        return tuple(current for current in self._ordered_unit_keys if current in needed)

    def _storage_unit_inputs(self, unit_keys: Sequence[str] | None = None) -> tuple[StorageUnitInput, ...]:
        if unit_keys is None:
            ordered_keys: tuple[str, ...] = self._ordered_unit_keys
        else:
            ordered_keys = tuple(sorted(unit_keys, key=lambda unit_key: (unit_key, self._mapping_by_unit[unit_key])))
        for unit_key in ordered_keys:
            self._ensure_unit_type_graph(unit_key)
            self._unit_declaration_keys(unit_key)
        return tuple(
            StorageUnitInput(
                mapping_key=self._mapping_by_unit[unit_key],
                unit_key=unit_key,
                program=self._program_by_unit[unit_key],
                type_graph=self._type_graphs[unit_key],
            )
            for unit_key in ordered_keys
        )

    def _build_storage_expansion(
        self,
        *,
        targets: Sequence[str] | None,
        budget: StorageBudget | None,
        scope: StorageExpansionScope | None = None,
    ) -> StorageExpansion:
        if targets is None:
            unit_keys: Sequence[str] | None = None
        else:
            unit_keys = self._storage_unit_keys_for_targets(targets)
        return build_storage_expansion(
            self._storage_unit_inputs(unit_keys),
            moduletype_resolver=self._moduletype_resolver,
            definition_key_for_location=self._storage_definition_key,
            definition_key_for_node=self._definition_node_keys,
            targets=targets,
            budget=budget,
            scope=scope,
        )

    def _storage_definition_key(
        self,
        owner: str,
        module_path: tuple[str, ...],
        name: str,
    ) -> str | None:
        folded_name = fold_identifier(name)
        key = self._definitions_by_location.get((owner, module_path, folded_name))
        if key is not None:
            return key
        if owner not in self._program_by_unit:
            return None
        return self._unit_declaration_keys(owner).location_keys.get((module_path, folded_name))

    def _project_record_resolver(self, type_name: str, owner: OwnerKey) -> RecordDef | None:
        """Resolve a record name in the defining unit's project visibility."""
        if owner[0] != "unit" or owner[1] is None:
            return None
        requester = owner[1]
        selection = self._datatype_resolver.select(
            requester,
            type_name,
            namespace=DefinitionNamespace.DATATYPE,
        )
        if not selection.found or selection.definition is None:
            return None
        selected_owner = selection.owner if selection.owner is not None else requester
        self._register_datatype_declaration_owner(selection.definition, selected_owner)
        owner_key = _project_owner_key(selected_owner)
        cache_key = (owner_key, fold_identifier(type_name))
        cached = self._record_defs_cache.get(cache_key)
        if cached is not None:
            return cached
        record = make_record_def(selection.definition, owner_key)
        self._record_defs_cache[cache_key] = record
        return record

    def _builtin_field_definition(
        self,
        record_name: str,
        field_name: str,
        datatype: ScalarDatatype | str,
    ) -> ResolvedDefinition:
        """The lazily registered builtin record-field definition for one field."""
        cache_key = (fold_identifier(record_name), fold_identifier(field_name))
        cached = self._builtin_field_definitions.get(cache_key)
        if cached is not None:
            return cached
        module_path = (record_name, f"TypeDef:{record_name}")
        field_path = (field_name,)
        key = _definition_key(
            owner=BUILTIN_DEFINITION_OWNER,
            namespace=DefinitionNamespace.FIELD,
            kind=SymbolKind.FIELD,
            name=field_name,
            module_path=module_path,
            field_path=field_path,
            ordinal=0,
        )
        definition = ResolvedDefinition(
            key=key,
            owner=BUILTIN_DEFINITION_OWNER,
            program=BUILTIN_DEFINITION_OWNER,
            namespace=DefinitionNamespace.FIELD,
            name=field_name,
            kind=SymbolKind.FIELD,
            datatype=format_datatype(datatype),
            module_path=module_path,
            display_path=".".join((*module_path, field_name)),
            field_path=field_path,
            file=None,
            library=None,
            source=BUILTIN_DEFINITION_OWNER,
            span=None,
            initializer=None,
            modifiers=(),
        )
        self._definitions_list.append(definition)
        self._definitions_by_key[key] = definition
        self._builtin_field_definitions[cache_key] = definition
        self._refresh_definitions_if_finalized()
        return definition

    def _define(
        self,
        ctx: _UnitContext,
        *,
        namespace: DefinitionNamespace,
        kind: SymbolKind,
        name: str,
        module_path: tuple[str, ...],
        field_path: tuple[str, ...],
        display_path: str,
        span: SourceSpan | None,
        datatype: str | None,
        initializer: InitValue | None,
        modifiers: tuple[str, ...],
        node_id: int | None,
        location_name: str | None = None,
    ) -> ResolvedDefinition:
        key = _allocate_definition_key(
            ctx.unit_key,
            ctx.key_counts,
            namespace=namespace,
            kind=kind,
            name=name,
            module_path=module_path,
            field_path=field_path,
        )
        definition = ResolvedDefinition(
            key=key,
            owner=ctx.unit_key,
            program=ctx.program.name,
            namespace=namespace,
            name=name,
            kind=kind,
            datatype=datatype,
            module_path=module_path,
            display_path=display_path,
            field_path=field_path,
            file=ctx.file,
            library=ctx.library,
            source=ctx.source,
            span=span,
            initializer=initializer,
            modifiers=modifiers,
        )
        self._definitions_list.append(definition)
        self._definitions_by_key[key] = definition
        ctx.definitions.append(definition)
        self._unit_definitions.pop(ctx.unit_key, None)
        self._unit_definition_query_indexes.pop(ctx.unit_key, None)
        if node_id is not None:
            self._definitions_by_node_id[node_id] = key
        if location_name is not None:
            self._definitions_by_location.setdefault(
                (ctx.unit_key, module_path, fold_identifier(location_name)),
                key,
            )
        self._refresh_definitions_if_finalized()
        return definition

    def _add_tree_record(
        self,
        ctx: _UnitContext,
        *,
        kind: ModuleNodeKind,
        name: str,
        path: tuple[str, ...],
        parent: _TreeRecord,
        node_id: int | None,
        definition_key: str | None = None,
    ) -> _TreeRecord:
        record = _TreeRecord(
            kind=kind,
            name=name,
            path=path,
            owner=ctx.unit_key,
            origin=ctx.source,
            node_id=node_id,
            parent=parent,
            definition_key=definition_key,
        )
        parent.children.append(record)
        ctx.tree_records.append(record)
        if node_id is not None:
            ctx.records_by_id[node_id] = record
        return record

    def _nearest_record(self, ctx: _UnitContext, parents: Sequence[object]) -> _TreeRecord:
        for parent in reversed(parents):
            record = ctx.records_by_id.get(id(parent))
            if record is not None:
                return record
        return ctx.root

    def _record_scope(self, ctx: _UnitContext, node: object, path: tuple[str, ...]) -> None:
        scope = ctx.builder.scope_for(node)
        if scope is not None:
            ctx.scope_paths[id(scope)] = path

    def _walk_program(self, ctx: _UnitContext) -> None:
        for event in walk(ctx.program.code):
            self._handle_event(ctx, event)

    def _handle_event(self, ctx: _UnitContext, event: WalkEvent) -> None:
        node = event.node
        parents = tuple(event.parents)
        if isinstance(node, BasePicture):
            ctx.parameter_ids.update(id(parameter) for parameter in node.moduleparameters)
            self._record_scope(ctx, node, ctx.root.path)
            return
        if isinstance(node, (SingleModule, FrameModule)):
            if id(node) in ctx.records_by_id:
                return
            parent = self._nearest_record(ctx, parents)
            kind = ModuleNodeKind.MODULE if isinstance(node, SingleModule) else ModuleNodeKind.FRAME
            path = (*parent.path, node.header.name)
            record = self._add_tree_record(
                ctx,
                kind=kind,
                name=node.header.name,
                path=path,
                parent=parent,
                node_id=id(node),
            )
            ctx.parameter_ids.update(id(parameter) for parameter in node.moduleparameters)
            self._record_scope(ctx, node, record.path)
            return
        if isinstance(node, ModuleTypeDef):
            self._handle_moduletype(ctx, node, parents)
            return
        if isinstance(node, DataType):
            self._handle_record(ctx, node, parents)
            return
        if isinstance(node, ModuleTypeInstance):
            self._handle_instance(ctx, node, parents)
            return
        if isinstance(node, Variable):
            self._handle_variable(ctx, node, event)
            return
        if isinstance(node, ModuleCode):
            self._handle_modulecode(ctx, node, parents)
            return
        if isinstance(node, VarRef):
            self._handle_varref(ctx, node, parents)
            return
        if isinstance(node, FuncCall):
            self._handle_call(ctx, node, parents)

    def _handle_moduletype(self, ctx: _UnitContext, node: ModuleTypeDef, parents: Sequence[object]) -> None:
        if id(node) in ctx.records_by_id:
            return
        parent = self._nearest_record(ctx, parents)
        path = (*parent.path, f"TypeDef:{node.name}")
        definition = self._define(
            ctx,
            namespace=DefinitionNamespace.MODULETYPE,
            kind=SymbolKind.MODULETYPE,
            name=node.name,
            module_path=path,
            field_path=(),
            display_path=".".join(path),
            span=node.declaration_span,
            datatype=None,
            initializer=None,
            modifiers=("private",) if node.is_private else (),
            node_id=id(node),
        )
        record = self._add_tree_record(
            ctx,
            kind=ModuleNodeKind.MODULE_TYPE,
            name=node.name,
            path=path,
            parent=parent,
            node_id=id(node),
            definition_key=definition.key,
        )
        ctx.records_by_id[id(node)] = record
        ctx.parameter_ids.update(id(parameter) for parameter in node.moduleparameters)
        self._record_scope(ctx, node, path)

    def _handle_record(self, ctx: _UnitContext, node: DataType, parents: Sequence[object]) -> None:
        if id(node) in ctx.records_by_id:
            return
        parent = self._nearest_record(ctx, parents)
        path = (*parent.path, f"TypeDef:{node.name}")
        definition = self._define(
            ctx,
            namespace=DefinitionNamespace.DATATYPE,
            kind=SymbolKind.DATATYPE,
            name=node.name,
            module_path=path,
            field_path=(),
            display_path=".".join(path),
            span=node.declaration_span,
            datatype=None,
            initializer=None,
            modifiers=(),
            node_id=id(node),
        )
        record = self._add_tree_record(
            ctx,
            kind=ModuleNodeKind.RECORD,
            name=node.name,
            path=path,
            parent=parent,
            node_id=id(node),
            definition_key=definition.key,
        )
        ctx.records_by_id[id(node)] = record

    def _handle_instance(self, ctx: _UnitContext, node: ModuleTypeInstance, parents: Sequence[object]) -> None:
        if id(node) in ctx.records_by_id:
            return
        parent = self._nearest_record(ctx, parents)
        path = (*parent.path, node.header.name)
        record = self._add_tree_record(
            ctx,
            kind=ModuleNodeKind.INSTANCE,
            name=node.header.name,
            path=path,
            parent=parent,
            node_id=id(node),
        )
        self._record_scope(ctx, node, record.path)
        ctx.raw_references.append(
            _RawReference(
                unit_key=ctx.unit_key,
                mapping_key=ctx.mapping_key,
                kind=SymbolKind.MODULETYPE,
                text=node.moduletype_name,
                span=node.header.declaration_span,
                state=None,
                module_path=parent.path,
                origin=ReferenceOrigin.SOURCE,
                target_name=node.moduletype_name,
                namespace=DefinitionNamespace.MODULETYPE,
                tree_record=record,
            )
        )

    def _handle_variable(self, ctx: _UnitContext, node: Variable, event: WalkEvent) -> None:
        if id(node) in ctx.defined_nodes:
            return
        ctx.defined_nodes.add(id(node))
        parent = self._nearest_record(ctx, event.parents)
        is_field = parent.kind is ModuleNodeKind.RECORD
        if is_field:
            namespace = DefinitionNamespace.FIELD
            kind = SymbolKind.FIELD
            field_path = (node.name,)
            display_path = ".".join((*parent.path, node.name))
        else:
            is_parameter = id(node) in ctx.parameter_ids or event.field == "moduleparameters"
            namespace = DefinitionNamespace.PARAMETER if is_parameter else DefinitionNamespace.VARIABLE
            kind = SymbolKind.PARAMETER if is_parameter else SymbolKind.VARIABLE
            field_path = ()
            display_path = ".".join((*parent.path, node.name))
        definition = self._define(
            ctx,
            namespace=namespace,
            kind=kind,
            name=node.name,
            module_path=parent.path,
            field_path=field_path,
            display_path=display_path,
            span=node.declaration_span,
            datatype=format_datatype(node.datatype),
            initializer=node.init_value,
            modifiers=_modifiers(node),
            node_id=id(node),
            location_name=None if is_field else node.name,
        )
        self._add_tree_record(
            ctx,
            kind=ModuleNodeKind.DEFINITION,
            name=node.name,
            path=(*parent.path, node.name),
            parent=parent,
            node_id=None,
            definition_key=definition.key,
        )
        if not isinstance(node.datatype, ScalarDatatype):
            ctx.raw_references.append(
                _RawReference(
                    unit_key=ctx.unit_key,
                    mapping_key=ctx.mapping_key,
                    kind=SymbolKind.DATATYPE,
                    text=node.datatype_text,
                    span=node.declaration_span,
                    state=None,
                    module_path=parent.path,
                    origin=ReferenceOrigin.SOURCE,
                    target_name=node.datatype_text,
                    namespace=DefinitionNamespace.DATATYPE,
                )
            )

    def _sequence_owner_record(self, ctx: _UnitContext, parents: Sequence[object]) -> _TreeRecord:
        """The record for the non-frame module that owns sequence variables."""
        for candidate in reversed(parents):
            if isinstance(candidate, (BasePicture, SingleModule, ModuleTypeDef)):
                record = ctx.records_by_id.get(id(candidate))
                if record is not None:
                    return record
        return self._nearest_record(ctx, parents)

    def _handle_modulecode(self, ctx: _UnitContext, node: ModuleCode, parents: Sequence[object]) -> None:
        parent = self._sequence_owner_record(ctx, parents)
        for declaration in collect_sequence_declarations(node):
            folded = fold_identifier(declaration.name)
            key = (parent.path, folded)
            if key in ctx.generated_seen:
                continue
            ctx.generated_seen.add(key)
            definition = self._define(
                ctx,
                namespace=DefinitionNamespace.VARIABLE,
                kind=SymbolKind.VARIABLE,
                name=declaration.name,
                module_path=parent.path,
                field_path=(),
                display_path=".".join((*parent.path, declaration.name)),
                span=declaration.declaration_span,
                datatype=declaration.datatype,
                initializer=None,
                modifiers=("generated",),
                node_id=None,
                location_name=declaration.name,
            )
            self._add_tree_record(
                ctx,
                kind=ModuleNodeKind.DEFINITION,
                name=declaration.name,
                path=(*parent.path, declaration.name),
                parent=parent,
                node_id=None,
                definition_key=definition.key,
            )

    def _context_for_reference(
        self,
        ctx: _UnitContext,
        node: VarRef,
        parents: Sequence[object],
    ) -> tuple[Scope | None, tuple[str, ...], Scope | None]:
        mapping = next((item for item in reversed(parents) if isinstance(item, ParameterMapping)), None)
        submodule = next(
            (item for item in reversed(parents) if isinstance(item, (SingleModule, FrameModule, ModuleTypeInstance))),
            None,
        )
        if mapping is not None and submodule is not None and (mapping.target is node or mapping.source is node):
            child_scope = ctx.builder.scope_for(submodule)
            record = ctx.records_by_id.get(id(submodule))
            if child_scope is not None and record is not None:
                if mapping.target is node:
                    return child_scope, record.path, None
                caller = child_scope.caller_scope if isinstance(submodule, ModuleTypeInstance) else child_scope.parent
                scope = caller if caller is not None else child_scope
                path = record.parent.path if record.parent is not None else record.path
                return scope, path, scope if mapping.is_source_global else None
        container = next((item for item in reversed(parents) if isinstance(item, _MODULE_CONTAINERS)), ctx.program.code)
        scope = ctx.builder.scope_for(container)
        record = ctx.records_by_id.get(id(container))
        path = record.path if record is not None else ctx.root.path
        if scope is None:
            scope = ctx.builder.build()
        return scope, path, None

    @staticmethod
    def _direct_call_argument(
        node: VarRef,
        parents: Sequence[object],
    ) -> tuple[FuncCall | None, int]:
        for parent in reversed(parents):
            if isinstance(parent, FuncCall):
                for position, argument in enumerate(parent.args, start=1):
                    if argument is node:
                        return parent, position
                return None, 0
        return None, 0

    def _reference_access_role(
        self,
        node: VarRef,
        parents: Sequence[object],
    ) -> tuple[AccessRole, AccessMode]:
        mapping = next((item for item in reversed(parents) if isinstance(item, ParameterMapping)), None)
        if mapping is not None:
            if mapping.target is node:
                return AccessRole.MAPPING_TARGET, AccessMode.WRITE
            if mapping.source is node:
                return AccessRole.MAPPING_SOURCE, AccessMode.READ
        call, position = self._direct_call_argument(node, parents)
        if call is not None:
            signature = get_function_signature(call.name)
            if signature is not None and 1 <= position <= len(signature.parameters):
                direction = signature.parameters[position - 1].direction
                if direction == "out":
                    return AccessRole.OUTPUT_ARGUMENT, AccessMode.WRITE
                if direction == "inout":
                    return AccessRole.OUTPUT_ARGUMENT, AccessMode.READ_WRITE
        assignment = next((item for item in reversed(parents) if isinstance(item, Assignment)), None)
        write_target = assignment is not None and assignment.target is node
        if node.state is not None and not write_target:
            return AccessRole.STATE_READ, AccessMode.READ
        if write_target:
            return AccessRole.WRITE, AccessMode.WRITE
        return AccessRole.READ, AccessMode.READ

    def _handle_varref(self, ctx: _UnitContext, node: VarRef, parents: Sequence[object]) -> None:
        scope, module_path, global_scope = self._context_for_reference(ctx, node, parents)
        segments = _variable_segments(node.name, node.segments)
        kind = SymbolKind.FIELD if len(segments) > 1 else SymbolKind.VARIABLE
        span = node.span
        if span is None:
            mapping = next((item for item in reversed(parents) if isinstance(item, ParameterMapping)), None)
            if mapping is not None and mapping.target is node and mapping.span is not None:
                span = SourceSpan(
                    start=mapping.span.start,
                    end=mapping.span.start + len(node.name),
                    line=mapping.span.line,
                    column=mapping.span.column,
                )
        mapping = next((item for item in reversed(parents) if isinstance(item, ParameterMapping)), None)
        access_role, access_mode = self._reference_access_role(node, parents)
        ctx.raw_references.append(
            _RawReference(
                unit_key=ctx.unit_key,
                mapping_key=ctx.mapping_key,
                kind=kind,
                text=node.name,
                span=span,
                state=node.state,
                module_path=module_path,
                origin=ReferenceOrigin.SOURCE,
                ref=node,
                scope=scope,
                global_start_scope=global_scope,
                mapping_target=mapping is not None and mapping.target is node,
                access_role=access_role,
                access_mode=access_mode,
            )
        )

    def _handle_call(self, ctx: _UnitContext, node: FuncCall, parents: Sequence[object]) -> None:
        container = next((item for item in reversed(parents) if isinstance(item, _MODULE_CONTAINERS)), ctx.program.code)
        scope = ctx.builder.scope_for(container) or ctx.builder.build()
        record = ctx.records_by_id.get(id(container))
        path = record.path if record is not None else ctx.root.path
        ctx.raw_calls.append(
            _RawCall(
                unit_key=ctx.unit_key,
                mapping_key=ctx.mapping_key,
                call=node,
                scope=scope,
                module_path=path,
                origin=ReferenceOrigin.SOURCE,
            )
        )

    def _collect_graphics(self, ctx: _UnitContext) -> None:
        graphics: GraphicsModel | None = ctx.program.graphics
        if graphics is None:
            return
        origin = self._graphics_origin(ctx.program)
        if origin is None:
            return
        source, file, library = origin
        ctx.graphics_source = source
        ctx.graphics_file = file
        ctx.graphics_library = library
        root_scope = ctx.builder.build()
        root_path = ctx.root.path
        for binding in graphics.bindings:
            if binding.span is None:
                continue
            if binding.kind == "var":
                self._add_graphics_var(ctx, binding.raw_text.strip(), binding.span, root_scope, root_path)
            elif binding.kind == "expr" and isinstance(binding.value, EXPRESSION_NODE_TYPES):
                self._collect_graphics_expression(ctx, binding.value, root_scope, root_path)
        for record in graphics.picture_display_records:
            for row in record.path_rows:
                if row.kind == "literal":
                    continue
                self._add_graphics_var(ctx, row.raw_text.strip(), row.span, root_scope, root_path)

    def _add_graphics_var(
        self,
        ctx: _UnitContext,
        text: str,
        span: SourceSpan,
        scope: Scope,
        root_path: tuple[str, ...],
    ) -> None:
        if not text:
            return
        ref = VarRef(name=text, span=span)
        segments = _variable_segments(text, ref.segments)
        kind = SymbolKind.FIELD if len(segments) > 1 else SymbolKind.VARIABLE
        ctx.raw_references.append(
            _RawReference(
                unit_key=ctx.unit_key,
                mapping_key=ctx.mapping_key,
                kind=kind,
                text=text,
                span=span,
                state=None,
                module_path=root_path,
                origin=ReferenceOrigin.GRAPHICS,
                ref=ref,
                scope=scope,
                access_role=AccessRole.GRAPHICS_REFERENCE,
                access_mode=AccessMode.READ,
            )
        )

    def _collect_graphics_expression(
        self,
        ctx: _UnitContext,
        expression: object,
        scope: Scope,
        root_path: tuple[str, ...],
    ) -> None:
        for event in walk(expression):
            node = event.node
            if isinstance(node, VarRef) and node.span is not None:
                segments = _variable_segments(node.name, node.segments)
                kind = SymbolKind.FIELD if len(segments) > 1 else SymbolKind.VARIABLE
                access_role, access_mode = AccessRole.GRAPHICS_REFERENCE, AccessMode.READ
                ctx.raw_references.append(
                    _RawReference(
                        unit_key=ctx.unit_key,
                        mapping_key=ctx.mapping_key,
                        kind=kind,
                        text=node.name,
                        span=node.span,
                        state=node.state,
                        module_path=root_path,
                        origin=ReferenceOrigin.GRAPHICS,
                        ref=node,
                        scope=scope,
                        access_role=access_role,
                        access_mode=access_mode,
                    )
                )
            elif isinstance(node, FuncCall) and node.span is not None:
                ctx.raw_calls.append(
                    _RawCall(
                        unit_key=ctx.unit_key,
                        mapping_key=ctx.mapping_key,
                        call=node,
                        scope=scope,
                        module_path=root_path,
                        origin=ReferenceOrigin.GRAPHICS,
                    )
                )

    @staticmethod
    def _graphics_origin(program: SattLineProgram) -> tuple[str, str, str | None] | None:
        """The derived graphics origin triple, shared with the access gate listing.

        The derivation lives in :func:`sattline_parser.project.ownership.graphics_origin`
        so the index and the access gate listing cannot drift apart.
        """
        return graphics_origin(program)

    def _resolve_reference(self, ctx: _UnitContext, raw: _RawReference) -> ResolvedReference:
        if raw.kind is SymbolKind.MODULETYPE:
            target_key, reason = self._resolve_moduletype_reference(ctx, raw.text)
        elif raw.kind is SymbolKind.DATATYPE:
            target_key, reason = self._resolve_datatype_reference(ctx, raw.text)
        else:
            target_key, reason = self._resolve_variable_reference(
                ctx,
                raw.ref,
                raw.scope,
                raw.global_start_scope,
                mapping_target=raw.mapping_target,
            )
        reference = self._make_reference(ctx, raw, target_key, reason)
        if raw.kind is SymbolKind.MODULETYPE and raw.tree_record is not None:
            raw.tree_record.target_key = target_key
        return reference

    def _make_reference(
        self,
        ctx: _UnitContext,
        raw: _RawReference,
        target_key: str | None,
        reason: UnresolvedReason | None,
    ) -> ResolvedReference:
        source = ctx.source
        file = ctx.file
        library = ctx.library
        if raw.origin is ReferenceOrigin.GRAPHICS:
            source = ctx.graphics_source or ctx.source
            file = ctx.graphics_file or ctx.file
            library = ctx.graphics_library
        span = raw.span
        line = span.line if span is not None else 0
        column = span.column if span is not None else 0
        length = (span.end - span.start) if span is not None else 0
        return ResolvedReference(
            owner=ctx.unit_key,
            program=ctx.program.name,
            source=source,
            file=file,
            library=library,
            kind=raw.kind,
            text=raw.text,
            state=raw.state,
            line=line,
            column=column,
            length=length,
            module_path=raw.module_path,
            span=span,
            target_key=target_key,
            unresolved_reason=reason,
            origin=raw.origin,
            access_role=raw.access_role,
            access_mode=raw.access_mode,
        )

    def _resolve_moduletype_reference(self, ctx: _UnitContext, name: str) -> tuple[str | None, UnresolvedReason | None]:
        selection = self._moduletype_resolver.select(
            ctx.mapping_key,
            name,
            namespace=DefinitionNamespace.MODULETYPE,
        )
        if selection.found and selection.definition is not None:
            owner_mapping = selection.owner or ctx.mapping_key
            owner_unit = self._unit_by_mapping.get(owner_mapping)
            if owner_unit is not None and owner_unit != ctx.unit_key:
                self._ensure_unit_context(owner_unit)
            key = self._definitions_by_node_id.get(id(selection.definition))
            if key is not None:
                return key, None
        return None, UnresolvedReason.NO_SELECTED_OWNER

    def _resolve_datatype_reference(self, ctx: _UnitContext, name: str) -> tuple[str | None, UnresolvedReason | None]:
        selection = self._datatype_resolver.select(
            ctx.mapping_key,
            name,
            namespace=DefinitionNamespace.DATATYPE,
        )
        if selection.found and selection.definition is not None:
            owner_mapping = selection.owner or ctx.mapping_key
            owner_unit = self._unit_by_mapping.get(owner_mapping)
            if owner_unit is not None and owner_unit != ctx.unit_key:
                self._ensure_unit_context(owner_unit)
            key = self._definitions_by_node_id.get(id(selection.definition))
            if key is not None:
                return key, None
        return None, UnresolvedReason.NO_SELECTED_OWNER

    def _resolve_variable_reference(
        self,
        ctx: _UnitContext,
        ref: VarRef | None,
        scope: Scope | None,
        global_start_scope: Scope | None = None,
        *,
        mapping_target: bool = False,
    ) -> tuple[str | None, UnresolvedReason | None]:
        if ref is None or scope is None:
            return None, UnresolvedReason.NO_SELECTED_OWNER
        segments = _variable_segments(ref.name, ref.segments)
        if not segments:
            return None, UnresolvedReason.NO_SELECTED_OWNER
        match: tuple[Scope, Variable] | None
        if global_start_scope is not None:
            match = self._lookup_global(global_start_scope, segments[0])
        elif mapping_target and scope.kind is ScopeKind.FRAME:
            declared = scope.declarations.get(segments[0].folded)
            match = (scope, declared) if declared is not None else None
        else:
            match = scope.lookup_declaration(segments[0])
        if match is None:
            return None, UnresolvedReason.NO_SELECTED_OWNER
        declaring_scope, variable = match
        root_key = self._variable_definition_key(ctx, declaring_scope, variable)
        if root_key is None:
            return None, UnresolvedReason.NO_SELECTED_OWNER
        if len(segments) == 1:
            return root_key, None
        return self._resolve_field_chain(ctx, root_key, variable, segments[1:])

    @staticmethod
    def _lookup_global(scope: Scope, root: IdentifierSegment) -> tuple[Scope, Variable] | None:
        resolution = resolve_global(scope, (root,))
        if resolution.root_scope is None or resolution.root_variable is None:
            return None
        return resolution.root_scope, resolution.root_variable

    def _variable_definition_key(
        self,
        ctx: _UnitContext,
        declaring_scope: Scope,
        variable: Variable,
    ) -> str | None:
        key = self._definitions_by_node_id.get(id(variable))
        if key is not None:
            return key
        path = ctx.scope_paths.get(id(declaring_scope))
        if path is None:
            path = ctx.root.path
        return self._definitions_by_location.get((ctx.unit_key, path, fold_identifier(variable.name)))

    def _resolve_field_chain(
        self,
        ctx: _UnitContext,
        root_key: str,
        root_variable: Variable,
        segments: Sequence[IdentifierSegment],
    ) -> tuple[str | None, UnresolvedReason | None]:
        root_definition = self._definitions_by_key.get(root_key)
        owner_unit = root_definition.owner if root_definition is not None else ctx.unit_key
        requester_mapping = self._mapping_by_unit.get(owner_unit, ctx.mapping_key)
        current_type: ScalarDatatype | str = root_variable.datatype
        current_key = root_key
        builtin_context = False
        for segment in segments:
            if isinstance(current_type, ScalarDatatype):
                return None, UnresolvedReason.UNKNOWN_FIELD
            if builtin_context:
                builtin_record = _builtin_record_fields(current_type)
                if builtin_record is None:
                    return None, UnresolvedReason.UNKNOWN_DATATYPE
                builtin_field = _builtin_field_spec(builtin_record, segment)
                if builtin_field is None:
                    return None, UnresolvedReason.UNKNOWN_FIELD
                canonical_record, field_name, field_datatype = builtin_field
                field_definition = self._builtin_field_definition(canonical_record, field_name, field_datatype)
                current_key = field_definition.key
                current_type = field_datatype
                continue
            selection = self._datatype_resolver.select(
                requester_mapping,
                current_type,
                namespace=DefinitionNamespace.DATATYPE,
            )
            if selection.found:
                record = selection.definition
                if record is None:
                    return None, UnresolvedReason.UNKNOWN_DATATYPE
                field = self._find_field(record, segment)
                if field is None:
                    return None, UnresolvedReason.UNKNOWN_FIELD
                owner_mapping = selection.owner or requester_mapping
                owner_unit = self._unit_by_mapping.get(owner_mapping)
                if owner_unit is not None and owner_unit != ctx.unit_key:
                    self._ensure_unit_context(owner_unit)
                field_key = self._definitions_by_node_id.get(id(field))
                if field_key is None:
                    return None, UnresolvedReason.UNKNOWN_FIELD
                current_type = field.datatype
                current_key = field_key
                field_definition = self._definitions_by_key.get(field_key)
                if field_definition is not None:
                    requester_mapping = self._mapping_by_unit.get(field_definition.owner, requester_mapping)
                continue
            if selection.is_private:
                return None, UnresolvedReason.PRIVATE_DEFINITION
            builtin_record = _builtin_record_fields(current_type)
            if builtin_record is None:
                return None, UnresolvedReason.UNKNOWN_DATATYPE
            builtin_field = _builtin_field_spec(builtin_record, segment)
            if builtin_field is None:
                return None, UnresolvedReason.UNKNOWN_FIELD
            canonical_record, field_name, field_datatype = builtin_field
            field_definition = self._builtin_field_definition(canonical_record, field_name, field_datatype)
            current_key = field_definition.key
            current_type = field_datatype
            builtin_context = True
        return current_key, None

    @staticmethod
    def _find_field(record: DataType, segment: IdentifierSegment) -> Variable | None:
        for candidate in record.var_list:
            if fold_identifier(candidate.name) in {segment.folded, fold_identifier(segment.content)}:
                return candidate
        return None

    def _resolve_call(self, ctx: _UnitContext, raw_call: _RawCall) -> tuple[ResolvedCall, SemanticCallSite]:
        call = raw_call.call
        signature = get_function_signature(call.name)
        if signature is None:
            call_kind = CallKind.UNKNOWN
            target: str | None = None
            unresolved: UnresolvedReason | None = UnresolvedReason.UNKNOWN_RULE
        else:
            call_kind = CallKind.FUNCTION if signature.kind == "function" else CallKind.PROCEDURE
            target = signature.name
            unresolved = None
        argument_facts = tuple(
            self._argument_fact(ctx, argument, position, signature, raw_call.scope)
            for position, argument in enumerate(call.args, start=1)
        )
        source = ctx.source
        file = ctx.file
        library = ctx.library
        if raw_call.origin is ReferenceOrigin.GRAPHICS:
            source = ctx.graphics_source or ctx.source
            file = ctx.graphics_file or ctx.file
            library = ctx.graphics_library
        span = call.span
        line = span.line if span is not None else 0
        column = span.column if span is not None else 0
        length = (span.end - span.start) if span is not None else 0
        resolved_call = ResolvedCall(
            owner=ctx.unit_key,
            program=ctx.program.name,
            source=source,
            file=file,
            library=library,
            name=call.name,
            target=target,
            signature=signature,
            call_kind=call_kind,
            line=line,
            column=column,
            length=length,
            module_path=raw_call.module_path,
            span=span,
            argument_facts=argument_facts,
            unresolved_reason=unresolved,
            origin=raw_call.origin,
        )
        site = SemanticCallSite(
            call=resolved_call,
            arguments=tuple(call.args),
            scope=raw_call.scope,
            type_graph=ctx.type_graph,
            program_code=ctx.program.code,
        )
        return resolved_call, site

    def _argument_fact(
        self,
        ctx: _UnitContext,
        argument: object,
        position: int,
        signature: BuiltinFunction | None,
        scope: Scope | None,
    ) -> CallArgumentFact:
        direction = (
            signature.parameters[position - 1].direction
            if signature is not None and position <= len(signature.parameters)
            else None
        )
        if isinstance(argument, VarRef):
            key, _reason = self._resolve_variable_reference(ctx, argument, scope)
            return CallArgumentFact(
                position=position,
                kind=ArgumentKind.VARIABLE,
                datatype=self._expression_datatype(ctx, argument, scope),
                direction=direction,
                literal=None,
                reference_key=key,
                text=argument.name,
                span=argument.span,
            )
        if isinstance(argument, (bool, int, float, str)):
            return CallArgumentFact(
                position=position,
                kind=ArgumentKind.LITERAL,
                datatype=self._expression_datatype(ctx, argument, scope),
                direction=direction,
                literal=argument,
                reference_key=None,
                text=str(argument),
                span=_literal_span(argument),
            )
        return CallArgumentFact(
            position=position,
            kind=ArgumentKind.EXPRESSION,
            datatype=self._expression_datatype(ctx, argument, scope),
            direction=direction,
            literal=None,
            reference_key=None,
            text=None,
            span=_expression_span(argument),
        )

    def _expression_datatype(self, ctx: _UnitContext, expression: object, scope: Scope | None) -> str | None:
        if scope is None:
            return None
        inferred = infer_expression_datatype(expression, scope, ctx.type_graph)
        return None if inferred is None else format_datatype(inferred)

    def _finalize_tree(self, ctx: _UnitContext) -> ModuleTree:
        built: dict[int, ModuleNode] = {}

        def build_record(record: _TreeRecord) -> ModuleNode:
            node_id = id(record)
            existing = built.get(node_id)
            if existing is not None:
                return existing
            children = tuple(build_record(child) for child in record.children)
            node = ModuleNode(
                kind=record.kind,
                name=record.name,
                path=record.path,
                owner=record.owner,
                origin=record.origin,
                definition_key=record.definition_key,
                target_key=record.target_key,
                children=children,
            )
            built[node_id] = node
            return node

        root = build_record(ctx.root)
        flat = self._flatten_tree(root)
        return ModuleTree(root=root, nodes=flat)

    @staticmethod
    def _flatten_tree(root: ModuleNode) -> tuple[ModuleNode, ...]:
        flat: list[ModuleNode] = []
        stack = [root]
        while stack:
            node = stack.pop()
            flat.append(node)
            stack.extend(reversed(node.children))
        return tuple(flat)

    def _sorted_definitions(self) -> tuple[ResolvedDefinition, ...]:
        return tuple(
            sorted(
                self._definitions_list,
                key=lambda definition: (definition.owner, definition.offset, definition.key),
            )
        )

    @property
    def definitions(self) -> tuple[ResolvedDefinition, ...]:
        """Every resolved definition, in project order."""
        self._ensure_definitions()
        self._ensure_references()
        return self._definitions

    def definitions_for(self, unit: str | None = None) -> tuple[ResolvedDefinition, ...]:
        """Definitions restricted to one loaded unit, or all when *unit* is ``None``."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_definitions()
            self._ensure_references()
            return self._definitions
        self._ensure_unit_context(unit_key)
        return self._unit_definitions_for(unit_key)

    @property
    def references(self) -> tuple[ResolvedReference, ...]:
        """Every resolved reference, in project order."""
        self._ensure_references()
        return self._references

    def references_for(self, unit: str | None = None) -> tuple[ResolvedReference, ...]:
        """References restricted to one loaded unit, or all when *unit* is ``None``."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_references()
            return self._references
        return self._ensure_unit_references(unit_key)

    @property
    def calls(self) -> tuple[ResolvedCall, ...]:
        """Every resolved call, in project order."""
        self._ensure_calls()
        return self._calls

    def calls_for(self, unit: str | None = None) -> tuple[ResolvedCall, ...]:
        """Calls restricted to one loaded unit, or all when *unit* is ``None``."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_calls()
            return self._calls
        return self._ensure_unit_calls(unit_key)

    @property
    def accesses(self) -> tuple[ResolvedAccess, ...]:
        """Every resolved reference with its read, write, or mapping role."""
        self._ensure_accesses()
        return self._accesses

    def accesses_for(self, unit: str | None = None) -> tuple[ResolvedAccess, ...]:
        """Accesses restricted to one loaded unit, or all when *unit* is ``None``."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_accesses()
            return self._accesses
        return self._ensure_unit_accesses(unit_key)

    def attach_unit_accesses(self, unit_key: str, accesses: tuple[ResolvedAccess, ...]) -> bool:
        """Attach one previously derived per-unit access tuple, failing closed.

        Convenience form of :meth:`attach_unit_accesses_many` for a single
        unit; the guards live there so every caller shares one implementation.
        """
        return self.attach_unit_accesses_many({unit_key: accesses})

    def attach_unit_accesses_many(self, attaches: Mapping[str, tuple[ResolvedAccess, ...]]) -> bool:
        """Attach several per-unit access tuples all-or-nothing, failing closed.

        Every key must name a loaded unit and every row must name its own unit
        as owner; any mismatch returns ``False`` with NO mutation, so a rejected
        candidate never leaves a partial warm state. On success all tuples are
        stored, each unit's cached location index is dropped, and an
        already-built project-wide union is invalidated once so aggregate
        queries rebuild from the current per-unit tuples. Attaching never
        counts as a derivation, and it is correct both before and after
        project-wide finalization.
        """
        for unit_key, accesses in attaches.items():
            if unit_key not in self._program_by_unit:
                return False
            for access in accesses:
                if access.owner != unit_key:
                    return False
        for unit_key, accesses in attaches.items():
            self._unit_accesses[unit_key] = accesses
            self._unit_access_location_indexes.pop(unit_key, None)
        if attaches and self._accesses_built:
            self._accesses_built = False
            self._accesses = ()
        return True

    @property
    def access_derivations(self) -> int:
        """How many per-unit access tuples were genuinely derived from references.

        Serving an attached or previously derived tuple never increments the
        count, so a consumer can distinguish derived state from attached
        state.
        """
        return self._access_derivation_count

    @property
    def materialized_unit_accesses(self) -> Mapping[str, tuple[ResolvedAccess, ...]]:
        """The per-unit access tuples currently materialized, derived or attached.

        The mapping is a read-only copy of the current per-unit state, keyed
        by index-internal unit key, and reading it never derives anything. A
        consumer can save a complete record opportunistically once every
        loaded unit is present.
        """
        return MappingProxyType(dict(self._unit_accesses))

    def internal_unit_key(self, canonical_key: str) -> str | None:
        """The index-internal unit key for a canonical unit key, or ``None``.

        Persistent records key units by their canonical language identity
        (``program.identity.key``), while per-unit index state is keyed by the
        internal unit key allocated in ``_initialize_unit_maps``. The two
        coincide unless a shared-casefold group forced a collision-suffixed
        internal key, and one canonical key shared by several loaded units
        cannot designate any one of them, so it fails closed to ``None``
        exactly like an unknown key. The lookup is exact: keys are compared as
        stored, never re-folded.
        """
        return self._unit_key_by_canonical.get(canonical_key)

    def accesses_to(
        self,
        key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Every access whose selected target is declaration *key*."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        unit_keys = (unit_key,) if unit_key is not None else self._reference_candidate_units(key)
        return self._collect_accesses(
            unit_keys,
            predicate=lambda access: access.target_key == key,
            limit=resolved_limit,
        )

    def accesses_by_role(
        self,
        role: AccessRole | str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Every access with the given role, by value or enum name."""
        resolved_limit = _parse_query_limit(limit)
        resolved_role = _parse_access_role(role)
        unit_key = self._optional_unit_key(unit)
        unit_keys = (unit_key,) if unit_key is not None else tuple(sorted(self._ordered_unit_keys))
        return self._collect_accesses(
            unit_keys,
            predicate=lambda access: access.role is resolved_role,
            limit=resolved_limit,
        )

    def accesses_by_file(
        self,
        file_key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Accesses whose source file matches *file_key*."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        unit_keys = (unit_key,) if unit_key is not None else self._source_units.get(source, ())
        return self._collect_accesses(
            unit_keys,
            predicate=lambda access: access.source == source,
            limit=resolved_limit,
        )

    def accesses_at(
        self,
        file_key: str,
        line: int,
        column: int | None = None,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Accesses whose span covers *line* and optional *column* in a file."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        if unit_key is not None:
            return self._unit_access_location_index(unit_key).at(source, line, column, resolved_limit)
        return self._collect_access_locations(
            self._source_units.get(source, ()),
            source,
            line,
            column,
            resolved_limit,
        )

    def writes_for(
        self,
        key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Accesses to *key* that write or read-modify-write the target."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        unit_keys = (unit_key,) if unit_key is not None else self._reference_candidate_units(key)
        return self._collect_accesses(
            unit_keys,
            predicate=lambda access: access.target_key == key and access.mode in _WRITE_ACCESS_MODES,
            limit=resolved_limit,
        )

    def reads_for(
        self,
        key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedAccess, ...]:
        """Accesses to *key* that read or read-modify-write the target."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        unit_keys = (unit_key,) if unit_key is not None else self._reference_candidate_units(key)
        return self._collect_accesses(
            unit_keys,
            predicate=lambda access: access.target_key == key and access.mode in _READ_ACCESS_MODES,
            limit=resolved_limit,
        )

    @property
    def semantic_facts(self) -> SemanticFacts:
        """Journal and event facts over the resolved calls and records."""
        self._ensure_semantic_facts()
        return self._semantic_facts

    def semantic_facts_for(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> SemanticFacts:
        """Semantic facts scoped to *unit* and its loading closure.

        Generic call sites come from the target's loading closure and expanded
        instance calls come from a target-scoped expansion of its runtime unit.
        """
        if unit is None:
            if budget is None:
                return self.semantic_facts
            self._ensure_references()
            self._ensure_calls()
            expansion = self.storage_expansion(None, budget=budget)
            return self._compose_semantic_facts(expansion, scope_units=None)
        return self._semantic_facts_scoped(self._required_unit_key(unit), budget=budget)

    @property
    def journal_facts(self) -> JournalFacts:
        """Journal semantic facts in project order."""
        return self.semantic_facts.journal

    @property
    def event_facts(self) -> EventFacts:
        """Event semantic facts in project order."""
        return self.semantic_facts.event

    @property
    def semantic_call_relationships(self) -> tuple[SemanticCallRelationship, ...]:
        """Flattened read, write, registration, containment, resolution, and constraint facts."""
        return self.semantic_facts.relationships

    def definition(self, key: str, *, unit: str | None = None) -> ResolvedDefinition | None:
        """The definition with declaration *key*, or ``None``.

        With *unit*, look only in that loaded unit's declarations and do not
        finalize the project-wide definitions family.
        """
        unit_key = self._optional_unit_key(unit)
        if unit_key is not None:
            for definition in self._unit_definitions_for(unit_key):
                if definition.key == key:
                    return definition
            return None
        self._ensure_definitions()
        self._ensure_references()
        return self._definitions_by_key.get(key)

    def definitions_of(
        self,
        name: str,
        *,
        kind: SymbolKind | None = None,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Every loaded declaration that writes *name*, in project order.

        Pass ``kind`` to select one declaration kind, such as only module-type
        definitions. Names compare using the language identifier fold. With
        *unit*, only that unit's declarations are built and searched.
        """
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_definitions()
            self._ensure_references()
            query_index = self._definition_query_index
        else:
            query_index = self._unit_definition_query_index(unit_key)
        sites = query_index.by_name.get(fold_identifier(name), ())
        if kind is not None:
            sites = tuple(site for site in sites if site.kind is kind)
        return sites if resolved_limit is None else sites[:resolved_limit]

    def definitions_by_suffix(
        self,
        suffix: str,
        *,
        kind: SymbolKind | None = None,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Definitions whose name or display path ends with *suffix*.

        Matching uses the language identifier fold. A suffix without a period
        matches declaration names and path segments; a dotted suffix matches the
        end of the display path. The suffix index answers queries without
        scanning unrelated declarations, and an exact folded query is served
        from the result cache.
        """
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        folded_suffix = fold_identifier(suffix)
        if unit_key is not None:
            return self._unit_definition_query_index(unit_key).suffix.matching(
                folded_suffix,
                kind,
                resolved_limit,
            )
        self._ensure_definitions()
        self._ensure_references()
        cache_key = (folded_suffix, kind)
        cached = self._definition_suffix_cache.get(cache_key)
        if cached is None:
            cached = self._definition_query_index.suffix.matching(folded_suffix, kind, None)
            self._definition_suffix_cache[cache_key] = cached
        return cached if resolved_limit is None else cached[:resolved_limit]

    def definitions_at(
        self,
        file_key: str,
        line: int,
        column: int | None = None,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Definitions whose span covers *line* and optional *column* in a file.

        ``file_key`` accepts the library-qualified file key, a bare file name,
        a stem, or the loaded unit name.
        """
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        if unit_key is not None:
            return self._unit_definition_query_index(unit_key).locations.at(
                source,
                line,
                column,
                resolved_limit,
            )
        self._ensure_definitions()
        self._ensure_references()
        return self._definition_query_index.locations.at(source, line, column, resolved_limit)

    def references_to(
        self,
        key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedReference, ...]:
        """Every reference whose selected target is declaration *key*."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        unit_keys = (unit_key,) if unit_key is not None else self._reference_candidate_units(key)
        return self._collect_references(
            unit_keys,
            predicate=lambda reference: reference.target_key == key,
            limit=resolved_limit,
        )

    def references_at(
        self,
        file_key: str,
        line: int,
        column: int | None = None,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedReference, ...]:
        """References whose span covers *line* and optional *column* in a file."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        if unit_key is not None:
            return self._unit_reference_location_index(unit_key).at(source, line, column, resolved_limit)
        return self._collect_reference_locations(
            self._source_units.get(source, ()),
            source,
            line,
            column,
            resolved_limit,
        )

    def usages_of(
        self,
        name: str,
        *,
        kind: SymbolKind | None = None,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedReference, ...]:
        """References whose written text matches *name*.

        This answers by spelling, independent of resolution. Use
        :meth:`references_to` for references selected to one declaration key.
        """
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        folded = fold_identifier(name)
        unit_keys = (unit_key,) if unit_key is not None else tuple(sorted(self._ordered_unit_keys))
        return self._collect_references(
            unit_keys,
            predicate=lambda reference: (
                fold_identifier(reference.text) == folded and (kind is None or reference.kind is kind)
            ),
            limit=resolved_limit,
        )

    def calls_by_name(
        self,
        name: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedCall, ...]:
        """Calls whose written name matches *name* under the language fold."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        folded = fold_identifier(name)
        unit_keys = (unit_key,) if unit_key is not None else tuple(sorted(self._ordered_unit_keys))
        return self._collect_calls(
            unit_keys,
            predicate=lambda call: fold_identifier(call.name) == folded,
            limit=resolved_limit,
        )

    def calls_by_file(
        self,
        file_key: str,
        *,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[ResolvedCall, ...]:
        """Calls whose source file matches *file_key*."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        unit_keys = (unit_key,) if unit_key is not None else self._source_units.get(source, ())
        return self._collect_calls(
            unit_keys,
            predicate=lambda call: call.source == source,
            limit=resolved_limit,
        )

    def defined_names(
        self,
        *,
        kind: SymbolKind | None = None,
        unit: str | None = None,
        limit: int | None = None,
    ) -> tuple[str, ...]:
        """Every defined spelling that has at least one declaration site."""
        resolved_limit = _parse_query_limit(limit)
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_definitions()
            self._ensure_references()
            definitions = self._definition_query_index.definitions
        else:
            definitions = self._unit_definition_query_index(unit_key).definitions
        spellings: dict[str, str] = {}
        for definition in definitions:
            if kind is not None and definition.kind is not kind:
                continue
            key = fold_identifier(definition.name)
            current = spellings.get(key)
            if current is None or definition.name < current:
                spellings[key] = definition.name
        names = tuple(spellings[key] for key in sorted(spellings))
        return names if resolved_limit is None else names[:resolved_limit]

    def _resolve_file_key(self, file_key: str) -> str | None:
        normalized = _normalize_file_key(file_key)
        if normalized in self._source_aliases:
            return self._source_aliases[normalized]
        return self._canonical_sources.get(normalized)

    def target_view(self, unit: str) -> TargetView:
        """The ordered target view for *unit*."""
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        return self._target_views[unit_key]

    def programs_by_unit(self) -> Mapping[str, SattLineProgram]:
        """Loaded programs keyed by unit identity without building any family.

        The returned mapping is read-only and derived only from the immutable
        program snapshot, so facts, query, and search consumers can discover
        units without forcing definitions, references, calls, or graphs.
        """
        return MappingProxyType(
            {unit_key: self._program_by_unit[unit_key] for unit_key in sorted(self._program_by_unit)}
        )

    def _type_graph(self, unit: str) -> TypeGraph:
        """The internal canonical record graph for *unit*."""
        unit_key = self._required_unit_key(unit)
        self._ensure_unit_context(unit_key)
        return self._type_graphs[unit_key]

    def type_graph(self, unit: str) -> RecordGraph:
        """The public owner-aware record graph for *unit*."""
        unit_key = self._required_unit_key(unit)
        self._ensure_unit_context(unit_key)
        cached = self._record_graphs.get(unit_key)
        if cached is None:
            cached = record_graph_from_core(self._type_graphs[unit_key])
            self._record_graphs[unit_key] = cached
        return cached

    def scope_graph(self, unit: str) -> ScopeGraph:
        """The public owner-aware lexical scope graph for *unit*."""
        unit_key = self._required_unit_key(unit)
        self._ensure_unit_context(unit_key)
        cached = self._scope_graphs.get(unit_key)
        if cached is None:
            context = self._contexts[unit_key]
            cached = scope_graph_from_builder(
                context.builder,
                record_graph=self.type_graph(unit_key),
                owner=unit_key,
                library=context.library,
            )
            self._scope_graphs[unit_key] = cached
        return cached

    @property
    def storage_inventory(self) -> StorageInventory:
        """Expanded instances, unique storage locations, and coverage gaps."""
        return self._ensure_storage().inventory

    @property
    def instance_calls(self) -> tuple[ResolvedCall, ...]:
        """Calls specialized once per concrete module-type invocation."""
        return self.semantic_facts.instance_calls

    def instance_calls_for_expansion(self, expansion: StorageExpansion) -> tuple[ResolvedCall, ...]:
        """Specialized instance calls from one already-built storage expansion."""
        for unit_key in sorted({instance.unit for instance in expansion.inventory.instances}):
            self._ensure_unit_context(unit_key)
        sites = build_instance_call_sites(
            expansion,
            definition_key_for_location=self._storage_definition_key,
            definition_key_for_node=self._definition_node_keys,
            definition_lookup=lambda key: self._definitions_by_key.get(key),
        )
        return tuple(site.call for site in sites)

    def _required_unit_key(self, unit: str) -> str:
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        return unit_key

    def _optional_unit_key(self, unit: str | None) -> str | None:
        if unit is None:
            return None
        return self._required_unit_key(unit)

    def instance_scopes(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        """Concrete instance scopes over this index's storage expansion.

        Without an explicit budget, the wrapper and its expansion are cached for
        the index lifetime, keyed by the resolved unit and optional expansion
        scope, and never shared across projects. An explicit budget always
        builds a fresh expansion and a fresh wrapper.
        """
        unit_key = self._optional_unit_key(unit)
        cache_key = (unit_key, scope)
        if budget is None:
            cached = self._instance_scopes_cache.get(cache_key)
            if cached is not None:
                return cached
            expansion = self.storage_expansion(unit_key, scope=scope)
            view = ConcreteInstanceScopes(expansion, index=self)
            self._instance_scopes_cache[cache_key] = view
            return view
        expansion = self.storage_expansion(unit_key, budget=budget, scope=scope)
        return ConcreteInstanceScopes(expansion, index=self)

    def storage_expansion(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
        scope: StorageExpansionScope | None = None,
    ) -> StorageExpansion:
        """Full storage expansion for all units or one target-scoped unit.

        With ``unit=None`` and no explicit budget the project-wide expansion is
        cached. A unit without an explicit budget uses a cached target-scoped
        expansion; an explicit budget always builds a fresh scoped expansion.
        A ``scope`` restricts recording and budget accounting to one subject
        subtree and always builds a fresh expansion.
        """
        unit_key = self._optional_unit_key(unit)
        if scope is not None:
            key = (unit_key, scope)
            if budget is None:
                cached = self._scoped_storage_cache.get(key)
                if cached is not None:
                    return cached
            expansion = self._build_storage_expansion(
                targets=None if unit_key is None else (unit_key,),
                budget=budget,
                scope=scope,
            )
            if budget is None:
                self._scoped_storage_cache[key] = expansion
            return expansion
        if unit_key is None:
            if budget is None:
                return self._ensure_storage()
            return self._build_storage_expansion(targets=None, budget=budget)
        if budget is None:
            return self._ensure_scoped_storage(unit_key)
        return self._build_storage_expansion(targets=(unit_key,), budget=budget)

    def storage_inventory_for(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> StorageInventory:
        """The expanded storage inventory, scoped to one loaded unit when given."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None and budget is None:
            return self._ensure_storage().inventory
        return self.storage_expansion(unit_key, budget=budget).inventory

    def expanded_module_instances(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> tuple[ExpandedModuleInstance, ...]:
        """Expanded module invocations, optionally for one loaded unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None and budget is None:
            return self._ensure_storage().inventory.instances
        return self.storage_expansion(unit_key, budget=budget).inventory.instances

    def storage_locations(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> tuple[StorageLocation, ...]:
        """Unique effective leaf storage locations, optionally for one unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None and budget is None:
            return self._ensure_storage().inventory.locations
        return self.storage_expansion(unit_key, budget=budget).inventory.locations

    def unresolved_storage(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> tuple[StorageUnresolvedFact, ...]:
        """Explicit expanded-storage coverage gaps, optionally for one unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None and budget is None:
            return self._ensure_storage().inventory.unresolved
        return self.storage_expansion(unit_key, budget=budget).inventory.unresolved

    def parameter_bindings(
        self,
        unit: str | None = None,
        *,
        instance_path: tuple[str, ...] | None = None,
        formal: str | None = None,
        unresolved_only: bool = False,
        budget: StorageBudget | None = None,
    ) -> tuple[ResolvedParameterBinding, ...]:
        """Formal parameter bindings from expanded module instances.

        Filters by target unit, an instance path prefix, a folded formal name,
        or unresolved bindings only. The result preserves expansion order.
        """
        expansion = self.storage_expansion(unit, budget=budget)
        folded_formal = None if formal is None else fold_identifier(formal)
        bindings: list[ResolvedParameterBinding] = []
        for instance in expansion.inventory.instances:
            if instance_path is not None and instance.path[: len(instance_path)] != instance_path:
                continue
            for binding in instance.parameter_bindings:
                if folded_formal is not None and fold_identifier(binding.formal_name) != folded_formal:
                    continue
                if unresolved_only and binding.resolved:
                    continue
                bindings.append(binding)
        return tuple(bindings)

    def moduletype_instantiation_graph(
        self,
        unit: str | None = None,
    ) -> ModuleInstantiationGraph:
        """Static module-type instantiation graph over program and module-type nodes.

        With ``unit`` the graph holds that unit's program root and only the
        module-type definitions reachable from its resolved instances.
        """
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            self._ensure_definitions()
            unit_keys = self._ordered_unit_keys
        else:
            needed = self._moduletype_reachable_unit_keys(unit_key)
            unit_keys = tuple(current for current in self._ordered_unit_keys if current in needed)
            for current in unit_keys:
                self._ensure_unit_context(current)
        units = tuple(
            (self._mapping_by_unit[current_unit], current_unit, self._program_by_unit[current_unit])
            for current_unit in unit_keys
        )
        return build_moduletype_instantiation_graph(
            units,
            resolver=self._moduletype_resolver,
            definition_key_for_node=self._definition_node_keys,
            definition_lookup=lambda key: self._definitions_by_key.get(key),
            unit_key=unit_key,
        )

    def instantiation_graph(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> ModuleInstantiationGraph:
        """Concrete expanded instantiation graph derived from storage expansion."""
        unit_key = self._optional_unit_key(unit)
        expansion = self.storage_expansion(unit_key, budget=budget)
        instance_units = {instance.unit for instance in expansion.inventory.instances}
        for current in instance_units:
            self._ensure_unit_context(current)
        program_keys = {
            current_unit: self._definitions_by_node_id[id(self._program_by_unit[current_unit].code)]
            for current_unit in instance_units
        }
        return build_instantiation_graph(expansion, program_definition_keys=program_keys)

    def module_instantiation_graph(
        self,
        unit: str | None = None,
        *,
        budget: StorageBudget | None = None,
    ) -> ModuleInstantiationGraph:
        """Alias for :meth:`instantiation_graph`, the concrete expanded graph."""
        return self.instantiation_graph(unit, budget=budget)

    def target_visible_definitions(self, unit: str) -> tuple[ResolvedDefinition, ...]:
        """Winning definitions visible to *unit*, in merge order."""
        return self.target_view(unit).visible_definitions

    def ordered_merge_view(self, unit: str) -> OrderedMergeView:
        """The ordered merge view over *unit* and its direct dependencies.

        The target unit's own definitions come first, then resolved record and
        module-type definitions from each effective dependency in lookup order.
        Later same-name type declarations remain listed as shadowed entries.
        Loading closure is separate and available through
        :meth:`loading_closure`.
        """
        unit_key = self._required_unit_key(unit)
        cached = self._merge_view_cache.get(unit_key)
        if cached is not None:
            return cached
        mapping_key = self._mapping_by_unit[unit_key]
        owner_mapping_keys = (mapping_key, *self._lookup_dependencies.get(mapping_key, ()))
        seen_owners: set[str] = set()
        owners: list[str] = []
        entries: list[OrderedMergeEntry] = []
        blockers: dict[tuple[DefinitionNamespace, str], str] = {}
        for owner_mapping in owner_mapping_keys:
            if owner_mapping in seen_owners:
                continue
            seen_owners.add(owner_mapping)
            owner_unit = self._unit_by_mapping.get(owner_mapping)
            if owner_unit is None:
                continue
            self._ensure_unit_context(owner_unit)
            owners.append(owner_unit)
            owner_definitions = tuple(
                definition
                for definition in self._unit_definitions_for(owner_unit)
                if owner_mapping == mapping_key
                or definition.namespace in {DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE}
            )
            for definition in owner_definitions:
                selected = True
                shadowed_by: str | None = None
                if definition.namespace in {DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE}:
                    identity = (definition.namespace, fold_identifier(definition.name))
                    blocker = blockers.get(identity)
                    if blocker is not None:
                        selected = False
                        shadowed_by = blocker
                    else:
                        blockers[identity] = definition.key
                entries.append(
                    OrderedMergeEntry(
                        definition=definition,
                        owner=owner_unit,
                        selected=selected,
                        shadowed_by=shadowed_by,
                    )
                )
        result = OrderedMergeView(target=unit_key, owners=tuple(owners), entries=tuple(entries))
        self._merge_view_cache[unit_key] = result
        return result

    def loading_closure(self, unit: str) -> frozenset[str]:
        """Transitive loading-closure unit keys reachable from *unit*."""
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        cached = self._loading_closure_cache.get(unit_key)
        if cached is not None:
            return cached
        closure: set[str] = set()
        pending = [unit_key]
        while pending:
            current = pending.pop()
            if current in closure:
                continue
            closure.add(current)
            mapping_key = self._mapping_by_unit.get(current)
            if mapping_key is None:
                continue
            for dependency in self._lookup_dependencies.get(mapping_key, ()):
                dependency_unit = self._unit_by_mapping.get(dependency)
                if dependency_unit is not None and dependency_unit not in closure:
                    pending.append(dependency_unit)
        result = frozenset(closure)
        self._loading_closure_cache[unit_key] = result
        return result

    def module_tree(self, unit: str) -> ModuleTree:
        """The module tree for *unit*."""
        unit_key = self._required_unit_key(unit)
        return self._ensure_unit_module_tree(unit_key)

    def module_trees(self) -> dict[str, ModuleTree]:
        """Every loaded unit's module tree keyed by its unit identity key."""
        self._ensure_module_trees()
        return {key: self._module_trees[key] for key in sorted(self._module_trees)}


def _inside_moduletype_call(call: ResolvedCall) -> bool:
    return not call.instance_path and any(segment.startswith("TypeDef:") for segment in call.module_path)


def _literal_span(value: object) -> SourceSpan | None:
    if isinstance(value, (IntLiteral, FloatLiteral)):
        return value.span
    return None


def _expression_span(value: object) -> SourceSpan | None:
    if isinstance(value, _EXPRESSION_WITH_SPAN):
        return value.span
    return None
