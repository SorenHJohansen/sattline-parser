"""Read-only concrete-instance scopes, resolutions, and occurrence views.

A module-type definition is a template, while an expanded module invocation is
one concrete runtime scope. This module projects the parser's expanded storage
runtime scopes through the public lexical-scope facade and returns shared
resolution outcomes with declaration identity, effective storage identity,
field path, datatype, mapping provenance, owning unit, and display/module
paths. It adds no analysis policy, findings, control-flow meaning, or effect
rule.

Scopes and occurrences are derived from one immutable
:class:`~sattline_parser.project.storage.StorageExpansion`. The owning
:class:`~sattline_parser.project.index.ProjectIndex` caches each default and
scoped wrapper for the index lifetime and never shares that cache across
projects; a wrapper built from an explicit expansion lives for the wrapper and
its builder expansion.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, TypeGuard

from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.expressions import Assignment, FuncCall, VarRef
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.models.walk import walk
from sattline_parser.module_selectors import canonical_module_segment, split_module_path_segments
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeLink,
    OutcomeReason,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.validation.public_scope import (
    LexicalScope,
    ScopeDeclaration,
    ScopeGlobalResolution,
    ScopeMapping,
    ScopeVariableResolution,
    lexical_scope_from_core,
)
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import RecordGraph, record_graph_from_core

from .occurrence import (
    InstanceAssignmentOccurrence,
    InstanceCallOccurrence,
    InstanceOccurrence,
    InstanceOccurrences,
    InstanceReferenceOccurrence,
)
from .outcome_adapters import adapt_expanded_module_instance
from .storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageBudget,
    StorageExpansion,
    StorageExpansionRuntime,
    StorageExpansionScope,
    StorageInstanceKind,
    StorageLocation,
    StorageScopeSnapshot,
    StorageUnresolvedFact,
    storage_expansion_runtime,
)

if TYPE_CHECKING:
    from .index import ProjectIndex
    from .project import SattLineProject

__all__ = [
    "ConcreteInstanceScope",
    "ConcreteInstanceScopes",
    "InstanceBindingResolution",
    "InstanceScopeResolution",
    "InstanceVariableResolution",
    "instance_scopes",
]


@dataclass(frozen=True, slots=True)
class InstanceScopeResolution:
    """Result of resolving one concrete instance path to its lexical scope."""

    outcome: ResolutionOutcome
    scope: ConcreteInstanceScope | None = None
    instance: ExpandedModuleInstance | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the path selected an expanded concrete instance scope."""
        return self.scope is not None

    @property
    def owner(self) -> str | None:
        return self.outcome.owner

    @property
    def library(self) -> str | None:
        return self.outcome.library

    @property
    def path(self) -> tuple[str, ...]:
        return self.outcome.path


@dataclass(frozen=True, slots=True)
class InstanceVariableResolution:
    """Concrete resolution of one variable or ``GLOBAL`` reference.

    ``declaration_key`` and ``declaration`` identify the declaration selected
    at the reference site. ``storage`` is the effective storage identity after
    parameter aliases and field offsets are followed. ``mapping``,
    ``mapping_text``, and ``alias_chain`` preserve mapping provenance, including
    the written ``GLOBAL`` or literal source, while ``display_path`` and
    ``module_path`` name the effective storage path. ``field_path`` is the
    field path below the storage root, in source spelling when the expanded
    location records it.
    """

    outcome: ResolutionOutcome
    instance_path: tuple[str, ...]
    reference_path: tuple[str, ...]
    declaration_path: tuple[str, ...]
    module_path: tuple[str, ...]
    display_path: str
    declaration_key: str | None
    declaration: ScopeDeclaration | None
    declaration_unit: str | None
    storage: OutcomeStorage | None
    field_path: tuple[str, ...]
    datatype: str | None
    mapping: ScopeMapping | None
    mapping_text: str | None
    alias_chain: tuple[OutcomeLink, ...]
    alias_depth: int | None
    source_name: str | None
    literal_value: InitValue | None
    converted: bool
    owning_unit: str | None
    library: str | None
    parameter_binding: ResolvedParameterBinding | None
    span: SourceSpan | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the reference selected a declaration or literal."""
        return self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def source_storage(self) -> OutcomeStorage | None:
        """The effective storage identity, matching the shared outcome payload."""
        return self.storage

    @property
    def reference_display_path(self) -> str:
        """The qualified reference path at the concrete use site."""
        return ".".join((*self.instance_path, *self.reference_path))


@dataclass(frozen=True, slots=True)
class InstanceBindingResolution:
    """Concrete resolution of one formal parameter mapping binding."""

    outcome: ResolutionOutcome
    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    formal_name: str
    declaration_path: tuple[str, ...]
    declaration_key: str | None
    declaration_unit: str | None
    formal: ScopeDeclaration | None
    formal_datatype: str | None
    storage: OutcomeStorage | None
    field_path: tuple[str, ...]
    source_field_path: tuple[str, ...]
    display_path: str | None
    datatype: str | None
    mapping: ScopeMapping | None
    mapping_text: str | None
    alias_chain: tuple[OutcomeLink, ...]
    alias_depth: int | None
    source_name: str | None
    literal_value: InitValue | None
    converted: bool
    owning_unit: str | None
    library: str | None
    parameter_binding: ResolvedParameterBinding | None
    span: SourceSpan | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the mapping resolved to storage or a valid literal."""
        return self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def source_storage(self) -> OutcomeStorage | None:
        """The effective source storage identity, when the binding has one."""
        return self.storage

    @property
    def mapping_display_path(self) -> str | None:
        """The canonical display path of the resolved mapping source storage."""
        return self.display_path


