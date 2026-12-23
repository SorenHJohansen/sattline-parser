"""Expanded module-instance storage facts over a resolved project snapshot.

The declaration index answers where a declaration lives. This view answers
where each concrete piece of stored data lives after module invocations and
parameter mappings are expanded: expanded module instances, recursive record
field storage, effective storage identities and modifiers, fully qualified
paths, and explicit unresolved coverage gaps.

Aliases resolve to the same :class:`StorageIdentity` and are merged into one
location with every qualified alias path preserved, so an inventory never
counts one stored value twice because two formals name it. Facts are pure
values built once from the immutable project snapshot.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import Assignment, FuncCall
from sattline_parser.models.walk import walk
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import OutcomeReason
from sattline_parser.validation.leaf_expansion import (
    LeafExpansionOptions,
    LeafIssueKind,
    expand_leaf_paths_for_key,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    MappingStorage,
    ResolvedVariableStorage,
    StorageIdentity,
    resolve_source_binding,
    resolve_variable_storage,
)
from sattline_parser.validation.scope_builder import (
    collect_container_sequence_declarations,
    scope_declarations,
    scope_generated_variables,
    scope_mappings,
    scope_parameter_names,
    scope_sequence_map,
)
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import (
    OwnerKey,
    TypeGraph,
)
from sattline_parser.validation.type_graph import field_modifiers as derive_field_modifiers
from sattline_parser.validation.type_graph import merge_modifiers as merge_modifier_tuples
from sattline_parser.validation.type_graph import variable_modifiers as derive_variable_modifiers
from sattline_parser.validation.typing import format_datatype, is_anytype_datatype, normalize_builtin_datatype

from .models import SattLineProgram
from .resolution import DefinitionNamespace, DefinitionResolver

__all__ = [
    "DEFAULT_STORAGE_BUDGET",
    "ExpandedAssignmentOccurrence",
    "ExpandedCallOccurrence",
    "ExpandedCodeBlock",
    "ExpandedModuleInstance",
    "ResolvedParameterBinding",
    "StorageBudget",
    "StorageExpansion",
    "StorageExpansionScope",
    "StorageInstanceKind",
    "StorageInstanceStatus",
    "StorageInventory",
    "StorageLocation",
    "StorageUnitInput",
    "StorageUnresolvedFact",
    "StorageUnresolvedReason",
    "build_storage_expansion",
    "build_storage_inventory",
]

#: Hard bounds that keep untrusted recursive expansion deterministic and bounded.
_MAX_STORAGE_DEPTH = 128
_MAX_STORAGE_INSTANCES = 10_000
_MAX_STORAGE_LOCATIONS = 50_000
_MAX_STORAGE_CALLS = 20_000
_MAX_STORAGE_ASSIGNMENTS = 20_000
_MAX_STORAGE_CODE_BLOCKS = 20_000


@dataclass(frozen=True, slots=True)
class StorageBudget:
    """Per-expansion limits for recursive storage and module expansion.

    Every limit must be positive. Exceeding any limit records one
    ``EXPANSION_LIMIT`` unresolved fact per unit and kind instead of expanding
    further.
    """

    max_depth: int = _MAX_STORAGE_DEPTH
    max_instances: int = _MAX_STORAGE_INSTANCES
    max_locations: int = _MAX_STORAGE_LOCATIONS
    max_calls: int = _MAX_STORAGE_CALLS
    max_assignments: int = _MAX_STORAGE_ASSIGNMENTS
    max_code_blocks: int = _MAX_STORAGE_CODE_BLOCKS

    def __post_init__(self) -> None:
        checks = (
            ("max_depth", self.max_depth),
            ("max_instances", self.max_instances),
            ("max_locations", self.max_locations),
            ("max_calls", self.max_calls),
            ("max_assignments", self.max_assignments),
            ("max_code_blocks", self.max_code_blocks),
        )
        for name, value in checks:
            if value <= 0:
                raise ValueError(f"{name} must be positive, got {value}")

    @classmethod
    def default(cls) -> StorageBudget:
        """Return the default expansion budget."""
        return cls()


#: Default budget shared by callers that do not pass an explicit one.
DEFAULT_STORAGE_BUDGET = StorageBudget()


@dataclass(frozen=True, slots=True)
class StorageExpansionScope:
    """Optional subject scope for one storage expansion.

    ``paths`` are absolute runtime paths whose subtrees are the subject.
    Ancestor paths are expanded as non-budgeted context so alias canonical
    paths stay stable. ``moduletype_key`` with ``relative_path`` scopes a
    module-type definition: every matching expanded instance contributes a
    subject root at ``instance_path + relative_path``. Without either, the
    whole target unit is the subject.
    """

    paths: tuple[tuple[str, ...], ...] = ()
    moduletype_key: str | None = None
    relative_path: tuple[str, ...] = ()


class _ExpansionMode(StrEnum):
    """How one runtime path participates in a scoped expansion."""

    SUBJECT = "subject"
    SUPPORT = "support"
    DISCOVERY = "discovery"
    PRUNE = "prune"


def _folded_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold_identifier(segment) for segment in path)


def _path_has_prefix(path: Sequence[str], prefix: Sequence[str]) -> bool:
    if len(path) < len(prefix):
        return False
    return _folded_path(path[: len(prefix)]) == _folded_path(prefix)


def _default_budget() -> StorageBudget:
    """Build the default budget from the current module-level limits.

    Reading the limits at call time keeps the historical test seam that patches
    the module constants; an explicit :class:`StorageBudget` still validates
    positivity.
    """
    budget = StorageBudget()
    object.__setattr__(budget, "max_depth", _MAX_STORAGE_DEPTH)
    object.__setattr__(budget, "max_instances", _MAX_STORAGE_INSTANCES)
    object.__setattr__(budget, "max_locations", _MAX_STORAGE_LOCATIONS)
    object.__setattr__(budget, "max_calls", _MAX_STORAGE_CALLS)
    object.__setattr__(budget, "max_assignments", _MAX_STORAGE_ASSIGNMENTS)
    object.__setattr__(budget, "max_code_blocks", _MAX_STORAGE_CODE_BLOCKS)
    return budget


class StorageInstanceKind(StrEnum):
    """The kind of concrete module invocation a storage path runs through."""

    PROGRAM = "program"
    MODULE = "module"
    FRAME = "frame"
    MODULE_TYPE = "module_type"


class StorageInstanceStatus(StrEnum):
    """Whether a module invocation expanded to a concrete definition."""

    RESOLVED = "resolved"
    UNKNOWN_MODULE_TYPE = "unknown-module-type"
    PRIVATE_MODULE_TYPE = "private-module-type"
    MODULE_TYPE_CYCLE = "module-type-cycle"


class StorageUnresolvedReason(StrEnum):
    """Why one storage path or instance cannot be expanded completely."""

    UNKNOWN_MODULE_TYPE = "unknown-module-type"
    PRIVATE_MODULE_TYPE = "private-module-type"
    MODULE_TYPE_CYCLE = "module-type-cycle"
    PARAMETER_UNRESOLVED = "parameter-unresolved"
    SOURCE_UNRESOLVED = "source-unresolved"
    UNKNOWN_DATATYPE = "unknown-datatype"
    UNKNOWN_FIELD = "unknown-field"
    RECORD_CYCLE = "record-cycle"
    UNMODELED_RECORD = "unmodeled-record"
    EXPANSION_LIMIT = "expansion-limit"


@dataclass(frozen=True, slots=True)
class StorageUnitInput:
    """One loaded unit's parsed snapshot and resolved type graph."""

    mapping_key: str
    unit_key: str
    program: SattLineProgram
    type_graph: TypeGraph


