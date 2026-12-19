"""Immutable scope construction for a parsed SattLine picture.

The builder walks one :class:`BasePicture` and creates one typed
:class:`Scope` per module container and per module-type instance. Sequence
declarations are collected independently for each ``ModuleCode`` and become
ordinary variables in the owning non-frame module scope. A sequence declared in
a frame belongs to the nearest enclosing non-frame module scope.

External definitions can come from an explicit :class:`VisibleDefinitions`
collection or from a :class:`TargetView`. Local definitions win over visible
definitions, which win over the target view. Caching belongs to one builder
instance only; there is no process-global scope cache.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
)
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.validation.mapping_storage import MappingStorage, build_mapping_storage
from sattline_parser.validation.sequence_declarations import (
    GeneratedSequenceDeclaration,
    collect_sequence_declarations,
)
from sattline_parser.validation.symbols import Scope, ScopeKind, ScopeOrigin

__all__ = [
    "ModuleTypeLookup",
    "ScopeBuilder",
    "TargetView",
    "VisibleDefinitions",
    "collect_container_sequence_declarations",
    "scope_declarations",
    "scope_generated_variables",
    "scope_mappings",
    "scope_parameter_names",
    "scope_sequence_map",
]

ScopeContainer = BasePicture | SingleModule | FrameModule | ModuleTypeDef
Submodule = SingleModule | FrameModule | ModuleTypeInstance


@dataclass(frozen=True, slots=True, init=False)
class VisibleDefinitions:
    """Definitions visible from loaded dependencies.

    ``datatypes`` and ``moduletypes`` accept either a sequence of definitions
    or a mapping from name to definition. Both are normalized to immutable
    tuples in input order. Lookup folds every name with
    :func:`fold_identifier`; when two definitions share a folded name the later
    entry wins, matching ordered selection lists built from lowest to highest
    precedence.
    """

    datatypes: tuple[DataType, ...]
    moduletypes: tuple[ModuleTypeDef, ...]
    _datatypes_by_key: dict[str, DataType] = field(init=False, repr=False, compare=False)
    _moduletypes_by_key: dict[str, ModuleTypeDef] = field(init=False, repr=False, compare=False)

    def __init__(
        self,
        datatypes: Sequence[DataType] | Mapping[str, DataType] = (),
        moduletypes: Sequence[ModuleTypeDef] | Mapping[str, ModuleTypeDef] = (),
    ) -> None:
        datatype_items = tuple(datatypes.values()) if isinstance(datatypes, Mapping) else tuple(datatypes)
        moduletype_items = tuple(moduletypes.values()) if isinstance(moduletypes, Mapping) else tuple(moduletypes)
        datatypes_by_key: dict[str, DataType] = {}
        for definition in datatype_items:
            datatypes_by_key[fold_identifier(definition.name)] = definition
        moduletypes_by_key: dict[str, ModuleTypeDef] = {}
        for definition in moduletype_items:
            moduletypes_by_key[fold_identifier(definition.name)] = definition
        object.__setattr__(self, "datatypes", datatype_items)
        object.__setattr__(self, "moduletypes", moduletype_items)
        object.__setattr__(self, "_datatypes_by_key", datatypes_by_key)
        object.__setattr__(self, "_moduletypes_by_key", moduletypes_by_key)

    def lookup_datatype(self, name: str) -> DataType | None:
        """Return the winning visible datatype whose folded name matches."""
        return self._datatypes_by_key.get(fold_identifier(name))

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None:
        """Return the winning visible module type whose folded name matches."""
        return self._moduletypes_by_key.get(fold_identifier(name))


class TargetView(Protocol):
    """Definition lookup supplied by a Wave 6 target view."""

    def lookup_datatype(self, name: str) -> DataType | None: ...

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None: ...


@runtime_checkable
class TargetViewWithOrigin(Protocol):
    """Optional target view that reports the selected module-type owner."""

    def lookup_moduletype_origin(self, name: str) -> ModuleTypeLookup | None: ...


@dataclass(frozen=True, slots=True)
class ModuleTypeLookup:
    """Result of resolving a module-type name through the builder sources."""

    requested_name: str
    moduletype: ModuleTypeDef | None = None
    source: str | None = None
    owner: str | None = None
    library: str | None = None


def scope_declarations(*groups: Sequence[Variable]) -> dict[str, Variable]:
    """Flatten declaration groups by folded name, keeping the first spelling."""
    table: dict[str, Variable] = {}
    for group in groups:
        for variable in group:
            table.setdefault(fold_identifier(variable.name), variable)
    return table


def scope_parameter_names(parameters: Sequence[Variable]) -> tuple[str, ...]:
    """Folded names of a scope's formal parameters in declaration order."""
    return tuple(fold_identifier(parameter.name) for parameter in parameters)