@dataclass(frozen=True, slots=True)
class _StorageDetails:
    outcome: ResolutionOutcome
    storage: OutcomeStorage | None
    location: StorageLocation | None
    module_path: tuple[str, ...]
    display_path: str | None
    field_path: tuple[str, ...]
    datatype: str | None
    owning_unit: str
    library: str | None


@dataclass(frozen=True, slots=True)
class ConcreteInstanceScope:
    """Read-only lexical scope and resolved facts for one concrete instance.

    Instances are obtained from :class:`ConcreteInstanceScopes` or
    :meth:`ConcreteInstanceScopes.scope_at`. ``lexical_scope`` wraps the same
    concrete runtime scope the expansion used, including its caller chain and
    effective parameter mappings.
    """

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    unit: str
    program: str
    library: str | None
    source_unit: str
    source_program: str
    kind: StorageInstanceKind
    name: str
    moduletype_name: str | None
    moduletype_key: str | None
    moduletype_owner: str | None
    parameter_bindings: tuple[ResolvedParameterBinding, ...]
    lexical_scope: LexicalScope
    record_graph: RecordGraph
    span: SourceSpan | None
    _collection: ConcreteInstanceScopes = field(repr=False, compare=False)
    _snapshot: StorageScopeSnapshot = field(repr=False, compare=False)

    @property
    def display_path(self) -> str:
        """The concrete invocation path joined for display."""
        return ".".join(self.instance_path)

    @property
    def owning_unit(self) -> str:
        """The runtime unit key that owns this concrete scope's storage."""
        return self.unit

    @property
    def declarations(self) -> Mapping[str, ScopeDeclaration]:
        """Read-only concrete scope declarations keyed by folded name."""
        return self.lexical_scope.declarations

    @property
    def parameters(self) -> tuple[ScopeDeclaration, ...]:
        """Concrete formal declarations in declaration order."""
        return self.lexical_scope.parameters

    @property
    def mappings(self) -> tuple[ScopeMapping, ...]:
        """Ordered concrete mapping entries, including inactive entries."""
        return self.lexical_scope.mappings

    def resolve_variable(self, source: object) -> InstanceVariableResolution:
        """Resolve one variable reference in this concrete scope."""
        return self._collection.resolve_snapshot_variable(self._snapshot, source)

    def resolve_global(self, source: object) -> InstanceVariableResolution:
        """Resolve one ``GLOBAL`` source by climbing concrete caller scopes."""
        return self._collection.resolve_snapshot_global(self._snapshot, source)

    def resolve_mapping(
        self,
        formal: object,
        *,
        occurrence_index: int | None = None,
    ) -> InstanceBindingResolution:
        """Resolve one formal mapping entry of this concrete scope."""
        return self._collection.resolve_snapshot_mapping(
            self._snapshot,
            formal,
            occurrence_index=occurrence_index,
        )

    def parameter_binding(
        self,
        formal: object,
        *,
        occurrence_index: int | None = None,
    ) -> ResolvedParameterBinding | None:
        """Return the matching expanded parameter binding, when present."""
        return self._collection.find_snapshot_parameter_binding(
            self._snapshot,
            _formal_name(formal),
            occurrence_index=occurrence_index,
        )