@dataclass(frozen=True, slots=True)
class StorageScopeSnapshot:
    """One concrete runtime scope captured while expanding a subject.

    The snapshot is internal project infrastructure used to build the public
    concrete-instance scope facade. It keeps the expanded runtime scope, its
    record graph, and the AST and runtime units that supplied declarations.
    """

    path: tuple[str, ...]
    scope: Scope
    type_graph: TypeGraph
    ast_unit: StorageUnitInput
    runtime_unit: StorageUnitInput
    inside_moduletype: bool


@dataclass(frozen=True, slots=True)
class StorageExpansionRuntime:
    """Runtime scope snapshots and declaration-key hooks of one expansion."""

    scopes: tuple[StorageScopeSnapshot, ...]
    definition_key_for_location: Callable[[str, tuple[str, ...], str], str | None] | None
    definition_key_for_node: Mapping[int, str] | None


@dataclass(frozen=True, slots=True)
class ResolvedParameterBinding:
    """One selected module parameter mapping resolved through caller aliases."""

    instance_path: tuple[str, ...]
    formal_name: str
    formal_datatype: str | None
    position: int
    source_kind: MappingSourceKind
    source_text: str | None
    source_storage: StorageIdentity | None
    source_datatype: str | None
    literal_value: InitValue | None
    status: BindingStatus
    reason: BindingReason
    alias_depth: int

    @property
    def resolved(self) -> bool:
        """Whether the mapping reached variable storage or a valid literal."""
        return self.status in {BindingStatus.RESOLVED, BindingStatus.LITERAL_CONVERSION}

    @property
    def unresolved_reason(self) -> BindingReason | None:
        """The binding reason when unresolved, otherwise ``None``."""
        if self.resolved:
            return None
        return self.reason


@dataclass(frozen=True, slots=True)
class ExpandedModuleInstance:
    """One concrete module invocation in the expanded program tree."""

    unit: str
    program: str
    library: str | None
    file: str | None
    source: str
    path: tuple[str, ...]
    kind: StorageInstanceKind
    name: str
    parent_path: tuple[str, ...] | None = None
    moduletype_name: str | None = None
    moduletype_key: str | None = None
    moduletype_owner: str | None = None
    status: StorageInstanceStatus = StorageInstanceStatus.RESOLVED
    unresolved_reason: StorageUnresolvedReason | None = None
    parameter_bindings: tuple[ResolvedParameterBinding, ...] = ()
    span: SourceSpan | None = None

    @property
    def resolved(self) -> bool:
        """Whether this invocation reached a concrete module or type body."""
        return self.status is StorageInstanceStatus.RESOLVED

    @property
    def display_path(self) -> str:
        """The fully qualified invocation path joined for display."""
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class StorageLocation:
    """One concrete leaf storage location after alias and record expansion."""

    unit: str
    program: str
    library: str | None
    storage: StorageIdentity
    qualified_path: tuple[str, ...]
    module_path: tuple[str, ...]
    variable_path: tuple[str, ...]
    field_path: tuple[str, ...]
    datatype: str
    modifiers: tuple[str, ...]
    const: bool
    state: bool | None
    definition_key: str | None
    alias_paths: tuple[tuple[str, ...], ...] = ()

    @property
    def identity(self) -> StorageIdentity:
        """The effective storage identity of this location."""
        return self.storage

    @property
    def field_offset(self) -> FieldPath:
        """The folded record-field offset below the storage root."""
        return self.storage.field_offset

    @property
    def opsave(self) -> bool:
        """Whether the effective modifiers persist this location across restarts."""
        return "opsave" in self.modifiers

    @property
    def display_path(self) -> str:
        """The canonical fully qualified path joined for display."""
        return ".".join(self.qualified_path)

    @property
    def all_paths(self) -> tuple[tuple[str, ...], ...]:
        """Canonical path followed by every alias path for this identity."""
        return (self.qualified_path, *self.alias_paths)


@dataclass(frozen=True, slots=True)
class StorageUnresolvedFact:
    """One explicit gap in expanded storage coverage."""

    unit: str
    program: str
    path: tuple[str, ...]
    kind: str
    reason: StorageUnresolvedReason
    detail: str | None = None
    span: SourceSpan | None = None

    @property
    def display_path(self) -> str:
        """The unresolved path joined for display."""
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class StorageInventory:
    """Expanded module instances, unique storage locations, and coverage gaps."""

    instances: tuple[ExpandedModuleInstance, ...]
    locations: tuple[StorageLocation, ...]
    unresolved: tuple[StorageUnresolvedFact, ...]

    @property
    def opsave_locations(self) -> tuple[StorageLocation, ...]:
        """Every effective leaf location whose modifiers include ``OpSave``."""
        return tuple(location for location in self.locations if location.opsave)


@dataclass(frozen=True, slots=True)
class ExpandedCallOccurrence:
    """One call AST node visited under a concrete runtime scope."""

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    call: FuncCall
    scope: Scope
    type_graph: TypeGraph
    runtime_unit: StorageUnitInput
    ast_unit: StorageUnitInput
    inside_moduletype: bool


@dataclass(frozen=True, slots=True)
class ExpandedAssignmentOccurrence:
    """One assignment AST node visited under a concrete runtime scope."""

    instance_path: tuple[str, ...]
    module_path: tuple[str, ...]
    assignment: Assignment
    scope: Scope
    type_graph: TypeGraph
    runtime_unit: StorageUnitInput
    ast_unit: StorageUnitInput


@dataclass(frozen=True, slots=True)
class ExpandedCodeBlock:
    """One module-type or frame code block reached under a concrete path."""

    owner: str
    module_path: tuple[str, ...]
    modulecode: ModuleCode


@dataclass(frozen=True, slots=True)
class StorageExpansion:
    """Storage inventory plus the expanded call and assignment occurrences."""

    inventory: StorageInventory
    calls: tuple[ExpandedCallOccurrence, ...]
    assignments: tuple[ExpandedAssignmentOccurrence, ...]
    code_blocks: tuple[ExpandedCodeBlock, ...] = ()
    budget: StorageBudget = field(default_factory=StorageBudget)
    _runtime: StorageExpansionRuntime | None = field(default=None, compare=False, repr=False)

    @property
    def budget_exhausted(self) -> bool:
        """Whether expansion recorded any limit fact under its budget."""
        return any(fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT for fact in self.inventory.unresolved)

    def scope_runtime(self) -> StorageExpansionRuntime | None:
        """Runtime scope snapshots silently captured for project facades."""
        return self._runtime


