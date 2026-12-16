"""Invoked-module reachability across a loaded project.

A program file can define many module types; a library file usually defines far
more than any one consumer invokes. Validation for an invoked scope starts at
the selected program's own module tree, follows every ``ModuleTypeInstance``
reference into the selected loaded definitions, and continues through the
submodules of those definitions. Only the module types reached this way are
validated.

Every reference uses the same ordered direct selection service as validation and
cycle analysis: the referencing unit itself, then its effective dependency list
in lookup order. A transitive dependency is loaded but never directly visible,
and a private definition can be invoked only from its defining unit.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence

from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)
from sattline_parser.models.walk import unit_containers
from sattline_parser.names import fold_identifier

from .identity import UnitIdentity
from .models import SattLineProgram
from .resolution import (
    DefinitionNamespace,
    DefinitionResolver,
    dependency_entries_from_programs,
    lookup_dependencies_from_programs,
    moduletype_resolver,
    resolve_program_key,
)

ModuleNode = SingleModule | FrameModule | ModuleTypeInstance


def iter_moduletype_refs(nodes: Iterable[ModuleNode]) -> Iterable[str]:
    """Yield every module-type name referenced below ``nodes``."""
    stack = list(reversed(tuple(nodes)))
    while stack:
        node = stack.pop()
        if isinstance(node, ModuleTypeInstance):
            yield node.moduletype_name
        else:
            stack.extend(reversed(node.submodules))


def _key_space(programs: Mapping[str, SattLineProgram]) -> dict[str, str]:
    """Program names mapped to their caller keys by language identity."""
    lookup: dict[str, str] = {}
    for program_key, program in programs.items():
        lookup.setdefault(UnitIdentity.of(program.name).key, program_key)
    return lookup


def visible_program_keys(
    programs: Mapping[str, SattLineProgram],
    key: str,
    dependencies: Sequence[str],
) -> frozenset[str]:
    """Loading-closure program keys: *key* itself plus transitive dependencies.

    This is the loading closure, not the direct lookup visibility used by
    references. A dependency sidecar is resolved in the caller's key space: an
    exact mapping key first, then the program's own name compared with the
    language name table. The result holds the caller's keys, never a spelling
    invented here.
    """
    lookup = _key_space(programs)
    visible = {key}
    seen = {key}
    pending = list(dependencies)
    while pending:
        current = resolve_program_key(programs, pending.pop(), lookup=lookup)
        if current is None or current in seen:
            continue
        seen.add(current)
        visible.add(current)
        pending.extend(
            entry.delivered_name
            for entry in programs[current].dependency_declarations.lookup_order
            if not entry.is_unsafe
        )
    return frozenset(visible)


def invoked_moduletypes(
    programs: Mapping[str, SattLineProgram],
    targets: Iterable[str],
    *,
    lookup_dependencies: Mapping[str, Sequence[str]] | None = None,
    resolver: DefinitionResolver[ModuleTypeDef] | None = None,
) -> dict[str, set[str]]:
    """Map each program key to the module-type names reached from ``targets``.

    ``programs`` is the registry: program key to a program with ``code`` (a
    :class:`BasePicture`). ``targets`` name programs in the caller's key space:
    an exact mapping key, or a program name that matches under
    :func:`~sattline_parser.names.fold_identifier`. A target contributes every
    module type in its own file and every library module type its submodules
    invoke. Those library definitions contribute their own nested invocations,
    transitively. Keys are the mapping keys the caller supplied, and the values
    are module-type names folded with
    :func:`sattline_parser.names.fold_identifier`, so a caller can compare them
    with the language name table.

    ``lookup_dependencies`` maps each program key to its effective direct
    dependency keys in lookup order. The loader passes its resolved mapping;
    without it, each program's dependency declarations are used. ``resolver``
    lets the loader share one selection service across validation passes.
    """
    if resolver is None:
        dependency_entries = dependency_entries_from_programs(programs)
        dependencies = (
            lookup_dependencies if lookup_dependencies is not None else lookup_dependencies_from_programs(programs)
        )
        resolver = moduletype_resolver(programs, dependencies, dependency_entries=dependency_entries)
    lookup = _key_space(programs)

    pending: deque[tuple[str, str]] = deque()
    for target in targets:
        resolved = resolve_program_key(programs, target, lookup=lookup)
        if resolved is None:
            continue
        program = programs[resolved]
        for container in unit_containers(program.code):
            if isinstance(container, (BasePicture, ModuleTypeDef)):
                pending.extend((reference, resolved) for reference in iter_moduletype_refs(container.submodules))

    reachable: dict[str, set[str]] = {}
    seen: set[tuple[str, str]] = set()
    while pending:
        name, requester = pending.popleft()
        folded = fold_identifier(name)
        if (folded, requester) in seen:
            continue
        seen.add((folded, requester))
        selection = resolver.select(requester, name, namespace=DefinitionNamespace.MODULETYPE)
        if selection.definition is None or selection.owner is None or not selection.found:
            continue
        key = selection.owner
        moduletype = selection.definition
        reachable.setdefault(key, set()).add(fold_identifier(moduletype.name))
        pending.extend((reference, key) for reference in iter_moduletype_refs(moduletype.submodules))
    return reachable


__all__ = ["invoked_moduletypes", "iter_moduletype_refs", "visible_program_keys"]
