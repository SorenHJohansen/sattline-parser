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
from typing import Protocol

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
    "ScopeBuilder",
    "TargetView",
    "VisibleDefinitions",
]

ScopeContainer = BasePicture | SingleModule | FrameModule | ModuleTypeDef
Submodule = SingleModule | FrameModule | ModuleTypeInstance


@dataclass(frozen=True, slots=True, init=False)
class VisibleDefinitions:
    """Definitions visible from loaded dependencies.

    ``datatypes`` and ``moduletypes`` accept either a sequence of definitions
    or a mapping from name to definition. Both are normalized to immutable
    tuples in input order. Lookup folds every name with
    :func:`fold_identifier` and returns the first definition for a folded name.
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
            datatypes_by_key.setdefault(fold_identifier(definition.name), definition)
        moduletypes_by_key: dict[str, ModuleTypeDef] = {}
        for definition in moduletype_items:
            moduletypes_by_key.setdefault(fold_identifier(definition.name), definition)
        object.__setattr__(self, "datatypes", datatype_items)
        object.__setattr__(self, "moduletypes", moduletype_items)
        object.__setattr__(self, "_datatypes_by_key", datatypes_by_key)
        object.__setattr__(self, "_moduletypes_by_key", moduletypes_by_key)

    def lookup_datatype(self, name: str) -> DataType | None:
        """Return the first visible datatype whose folded name matches."""
        return self._datatypes_by_key.get(fold_identifier(name))

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None:
        """Return the first visible module type whose folded name matches."""
        return self._moduletypes_by_key.get(fold_identifier(name))


class TargetView(Protocol):
    """Definition lookup supplied by a Wave 6 target view."""

    def lookup_datatype(self, name: str) -> DataType | None: ...

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None: ...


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
    ) -> None:
        self._picture = picture
        self._visible_definitions = visible_definitions
        self._target_view = target_view
        self._owner = owner
        self._origin = origin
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
        root_path = (picture.header.name,) if picture.header.name else ()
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

        _records, moduletypes = unit_declarations(picture)
        for moduletype in moduletypes:
            self._build_moduletype(moduletype, generated, root_scope)
        for child in picture.submodules:
            self._build_submodule(child, root_scope, root_path, generated)

    def _collect_generated(self) -> dict[int, tuple[GeneratedSequenceDeclaration, ...]]:
        """Collect sequence declarations per owning non-frame module."""
        collected: dict[int, list[GeneratedSequenceDeclaration]] = {}

        def visit(container: ScopeContainer, owner_node: ScopeContainer) -> None:
            modulecode = container.modulecode
            if modulecode is not None:
                bucket = collected.setdefault(id(owner_node), [])
                bucket.extend(collect_sequence_declarations(modulecode))
            for child in container.submodules:
                if isinstance(child, ModuleTypeInstance):
                    continue
                if isinstance(child, FrameModule):
                    visit(child, owner_node)
                else:
                    visit(child, child)

        picture = self._picture
        visit(picture, picture)
        _records, moduletypes = unit_declarations(picture)
        for moduletype in moduletypes:
            visit(moduletype, moduletype)
        return {key: tuple(variables) for key, variables in collected.items()}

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
        table: dict[str, Variable] = {}
        for group in groups:
            for variable in group:
                table.setdefault(fold_identifier(variable.name), variable)
        return table

    @staticmethod
    def _parameter_names(parameters: Sequence[Variable]) -> tuple[str, ...]:
        return tuple(fold_identifier(parameter.name) for parameter in parameters)

    @staticmethod
    def _generated_variables(declarations: Sequence[GeneratedSequenceDeclaration]) -> tuple[Variable, ...]:
        return tuple(declaration.variable for declaration in declarations)

    @staticmethod
    def _sequence_map(
        declarations: Sequence[GeneratedSequenceDeclaration],
    ) -> dict[str, GeneratedSequenceDeclaration]:
        return {fold_identifier(declaration.name): declaration for declaration in declarations}

    @staticmethod
    def _build_mappings(
        mappings: Sequence[ParameterMapping],
        formals: Sequence[Variable] | None,
        *,
        declaring_module: str,
        caller_module: str,
    ) -> tuple[MappingStorage, ...]:
        if not mappings:
            return ()
        return build_mapping_storage(
            mappings,
            formals,
            declaring_module=declaring_module,
            caller_module=caller_module,
        )

    def _record_scope(self, node: object, scope: Scope) -> None:
        self._scopes_by_id[id(node)] = scope

    def _local_moduletype_map(self) -> Mapping[str, ModuleTypeDef]:
        table = self._local_moduletypes
        if table is None:
            _records, moduletypes = unit_declarations(self._picture)
            table = {fold_identifier(definition.name): definition for definition in moduletypes}
            self._local_moduletypes = table
        return table

    def _resolve_moduletype(self, name: str) -> ModuleTypeDef | None:
        local = self._local_moduletype_map().get(fold_identifier(name))
        if local is not None:
            return local
        visible = self._visible_definitions
        if visible is not None:
            found = visible.lookup_moduletype(name)
            if found is not None:
                return found
        target_view = self._target_view
        if target_view is not None:
            return target_view.lookup_moduletype(name)
        return None