@dataclass(frozen=True, slots=True)
class _ModuleTask:
    runtime: _RuntimeScope
    child: SingleModule | FrameModule | ModuleTypeInstance
    path: tuple[str, ...]
    active_moduletypes: frozenset[int]
    depth: int


@dataclass(slots=True)
class _LocationAccumulator:
    unit: str
    program: str
    library: str | None
    storage: StorageIdentity
    qualified_path: tuple[str, ...]
    module_path: tuple[str, ...]
    variable_path: tuple[str, ...]
    field_path: tuple[str, ...]
    datatype: str
    modifiers: tuple[str, ...]
    const: bool
    state: bool | None
    definition_key: str | None
    alias_paths: list[tuple[str, ...]] = field(default_factory=list[tuple[str, ...]])


@dataclass(frozen=True, slots=True)
class _RuntimeScope:
    scope: Scope
    graph: TypeGraph
    ast_unit: StorageUnitInput
    runtime_unit: StorageUnitInput
    inside_moduletype: bool = False
    record_mode: _ExpansionMode = _ExpansionMode.SUBJECT


def _with_record_mode(runtime: _RuntimeScope, mode: _ExpansionMode) -> _RuntimeScope:
    if runtime.record_mode is mode:
        return runtime
    return replace(runtime, record_mode=mode)