def scope_generated_variables(declarations: Sequence[GeneratedSequenceDeclaration]) -> tuple[Variable, ...]:
    """The ordinary variables generated from sequence declarations."""
    return tuple(declaration.variable for declaration in declarations)


def scope_sequence_map(
    declarations: Sequence[GeneratedSequenceDeclaration],
) -> dict[str, GeneratedSequenceDeclaration]:
    """Generated sequence declarations keyed by folded name."""
    return {fold_identifier(declaration.name): declaration for declaration in declarations}


def scope_mappings(
    mappings: Sequence[ParameterMapping],
    formals: Sequence[Variable] | None,
    *,
    declaring_module: object | None,
    caller_module: object | None,
) -> tuple[MappingStorage, ...]:
    """Build canonical mapping storage for one scope declaration."""
    if not mappings:
        return ()
    return build_mapping_storage(
        mappings,
        formals,
        declaring_module=declaring_module,
        caller_module=caller_module,
    )


def collect_container_sequence_declarations(
    container: ScopeContainer,
) -> tuple[GeneratedSequenceDeclaration, ...]:
    """Sequence declarations owned by one container and its nested frames."""
    collected: list[GeneratedSequenceDeclaration] = []

    def visit(node: ScopeContainer) -> None:
        modulecode = node.modulecode
        if modulecode is not None:
            collected.extend(collect_sequence_declarations(modulecode))
        for child in node.submodules:
            if isinstance(child, FrameModule):
                visit(child)

    visit(container)
    return tuple(collected)


