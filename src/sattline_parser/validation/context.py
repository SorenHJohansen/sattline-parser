"""Per-load validation context sharing construction across project units.

A project load validates many units against the same immutable snapshot. The
builtin record table, unit declarations, record definitions, owner origin map,
record maps, type graphs, and scope builders are constructed through this
context so repeated units and repeated target validation reuse the same
owner-aware inputs. The context belongs to one load or project snapshot and is
never a process-global cache; standalone validation builds a fresh context for
its one call.

Every cache is keyed by the owning unit and the exact visible definition set.
A record definition cache key includes the defining owner, and the origin map
refuses ambiguous same-origin owners instead of selecting one arbitrarily, so
a definition from one unit or library cannot leak into another.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from sattline_parser.builtins.records import BUILTIN_RECORD_SPECS
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ModuleTypeDef,
    Variable,
)
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.validation.scope_builder import ScopeBuilder, VisibleDefinitions
from sattline_parser.validation.type_graph import (
    OwnerKey,
    RecordDef,
    RecordResolver,
    TypeGraph,
    make_record_def,
)

__all__ = [
    "UnitValidationContext",
    "ValidationLoadContext",
]

type UnitDeclarations = tuple[tuple[DataType, ...], tuple[ModuleTypeDef, ...]]
type VisibilityKey = tuple[tuple[int, ...], tuple[int, ...]]
type CallbackKey = object
type UnitContextKey = tuple[str | None, int, VisibilityKey, CallbackKey, CallbackKey, bool]


def _callback_key(callback: object) -> object:
    """Use semantic equality for hashable callbacks and identity otherwise."""
    if isinstance(callback, Hashable):
        return callback
    return ("unhashable", id(callback))


_MISSING = object()


def _build_builtin_records() -> Mapping[str, DataType]:
    """Build the immutable builtin record catalogue shared by every context."""
    builtin_records: dict[str, DataType] = {}
    for name, specs in BUILTIN_RECORD_SPECS.items():
        record = DataType(
            name=name,
            description=None,
            datecode=None,
            var_list=[
                Variable(name=field_name, datatype=datatype, state=None, const=None) for field_name, datatype in specs
            ],
        )
        freeze_ast(record)
        builtin_records[fold_identifier(name)] = record
    return MappingProxyType(builtin_records)


_BUILTIN_RECORDS: Mapping[str, DataType] = _build_builtin_records()


@dataclass(frozen=True, slots=True)
class UnitValidationContext:
    """Immutable validation inputs constructed once for one unit and visibility."""

    local_datatypes: tuple[DataType, ...]
    local_moduletypes: tuple[ModuleTypeDef, ...]
    records: Mapping[str, DataType]
    moduletypes: Mapping[str, ModuleTypeDef]
    type_graph: TypeGraph
    scopes: ScopeBuilder
    ambiguous_local_moduletypes: frozenset[str]
    declared_datatypes: frozenset[str]


class ValidationLoadContext:
    """Owner-aware validation construction shared by the units of one load.

    All caches are private to this instance and bounded by the units and visible
    definition sets the load validates. Public methods are read-only except for
    registering the unit-origin map used to resolve owner keys.
    """

    __slots__ = (
        "_builtin_records",
        "_declarations",
        "_origin_owners",
        "_record_defs",
        "_unit_contexts",
    )

    def __init__(self) -> None:
        self._builtin_records: Mapping[str, DataType] = _BUILTIN_RECORDS
        self._declarations: dict[int, tuple[BasePicture, tuple[DataType, ...], tuple[ModuleTypeDef, ...]]] = {}
        self._origin_owners: dict[tuple[str | None, str | None], str | None] = {}
        self._record_defs: dict[tuple[int, OwnerKey], tuple[DataType, RecordDef]] = {}
        self._unit_contexts: dict[UnitContextKey, UnitValidationContext] = {}

    def register_unit_origin(self, unit_key: str, file_name: str | None, library: str | None) -> None:
        """Remember the owning unit key for one recorded origin pair.

        A second unit claiming the same origin makes the origin ambiguous, so
        the mapping is cleared and owner-aware lookup refuses to guess.
        """
        if file_name is None:
            return
        origin = (file_name, library)
        existing = self._origin_owners.get(origin, _MISSING)
        if existing is _MISSING:
            self._origin_owners[origin] = unit_key
        elif existing != unit_key:
            self._origin_owners[origin] = None

    def owner_key_for_origin(self, file_name: str | None, library: str | None) -> OwnerKey | None:
        """The owner key of the unit that recorded *file_name* and *library*."""
        owner = self._origin_owners.get((file_name, library))
        if owner is None:
            return None
        return ("unit", owner, None)

    def declarations_for(self, picture: BasePicture) -> UnitDeclarations:
        """Unit-owned record and module-type declarations, cached per picture."""
        cached = self._declarations.get(id(picture))
        if cached is not None:
            return cached[1], cached[2]
        datatypes, moduletypes = unit_declarations(picture)
        result = (tuple(datatypes), tuple(moduletypes))
        self._declarations[id(picture)] = (picture, *result)
        return result

    def record_def_for(self, datatype: DataType, owner: OwnerKey) -> RecordDef:
        """Build or reuse the immutable record definition for one owned datatype."""
        key = (id(datatype), owner)
        cached = self._record_defs.get(key)
        if cached is not None:
            return cached[1]
        record = make_record_def(datatype, owner)
        self._record_defs[key] = (datatype, record)
        return record

    def context_for(
        self,
        picture: BasePicture,
        *,
        unit_key: str | None,
        external_datatypes: Sequence[DataType],
        external_moduletype_defs: Sequence[ModuleTypeDef],
        owner_of: Callable[[DataType, bool], OwnerKey] | None,
        record_resolver: RecordResolver | None,
        partial_unit_keys: Collection[str] = (),
    ) -> UnitValidationContext:
        """Construction data for one unit and its exact visible definitions."""
        local_datatypes, local_moduletypes = self.declarations_for(picture)
        visibility_key: VisibilityKey = (
            tuple(id(datatype) for datatype in external_datatypes),
            tuple(id(moduletype) for moduletype in external_moduletype_defs),
        )
        visibility_incomplete = unit_key is not None and unit_key in partial_unit_keys
        cache_key: UnitContextKey = (
            unit_key,
            id(picture),
            visibility_key,
            _callback_key(owner_of),
            _callback_key(record_resolver),
            visibility_incomplete,
        )
        cached = self._unit_contexts.get(cache_key)
        if cached is not None:
            return cached
        built = self._build_unit_context(
            picture,
            local_datatypes=local_datatypes,
            local_moduletypes=local_moduletypes,
            external_datatypes=external_datatypes,
            external_moduletype_defs=external_moduletype_defs,
            owner_of=owner_of,
            record_resolver=record_resolver,
            visibility_incomplete=visibility_incomplete,
        )
        self._unit_contexts[cache_key] = built
        return built

    def _build_unit_context(
        self,
        picture: BasePicture,
        *,
        local_datatypes: tuple[DataType, ...],
        local_moduletypes: tuple[ModuleTypeDef, ...],
        external_datatypes: Sequence[DataType],
        external_moduletype_defs: Sequence[ModuleTypeDef],
        owner_of: Callable[[DataType, bool], OwnerKey] | None,
        record_resolver: RecordResolver | None,
        visibility_incomplete: bool = False,
    ) -> UnitValidationContext:
        records: dict[str, DataType] = dict(self._builtin_records)
        for datatype in external_datatypes:
            records[fold_identifier(datatype.name)] = datatype
        local_record_keys: set[str] = set()
        duplicate_record_keys: set[str] = set()
        for datatype in local_datatypes:
            key = fold_identifier(datatype.name)
            if key in local_record_keys:
                duplicate_record_keys.add(key)
            local_record_keys.add(key)
            records[key] = datatype
        for key in duplicate_record_keys:
            records.pop(key, None)

        moduletypes: dict[str, ModuleTypeDef] = {}
        for moduletype in external_moduletype_defs:
            moduletypes[fold_identifier(moduletype.name)] = moduletype
        local_moduletype_keys: set[str] = set()
        duplicate_moduletype_keys: set[str] = set()
        for moduletype in local_moduletypes:
            key = fold_identifier(moduletype.name)
            if key in local_moduletype_keys:
                duplicate_moduletype_keys.add(key)
            local_moduletype_keys.add(key)
            moduletypes[key] = moduletype
        for key in duplicate_moduletype_keys:
            moduletypes.pop(key, None)

        return UnitValidationContext(
            local_datatypes=local_datatypes,
            local_moduletypes=local_moduletypes,
            records=MappingProxyType(records),
            moduletypes=MappingProxyType(moduletypes),
            type_graph=TypeGraph.from_datatypes(
                local_datatypes,
                fallback=external_datatypes,
                owner_of=owner_of,
                record_resolver=record_resolver,
                record_def_builder=self.record_def_for,
                visibility_incomplete=visibility_incomplete,
            ),
            scopes=ScopeBuilder(
                picture,
                visible_definitions=VisibleDefinitions(
                    datatypes=external_datatypes,
                    moduletypes=external_moduletype_defs,
                ),
                local_declarations=(local_datatypes, local_moduletypes),
            ),
            ambiguous_local_moduletypes=frozenset(duplicate_moduletype_keys),
            declared_datatypes=frozenset(local_record_keys),
        )
