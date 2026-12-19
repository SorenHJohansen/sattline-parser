"""Project-layer module selector helpers built on the shared value type."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from sattline_parser.models.walk import unit_declarations
from sattline_parser.module_selectors import (
    ModuleSelector,
    canonical_module_segment,
    classify_module_selector,
    instance_moduletype_names,
    module_selector_matches_paths,
    parse_module_selector,
    split_module_path_segments,
)

from .index import ProjectIndex
from .models import SattLineProgram
from .ownership import program_library_name

__all__ = [
    "ModuleSelector",
    "canonical_module_segment",
    "classify_module_selector",
    "collect_known_module_paths",
    "declared_moduletype_names",
    "instance_moduletype_names",
    "instance_selector_paths",
    "known_selector_paths",
    "module_selector_matches_paths",
    "parse_module_selector",
    "split_module_path_segments",
]


def collect_known_module_paths(
    index: ProjectIndex,
    units: Mapping[str, SattLineProgram],
) -> tuple[tuple[str, ...], ...]:
    """Declared module paths and unit roots known for *units* without expansion."""
    paths: list[tuple[str, ...]] = []
    for unit_key in sorted(units):
        program = units[unit_key]
        for node in index.module_tree(unit_key):
            paths.append(node.path)
        for root in (unit_key, program.name, program_library_name(program)):
            if root:
                paths.append((root,))
    return tuple(dict.fromkeys(paths))


def declared_moduletype_names(programs: Iterable[SattLineProgram]) -> tuple[tuple[str, ...], ...]:
    """Module-type declaration names visible across *programs* without indexing."""
    names: list[tuple[str, ...]] = []
    for program in programs:
        _datatypes, moduletypes = unit_declarations(program.code)
        names.extend((moduletype.name,) for moduletype in moduletypes)
    return tuple(dict.fromkeys(names))


def known_selector_paths(
    index: ProjectIndex,
    scoped_programs: Mapping[str, SattLineProgram],
    *,
    all_programs: Mapping[str, SattLineProgram],
) -> tuple[tuple[str, ...], ...]:
    """Known module paths for selector validation in one query scope."""
    return tuple(
        dict.fromkeys(
            (
                *collect_known_module_paths(index, scoped_programs),
                *declared_moduletype_names(all_programs.values()),
            )
        )
    )


def instance_selector_paths(
    path: tuple[str, ...],
    moduletype_names: tuple[str, ...],
    *,
    program: str | None,
    moduletype_owner: str | None,
) -> tuple[tuple[str, ...], ...]:
    """Candidate module-selector paths for one expanded instance path."""
    paths: list[tuple[str, ...]] = [path]
    for name in moduletype_names:
        paths.append((name,))
    if moduletype_names:
        root = moduletype_owner if moduletype_owner is not None else program
        if root is not None:
            paths.append((root, f"TypeDef:{moduletype_names[0]}"))
    return tuple(paths)
