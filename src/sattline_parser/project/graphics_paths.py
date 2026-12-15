"""Graphical module navigation grammar and resolver.

A graphical module path is a runtime navigation string, separate from static
dotted variable references and from executable module invocation syntax. The
grammar is a small token language:

* ``0`` starts at the root module.
* ``+`` selects the first child.
* ``-`` navigates to the enclosing parent module.
* ``>`` and ``<`` select the next and previous sibling with wraparound.
* ``*Name`` recursively searches descendants depth-first for a named module.
* ``Name`` searches the current and sibling modules, checking the current
  module, earlier siblings backwards, then following siblings forwards.
* ``Unit:`` selects a loaded program unit as the starting point.

Everything is parsed into explicit steps before resolution. The resolver keeps
every step result, every candidate path it considered, the selected path, and
the module dependency fact. Matching uses the language byte-fold table while
the written spelling is preserved.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from sattline_parser.names import fold_identifier

__all__ = [
    "GraphicsModuleDependency",
    "GraphicsModuleDependencyKind",
    "GraphicsModuleEnvironment",
    "GraphicsModuleNode",
    "GraphicsModulePath",
    "GraphicsModulePathError",
    "GraphicsModulePathResolution",
    "GraphicsModulePathStatus",
    "GraphicsModulePathStep",
    "GraphicsModulePathStepKind",
    "GraphicsPathCandidate",
    "GraphicsPathStepResult",
    "parse_graphics_module_path",
]

_PATH_OPERATORS = frozenset("+-*<>")
_NAME_STOP = frozenset("+-*<>: \t\r\n")
_LIBS_PREFIX = "%LIBS%"


def _is_path_name_character(character: str) -> bool:
    return character.isalnum() or character in "_$'"


class GraphicsModulePathStepKind(StrEnum):
    """One operation in a graphical module navigation path."""

    ROOT = "root"
    PARENT = "parent"
    FIRST_CHILD = "first_child"
    PREVIOUS_SIBLING = "previous_sibling"
    NEXT_SIBLING = "next_sibling"
    RECURSIVE_DESCENDANT = "recursive_descendant"
    NAMED_SIBLING = "named_sibling"


@dataclass(frozen=True, slots=True)
class GraphicsModulePathStep:
    """One parsed path step with its written spelling and source offset."""

    kind: GraphicsModulePathStepKind
    raw_text: str
    offset: int
    name: str | None = None

    @property
    def folded_name(self) -> str | None:
        """The language-folded matching key for a named step."""
        return None if self.name is None else fold_identifier(self.name)


@dataclass(frozen=True, slots=True)
class GraphicsModulePath:
    """A parsed graphical module navigation string."""

    raw_text: str
    qualifier_raw: str | None
    qualifier: str | None
    qualifier_path_prefix: str | None
    qualifier_key: str | None
    steps: tuple[GraphicsModulePathStep, ...]

    @property
    def has_qualifier(self) -> bool:
        """Whether the path starts from a named loaded program unit."""
        return self.qualifier_key is not None


class GraphicsModulePathError(ValueError):
    """A graphical module navigation string could not be parsed."""

    def __init__(self, message: str, *, offset: int) -> None:
        self.message = message
        self.offset = offset
        super().__init__(f"{message} at character {offset}")


class GraphicsModulePathStatus(StrEnum):
    """Outcome of resolving one graphical module path."""

    RESOLVED = "resolved"
    UNIT_NOT_FOUND = "unit_not_found"
    START_NOT_FOUND = "start_not_found"
    STEP_NOT_FOUND = "step_not_found"


class GraphicsModuleDependencyKind(StrEnum):
    """Why a module is referenced by a graphics companion."""

    MODULE_NAVIGATION = "module_navigation"
    EXECUTABLE_INVOCATION = "executable_invocation"


@dataclass(frozen=True, slots=True)
class GraphicsModuleNode:
    """One module in a synthetic or parsed graphical module tree."""

    name: str
    children: tuple[GraphicsModuleNode, ...] = ()


@dataclass(frozen=True, slots=True)
class GraphicsPathCandidate:
    """One candidate node path considered by a resolution step."""

    step_index: int
    step_kind: GraphicsModulePathStepKind
    node_path: tuple[str, ...]
    selected: bool = False


@dataclass(frozen=True, slots=True)
class GraphicsPathStepResult:
    """The candidates and selection produced by one path step."""

    step_index: int
    step: GraphicsModulePathStep
    candidates: tuple[GraphicsPathCandidate, ...]
    selected_path: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class GraphicsModuleDependency:
    """A graphics module dependency fact, separate from executable invocation.

    The dependency carries the parsed navigation path, the selected module path
    when resolved, the loaded unit spelling and the dependency kind. It does not
    create a source invocation or add executable reference syntax.
    """

    path: GraphicsModulePath
    resolved_path: tuple[str, ...] | None = None
    resolved_unit: str | None = None
    status: GraphicsModulePathStatus | None = None
    kind: GraphicsModuleDependencyKind = GraphicsModuleDependencyKind.MODULE_NAVIGATION

    @property
    def raw_text(self) -> str:
        """The written navigation string."""
        return self.path.raw_text

    @property
    def qualifier(self) -> str | None:
        """The loaded unit name after path-prefix stripping."""
        return self.path.qualifier

    @property
    def steps(self) -> tuple[GraphicsModulePathStep, ...]:
        """Every parsed navigation step in order."""
        return self.path.steps

    @property
    def is_executable_invocation(self) -> bool:
        """Graphics navigation is never an executable module invocation."""
        return False


@dataclass(frozen=True, slots=True)
class GraphicsModulePathResolution:
    """Every step result and candidate from resolving one module path."""

    path: GraphicsModulePath
    status: GraphicsModulePathStatus
    resolved_path: tuple[str, ...] | None = None
    resolved_unit: str | None = None
    resolved_node: GraphicsModuleNode | None = None
    step_results: tuple[GraphicsPathStepResult, ...] = ()

    @property
    def is_resolved(self) -> bool:
        """Whether every step selected a module."""
        return self.status is GraphicsModulePathStatus.RESOLVED

    @property
    def candidates(self) -> tuple[GraphicsPathCandidate, ...]:
        """Every candidate from every step, in resolution order."""
        return tuple(candidate for result in self.step_results for candidate in result.candidates)

    @property
    def dependency(self) -> GraphicsModuleDependency:
        """The module dependency fact for this resolution."""
        return GraphicsModuleDependency(
            path=self.path,
            resolved_path=self.resolved_path,
            resolved_unit=self.resolved_unit,
            status=self.status,
            kind=GraphicsModuleDependencyKind.MODULE_NAVIGATION,
        )


@dataclass(frozen=True, slots=True)
class _NodeLocation:
    node: GraphicsModuleNode
    parent: _NodeLocation | None
    index: int
    path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _TreeIndex:
    root: _NodeLocation
    by_id: Mapping[int, _NodeLocation]


def _strip_qualifier_path_prefix(qualifier_raw: str) -> tuple[str, str | None]:
    separator_index = max(qualifier_raw.rfind(":"), qualifier_raw.rfind("/"), qualifier_raw.rfind("\\"))
    path_prefix: str | None = None
    name = qualifier_raw
    if separator_index >= 0:
        path_prefix = qualifier_raw[: separator_index + 1]
        name = qualifier_raw[separator_index + 1 :]
    if name[: len(_LIBS_PREFIX)].upper() == _LIBS_PREFIX:
        prefix = (path_prefix or "") + name[: len(_LIBS_PREFIX)]
        path_prefix = prefix
        name = name[len(_LIBS_PREFIX) :]
    return name, path_prefix


_SIMPLE_STEP_KINDS: dict[str, GraphicsModulePathStepKind] = {
    "+": GraphicsModulePathStepKind.FIRST_CHILD,
    "-": GraphicsModulePathStepKind.PARENT,
    ">": GraphicsModulePathStepKind.NEXT_SIBLING,
    "<": GraphicsModulePathStepKind.PREVIOUS_SIBLING,
}


def _parse_qualifier(
    stripped_text: str,
    original_text: str,
) -> tuple[str | None, str | None, str | None, str | None, str, int]:
    path_offset = len(original_text) - len(original_text.lstrip())
    colon_index = stripped_text.rfind(":")
    if colon_index < 0:
        return None, None, None, None, stripped_text, path_offset
    qualifier_raw = stripped_text[:colon_index]
    if any(character in qualifier_raw for character in _PATH_OPERATORS):
        raise GraphicsModulePathError("unexpected qualifier separator", offset=path_offset + colon_index)
    extracted, qualifier_path_prefix = _strip_qualifier_path_prefix(qualifier_raw)
    if not extracted:
        raise GraphicsModulePathError("loaded-unit qualifier is empty", offset=path_offset + colon_index)
    remainder = stripped_text[colon_index + 1 :]
    leading = len(remainder) - len(remainder.lstrip())
    return (
        qualifier_raw,
        extracted,
        qualifier_path_prefix,
        fold_identifier(extracted),
        remainder.lstrip(),
        path_offset + colon_index + 1 + leading,
    )


def _read_path_name(path_text: str, index: int) -> tuple[str, int]:
    end = index
    while end < len(path_text) and path_text[end] not in _NAME_STOP:
        end += 1
    return path_text[index:end], end


def _parse_path_steps(path_text: str, path_offset: int) -> tuple[GraphicsModulePathStep, ...]:
    steps: list[GraphicsModulePathStep] = []
    index = 0
    while index < len(path_text):
        character = path_text[index]
        if character in " \t\r\n":
            index += 1
            continue
        absolute_offset = path_offset + index
        simple_kind = _SIMPLE_STEP_KINDS.get(character)
        if simple_kind is not None:
            steps.append(GraphicsModulePathStep(simple_kind, character, absolute_offset))
            index += 1
            continue
        if character == "*":
            name, name_end = _read_path_name(path_text, index + 1)
            if not name:
                raise GraphicsModulePathError("recursive descendant search needs a module name", offset=absolute_offset)
            if any(not _is_path_name_character(item) for item in name):
                raise GraphicsModulePathError(f"invalid module name {name!r}", offset=absolute_offset + 1)
            steps.append(
                GraphicsModulePathStep(
                    GraphicsModulePathStepKind.RECURSIVE_DESCENDANT,
                    path_text[index:name_end],
                    absolute_offset,
                    name=name,
                )
            )
            index = name_end
            continue
        if character == "0" and (index + 1 == len(path_text) or path_text[index + 1] in _NAME_STOP):
            steps.append(GraphicsModulePathStep(GraphicsModulePathStepKind.ROOT, "0", absolute_offset))
            index += 1
            continue
        name, name_end = _read_path_name(path_text, index)
        if any(not _is_path_name_character(item) for item in name):
            raise GraphicsModulePathError(f"invalid module name {name!r}", offset=absolute_offset)
        if name[0].isdigit():
            raise GraphicsModulePathError(f"module name cannot start with a digit: {name!r}", offset=absolute_offset)
        steps.append(
            GraphicsModulePathStep(
                GraphicsModulePathStepKind.NAMED_SIBLING,
                name,
                absolute_offset,
                name=name,
            )
        )
        index = name_end
    return tuple(steps)


def parse_graphics_module_path(text: str) -> GraphicsModulePath:
    """Parse a graphical module navigation string into explicit steps."""
    stripped_text = text.strip()
    qualifier_raw, qualifier, qualifier_path_prefix, qualifier_key, path_text, path_offset = _parse_qualifier(
        stripped_text, text
    )
    return GraphicsModulePath(
        raw_text=text,
        qualifier_raw=qualifier_raw,
        qualifier=qualifier,
        qualifier_path_prefix=qualifier_path_prefix,
        qualifier_key=qualifier_key,
        steps=_parse_path_steps(path_text, path_offset),
    )


def _index_tree(root: GraphicsModuleNode) -> _TreeIndex:
    locations: dict[int, _NodeLocation] = {}

    def visit(
        node: GraphicsModuleNode,
        parent: _NodeLocation | None,
        index: int,
        parent_path: tuple[str, ...],
    ) -> _NodeLocation:
        path = (*parent_path, node.name)
        location = _NodeLocation(node=node, parent=parent, index=index, path=path)
        locations[id(node)] = location
        for child_index, child in enumerate(node.children):
            visit(child, location, child_index, path)
        return location

    root_location = visit(root, None, 0, ())
    return _TreeIndex(root=root_location, by_id=locations)


def _index_children_from(index: _TreeIndex, parent: _NodeLocation) -> tuple[_NodeLocation, ...]:
    by_id = index.by_id
    return tuple(by_id[id(child)] for child in parent.node.children)


def _start_location(index: _TreeIndex, start: tuple[str, ...]) -> _NodeLocation | None:
    current = index.root
    for name in start:
        key = fold_identifier(name)
        match = next(
            (child for child in _index_children_from(index, current) if fold_identifier(child.node.name) == key),
            None,
        )
        if match is None:
            return None
        current = match
    return current


def _empty_units() -> dict[str, GraphicsModuleNode]:
    return {}


@dataclass(frozen=True, slots=True)
class GraphicsModuleEnvironment:
    """Loaded module trees used to resolve graphical navigation paths."""

    root: GraphicsModuleNode
    units: Mapping[str, GraphicsModuleNode] = field(default_factory=_empty_units)

    def resolve(
        self,
        path: GraphicsModulePath | str,
        *,
        start: tuple[str, ...] = (),
    ) -> GraphicsModulePathResolution:
        """Resolve *path* from *start* and return every step and candidate."""
        parsed = parse_graphics_module_path(path) if isinstance(path, str) else path
        selected_root = self.root
        resolved_unit: str | None = None
        if parsed.qualifier_key is not None:
            match = next(
                ((name, node) for name, node in self.units.items() if fold_identifier(name) == parsed.qualifier_key),
                None,
            )
            if match is None:
                return GraphicsModulePathResolution(
                    path=parsed,
                    status=GraphicsModulePathStatus.UNIT_NOT_FOUND,
                    resolved_unit=None,
                    resolved_path=None,
                )
            resolved_unit, selected_root = match
        tree = _index_tree(selected_root)
        if parsed.qualifier_key is None and start:
            current = _start_location(tree, start)
            if current is None:
                return GraphicsModulePathResolution(
                    path=parsed,
                    status=GraphicsModulePathStatus.START_NOT_FOUND,
                    resolved_unit=None,
                )
        else:
            current = tree.root
        step_results: list[GraphicsPathStepResult] = []
        for step_index, step in enumerate(parsed.steps):
            result, next_location = _resolve_step(
                tree,
                current,
                step,
                step_index=step_index,
            )
            step_results.append(result)
            if next_location is None:
                return GraphicsModulePathResolution(
                    path=parsed,
                    status=GraphicsModulePathStatus.STEP_NOT_FOUND,
                    resolved_path=None,
                    resolved_unit=resolved_unit,
                    resolved_node=None,
                    step_results=tuple(step_results),
                )
            current = next_location
        return GraphicsModulePathResolution(
            path=parsed,
            status=GraphicsModulePathStatus.RESOLVED,
            resolved_path=current.path,
            resolved_unit=resolved_unit,
            resolved_node=current.node,
            step_results=tuple(step_results),
        )


def _candidate(
    step_index: int,
    step: GraphicsModulePathStep,
    location: _NodeLocation,
    *,
    selected: bool,
) -> GraphicsPathCandidate:
    return GraphicsPathCandidate(
        step_index=step_index,
        step_kind=step.kind,
        node_path=location.path,
        selected=selected,
    )


def _selected_result(
    step: GraphicsModulePathStep,
    step_index: int,
    candidates: list[GraphicsPathCandidate],
    selected: _NodeLocation,
) -> tuple[GraphicsPathStepResult, _NodeLocation]:
    candidates.append(_candidate(step_index, step, selected, selected=True))
    return (
        GraphicsPathStepResult(
            step_index=step_index,
            step=step,
            candidates=tuple(candidates),
            selected_path=selected.path,
        ),
        selected,
    )


def _failed_result(
    step: GraphicsModulePathStep,
    step_index: int,
    candidates: list[GraphicsPathCandidate],
) -> tuple[GraphicsPathStepResult, None]:
    return (
        GraphicsPathStepResult(
            step_index=step_index,
            step=step,
            candidates=tuple(candidates),
            selected_path=None,
        ),
        None,
    )


def _resolve_step(
    tree: _TreeIndex,
    current: _NodeLocation,
    step: GraphicsModulePathStep,
    *,
    step_index: int,
) -> tuple[GraphicsPathStepResult, _NodeLocation | None]:
    kind = step.kind
    if kind is GraphicsModulePathStepKind.ROOT:
        return _selected_result(step, step_index, [], tree.root)
    if kind is GraphicsModulePathStepKind.PARENT:
        parent = current.parent
        if parent is None:
            return _failed_result(step, step_index, [])
        return _selected_result(step, step_index, [], parent)
    if kind is GraphicsModulePathStepKind.FIRST_CHILD:
        children = _index_children_from(tree, current)
        if not children:
            return _failed_result(step, step_index, [])
        return _selected_result(step, step_index, [], children[0])
    if kind is GraphicsModulePathStepKind.NEXT_SIBLING or kind is GraphicsModulePathStepKind.PREVIOUS_SIBLING:
        parent = current.parent
        if parent is None:
            return _failed_result(step, step_index, [])
        siblings = _index_children_from(tree, parent)
        if kind is GraphicsModulePathStepKind.NEXT_SIBLING:
            target = siblings[(current.index + 1) % len(siblings)]
        else:
            target = siblings[(current.index - 1) % len(siblings)]
        return _selected_result(step, step_index, [], target)
    if kind is GraphicsModulePathStepKind.NAMED_SIBLING:
        return _resolve_named_sibling(tree, current, step, step_index=step_index)
    return _resolve_recursive_descendant(tree, current, step, step_index=step_index)


def _resolve_named_sibling(
    tree: _TreeIndex,
    current: _NodeLocation,
    step: GraphicsModulePathStep,
    *,
    step_index: int,
) -> tuple[GraphicsPathStepResult, _NodeLocation | None]:
    key = step.folded_name
    siblings = (current,) if current.parent is None else _index_children_from(tree, current.parent)
    order = [current]
    if current.parent is not None:
        order.extend(siblings[index] for index in range(current.index - 1, -1, -1))
        order.extend(siblings[index] for index in range(current.index + 1, len(siblings)))
    candidates: list[GraphicsPathCandidate] = []
    for candidate in order:
        matched = key is not None and fold_identifier(candidate.node.name) == key
        if matched:
            candidates.append(_candidate(step_index, step, candidate, selected=True))
            return (
                GraphicsPathStepResult(
                    step_index=step_index,
                    step=step,
                    candidates=tuple(candidates),
                    selected_path=candidate.path,
                ),
                candidate,
            )
        candidates.append(_candidate(step_index, step, candidate, selected=False))
    return _failed_result(step, step_index, candidates)


def _resolve_recursive_descendant(
    tree: _TreeIndex,
    current: _NodeLocation,
    step: GraphicsModulePathStep,
    *,
    step_index: int,
) -> tuple[GraphicsPathStepResult, _NodeLocation | None]:
    key = step.folded_name
    candidates: list[GraphicsPathCandidate] = []
    stack = list(reversed(_index_children_from(tree, current)))
    while stack:
        candidate = stack.pop()
        matched = key is not None and fold_identifier(candidate.node.name) == key
        candidates.append(_candidate(step_index, step, candidate, selected=matched))
        if matched:
            return (
                GraphicsPathStepResult(
                    step_index=step_index,
                    step=step,
                    candidates=tuple(candidates),
                    selected_path=candidate.path,
                ),
                candidate,
            )
        stack.extend(reversed(_index_children_from(tree, candidate)))
    return _failed_result(step, step_index, candidates)