class ConcreteInstanceScopes:
    """Read-only concrete instance scopes over one storage expansion.

    Build through :func:`instance_scopes`, :meth:`ProjectIndex.instance_scopes`,
    :meth:`SattLineProject.instance_scopes`, or :meth:`from_expansion`. The
    wrapper owns no cross-project state. Occurrence views are built once per
    wrapper and filtered views preserve expansion order.
    """

    def __init__(
        self,
        expansion: StorageExpansion,
        *,
        index: ProjectIndex | None = None,
    ) -> None:
        self._expansion = expansion
        self._index = index
        runtime = storage_expansion_runtime(expansion)
        if runtime is None:
            raise ValueError("concrete instance scopes require a parser-built StorageExpansion with runtime scope data")
        self._runtime: StorageExpansionRuntime = runtime
        self._snapshots: dict[tuple[str, ...], StorageScopeSnapshot] = {}
        self._snapshots_by_unit: dict[tuple[str, tuple[str, ...]], StorageScopeSnapshot] = {}
        self._scope_units: dict[int, tuple[str, str]] = {}
        for snapshot in runtime.scopes:
            key = _canonical_path(snapshot.path)
            self._snapshots.setdefault(key, snapshot)
            self._snapshots_by_unit.setdefault((snapshot.runtime_unit.unit_key, key), snapshot)
            self._scope_units[id(snapshot.scope)] = (
                snapshot.ast_unit.unit_key,
                snapshot.runtime_unit.unit_key,
            )
        self._instances: dict[tuple[str, ...], ExpandedModuleInstance] = {}
        self._instances_by_unit: dict[tuple[str, tuple[str, ...]], ExpandedModuleInstance] = {}
        for instance in expansion.inventory.instances:
            key = _canonical_path(instance.path)
            self._instances.setdefault(key, instance)
            self._instances_by_unit.setdefault((instance.unit, key), instance)
        self._locations: dict[tuple[object, ...], StorageLocation] = {}
        for location in expansion.inventory.locations:
            storage = location.storage
            self._locations.setdefault(
                (
                    storage.owner or None,
                    tuple(storage.module_path),
                    tuple(storage.folded_segments),
                    tuple(storage.field_offset.folded_segments),
                ),
                location,
            )
        self._scope_cache: dict[tuple[str, tuple[str, ...]], ConcreteInstanceScope] = {}
        self._lexical_cache: dict[int, LexicalScope] = {}
        self._resolution_scopes: dict[int, Scope] = {}
        self._record_graph_cache: dict[int, RecordGraph] = {}
        self._unit_key_cache: dict[str, str] = {}
        self._full_occurrences: InstanceOccurrences | None = None
        self._occurrence_cache: dict[
            tuple[str | None, tuple[str, ...] | None],
            InstanceOccurrences,
        ] = {}

    @classmethod
    def from_expansion(cls, expansion: StorageExpansion) -> ConcreteInstanceScopes:
        """Build a scope view directly over one parser-built expansion."""
        return cls(expansion)

    @property
    def expansion(self) -> StorageExpansion:
        """The immutable storage expansion this view reads."""
        return self._expansion

    @property
    def budget_exhausted(self) -> bool:
        """Whether the underlying expansion recorded a subject budget limit."""
        return self._expansion.budget_exhausted

    @property
    def unresolved(self) -> tuple[StorageUnresolvedFact, ...]:
        """Explicit coverage gaps recorded by the underlying expansion."""
        return self._expansion.inventory.unresolved

    @property
    def scopes(self) -> tuple[ConcreteInstanceScope, ...]:
        """Resolved concrete scopes in expansion instance order."""
        result: list[ConcreteInstanceScope] = []
        for instance in self._expansion.inventory.instances:
            snapshot = self._snapshots_by_unit.get((instance.unit, _canonical_path(instance.path)))
            if snapshot is None:
                continue
            result.append(self._scope_for_snapshot(snapshot))
        return tuple(result)

    def scope_at(self, instance_path: str | Sequence[str]) -> InstanceScopeResolution:
        """Resolve one concrete instance path with an explicit outcome."""
        path = _instance_path(instance_path)
        key = _canonical_path(path)
        snapshot = self._snapshots.get(key)
        if snapshot is not None:
            scope = self._scope_for_snapshot(snapshot)
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=scope.name or scope.display_path or None,
                owner=scope.unit,
                unit=scope.unit,
                library=scope.library,
                path=scope.instance_path,
                scope=scope.lexical_scope.kind.value,
            )
            return InstanceScopeResolution(outcome=outcome, scope=scope)
        instance = self._instances.get(key)
        if instance is not None:
            outcome = adapt_expanded_module_instance(instance, scope="instance_scope")
            return InstanceScopeResolution(outcome=outcome, instance=instance)
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=OutcomeReason.SCOPE_MISSING,
            target=".".join(path) or None,
            path=path,
            scope="instance_scope",
            detail=f"no concrete instance at path {'.'.join(path)!r}",
        )
        return InstanceScopeResolution(outcome=outcome)

    def resolve_variable(
        self,
        instance_path: str | Sequence[str],
        source: object,
    ) -> InstanceVariableResolution:
        """Resolve a variable reference at one concrete instance path."""
        resolution = self.scope_at(instance_path)
        if resolution.scope is not None:
            return resolution.scope.resolve_variable(source)
        return self._unknown_variable_resolution(instance_path, source, resolution.outcome)

    def resolve_global(
        self,
        instance_path: str | Sequence[str],
        source: object,
    ) -> InstanceVariableResolution:
        """Resolve a ``GLOBAL`` source from one concrete instance path."""
        resolution = self.scope_at(instance_path)
        if resolution.scope is not None:
            return resolution.scope.resolve_global(source)
        return self._unknown_variable_resolution(instance_path, source, resolution.outcome)

    def resolve_mapping(
        self,
        instance_path: str | Sequence[str],
        formal: object,
        *,
        occurrence_index: int | None = None,
    ) -> InstanceBindingResolution:
        """Resolve a formal mapping entry at one concrete instance path."""
        resolution = self.scope_at(instance_path)
        if resolution.scope is not None:
            return resolution.scope.resolve_mapping(formal, occurrence_index=occurrence_index)
        path = _instance_path(instance_path)
        return InstanceBindingResolution(
            outcome=resolution.outcome,
            instance_path=resolution.path or path,
            module_path=tuple(resolution.path),
            formal_name=_formal_name(formal),
            declaration_path=(),
            declaration_key=None,
            declaration_unit=None,
            formal=None,
            formal_datatype=None,
            storage=None,
            field_path=(),
            source_field_path=(),
            display_path=None,
            datatype=None,
            mapping=None,
            mapping_text=None,
            alias_chain=(),
            alias_depth=None,
            source_name=None,
            literal_value=None,
            converted=False,
            owning_unit=None,
            library=resolution.outcome.library,
            parameter_binding=None,
        )

    def occurrences(
        self,
        instance_path: str | Sequence[str] | None = None,
        *,
        unit: str | None = None,
    ) -> InstanceOccurrences:
        """Ordered reference, assignment, and call views over expanded code."""
        unit_key = None if unit is None else self._resolve_unit_key(unit)
        prefix = None if instance_path is None else _canonical_path(_instance_path(instance_path))
        cache_key = (unit_key, prefix)
        filtered = self._occurrence_cache.get(cache_key)
        if filtered is not None:
            return filtered
        base = self._full_occurrences
        if base is None:
            base = self._build_occurrences()
            self._full_occurrences = base
        if cache_key == (None, None):
            self._occurrence_cache[cache_key] = base
            return base
        selected = tuple(
            occurrence
            for occurrence in base.occurrences
            if (unit_key is None or occurrence.owner == unit_key)
            and (prefix is None or _canonical_path(occurrence.instance_path[: len(prefix)]) == prefix)
        )
        result = InstanceOccurrences(occurrences=selected, budget_exhausted=base.budget_exhausted)
        self._occurrence_cache[cache_key] = result
        return result

    def _resolve_unit_key(self, unit: str) -> str:
        cached = self._unit_key_cache.get(unit)
        if cached is not None:
            return cached
        if self._index is not None:
            try:
                resolved = self._index.target_view(unit).unit
            except KeyError:
                raise KeyError(f"no loaded program {unit!r} in this project") from None
        else:
            resolved = self._resolve_runtime_unit_key(unit)
        self._unit_key_cache[unit] = resolved
        return resolved

    def _resolve_runtime_unit_key(self, unit: str) -> str:
        unit_keys = {snapshot.runtime_unit.unit_key for snapshot in self._runtime.scopes}
        if unit in unit_keys:
            return unit
        folded = fold_identifier(unit)
        matches = {
            snapshot.runtime_unit.unit_key
            for snapshot in self._runtime.scopes
            if fold_identifier(snapshot.runtime_unit.unit_key) == folded
            or fold_identifier(snapshot.runtime_unit.program.name) == folded
        }
        if len(matches) == 1:
            return next(iter(matches))
        raise KeyError(f"no loaded program {unit!r} in this project")

    def _scope_for_snapshot(self, snapshot: StorageScopeSnapshot) -> ConcreteInstanceScope:
        path_key = _canonical_path(snapshot.path)
        cache_key = (snapshot.runtime_unit.unit_key, path_key)
        cached = self._scope_cache.get(cache_key)
        if cached is not None:
            return cached
        instance = self._instances_by_unit.get(cache_key)
        lexical = self._lexical_for_core(snapshot.scope)
        record_graph = self._record_graph_for_snapshot(snapshot)
        if instance is not None:
            kind = instance.kind
            name = instance.name
            moduletype_name = instance.moduletype_name
            moduletype_key = instance.moduletype_key
            moduletype_owner = instance.moduletype_owner
            bindings = instance.parameter_bindings
            span = instance.span
        else:
            kind = _instance_kind(snapshot.scope.kind)
            name = snapshot.path[-1] if snapshot.path else ""
            moduletype_name = None
            moduletype_key = None
            moduletype_owner = None
            bindings = ()
            span = None
        scope = ConcreteInstanceScope(
            instance_path=snapshot.path,
            module_path=snapshot.scope.module_path,
            unit=snapshot.runtime_unit.unit_key,
            program=snapshot.runtime_unit.program.name,
            library=_snapshot_library(snapshot),
            source_unit=snapshot.ast_unit.unit_key,
            source_program=snapshot.ast_unit.program.name,
            kind=kind,
            name=name,
            moduletype_name=moduletype_name,
            moduletype_key=moduletype_key,
            moduletype_owner=moduletype_owner,
            parameter_bindings=bindings,
            lexical_scope=lexical,
            record_graph=record_graph,
            span=span,
            _collection=self,
            _snapshot=snapshot,
        )
        self._scope_cache[cache_key] = scope
        return scope

    def _lexical_for_core(self, core_scope: Scope) -> LexicalScope:
        key = id(core_scope)
        cached = self._lexical_cache.get(key)
        if cached is None:
            cached = lexical_scope_from_core(core_scope)
            self._lexical_cache[key] = cached
        return cached

    def _variable_scope_for_snapshot(self, snapshot: StorageScopeSnapshot) -> Scope:
        if snapshot.scope.kind is not ScopeKind.FRAME:
            return snapshot.scope
        key = id(snapshot.scope)
        cached = self._resolution_scopes.get(key)
        if cached is None:
            original = snapshot.scope
            cached = Scope(
                parent=original.parent,
                owner=original.owner,
                module_path=original.module_path,
                kind=ScopeKind.BASE_PICTURE,
                declarations=original.declarations,
                mappings=original.mappings,
                origin=original.origin,
                parameters=tuple(original.parameters),
                sequence_declarations=original.sequence_declarations,
            )
            self._resolution_scopes[key] = cached
            self._scope_units.setdefault(
                id(cached),
                self._scope_units.get(key, (snapshot.ast_unit.unit_key, snapshot.runtime_unit.unit_key)),
            )
        return cached

    def _record_graph_for_snapshot(self, snapshot: StorageScopeSnapshot) -> RecordGraph:
        key = id(snapshot.type_graph)
        cached = self._record_graph_cache.get(key)
        if cached is None:
            cached = record_graph_from_core(snapshot.type_graph)
            self._record_graph_cache[key] = cached
        return cached

    def _match_location(self, storage: OutcomeStorage | None) -> StorageLocation | None:
        if storage is None:
            return None
        key = (
            storage.owner or None,
            tuple(storage.module_path),
            tuple(storage.segments),
            tuple(storage.field_offset),
        )
        return self._locations.get(key)

    def _storage_details(
        self,
        snapshot: StorageScopeSnapshot,
        outcome: ResolutionOutcome,
        segments: tuple[IdentifierSegment, ...],
        *,
        reference_base: tuple[str, ...],
        fallback_to_reference: bool,
        field_path_override: tuple[str, ...] | None = None,
    ) -> _StorageDetails:
        raw_storage = outcome.source_storage
        location = self._match_location(raw_storage)
        library = _snapshot_library(snapshot)
        if location is not None and location.library is not None:
            library = location.library
        storage = raw_storage
        if storage is not None and storage.library is None:
            storage = replace(storage, library=library)
        normalized = replace(
            outcome,
            library=outcome.library if outcome.library is not None else library,
            source_storage=storage if storage is not None else outcome.source_storage,
        )
        if location is not None:
            module_path = location.module_path
            display_path = location.display_path
            field_path = location.field_path
            datatype = normalized.datatype if normalized.datatype is not None else location.datatype
            owning_unit = location.unit
        else:
            module_path = tuple(storage.module_path) if storage is not None else tuple(snapshot.scope.module_path)
            if storage is not None and normalized.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}:
                display_path: str | None = ".".join((*storage.module_path, *storage.segments))
            elif fallback_to_reference:
                display_path = ".".join((*reference_base, *(segment.spelling for segment in segments)))
            else:
                display_path = None
            field_path = (
                field_path_override
                if field_path_override is not None
                else tuple(segment.spelling for segment in segments[1:])
            )
            datatype = normalized.datatype
            owning_unit = (
                storage.owner if storage is not None and storage.owner is not None else snapshot.runtime_unit.unit_key
            )
        if field_path_override is not None:
            field_path = field_path_override
        return _StorageDetails(
            outcome=normalized,
            storage=storage,
            location=location,
            module_path=module_path,
            display_path=display_path,
            field_path=field_path,
            datatype=datatype,
            owning_unit=owning_unit,
            library=library,
        )

    def _declaration_identity(
        self,
        snapshot: StorageScopeSnapshot,
        declaring_scope: Scope | None,
        declaration: ScopeDeclaration | None,
    ) -> tuple[str | None, str | None, tuple[str, ...]]:
        if declaration is None:
            return None, None, ()
        scope = declaring_scope if declaring_scope is not None else snapshot.scope
        key: str | None = None
        variable = declaration.declaration
        if variable is not None and self._runtime.definition_key_for_node is not None:
            key = self._runtime.definition_key_for_node.get(id(variable))
        if key is None and self._runtime.definition_key_for_location is not None:
            ast_unit, runtime_unit = self._scope_units.get(
                id(scope),
                (snapshot.ast_unit.unit_key, snapshot.runtime_unit.unit_key),
            )
            if ast_unit == runtime_unit:
                key = self._runtime.definition_key_for_location(
                    scope.owner,
                    scope.module_path,
                    declaration.name,
                )
        unit = self._scope_units.get(id(scope), (snapshot.ast_unit.unit_key, snapshot.runtime_unit.unit_key))[0]
        return key, unit, scope.module_path

    def find_snapshot_parameter_binding(
        self,
        snapshot: StorageScopeSnapshot,
        formal_name: str,
        *,
        occurrence_index: int | None,
    ) -> ResolvedParameterBinding | None:
        instance = self._instances_by_unit.get((snapshot.runtime_unit.unit_key, _canonical_path(snapshot.path)))
        if instance is None:
            return None
        wanted = fold_identifier(formal_name)
        matches = [binding for binding in instance.parameter_bindings if fold_identifier(binding.formal_name) == wanted]
        if occurrence_index is not None:
            matches = [binding for binding in matches if binding.position == occurrence_index + 1]
        return matches[0] if matches else None

    def _binding_for_mapping(
        self,
        snapshot: StorageScopeSnapshot,
        mapping: ScopeMapping | None,
    ) -> ResolvedParameterBinding | None:
        if mapping is None:
            return None
        return self.find_snapshot_parameter_binding(
            snapshot,
            mapping.target_name,
            occurrence_index=mapping.occurrence_index,
        )

    def _find_declaring_scope(
        self,
        snapshot: StorageScopeSnapshot,
        segments: tuple[IdentifierSegment, ...],
        declaration: ScopeDeclaration | None,
    ) -> Scope | None:
        if declaration is None:
            return None
        first_segment = ".".join(segment.spelling for segment in segments[:1])
        details = snapshot.scope.lookup_declaration_details(first_segment)
        if details.scope is not None and details.variable is declaration.declaration:
            return details.scope
        folded_name = fold_identifier(declaration.name)
        return next(
            (
                level
                for level in snapshot.scope.declaration_scopes()
                if level.kind is not ScopeKind.FRAME and level.declarations.get(folded_name) is declaration.declaration
            ),
            snapshot.scope,
        )

    def _finish_variable_resolution(
        self,
        snapshot: StorageScopeSnapshot,
        source: object,
        resolution: ScopeVariableResolution,
        *,
        segments: tuple[IdentifierSegment, ...],
        reference_base: tuple[str, ...],
        declaring_scope: Scope | None,
    ) -> InstanceVariableResolution:
        details = self._storage_details(
            snapshot,
            resolution.outcome,
            segments,
            reference_base=reference_base,
            fallback_to_reference=True,
        )
        declaration_key, declaration_unit, declaration_path = self._declaration_identity(
            snapshot,
            declaring_scope,
            resolution.declaration,
        )
        mapping = resolution.mapping
        span = source.span if isinstance(source, VarRef) else None
        return InstanceVariableResolution(
            outcome=details.outcome,
            instance_path=snapshot.path,
            reference_path=tuple(segment.spelling for segment in segments),
            declaration_path=declaration_path,
            module_path=details.module_path,
            display_path=details.display_path or ".".join(reference_base),
            declaration_key=declaration_key,
            declaration=resolution.declaration,
            declaration_unit=declaration_unit,
            storage=details.storage,
            field_path=details.field_path,
            datatype=details.datatype,
            mapping=mapping,
            mapping_text=None if mapping is None else mapping.source_text,
            alias_chain=resolution.alias_chain,
            alias_depth=resolution.alias_depth,
            source_name=resolution.source_name,
            literal_value=resolution.literal_value,
            converted=resolution.converted,
            owning_unit=details.owning_unit,
            library=details.library,
            parameter_binding=self._binding_for_mapping(snapshot, mapping),
            span=span,
        )

    def resolve_snapshot_variable(
        self,
        snapshot: StorageScopeSnapshot,
        source: object,
    ) -> InstanceVariableResolution:
        segments = _reference_segments(source)
        lexical = self._lexical_for_core(self._variable_scope_for_snapshot(snapshot))
        record_graph = self._record_graph_for_snapshot(snapshot)
        resolution = lexical.resolve_variable(source, record_graph=record_graph)
        declaring_scope = self._find_declaring_scope(snapshot, segments, resolution.declaration)
        reference_base = snapshot.scope.module_path
        return self._finish_variable_resolution(
            snapshot,
            source,
            resolution,
            segments=segments,
            reference_base=reference_base,
            declaring_scope=declaring_scope,
        )

    def resolve_snapshot_global(
        self,
        snapshot: StorageScopeSnapshot,
        source: object,
    ) -> InstanceVariableResolution:
        segments = _reference_segments(source)
        lexical = self._lexical_for_core(snapshot.scope)
        record_graph = self._record_graph_for_snapshot(snapshot)
        result: ScopeGlobalResolution = lexical.resolve_global(source, record_graph=record_graph)
        declaring_scope = self._find_declaring_scope(snapshot, segments[:1], result.declaration)
        reference_base = declaring_scope.module_path if declaring_scope is not None else snapshot.scope.module_path
        details = self._storage_details(
            snapshot,
            result.outcome,
            segments,
            reference_base=reference_base,
            fallback_to_reference=True,
        )
        declaration_key, declaration_unit, declaration_path = self._declaration_identity(
            snapshot,
            declaring_scope,
            result.declaration,
        )
        span = source.span if isinstance(source, VarRef) else None
        return InstanceVariableResolution(
            outcome=details.outcome,
            instance_path=snapshot.path,
            reference_path=tuple(segment.spelling for segment in segments),
            declaration_path=declaration_path,
            module_path=details.module_path,
            display_path=details.display_path or ".".join(reference_base),
            declaration_key=declaration_key,
            declaration=result.declaration,
            declaration_unit=declaration_unit,
            storage=details.storage,
            field_path=details.field_path,
            datatype=details.datatype,
            mapping=None,
            mapping_text=None,
            alias_chain=result.alias_chain,
            alias_depth=result.alias_depth,
            source_name=segments[-1].spelling if segments else None,
            literal_value=None,
            converted=False,
            owning_unit=details.owning_unit,
            library=details.library,
            parameter_binding=None,
            span=span,
        )

    def resolve_snapshot_mapping(
        self,
        snapshot: StorageScopeSnapshot,
        formal: object,
        *,
        occurrence_index: int | None,
    ) -> InstanceBindingResolution:
        segments = _reference_segments(formal)
        lexical = self._lexical_for_core(snapshot.scope)
        record_graph = self._record_graph_for_snapshot(snapshot)
        resolution = lexical.resolve_mapping(
            formal,
            occurrence_index=occurrence_index,
            record_graph=record_graph,
        )
        details = self._storage_details(
            snapshot,
            resolution.outcome,
            segments,
            reference_base=snapshot.scope.module_path,
            fallback_to_reference=False,
            field_path_override=tuple(resolution.field_offset),
        )
        formal_declaration = resolution.formal
        declaration_key, declaration_unit, declaration_path = self._declaration_identity(
            snapshot,
            snapshot.scope,
            formal_declaration,
        )
        mapping = resolution.mapping
        formal_name = mapping.target_name if mapping is not None else _formal_name(formal)
        formal_datatype = None if formal_declaration is None else formal_declaration.datatype_text
        if details.storage is not None:
            source_field_path = (
                details.location.field_path if details.location is not None else tuple(details.storage.field_offset)
            )
        else:
            source_field_path = ()
        span = formal.span if isinstance(formal, VarRef) else None
        return InstanceBindingResolution(
            outcome=details.outcome,
            instance_path=snapshot.path,
            module_path=details.module_path,
            formal_name=formal_name,
            declaration_path=declaration_path,
            declaration_key=declaration_key,
            declaration_unit=declaration_unit,
            formal=formal_declaration,
            formal_datatype=formal_datatype,
            storage=details.storage,
            field_path=details.field_path,
            source_field_path=source_field_path,
            display_path=details.display_path,
            datatype=details.datatype,
            mapping=mapping,
            mapping_text=None if mapping is None else mapping.source_text,
            alias_chain=resolution.alias_chain,
            alias_depth=resolution.alias_depth,
            source_name=resolution.source_name,
            literal_value=resolution.literal_value,
            converted=resolution.converted,
            owning_unit=details.owning_unit,
            library=details.library,
            parameter_binding=self._binding_for_mapping(snapshot, mapping),
            span=span,
        )

    def _unknown_variable_resolution(
        self,
        instance_path: str | Sequence[str],
        source: object,
        outcome: ResolutionOutcome,
    ) -> InstanceVariableResolution:
        path = _instance_path(instance_path)
        segments = _reference_segments(source)
        reference = tuple(segment.spelling for segment in segments)
        return InstanceVariableResolution(
            outcome=outcome,
            instance_path=path,
            reference_path=reference,
            declaration_path=(),
            module_path=(),
            display_path=".".join((*path, *reference)),
            declaration_key=None,
            declaration=None,
            declaration_unit=None,
            storage=None,
            field_path=tuple(reference[1:]),
            datatype=None,
            mapping=None,
            mapping_text=None,
            alias_chain=(),
            alias_depth=None,
            source_name=reference[-1] if reference else None,
            literal_value=None,
            converted=False,
            owning_unit=None,
            library=outcome.library,
            parameter_binding=None,
            span=source.span if isinstance(source, VarRef) else None,
        )

    def _build_occurrences(self) -> InstanceOccurrences:
        ordered: list[InstanceOccurrence] = []
        assignment_keys = {
            (
                item.runtime_unit.unit_key,
                _canonical_path(item.instance_path),
                _canonical_path(item.module_path),
                id(item.assignment),
            )
            for item in self._expansion.assignments
        }
        call_keys = {
            (
                item.runtime_unit.unit_key,
                _canonical_path(item.instance_path),
                _canonical_path(item.module_path),
                id(item.call),
            )
            for item in self._expansion.calls
        }
        for block in self._expansion.code_blocks:
            snapshot = self._snapshots_by_unit[(block.owner, _canonical_path(block.module_path))]
            unit_key = snapshot.runtime_unit.unit_key
            instance_key = _canonical_path(snapshot.path)
            resolution_cache: dict[int, InstanceVariableResolution] = {}
            for event in walk(block.modulecode):
                node = event.node
                if isinstance(node, VarRef):
                    ordered.append(self._reference_occurrence(snapshot, node, resolution_cache))
                elif isinstance(node, Assignment):
                    key = (unit_key, instance_key, _canonical_path(snapshot.path), id(node))
                    if key in assignment_keys:
                        ordered.append(self._assignment_occurrence(snapshot, node, resolution_cache))
                elif isinstance(node, FuncCall):
                    key = (unit_key, instance_key, _canonical_path(snapshot.path), id(node))
                    if key in call_keys:
                        ordered.append(self._call_occurrence(snapshot, node, resolution_cache))
        return InstanceOccurrences(
            occurrences=tuple(ordered),
            budget_exhausted=self._expansion.budget_exhausted,
        )

    def _reference_occurrence(
        self,
        snapshot: StorageScopeSnapshot,
        reference: VarRef,
        cache: dict[int, InstanceVariableResolution],
    ) -> InstanceReferenceOccurrence:
        resolution = cache.get(id(reference))
        if resolution is None:
            resolution = self.resolve_snapshot_variable(snapshot, reference)
            cache[id(reference)] = resolution
        return InstanceReferenceOccurrence(
            instance_path=snapshot.path,
            module_path=snapshot.scope.module_path,
            owner=snapshot.runtime_unit.unit_key,
            program=snapshot.runtime_unit.program.name,
            library=_snapshot_library(snapshot),
            reference=reference,
            span=reference.span,
            resolution=resolution,
        )

    def _subtree_references(
        self,
        snapshot: StorageScopeSnapshot,
        node: object,
        cache: dict[int, InstanceVariableResolution],
    ) -> tuple[InstanceReferenceOccurrence, ...]:
        return tuple(
            self._reference_occurrence(snapshot, event.node, cache)
            for event in walk(node)
            if isinstance(event.node, VarRef)
        )

    def _assignment_occurrence(
        self,
        snapshot: StorageScopeSnapshot,
        assignment: Assignment,
        cache: dict[int, InstanceVariableResolution],
    ) -> InstanceAssignmentOccurrence:
        target_resolution = self.resolve_snapshot_variable(snapshot, assignment.target)
        cache[id(assignment.target)] = target_resolution
        return InstanceAssignmentOccurrence(
            instance_path=snapshot.path,
            module_path=snapshot.scope.module_path,
            owner=snapshot.runtime_unit.unit_key,
            program=snapshot.runtime_unit.program.name,
            library=_snapshot_library(snapshot),
            assignment=assignment,
            span=assignment.span,
            target=assignment.target,
            target_resolution=target_resolution,
            references=self._subtree_references(snapshot, assignment, cache),
        )

    def _call_occurrence(
        self,
        snapshot: StorageScopeSnapshot,
        call: FuncCall,
        cache: dict[int, InstanceVariableResolution],
    ) -> InstanceCallOccurrence:
        arguments: list[InstanceVariableResolution | None] = []
        for argument in call.args:
            if isinstance(argument, VarRef):
                resolution = self.resolve_snapshot_variable(snapshot, argument)
                cache[id(argument)] = resolution
                arguments.append(resolution)
            else:
                arguments.append(None)
        return InstanceCallOccurrence(
            instance_path=snapshot.path,
            module_path=snapshot.scope.module_path,
            owner=snapshot.runtime_unit.unit_key,
            program=snapshot.runtime_unit.program.name,
            library=_snapshot_library(snapshot),
            call=call,
            span=call.span,
            arguments=tuple(arguments),
            references=self._subtree_references(snapshot, call, cache),
        )


