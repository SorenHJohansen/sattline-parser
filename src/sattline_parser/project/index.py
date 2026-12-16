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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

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
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import (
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
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.sequence_declarations import collect_sequence_declarations
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import OwnerKey, RecordDef, TypeGraph, make_record_def
from sattline_parser.validation.typing import format_datatype, infer_expression_datatype

from .identity import UnitIdentity
from .instance_semantics import build_instance_call_sites
from .introspection import (
    ArgumentKind,
    CallArgumentFact,
    CallKind,
    ModuleNode,
    ModuleNodeKind,
    ModuleTree,
    OrderedMergeEntry,
    OrderedMergeView,
    ReferenceOrigin,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedReference,
    SymbolKind,
    UnresolvedReason,
)
from .models import GraphicsModel, SattLineProgram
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
    StorageInventory,
    StorageLocation,
    StorageUnitInput,
    StorageUnresolvedFact,
    build_storage_expansion,
)

__all__ = [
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
_BUILTIN_DEFINITION_OWNER = "<builtin>"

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


def _file_name(program: SattLineProgram) -> str:
    if program.source_path is not None:
        return program.source_path.name
    if program.code.origin_file:
        return program.code.origin_file
    return program.name


def _library_name(program: SattLineProgram) -> str | None:
    return program.library if program.library is not None else program.code.origin_lib


def _source_key(file: str, library: str | None) -> str:
    return f"{library}/{file}" if library else file


def _normalize_file_key(key: str) -> str:
    normalized = key.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return fold_identifier(normalized)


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
    active: list[str] = []
    if variable.global_var:
        active.append("global")
    for attribute in variable.attribute_order:
        if attribute not in active:
            active.append(attribute)
    flags = (
        ("const", variable.const),
        ("state", variable.state),
        ("opsave", variable.opsave),
        ("secure", variable.secure),
    )
    for name, enabled in flags:
        if enabled and name not in active:
            active.append(name)
    return tuple(active)


def _variable_segments(name: str, segments: Sequence[IdentifierSegment]) -> tuple[IdentifierSegment, ...]:
    parsed = tuple(segment for segment in segments if segment.spelling)
    if parsed:
        return parsed
    return tuple(segment for segment in parse_identifier_segments(name) if segment.spelling)


def _span_contains(span: SourceSpan | None, line: int, column: int | None) -> bool:
    if span is None or line != span.line:
        return False
    if column is None:
        return True
    length = max(1, span.end - span.start)
    return span.column <= column < span.column + length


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


@dataclass(slots=True)
class _RawCall:
    unit_key: str
    mapping_key: str
    call: FuncCall
    scope: Scope | None
    module_path: tuple[str, ...]
    origin: ReferenceOrigin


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
    graphics_source: str | None = None
    graphics_file: str | None = None
    graphics_library: str | None = None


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
    ) -> None:
        self._unit_key = unit_key
        self._unit_name = unit_name
        self._mapping_key = mapping_key
        self._datatype_resolver = datatype_resolver
        self._moduletype_resolver = moduletype_resolver
        self._merge_view = merge_view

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
        selection = self._moduletype_resolver.select(
            self._mapping_key,
            name,
            namespace=DefinitionNamespace.MODULETYPE,
        )
        if not selection.found or selection.definition is None:
            return None
        return selection.definition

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
        self._unit_by_mapping: dict[str, str] = {}
        self._mapping_by_unit: dict[str, str] = {}
        self._program_by_unit: dict[str, SattLineProgram] = {}
        self._unit_by_folded: dict[str, str] = {}
        for mapping_key, program in ordered:
            unit_key = UnitIdentity.of(program.name).key
            if unit_key in self._program_by_unit:
                unit_key = f"{unit_key}\x00{mapping_key}"
            self._unit_by_mapping[mapping_key] = unit_key
            self._mapping_by_unit[unit_key] = mapping_key
            self._program_by_unit[unit_key] = program
            self._unit_by_folded.setdefault(fold_identifier(unit_key), unit_key)
            self._unit_by_folded.setdefault(fold_identifier(program.name), unit_key)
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
        self._target_views: dict[str, TargetView] = {}
        self._contexts: dict[str, _UnitContext] = {}
        self._init_type_graph_caches()
        self._definitions_by_key: dict[str, ResolvedDefinition] = {}
        self._definitions_by_node_id: dict[int, str] = {}
        self._definitions_by_location: dict[tuple[str, tuple[str, ...], str], str] = {}
        self._definitions_list: list[ResolvedDefinition] = []
        self._reference_map: dict[str, tuple[ResolvedReference, ...]] = {}
        self._source_aliases: dict[str, str] = {}
        self._module_trees: dict[str, ModuleTree] = {}
        self._references_list: list[ResolvedReference] = []
        self._calls_list: list[ResolvedCall] = []
        self._semantic_sites: list[SemanticCallSite] = []
        self._semantic_units: dict[str, SemanticUnitContext] = {}
        self._semantic_facts = SemanticFacts()
        self._build()
        self._contexts.clear()
        self._definitions_by_node_id.clear()
        self._definitions_by_location.clear()
        self._finalize_index()

    def _finalize_index(self) -> None:
        self._definitions = self._sorted_definitions()
        defs_by_name: dict[str, list[ResolvedDefinition]] = {}
        for definition in self._definitions:
            defs_by_name.setdefault(fold_identifier(definition.name), []).append(definition)
        self._definitions_by_name: dict[str, tuple[ResolvedDefinition, ...]] = {
            key: tuple(value) for key, value in defs_by_name.items()
        }
        self._finalize_definition_indexes()
        self._finalize_references()
        self._finalize_calls()
        self._canonical_sources: dict[str, str] = {}
        for source in self._source_aliases.values():
            self._canonical_sources.setdefault(_normalize_file_key(source), source)
        self._index_storage_views()

    def _finalize_references(self) -> None:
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
            ): ref
            for ref in self._references_list
        }
        self._references = tuple(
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
        self._references_list = list(self._references)
        refs_by_target: dict[str, list[ResolvedReference]] = {}
        refs_by_source: dict[str, list[ResolvedReference]] = {}
        for reference in self._references:
            if reference.target_key is not None:
                refs_by_target.setdefault(reference.target_key, []).append(reference)
            refs_by_source.setdefault(reference.source, []).append(reference)
        self._reference_map = {key: tuple(value) for key, value in refs_by_target.items()}
        self._references_by_source: dict[str, tuple[ResolvedReference, ...]] = {
            key: tuple(value) for key, value in refs_by_source.items()
        }
        self._references_by_text: dict[str, list[ResolvedReference]] = {}
        for reference in self._references:
            self._references_by_text.setdefault(fold_identifier(reference.text), []).append(reference)

    def _finalize_calls(self) -> None:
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
            for call in self._calls_list
        }
        self._calls = tuple(
            sorted(
                unique_calls.values(),
                key=lambda call: (call.owner, call.offset, call.target or "", call.name, call.source),
            )
        )
        self._calls_list = list(self._calls)
        calls_by_source: dict[str, list[ResolvedCall]] = {}
        calls_by_name: dict[str, list[ResolvedCall]] = {}
        for call in self._calls:
            calls_by_source.setdefault(call.source, []).append(call)
            calls_by_name.setdefault(fold_identifier(call.name), []).append(call)
        self._calls_by_source: dict[str, tuple[ResolvedCall, ...]] = {
            key: tuple(value) for key, value in calls_by_source.items()
        }
        self._calls_by_folded_name: dict[str, tuple[ResolvedCall, ...]] = {
            key: tuple(value) for key, value in calls_by_name.items()
        }

    def _finalize_definition_indexes(self) -> None:
        defs_by_owner: dict[str, list[ResolvedDefinition]] = {}
        defs_by_source: dict[str, list[ResolvedDefinition]] = {}
        folded_definitions: list[tuple[ResolvedDefinition, str, str]] = []
        for definition in self._definitions:
            defs_by_owner.setdefault(definition.owner, []).append(definition)
            defs_by_source.setdefault(definition.source, []).append(definition)
            folded_definitions.append(
                (definition, fold_identifier(definition.name), fold_identifier(definition.display_path))
            )
        self._definitions_by_owner: dict[str, tuple[ResolvedDefinition, ...]] = {
            key: tuple(value) for key, value in defs_by_owner.items()
        }
        self._definitions_by_source: dict[str, tuple[ResolvedDefinition, ...]] = {
            key: tuple(value) for key, value in defs_by_source.items()
        }
        self._folded_definitions = tuple(folded_definitions)

    def _index_storage_views(self) -> None:
        instances_by_unit: dict[str, list[ExpandedModuleInstance]] = {}
        locations_by_unit: dict[str, list[StorageLocation]] = {}
        unresolved_by_unit: dict[str, list[StorageUnresolvedFact]] = {}
        for item in self._storage_inventory.instances:
            instances_by_unit.setdefault(item.unit, []).append(item)
        for location in self._storage_inventory.locations:
            locations_by_unit.setdefault(location.unit, []).append(location)
        for fact in self._storage_inventory.unresolved:
            unresolved_by_unit.setdefault(fact.unit, []).append(fact)
        self._storage_instances_by_unit = {key: tuple(value) for key, value in instances_by_unit.items()}
        self._storage_locations_by_unit = {key: tuple(value) for key, value in locations_by_unit.items()}
        self._storage_unresolved_by_unit = {key: tuple(value) for key, value in unresolved_by_unit.items()}

    def _init_type_graph_caches(self) -> None:
        self._type_graphs: dict[str, TypeGraph] = {}
        self._record_defs_cache: dict[tuple[OwnerKey, str], RecordDef] = {}
        self._builtin_field_definitions: dict[tuple[str, str], ResolvedDefinition] = {}
        self._storage_inventory = StorageInventory(instances=(), locations=(), unresolved=())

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

    def _register_code_source(self, ctx: _UnitContext) -> None:
        source = ctx.source
        file = ctx.file
        library = ctx.library
        stem = Path(file).stem
        for alias in (source, file, stem, ctx.program.name, ctx.unit_key, ctx.mapping_key):
            self._register_alias(alias, source)
        if library:
            for alias in (f"{library}/{file}", f"{library}/{stem}", f"{library}/{ctx.program.name}"):
                self._register_alias(alias, source)
        self._register_alias(file, source)

    def _build(self) -> None:
        for mapping_key, program in sorted(
            self._programs.items(),
            key=lambda item: (UnitIdentity.of(item[1].name).key, item[0], item[1].name),
        ):
            unit_key = self._unit_by_mapping[mapping_key]
            file = _file_name(program)
            library = _library_name(program)
            source = _source_key(file, library)
            view = TargetView(
                unit_key=unit_key,
                unit_name=program.name,
                mapping_key=mapping_key,
                datatype_resolver=self._datatype_resolver,
                moduletype_resolver=self._moduletype_resolver,
                merge_view=self.ordered_merge_view,
            )
            self._target_views[unit_key] = view
            builder = ScopeBuilder(program.code, target_view=view, owner=unit_key)
            root_scope = builder.build()
            selected_datatypes = tuple(
                (owner, definition)
                for owner, definition in self._datatype_resolver.selected_definitions(mapping_key)
                if owner is not None and owner != mapping_key
            )
            local_datatypes, _local_moduletypes = unit_declarations(program.code)
            owner_by_id: dict[int, OwnerKey] = {
                id(datatype): _project_owner_key(mapping_key) for datatype in local_datatypes
            }
            fallback_datatypes: list[DataType] = []
            for selected_owner, definition in selected_datatypes:
                owner_by_id[id(definition)] = _project_owner_key(selected_owner)
                fallback_datatypes.append(definition)

            type_graph = TypeGraph.from_datatypes(
                local_datatypes,
                fallback=fallback_datatypes,
                owner_of=_datatype_owner_lookup(owner_by_id),
                record_resolver=self._project_record_resolver,
            )
            self._type_graphs[unit_key] = type_graph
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
            self._register_code_source(ctx)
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
        for ctx in self._contexts.values():
            self._resolve_raw_facts(ctx)
        self._build_storage_expansion()
        self._semantic_sites.clear()
        self._semantic_units.clear()
        for ctx in self._contexts.values():
            self._module_trees[ctx.unit_key] = self._finalize_tree(ctx)

    def _storage_definition_key(
        self,
        owner: str,
        module_path: tuple[str, ...],
        name: str,
    ) -> str | None:
        return self._definitions_by_location.get((owner, module_path, fold_identifier(name)))

    def _build_storage_expansion(self) -> None:
        units = tuple(
            StorageUnitInput(
                mapping_key=ctx.mapping_key,
                unit_key=ctx.unit_key,
                program=ctx.program,
                type_graph=ctx.type_graph,
            )
            for ctx in self._contexts.values()
        )
        expansion = build_storage_expansion(
            units,
            moduletype_resolver=self._moduletype_resolver,
            definition_key_for_location=self._storage_definition_key,
            definition_key_for_node=self._definitions_by_node_id,
        )
        self._storage_inventory = expansion.inventory
        instance_sites = build_instance_call_sites(
            expansion,
            definition_key_for_location=self._storage_definition_key,
            definition_key_for_node=self._definitions_by_node_id,
            definition_lookup=lambda key: self._definitions_by_key.get(key),
        )
        generic_sites = tuple(site for site in self._semantic_sites if not _inside_moduletype_call(site.call))
        self._semantic_facts = build_semantic_facts(
            units=tuple(self._semantic_units.values()),
            call_sites=(*generic_sites, *instance_sites),
            definitions=tuple(self._definitions_list),
            instance_calls=tuple(site.call for site in instance_sites),
            expanded_code_blocks=tuple(
                (block.owner, block.module_path, block.modulecode) for block in expansion.code_blocks
            ),
        )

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
            owner=_BUILTIN_DEFINITION_OWNER,
            namespace=DefinitionNamespace.FIELD,
            kind=SymbolKind.FIELD,
            name=field_name,
            module_path=module_path,
            field_path=field_path,
            ordinal=0,
        )
        definition = ResolvedDefinition(
            key=key,
            owner=_BUILTIN_DEFINITION_OWNER,
            program=_BUILTIN_DEFINITION_OWNER,
            namespace=DefinitionNamespace.FIELD,
            name=field_name,
            kind=SymbolKind.FIELD,
            datatype=format_datatype(datatype),
            module_path=module_path,
            display_path=".".join((*module_path, field_name)),
            field_path=field_path,
            file=None,
            library=None,
            source=_BUILTIN_DEFINITION_OWNER,
            span=None,
            initializer=None,
            modifiers=(),
        )
        self._definitions_list.append(definition)
        self._definitions_by_key[key] = definition
        self._builtin_field_definitions[cache_key] = definition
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
        counter_key = (
            kind.value,
            fold_identifier(name),
            "/".join(fold_identifier(segment) for segment in (*module_path, *field_path)),
        )
        ordinal = ctx.key_counts.get(counter_key, 0)
        ctx.key_counts[counter_key] = ordinal + 1
        key = _definition_key(
            owner=ctx.unit_key,
            namespace=namespace,
            kind=kind,
            name=name,
            module_path=module_path,
            field_path=field_path,
            ordinal=ordinal,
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
        if node_id is not None:
            self._definitions_by_node_id.setdefault(node_id, key)
        if location_name is not None:
            self._definitions_by_location.setdefault(
                (ctx.unit_key, module_path, fold_identifier(location_name)),
                key,
            )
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
        parents = event.parents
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
        for alias in (source, file, Path(file).stem):
            self._register_alias(alias, source)
        if library:
            self._register_alias(f"{library}/{file}", source)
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
        source_path = program.source_path
        if source_path is None:
            return None
        extension = program.format.graphics_ext
        if extension is None:
            suffix = source_path.suffix.lower()
            if suffix == ".s":
                extension = ".g"
            elif suffix == ".x":
                extension = ".y"
            else:
                return None
        graphics_path = source_path.with_suffix(extension)
        file = graphics_path.name
        library = program.library if program.library is not None else program.code.origin_lib
        return _source_key(file, library), file, library

    def _resolve_raw_facts(self, ctx: _UnitContext) -> None:
        for raw in ctx.raw_references:
            self._resolve_reference(ctx, raw)
        for raw_call in ctx.raw_calls:
            self._resolve_call(ctx, raw_call)

    def _resolve_reference(self, ctx: _UnitContext, raw: _RawReference) -> None:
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
        self._references_list.append(reference)
        if raw.kind is SymbolKind.MODULETYPE and raw.tree_record is not None:
            raw.tree_record.target_key = target_key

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
        )

    def _resolve_moduletype_reference(self, ctx: _UnitContext, name: str) -> tuple[str | None, UnresolvedReason | None]:
        selection = self._moduletype_resolver.select(
            ctx.mapping_key,
            name,
            namespace=DefinitionNamespace.MODULETYPE,
        )
        if selection.found and selection.definition is not None:
            key = self._definitions_by_node_id.get(id(selection.definition))
            if key is not None:
                return key, None
        if selection.is_private:
            return None, UnresolvedReason.PRIVATE_DEFINITION
        return None, UnresolvedReason.NO_SELECTED_OWNER

    def _resolve_datatype_reference(self, ctx: _UnitContext, name: str) -> tuple[str | None, UnresolvedReason | None]:
        selection = self._datatype_resolver.select(
            ctx.mapping_key,
            name,
            namespace=DefinitionNamespace.DATATYPE,
        )
        if selection.found and selection.definition is not None:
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
        for level in scope.declaration_scopes():
            if level.kind is ScopeKind.FRAME:
                continue
            found = level.declarations.get(root.folded)
            if found is not None:
                return level, found
        return None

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

    def _resolve_call(self, ctx: _UnitContext, raw_call: _RawCall) -> None:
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
        self._calls_list.append(resolved_call)
        self._semantic_sites.append(
            SemanticCallSite(
                call=resolved_call,
                arguments=tuple(call.args),
                scope=raw_call.scope,
                type_graph=ctx.type_graph,
                program_code=ctx.program.code,
            )
        )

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
        return self._definitions

    @property
    def references(self) -> tuple[ResolvedReference, ...]:
        """Every resolved reference, in project order."""
        return self._references

    @property
    def calls(self) -> tuple[ResolvedCall, ...]:
        """Every resolved call, in project order."""
        return self._calls

    @property
    def semantic_facts(self) -> SemanticFacts:
        """Journal and event facts over the resolved calls and records."""
        return self._semantic_facts

    @property
    def journal_facts(self) -> JournalFacts:
        """Journal semantic facts in project order."""
        return self._semantic_facts.journal

    @property
    def event_facts(self) -> EventFacts:
        """Event semantic facts in project order."""
        return self._semantic_facts.event

    @property
    def semantic_call_relationships(self) -> tuple[SemanticCallRelationship, ...]:
        """Flattened read, write, registration, containment, resolution, and constraint facts."""
        return self._semantic_facts.relationships

    def definition(self, key: str) -> ResolvedDefinition | None:
        """The definition with declaration *key*, or ``None``."""
        return self._definitions_by_key.get(key)

    def definitions_of(
        self,
        name: str,
        *,
        kind: SymbolKind | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Every loaded declaration that writes *name*, in project order.

        Pass ``kind`` to select one declaration kind, such as only module-type
        definitions. Names compare using the language identifier fold.
        """
        sites = self._definitions_by_name.get(fold_identifier(name), ())
        if kind is None:
            return sites
        return tuple(site for site in sites if site.kind is kind)

    def definitions_by_suffix(
        self,
        suffix: str,
        *,
        kind: SymbolKind | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Definitions whose name or display path ends with *suffix*.

        Matching uses the language identifier fold. A suffix without a period
        matches declaration names and path segments; a dotted suffix matches the
        end of the display path.
        """
        folded_suffix = fold_identifier(suffix)
        cache_key = (folded_suffix, kind)
        cached = self._definition_suffix_cache.get(cache_key)
        if cached is not None:
            return cached
        matches = tuple(
            definition
            for definition, folded_name, folded_path in self._folded_definitions
            if (kind is None or definition.kind is kind)
            and (folded_name.endswith(folded_suffix) or folded_path.endswith(folded_suffix))
        )
        self._definition_suffix_cache[cache_key] = matches
        return matches

    def definitions_at(
        self,
        file_key: str,
        line: int,
        column: int | None = None,
    ) -> tuple[ResolvedDefinition, ...]:
        """Definitions whose span covers *line* and optional *column* in a file.

        ``file_key`` accepts the library-qualified file key, a bare file name,
        a stem, or the loaded unit name.
        """
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        return tuple(
            definition
            for definition in self._definitions_by_source.get(source, ())
            if _span_contains(definition.span, line, column)
        )

    def references_to(self, key: str) -> tuple[ResolvedReference, ...]:
        """Every reference whose selected target is declaration *key*."""
        return self._reference_map.get(key, ())

    def references_at(
        self,
        file_key: str,
        line: int,
        column: int | None = None,
    ) -> tuple[ResolvedReference, ...]:
        """References whose span covers *line* and optional *column* in a file."""
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        return tuple(
            reference
            for reference in self._references_by_source.get(source, ())
            if _span_contains(reference.span, line, column)
        )

    def usages_of(
        self,
        name: str,
        *,
        kind: SymbolKind | None = None,
    ) -> tuple[ResolvedReference, ...]:
        """References whose written text matches *name*.

        This answers by spelling, independent of resolution. Use
        :meth:`references_to` for references selected to one declaration key.
        """
        references = self._references_by_text.get(fold_identifier(name), ())
        if kind is None:
            return tuple(references)
        return tuple(reference for reference in references if reference.kind is kind)

    def calls_by_name(self, name: str) -> tuple[ResolvedCall, ...]:
        """Calls whose written name matches *name* under the language fold."""
        return self._calls_by_folded_name.get(fold_identifier(name), ())

    def calls_by_file(self, file_key: str) -> tuple[ResolvedCall, ...]:
        """Calls whose source file matches *file_key*."""
        source = self._resolve_file_key(file_key)
        if source is None:
            return ()
        return self._calls_by_source.get(source, ())

    def defined_names(self, *, kind: SymbolKind | None = None) -> tuple[str, ...]:
        """Every defined spelling that has at least one declaration site."""
        spellings: dict[str, str] = {}
        for definition in self._definitions:
            if kind is not None and definition.kind is not kind:
                continue
            key = fold_identifier(definition.name)
            current = spellings.get(key)
            if current is None or definition.name < current:
                spellings[key] = definition.name
        return tuple(spellings[key] for key in sorted(spellings))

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

    def type_graph(self, unit: str) -> TypeGraph:
        """The resolved record field graph for *unit*."""
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        return self._type_graphs[unit_key]

    @property
    def storage_inventory(self) -> StorageInventory:
        """Expanded instances, unique storage locations, and coverage gaps."""
        return self._storage_inventory

    @property
    def instance_calls(self) -> tuple[ResolvedCall, ...]:
        """Calls specialized once per concrete module-type invocation."""
        return self._semantic_facts.instance_calls

    def _optional_unit_key(self, unit: str | None) -> str | None:
        if unit is None:
            return None
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        return unit_key

    def storage_inventory_for(self, unit: str) -> StorageInventory:
        """The expanded storage inventory restricted to one loaded unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            return self._storage_inventory
        return StorageInventory(
            instances=self._storage_instances_by_unit.get(unit_key, ()),
            locations=self._storage_locations_by_unit.get(unit_key, ()),
            unresolved=self._storage_unresolved_by_unit.get(unit_key, ()),
        )

    def expanded_module_instances(
        self,
        unit: str | None = None,
    ) -> tuple[ExpandedModuleInstance, ...]:
        """Expanded module invocations, optionally for one loaded unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            return self._storage_inventory.instances
        return self._storage_instances_by_unit.get(unit_key, ())

    def storage_locations(self, unit: str | None = None) -> tuple[StorageLocation, ...]:
        """Unique effective leaf storage locations, optionally for one unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            return self._storage_inventory.locations
        return self._storage_locations_by_unit.get(unit_key, ())

    def unresolved_storage(self, unit: str | None = None) -> tuple[StorageUnresolvedFact, ...]:
        """Explicit expanded-storage coverage gaps, optionally for one unit."""
        unit_key = self._optional_unit_key(unit)
        if unit_key is None:
            return self._storage_inventory.unresolved
        return self._storage_unresolved_by_unit.get(unit_key, ())

    def target_visible_definitions(self, unit: str) -> tuple[ResolvedDefinition, ...]:
        """Winning definitions visible to *unit*, in merge order."""
        return self.target_view(unit).visible_definitions

    def ordered_merge_view(self, unit: str) -> OrderedMergeView:
        """The ordered merge view over *unit* and its direct dependencies.

        The target unit's own definitions come first, then resolved record and
        module-type definitions from each effective dependency in lookup order.
        Later same-name type declarations remain listed as shadowed entries.
        A first foreign private module type is not visible and still blocks a
        later same-name candidate, while the owning unit keeps its own private
        definitions. Loading closure is separate and available through
        :meth:`loading_closure`.
        """
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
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
            owners.append(owner_unit)
            owner_definitions = tuple(
                definition
                for definition in self._definitions_by_owner.get(owner_unit, ())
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
                    elif (
                        owner_mapping != mapping_key
                        and definition.namespace is DefinitionNamespace.MODULETYPE
                        and "private" in definition.modifiers
                    ):
                        blockers[identity] = definition.key
                        selected = False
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
        unit_key = self._resolve_unit(unit)
        if unit_key is None:
            raise KeyError(f"no loaded program {unit!r} in this project")
        return self._module_trees[unit_key]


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
