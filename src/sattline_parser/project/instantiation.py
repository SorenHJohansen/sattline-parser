"""First-class module instantiation graphs and parameter bindings.

The module exposes two related views built from the resolved project index:

* :func:`build_moduletype_instantiation_graph` is the static module-type
  instantiation graph. Nodes are the loaded program roots and module-type
  definitions; edges are the module-type instance references written in their
  submodules, including unresolved and cyclic edges.
* :func:`build_instantiation_graph` is the concrete expanded graph derived from
  a :class:`StorageExpansion`. Nodes correspond to expanded program, module,
  frame, and module-type instances, and edges connect each instance path to its
  child path.

Both views are immutable pure values. The index owns construction and caching.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
)
from sattline_parser.models.walk import unit_declarations
from sattline_parser.project._cycles import cycle_members
from sattline_parser.project.introspection import (
    ResolvedDefinition,
    UnresolvedReason,
)
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.resolution import DefinitionNamespace, DefinitionResolver
from sattline_parser.project.storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageExpansion,
    StorageInstanceKind,
    StorageInstanceStatus,
    StorageUnresolvedFact,
    StorageUnresolvedReason,
)

__all__ = [
    "InstantiationNodeKind",
    "InstantiationStatus",
    "ModuleInstantiationEdge",
    "ModuleInstantiationGraph",
    "ModuleInstantiationNode",
    "ModuleInstantiationUnresolved",
    "build_instantiation_graph",
    "build_moduletype_instantiation_graph",
]


class InstantiationNodeKind(StrEnum):
    """The role of one node in a module instantiation graph."""

    PROGRAM = "program"
    MODULE_TYPE = "module-type"
    MODULE = "module"
    FRAME = "frame"
    INSTANCE = "instance"


class InstantiationStatus(StrEnum):
    """Whether one instantiation edge reached its definition."""

    RESOLVED = "resolved"
    UNRESOLVED_MISSING = "unresolved-missing"
    UNRESOLVED_PRIVATE = "unresolved-private"
    CYCLE = "cycle"


@dataclass(frozen=True, slots=True)
class ModuleInstantiationNode:
    """One program root, module-type definition, or concrete instance node."""

    key: str
    kind: InstantiationNodeKind
    name: str
    owner: str
    program: str
    definition_key: str | None
    module_path: tuple[str, ...]
    display_path: str
    span: SourceSpan | None = None
    status: InstantiationStatus = InstantiationStatus.RESOLVED
    unresolved_reason: UnresolvedReason | None = None
    moduletype_name: str | None = None
    moduletype_owner: str | None = None
    parameter_bindings: tuple[ResolvedParameterBinding, ...] = ()
    library: str | None = None
    file: str | None = None
    source: str | None = None

    @property
    def resolved(self) -> bool:
        """Whether this node reached a concrete definition."""
        return self.status is InstantiationStatus.RESOLVED

    def to_json(self) -> dict[str, object]:
        """Return a JSON-ready mapping for this node."""
        return {
            "key": self.key,
            "kind": self.kind.value,
            "name": self.name,
            "owner": self.owner,
            "program": self.program,
            "definition_key": self.definition_key,
            "module_path": list(self.module_path),
            "display_path": self.display_path,
            "span": _span_json(self.span),
            "status": self.status.value,
            "unresolved_reason": _unresolved_value(self.unresolved_reason),
            "moduletype_name": self.moduletype_name,
            "moduletype_owner": self.moduletype_owner,
            "library": self.library,
            "file": self.file,
            "source": self.source,
            "parameter_bindings": [_binding_json(binding) for binding in self.parameter_bindings],
        }


@dataclass(frozen=True, slots=True)
class ModuleInstantiationEdge:
    """One directed instantiation reference or expanded parent-child edge."""

    source_key: str
    target_key: str | None
    owner: str
    program: str
    instance_name: str
    moduletype_name: str
    module_name: str | None = None
    module_path: tuple[str, ...] = ()
    display_path: str = ""
    resolved: bool = True
    status: InstantiationStatus = InstantiationStatus.RESOLVED
    unresolved_reason: UnresolvedReason | None = None
    cycle: bool = False
    span: SourceSpan | None = None

    def to_json(self) -> dict[str, object]:
        """Return a JSON-ready mapping for this edge."""
        return {
            "source_key": self.source_key,
            "target_key": self.target_key,
            "owner": self.owner,
            "program": self.program,
            "instance_name": self.instance_name,
            "moduletype_name": self.moduletype_name,
            "module_name": self.module_name,
            "module_path": list(self.module_path),
            "display_path": self.display_path,
            "resolved": self.resolved,
            "status": self.status.value,
            "unresolved_reason": _unresolved_value(self.unresolved_reason),
            "cycle": self.cycle,
            "span": _span_json(self.span),
        }


@dataclass(frozen=True, slots=True)
class ModuleInstantiationUnresolved:
    """One unresolved or cyclic instantiation gap."""

    path: tuple[str, ...]
    name: str
    moduletype_name: str | None
    reason: UnresolvedReason | StorageUnresolvedReason
    span: SourceSpan | None = None
    owner: str | None = None
    program: str | None = None
    detail: str | None = None

    def to_json(self) -> dict[str, object]:
        """Return a JSON-ready mapping for this unresolved fact."""
        return {
            "path": list(self.path),
            "name": self.name,
            "moduletype_name": self.moduletype_name,
            "reason": self.reason.value,
            "span": _span_json(self.span),
            "owner": self.owner,
            "program": self.program,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class ModuleInstantiationGraph:
    """An immutable module instantiation graph with typed unresolved gaps."""

    nodes: tuple[ModuleInstantiationNode, ...]
    edges: tuple[ModuleInstantiationEdge, ...]
    unresolved: tuple[ModuleInstantiationUnresolved, ...] = ()
    roots: tuple[str, ...] = ()

    def __iter__(self) -> Iterator[ModuleInstantiationEdge]:
        """Iterate every edge in graph order."""
        return iter(self.edges)

    def node(self, key: str) -> ModuleInstantiationNode | None:
        """The node with stable *key*, or ``None``."""
        for node in self.nodes:
            if node.key == key:
                return node
        return None

    def edges_from(self, key: str) -> tuple[ModuleInstantiationEdge, ...]:
        """Every outgoing edge whose source is *key*."""
        return tuple(edge for edge in self.edges if edge.source_key == key)

    def edges_to(self, key: str) -> tuple[ModuleInstantiationEdge, ...]:
        """Every incoming edge whose resolved target is *key*."""
        return tuple(edge for edge in self.edges if edge.target_key == key)

    def children(self, key: str) -> tuple[ModuleInstantiationNode, ...]:
        """Resolved target nodes of outgoing edges from *key*, in edge order."""
        by_key = {node.key: node for node in self.nodes}
        children: list[ModuleInstantiationNode] = []
        seen: set[str] = set()
        for edge in self.edges_from(key):
            if edge.target_key is None or edge.target_key in seen:
                continue
            child = by_key.get(edge.target_key)
            if child is None:
                continue
            seen.add(edge.target_key)
            children.append(child)
        return tuple(children)

    def unresolved_edges(self) -> tuple[ModuleInstantiationEdge, ...]:
        """Edges that are unresolved or participate in a module-type cycle."""
        return tuple(
            edge
            for edge in self.edges
            if not edge.resolved or edge.cycle or edge.status is not InstantiationStatus.RESOLVED
        )

    def to_json(self) -> dict[str, object]:
        """Return a JSON-ready mapping for the whole graph."""
        return {
            "roots": list(self.roots),
            "nodes": [node.to_json() for node in self.nodes],
            "edges": [edge.to_json() for edge in self.edges],
            "unresolved": [fact.to_json() for fact in self.unresolved],
        }


def _span_json(span: SourceSpan | None) -> dict[str, int] | None:
    if span is None:
        return None
    return {
        "start": span.start,
        "end": span.end,
        "line": span.line,
        "column": span.column,
    }


def _unresolved_value(reason: UnresolvedReason | StorageUnresolvedReason | None) -> str | None:
    return None if reason is None else reason.value


def _binding_json(binding: ResolvedParameterBinding) -> dict[str, object]:
    return {
        "instance_path": list(binding.instance_path),
        "formal_name": binding.formal_name,
        "formal_datatype": binding.formal_datatype,
        "position": binding.position,
        "source_kind": binding.source_kind.value,
        "source_text": binding.source_text,
        "source_datatype": binding.source_datatype,
        "literal_value": (
            binding.literal_value
            if isinstance(binding.literal_value, (bool, int, float, str)) or binding.literal_value is None
            else str(binding.literal_value)
        ),
        "status": binding.status.value,
        "reason": binding.reason.value,
        "alias_depth": binding.alias_depth,
        "resolved": binding.resolved,
        "unresolved_reason": None if binding.unresolved_reason is None else binding.unresolved_reason.value,
    }


def _status_from_storage(
    status: StorageInstanceStatus,
    reason: StorageUnresolvedReason | None,
) -> tuple[InstantiationStatus, UnresolvedReason | None]:
    if status is StorageInstanceStatus.RESOLVED:
        return InstantiationStatus.RESOLVED, None
    if status is StorageInstanceStatus.PRIVATE_MODULE_TYPE:
        return InstantiationStatus.UNRESOLVED_PRIVATE, UnresolvedReason.PRIVATE_DEFINITION
    if status is StorageInstanceStatus.MODULE_TYPE_CYCLE:
        return InstantiationStatus.CYCLE, UnresolvedReason.MODULE_TYPE_CYCLE
    del reason
    return InstantiationStatus.UNRESOLVED_MISSING, UnresolvedReason.NO_SELECTED_OWNER


def _kind_from_storage(kind: StorageInstanceKind) -> InstantiationNodeKind:
    if kind is StorageInstanceKind.PROGRAM:
        return InstantiationNodeKind.PROGRAM
    if kind is StorageInstanceKind.MODULE:
        return InstantiationNodeKind.MODULE
    if kind is StorageInstanceKind.FRAME:
        return InstantiationNodeKind.FRAME
    return InstantiationNodeKind.INSTANCE


def build_instantiation_graph(
    expansion: StorageExpansion,
    *,
    program_definition_keys: Mapping[str, str] | None = None,
) -> ModuleInstantiationGraph:
    """Build the concrete graph from one storage expansion."""
    program_keys = program_definition_keys or {}
    instances = expansion.inventory.instances
    key_by_instance: dict[tuple[str, tuple[str, ...]], str] = {}
    used_keys: set[str] = set()
    for instance in instances:
        base = instance.display_path
        key = base if base not in used_keys else f"{instance.unit}:{base}"
        used_keys.add(key)
        key_by_instance[(instance.unit, instance.path)] = key

    nodes: list[ModuleInstantiationNode] = []
    for instance in instances:
        status, unresolved = _status_from_storage(instance.status, instance.unresolved_reason)
        if instance.kind is StorageInstanceKind.PROGRAM:
            definition_key = program_keys.get(instance.unit)
        elif instance.kind is StorageInstanceKind.MODULE_TYPE:
            definition_key = instance.moduletype_key
        else:
            definition_key = None
        nodes.append(
            ModuleInstantiationNode(
                key=key_by_instance[(instance.unit, instance.path)],
                kind=_kind_from_storage(instance.kind),
                name=instance.name,
                owner=instance.unit,
                program=instance.program,
                definition_key=definition_key,
                module_path=instance.path,
                display_path=instance.display_path,
                span=instance.span,
                status=status,
                unresolved_reason=unresolved,
                moduletype_name=instance.moduletype_name,
                moduletype_owner=instance.moduletype_owner,
                parameter_bindings=instance.parameter_bindings,
                library=instance.library,
                file=instance.file,
                source=instance.source,
            )
        )

    edges: list[ModuleInstantiationEdge] = []
    for instance in instances:
        if instance.parent_path is None:
            continue
        source_key = key_by_instance.get((instance.unit, instance.parent_path), ".".join(instance.parent_path))
        target_key = key_by_instance[(instance.unit, instance.path)]
        status, unresolved = _status_from_storage(instance.status, instance.unresolved_reason)
        edges.append(
            ModuleInstantiationEdge(
                source_key=source_key,
                target_key=target_key,
                owner=instance.unit,
                program=instance.program,
                instance_name=instance.name,
                moduletype_name=instance.moduletype_name or "",
                module_name=instance.name,
                module_path=instance.path,
                display_path=instance.display_path,
                resolved=instance.resolved,
                status=status,
                unresolved_reason=unresolved,
                cycle=status is InstantiationStatus.CYCLE,
                span=instance.span,
            )
        )

    instances_by_path = {(instance.unit, instance.path): instance for instance in instances}
    unresolved_facts: list[ModuleInstantiationUnresolved] = []
    for fact in expansion.inventory.unresolved:
        instance = instances_by_path.get((fact.unit, fact.path))
        unresolved_facts.append(_storage_unresolved_fact(fact, instance))

    nodes.sort(key=lambda node: (node.owner, node.module_path, node.key))
    edges.sort(
        key=lambda edge: (edge.owner, edge.source_key, edge.module_path, edge.moduletype_name, edge.instance_name)
    )
    unresolved_facts.sort(
        key=lambda fact: (
            fact.owner or "",
            fact.path,
            fact.moduletype_name or "",
            fact.reason.value,
            fact.detail or "",
        )
    )
    roots = tuple(
        sorted(
            key_by_instance[(instance.unit, instance.path)] for instance in instances if instance.parent_path is None
        )
    )
    return ModuleInstantiationGraph(
        nodes=tuple(nodes),
        edges=tuple(edges),
        unresolved=tuple(unresolved_facts),
        roots=roots,
    )


def _storage_unresolved_fact(
    fact: StorageUnresolvedFact,
    instance: ExpandedModuleInstance | None,
) -> ModuleInstantiationUnresolved:
    return ModuleInstantiationUnresolved(
        path=fact.path,
        name=fact.path[-1] if fact.path else (instance.name if instance is not None else ""),
        moduletype_name=instance.moduletype_name if instance is not None else None,
        reason=fact.reason,
        span=fact.span,
        owner=fact.unit,
        program=fact.program,
        detail=fact.detail,
    )


@dataclass(frozen=True, slots=True)
class _StaticUnit:
    mapping_key: str
    unit_key: str
    program: SattLineProgram


def build_moduletype_instantiation_graph(
    units: Sequence[tuple[str, str, SattLineProgram]],
    *,
    resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_node: Mapping[int, str],
    definition_lookup: Callable[[str], ResolvedDefinition | None],
    unit_key: str | None = None,
) -> ModuleInstantiationGraph:
    """Build the static module-type instantiation graph over loaded units.

    Each item in ``units`` is ``(mapping_key, unit_key, program)``. Program
    roots and module-type definitions become nodes; every module-type instance
    written in their submodules becomes an edge, resolved through the shared
    resolver in the containing unit's direct visibility. When ``unit_key`` is
    given the graph holds that unit's root plus only the module-type
    definitions reachable from its resolved instances, together with their own
    outgoing edges.
    """
    ordered = tuple(
        sorted(
            (_StaticUnit(mapping, unit, program) for mapping, unit, program in units),
            key=lambda item: (item.unit_key, item.mapping_key),
        )
    )
    nodes, edges, program_keys, moduletype_keys = _static_graph_parts(
        ordered,
        resolver=resolver,
        definition_key_for_node=definition_key_for_node,
        definition_lookup=definition_lookup,
    )
    if unit_key is not None:
        nodes, edges = _scope_static_graph(nodes, edges, program_keys.get(unit_key), moduletype_keys)
    selected_moduletypes = set(nodes) & moduletype_keys
    cyclic = _cyclic_static_nodes(edges, selected_moduletypes)
    marked_edges = [_mark_cycle_edge(edge, cyclic) for edge in edges]
    unresolved = _static_unresolved(marked_edges)
    return ModuleInstantiationGraph(
        nodes=tuple(sorted(nodes.values(), key=lambda node: (node.owner, node.module_path, node.key))),
        edges=tuple(
            sorted(
                marked_edges,
                key=lambda edge: (
                    edge.owner,
                    edge.source_key,
                    edge.module_path,
                    edge.moduletype_name,
                    edge.instance_name,
                ),
            )
        ),
        unresolved=tuple(
            sorted(
                unresolved,
                key=lambda fact: (
                    fact.owner or "",
                    fact.path,
                    fact.moduletype_name or "",
                    fact.reason.value,
                ),
            )
        ),
        roots=tuple(sorted(node.key for node in nodes.values() if node.kind is InstantiationNodeKind.PROGRAM)),
    )


def _static_graph_parts(
    ordered: Sequence[_StaticUnit],
    *,
    resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_node: Mapping[int, str],
    definition_lookup: Callable[[str], ResolvedDefinition | None],
) -> tuple[
    dict[str, ModuleInstantiationNode],
    list[ModuleInstantiationEdge],
    dict[str, str],
    set[str],
]:
    nodes: dict[str, ModuleInstantiationNode] = {}
    edges: list[ModuleInstantiationEdge] = []
    program_keys: dict[str, str] = {}
    moduletype_keys: set[str] = set()
    for unit in ordered:
        unit_nodes, unit_edges, program_key = _static_unit_parts(
            unit,
            resolver=resolver,
            definition_key_for_node=definition_key_for_node,
            definition_lookup=definition_lookup,
            moduletype_keys=moduletype_keys,
        )
        nodes.update(unit_nodes)
        edges.extend(unit_edges)
        program_keys[unit.unit_key] = program_key
    return nodes, edges, program_keys, moduletype_keys


def _static_unit_parts(
    unit: _StaticUnit,
    *,
    resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_node: Mapping[int, str],
    definition_lookup: Callable[[str], ResolvedDefinition | None],
    moduletype_keys: set[str],
) -> tuple[dict[str, ModuleInstantiationNode], list[ModuleInstantiationEdge], str]:
    program = unit.program
    program_key = definition_key_for_node.get(id(program.code), f"program:{unit.unit_key}")
    program_definition = definition_lookup(program_key)
    program_path = program_definition.module_path if program_definition is not None else (program.name,)
    nodes: dict[str, ModuleInstantiationNode] = {
        program_key: ModuleInstantiationNode(
            key=program_key,
            kind=InstantiationNodeKind.PROGRAM,
            name=program.name,
            owner=unit.unit_key,
            program=program.name,
            definition_key=program_definition.key if program_definition is not None else None,
            module_path=program_path,
            display_path=program_definition.display_path if program_definition is not None else program.name,
            span=program.code.header.declaration_span,
        )
    }
    _records, moduletypes = unit_declarations(program.code)
    container_specs: list[tuple[str, tuple[str, ...], BasePicture | ModuleTypeDef]] = [
        (program_key, program_path, program.code)
    ]
    for moduletype in moduletypes:
        key = definition_key_for_node.get(id(moduletype))
        if key is None:
            continue
        definition = definition_lookup(key)
        path = definition.module_path if definition is not None else (program.name, f"TypeDef:{moduletype.name}")
        display_path = definition.display_path if definition is not None else ".".join(path)
        nodes[key] = ModuleInstantiationNode(
            key=key,
            kind=InstantiationNodeKind.MODULE_TYPE,
            name=moduletype.name,
            owner=unit.unit_key,
            program=program.name,
            definition_key=key,
            module_path=path,
            display_path=display_path,
            span=definition.span if definition is not None else moduletype.declaration_span,
        )
        moduletype_keys.add(key)
        container_specs.append((key, path, moduletype))
    edges: list[ModuleInstantiationEdge] = []
    for source_key, base_path, container in container_specs:
        _collect_static_edges(
            unit=unit,
            source_key=source_key,
            base_path=base_path,
            submodules=container.submodules,
            resolver=resolver,
            definition_key_for_node=definition_key_for_node,
            edges=edges,
        )
    return nodes, edges, program_key


def _scope_static_graph(
    nodes: dict[str, ModuleInstantiationNode],
    edges: list[ModuleInstantiationEdge],
    root_key: str | None,
    moduletype_keys: set[str],
) -> tuple[dict[str, ModuleInstantiationNode], list[ModuleInstantiationEdge]]:
    del moduletype_keys
    if root_key is None:
        return {}, []
    selected: set[str] = {root_key}
    pending = [root_key]
    while pending:
        current = pending.pop()
        for edge in edges:
            if edge.source_key != current or edge.target_key is None or not edge.resolved:
                continue
            if edge.target_key in selected:
                continue
            selected.add(edge.target_key)
            pending.append(edge.target_key)
    scoped_nodes = {key: node for key, node in nodes.items() if key in selected}
    scoped_edges = [edge for edge in edges if edge.source_key in selected]
    return scoped_nodes, scoped_edges


def _cyclic_static_nodes(
    edges: Sequence[ModuleInstantiationEdge],
    moduletype_keys: set[str],
) -> set[str]:
    relevant = [
        (edge.source_key, edge.target_key)
        for edge in edges
        if edge.source_key in moduletype_keys
        and edge.target_key is not None
        and edge.target_key in moduletype_keys
        and edge.resolved
    ]
    return set(cycle_members(relevant))


def _mark_cycle_edge(edge: ModuleInstantiationEdge, cyclic: set[str]) -> ModuleInstantiationEdge:
    if (
        edge.source_key in cyclic
        and edge.target_key is not None
        and edge.target_key in cyclic
        and edge.status is InstantiationStatus.RESOLVED
    ):
        return replace(
            edge,
            status=InstantiationStatus.CYCLE,
            unresolved_reason=UnresolvedReason.MODULE_TYPE_CYCLE,
            cycle=True,
        )
    return edge


def _collect_static_edges(
    *,
    unit: _StaticUnit,
    source_key: str,
    base_path: tuple[str, ...],
    submodules: Sequence[SingleModule | FrameModule | ModuleTypeInstance],
    resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_node: Mapping[int, str],
    edges: list[ModuleInstantiationEdge],
) -> None:
    for child in submodules:
        path = (*base_path, child.header.name)
        if isinstance(child, ModuleTypeInstance):
            selection = resolver.select(
                unit.mapping_key,
                child.moduletype_name,
                namespace=DefinitionNamespace.MODULETYPE,
            )
            target_key: str | None = None
            resolved = False
            status = InstantiationStatus.UNRESOLVED_MISSING
            reason = UnresolvedReason.NO_SELECTED_OWNER
            if selection.found and selection.definition is not None:
                selected_key = definition_key_for_node.get(id(selection.definition))
                if selected_key is not None:
                    target_key = selected_key
                    resolved = True
                    status = InstantiationStatus.RESOLVED
                    reason = None
            elif selection.is_private:
                status = InstantiationStatus.UNRESOLVED_PRIVATE
                reason = UnresolvedReason.PRIVATE_DEFINITION
            edges.append(
                ModuleInstantiationEdge(
                    source_key=source_key,
                    target_key=target_key,
                    owner=unit.unit_key,
                    program=unit.program.name,
                    instance_name=child.header.name,
                    moduletype_name=child.moduletype_name,
                    module_name=child.header.name,
                    module_path=path,
                    display_path=".".join(path),
                    resolved=resolved,
                    status=status,
                    unresolved_reason=reason,
                    cycle=False,
                    span=child.header.declaration_span,
                )
            )
        else:
            _collect_static_edges(
                unit=unit,
                source_key=source_key,
                base_path=path,
                submodules=child.submodules,
                resolver=resolver,
                definition_key_for_node=definition_key_for_node,
                edges=edges,
            )


def _static_unresolved(edges: Sequence[ModuleInstantiationEdge]) -> list[ModuleInstantiationUnresolved]:
    facts: list[ModuleInstantiationUnresolved] = []
    for edge in edges:
        if edge.status is InstantiationStatus.RESOLVED:
            continue
        reason: UnresolvedReason = edge.unresolved_reason or UnresolvedReason.NO_SELECTED_OWNER
        facts.append(
            ModuleInstantiationUnresolved(
                path=edge.module_path,
                name=edge.instance_name,
                moduletype_name=edge.moduletype_name,
                reason=reason,
                span=edge.span,
                owner=edge.owner,
                program=edge.program,
            )
        )
    return facts
