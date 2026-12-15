"""Ordered definition selection across loaded project units.

Resolution is ordered, not ambiguous. A reference checks the optional system
root, the referencing unit itself, then that unit's effective dependency list in
reverse declaration order, so the last listed unique dependency has first
choice. Loading may walk a transitive closure, but direct lookup never borrows a
definition through a transitive dependency.

One selector serves module types, records, reachability, cycle analysis, and
validation. A selected result carries the definition, its owning unit key, the
supplying dependency entry when an external dependency supplied it, and an
explicit status: ``FOUND``, ``MISSING``, or ``PRIVATE``. Privacy filters a
direct reference from another unit, but a public wrapper can still invoke and
export its own private child because the wrapper's reference is resolved in its
defining unit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from sattline_parser.models.ast_model import DataType, ModuleTypeDef
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier

from .dependencies import DependencyEntry
from .identity import UnitIdentity
from .models import SattLineProgram

__all__ = [
    "DefinitionNamespace",
    "DefinitionResolver",
    "DefinitionSelection",
    "SelectionStatus",
    "datatype_resolver",
    "dependency_entries_from_pairs",
    "dependency_entries_from_programs",
    "lookup_dependencies_from_programs",
    "moduletype_resolver",
    "resolve_program_key",
]


class SelectionStatus(StrEnum):
    """The result of selecting one ordered definition."""

    FOUND = "found"
    MISSING = "missing"
    PRIVATE = "private"


class DefinitionNamespace(StrEnum):
    """The declaration namespace a resolver selects from.

    The resolver selects record datatypes and module types across units. The
    additional namespaces label declarations in the resolved project index, so
    each definition key carries the namespace that owns its declaration.
    """

    DATATYPE = "datatype"
    MODULETYPE = "moduletype"
    PROGRAM = "program"
    VARIABLE = "variable"
    PARAMETER = "parameter"
    FIELD = "field"


@dataclass(frozen=True, slots=True)
class DefinitionSelection[T]:
    """One ordered definition selection with its owning unit key."""

    status: SelectionStatus
    definition: T | None = None
    owner: str | None = None
    dependency: DependencyEntry | None = None

    @property
    def found(self) -> bool:
        """Whether the reference selected an invokable definition."""
        return self.status is SelectionStatus.FOUND

    @property
    def is_private(self) -> bool:
        """Whether the name matched a private definition owned by another unit."""
        return self.status is SelectionStatus.PRIVATE


DependencyEntryPairs = Sequence[tuple[str, str, DependencyEntry]]
DependencyEntryMap = Mapping[str, Mapping[str, DependencyEntry]]
DependencyEntrySequenceMap = Mapping[str, Sequence[tuple[str, DependencyEntry]]]
DependencyEntryInput = DependencyEntryMap | DependencyEntrySequenceMap | DependencyEntryPairs


class DefinitionResolver[T]:
    """Select definitions in one requester's direct visibility order.

    ``programs`` is the caller's unit mapping, keyed in its own key space.
    ``lookup_dependencies`` maps each unit key to its effective dependency keys
    already in lookup order: highest priority first. ``dependency_entries``
    maps a requester key to the effective dependency entry that supplied each
    owner key, so an external selection can report the supplying entry.
    Definitions are read from each owning program on first use, so the resolver
    can observe a registry that assembly fills dependency-first.
    """

    def __init__(
        self,
        *,
        programs: Mapping[str, SattLineProgram],
        lookup_dependencies: Mapping[str, Sequence[str]],
        definitions_of: Callable[[SattLineProgram], Sequence[T]],
        name_of: Callable[[T], str],
        is_private: Callable[[T], bool] | None = None,
        namespace: DefinitionNamespace | None = None,
        dependency_entries: DependencyEntryInput | None = None,
        root_definitions: Sequence[T] = (),
    ) -> None:
        self._programs = programs
        self._lookup_dependencies = lookup_dependencies
        self._definitions_of = definitions_of
        self._name_of = name_of
        self._is_private = is_private
        self._namespace = namespace
        self._dependency_entries = dependency_entries
        self._root_definitions = tuple(root_definitions)
        self._root_map: dict[str, T] = {}
        for definition in self._root_definitions:
            self._root_map.setdefault(fold_identifier(self._name_of(definition)), definition)
        self._definitions_cache: dict[str, dict[str, T]] = {}
        self._owner_order_cache: dict[str, tuple[str, ...]] = {}

    @property
    def namespace(self) -> DefinitionNamespace | None:
        """The namespace this resolver selects from, when fixed."""
        return self._namespace

    def owner_order(self, requester: str) -> tuple[str, ...]:
        """Owners searched for *requester*: itself, then direct dependencies."""
        cached = self._owner_order_cache.get(requester)
        if cached is not None:
            return cached
        ordered: list[str] = []
        seen: set[str] = set()
        for owner in (requester, *self._lookup_dependencies.get(requester, ())):
            if owner in seen:
                continue
            seen.add(owner)
            ordered.append(owner)
        result = tuple(ordered)
        self._owner_order_cache[requester] = result
        return result

    def _definitions_for(self, owner: str) -> dict[str, T]:
        cached = self._definitions_cache.get(owner)
        if cached is not None:
            return cached
        program = self._programs.get(owner)
        if program is None:
            # The registry fills during assembly; an owner that has not arrived
            # yet must stay uncached so a later lookup observes its definitions.
            return {}
        selected: dict[str, T] = {}
        for definition in self._definitions_of(program):
            selected.setdefault(fold_identifier(self._name_of(definition)), definition)
        self._definitions_cache[owner] = selected
        return selected

    def _validate_namespace(self, namespace: DefinitionNamespace | str | None) -> DefinitionNamespace | None:
        if namespace is None:
            return self._namespace
        if isinstance(namespace, DefinitionNamespace):
            resolved = namespace
        else:
            try:
                resolved = DefinitionNamespace(namespace)
            except ValueError as exc:
                raise ValueError(f"unknown definition namespace: {namespace!r}") from exc
        if self._namespace is not None and resolved is not self._namespace:
            raise ValueError(
                f"resolver namespace {self._namespace.value!r} cannot select {resolved.value!r} definitions"
            )
        return resolved

    def _dependency_for(self, requester: str, owner: str) -> DependencyEntry | None:
        source = self._dependency_entries
        if source is None:
            return None
        if isinstance(source, Mapping):
            owners = source.get(requester)
            if owners is None:
                return None
            if isinstance(owners, Mapping):
                return owners.get(owner)
            for owner_key, entry in owners:
                if owner_key == owner:
                    return entry
            return None
        for requester_key, owner_key, entry in source:
            if requester_key == requester and owner_key == owner:
                return entry
        return None

    def select(
        self,
        requester: str,
        name: str,
        namespace: DefinitionNamespace | str | None = None,
    ) -> DefinitionSelection[T]:
        """Select *name* in *requester*'s ordered direct visibility."""
        self._validate_namespace(namespace)
        folded = fold_identifier(name)
        root_definition = self._root_map.get(folded)
        if root_definition is not None:
            return DefinitionSelection(SelectionStatus.FOUND, root_definition, None, None)
        for owner in self.owner_order(requester):
            definition = self._definitions_for(owner).get(folded)
            if definition is None:
                continue
            if owner == requester:
                return DefinitionSelection(SelectionStatus.FOUND, definition, owner, None)
            dependency = self._dependency_for(requester, owner)
            if self._is_private is not None and self._is_private(definition):
                return DefinitionSelection(SelectionStatus.PRIVATE, definition, owner, dependency)
            return DefinitionSelection(SelectionStatus.FOUND, definition, owner, dependency)
        return DefinitionSelection(SelectionStatus.MISSING)

    def selected_definitions(self, requester: str) -> tuple[tuple[str | None, T], ...]:
        """One winning ``(owner, definition)`` per visible name for *requester*.

        The system root wins first, then the requester's own definitions, and
        then dependency definitions in lookup order. Root selections carry no
        owning unit key. Names are returned in folded-name order so the result
        is deterministic.
        """
        selected_by_name: dict[str, tuple[str | None, T]] = {
            name: (None, definition) for name, definition in self._root_map.items()
        }
        decided: set[str] = set(self._root_map)
        for owner in self.owner_order(requester):
            for name, definition in self._definitions_for(owner).items():
                if name in decided:
                    continue
                decided.add(name)
                if owner != requester and self._is_private is not None and self._is_private(definition):
                    continue
                selected_by_name[name] = (owner, definition)
        return tuple(selected_by_name[name] for name in sorted(selected_by_name))


