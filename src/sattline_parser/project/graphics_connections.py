"""Authoritative graphical connection facts.

A source graphics module can place a ``ConnectionNode`` on a text object (or
as a standalone node marker) and draw a ``PolygonObject ... Connection`` wire
between two nodes.  Public format evidence and the source parser establish that
shape: the node carries a coordinate anchor and a text label naming a variable
or parameter of the module that contains it, and the wire is a polygon whose
endpoints are inside or close to two node anchors.

The graphics companion (``.g`` / ``.y``) has no established wire record
layout.  This module therefore never guesses one and never promotes an
inspection-only scanner candidate, display text, raw tail, or post-position-loss
record into a connection fact; the companion shape stays explicitly unproven.

Each authoritative connection is resolved through the project's existing
module tree, expanded module instances, definitions, and parameter bindings.
It is not a second environment or scope resolver.  Outcomes use the shared
policy-free :class:`~sattline_parser.outcomes.ResolutionOutcome` model.  A
connection supplied only by graphics is kept distinct from a missing textual
parameter mapping: an endpoint records ``binding_supply="graphical-only"`` and
``textual_mapping_present=False`` when the wire supplies the parameter link.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, TypeGuard

from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    GraphObject,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
)
from sattline_parser.models.clauses import CoordBox, CoordPair
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import (
    OutcomeCandidate,
    OutcomeKind,
    OutcomeReason,
    ResolutionOutcome,
)

from .index import ModuleNode, ModuleTree, ProjectIndex
from .introspection import ResolvedDefinition, SymbolKind
from .models import SattLineProgram
from .outcome_adapters import adapt_resolved_parameter_binding
from .ownership import program_ownership, program_source_key
from .project import SattLineProject
from .storage import ExpandedModuleInstance, ResolvedParameterBinding, StorageBudget, StorageInstanceKind

__all__ = [
    "COMPANION_CONNECTION_RECORD_SHAPE",
    "GRAPHICS_COMPANION_WIRE_RECORD_SHAPE_PROVEN",
    "GRAPHICS_CONNECTION_ENDPOINT_TOLERANCE",
    "SOURCE_CONNECTION_WIRE_SHAPE",
    "GraphicsConnectionEndpoint",
    "GraphicsConnectionEndpointRole",
    "GraphicsConnectionFact",
    "GraphicsConnectionRecordShape",
    "GraphicsConnectionShapeEvidence",
    "GraphicsConnectionShapeStatus",
    "GraphicsConnectionSupply",
    "GraphicsConnectionTargetKind",
    "build_graphics_connections",
    "query_graphics_connections",
]

#: Two endpoint coordinates are matched to a node anchor when their distance is
#: within this small tolerance.  Larger "close enough" radii are a rendering or
#: correlation policy and stay in consumers.
GRAPHICS_CONNECTION_ENDPOINT_TOLERANCE: Final[float] = 1e-4
_MAX_NODE_DEPTH: Final[int] = 64


class GraphicsConnectionEndpointRole(StrEnum):
    """Which end of a connection polygon an endpoint describes."""

    START = "start"
    END = "end"


class GraphicsConnectionTargetKind(StrEnum):
    """The declaration a connection node names in its module."""

    PARAMETER = "parameter"
    VARIABLE = "variable"


class GraphicsConnectionSupply(StrEnum):
    """How a parameter endpoint's binding is supplied.

    ``GRAPHICAL_ONLY`` means the wire supplies the connection and the instance
    has no textual mapping for that formal.  ``GRAPHICAL_AND_TEXTUAL`` means a
    textual mapping is also present; the two are reported side by side without a
    policy verdict.
    """

    GRAPHICAL_ONLY = "graphical-only"
    GRAPHICAL_AND_TEXTUAL = "graphical-and-textual"


class GraphicsConnectionShapeStatus(StrEnum):
    """Whether a parsed wire or companion shape is authoritative."""

    PROVEN = "proven"
    UNPROVEN = "unproven"


class GraphicsConnectionRecordShape(StrEnum):
    """Evidence state of a graphics companion connection record shape."""

    UNPROVEN = "unproven"


@dataclass(frozen=True, slots=True)
class GraphicsConnectionShapeEvidence:
    """One format-shape statement with its evidence status."""

    source: str
    status: GraphicsConnectionShapeStatus
    detail: str


#: The source-graphics wire shape is established by the manual and parser.
SOURCE_CONNECTION_WIRE_SHAPE: Final[GraphicsConnectionShapeEvidence] = GraphicsConnectionShapeEvidence(
    source="source-graphics",
    status=GraphicsConnectionShapeStatus.PROVEN,
    detail=(
        "a ConnectionNode coordinate anchor on a text object or standalone node, "
        "connected by a PolygonObject whose polygon type includes Connection"
    ),
)

#: No graphics companion wire record layout is established.  Do not guess one.
COMPANION_CONNECTION_RECORD_SHAPE: Final[GraphicsConnectionShapeEvidence] = GraphicsConnectionShapeEvidence(
    source="companion-record",
    status=GraphicsConnectionShapeStatus.UNPROVEN,
    detail="no graphics companion wire record layout is established",
)
GRAPHICS_COMPANION_WIRE_RECORD_SHAPE_PROVEN: Final[bool] = False


@dataclass(frozen=True, slots=True)
class GraphicsConnectionEndpoint:
    """One resolved, unresolved, ambiguous, or unproven wire endpoint."""

    role: GraphicsConnectionEndpointRole
    point: tuple[float, float] | None
    node_name: str | None
    node_span: SourceSpan | None
    module_path: tuple[str, ...] | None
    instance_path: tuple[str, ...] | None
    target_kind: GraphicsConnectionTargetKind | None
    target_name: str | None
    definition_key: str | None
    datatype: str | None
    textual_mapping_present: bool
    binding_supply: GraphicsConnectionSupply | None
    textual_binding_outcome: ResolutionOutcome | None
    outcome: ResolutionOutcome


@dataclass(frozen=True, slots=True)
class GraphicsConnectionFact:
    """One authoritative graphical connection wire and its resolved endpoints."""

    owner: str
    program: str
    library: str | None
    source: str
    file: str | None
    companion_source: str | None
    companion_file: str | None
    span: SourceSpan | None
    module_path: tuple[str, ...]
    instance_path: tuple[str, ...] | None
    polygon_type: tuple[str, ...]
    points: tuple[tuple[float, float], ...]
    shape_status: GraphicsConnectionShapeStatus
    shape_outcome: ResolutionOutcome
    companion_record_shape: GraphicsConnectionRecordShape
    endpoints: tuple[GraphicsConnectionEndpoint, ...]
    outcome: ResolutionOutcome

    @property
    def display_path(self) -> str:
        """The concrete instance path, else the module definition path."""
        path = self.instance_path if self.instance_path is not None else self.module_path
        return ".".join(path)


@dataclass(frozen=True, slots=True)
class _UnitInfo:
    owner: str
    program: str
    library: str | None
    file: str | None
    source: str
    companion_source: str | None
    companion_file: str | None
    tree: ModuleTree
    tree_nodes: Mapping[tuple[str, ...], ModuleNode]
    program_code: BasePicture
    root_concrete_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Affine:
    origin_x: float
    origin_y: float
    scale_x: float
    scale_y: float
    proven: bool

    def apply(self, point: tuple[float, float]) -> tuple[float, float]:
        return (self.origin_x + point[0] * self.scale_x, self.origin_y + point[1] * self.scale_y)

    @classmethod
    def identity(cls) -> _Affine:
        return cls(0.0, 0.0, 1.0, 1.0, True)


@dataclass(frozen=True, slots=True)
class _NodeRecord:
    point: tuple[float, float] | None
    geometry_proven: bool
    labels: tuple[str, ...]
    span: SourceSpan | None
    declaration_owner: str
    declaration_module_path: tuple[str, ...]
    instance_path: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class _Sphere:
    """Collected nodes for one wire owning scope and concrete instance."""

    nodes: tuple[_NodeRecord, ...] = ()
    has_unproven_geometry: bool = False


def _folded_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold_identifier(segment) for segment in path)


def _is_coord_pair(value: CoordPair | CoordBox) -> TypeGuard[CoordPair]:
    return not isinstance(value[0], tuple)


def _coord_pair(value: CoordPair | CoordBox | None) -> tuple[float, float] | None:
    if value is None:
        return None
    if not _is_coord_pair(value):
        return None
    return (float(value[0]), float(value[1]))


def _single_label(labels: tuple[str, ...]) -> str:
    return labels[0]


def _first_definition(definitions: tuple[ResolvedDefinition, ...]) -> ResolvedDefinition:
    return definitions[0]


def _distance(left: tuple[float, float], right: tuple[float, float]) -> float:
    dx = left[0] - right[0]
    dy = left[1] - right[1]
    return (dx * dx + dy * dy) ** 0.5


def _shape_outcome(
    *,
    proven: bool,
    detail: str | None,
    owner: str,
    program: str,
    library: str | None,
    path: tuple[str, ...],
    span: SourceSpan | None,
) -> ResolutionOutcome:
    if proven:
        return ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            owner=owner,
            unit=program,
            library=library,
            path=path,
            span=span,
            scope="graphics-connection-shape",
        )
    return ResolutionOutcome(
        kind=OutcomeKind.UNPROVEN,
        reason=OutcomeReason.UNPROVEN_SHAPE,
        owner=owner,
        unit=program,
        library=library,
        path=path,
        span=span,
        scope="graphics-connection-shape",
        detail=detail,
    )


def _child_affine(parent: _Affine, header: object) -> _Affine:
    if not parent.proven:
        return _Affine(0.0, 0.0, 0.0, 0.0, False)
    if not isinstance(header, (SingleModule, FrameModule, ModuleTypeInstance)):
        return _Affine(0.0, 0.0, 0.0, 0.0, False)
    module_header = header.header
    invoke = module_header.invoke_coord
    if invoke is None or module_header.invoke_coord_tails:
        return _Affine(0.0, 0.0, 0.0, 0.0, False)
    x, y, _z, width, height = invoke
    return _Affine(
        origin_x=parent.origin_x + x * parent.scale_x,
        origin_y=parent.origin_y + y * parent.scale_y,
        scale_x=parent.scale_x * width,
        scale_y=parent.scale_y * height,
        proven=True,
    )


def _graphics_companion_identity(program: SattLineProgram) -> tuple[str | None, str | None]:
    source_path = program.source_path
    if source_path is None:
        return (None, None)
    extension = program.format.graphics_ext
    if extension is None:
        suffix = source_path.suffix.lower()
        if suffix == ".s":
            extension = ".g"
        elif suffix == ".x":
            extension = ".y"
        else:
            return (None, None)
    graphics_path = source_path.with_suffix(extension)
    _file, library, _source = program_ownership(program)
    file = graphics_path.name
    return (program_source_key(file, library), file)


def _unit_infos(
    index: ProjectIndex,
    programs_by_unit: Mapping[str, SattLineProgram],
    instances: Sequence[ExpandedModuleInstance],
) -> dict[str, _UnitInfo]:
    trees = index.module_trees()
    root_paths: dict[str, tuple[str, ...]] = {}
    for instance in instances:
        if instance.kind is StorageInstanceKind.PROGRAM and instance.unit not in root_paths:
            root_paths[instance.unit] = instance.path
    infos: dict[str, _UnitInfo] = {}
    for unit_key, program in programs_by_unit.items():
        tree = trees[unit_key]
        file, library, source = program_ownership(program)
        companion_source, companion_file = _graphics_companion_identity(program)
        tree_nodes = {node.path: node for node in tree.nodes}
        infos[unit_key] = _UnitInfo(
            owner=unit_key,
            program=program.name,
            library=library,
            file=file,
            source=source,
            companion_source=companion_source,
            companion_file=companion_file,
            tree=tree,
            tree_nodes=tree_nodes,
            program_code=program.code,
            root_concrete_path=root_paths.get(unit_key, tree.root.path),
        )
    return infos


def _definition_index(index: ProjectIndex) -> dict[tuple[str, tuple[str, ...], str], tuple[ResolvedDefinition, ...]]:
    collected: dict[tuple[str, tuple[str, ...], str], list[ResolvedDefinition]] = {}
    for definition in index.definitions_for():
        if definition.kind not in {SymbolKind.PARAMETER, SymbolKind.VARIABLE}:
            continue
        key = (definition.owner, _folded_path(definition.module_path), fold_identifier(definition.name))
        collected.setdefault(key, []).append(definition)
    return {key: tuple(items) for key, items in collected.items()}


def _find_moduletype_ast(info: _UnitInfo, name: str) -> ModuleTypeDef | None:
    wanted = fold_identifier(name)
    for moduletype in info.program_code.moduletype_defs or ():
        if fold_identifier(moduletype.name) == wanted:
            return moduletype
    return None


class _ConnectionBuilder:
    def __init__(self, index: ProjectIndex, *, unit: str | None, budget: StorageBudget | None) -> None:
        self.index = index
        all_programs = index.programs_by_unit()
        self.programs = {key: program for key, program in all_programs.items() if unit is None or key == unit}
        expansion = index.storage_expansion(unit, budget=budget)
        self.instances = expansion.inventory.instances
        self.by_path: dict[tuple[str, ...], ExpandedModuleInstance] = {}
        self.by_parent: dict[tuple[str, ...], list[ExpandedModuleInstance]] = {}
        for instance in self.instances:
            self.by_path.setdefault(instance.path, instance)
            if instance.parent_path is not None:
                self.by_parent.setdefault(instance.parent_path, []).append(instance)
        self.infos = _unit_infos(index, all_programs, self.instances)
        self.definitions = _definition_index(index)

    def build(self) -> tuple[GraphicsConnectionFact, ...]:
        facts: list[GraphicsConnectionFact] = []
        for unit_key in sorted(self.programs):
            info = self.infos[unit_key]
            self._visit_scope(
                info.program_code,
                info,
                info.tree.root.path,
                (info.root_concrete_path,),
                facts,
            )
            for moduletype in info.program_code.moduletype_defs or ():
                template_path = (*info.tree.root.path, f"TypeDef:{moduletype.name}")
                definition_key = info.tree_nodes[template_path].definition_key
                concrete_paths = tuple(
                    instance.path for instance in self.instances if instance.moduletype_key == definition_key
                )
                if not concrete_paths:
                    concrete_paths = tuple(
                        instance.path
                        for instance in self.instances
                        if instance.unit == unit_key
                        and instance.moduletype_name is not None
                        and fold_identifier(instance.moduletype_name) == fold_identifier(moduletype.name)
                    )
                paths: tuple[tuple[str, ...] | None, ...] = concrete_paths if concrete_paths else (None,)
                self._visit_scope(moduletype, info, template_path, paths, facts)
        facts.sort(
            key=lambda fact: (
                fact.owner,
                -1 if fact.span is None else fact.span.start,
                fact.instance_path or (),
                fact.module_path,
                fact.points,
            )
        )
        return tuple(facts)

    def _visit_scope(
        self,
        scope: BasePicture | ModuleTypeDef | SingleModule | FrameModule,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_paths: Sequence[tuple[str, ...] | None],
        facts: list[GraphicsConnectionFact],
    ) -> None:
        moduledef = scope.moduledef
        if moduledef is None:
            return
        wires = [obj for obj in (moduledef.graph_objects or ()) if _is_connection_wire(obj)]
        for concrete_path in concrete_paths:
            sphere = self._collect_nodes(
                scope,
                info,
                template_path,
                concrete_path,
                _Affine.identity(),
                depth=0,
                active_moduletypes=frozenset(),
            )
            for obj in wires:
                facts.append(self._wire_fact(obj, info, template_path, concrete_path, sphere))
            self._visit_children(
                scope,
                info,
                template_path,
                concrete_path,
                facts,
            )

    def _visit_children(
        self,
        scope: BasePicture | ModuleTypeDef | SingleModule | FrameModule,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        facts: list[GraphicsConnectionFact],
    ) -> None:
        direct = self.by_parent.get(concrete_path, ()) if concrete_path is not None else ()
        for position, child in enumerate(scope.submodules or ()):
            if not isinstance(child, (SingleModule, FrameModule)):
                continue
            child_path = (*template_path, child.header.name)
            child_concrete = direct[position].path if position < len(direct) else None
            self._visit_scope(child, info, child_path, (child_concrete,), facts)

    def _collect_nodes(
        self,
        scope: BasePicture | ModuleTypeDef | SingleModule | FrameModule,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        affine: _Affine,
        *,
        depth: int,
        active_moduletypes: frozenset[int],
    ) -> _Sphere:
        nodes: list[_NodeRecord] = []
        unproven = False
        moduledef = scope.moduledef
        if moduledef is not None:
            for obj in moduledef.graph_objects or ():
                record, geometry_unproven = self._node_record(
                    obj,
                    info,
                    template_path,
                    concrete_path,
                    affine,
                )
                if record is not None:
                    nodes.append(record)
                if geometry_unproven:
                    unproven = True
        if depth >= _MAX_NODE_DEPTH:
            return _Sphere(nodes=tuple(nodes), has_unproven_geometry=True)
        direct = self.by_parent.get(concrete_path, ()) if concrete_path is not None else ()
        for position, child in enumerate(scope.submodules or ()):
            child_concrete = direct[position].path if position < len(direct) else None
            child_affine = _child_affine(affine, child)
            if isinstance(child, (SingleModule, FrameModule)):
                child_sphere = self._collect_nodes(
                    child,
                    info,
                    (*template_path, child.header.name),
                    child_concrete,
                    child_affine,
                    depth=depth + 1,
                    active_moduletypes=active_moduletypes,
                )
                nodes.extend(child_sphere.nodes)
                unproven = unproven or child_sphere.has_unproven_geometry
            else:
                child_sphere = self._collect_nodes_for_instance(
                    child,
                    scope,
                    info,
                    template_path,
                    child_concrete,
                    child_affine,
                    depth=depth + 1,
                    active_moduletypes=active_moduletypes,
                )
                nodes.extend(child_sphere.nodes)
                unproven = unproven or child_sphere.has_unproven_geometry
        return _Sphere(nodes=tuple(nodes), has_unproven_geometry=unproven)

    def _collect_nodes_for_instance(
        self,
        child: ModuleTypeInstance,
        parent_scope: BasePicture | ModuleTypeDef | SingleModule | FrameModule,
        parent_info: _UnitInfo,
        parent_template_path: tuple[str, ...],
        child_concrete: tuple[str, ...] | None,
        affine: _Affine,
        *,
        depth: int,
        active_moduletypes: frozenset[int],
    ) -> _Sphere:
        _scope = parent_scope
        instance_path = (*parent_template_path, child.header.name)
        node = parent_info.tree_nodes.get(instance_path)
        if node is None or node.target_key is None:
            return _Sphere(has_unproven_geometry=True)
        definition = self.index.definition(node.target_key)
        if definition is None:
            return _Sphere(has_unproven_geometry=True)
        target_info = self.infos.get(definition.owner)
        if target_info is None:
            return _Sphere(has_unproven_geometry=True)
        moduletype = _find_moduletype_ast(target_info, definition.name)
        if moduletype is None or id(moduletype) in active_moduletypes:
            return _Sphere(has_unproven_geometry=True)
        if not affine.proven:
            return _Sphere(has_unproven_geometry=True)
        return self._collect_nodes(
            moduletype,
            target_info,
            definition.module_path,
            child_concrete,
            affine,
            depth=depth,
            active_moduletypes=active_moduletypes | {id(moduletype)},
        )

    def _node_record(
        self,
        obj: GraphObject,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        affine: _Affine,
    ) -> tuple[_NodeRecord | None, bool]:
        anchor: GraphObject | None = None
        if obj.type == "ConnectionNode":
            anchor = obj
        else:
            anchor_property = obj.properties.get("connection_node")
            if isinstance(anchor_property, GraphObject):
                anchor = anchor_property
        if anchor is None:
            return (None, False)
        labels: tuple[str, ...] = ()
        text_vars = obj.properties.get("text_vars")
        if text_vars is not None:
            labels = tuple(reference.name for reference in text_vars if reference.name)
        anchor_coords = _coord_pair(anchor.properties.get("coords"))
        if anchor_coords is None:
            return (
                _NodeRecord(
                    point=None,
                    geometry_proven=False,
                    labels=labels,
                    span=obj.span,
                    declaration_owner=info.owner,
                    declaration_module_path=template_path,
                    instance_path=concrete_path,
                ),
                True,
            )
        if not affine.proven:
            return (
                _NodeRecord(
                    point=None,
                    geometry_proven=False,
                    labels=labels,
                    span=obj.span,
                    declaration_owner=info.owner,
                    declaration_module_path=template_path,
                    instance_path=concrete_path,
                ),
                True,
            )
        return (
            _NodeRecord(
                point=affine.apply(anchor_coords),
                geometry_proven=True,
                labels=labels,
                span=obj.span,
                declaration_owner=info.owner,
                declaration_module_path=template_path,
                instance_path=concrete_path,
            ),
            False,
        )

    def _wire_fact(
        self,
        obj: GraphObject,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        sphere: _Sphere,
    ) -> GraphicsConnectionFact:
        polygon_type_raw = obj.properties.get("polygon_type")
        polygon_type = tuple(str(item) for item in polygon_type_raw) if polygon_type_raw else ()
        raw_points = obj.properties.get("points")
        point_list = tuple(raw_points) if raw_points is not None else ()
        points: list[tuple[float, float]] = []
        static = len(point_list) >= 2
        detail: str | None = None
        if len(point_list) < 2:
            detail = "connection polygon has fewer than two points"
        for point in point_list:
            points.append((point.x, point.y))
            if point.x_tails or point.y_tails or point.x_clippings or point.y_clippings:
                static = False
                detail = "connection polygon coordinate carries a binding or clipping tail"
        shape = _shape_outcome(
            proven=static,
            detail=detail,
            owner=info.owner,
            program=info.program,
            library=info.library,
            path=concrete_path or template_path,
            span=obj.span,
        )
        if static:
            endpoints = (
                self._resolve_endpoint(
                    GraphicsConnectionEndpointRole.START,
                    points[0],
                    sphere,
                    info,
                    template_path,
                    concrete_path,
                    obj.span,
                ),
                self._resolve_endpoint(
                    GraphicsConnectionEndpointRole.END,
                    points[-1],
                    sphere,
                    info,
                    template_path,
                    concrete_path,
                    obj.span,
                ),
            )
        else:
            endpoints = tuple(
                self._unproven_wire_endpoint(
                    role,
                    point,
                    obj.span,
                    info,
                    template_path,
                    concrete_path,
                    detail or "connection wire shape is unproven",
                )
                for role, point in (
                    (GraphicsConnectionEndpointRole.START, points[0] if points else None),
                    (GraphicsConnectionEndpointRole.END, points[-1] if len(points) >= 2 else None),
                )
            )
        outcome = self._connection_outcome(shape, endpoints, info, template_path, concrete_path, obj.span)
        return GraphicsConnectionFact(
            owner=info.owner,
            program=info.program,
            library=info.library,
            source=info.source,
            file=info.file,
            companion_source=info.companion_source,
            companion_file=info.companion_file,
            span=obj.span,
            module_path=template_path,
            instance_path=concrete_path,
            polygon_type=polygon_type,
            points=tuple(points),
            shape_status=GraphicsConnectionShapeStatus.PROVEN if static else GraphicsConnectionShapeStatus.UNPROVEN,
            shape_outcome=shape,
            companion_record_shape=GraphicsConnectionRecordShape.UNPROVEN,
            endpoints=endpoints,
            outcome=outcome,
        )

    def _unproven_wire_endpoint(
        self,
        role: GraphicsConnectionEndpointRole,
        point: tuple[float, float] | None,
        wire_span: SourceSpan | None,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        detail: str,
    ) -> GraphicsConnectionEndpoint:
        outcome = ResolutionOutcome(
            kind=OutcomeKind.UNPROVEN,
            reason=OutcomeReason.UNPROVEN_SHAPE,
            owner=info.owner,
            unit=info.program,
            library=info.library,
            path=concrete_path or template_path,
            span=wire_span,
            scope="graphics-connection",
            detail=detail,
        )
        return GraphicsConnectionEndpoint(
            role=role,
            point=point,
            node_name=None,
            node_span=None,
            module_path=None,
            instance_path=None,
            target_kind=None,
            target_name=None,
            definition_key=None,
            datatype=None,
            textual_mapping_present=False,
            binding_supply=None,
            textual_binding_outcome=None,
            outcome=outcome,
        )

    def _resolve_endpoint(
        self,
        role: GraphicsConnectionEndpointRole,
        point: tuple[float, float],
        sphere: _Sphere,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        wire_span: SourceSpan | None,
    ) -> GraphicsConnectionEndpoint:
        matches = tuple(
            node
            for node in sphere.nodes
            if node.geometry_proven
            and node.point is not None
            and _distance(point, node.point) <= GRAPHICS_CONNECTION_ENDPOINT_TOLERANCE
        )
        if len(matches) > 1:
            candidates = tuple(
                OutcomeCandidate(
                    target=_node_candidate_text(node, index),
                    owner=node.declaration_owner,
                    unit=node.declaration_owner,
                    path=node.instance_path or node.declaration_module_path,
                    span=node.span,
                )
                for index, node in enumerate(matches)
            )
            outcome = ResolutionOutcome(
                kind=OutcomeKind.AMBIGUOUS,
                reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
                candidates=candidates,
                owner=info.owner,
                unit=info.program,
                library=info.library,
                path=concrete_path or template_path,
                span=wire_span,
                scope="graphics-connection",
                detail="more than one connection node matches the wire endpoint",
            )
            return _empty_endpoint(role, point, outcome)
        if not matches:
            if sphere.has_unproven_geometry:
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.UNPROVEN,
                    reason=OutcomeReason.UNPROVEN_SHAPE,
                    owner=info.owner,
                    unit=info.program,
                    library=info.library,
                    path=concrete_path or template_path,
                    span=wire_span,
                    scope="graphics-connection",
                    detail="node geometry in this module is not proven",
                )
            else:
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.UNRESOLVED,
                    reason=OutcomeReason.UNKNOWN_TARGET,
                    target=f"{point[0]:g},{point[1]:g}",
                    owner=info.owner,
                    unit=info.program,
                    library=info.library,
                    path=concrete_path or template_path,
                    span=wire_span,
                    scope="graphics-connection",
                    detail="no connection node matches the wire endpoint",
                )
            return _empty_endpoint(role, point, outcome)
        return self._resolve_node(role, point, matches[0], info, template_path, concrete_path, wire_span)

    def _resolve_node(
        self,
        role: GraphicsConnectionEndpointRole,
        point: tuple[float, float],
        node: _NodeRecord,
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        wire_span: SourceSpan | None,
    ) -> GraphicsConnectionEndpoint:
        if not node.labels:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNPROVEN,
                reason=OutcomeReason.UNPROVEN_SHAPE,
                owner=node.declaration_owner,
                unit=info.program,
                library=info.library,
                path=node.instance_path or node.declaration_module_path,
                span=node.span or wire_span,
                scope="graphics-connection",
                detail="connection node label is not present in the parsed graphics model",
            )
            return GraphicsConnectionEndpoint(
                role=role,
                point=point,
                node_name=None,
                node_span=node.span,
                module_path=node.declaration_module_path,
                instance_path=node.instance_path,
                target_kind=None,
                target_name=None,
                definition_key=None,
                datatype=None,
                textual_mapping_present=False,
                binding_supply=None,
                textual_binding_outcome=None,
                outcome=outcome,
            )
        if len(node.labels) > 1:
            candidates = tuple(
                OutcomeCandidate(
                    target=label,
                    owner=node.declaration_owner,
                    unit=node.declaration_owner,
                    path=node.instance_path or node.declaration_module_path,
                    span=node.span,
                )
                for label in node.labels
            )
            outcome = ResolutionOutcome(
                kind=OutcomeKind.AMBIGUOUS,
                reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
                candidates=candidates,
                owner=node.declaration_owner,
                unit=info.program,
                library=info.library,
                path=node.instance_path or node.declaration_module_path,
                span=node.span or wire_span,
                scope="graphics-connection",
                detail="connection node carries more than one parsed text label",
            )
            return GraphicsConnectionEndpoint(
                role=role,
                point=point,
                node_name=None,
                node_span=node.span,
                module_path=node.declaration_module_path,
                instance_path=node.instance_path,
                target_kind=None,
                target_name=None,
                definition_key=None,
                datatype=None,
                textual_mapping_present=False,
                binding_supply=None,
                textual_binding_outcome=None,
                outcome=outcome,
            )
        label = _single_label(node.labels)
        key = (
            node.declaration_owner,
            _folded_path(node.declaration_module_path),
            fold_identifier(label),
        )
        definitions = self.definitions.get(key, ())
        if not definitions:
            outcome = ResolutionOutcome(
                kind=OutcomeKind.UNRESOLVED,
                reason=OutcomeReason.UNKNOWN_TARGET,
                target=label,
                owner=node.declaration_owner,
                unit=info.program,
                library=info.library,
                path=node.instance_path or node.declaration_module_path,
                field=label,
                span=node.span or wire_span,
                scope="graphics-connection",
                detail="connection node names no parameter or variable in its module",
            )
            return GraphicsConnectionEndpoint(
                role=role,
                point=point,
                node_name=label,
                node_span=node.span,
                module_path=node.declaration_module_path,
                instance_path=node.instance_path,
                target_kind=None,
                target_name=None,
                definition_key=None,
                datatype=None,
                textual_mapping_present=False,
                binding_supply=None,
                textual_binding_outcome=None,
                outcome=outcome,
            )
        if len(definitions) > 1:
            candidates = tuple(
                OutcomeCandidate(
                    target=definition.key,
                    owner=definition.owner,
                    library=definition.library,
                    unit=definition.owner,
                    definition_key=definition.key,
                    path=node.instance_path or definition.module_path,
                    span=definition.span,
                )
                for definition in definitions
            )
            outcome = ResolutionOutcome(
                kind=OutcomeKind.AMBIGUOUS,
                reason=OutcomeReason.AMBIGUOUS_CANDIDATES,
                candidates=candidates,
                owner=node.declaration_owner,
                unit=info.program,
                library=info.library,
                path=node.instance_path or node.declaration_module_path,
                field=label,
                span=node.span or wire_span,
                scope="graphics-connection",
                detail="more than one declaration matches the connection node label",
            )
            return GraphicsConnectionEndpoint(
                role=role,
                point=point,
                node_name=label,
                node_span=node.span,
                module_path=node.declaration_module_path,
                instance_path=node.instance_path,
                target_kind=None,
                target_name=None,
                definition_key=None,
                datatype=None,
                textual_mapping_present=False,
                binding_supply=None,
                textual_binding_outcome=None,
                outcome=outcome,
            )
        definition = _first_definition(definitions)
        target_kind = (
            GraphicsConnectionTargetKind.PARAMETER
            if definition.kind is SymbolKind.PARAMETER
            else GraphicsConnectionTargetKind.VARIABLE
        )
        instance = self.by_path.get(node.instance_path) if node.instance_path is not None else None
        binding = _textual_binding(instance, label) if target_kind is GraphicsConnectionTargetKind.PARAMETER else None
        textual_mapping_present = binding is not None
        binding_supply: GraphicsConnectionSupply | None = None
        if target_kind is GraphicsConnectionTargetKind.PARAMETER:
            binding_supply = (
                GraphicsConnectionSupply.GRAPHICAL_AND_TEXTUAL
                if textual_mapping_present
                else GraphicsConnectionSupply.GRAPHICAL_ONLY
            )
        textual_outcome = None
        if binding is not None and instance is not None:
            textual_outcome = adapt_resolved_parameter_binding(
                binding,
                owner=instance.unit,
                library=instance.library,
                path=instance.path,
                span=node.span or wire_span,
                scope="graphics-connection",
            )
        outcome = ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            target=definition.key,
            owner=definition.owner,
            unit=instance.program if instance is not None else info.program,
            library=instance.library if instance is not None else info.library,
            path=node.instance_path or definition.module_path,
            field=definition.name,
            span=node.span or definition.span or wire_span,
            scope="graphics-connection",
            datatype=definition.datatype,
            detail=label,
        )
        return GraphicsConnectionEndpoint(
            role=role,
            point=point,
            node_name=label,
            node_span=node.span,
            module_path=definition.module_path,
            instance_path=node.instance_path,
            target_kind=target_kind,
            target_name=definition.name,
            definition_key=definition.key,
            datatype=definition.datatype,
            textual_mapping_present=textual_mapping_present,
            binding_supply=binding_supply,
            textual_binding_outcome=textual_outcome,
            outcome=outcome,
        )

    def _connection_outcome(
        self,
        shape: ResolutionOutcome,
        endpoints: Sequence[GraphicsConnectionEndpoint],
        info: _UnitInfo,
        template_path: tuple[str, ...],
        concrete_path: tuple[str, ...] | None,
        wire_span: SourceSpan | None,
    ) -> ResolutionOutcome:
        if shape.kind is OutcomeKind.UNPROVEN:
            return shape
        for kind in (OutcomeKind.AMBIGUOUS, OutcomeKind.UNPROVEN, OutcomeKind.UNRESOLVED):
            for endpoint in endpoints:
                if endpoint.outcome.kind is kind:
                    return endpoint.outcome
        target_parts = [
            f"{'.'.join(endpoint.instance_path or endpoint.module_path or ())}.{endpoint.target_name}"
            for endpoint in endpoints
            if endpoint.target_name is not None and (endpoint.instance_path or endpoint.module_path)
        ]
        return ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            target="->".join(target_parts) if target_parts else None,
            owner=info.owner,
            unit=info.program,
            library=info.library,
            path=concrete_path or template_path,
            span=wire_span,
            scope="graphics-connection",
        )


def _is_connection_wire(obj: GraphObject) -> bool:
    if obj.type != "PolygonObject":
        return False
    polygon_type = obj.properties.get("polygon_type")
    if not polygon_type:
        return False
    return any(fold_identifier(str(item)) == "CONNECTION" for item in polygon_type)


def _empty_endpoint(
    role: GraphicsConnectionEndpointRole,
    point: tuple[float, float],
    outcome: ResolutionOutcome,
) -> GraphicsConnectionEndpoint:
    return GraphicsConnectionEndpoint(
        role=role,
        point=point,
        node_name=None,
        node_span=None,
        module_path=None,
        instance_path=None,
        target_kind=None,
        target_name=None,
        definition_key=None,
        datatype=None,
        textual_mapping_present=False,
        binding_supply=None,
        textual_binding_outcome=None,
        outcome=outcome,
    )


def _node_candidate_text(node: _NodeRecord, index: int) -> str:
    label = node.labels[0] if len(node.labels) == 1 else "connection-node"
    path = ".".join(node.instance_path or node.declaration_module_path)
    point = "" if node.point is None else f"@{node.point[0]:g},{node.point[1]:g}"
    return f"{path}:{label}{point}#{index}"


def _textual_binding(instance: ExpandedModuleInstance | None, formal: str) -> ResolvedParameterBinding | None:
    if instance is None:
        return None
    wanted = fold_identifier(formal)
    for binding in instance.parameter_bindings:
        if fold_identifier(binding.formal_name) == wanted:
            return binding
    return None


def build_graphics_connections(
    index: ProjectIndex,
    *,
    unit: str | None = None,
    budget: StorageBudget | None = None,
) -> tuple[GraphicsConnectionFact, ...]:
    """Build authoritative graphical connection facts for a project index.

    Only parsed source graphics produces connection wires.  The graphics
    companion wire record shape stays explicitly unproven and is never read for
    wire facts, so inspection-only bindings, display text, raw tails, and
    records after position was lost cannot become authoritative.
    """
    resolved_unit = None if unit is None else index.definitions_for(unit)[0].owner
    builder = _ConnectionBuilder(index, unit=resolved_unit, budget=budget)
    return builder.build()


def query_graphics_connections(
    project: SattLineProject | ProjectIndex,
    *,
    unit: str | None = None,
    budget: StorageBudget | None = None,
) -> tuple[GraphicsConnectionFact, ...]:
    """Public entry point over a loaded project or its resolved index."""
    index = project if isinstance(project, ProjectIndex) else project.index
    return build_graphics_connections(index, unit=unit, budget=budget)