class _InventoryBuilder:
    def __init__(
        self,
        units: Sequence[StorageUnitInput],
        *,
        moduletype_resolver: DefinitionResolver[ModuleTypeDef],
        definition_key_for_location: Callable[[str, tuple[str, ...], str], str | None] | None,
        definition_key_for_node: Mapping[int, str] | None,
        targets: Sequence[str] | None = None,
        budget: StorageBudget | None = None,
        scope: StorageExpansionScope | None = None,
    ) -> None:
        self._units = tuple(sorted(units, key=lambda unit: (unit.unit_key, unit.mapping_key)))
        self._units_by_mapping = {unit.mapping_key: unit for unit in self._units}
        self._moduletype_resolver = moduletype_resolver
        self._definition_key_for_location = definition_key_for_location
        self._definition_key_for_node = definition_key_for_node
        self._budget = _default_budget() if budget is None else budget
        if scope is not None and not scope.paths and scope.moduletype_key is None:
            scope = None
        self._scope = scope
        self._scope_roots: list[tuple[str, ...]] = list(scope.paths) if scope is not None else []
        self._target_units = self._select_targets(targets)
        self._instances: list[ExpandedModuleInstance] = []
        self._subject_instances = 0
        self._subject_locations = 0
        self._locations: dict[StorageIdentity, _LocationAccumulator] = {}
        self._unresolved: list[StorageUnresolvedFact] = []
        self._unresolved_keys: set[tuple[object, ...]] = set()
        self._calls: list[ExpandedCallOccurrence] = []
        self._assignments: list[ExpandedAssignmentOccurrence] = []
        self._code_blocks: list[ExpandedCodeBlock] = []
        self._scope_snapshots: list[StorageScopeSnapshot] = []
        self._walked_code: dict[int, tuple[FuncCall | Assignment, ...]] = {}
        self._tasks: list[_ModuleTask] = []
        self._limit_unresolved: set[tuple[str, str]] = set()

    def _capture_scope(self, runtime: _RuntimeScope, path: tuple[str, ...]) -> None:
        self._scope_snapshots.append(
            StorageScopeSnapshot(
                path=path,
                scope=runtime.scope,
                type_graph=runtime.graph,
                ast_unit=runtime.ast_unit,
                runtime_unit=runtime.runtime_unit,
                inside_moduletype=runtime.inside_moduletype,
            )
        )

    def _scope_mode(self, path: tuple[str, ...]) -> _ExpansionMode:
        if self._scope is None:
            return _ExpansionMode.SUBJECT
        if any(_path_has_prefix(path, root) for root in self._scope_roots):
            return _ExpansionMode.SUBJECT
        if any(_path_has_prefix(root, path) for root in self._scope_roots):
            return _ExpansionMode.SUPPORT
        if self._scope.moduletype_key is not None:
            return _ExpansionMode.DISCOVERY
        return _ExpansionMode.PRUNE

    def _subject_depth(self, path: tuple[str, ...], fallback: int) -> int:
        if self._scope is None:
            return fallback
        root_length = max(len(root) for root in self._scope_roots if _path_has_prefix(path, root))
        return len(path) - root_length + 1

    def _register_moduletype_scope(self, path: tuple[str, ...], moduletype_key: str | None) -> None:
        scope = self._scope
        if scope is None or scope.moduletype_key is None or moduletype_key is None:
            return
        if moduletype_key != scope.moduletype_key:
            return
        self._scope_roots.append((*path, *scope.relative_path))

    def _select_targets(self, targets: Sequence[str] | None) -> tuple[StorageUnitInput, ...]:
        if targets is None:
            return self._units
        by_exact: dict[str, StorageUnitInput] = {}
        for unit in self._units:
            by_exact[unit.unit_key] = unit
            by_exact.setdefault(unit.mapping_key, unit)
        by_folded: dict[str, list[StorageUnitInput]] = {}
        for unit in self._units:
            by_folded.setdefault(fold_identifier(unit.unit_key), []).append(unit)
            by_folded.setdefault(fold_identifier(unit.mapping_key), []).append(unit)
        selected: set[str] = set()
        for target in targets:
            unit = by_exact.get(target)
            if unit is None:
                candidates = {item.mapping_key: item for item in by_folded.get(fold_identifier(target), ())}
                if len(candidates) == 1:
                    unit = next(iter(candidates.values()))
            if unit is None:
                raise ValueError(f"unknown storage expansion target {target!r}")
            selected.add(unit.mapping_key)
        return tuple(unit for unit in self._units if unit.mapping_key in selected)

    def build(self) -> StorageExpansion:
        for unit in self._target_units:
            self._build_unit(unit)
        instances = tuple(self._instances)
        locations = tuple(
            StorageLocation(
                unit=item.unit,
                program=item.program,
                library=item.library,
                storage=item.storage,
                qualified_path=item.qualified_path,
                module_path=item.module_path,
                variable_path=item.variable_path,
                field_path=item.field_path,
                datatype=item.datatype,
                modifiers=item.modifiers,
                const=item.const,
                state=item.state,
                definition_key=item.definition_key,
                alias_paths=tuple(item.alias_paths),
            )
            for item in sorted(
                self._locations.values(),
                key=lambda location: (
                    location.unit,
                    location.qualified_path,
                    location.storage.module_path,
                    location.storage.folded_segments,
                ),
            )
        )
        return StorageExpansion(
            inventory=StorageInventory(
                instances=instances,
                locations=locations,
                unresolved=tuple(self._unresolved),
            ),
            calls=tuple(self._calls),
            assignments=tuple(self._assignments),
            code_blocks=tuple(self._code_blocks),
            budget=self._budget,
            _runtime=StorageExpansionRuntime(
                scopes=tuple(self._scope_snapshots),
                definition_key_for_location=self._definition_key_for_location,
                definition_key_for_node=self._definition_key_for_node,
            ),
        )

    def _build_unit(self, unit: StorageUnitInput) -> None:
        picture = unit.program.code
        path = (unit.program.name,)
        mode = self._scope_mode(path)
        if mode is _ExpansionMode.PRUNE:
            return
        generated = collect_container_sequence_declarations(picture)
        root_scope = Scope(
            parent=None,
            owner=unit.unit_key,
            module_path=path,
            kind=ScopeKind.BASE_PICTURE,
            declarations=scope_declarations(
                picture.moduleparameters,
                picture.localvariables,
                scope_generated_variables(generated),
            ),
            mappings=(),
            parameters=scope_parameter_names(picture.moduleparameters),
            sequence_declarations=scope_sequence_map(generated),
        )
        root = _RuntimeScope(
            scope=root_scope,
            graph=unit.type_graph,
            ast_unit=unit,
            runtime_unit=unit,
            record_mode=mode,
        )
        self._capture_scope(root, path)
        if mode in {_ExpansionMode.SUBJECT, _ExpansionMode.SUPPORT}:
            self._add_instance(
                root,
                path=path,
                parent_path=None,
                kind=StorageInstanceKind.PROGRAM,
                name=unit.program.name,
                span=None,
            )
        if mode is not _ExpansionMode.DISCOVERY:
            self._process_declarations(root)
        if mode is _ExpansionMode.SUBJECT:
            self._collect_code(root, picture.modulecode, path)
        self._enqueue_submodules(
            root,
            picture.submodules,
            path_prefix=path,
            active_moduletypes=frozenset(),
            depth=2,
        )
        self._drain_tasks()

    def _add_instance(
        self,
        runtime: _RuntimeScope,
        *,
        path: tuple[str, ...],
        parent_path: tuple[str, ...] | None,
        kind: StorageInstanceKind,
        name: str,
        moduletype_name: str | None = None,
        moduletype_key: str | None = None,
        moduletype_owner: str | None = None,
        status: StorageInstanceStatus = StorageInstanceStatus.RESOLVED,
        unresolved_reason: StorageUnresolvedReason | None = None,
        parameter_bindings: tuple[ResolvedParameterBinding, ...] = (),
        span: SourceSpan | None = None,
    ) -> ExpandedModuleInstance:
        if runtime.record_mode is _ExpansionMode.SUBJECT:
            self._subject_instances += 1
        program = runtime.runtime_unit.program
        fact = ExpandedModuleInstance(
            unit=runtime.runtime_unit.unit_key,
            program=program.name,
            library=program.library if program.library is not None else program.code.origin_lib,
            file=None if program.source_path is None else program.source_path.name,
            source=runtime.runtime_unit.mapping_key,
            path=path,
            kind=kind,
            name=name,
            parent_path=parent_path,
            moduletype_name=moduletype_name,
            moduletype_key=moduletype_key,
            moduletype_owner=moduletype_owner,
            status=status,
            unresolved_reason=unresolved_reason,
            parameter_bindings=parameter_bindings,
            span=span,
        )
        self._instances.append(fact)
        return fact

    def _add_unresolved(
        self,
        runtime: _RuntimeScope,
        *,
        path: tuple[str, ...],
        kind: str,
        reason: StorageUnresolvedReason,
        detail: str | None,
        span: SourceSpan | None,
    ) -> None:
        if runtime.record_mode is not _ExpansionMode.SUBJECT:
            return
        key: tuple[object, ...] = (runtime.runtime_unit.unit_key, path, kind, reason, detail)
        if key in self._unresolved_keys:
            return
        self._unresolved_keys.add(key)
        self._unresolved.append(
            StorageUnresolvedFact(
                unit=runtime.runtime_unit.unit_key,
                program=runtime.runtime_unit.program.name,
                path=path,
                kind=kind,
                reason=reason,
                detail=detail,
                span=span,
            )
        )

    def _add_limit(
        self,
        runtime: _RuntimeScope,
        *,
        path: tuple[str, ...],
        kind: str,
        detail: str,
    ) -> None:
        if runtime.record_mode is not _ExpansionMode.SUBJECT:
            return
        limit_key = (runtime.runtime_unit.unit_key, kind)
        if limit_key in self._limit_unresolved:
            return
        self._limit_unresolved.add(limit_key)
        self._add_unresolved(
            runtime,
            path=path,
            kind=kind,
            reason=StorageUnresolvedReason.EXPANSION_LIMIT,
            detail=detail,
            span=None,
        )

    def _enqueue_submodules(
        self,
        runtime: _RuntimeScope,
        submodules: Sequence[SingleModule | FrameModule | ModuleTypeInstance],
        *,
        path_prefix: tuple[str, ...],
        active_moduletypes: frozenset[int],
        depth: int,
    ) -> None:
        # Different declaration scopes can legally share a sibling label.
        reserved = {fold_identifier(child.header.name) for child in submodules}
        counts: dict[str, int] = {}
        tasks: list[_ModuleTask] = []
        for child in submodules:
            name = child.header.name
            key = fold_identifier(name)
            ordinal = counts.get(key, 0) + 1
            if ordinal > 1:
                while fold_identifier(f"{name}#{ordinal}") in reserved:
                    ordinal += 1
                name = f"{name}#{ordinal}"
            counts[key] = ordinal
            child_path = (*path_prefix, name)
            if self._scope is not None and self._scope_mode(child_path) is _ExpansionMode.PRUNE:
                continue
            tasks.append(
                _ModuleTask(
                    runtime=runtime,
                    child=child,
                    path=child_path,
                    active_moduletypes=active_moduletypes,
                    depth=depth,
                )
            )
        self._tasks.extend(reversed(tasks))

    def _drain_tasks(self) -> None:
        while self._tasks:
            task = self._tasks.pop()
            mode = self._scope_mode(task.path)
            if mode is _ExpansionMode.SUBJECT and self._subject_depth(task.path, task.depth) > self._budget.max_depth:
                self._add_limit(
                    _with_record_mode(task.runtime, mode),
                    path=task.path,
                    kind="depth",
                    detail=f"expansion depth exceeds {self._budget.max_depth}",
                )
                continue
            if isinstance(task.child, FrameModule):
                self._process_frame(
                    task.runtime,
                    task.child,
                    path=task.path,
                    active_moduletypes=task.active_moduletypes,
                    depth=task.depth,
                    mode=mode,
                )
            elif isinstance(task.child, ModuleTypeInstance):
                self._process_instance(
                    task.runtime,
                    task.child,
                    path=task.path,
                    active_moduletypes=task.active_moduletypes,
                    depth=task.depth,
                    mode=mode,
                )
            else:
                self._process_single_module(
                    task.runtime,
                    task.child,
                    path=task.path,
                    active_moduletypes=task.active_moduletypes,
                    depth=task.depth,
                    mode=mode,
                )

    def _process_frame(
        self,
        runtime: _RuntimeScope,
        child: FrameModule,
        *,
        path: tuple[str, ...],
        active_moduletypes: frozenset[int],
        depth: int,
        mode: _ExpansionMode,
    ) -> None:
        current = _with_record_mode(runtime, mode)
        if mode is _ExpansionMode.SUBJECT and self._subject_instances >= self._budget.max_instances:
            self._add_limit(
                current, path=path, kind="instances", detail=f"instance count exceeds {self._budget.max_instances}"
            )
            return
        mappings = scope_mappings(
            child.parametermappings,
            child.moduleparameters,
            declaring_module=".".join(path),
            caller_module=".".join(runtime.scope.module_path),
        )
        bindings = (
            self._parameter_bindings(
                current,
                path=path,
                mappings=child.parametermappings,
                storages=mappings,
                caller_scope=runtime.scope,
                caller_graph=runtime.graph,
            )
            if mode is not _ExpansionMode.DISCOVERY
            else ()
        )
        if mode is not _ExpansionMode.DISCOVERY:
            self._add_instance(
                current,
                path=path,
                parent_path=path[:-1],
                kind=StorageInstanceKind.FRAME,
                name=child.header.name,
                parameter_bindings=bindings,
                span=child.header.declaration_span,
            )
        frame_scope = Scope(
            parent=runtime.scope,
            owner=runtime.scope.owner,
            module_path=path,
            kind=ScopeKind.FRAME,
            declarations=scope_declarations(child.moduleparameters, child.localvariables),
            mappings=mappings,
            parameters=scope_parameter_names(child.moduleparameters),
            sequence_declarations=runtime.scope.sequence_declarations,
        )
        frame_runtime = _RuntimeScope(
            scope=frame_scope,
            graph=runtime.graph,
            ast_unit=runtime.ast_unit,
            runtime_unit=runtime.runtime_unit,
            inside_moduletype=runtime.inside_moduletype,
            record_mode=mode,
        )
        self._capture_scope(frame_runtime, path)
        if mode is not _ExpansionMode.DISCOVERY:
            self._process_declarations(frame_runtime, caller_scope=runtime.scope)
        if mode is _ExpansionMode.SUBJECT:
            self._collect_code(frame_runtime, child.modulecode, path)
        self._enqueue_submodules(
            frame_runtime,
            child.submodules,
            path_prefix=path,
            active_moduletypes=active_moduletypes,
            depth=depth + 1,
        )

    def _process_single_module(
        self,
        runtime: _RuntimeScope,
        child: SingleModule,
        *,
        path: tuple[str, ...],
        active_moduletypes: frozenset[int],
        depth: int,
        mode: _ExpansionMode,
    ) -> None:
        current = _with_record_mode(runtime, mode)
        if mode is _ExpansionMode.SUBJECT and self._subject_instances >= self._budget.max_instances:
            self._add_limit(
                current, path=path, kind="instances", detail=f"instance count exceeds {self._budget.max_instances}"
            )
            return
        mappings = scope_mappings(
            child.parametermappings,
            child.moduleparameters,
            declaring_module=".".join(path),
            caller_module=".".join(runtime.scope.module_path),
        )
        generated = collect_container_sequence_declarations(child)
        scope = Scope(
            parent=runtime.scope,
            owner=runtime.scope.owner,
            module_path=path,
            kind=ScopeKind.SINGLE_MODULE,
            declarations=scope_declarations(
                child.moduleparameters,
                child.localvariables,
                scope_generated_variables(generated),
            ),
            mappings=mappings,
            parameters=scope_parameter_names(child.moduleparameters),
            sequence_declarations=scope_sequence_map(generated),
        )
        child_runtime = _RuntimeScope(
            scope=scope,
            graph=runtime.graph,
            ast_unit=runtime.ast_unit,
            runtime_unit=runtime.runtime_unit,
            inside_moduletype=runtime.inside_moduletype,
            record_mode=mode,
        )
        self._capture_scope(child_runtime, path)
        bindings = (
            self._parameter_bindings(
                current,
                path=path,
                mappings=child.parametermappings,
                storages=mappings,
                caller_scope=runtime.scope,
                caller_graph=runtime.graph,
            )
            if mode is not _ExpansionMode.DISCOVERY
            else ()
        )
        if mode is not _ExpansionMode.DISCOVERY:
            self._add_instance(
                current,
                path=path,
                parent_path=path[:-1],
                kind=StorageInstanceKind.MODULE,
                name=child.header.name,
                parameter_bindings=bindings,
                span=child.header.declaration_span,
            )
        if mode is not _ExpansionMode.DISCOVERY:
            self._process_declarations(child_runtime)
        if mode is _ExpansionMode.SUBJECT:
            self._collect_code(child_runtime, child.modulecode, path)
        self._enqueue_submodules(
            child_runtime,
            child.submodules,
            path_prefix=path,
            active_moduletypes=active_moduletypes,
            depth=depth + 1,
        )

    def _process_instance(
        self,
        runtime: _RuntimeScope,
        child: ModuleTypeInstance,
        *,
        path: tuple[str, ...],
        active_moduletypes: frozenset[int],
        depth: int,
        mode: _ExpansionMode,
    ) -> None:
        current = _with_record_mode(runtime, mode)
        if mode is _ExpansionMode.SUBJECT and self._subject_instances >= self._budget.max_instances:
            self._add_limit(
                current, path=path, kind="instances", detail=f"instance count exceeds {self._budget.max_instances}"
            )
            return
        selection = self._moduletype_resolver.select(
            runtime.ast_unit.mapping_key,
            child.moduletype_name,
            namespace=DefinitionNamespace.MODULETYPE,
        )
        if not selection.found or selection.definition is None:
            status = (
                StorageInstanceStatus.PRIVATE_MODULE_TYPE
                if selection.is_private
                else StorageInstanceStatus.UNKNOWN_MODULE_TYPE
            )
            reason = (
                StorageUnresolvedReason.PRIVATE_MODULE_TYPE
                if selection.is_private
                else StorageUnresolvedReason.UNKNOWN_MODULE_TYPE
            )
            if mode is not _ExpansionMode.DISCOVERY:
                self._add_instance(
                    current,
                    path=path,
                    parent_path=path[:-1],
                    kind=StorageInstanceKind.MODULE_TYPE,
                    name=child.header.name,
                    moduletype_name=child.moduletype_name,
                    status=status,
                    unresolved_reason=reason,
                    span=child.header.declaration_span,
                )
            self._add_unresolved(
                current,
                path=path,
                kind="module-instance",
                reason=reason,
                detail=f"module type {child.moduletype_name!r} is not available",
                span=child.header.declaration_span,
            )
            return
        moduletype = selection.definition
        moduletype_key = None
        if self._definition_key_for_node is not None:
            moduletype_key = self._definition_key_for_node.get(id(moduletype))
        if mode is not _ExpansionMode.SUBJECT:
            self._register_moduletype_scope(path, moduletype_key)
            updated = self._scope_mode(path)
            if updated is not mode:
                mode = updated
                current = _with_record_mode(runtime, mode)
                if mode is _ExpansionMode.SUBJECT and self._subject_instances >= self._budget.max_instances:
                    self._add_limit(
                        current,
                        path=path,
                        kind="instances",
                        detail=f"instance count exceeds {self._budget.max_instances}",
                    )
                    return
        if id(moduletype) in active_moduletypes:
            if mode is not _ExpansionMode.DISCOVERY:
                self._add_instance(
                    current,
                    path=path,
                    parent_path=path[:-1],
                    kind=StorageInstanceKind.MODULE_TYPE,
                    name=child.header.name,
                    moduletype_name=moduletype.name,
                    moduletype_owner=selection.owner,
                    status=StorageInstanceStatus.MODULE_TYPE_CYCLE,
                    unresolved_reason=StorageUnresolvedReason.MODULE_TYPE_CYCLE,
                    span=child.header.declaration_span,
                )
            self._add_unresolved(
                current,
                path=path,
                kind="module-instance",
                reason=StorageUnresolvedReason.MODULE_TYPE_CYCLE,
                detail=f"module type {moduletype.name!r} instantiates itself",
                span=child.header.declaration_span,
            )
            return
        ast_unit = self._units_by_mapping.get(selection.owner or runtime.ast_unit.mapping_key, runtime.ast_unit)
        mappings = scope_mappings(
            child.parametermappings,
            moduletype.moduleparameters,
            declaring_module=".".join(path),
            caller_module=".".join(runtime.scope.module_path),
        )
        generated = collect_container_sequence_declarations(moduletype)
        scope = Scope(
            parent=runtime.scope,
            owner=runtime.runtime_unit.unit_key,
            module_path=path,
            kind=ScopeKind.MODULE_TYPE_INSTANCE,
            declarations=scope_declarations(
                moduletype.moduleparameters,
                moduletype.localvariables,
                scope_generated_variables(generated),
            ),
            mappings=mappings,
            parameters=scope_parameter_names(moduletype.moduleparameters),
            sequence_declarations=scope_sequence_map(generated),
        )
        bindings = (
            self._parameter_bindings(
                current,
                path=path,
                mappings=child.parametermappings,
                storages=mappings,
                caller_scope=runtime.scope,
                caller_graph=runtime.graph,
            )
            if mode is not _ExpansionMode.DISCOVERY
            else ()
        )
        if mode is not _ExpansionMode.DISCOVERY:
            self._add_instance(
                current,
                path=path,
                parent_path=path[:-1],
                kind=StorageInstanceKind.MODULE_TYPE,
                name=child.header.name,
                moduletype_name=moduletype.name,
                moduletype_key=moduletype_key,
                moduletype_owner=selection.owner,
                parameter_bindings=bindings,
                span=child.header.declaration_span,
            )
        instance_graph = ast_unit.type_graph
        if ast_unit.mapping_key != runtime.runtime_unit.mapping_key:
            instance_graph = instance_graph.with_context_owners((_runtime_owner_key(runtime.runtime_unit.mapping_key),))
        instance_runtime = _RuntimeScope(
            scope=scope,
            graph=instance_graph,
            ast_unit=ast_unit,
            runtime_unit=runtime.runtime_unit,
            inside_moduletype=True,
            record_mode=mode,
        )
        self._capture_scope(instance_runtime, path)
        if mode is not _ExpansionMode.DISCOVERY:
            self._process_declarations(instance_runtime)
        if mode is _ExpansionMode.SUBJECT:
            self._collect_code(instance_runtime, moduletype.modulecode, path)
        self._enqueue_submodules(
            instance_runtime,
            moduletype.submodules,
            path_prefix=path,
            active_moduletypes=active_moduletypes | {id(moduletype)},
            depth=depth + 1,
        )

    def _collect_code(
        self,
        runtime: _RuntimeScope,
        modulecode: ModuleCode | None,
        path: tuple[str, ...],
    ) -> None:
        if not runtime.inside_moduletype or modulecode is None:
            return
        if len(self._code_blocks) >= self._budget.max_code_blocks:
            self._add_limit(
                runtime,
                path=path,
                kind="code-blocks",
                detail=f"code block count exceeds {self._budget.max_code_blocks}",
            )
            return
        self._code_blocks.append(
            ExpandedCodeBlock(
                owner=runtime.runtime_unit.unit_key,
                module_path=path,
                modulecode=modulecode,
            )
        )
        nodes = self._walked_code.get(id(modulecode))
        if nodes is None:
            collected: list[FuncCall | Assignment] = []
            for event in walk(modulecode):
                node = event.node
                if isinstance(node, (FuncCall, Assignment)):
                    collected.append(node)
            nodes = tuple(collected)
            self._walked_code[id(modulecode)] = nodes
        for node in nodes:
            if isinstance(node, FuncCall):
                if len(self._calls) >= self._budget.max_calls:
                    self._add_limit(
                        runtime,
                        path=path,
                        kind="calls",
                        detail=f"call occurrence count exceeds {self._budget.max_calls}",
                    )
                    return
                self._calls.append(
                    ExpandedCallOccurrence(
                        instance_path=path,
                        module_path=path,
                        call=node,
                        scope=runtime.scope,
                        type_graph=runtime.graph,
                        runtime_unit=runtime.runtime_unit,
                        ast_unit=runtime.ast_unit,
                        inside_moduletype=True,
                    )
                )
            else:
                if len(self._assignments) >= self._budget.max_assignments:
                    self._add_limit(
                        runtime,
                        path=path,
                        kind="assignments",
                        detail=f"assignment occurrence count exceeds {self._budget.max_assignments}",
                    )
                    return
                self._assignments.append(
                    ExpandedAssignmentOccurrence(
                        instance_path=path,
                        module_path=path,
                        assignment=node,
                        scope=runtime.scope,
                        type_graph=runtime.graph,
                        runtime_unit=runtime.runtime_unit,
                        ast_unit=runtime.ast_unit,
                    )
                )

    def _process_declarations(
        self,
        runtime: _RuntimeScope,
        *,
        caller_scope: Scope | None = None,
    ) -> None:
        for variable in runtime.scope.declarations.values():
            self._process_variable_declaration(runtime, variable, caller_scope=caller_scope)

    def _resolve_frame_variable(
        self,
        runtime: _RuntimeScope,
        variable: Variable,
        caller_scope: Scope | None,
    ) -> ResolvedVariableStorage:
        key = fold_identifier(variable.name)
        if key in runtime.scope.parameters:
            for item in runtime.scope.mappings:
                if not isinstance(item, MappingStorage):
                    continue
                if not item.selected:
                    continue
                if item.target_key != key:
                    continue
                source_scope = caller_scope if caller_scope is not None else runtime.scope.parent
                if source_scope is None:
                    source_scope = runtime.scope
                binding = resolve_source_binding(item, source_scope, None, runtime.graph)
                return ResolvedVariableStorage(
                    status=binding.status,
                    reason=binding.reason,
                    identity=binding.source_storage,
                    datatype=binding.source_datatype,
                    const=binding.source_const,
                    state=binding.source_state,
                    writable=binding.writable,
                    alias_chain=binding.alias_chain,
                    field_offset=binding.field_offset,
                    source_name=binding.source_name,
                    literal_value=binding.literal_value,
                )
        identity = StorageIdentity(
            owner=runtime.scope.owner,
            module_path=runtime.scope.module_path,
            folded_segments=(key,),
            field_offset=FieldPath(),
        )
        return ResolvedVariableStorage(
            status=BindingStatus.RESOLVED,
            reason=BindingReason.NONE,
            identity=identity,
            datatype=variable.datatype,
            const=bool(variable.const),
            state=variable.state,
            writable=not bool(variable.const),
            alias_chain=(),
            field_offset=FieldPath(),
            source_name=variable.name,
        )

    def _process_variable_declaration(
        self,
        runtime: _RuntimeScope,
        variable: Variable,
        *,
        caller_scope: Scope | None = None,
    ) -> None:
        if runtime.scope.kind is ScopeKind.FRAME:
            resolved = self._resolve_frame_variable(runtime, variable, caller_scope)
        else:
            resolved = resolve_variable_storage(variable.name, runtime.scope, None, runtime.graph)
        if resolved.identity is None:
            if resolved.literal_value is not None:
                return
            self._add_unresolved(
                runtime,
                path=(*runtime.scope.module_path, variable.name),
                kind="variable",
                reason=_unresolved_reason(resolved.reason),
                detail=f"{resolved.status.value}: {resolved.reason.value}",
                span=variable.declaration_span,
            )
            return
        if resolved.datatype is None:
            self._add_unresolved(
                runtime,
                path=(*runtime.scope.module_path, variable.name),
                kind="variable",
                reason=StorageUnresolvedReason.UNKNOWN_DATATYPE,
                detail=f"storage {variable.name!r} has no resolved datatype",
                span=variable.declaration_span,
            )
            return
        base_modifiers = _variable_modifiers(variable)
        definition_key = self._variable_definition_key(runtime, variable)
        root_owner: OwnerKey | None = None
        if runtime.ast_unit.mapping_key != runtime.runtime_unit.mapping_key:
            if fold_identifier(variable.name) in runtime.scope.parameters:
                root_owner = runtime.graph.owner_key_for_unit(runtime.runtime_unit.mapping_key)
            else:
                root_owner = runtime.graph.owner_key_for_unit(runtime.ast_unit.mapping_key)
        self._expand_storage(
            runtime,
            identity=resolved.identity,
            current_type=resolved.datatype,
            qualified_path=(*runtime.scope.module_path, variable.name),
            module_path=runtime.scope.module_path,
            variable_path=(variable.name,),
            field_path=(),
            modifiers=base_modifiers,
            const=resolved.const or bool(variable.const),
            state=_merge_optional_state(resolved.state, variable.state),
            definition_key=definition_key,
            owner=root_owner,
        )

    def _expand_storage(
        self,
        runtime: _RuntimeScope,
        *,
        identity: StorageIdentity,
        current_type: ScalarDatatype | str,
        qualified_path: tuple[str, ...],
        module_path: tuple[str, ...],
        variable_path: tuple[str, ...],
        field_path: tuple[str, ...],
        modifiers: tuple[str, ...],
        const: bool,
        state: bool | None,
        definition_key: str | None,
        owner: OwnerKey | None,
    ) -> None:
        expansion = expand_leaf_paths_for_key(
            runtime.graph,
            current_type,
            owner_key=owner,
            options=LeafExpansionOptions(max_depth=self._budget.max_depth, emit_terminal_paths=True),
        )
        limit_paths = {issue.path for issue in expansion.issues if issue.cause is OutcomeReason.BUDGET_LIMIT}
        for leaf in expansion.leaves:
            if leaf.path in limit_paths:
                continue
            datatype = leaf.datatype.value if isinstance(leaf.datatype, ScalarDatatype) else str(leaf.datatype)
            if leaf.path:
                leaf_modifiers = _merge_modifiers(modifiers, leaf.modifiers)
                leaf_const = const or leaf.const
                leaf_state = leaf.state
                if leaf.declaration is not None and self._definition_key_for_node is not None:
                    leaf_definition_key = self._definition_key_for_node.get(id(leaf.declaration))
                else:
                    leaf_definition_key = None
            else:
                leaf_modifiers = modifiers
                leaf_const = const
                leaf_state = state
                leaf_definition_key = definition_key
            if not self._record_location(
                runtime,
                identity=identity.append_fields(tuple(fold_identifier(segment) for segment in leaf.path)),
                qualified_path=(*qualified_path, *leaf.path),
                module_path=module_path,
                variable_path=(*variable_path, *leaf.path),
                field_path=(*field_path, *leaf.path),
                datatype=datatype,
                modifiers=leaf_modifiers,
                const=leaf_const,
                state=leaf_state,
                definition_key=leaf_definition_key,
            ):
                break
        for issue in expansion.issues:
            issue_path = (*qualified_path, *issue.path)
            if issue.cause is OutcomeReason.BUDGET_LIMIT:
                self._add_limit(
                    runtime,
                    path=issue_path,
                    kind="depth",
                    detail=f"storage expansion depth exceeds {self._budget.max_depth}",
                )
                continue
            reason, detail = _storage_issue_detail(issue.kind, issue.record, issue.detail)
            self._add_unresolved(
                runtime,
                path=issue_path,
                kind="field",
                reason=reason,
                detail=detail,
                span=None,
            )

    def _record_location(
        self,
        runtime: _RuntimeScope,
        *,
        identity: StorageIdentity,
        qualified_path: tuple[str, ...],
        module_path: tuple[str, ...],
        variable_path: tuple[str, ...],
        field_path: tuple[str, ...],
        datatype: str,
        modifiers: tuple[str, ...],
        const: bool,
        state: bool | None,
        definition_key: str | None,
    ) -> bool:
        existing = self._locations.get(identity)
        if existing is None:
            if runtime.record_mode is _ExpansionMode.SUBJECT:
                if self._subject_locations >= self._budget.max_locations:
                    self._add_limit(
                        runtime,
                        path=qualified_path,
                        kind="locations",
                        detail=f"storage location count exceeds {self._budget.max_locations}",
                    )
                    return False
                self._subject_locations += 1
            self._locations[identity] = _LocationAccumulator(
                unit=runtime.runtime_unit.unit_key,
                program=runtime.runtime_unit.program.name,
                library=(
                    runtime.runtime_unit.program.library
                    if runtime.runtime_unit.program.library is not None
                    else runtime.runtime_unit.program.code.origin_lib
                ),
                storage=identity,
                qualified_path=qualified_path,
                module_path=module_path,
                variable_path=variable_path,
                field_path=field_path,
                datatype=datatype,
                modifiers=modifiers,
                const=const,
                state=state,
                definition_key=definition_key,
            )
            return True
        if qualified_path != existing.qualified_path and qualified_path not in existing.alias_paths:
            existing.alias_paths.append(qualified_path)
        existing.modifiers = _merge_modifiers(existing.modifiers, modifiers)
        existing.const = existing.const or const
        existing.state = _merge_optional_state(existing.state, state)
        if existing.datatype != datatype:
            existing.datatype = _merge_storage_datatype(existing.datatype, datatype)
        if existing.definition_key is None and definition_key is not None:
            existing.definition_key = definition_key
        return True

    def _parameter_bindings(
        self,
        runtime: _RuntimeScope,
        *,
        path: tuple[str, ...],
        mappings: Sequence[ParameterMapping],
        storages: Sequence[MappingStorage],
        caller_scope: Scope,
        caller_graph: TypeGraph,
    ) -> tuple[ResolvedParameterBinding, ...]:
        facts: list[ResolvedParameterBinding] = []
        for storage in storages:
            if not storage.selected:
                continue
            binding = resolve_source_binding(storage, caller_scope, None, caller_graph)
            formal_datatype = None if storage.target is None else format_datatype(storage.target.datatype)
            span = _mapping_span(mappings, storage.occurrence_index)
            facts.append(
                ResolvedParameterBinding(
                    instance_path=path,
                    formal_name=storage.target_name,
                    formal_datatype=formal_datatype,
                    position=storage.occurrence_index + 1,
                    source_kind=storage.source_kind,
                    source_text=_mapping_source_text(storage),
                    source_storage=binding.source_storage,
                    source_datatype=(
                        None if binding.effective_datatype is None else format_datatype(binding.effective_datatype)
                    ),
                    literal_value=binding.literal_value,
                    status=binding.status,
                    reason=binding.reason,
                    alias_depth=len(binding.alias_chain),
                )
            )
            if not binding.resolved:
                self._add_unresolved(
                    runtime,
                    path=(*path, storage.target_name),
                    kind="parameter",
                    reason=StorageUnresolvedReason.PARAMETER_UNRESOLVED,
                    detail=f"parameter mapping {storage.target_name!r}: {binding.status.value} ({binding.reason.value})",
                    span=span,
                )
        return tuple(facts)

    def _variable_definition_key(self, runtime: _RuntimeScope, variable: Variable) -> str | None:
        if self._definition_key_for_node is not None:
            found = self._definition_key_for_node.get(id(variable))
            if found is not None:
                return found
        if self._definition_key_for_location is None:
            return None
        if runtime.ast_unit.unit_key != runtime.runtime_unit.unit_key:
            return None
        return self._definition_key_for_location(
            runtime.ast_unit.unit_key,
            runtime.scope.module_path,
            variable.name,
        )