def moduletype_resolver(
    programs: Mapping[str, SattLineProgram],
    lookup_dependencies: Mapping[str, Sequence[str]],
    dependency_entries: DependencyEntryInput | None = None,
    root_definitions: Sequence[ModuleTypeDef] = (),
) -> DefinitionResolver[ModuleTypeDef]:
    """A resolver over module-type definitions with direct privacy."""
    return DefinitionResolver(
        programs=programs,
        lookup_dependencies=lookup_dependencies,
        definitions_of=lambda program: unit_declarations(program.code)[1],
        name_of=lambda definition: definition.name,
        is_private=lambda definition: definition.is_private,
        namespace=DefinitionNamespace.MODULETYPE,
        dependency_entries=dependency_entries,
        root_definitions=root_definitions,
    )


def datatype_resolver(
    programs: Mapping[str, SattLineProgram],
    lookup_dependencies: Mapping[str, Sequence[str]],
    dependency_entries: DependencyEntryInput | None = None,
    root_definitions: Sequence[DataType] = (),
) -> DefinitionResolver[DataType]:
    """A resolver over record datatype definitions."""
    return DefinitionResolver(
        programs=programs,
        lookup_dependencies=lookup_dependencies,
        definitions_of=lambda program: unit_declarations(program.code)[0],
        name_of=lambda definition: definition.name,
        namespace=DefinitionNamespace.DATATYPE,
        dependency_entries=dependency_entries,
        root_definitions=root_definitions,
    )


