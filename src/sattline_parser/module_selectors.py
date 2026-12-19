"""Canonical module-path selectors shared across parser commands.

A module selector names either a module path prefix or one module-type (or
module) name. Slash and dot separators are accepted, quoted segments keep dots
inside the name, and the synthetic ``TypeDef:`` path prefix is ignored for
matching. Selectors are pure value types so lower layers such as review can use
them without importing the project layer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sattline_parser.names import fold_identifier

__all__ = [
    "ModuleSelector",
    "canonical_module_segment",
    "classify_module_selector",
    "instance_moduletype_names",
    "module_selector_matches_paths",
    "parse_module_selector",
    "split_module_path_segments",
]

_PATH_SEGMENT_RE = re.compile(r"\s*((?:TypeDef:)?'[^'\r\n]+'(?:#\d+)?|[^./\\]+)", re.IGNORECASE)
_TYPEDEF_PREFIX = fold_identifier("typedef:")


def canonical_module_segment(segment: str) -> str:
    """Fold one module path segment, dropping the synthetic ``TypeDef:`` prefix."""
    folded = fold_identifier(segment)
    return folded[len(_TYPEDEF_PREFIX) :] if folded.startswith(_TYPEDEF_PREFIX) else folded


def split_module_path_segments(value: str) -> tuple[str, ...]:
    """Split a slash or dot separated module path without folding its segments."""
    return tuple(part.strip() for part in _PATH_SEGMENT_RE.findall(value) if part.strip())


@dataclass(frozen=True, slots=True)
class ModuleSelector:
    """One canonical module path prefix or module-type name selector."""

    display: str
    parts: tuple[str, ...]

    def matches_path(self, path: Sequence[str]) -> bool:
        """Whether *path* starts with the selector or contains a one-segment name."""
        canonical = tuple(canonical_module_segment(part) for part in path)
        if len(canonical) >= len(self.parts) and canonical[: len(self.parts)] == self.parts:
            return True
        return len(self.parts) == 1 and self.parts[0] in canonical


def parse_module_selector(value: str | Sequence[str]) -> ModuleSelector:
    """Parse a module path prefix or module-type name into folded segments."""
    if isinstance(value, str):
        raw = split_module_path_segments(value)
        display = value
    else:
        raw = tuple(part.strip() for part in value if part.strip())
        display = ".".join(value)
    if not raw:
        raise ValueError("module selector requires a path")
    return ModuleSelector(display=display, parts=tuple(canonical_module_segment(part) for part in raw))


def module_selector_matches_paths(selector: ModuleSelector, paths: Iterable[Sequence[str]]) -> bool:
    """Whether any candidate path matches *selector*."""
    return any(selector.matches_path(path) for path in paths)


def classify_module_selector(
    selector: ModuleSelector,
    known_paths: Sequence[Sequence[str]],
) -> str:
    """Classify a selector as ``exact``, ``relaxed``, or ``unknown``.

    ``exact`` matches a declared module path or module-type name. ``relaxed``
    names a loaded unit root followed only by declared segments, which can be
    a concrete runtime path assembled through module-type expansion.
    """
    if module_selector_matches_paths(selector, known_paths):
        return "exact"
    if len(selector.parts) == 1:
        return "unknown"
    known_segments = {canonical_module_segment(segment) for path in known_paths for segment in path}
    roots = {canonical_module_segment(path[0]) for path in known_paths if path}
    if selector.parts[0] in roots and all(part in known_segments for part in selector.parts):
        return "relaxed"
    return "unknown"


def instance_moduletype_names(
    instances: Iterable[tuple[tuple[str, ...], str | None]],
) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Module-type names on each instance path and its enclosing instance prefixes."""
    pairs = tuple(instances)
    by_path = {path: name for path, name in pairs if name is not None}
    result: dict[tuple[str, ...], tuple[str, ...]] = {}
    for path, _name in pairs:
        names: list[str] = []
        for end in range(len(path), 0, -1):
            name = by_path.get(path[:end])
            if name is not None:
                names.append(name)
        result[path] = tuple(dict.fromkeys(names))
    return result