def _runtime_owner_key(mapping_key: str) -> OwnerKey:
    return ("unit", mapping_key, None)


def _storage_issue_detail(
    kind: LeafIssueKind,
    record: str | None,
    detail: str | None,
) -> tuple[StorageUnresolvedReason, str | None]:
    if kind is LeafIssueKind.CYCLE:
        return StorageUnresolvedReason.RECORD_CYCLE, f"record cycle through {record!r}"
    if kind in {LeafIssueKind.UNKNOWN_RECORD, LeafIssueKind.AMBIGUOUS_RECORD}:
        return StorageUnresolvedReason.UNKNOWN_DATATYPE, f"unknown record datatype {record}"
    if kind is LeafIssueKind.UNKNOWN_FIELD:
        return StorageUnresolvedReason.UNKNOWN_FIELD, detail
    return StorageUnresolvedReason.UNMODELED_RECORD, f"record shape for {record!r} is not modelled"


def _merge_optional_state(left: bool | None, right: bool | None) -> bool | None:
    if left is True or right is True:
        return True
    if left is False and right is False:
        return False
    return None


def _merge_storage_datatype(left: str, right: str) -> str:
    normalized_left = normalize_builtin_datatype(left)
    normalized_right = normalize_builtin_datatype(right)
    if is_anytype_datatype(normalized_left):
        return right
    if is_anytype_datatype(normalized_right):
        return left
    return left