class ScopeBuilder:
    """Build immutable lexical scopes for one picture."""

    def __init__(
        self,
        picture: BasePicture,
        *,
        visible_definitions: VisibleDefinitions | None = None,
        target_view: TargetView | None = None,
        owner: str | None = None,
        origin: ScopeOrigin = ScopeOrigin.SOURCE,
        local_declarations: tuple[Sequence[DataType], Sequence[ModuleTypeDef]] | None = None,
    ) -> None:
        self._picture = picture
        self._visible_definitions = visible_definitions
        self._target_view = target_view
        self._owner = owner
        self._origin = origin
        self._local_declarations: tuple[Sequence[DataType], Sequence[ModuleTypeDef]] | None = local_declarations
        self._root: Scope | None = None
        self._scopes_by_id: dict[int, Scope] = {}
        self._index: Mapping[tuple[str, ...], Scope] | None = None
        self._local_moduletypes: dict[str, ModuleTypeDef] | None = None

    def build(self) -> Scope:
        """Build and return the root base-picture scope."""
        self._ensure_built()
        root = self._root
        if root is None:
            raise RuntimeError("scope builder did not create a root scope")
        return root

    def scope_for(self, node: object | None) -> Scope | None:
        """Return the scope owned by *node*, or ``None`` when it has no scope."""
        self._ensure_built()
        if node is None:
            return None
        return self._scopes_by_id.get(id(node))

    def build_index(self) -> Mapping[tuple[str, ...], Scope]:
        """Return an immutable mapping from module path to scope."""
        self._ensure_built()
        index = self._index
        if index is None:
            table = {scope.module_path: scope for scope in self._scopes_by_id.values()}
            index = MappingProxyType(table)
            self._index = index
        return index

    def scopes(self) -> tuple[Scope, ...]:
        """Every scope this builder created, in creation order."""
        self._ensure_built()
        return tuple(self._scopes_by_id.values())

    def resolve_moduletype(self, name: str) -> ModuleTypeLookup:
        """Resolve a module-type name through local, visible, and target sources."""
        local = self._local_moduletype_map().get(fold_identifier(name))
        if local is not None:
            return ModuleTypeLookup(requested_name=name, moduletype=local, source="local")
        visible = self._visible_definitions
        if visible is not None:
            found = visible.lookup_moduletype(name)
            if found is not None:
                return ModuleTypeLookup(requested_name=name, moduletype=found, source="visible")
        target_view = self._target_view
        if target_view is not None:
            if isinstance(target_view, TargetViewWithOrigin):
                origin_lookup = target_view.lookup_moduletype_origin(name)
                if origin_lookup is not None and origin_lookup.moduletype is not None:
                    return origin_lookup
            else:
                found = target_view.lookup_moduletype(name)
                if found is not None:
                    return ModuleTypeLookup(requested_name=name, moduletype=found, source="target_view")
        return ModuleTypeLookup(requested_name=name)

    def _ensure_built(self) -> None:
        if self._root is None:
            self._build_tree()

    def _scope_owner(self) -> str:
        if self._owner is not None:
            return self._owner
        picture = self._picture
        return picture.program_name or picture.header.name or picture.name

    def _build_tree(self) -> None:
        generated = self._collect_generated()
        picture = self._picture
        root_name = picture.program_name or picture.header.name
        root_path = (root_name,) if root_name else ()
        root_scope = Scope(
            parent=None,
            owner=self._scope_owner(),
            module_path=root_path,
            kind=ScopeKind.BASE_PICTURE,
            declarations=self._declarations(
                picture.moduleparameters,
                picture.localvariables,
                self._generated_variables(generated.get(id(picture), ())),
            ),
            mappings=(),
            origin=self._origin,
            parameters=self._parameter_names(picture.moduleparameters),
            sequence_declarations=self._sequence_map(generated.get(id(picture), ())),
        )
        self._root = root_scope
        self._record_scope(picture, root_scope)

        _records, moduletypes = self._unit_declarations()
        for moduletype in moduletypes:
            self._build_moduletype(moduletype, generated, root_scope)
        for child in picture.submodules:
            self._build_submodule(child, root_scope, root_path, generated)

    def _collect_generated(self) -> dict[int, tuple[GeneratedSequenceDeclaration, ...]]:
        """Collect sequence declarations per owning non-frame module."""
        collected: dict[int, tuple[GeneratedSequenceDeclaration, ...]] = {}

        def add_owner(owner: ScopeContainer) -> None:
            declarations = collect_container_sequence_declarations(owner)
            if declarations:
                collected[id(owner)] = declarations

        def visit_owners(children: Sequence[Submodule]) -> None:
            for child in children:
                if isinstance(child, ModuleTypeInstance):
                    continue
                if isinstance(child, FrameModule):
                    visit_owners(child.submodules)
                else:
                    add_owner(child)
                    visit_owners(child.submodules)

        picture = self._picture
        add_owner(picture)
        visit_owners(picture.submodules)
        _records, moduletypes = self._unit_declarations()
        for moduletype in moduletypes:
            add_owner(moduletype)
            visit_owners(moduletype.submodules)
        return collected

    def _build_moduletype(
        self,
        moduletype: ModuleTypeDef,
        generated: Mapping[int, tuple[GeneratedSequenceDeclaration, ...]],
        parent: Scope,
    ) -> None:
        path = (moduletype.name,) if moduletype.name else ()
        scope = Scope(
            parent=parent,
            owner=self._scope_owner(),
            module_path=path,
            kind=ScopeKind.MODULE_TYPE,
            declarations=self._declarations(
                moduletype.moduleparameters,
                moduletype.localvariables,
                self._generated_variables(generated.get(id(moduletype), ())),
            ),
            mappings=(),
            origin=self._origin,
            parameters=self._parameter_names(moduletype.moduleparameters),
            sequence_declarations=self._sequence_map(generated.get(id(moduletype), ())),
        )
        self._record_scope(moduletype, scope)
        for child in moduletype.submodules:
            self._build_submodule(child, scope, path, generated)

    def _build_submodule(
        self,
        child: Submodule,
        caller_scope: Scope,
        path_prefix: tuple[str, ...],
        generated: Mapping[int, tuple[GeneratedSequenceDeclaration, ...]],
    ) -> None:
        path = (*path_prefix, child.header.name)
        if isinstance(child, ModuleTypeInstance):
            callee = self._resolve_moduletype(child.moduletype_name)
            formals = callee.moduleparameters if callee is not None else []
            mappings = self._build_mappings(
                child.parametermappings,
                formals if callee is not None else None,
                declaring_module=".".join(path),
                caller_module=".".join(caller_scope.module_path),
            )
            scope = Scope(
                parent=caller_scope,
                owner=self._scope_owner(),
                module_path=path,
                kind=ScopeKind.MODULE_TYPE_INSTANCE,
                declarations=self._declarations(formals),
                mappings=mappings,
                origin=self._origin,
                parameters=self._parameter_names(formals),
            )
            self._record_scope(child, scope)
            return
        if isinstance(child, FrameModule):
            mappings = self._build_mappings(
                child.parametermappings,
                child.moduleparameters,
                declaring_module=".".join(path),
                caller_module=".".join(caller_scope.module_path),
            )
            scope = Scope(
                parent=caller_scope,
                owner=self._scope_owner(),
                module_path=path,
                kind=ScopeKind.FRAME,
                declarations=self._declarations(child.moduleparameters, child.localvariables),
                mappings=mappings,
                origin=self._origin,
                parameters=self._parameter_names(child.moduleparameters),
                sequence_declarations=caller_scope.sequence_declarations,
            )
            self._record_scope(child, scope)
            for nested in child.submodules:
                self._build_submodule(nested, caller_scope, path, generated)
            return
        mappings = self._build_mappings(
            child.parametermappings,
            child.moduleparameters,
            declaring_module=".".join(path),
            caller_module=".".join(caller_scope.module_path),
        )
        scope = Scope(
            parent=caller_scope,
            owner=self._scope_owner(),
            module_path=path,
            kind=ScopeKind.SINGLE_MODULE,
            declarations=self._declarations(
                child.moduleparameters,
                child.localvariables,
                self._generated_variables(generated.get(id(child), ())),
            ),
            mappings=mappings,
            origin=self._origin,
            parameters=self._parameter_names(child.moduleparameters),
            sequence_declarations=self._sequence_map(generated.get(id(child), ())),
        )
        self._record_scope(child, scope)
        for nested in child.submodules:
            self._build_submodule(nested, scope, path, generated)

    @staticmethod
    def _declarations(*groups: Sequence[Variable]) -> dict[str, Variable]:
        return scope_declarations(*groups)

    @staticmethod
    def _parameter_names(parameters: Sequence[Variable]) -> tuple[str, ...]:
        return scope_parameter_names(parameters)

    @staticmethod
    def _generated_variables(declarations: Sequence[GeneratedSequenceDeclaration]) -> tuple[Variable, ...]:
        return scope_generated_variables(declarations)

    @staticmethod
    def _sequence_map(
        declarations: Sequence[GeneratedSequenceDeclaration],
    ) -> dict[str, GeneratedSequenceDeclaration]:
        return scope_sequence_map(declarations)

    @staticmethod
    def _build_mappings(
        mappings: Sequence[ParameterMapping],
        formals: Sequence[Variable] | None,
        *,
        declaring_module: str,
        caller_module: str,
    ) -> tuple[MappingStorage, ...]:
        return scope_mappings(
            mappings,
            formals,
            declaring_module=declaring_module,
            caller_module=caller_module,
        )

    def _record_scope(self, node: object, scope: Scope) -> None:
        self._scopes_by_id[id(node)] = scope

    def _unit_declarations(self) -> tuple[Sequence[DataType], Sequence[ModuleTypeDef]]:
        declarations = self._local_declarations
        if declarations is None:
            declarations = unit_declarations(self._picture)
            self._local_declarations = declarations
        return declarations

    def _local_moduletype_map(self) -> Mapping[str, ModuleTypeDef]:
        table = self._local_moduletypes
        if table is None:
            _records, moduletypes = self._unit_declarations()
            table = {fold_identifier(definition.name): definition for definition in moduletypes}
            self._local_moduletypes = table
        return table

    def _resolve_moduletype(self, name: str) -> ModuleTypeDef | None:
        return self.resolve_moduletype(name).moduletype
