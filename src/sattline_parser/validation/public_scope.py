"""Public read-only lexical scopes, mappings, aliases, and ``GLOBAL`` lookup.

This module is a thin facade over the canonical validation implementation:
:class:`~sattline_parser.validation.scope_builder.ScopeBuilder` builds scopes,
and :mod:`sattline_parser.validation.mapping_storage` resolves mappings,
aliases, and ``GLOBAL`` climbs. It never reimplements those rules. Public
results carry the shared :class:`~sattline_parser.outcomes.ResolutionOutcome`
model plus immutable language facts, and every lookup or resolution reports an
explicit outcome instead of a bare ``None``.

The facade lives in the validation layer and imports neither the project layer
nor :mod:`sattline_parser.semantics`. Project callers reach the same scopes
through :meth:`sattline_parser.project.ProjectIndex.scope_graph`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TypeGuard, overload

from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleTypeDef,
    ParameterMapping,
    ScalarDatatype,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment, parse_identifier_segments
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeLink,
    OutcomeOrigin,
    OutcomeReason,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    EffectiveBinding,
    MappingSourceKind,
    MappingStorage,
    ResolvedVariableStorage,
    build_mapping_storage,
    resolve_source_binding,
    resolve_variable_storage,
)
from sattline_parser.validation.mapping_storage import resolve_global as resolve_global_core
from sattline_parser.validation.outcome_adapters import (
    adapt_effective_binding,
    adapt_global_resolution,
    adapt_resolved_variable_storage,
)
from sattline_parser.validation.scope_builder import (
    ScopeBuilder,
    VisibleDefinitions,
)
from sattline_parser.validation.sequence_declarations import (
    FieldAvailability,
    GeneratedSequenceDeclaration,
    SequenceKind,
    available_fields,
)
from sattline_parser.validation.symbols import (
    DeclarationLookup,
    Scope,
    ScopeKind,
    ScopeOrigin,
)
from sattline_parser.validation.type_graph import (
    RecordGraph,
    TypeGraph,
    canonical_record_graph_core,
    variable_modifiers,
)

__all__ = [
    "FieldAvailability",
    "GeneratedSequenceDeclaration",
    "LexicalScope",
    "MappingSourceKind",
    "ScopeBindingResolution",
    "ScopeBuilder",
    "ScopeDeclaration",
    "ScopeDeclarationResolution",
    "ScopeGlobalResolution",
    "ScopeGraph",
    "ScopeKind",
    "ScopeMapping",
    "ScopeModuleTypeResolution",
    "ScopeOrigin",
    "ScopePathResolution",
    "ScopeVariableResolution",
    "SequenceKind",
    "VisibleDefinitions",
    "available_fields",
    "lexical_scope_from_core",
    "resolve_global",
    "resolve_mapping",
    "resolve_moduletype",
    "resolve_name",
    "resolve_variable",
    "scope_graph_from_builder",
]

_BOUNDARY_KINDS = frozenset(
    {
        ScopeKind.SINGLE_MODULE,
        ScopeKind.MODULE_TYPE,
        ScopeKind.MODULE_TYPE_INSTANCE,
    }
)


@dataclass(frozen=True, slots=True)
class ScopeDeclaration:
    """One immutable declaration exposed by a lexical scope."""

    name: str
    datatype: ScalarDatatype | str
    state: bool | None
    const: bool | None
    modifiers: tuple[str, ...]
    parameter: bool
    generated: bool
    declaration: Variable | None = None

    @property
    def datatype_text(self) -> str:
        """The datatype as text."""
        return self.datatype.value if isinstance(self.datatype, ScalarDatatype) else str(self.datatype)

    @property
    def span(self) -> SourceSpan | None:
        """The declaration span when the declaration came from source."""
        return None if self.declaration is None else self.declaration.declaration_span


@dataclass(frozen=True, slots=True)
class ScopeMapping:
    """One immutable parameter-mapping entry owned by a lexical scope."""

    target_name: str
    target_key: str
    target_declaration: Variable | None
    target_datatype: ScalarDatatype | str | None
    occurrence_index: int
    source_kind: MappingSourceKind
    source_path: tuple[str, ...]
    source_literal: InitValue | None
    declaring_module: str
    caller_module: str
    field_offset: tuple[str, ...]
    selected: bool
    is_duration: bool
    formals_known: bool

    @property
    def active(self) -> bool:
        """Whether this mapping entry is the selected occurrence for its target."""
        return self.selected

    @property
    def target_datatype_text(self) -> str | None:
        """The formal target datatype as text, when the formal is known."""
        if self.target_datatype is None:
            return None
        if isinstance(self.target_datatype, ScalarDatatype):
            return self.target_datatype.value
        return str(self.target_datatype)

    @property
    def source_text(self) -> str | None:
        """The written mapping source, preserving ``GLOBAL`` and literals."""
        if self.source_kind is MappingSourceKind.LITERAL:
            return None if self.source_literal is None else repr(self.source_literal)
        if not self.source_path:
            return None
        text = ".".join(self.source_path)
        if self.source_kind is MappingSourceKind.GLOBAL:
            return f"GLOBAL {text}"
        return text


@dataclass(frozen=True, slots=True)
class ScopeDeclarationResolution:
    """Result of resolving one lexical name to a declaration."""

    outcome: ResolutionOutcome
    declaration: ScopeDeclaration | None = None
    scope: LexicalScope | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether a declaration was selected."""
        return self.declaration is not None

    @property
    def blocked(self) -> bool:
        """Whether a module boundary or skipped frame hid a declaration."""
        return self.outcome.reason is OutcomeReason.BOUNDARY_BLOCKED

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
class ScopeVariableResolution:
    """Result of resolving a variable reference through parameter aliases."""

    outcome: ResolutionOutcome
    declaration: ScopeDeclaration | None = None
    mapping: ScopeMapping | None = None
    field_offset: tuple[str, ...] = ()
    source_name: str | None = None
    literal_value: InitValue | None = None
    converted: bool = False

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the reference resolved to storage or a literal."""
        return self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def storage(self) -> OutcomeStorage | None:
        """The final source storage, when the reference reached variable storage."""
        return self.outcome.source_storage

    @property
    def alias_chain(self) -> tuple[OutcomeLink, ...]:
        """The followed alias hops, outermost first."""
        return self.outcome.alias_chain

    @property
    def alias_depth(self) -> int | None:
        return self.outcome.alias_depth

    @property
    def datatype(self) -> str | None:
        return self.outcome.datatype

    @property
    def const(self) -> bool | None:
        return self.outcome.const

    @property
    def state(self) -> bool | None:
        return self.outcome.state

    @property
    def writable(self) -> bool | None:
        return self.outcome.writable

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
class ScopeBindingResolution:
    """Result of resolving one formal parameter mapping."""

    outcome: ResolutionOutcome
    mapping: ScopeMapping | None = None
    formal: ScopeDeclaration | None = None
    field_offset: tuple[str, ...] = ()
    source_name: str | None = None
    literal_value: InitValue | None = None
    converted: bool = False

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the mapping selected a compatible source."""
        return self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def storage(self) -> OutcomeStorage | None:
        return self.outcome.source_storage

    @property
    def alias_chain(self) -> tuple[OutcomeLink, ...]:
        return self.outcome.alias_chain

    @property
    def alias_depth(self) -> int | None:
        return self.outcome.alias_depth

    @property
    def datatype(self) -> str | None:
        return self.outcome.datatype

    @property
    def const(self) -> bool | None:
        return self.outcome.const

    @property
    def state(self) -> bool | None:
        return self.outcome.state

    @property
    def writable(self) -> bool | None:
        return self.outcome.writable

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
class ScopeGlobalResolution:
    """Result of resolving a ``GLOBAL`` source up declaration scopes."""

    outcome: ResolutionOutcome
    declaration: ScopeDeclaration | None = None
    scope: LexicalScope | None = None
    root_datatype: ScalarDatatype | str | None = None
    field_offset: tuple[str, ...] = ()

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether the climb selected one declaration."""
        return self.declaration is not None and self.outcome.kind in {OutcomeKind.RESOLVED, OutcomeKind.INHERITED}

    @property
    def storage(self) -> OutcomeStorage | None:
        return self.outcome.source_storage

    @property
    def alias_chain(self) -> tuple[OutcomeLink, ...]:
        return self.outcome.alias_chain

    @property
    def alias_depth(self) -> int | None:
        return self.outcome.alias_depth

    @property
    def datatype(self) -> str | None:
        return self.outcome.datatype

    @property
    def const(self) -> bool | None:
        return self.outcome.const

    @property
    def state(self) -> bool | None:
        return self.outcome.state

    @property
    def writable(self) -> bool | None:
        return self.outcome.writable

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
class ScopeModuleTypeResolution:
    """Result of resolving a module-type name for a scope graph."""

    outcome: ResolutionOutcome
    moduletype: ModuleTypeDef | None = None
    source: str | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
        """Whether a module type was selected."""
        return self.moduletype is not None

    @property
    def local(self) -> bool:
        return self.source == "local"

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
class ScopePathResolution:
    """Result of resolving a module path to its lexical scope."""

    outcome: ResolutionOutcome
    scope: LexicalScope | None = None

    @property
    def kind(self) -> OutcomeKind:
        return self.outcome.kind

    @property
    def reason(self) -> OutcomeReason:
        return self.outcome.reason

    @property
    def resolved(self) -> bool:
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


def _scope_declaration(variable: Variable, *, parameter: bool, generated: bool) -> ScopeDeclaration:
    return ScopeDeclaration(
        name=variable.name,
        datatype=variable.datatype,
        state=variable.state,
        const=variable.const,
        modifiers=variable_modifiers(variable),
        parameter=parameter,
        generated=generated,
        declaration=variable,
    )


def _scope_mapping(storage: MappingStorage) -> ScopeMapping:
    target = storage.target
    return ScopeMapping(
        target_name=storage.target_name,
        target_key=storage.target_key,
        target_declaration=target,
        target_datatype=None if target is None else target.datatype,
        occurrence_index=storage.occurrence_index,
        source_kind=storage.source_kind,
        source_path=tuple(segment.spelling for segment in storage.source_segments),
        source_literal=storage.source_literal,
        declaring_module=storage.declaring_module,
        caller_module=storage.caller_module,
        field_offset=storage.field_offset.folded_segments,
        selected=storage.selected,
        is_duration=storage.is_duration,
        formals_known=storage.formals_known,
    )


def _scope_mapping_storages(scope: Scope) -> tuple[MappingStorage, ...]:
    storages: list[MappingStorage] = []
    declarations = list(scope.declarations.values())
    for item in scope.mappings:
        if isinstance(item, MappingStorage):
            storages.append(item)
        elif isinstance(item, ParameterMapping):
            built = build_mapping_storage(
                [item],
                declarations,
                declaring_module=scope.owner,
                caller_module=scope.owner,
            )
            storages.append(built[0])
    return tuple(storages)


def _is_object_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, Sequence)


def _first_segment(value: object) -> IdentifierSegment | None:
    if isinstance(value, IdentifierSegment):
        return value if value.spelling else None
    if isinstance(value, str):
        for segment in parse_identifier_segments(value):
            if segment.spelling:
                return segment
        return None
    if _is_object_sequence(value):
        for item in value:
            segment = _first_segment(item)
            if segment is not None:
                return segment
        return None
    raise TypeError(f"unsupported identifier value {type(value).__name__}")


def _normalize_segments(source: object) -> tuple[IdentifierSegment, ...]:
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


def _library_of(graph: ScopeGraph | None) -> str | None:
    return None if graph is None else graph.library


def _graph_wrap_scope(graph: ScopeGraph, scope: Scope) -> LexicalScope:
    wrap: Callable[[Scope], LexicalScope] = object.__getattribute__(graph, "_wrap")
    return wrap(scope)


def _graph_core_graph(graph: ScopeGraph) -> TypeGraph:
    core: TypeGraph = object.__getattribute__(graph, "_core_graph")
    return core


def _origin_for_moduletype(
    definition: ModuleTypeDef,
    *,
    owner: str | None,
    library: str | None,
) -> OutcomeOrigin:
    origin_library = library if library is not None else definition.origin_lib
    origin_owner = owner if owner is not None else definition.origin_file
    return OutcomeOrigin(
        owner=origin_owner,
        library=origin_library,
        unit=origin_owner,
        target=definition.name,
        path=(definition.name,),
        span=definition.declaration_span,
    )


class LexicalScope:
    """Read-only public facade over one canonical immutable scope.

    Instances come from :class:`ScopeGraph`; construct them through
    :meth:`ScopeGraph.from_basepicture` or :meth:`ScopeGraph.scope_at`.
    """

    __slots__ = (
        "_declarations",
        "_generated",
        "_graph",
        "_mappings",
        "_parameters",
        "_scope",
    )

    _scope: Scope
    _graph: ScopeGraph | None
    _declarations: Mapping[str, ScopeDeclaration]
    _parameters: tuple[ScopeDeclaration, ...]
    _mappings: tuple[ScopeMapping, ...]
    _generated: Mapping[str, GeneratedSequenceDeclaration]

    def __init__(self) -> None:
        raise TypeError("obtain LexicalScope through ScopeGraph")

    @property
    def owner(self) -> str:
        """The owning unit or program label of this scope."""
        return self._scope.owner

    @property
    def library(self) -> str | None:
        """The owning library name, when the scope graph is library-aware."""
        return _library_of(self._graph)

    @property
    def module_path(self) -> tuple[str, ...]:
        """The module path of this lexical scope."""
        return self._scope.module_path

    @property
    def kind(self) -> ScopeKind:
        """The lexical role of this scope."""
        return self._scope.kind

    @property
    def origin(self) -> ScopeOrigin:
        """Whether the scope came from source or a target view."""
        return self._scope.origin

    @property
    def is_boundary(self) -> bool:
        """Whether ordinary lookup stops at this scope."""
        return self._scope.kind in _BOUNDARY_KINDS

    @property
    def is_frame(self) -> bool:
        """Whether this scope is a transparent frame module."""
        return self._scope.kind is ScopeKind.FRAME

    @property
    def is_formal_scope(self) -> bool:
        """Whether this scope exposes module-type instance formals."""
        return self._scope.kind is ScopeKind.MODULE_TYPE_INSTANCE

    @property
    def parent(self) -> LexicalScope | None:
        """The enclosing lexical scope, when one exists."""
        return self._wrap(self._scope.parent)

    @property
    def caller_scope(self) -> LexicalScope | None:
        """The invoking caller scope of a module-type instance, otherwise ``None``."""
        if self._scope.kind is not ScopeKind.MODULE_TYPE_INSTANCE:
            return None
        return self._wrap(self._scope.parent)

    @property
    def declarations(self) -> Mapping[str, ScopeDeclaration]:
        """Read-only declarations keyed by folded identifier."""
        return self._declarations

    @property
    def parameters(self) -> tuple[ScopeDeclaration, ...]:
        """Formal parameters in declaration order."""
        return self._parameters

    @property
    def parameter_names(self) -> frozenset[str]:
        """Folded formal parameter names."""
        return frozenset(fold_identifier(parameter.name) for parameter in self._parameters)

    @property
    def mappings(self) -> tuple[ScopeMapping, ...]:
        """Ordered mapping entries, including inactive entries, for this scope."""
        return self._mappings

    @property
    def generated_sequences(self) -> Mapping[str, GeneratedSequenceDeclaration]:
        """Read-only generated SFC sequence declarations keyed by folded name."""
        return self._generated

    def lookup(self, name: object) -> ScopeDeclarationResolution:
        """Resolve one lexical name with an explicit outcome."""
        segment = _first_segment(name)
        library = self.library
        if segment is None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.SCOPE_MISSING,
                owner=self.owner,
                unit=self.owner,
                library=library,
                scope=self.kind.value,
                detail="empty identifier",
            )
            return ScopeDeclarationResolution(outcome=outcome)
        details = self._scope.lookup_declaration_details(segment)
        if details.scope is not None and details.variable is not None:
            declaring = self._wrap(details.scope)
            key = segment.folded
            variable = details.variable
            declaration = declaring._declarations[key]
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=variable.name,
                owner=details.scope.owner,
                unit=details.scope.owner,
                library=library,
                path=(*details.scope.module_path, variable.name),
                span=variable.declaration_span,
                scope=details.scope.kind.value,
                datatype=variable.datatype_text,
                const=variable.const,
                state=variable.state,
                writable=not bool(variable.const),
            )
            return ScopeDeclarationResolution(outcome=outcome, declaration=declaration, scope=declaring)
        if details.blocked:
            detail = "declaration is hidden behind a module boundary or skipped frame"
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.BOUNDARY_BLOCKED,
                target=segment.spelling,
                owner=self.owner,
                unit=self.owner,
                library=library,
                path=(*self.module_path, segment.spelling),
                scope=self.kind.value,
                detail=detail,
            )
            return ScopeDeclarationResolution(outcome=outcome)
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=OutcomeReason.SCOPE_MISSING,
            target=segment.spelling,
            owner=self._scope.owner,
            unit=self._scope.owner,
            library=library,
            path=(*self._scope.module_path, segment.spelling),
            scope=self.kind.value,
            detail=f"no declaration named {segment.spelling!r} in scope",
        )
        return ScopeDeclarationResolution(outcome=outcome)

    def resolve_variable(
        self,
        source: object,
        *,
        record_graph: RecordGraph | None = None,
    ) -> ScopeVariableResolution:
        """Resolve a variable reference through caller parameter aliases."""
        segments = _normalize_segments(source)
        library = self.library
        span = source.span if isinstance(source, VarRef) else None
        path = tuple(segment.spelling for segment in segments)
        if not segments:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.SOURCE_MISSING,
                owner=self._scope.owner,
                unit=self._scope.owner,
                library=library,
                path=path,
                span=span,
                scope=self.kind.value,
                detail="empty variable reference",
            )
            return ScopeVariableResolution(outcome=outcome)
        core_graph = self._core_graph(record_graph)
        root_details = self._root_details(segments[0])
        root_declaration = self._declaration_from_details(root_details, segments[0])
        result = resolve_variable_storage(segments, self._scope, None, core_graph)
        mapping = _scope_mapping(result.alias_chain[0]) if result.alias_chain else None
        converted = result.status is BindingStatus.LITERAL_CONVERSION
        if result.status in {BindingStatus.RESOLVED, BindingStatus.LITERAL_CONVERSION}:
            outcome = adapt_resolved_variable_storage(
                result,
                path=path,
                span=span,
                scope=self.kind.value,
                library=library,
                unit=self._scope.owner,
            )
            return ScopeVariableResolution(
                outcome=outcome,
                declaration=root_declaration,
                mapping=mapping,
                field_offset=result.field_offset.folded_segments,
                source_name=result.source_name,
                literal_value=result.literal_value,
                converted=converted,
            )
        outcome = adapt_resolved_variable_storage(
            result,
            path=path,
            span=span,
            scope=self.kind.value,
            library=library,
            unit=self._scope.owner,
        )
        outcome = self._refine_variable_failure(
            outcome,
            result=result,
            root_details=root_details,
            segments=segments,
            span=span,
        )
        return ScopeVariableResolution(
            outcome=outcome,
            declaration=root_declaration,
            mapping=mapping,
            field_offset=result.field_offset.folded_segments,
            source_name=result.source_name,
            literal_value=result.literal_value,
            converted=converted,
        )

    def resolve_global(
        self,
        source: object,
        *,
        record_graph: RecordGraph | None = None,
    ) -> ScopeGlobalResolution:
        """Resolve a ``GLOBAL`` source up declaration scopes."""
        segments = _normalize_segments(source)
        library = self.library
        span = source.span if isinstance(source, VarRef) else None
        core_graph = self._core_graph(record_graph)
        result = resolve_global_core(self._scope, segments, None, core_graph)
        path = tuple(segment.spelling for segment in segments)
        outcome = adapt_global_resolution(
            result,
            path=path,
            span=span,
            scope=self.kind.value,
            library=library,
            unit=self._scope.owner,
        )
        root_scope = result.root_scope
        declaration: ScopeDeclaration | None = None
        public_scope: LexicalScope | None = None
        if result.root_variable is not None and root_scope is not None:
            declaration = _scope_declaration(
                result.root_variable,
                parameter=fold_identifier(result.root_variable.name) in root_scope.parameters,
                generated=fold_identifier(result.root_variable.name) in root_scope.sequence_declarations,
            )
            public_scope = self._wrap(root_scope)
        if outcome.owner is None:
            owner_scope = root_scope if root_scope is not None else self._scope
            outcome = replace(
                outcome,
                owner=owner_scope.owner,
                unit=owner_scope.owner,
                library=library,
            )
        return ScopeGlobalResolution(
            outcome=outcome,
            declaration=declaration,
            scope=public_scope,
            root_datatype=result.root_datatype,
            field_offset=result.field_offset.folded_segments,
        )

    def resolve_mapping(
        self,
        target: object,
        *,
        occurrence_index: int | None = None,
        record_graph: RecordGraph | None = None,
    ) -> ScopeBindingResolution:
        """Resolve one formal parameter mapping of this scope."""
        segments = _normalize_segments(target)
        library = self.library
        target_spellings = tuple(segment.spelling for segment in segments)
        if not segments:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.SOURCE_MISSING,
                owner=self._scope.owner,
                unit=self._scope.owner,
                library=library,
                scope=self.kind.value,
                detail="empty mapping target",
            )
            return ScopeBindingResolution(outcome=outcome)
        folded_target = fold_identifier(".".join(target_spellings))
        storages = _scope_mapping_storages(self._scope)
        matches = [storage for storage in storages if storage.target_key == folded_target]
        if occurrence_index is not None:
            matches = [storage for storage in matches if storage.occurrence_index == occurrence_index]
        if not matches:
            return self._missing_mapping(segments, folded_target=folded_target, library=library)
        selected = next((storage for storage in matches if storage.selected), None)
        storage = selected if selected is not None else matches[0]
        public_mapping = _scope_mapping(storage)
        formal = None if storage.target is None else _scope_declaration(storage.target, parameter=True, generated=False)
        source_scope = self._scope.parent if self._scope.parent is not None else self._scope
        core_graph = self._core_graph(record_graph)
        binding = resolve_source_binding(storage, source_scope, None, core_graph)
        path = tuple(segment.spelling for segment in segments)
        outcome = adapt_effective_binding(
            binding,
            path=path,
            scope=source_scope.kind.value,
            library=library,
            unit=source_scope.owner,
        )
        outcome = self._refine_mapping_outcome(
            outcome,
            binding=binding,
            storage=storage,
            source_scope=source_scope,
        )
        return ScopeBindingResolution(
            outcome=outcome,
            mapping=public_mapping,
            formal=formal,
            field_offset=storage.field_offset.folded_segments,
            source_name=binding.source_name,
            literal_value=binding.literal_value,
            converted=binding.converted,
        )

    @overload
    def _wrap(self, scope: None) -> None: ...
    @overload
    def _wrap(self, scope: Scope) -> LexicalScope: ...
    def _wrap(self, scope: Scope | None) -> LexicalScope | None:
        if scope is None:
            return None
        if self._graph is not None:
            return _graph_wrap_scope(self._graph, scope)
        return lexical_scope_from_core(scope)

    def _core_graph(self, record_graph: RecordGraph | None) -> TypeGraph | None:
        if record_graph is not None:
            return canonical_record_graph_core(record_graph)
        if self._graph is None:
            return None
        return _graph_core_graph(self._graph)

    def _root_details(self, segment: IdentifierSegment) -> DeclarationLookup:
        return self._scope.lookup_declaration_details(segment)

    def _declaration_from_details(
        self,
        details: DeclarationLookup,
        segment: IdentifierSegment,
    ) -> ScopeDeclaration | None:
        if details.scope is None or details.variable is None:
            return None
        key = segment.folded
        return _scope_declaration(
            details.variable,
            parameter=key in details.scope.parameters,
            generated=key in details.scope.sequence_declarations,
        )

    def _refine_variable_failure(
        self,
        outcome: ResolutionOutcome,
        *,
        result: ResolvedVariableStorage,
        root_details: DeclarationLookup,
        segments: tuple[IdentifierSegment, ...],
        span: SourceSpan | None,
    ) -> ResolutionOutcome:
        if result.alias_chain and result.reason in {BindingReason.SOURCE_UNRESOLVED, BindingReason.SOURCE_MISSING}:
            return replace(
                outcome,
                reason=OutcomeReason.ALIAS_BROKEN,
                detail=outcome.detail or "alias chain does not reach a source storage",
            )
        if (
            result.reason is BindingReason.SOURCE_UNRESOLVED
            and not result.alias_chain
            and result.status is BindingStatus.UNRESOLVED
        ):
            reason = OutcomeReason.BOUNDARY_BLOCKED if root_details.blocked else OutcomeReason.SCOPE_MISSING
            detail = (
                "declaration is hidden behind a module boundary or skipped frame"
                if root_details.blocked
                else f"no declaration named {segments[0].spelling!r} in scope"
            )
            return ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=reason,
                target=segments[0].spelling,
                owner=self._scope.owner,
                unit=self._scope.owner,
                library=self.library,
                path=tuple(segment.spelling for segment in segments),
                span=span,
                scope=self.kind.value,
                detail=detail,
            )
        root_scope = root_details.scope
        if root_scope is None:
            root_scope = self._scope
        return replace(
            outcome,
            owner=root_scope.owner,
            unit=root_scope.owner,
            library=self.library,
            scope=root_scope.kind.value,
        )

    def _refine_mapping_outcome(
        self,
        outcome: ResolutionOutcome,
        *,
        binding: EffectiveBinding,
        storage: MappingStorage,
        source_scope: Scope,
    ) -> ResolutionOutcome:
        if not storage.selected:
            return replace(
                outcome,
                reason=OutcomeReason.MAPPING_INACTIVE,
                detail=binding.reason.value,
            )
        if binding.alias_chain and binding.reason in {BindingReason.SOURCE_UNRESOLVED, BindingReason.SOURCE_MISSING}:
            return replace(
                outcome,
                reason=OutcomeReason.ALIAS_BROKEN,
                detail=outcome.detail or "alias chain does not reach a source storage",
            )
        if binding.reason is BindingReason.SOURCE_UNRESOLVED and not binding.alias_chain:
            source_segments = storage.source_segments
            details = source_scope.lookup_declaration_details(source_segments[0])
            if details.blocked:
                return replace(
                    outcome,
                    reason=OutcomeReason.BOUNDARY_BLOCKED,
                    detail="mapping source is hidden behind a module boundary or skipped frame",
                )
            return replace(
                outcome,
                reason=OutcomeReason.SCOPE_MISSING,
                detail=f"mapping source {source_segments[0].spelling!r} is not declared in the caller scope",
            )
        return outcome

    def _missing_mapping(
        self,
        segments: tuple[IdentifierSegment, ...],
        *,
        folded_target: str,
        library: str | None,
    ) -> ScopeBindingResolution:
        del folded_target
        root = segments[0]
        details = self._scope.lookup_declaration_details(root)
        known = root.folded in self._scope.parameters or root.folded in self._scope.declarations
        formal = self._declaration_from_details(details, root) if known else None
        if known:
            reason = OutcomeReason.SOURCE_MISSING
            detail = f"no mapping entry for formal {root.spelling!r}"
        else:
            reason = OutcomeReason.UNKNOWN_TARGET
            detail = f"unknown mapping target {'.'.join(segment.spelling for segment in segments)!r}"
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=reason,
            target=".".join(segment.spelling for segment in segments),
            owner=self._scope.owner,
            unit=self._scope.owner,
            library=library,
            path=(*self._scope.module_path, *(segment.spelling for segment in segments)),
            scope=self.kind.value,
            detail=detail,
        )
        return ScopeBindingResolution(outcome=outcome, formal=formal)

    def __repr__(self) -> str:
        return f"LexicalScope(owner={self.owner!r}, module_path={self.module_path!r}, kind={self.kind.value!r})"


class ScopeGraph:
    """Read-only public graph of lexical scopes for one parsed unit."""

    __slots__ = (
        "_builder",
        "_core_graph",
        "_folded_scopes",
        "_library",
        "_owner",
        "_public_scopes",
        "_record_graph",
        "_root",
        "_wrappers",
    )

    _builder: ScopeBuilder
    _core_graph: TypeGraph
    _folded_scopes: Mapping[tuple[str, ...], LexicalScope]
    _library: str | None
    _owner: str
    _public_scopes: Mapping[tuple[str, ...], LexicalScope]
    _record_graph: RecordGraph
    _root: LexicalScope
    _wrappers: dict[int, LexicalScope]

    def __init__(self) -> None:
        raise TypeError("build ScopeGraph with from_basepicture")

    @classmethod
    def from_basepicture(
        cls,
        picture: BasePicture,
        *,
        record_graph: RecordGraph | None = None,
        visible_definitions: VisibleDefinitions | None = None,
        owner: str | None = None,
    ) -> ScopeGraph:
        """Build a public scope graph from one parsed picture."""
        builder = ScopeBuilder(
            picture,
            visible_definitions=visible_definitions,
            owner=owner,
        )
        if record_graph is not None:
            graph = record_graph
        else:
            local_datatypes, _moduletypes = unit_declarations(picture)
            fallback = () if visible_definitions is None else visible_definitions.datatypes
            graph = RecordGraph.from_datatypes(local_datatypes, fallback=fallback)
        return scope_graph_from_builder(
            builder,
            record_graph=graph,
            owner=owner,
            library=None,
        )

    @property
    def root(self) -> LexicalScope:
        """The root base-picture scope."""
        return self._root

    @property
    def owner(self) -> str:
        """The owning unit or program label of this graph."""
        return self._owner

    @property
    def library(self) -> str | None:
        """The owning library name when this graph is library-aware."""
        return self._library

    @property
    def record_graph(self) -> RecordGraph:
        """The public record graph used for field-path reconstruction."""
        return self._record_graph

    @property
    def scopes(self) -> Mapping[tuple[str, ...], LexicalScope]:
        """Read-only mapping from module path to lexical scope."""
        return self._public_scopes

    def scope_at(self, path: tuple[str, ...] | str) -> ScopePathResolution:
        """Resolve one module path to its lexical scope with an explicit outcome."""
        segments = (
            tuple(segment.spelling for segment in parse_identifier_segments(path) if segment.spelling)
            if isinstance(path, str)
            else tuple(segment for segment in path if segment)
        )
        wrapped = self._public_scopes.get(segments)
        if wrapped is None:
            folded = tuple(fold_identifier(segment) for segment in segments)
            wrapped = self._folded_scopes.get(folded)
        if wrapped is not None:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.RESOLVED,
                target=".".join(wrapped.module_path) or None,
                owner=wrapped.owner,
                unit=wrapped.owner,
                library=self._library,
                path=wrapped.module_path,
                scope=wrapped.kind.value,
            )
            return ScopePathResolution(outcome=outcome, scope=wrapped)
        if not segments:
            reason = OutcomeReason.SCOPE_MISSING
            detail = "empty module path"
        else:
            reason = OutcomeReason.SCOPE_MISSING
            detail = f"no scope at module path {'.'.join(segments)!r}"
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=reason,
            target=".".join(segments) or None,
            owner=self._owner,
            unit=self._owner,
            library=self._library,
            path=segments,
            scope="scope",
            detail=detail,
        )
        return ScopePathResolution(outcome=outcome)

    def resolve_moduletype(self, name: str) -> ScopeModuleTypeResolution:
        """Resolve a module-type name through local, dependency, and target sources."""
        lookup = self._builder.resolve_moduletype(name)
        definition = lookup.moduletype
        if definition is not None:
            if lookup.source == "local":
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.RESOLVED,
                    target=definition.name,
                    owner=self._owner,
                    unit=self._owner,
                    library=self._library,
                    path=(definition.name,),
                    span=definition.declaration_span,
                    detail="local",
                )
                return ScopeModuleTypeResolution(outcome=outcome, moduletype=definition, source=lookup.source)
            origin = _origin_for_moduletype(
                definition,
                owner=lookup.owner,
                library=lookup.library if lookup.library is not None else self._library,
            )
            outcome = ResolutionOutcome(
                kind=OutcomeKind.INHERITED,
                target=definition.name,
                owner=origin.owner or lookup.owner or self._owner,
                unit=origin.unit or lookup.owner or self._owner,
                library=origin.library if origin.library is not None else self._library,
                inherited_from=origin,
                path=(definition.name,),
                span=definition.declaration_span,
                detail=lookup.source,
                provenance=(origin,),
            )
            return ScopeModuleTypeResolution(outcome=outcome, moduletype=definition, source=lookup.source)
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNRESOLVED,
            reason=OutcomeReason.UNKNOWN_MODULE_TYPE,
            target=name,
            owner=self._owner,
            unit=self._owner,
            library=self._library,
            path=(name,),
            scope="scope_graph",
            detail=f"unknown module type {name!r}",
        )
        return ScopeModuleTypeResolution(outcome=outcome, moduletype=None, source=None)

    def _wrap(self, scope: Scope) -> LexicalScope:
        cached = self._wrappers.get(id(scope))
        if cached is not None:
            return cached
        created = lexical_scope_from_core(scope, graph=self)
        self._wrappers[id(scope)] = created
        return created

    def __repr__(self) -> str:
        return f"ScopeGraph(owner={self._owner!r}, library={self._library!r}, scopes={len(self._public_scopes)})"


def lexical_scope_from_core(scope: Scope, *, graph: ScopeGraph | None = None) -> LexicalScope:
    """Module-internal factory wrapping one canonical scope."""
    instance = LexicalScope.__new__(LexicalScope)
    declarations: dict[str, ScopeDeclaration] = {}
    for key, variable in scope.declarations.items():
        declarations[key] = _scope_declaration(
            variable,
            parameter=key in scope.parameters,
            generated=key in scope.sequence_declarations,
        )
    parameters = tuple(declarations[key] for key in scope.declarations if key in scope.parameters)
    mappings = tuple(_scope_mapping(storage) for storage in _scope_mapping_storages(scope))
    object.__setattr__(instance, "_scope", scope)
    object.__setattr__(instance, "_graph", graph)
    object.__setattr__(instance, "_declarations", MappingProxyType(declarations))
    object.__setattr__(instance, "_parameters", parameters)
    object.__setattr__(instance, "_mappings", mappings)
    object.__setattr__(
        instance,
        "_generated",
        MappingProxyType(dict(scope.sequence_declarations)),
    )
    return instance


def scope_graph_from_builder(
    builder: ScopeBuilder,
    *,
    record_graph: RecordGraph,
    owner: str | None = None,
    library: str | None = None,
) -> ScopeGraph:
    """Module-internal factory from a canonical builder and public record graph."""
    root_core = builder.build()
    graph = ScopeGraph.__new__(ScopeGraph)
    wrappers: dict[int, LexicalScope] = {}
    library_name = library
    core_graph = canonical_record_graph_core(record_graph)
    object.__setattr__(graph, "_builder", builder)
    object.__setattr__(graph, "_wrappers", wrappers)
    object.__setattr__(graph, "_core_graph", core_graph)
    object.__setattr__(graph, "_record_graph", record_graph)
    object.__setattr__(graph, "_owner", owner if owner is not None else root_core.owner)
    object.__setattr__(graph, "_library", library_name)
    root_public = lexical_scope_from_core(root_core, graph=graph)
    object.__setattr__(graph, "_root", root_public)
    wrappers[id(root_core)] = root_public
    public_scopes: dict[tuple[str, ...], LexicalScope] = {}
    for core_scope in builder.scopes():
        wrapper = wrappers.get(id(core_scope))
        if wrapper is None:
            wrapper = lexical_scope_from_core(core_scope, graph=graph)
            wrappers[id(core_scope)] = wrapper
        public_scopes[core_scope.module_path] = wrapper
    folded_scopes: dict[tuple[str, ...], LexicalScope] = {}
    for path, wrapper in public_scopes.items():
        folded_scopes.setdefault(tuple(fold_identifier(segment) for segment in path), wrapper)
    object.__setattr__(graph, "_public_scopes", MappingProxyType(public_scopes))
    object.__setattr__(graph, "_folded_scopes", MappingProxyType(folded_scopes))
    return graph


def resolve_name(scope: LexicalScope, name: object) -> ScopeDeclarationResolution:
    """Resolve one lexical name through the public scope API."""
    return scope.lookup(name)


def resolve_variable(
    scope: LexicalScope,
    source: object,
    *,
    record_graph: RecordGraph | None = None,
) -> ScopeVariableResolution:
    """Resolve a variable through aliases through the public scope API."""
    return scope.resolve_variable(source, record_graph=record_graph)


def resolve_global(
    scope: LexicalScope,
    source: object,
    *,
    record_graph: RecordGraph | None = None,
) -> ScopeGlobalResolution:
    """Resolve a ``GLOBAL`` source through the public scope API."""
    return scope.resolve_global(source, record_graph=record_graph)


def resolve_mapping(
    scope: LexicalScope,
    target: object,
    *,
    occurrence_index: int | None = None,
    record_graph: RecordGraph | None = None,
) -> ScopeBindingResolution:
    """Resolve one formal mapping through the public scope API."""
    return scope.resolve_mapping(
        target,
        occurrence_index=occurrence_index,
        record_graph=record_graph,
    )


def resolve_moduletype(graph: ScopeGraph, name: str) -> ScopeModuleTypeResolution:
    """Resolve a module-type name through the public scope graph API."""
    return graph.resolve_moduletype(name)