def _unresolved_reason(reason: BindingReason) -> StorageUnresolvedReason:
    if reason is BindingReason.UNKNOWN_DATATYPE:
        return StorageUnresolvedReason.UNKNOWN_DATATYPE
    if reason in {BindingReason.FIELD_UNKNOWN, BindingReason.FIELD_UNRESOLVED}:
        return StorageUnresolvedReason.UNKNOWN_FIELD
    return StorageUnresolvedReason.SOURCE_UNRESOLVED


_variable_modifiers = derive_variable_modifiers
_field_modifiers = derive_field_modifiers


def _merge_modifiers(base: tuple[str, ...], extra: tuple[str, ...]) -> tuple[str, ...]:
    return merge_modifier_tuples(base, extra)


def _mapping_source_text(storage: MappingStorage) -> str | None:
    if storage.source_kind is MappingSourceKind.LITERAL:
        return repr(storage.source_literal)
    if not storage.source_segments:
        return None
    text = ".".join(segment.spelling for segment in storage.source_segments)
    if storage.source_kind is MappingSourceKind.GLOBAL:
        return f"GLOBAL {text}"
    return text


def _mapping_span(mappings: Sequence[ParameterMapping], index: int) -> SourceSpan | None:
    if not 0 <= index < len(mappings):
        return None
    return mappings[index].span