def instance_scopes(
    subject: SattLineProject | ProjectIndex | StorageExpansion,
    *,
    unit: str | None = None,
    budget: StorageBudget | None = None,
    scope: StorageExpansionScope | None = None,
) -> ConcreteInstanceScopes:
    """Build a concrete instance scope view over a project, index, or expansion.

    A project or index uses its cached expansion and returns the cached wrapper
    for one unit and scope when no explicit budget is passed. A direct
    :class:`StorageExpansion` must be parser-built and accepts none of ``unit``,
    ``budget``, or ``scope``.
    """
    if isinstance(subject, StorageExpansion):
        if unit is not None or budget is not None or scope is not None:
            raise ValueError("unit, budget, and scope cannot be passed with a storage expansion")
        return ConcreteInstanceScopes.from_expansion(subject)
    return subject.instance_scopes(unit, budget=budget, scope=scope)


def _instance_path(value: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        return tuple(split_module_path_segments(value))
    return tuple(part for part in value if part)


def _canonical_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(canonical_module_segment(segment) for segment in path)


def _is_object_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, (tuple, list))


def _reference_segments(source: object) -> tuple[IdentifierSegment, ...]:
    if source is None:
        return ()
    if isinstance(source, VarRef):
        segments = source.segments or parse_identifier_segments(source.name)
        return tuple(segment for segment in segments if segment.spelling)
    if isinstance(source, str):
        return tuple(segment for segment in parse_identifier_segments(source) if segment.spelling)
    if isinstance(source, IdentifierSegment):
        return (source,) if source.spelling else ()
    if _is_object_sequence(source):
        collected: list[IdentifierSegment] = []
        for item in source:
            if isinstance(item, IdentifierSegment):
                if item.spelling:
                    collected.append(item)
            elif isinstance(item, str):
                collected.extend(segment for segment in parse_identifier_segments(item) if segment.spelling)
            else:
                raise TypeError(f"unsupported identifier segment {type(item).__name__}")
        return tuple(collected)
    raise TypeError(f"unsupported identifier value {type(source).__name__}")


def _formal_name(formal: object) -> str:
    segments = _reference_segments(formal)
    if segments:
        return ".".join(segment.spelling for segment in segments)
    if isinstance(formal, str):
        return formal
    raise TypeError(f"unsupported formal selector {type(formal).__name__}")


def _snapshot_library(snapshot: StorageScopeSnapshot) -> str | None:
    program = snapshot.runtime_unit.program
    return program.library if program.library is not None else program.code.origin_lib


_KIND_BY_SCOPE: dict[ScopeKind, StorageInstanceKind] = {
    ScopeKind.FRAME: StorageInstanceKind.FRAME,
    ScopeKind.SINGLE_MODULE: StorageInstanceKind.MODULE,
    ScopeKind.MODULE_TYPE_INSTANCE: StorageInstanceKind.MODULE_TYPE,
}


def _instance_kind(kind: ScopeKind) -> StorageInstanceKind:
    return _KIND_BY_SCOPE.get(kind, StorageInstanceKind.PROGRAM)