def dependency_entries_from_pairs(
    pairs: Iterable[tuple[str, str, DependencyEntry]],
) -> dict[str, dict[str, DependencyEntry]]:
    """Group ``(requester, owner, entry)`` pairs by requester and owner."""
    grouped: dict[str, dict[str, DependencyEntry]] = {}
    for requester, owner, entry in pairs:
        grouped.setdefault(requester, {})[owner] = entry
    return grouped


def _key_space(programs: Mapping[str, SattLineProgram]) -> dict[str, str]:
    """Program names mapped to caller keys by language identity."""
    lookup: dict[str, str] = {}
    for program_key, program in programs.items():
        lookup.setdefault(UnitIdentity.of(program.name).key, program_key)
    return lookup


def resolve_program_key(
    programs: Mapping[str, SattLineProgram],
    spelling: str,
    *,
    lookup: Mapping[str, str] | None = None,
) -> str | None:
    """The caller's key for *spelling*, or ``None`` when no unit matches.

    An exact mapping key is accepted as written. Any other spelling is compared
    with the program names under the language name table, so case differences
    the language folds resolve while ``Straße`` and ``STRASSE`` stay apart.
    """
    if spelling in programs:
        return spelling
    keys = lookup if lookup is not None else _key_space(programs)
    return keys.get(UnitIdentity.of(spelling).key)


def dependency_entries_from_programs(
    programs: Mapping[str, SattLineProgram],
    *,
    resolve_spelling: Callable[[str], str | None] | None = None,
) -> dict[str, dict[str, DependencyEntry]]:
    """Build each unit's effective dependency entry map in lookup order.

    The ordered list comes from each program's dependency declarations: one
    entry per folded delivered name at its first file position, reversed so the
    last listed unique dependency has first choice. The mapping is keyed by the
    requester key and then the owning unit key, carrying the effective entry
    that selected that owner. A declared name that designates no loaded unit or
    is unsafe is skipped.
    """
    key_space = _key_space(programs)
    result: dict[str, dict[str, DependencyEntry]] = {}
    for key, program in programs.items():
        selected: dict[str, DependencyEntry] = {}
        for entry in program.dependency_declarations.lookup_order:
            if entry.is_unsafe:
                continue
            if resolve_spelling is not None:
                target = resolve_spelling(entry.delivered_name)
            else:
                target = resolve_program_key(programs, entry.delivered_name, lookup=key_space)
            if target is None or target not in programs or target in selected:
                continue
            selected[target] = entry
        result[key] = selected
    return result


def lookup_dependencies_from_programs(
    programs: Mapping[str, SattLineProgram],
    *,
    resolve_spelling: Callable[[str], str | None] | None = None,
) -> dict[str, tuple[str, ...]]:
    """Build each unit's effective direct dependency keys in lookup order.

    The lookup list comes from each program's dependency declarations: one
    entry per folded delivered name at its first file position, reversed so the
    last listed unique dependency has first choice. A declared name that
    designates no loaded unit is skipped, which keeps direct projects built with
    missing dependencies usable while never inventing an owner.
    """
    entries = dependency_entries_from_programs(programs, resolve_spelling=resolve_spelling)
    return {key: tuple(owner_entries) for key, owner_entries in entries.items()}