def storage_expansion_runtime(expansion: StorageExpansion) -> StorageExpansionRuntime | None:
    """Return the scope snapshots and declaration hooks captured during expansion."""
    return expansion.scope_runtime()


def build_storage_expansion(
    units: Sequence[StorageUnitInput],
    *,
    moduletype_resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_location: Callable[[str, tuple[str, ...], str], str | None] | None = None,
    definition_key_for_node: Mapping[int, str] | None = None,
    targets: Sequence[str] | None = None,
    budget: StorageBudget | None = None,
    scope: StorageExpansionScope | None = None,
) -> StorageExpansion:
    """Build the expanded storage inventory and runtime code occurrences.

    ``targets`` restricts root expansion to the named units (by unit key or
    mapping key) while keeping every supplied unit available for module-type
    resolution. ``None`` expands every unit. ``budget`` bounds the whole call.
    ``scope`` limits recording and budget accounting to one subject subtree.
    """
    builder = _InventoryBuilder(
        units,
        moduletype_resolver=moduletype_resolver,
        definition_key_for_location=definition_key_for_location,
        definition_key_for_node=definition_key_for_node,
        targets=targets,
        budget=budget,
        scope=scope,
    )
    return builder.build()


def build_storage_inventory(
    units: Sequence[StorageUnitInput],
    *,
    moduletype_resolver: DefinitionResolver[ModuleTypeDef],
    definition_key_for_location: Callable[[str, tuple[str, ...], str], str | None] | None = None,
    definition_key_for_node: Mapping[int, str] | None = None,
    targets: Sequence[str] | None = None,
    budget: StorageBudget | None = None,
) -> StorageInventory:
    """Build the expanded storage inventory for *units*.

    ``mapping_key`` names each unit in the resolvers' key space while
    ``unit_key`` names its project identity. ``definition_key_for_location``
    and ``definition_key_for_node`` optionally connect expanded locations back
    to resolved declaration keys. ``targets`` and ``budget`` have the same
    meaning as in :func:`build_storage_expansion`.
    """
    return build_storage_expansion(
        units,
        moduletype_resolver=moduletype_resolver,
        definition_key_for_location=definition_key_for_location,
        definition_key_for_node=definition_key_for_node,
        targets=targets,
        budget=budget,
    ).inventory
