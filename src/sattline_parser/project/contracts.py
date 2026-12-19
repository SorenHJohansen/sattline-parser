"""Policy-free per-module contract summaries for loaded projects.

A contract summarizes one module definition or one concrete module instance:
its formals and their body read/write evidence, declared locals and globals,
resolved and unresolved parameter mappings, child-instance effects mapped back
to caller storage and calls, and every expansion limit or unresolved reason.

The projection reuses the resolved :class:`ProjectIndex` families: the public
record graph, lexical scope graph, storage expansion, access facts, module and
instantiation graphs, instance-aware calls, and the shared outcome model. It
never walks the AST, remaps records, or rebuilds scopes, and carries no
severity, rule, finding, or policy verdict.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from sattline_parser._json_data import to_jsonable
from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import ScalarDatatype, SourceSpan, Variable
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeReason,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.semantics import (
    LexicalScope,
    MappingSourceKind,
    RecordGraph,
    ScopeDeclaration,
    ScopeMapping,
)

from .index import ProjectIndex
from .instantiation import ModuleInstantiationNode
from .introspection import (
    AccessMode,
    AccessRole,
    CallArgumentFact,
    ModuleNode,
    ModuleNodeKind,
    ModuleTree,
    ResolvedAccess,
    ResolvedCall,
    ResolvedDefinition,
    SymbolKind,
)
from .outcome_adapters import (
    adapt_expanded_module_instance,
    adapt_resolved_call,
    adapt_resolved_parameter_binding,
    adapt_storage_unresolved_fact,
)
from .project import SattLineProject
from .storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageBudget,
    StorageExpansion,
    StorageInstanceKind,
    StorageLocation,
    StorageUnresolvedReason,
)

__all__ = [
    "ContractAccessStatus",
    "ContractBinding",
    "ContractCall",
    "ContractCallArgument",
    "ContractChildInstance",
    "ContractDirection",
    "ContractFormal",
    "ContractMapping",
    "ContractOptionError",
    "ContractQueryError",
    "ContractUnresolved",
    "ContractVariable",
    "ModuleContract",
    "module_contract",
]

_PATH_SEGMENT_RE = re.compile(r"\s*((?:TypeDef:)?'[^'\r\n]+'(?:#\d+)?|[^./\\]+)", re.IGNORECASE)
_DEFINITION_NODE_KINDS = frozenset(
    {
        ModuleNodeKind.ROOT,
        ModuleNodeKind.MODULE,
        ModuleNodeKind.FRAME,
        ModuleNodeKind.MODULE_TYPE,
    }
)


class ContractOptionError(ValueError):
    """An invalid contract option combination or selector."""


class ContractQueryError(ValueError):
    """A contract query named an unknown unit, module, instance, or formal."""


class ContractSubjectKind(StrEnum):
    """Whether a contract summarizes a definition or a concrete instance."""

    DEFINITION = "definition"
    INSTANCE = "instance"


class ContractAccessStatus(StrEnum):
    """Body read/write evidence for one declaration.

    ``NO_EVIDENCE`` means no access fact was recorded; it is not a claim that
    the declaration is never read or never written. ``UNPROVEN`` means access
    evidence exists but could not be resolved to this declaration.
    """

    READ = "read"
    WRITE = "write"
    READ_WRITE = "read-write"
    UNPROVEN = "unproven"
    NO_EVIDENCE = "no-evidence"


class ContractDirection(StrEnum):
    """Formal direction derived from body read/write evidence."""

    INPUT = "input"
    OUTPUT = "output"
    INOUT = "inout"
    UNPROVEN = "unproven"


_DIRECTIONS: dict[ContractAccessStatus, ContractDirection] = {
    ContractAccessStatus.READ: ContractDirection.INPUT,
    ContractAccessStatus.WRITE: ContractDirection.OUTPUT,
    ContractAccessStatus.READ_WRITE: ContractDirection.INOUT,
    ContractAccessStatus.UNPROVEN: ContractDirection.UNPROVEN,
    ContractAccessStatus.NO_EVIDENCE: ContractDirection.UNPROVEN,
}


@dataclass(frozen=True, slots=True)
class ContractFormal:
    """One formal parameter with body evidence and binding status."""

    name: str
    datatype: str | None
    direction: ContractDirection
    access: ContractAccessStatus
    initializer: InitValue | None
    has_default: bool
    const: bool | None
    state: bool | None
    modifiers: tuple[str, ...]
    span: SourceSpan | None
    generated: bool
    owner: str | None
    definition_key: str | None
    record_shape: str | None
    binding: ResolutionOutcome


@dataclass(frozen=True, slots=True)
class ContractVariable:
    """One declared local or global variable with its access evidence."""

    name: str
    datatype: str | None
    is_global: bool
    access: ContractAccessStatus
    initializer: InitValue | None
    has_default: bool
    const: bool | None
    state: bool | None
    opsave: bool
    modifiers: tuple[str, ...]
    span: SourceSpan | None
    generated: bool
    owner: str | None
    definition_key: str | None
    record_shape: str | None


@dataclass(frozen=True, slots=True)
class ContractMapping:
    """One parameter mapping entry, selected or inactive."""

    target_name: str
    formal_name: str | None
    occurrence_index: int
    selected: bool
    extra: bool
    formals_known: bool
    source_kind: MappingSourceKind
    source_path: tuple[str, ...]
    source_literal: InitValue | None
    literal_value: InitValue | None
    target_datatype: str | None
    declaring_module: str
    caller_module: str
    field_offset: tuple[str, ...]
    source_text: str | None
    outcome: ResolutionOutcome
    source_storage: OutcomeStorage | None
    alias_paths: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class ContractBinding:
    """One concrete child-instance parameter binding mapped to caller storage."""

    formal_name: str
    formal_datatype: str | None
    position: int
    source_kind: MappingSourceKind
    source_text: str | None
    source_storage: OutcomeStorage | None
    source_datatype: str | None
    literal_value: InitValue | None
    alias_depth: int
    alias_paths: tuple[tuple[str, ...], ...]
    outcome: ResolutionOutcome


@dataclass(frozen=True, slots=True)
class ContractCallArgument:
    """One specialized call argument, with its caller reference key."""

    position: int
    kind: str
    datatype: str | None
    direction: str | None
    literal: InitValue | None
    reference_key: str | None
    text: str | None
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class ContractCall:
    """One child-instance call specialized back to caller storage."""

    name: str
    target: str | None
    call_kind: str
    owner: str
    program: str
    file: str | None
    library: str | None
    source: str
    module_path: tuple[str, ...]
    instance_path: tuple[str, ...]
    span: SourceSpan | None
    outcome: ResolutionOutcome
    arguments: tuple[ContractCallArgument, ...]


@dataclass(frozen=True, slots=True)
class ContractChildInstance:
    """One direct child instance and its effects mapped back to this module."""

    owner: str | None
    path: tuple[str, ...]
    name: str
    kind: str
    moduletype_name: str | None
    moduletype_owner: str | None
    span: SourceSpan | None
    outcome: ResolutionOutcome
    bindings: tuple[ContractBinding, ...]
    calls: tuple[ContractCall, ...]


@dataclass(frozen=True, slots=True)
class ContractUnresolved:
    """One explicit expansion gap or budget limit in the summary."""

    kind: str
    path: tuple[str, ...]
    owner: str | None
    program: str | None
    outcome: ResolutionOutcome
    detail: str | None
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class ModuleContract:
    """The policy-free contract of one module definition or instance."""

    subject_kind: ContractSubjectKind
    subject_name: str
    unit: str
    program: str
    library: str | None
    source: str | None
    file: str | None
    module_path: tuple[str, ...]
    scope_path: tuple[str, ...]
    instance_path: tuple[str, ...] | None
    module_kind: str
    definition_key: str | None
    moduletype_name: str | None
    moduletype_owner: str | None
    span: SourceSpan | None
    outcome: ResolutionOutcome
    formals: tuple[ContractFormal, ...]
    variables: tuple[ContractVariable, ...]
    mappings: tuple[ContractMapping, ...]
    children: tuple[ContractChildInstance, ...]
    unresolved: tuple[ContractUnresolved, ...]
    budget_exhausted: bool

    def to_json(self) -> JsonObject:
        """Return a JSON-friendly mapping of the contract."""
        return require_json_object(to_jsonable(self))

    def to_text(self) -> str:
        """Return a compact human-readable rendering of the contract."""
        label = ".".join(self.module_path)
        if self.instance_path is None:
            title = f"definition {label}"
        else:
            title = f"instance {'.'.join(self.instance_path)} [module={label}]"
        lines = [
            f"{title} [owner={self.unit}, source={self.source}, file={self.file}]",
            f"subject outcome={_outcome_text(self.outcome)}",
        ]
        for formal in self.formals:
            initializer = "none" if formal.initializer is None else repr(formal.initializer)
            lines.append(
                f"formal {formal.name}: {formal.datatype} direction={formal.direction.value} "
                f"access={formal.access.value} initializer={initializer} default={formal.has_default} "
                f"const={_bool_text(formal.const)} state={_bool_text(formal.state)} "
                f"binding={_outcome_text(formal.binding)}"
            )
        for variable in self.variables:
            initializer = "none" if variable.initializer is None else repr(variable.initializer)
            lines.append(
                f"variable {variable.name}: {variable.datatype} global={variable.is_global} "
                f"access={variable.access.value} modifiers={','.join(variable.modifiers) or '-'} "
                f"const={_bool_text(variable.const)} state={_bool_text(variable.state)} "
                f"opsave={variable.opsave} initializer={initializer}"
            )
        for mapping in self.mappings:
            storage = _storage_text(mapping.source_storage)
            aliases = ",".join(".".join(path) for path in mapping.alias_paths) or "-"
            lines.append(
                f"mapping {mapping.target_name} <= {mapping.source_text or '-'} "
                f"selected={mapping.selected} extra={mapping.extra} "
                f"outcome={_outcome_text(mapping.outcome)} storage={storage} aliases={aliases}"
            )
        for child in self.children:
            lines.append(
                f"child {'.'.join(child.path)} kind={child.kind} "
                f"moduletype={child.moduletype_name} outcome={_outcome_text(child.outcome)} "
                f"bindings={len(child.bindings)} calls={len(child.calls)}"
            )
            for binding in child.bindings:
                aliases = ",".join(".".join(path) for path in binding.alias_paths) or "-"
                lines.append(
                    f"  binding {binding.formal_name} {binding.source_text or '-'} "
                    f"outcome={_outcome_text(binding.outcome)} "
                    f"storage={_storage_text(binding.source_storage)} aliases={aliases}"
                )
            for call in child.calls:
                lines.append(f"  call {call.name} target={call.target or '-'} outcome={_outcome_text(call.outcome)}")
        for unresolved in self.unresolved:
            lines.append(
                f"unresolved {unresolved.kind} {'.'.join(unresolved.path) or '-'} "
                f"outcome={_outcome_text(unresolved.outcome)} detail={unresolved.detail or '-'}"
            )
        lines.append(f"budget_exhausted={self.budget_exhausted}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class _UnitInfo:
    unit_key: str
    program: str
    library: str | None
    source: str | None
    file: str | None
    tree: ModuleTree


@dataclass(frozen=True, slots=True)
class _ScopeContext:
    formals_scope: LexicalScope
    variables_scope: LexicalScope
    mapping_scope: LexicalScope
    owner_unit: str
    owner_library: str | None
    tree_module_path: tuple[str, ...]
    definition_key: str | None


def module_contract(
    project: SattLineProject | ProjectIndex,
    *,
    unit: str,
    module_path: str | Sequence[str] | None = None,
    instance_path: str | Sequence[str] | None = None,
    formal: str | None = None,
    budget: StorageBudget | None = None,
) -> ModuleContract:
    """Summarize one module definition or concrete module instance.

    Exactly one of ``module_path`` and ``instance_path`` selects the subject;
    when both are ``None`` the unit's root module definition is summarized.
    ``formal`` narrows formals, mappings, and child bindings to one declared
    formal name. Unknown units, subjects, or formals raise
    :class:`ContractQueryError`; an invalid option combination raises
    :class:`ContractOptionError`.
    """
    index = _split_project(project)
    if module_path is not None and instance_path is not None:
        raise ContractOptionError("module_path and instance_path cannot be combined")
    parsed_module = _parse_selector(module_path, label="module")
    parsed_instance = _parse_selector(instance_path, label="instance")
    info = _resolve_unit(index, unit)
    expansion = index.storage_expansion(info.unit_key, budget=budget)
    if parsed_instance is not None:
        contract = _instance_contract(index, info, expansion, parsed_instance, budget=budget)
    else:
        contract = _definition_contract(index, info, expansion, parsed_module)
    if formal is not None:
        contract = _filter_formal(contract, formal)
    return contract


def _split_project(project: object) -> ProjectIndex:
    if isinstance(project, SattLineProject):
        return project.index
    if isinstance(project, ProjectIndex):
        return project
    raise TypeError(f"expected SattLineProject or ProjectIndex, got {type(project).__name__}")


def _parse_selector(value: str | Sequence[str] | None, *, label: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str):
        parts = tuple(part.strip() for part in _PATH_SEGMENT_RE.findall(value) if part.strip())
    else:
        parts = tuple(part.strip() for part in value if part.strip())
    if not parts:
        raise ContractOptionError(f"{label} selector requires a path")
    return parts


def _folded_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold_identifier(segment) for segment in path)


def _path_has_prefix(path: Sequence[str], prefix: Sequence[str]) -> bool:
    if len(path) < len(prefix):
        return False
    return _folded_path(path[: len(prefix)]) == _folded_path(prefix)


def _scope_path_for_tree_path(path: Sequence[str]) -> tuple[str, ...]:
    for index, segment in enumerate(path):
        if segment.lower().startswith("typedef:"):
            return (segment.split(":", 1)[1], *path[index + 1 :])
    return tuple(path)


def _resolve_unit(index: ProjectIndex, unit: str) -> _UnitInfo:
    try:
        tree = index.module_tree(unit)
    except KeyError:
        raise ContractQueryError(f"program {unit!r} is not in the loaded graph") from None
    unit_key = tree.root.owner
    program_definition = next(
        definition for definition in index.definitions_for(unit_key) if definition.kind is SymbolKind.PROGRAM
    )
    return _UnitInfo(
        unit_key=unit_key,
        program=program_definition.program,
        library=program_definition.library,
        source=program_definition.source,
        file=program_definition.file,
        tree=tree,
    )


def _find_module_node(tree: ModuleTree, selector: tuple[str, ...]) -> ModuleNode | None:
    wanted = _folded_path(selector)
    for node in tree.nodes:
        if node.kind not in _DEFINITION_NODE_KINDS:
            continue
        if _folded_path(node.path) == wanted or _folded_path(_scope_path_for_tree_path(node.path)) == wanted:
            return node
    return None


def _definition_contract(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    selector: tuple[str, ...] | None,
) -> ModuleContract:
    if selector is None:
        node = info.tree.root
    else:
        node = _find_module_node(info.tree, selector)
        if node is None:
            raise ContractQueryError(f"module {'.'.join(selector)!r} is not in the loaded project")
    scope_path = _scope_path_for_tree_path(node.path)
    scope_resolution = index.scope_graph(info.unit_key).scope_at(scope_path)
    scope = scope_resolution.scope
    if scope is None:
        raise ContractQueryError(f"module {'.'.join(selector or node.path)!r} has no lexical scope")
    span = _definition_span(index, node, expansion, info.unit_key)
    outcome = ResolutionOutcome(
        kind=OutcomeKind.RESOLVED,
        reason=OutcomeReason.NONE,
        target=node.name,
        owner=info.unit_key,
        unit=info.program,
        library=info.library,
        path=node.path,
        span=span,
    )
    context = _ScopeContext(
        formals_scope=scope,
        variables_scope=scope,
        mapping_scope=scope,
        owner_unit=info.unit_key,
        owner_library=info.library,
        tree_module_path=node.path,
        definition_key=node.definition_key,
    )
    formals, variables, mappings = _declarations_and_mappings(
        index,
        info,
        expansion,
        context,
        instance=None,
        instance_path=None,
        scope_kind=scope.kind.value,
    )
    children = _definition_children(index, info, node)
    prefixes = _definition_unresolved_prefixes(info, expansion, node)
    unresolved = _unresolved_rows(expansion, prefixes)
    return ModuleContract(
        subject_kind=ContractSubjectKind.DEFINITION,
        subject_name=node.name,
        unit=info.unit_key,
        program=info.program,
        library=info.library,
        source=info.source,
        file=info.file,
        module_path=node.path,
        scope_path=context.variables_scope.module_path,
        instance_path=None,
        module_kind=scope.kind.value,
        definition_key=node.definition_key,
        moduletype_name=node.name if node.kind is ModuleNodeKind.MODULE_TYPE else None,
        moduletype_owner=info.unit_key if node.kind is ModuleNodeKind.MODULE_TYPE else None,
        span=span,
        outcome=outcome,
        formals=formals,
        variables=variables,
        mappings=mappings,
        children=children,
        unresolved=unresolved,
        budget_exhausted=expansion.budget_exhausted,
    )


def _require_definition(index: ProjectIndex, key: str | None) -> ResolvedDefinition:
    definition = None if key is None else index.definition(key)
    if definition is None:
        raise ContractQueryError(f"definition {key!r} is missing from the project index")
    return definition


def _require_variable(declaration: ScopeDeclaration) -> Variable:
    variable = declaration.declaration
    if variable is None:
        raise ContractQueryError(f"declaration {declaration.name!r} has no source variable")
    return variable


def _definition_span(
    index: ProjectIndex,
    node: ModuleNode,
    expansion: StorageExpansion,
    unit_key: str,
) -> SourceSpan | None:
    if node.definition_key is not None:
        return _require_definition(index, node.definition_key).span
    wanted = _folded_path(node.path)
    for instance in expansion.inventory.instances:
        if instance.unit == unit_key and _folded_path(instance.path) == wanted:
            return instance.span
    return None


def _instance_contract(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    selector: tuple[str, ...],
    *,
    budget: StorageBudget | None,
) -> ModuleContract:
    wanted = _folded_path(selector)
    instance = next(
        (
            item
            for item in expansion.inventory.instances
            if item.unit == info.unit_key and _folded_path(item.path) == wanted
        ),
        None,
    )
    if instance is None:
        raise ContractQueryError(f"instance {'.'.join(selector)!r} is not in the loaded project")
    context = _instance_context(index, info, expansion, instance)
    formals, variables, mappings = _declarations_and_mappings(
        index,
        info,
        expansion,
        context,
        instance=instance,
        instance_path=instance.path,
        scope_kind=context.mapping_scope.kind.value,
    )
    children = _instance_children(index, info, expansion, instance, budget=budget)
    unresolved = _unresolved_rows(expansion, (instance.path,))
    outcome = adapt_expanded_module_instance(instance, scope=context.mapping_scope.kind.value)
    return ModuleContract(
        subject_kind=ContractSubjectKind.INSTANCE,
        subject_name=instance.name,
        unit=info.unit_key,
        program=info.program,
        library=info.library,
        source=info.source,
        file=info.file,
        module_path=context.tree_module_path,
        scope_path=context.variables_scope.module_path,
        instance_path=instance.path,
        module_kind=context.mapping_scope.kind.value,
        definition_key=context.definition_key,
        moduletype_name=instance.moduletype_name,
        moduletype_owner=instance.moduletype_owner,
        span=instance.span,
        outcome=outcome,
        formals=formals,
        variables=variables,
        mappings=mappings,
        children=children,
        unresolved=unresolved,
        budget_exhausted=expansion.budget_exhausted,
    )


def _instance_context(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
) -> _ScopeContext:
    unit_graph = index.scope_graph(info.unit_key)
    direct_scope = unit_graph.scope_at(instance.path).scope
    if instance.kind is StorageInstanceKind.MODULE_TYPE:
        if direct_scope is not None:
            mapping_scope = direct_scope
            moduletype_def = index.definition(instance.moduletype_key) if instance.moduletype_key is not None else None
            if moduletype_def is not None:
                body_scope = index.scope_graph(moduletype_def.owner).scope_at((moduletype_def.name,)).scope
                if body_scope is None:
                    raise ContractQueryError(
                        f"module type {moduletype_def.name!r} has no lexical scope in unit {moduletype_def.owner!r}"
                    )
                return _ScopeContext(
                    formals_scope=direct_scope,
                    variables_scope=body_scope,
                    mapping_scope=mapping_scope,
                    owner_unit=moduletype_def.owner,
                    owner_library=moduletype_def.library,
                    tree_module_path=moduletype_def.module_path,
                    definition_key=moduletype_def.key,
                )
            return _ScopeContext(
                formals_scope=direct_scope,
                variables_scope=direct_scope,
                mapping_scope=mapping_scope,
                owner_unit=info.unit_key,
                owner_library=info.library,
                tree_module_path=instance.path,
                definition_key=None,
            )
        return _nested_instance_context(index, info, expansion, instance)

    if direct_scope is not None:
        return _ScopeContext(
            formals_scope=direct_scope,
            variables_scope=direct_scope,
            mapping_scope=direct_scope,
            owner_unit=info.unit_key,
            owner_library=info.library,
            tree_module_path=instance.path,
            definition_key=None,
        )
    return _nested_instance_context(index, info, expansion, instance)


def _nested_instance_context(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
) -> _ScopeContext:
    parent = _enclosing_moduletype(instance.path, expansion, info.unit_key)
    if parent is None:
        raise ContractQueryError(f"instance {'.'.join(instance.path)!r} has no lexical scope in unit {info.program!r}")
    parent_def = _require_definition(index, parent.moduletype_key)
    relative = instance.path[len(parent.path) :]
    declaration_path = (parent_def.name, *relative)
    declaration_scope = index.scope_graph(parent_def.owner).scope_at(declaration_path).scope
    if declaration_scope is None:
        raise ContractQueryError(
            f"instance {'.'.join(instance.path)!r} has no lexical scope in unit {parent_def.owner!r}"
        )
    tree_path = (*parent_def.module_path, *relative)
    if instance.kind is StorageInstanceKind.MODULE_TYPE:
        own_def = index.definition(instance.moduletype_key) if instance.moduletype_key is not None else None
        if own_def is not None:
            body_scope = index.scope_graph(own_def.owner).scope_at((own_def.name,)).scope
            if body_scope is None:
                raise ContractQueryError(f"module type {own_def.name!r} has no lexical scope in unit {own_def.owner!r}")
            return _ScopeContext(
                formals_scope=declaration_scope,
                variables_scope=body_scope,
                mapping_scope=declaration_scope,
                owner_unit=own_def.owner,
                owner_library=own_def.library,
                tree_module_path=own_def.module_path,
                definition_key=own_def.key,
            )
    return _ScopeContext(
        formals_scope=declaration_scope,
        variables_scope=declaration_scope,
        mapping_scope=declaration_scope,
        owner_unit=parent_def.owner,
        owner_library=parent_def.library,
        tree_module_path=tree_path,
        definition_key=None,
    )


def _enclosing_moduletype(
    path: Sequence[str],
    expansion: StorageExpansion,
    unit_key: str,
) -> ExpandedModuleInstance | None:
    matching = [
        candidate
        for candidate in expansion.inventory.instances
        if candidate.unit == unit_key
        and candidate.kind is StorageInstanceKind.MODULE_TYPE
        and len(candidate.path) < len(path)
        and _path_has_prefix(path, candidate.path)
    ]
    if not matching:
        return None
    return max(matching, key=lambda candidate: len(candidate.path))


def _declarations_and_mappings(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    context: _ScopeContext,
    *,
    instance: ExpandedModuleInstance | None,
    instance_path: tuple[str, ...] | None,
    scope_kind: str,
) -> tuple[tuple[ContractFormal, ...], tuple[ContractVariable, ...], tuple[ContractMapping, ...]]:
    definitions = _definition_map(index, context.owner_unit)
    accesses = index.accesses_for(context.owner_unit)
    graph = index.type_graph(context.owner_unit)
    locations = expansion.inventory.locations
    mappings = _mapping_rows(
        context.mapping_scope,
        instance=instance,
        unit_key=info.unit_key,
        library=info.library,
        locations=locations,
    )
    formals = _formals(
        info,
        context,
        definitions,
        accesses,
        graph,
        mappings,
        instance=instance,
        instance_path=instance_path,
        scope_kind=scope_kind,
    )
    variables = _variables(context, definitions, accesses, graph)
    return formals, variables, mappings


def _definition_map(
    index: ProjectIndex,
    owner_unit: str,
) -> dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition]:
    table: dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition] = {}
    for definition in index.definitions_for(owner_unit):
        if definition.kind not in {SymbolKind.PARAMETER, SymbolKind.VARIABLE}:
            continue
        key = (_folded_path(definition.module_path), definition.kind, fold_identifier(definition.name))
        table.setdefault(key, definition)
    return table


def _lookup_definition(
    definitions: dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition],
    tree_module_path: tuple[str, ...],
    kind: SymbolKind,
    name: str,
) -> ResolvedDefinition | None:
    return definitions.get((_folded_path(tree_module_path), kind, fold_identifier(name)))


def _record_shape(
    graph: RecordGraph,
    datatype: str,
    *,
    owner_unit: str,
    library: str | None,
) -> str | None:
    try:
        ScalarDatatype.from_any(datatype)
    except ValueError:
        resolution = graph.lookup_record(datatype, unit=owner_unit, library=library)
        if resolution.record is not None:
            return resolution.record.shape.kind.value
        return None
    return None


def _first_segment_folded(text: str) -> str:
    return next((segment.folded for segment in parse_identifier_segments(text) if segment.spelling), "")


def _access_status(
    definition_key: str | None,
    name: str,
    tree_module_path: tuple[str, ...],
    accesses: tuple[ResolvedAccess, ...],
) -> ContractAccessStatus:
    has_read = False
    has_write = False
    has_unresolved = False
    path_folded = _folded_path(tree_module_path)
    name_folded = fold_identifier(name)
    for access in accesses:
        if definition_key is not None and access.target_key == definition_key:
            if access.role is AccessRole.MAPPING_TARGET:
                continue
            if access.mode in {AccessMode.READ, AccessMode.READ_WRITE}:
                has_read = True
            if access.mode in {AccessMode.WRITE, AccessMode.READ_WRITE}:
                has_write = True
        elif (
            access.target_key is None
            and access.role is not AccessRole.MAPPING_TARGET
            and _folded_path(access.module_path) == path_folded
            and _first_segment_folded(access.text) == name_folded
        ):
            has_unresolved = True
    if has_read and has_write:
        return ContractAccessStatus.READ_WRITE
    if has_read:
        return ContractAccessStatus.READ
    if has_write:
        return ContractAccessStatus.WRITE
    if has_unresolved:
        return ContractAccessStatus.UNPROVEN
    return ContractAccessStatus.NO_EVIDENCE


def _formals(
    info: _UnitInfo,
    context: _ScopeContext,
    definitions: dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition],
    accesses: tuple[ResolvedAccess, ...],
    graph: RecordGraph,
    mappings: tuple[ContractMapping, ...],
    *,
    instance: ExpandedModuleInstance | None,
    instance_path: tuple[str, ...] | None,
    scope_kind: str,
) -> tuple[ContractFormal, ...]:
    rows: list[ContractFormal] = []
    for declaration in context.formals_scope.parameters:
        rows.append(
            _formal_row(
                info,
                context,
                declaration,
                definitions,
                accesses,
                graph,
                mappings,
                instance=instance,
                instance_path=instance_path,
                scope_kind=scope_kind,
            )
        )
    return tuple(rows)


def _formal_row(
    info: _UnitInfo,
    context: _ScopeContext,
    declaration: ScopeDeclaration,
    definitions: dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition],
    accesses: tuple[ResolvedAccess, ...],
    graph: RecordGraph,
    mappings: tuple[ContractMapping, ...],
    *,
    instance: ExpandedModuleInstance | None,
    instance_path: tuple[str, ...] | None,
    scope_kind: str,
) -> ContractFormal:
    definition = _lookup_definition(definitions, context.tree_module_path, SymbolKind.PARAMETER, declaration.name)
    definition_key = None if definition is None else definition.key
    access = _access_status(definition_key, declaration.name, context.tree_module_path, accesses)
    variable = _require_variable(declaration)
    if instance is None:
        binding = ResolutionOutcome(
            kind=OutcomeKind.UNPROVEN,
            reason=OutcomeReason.PARAMETER_UNRESOLVED,
            target=declaration.name,
            owner=info.unit_key,
            unit=info.program,
            library=info.library,
            path=(*context.tree_module_path, declaration.name),
            span=declaration.span,
            scope=scope_kind,
            detail="formal is not bound until an instance exists",
        )
    else:
        binding = _formal_binding(declaration, mappings, context, info, instance_path, scope_kind)
    return ContractFormal(
        name=declaration.name,
        datatype=declaration.datatype_text,
        direction=_DIRECTIONS[access],
        access=access,
        initializer=variable.init_value,
        has_default=variable.init_value is not None or bool(variable.has_explicit_default),
        const=declaration.const,
        state=declaration.state,
        modifiers=declaration.modifiers,
        span=declaration.span,
        generated=declaration.generated,
        owner=None if definition is None else definition.owner,
        definition_key=definition_key,
        record_shape=_record_shape(
            graph,
            declaration.datatype_text,
            owner_unit=context.owner_unit,
            library=context.owner_library,
        ),
        binding=binding,
    )


def _formal_binding(
    declaration: ScopeDeclaration,
    mappings: tuple[ContractMapping, ...],
    context: _ScopeContext,
    info: _UnitInfo,
    instance_path: tuple[str, ...] | None,
    scope_kind: str,
) -> ResolutionOutcome:
    wanted = fold_identifier(declaration.name)
    for mapping in mappings:
        if mapping.selected and mapping.formal_name is not None and fold_identifier(mapping.formal_name) == wanted:
            return mapping.outcome
    path = () if instance_path is None else (*instance_path, declaration.name)
    return ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=OutcomeReason.SOURCE_MISSING,
        target=declaration.name,
        owner=info.unit_key,
        unit=info.program,
        library=info.library,
        path=path,
        span=declaration.span,
        scope=scope_kind,
        detail="formal has no selected parameter mapping",
    )


def _variables(
    context: _ScopeContext,
    definitions: dict[tuple[tuple[str, ...], SymbolKind, str], ResolvedDefinition],
    accesses: tuple[ResolvedAccess, ...],
    graph: RecordGraph,
) -> tuple[ContractVariable, ...]:
    rows: list[ContractVariable] = []
    for key, declaration in context.variables_scope.declarations.items():
        if key in context.variables_scope.parameter_names:
            continue
        definition = _lookup_definition(definitions, context.tree_module_path, SymbolKind.VARIABLE, declaration.name)
        definition_key = None if definition is None else definition.key
        variable = _require_variable(declaration)
        access = _access_status(definition_key, declaration.name, context.tree_module_path, accesses)
        rows.append(
            ContractVariable(
                name=declaration.name,
                datatype=declaration.datatype_text,
                is_global=bool(variable.global_var),
                access=access,
                initializer=variable.init_value,
                has_default=variable.init_value is not None or bool(variable.has_explicit_default),
                const=declaration.const,
                state=declaration.state,
                opsave="opsave" in declaration.modifiers,
                modifiers=declaration.modifiers,
                span=declaration.span,
                generated=declaration.generated,
                owner=None if definition is None else definition.owner,
                definition_key=definition_key,
                record_shape=_record_shape(
                    graph,
                    declaration.datatype_text,
                    owner_unit=context.owner_unit,
                    library=context.owner_library,
                ),
            )
        )
    return tuple(rows)


def _mapping_rows(
    scope: LexicalScope,
    *,
    instance: ExpandedModuleInstance | None,
    unit_key: str,
    library: str | None,
    locations: tuple[StorageLocation, ...],
) -> tuple[ContractMapping, ...]:
    bindings: dict[tuple[str, int], ResolvedParameterBinding] = {}
    if instance is not None:
        for binding in instance.parameter_bindings:
            bindings[(fold_identifier(binding.formal_name), binding.position)] = binding
    rows: list[ContractMapping] = []
    for mapping in scope.mappings:
        selected = mapping.selected
        extra = (not selected) and mapping.formals_known and mapping.target_declaration is None
        binding = None
        if selected and instance is not None:
            binding = bindings.get((fold_identifier(mapping.target_name), mapping.occurrence_index + 1))
        if binding is not None:
            outcome = adapt_resolved_parameter_binding(
                binding,
                owner=unit_key,
                library=library,
                scope="parameter-binding",
            )
            source_text = binding.source_text
            literal_value = binding.literal_value
        else:
            resolved = scope.resolve_mapping(
                mapping.target_name,
                occurrence_index=mapping.occurrence_index,
            )
            outcome = resolved.outcome
            source_text = _mapping_source_text(mapping)
            literal_value = resolved.literal_value
        source_storage = outcome.source_storage
        rows.append(
            ContractMapping(
                target_name=mapping.target_name,
                formal_name=None if mapping.target_declaration is None else mapping.target_declaration.name,
                occurrence_index=mapping.occurrence_index,
                selected=selected,
                extra=extra,
                formals_known=mapping.formals_known,
                source_kind=mapping.source_kind,
                source_path=mapping.source_path,
                source_literal=mapping.source_literal,
                literal_value=literal_value,
                target_datatype=mapping.target_datatype_text,
                declaring_module=mapping.declaring_module,
                caller_module=mapping.caller_module,
                field_offset=mapping.field_offset,
                source_text=source_text,
                outcome=outcome,
                source_storage=source_storage,
                alias_paths=_alias_paths(source_storage, locations),
            )
        )
    return tuple(rows)


def _mapping_source_text(mapping: ScopeMapping) -> str | None:
    if mapping.source_kind is MappingSourceKind.LITERAL:
        return None if mapping.source_literal is None else repr(mapping.source_literal)
    if not mapping.source_path:
        return None
    text = ".".join(mapping.source_path)
    if mapping.source_kind is MappingSourceKind.GLOBAL:
        return f"GLOBAL {text}"
    return text


def _alias_paths(
    source_storage: OutcomeStorage | None,
    locations: tuple[StorageLocation, ...],
) -> tuple[tuple[str, ...], ...]:
    if source_storage is None:
        return ()
    collected: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()
    source_module = _folded_path(source_storage.module_path)
    segments = source_storage.segments
    for location in locations:
        if _folded_path(location.storage.module_path) != source_module:
            continue
        location_segments = location.storage.folded_segments
        if location_segments[: len(segments)] != segments:
            continue
        for alias in location.alias_paths:
            if alias not in seen:
                seen.add(alias)
                collected.append(alias)
    return tuple(collected)


def _definition_children(
    index: ProjectIndex,
    info: _UnitInfo,
    node: ModuleNode,
) -> tuple[ContractChildInstance, ...]:
    children: list[ContractChildInstance] = []
    for child in node.children:
        if child.kind not in {
            ModuleNodeKind.MODULE,
            ModuleNodeKind.FRAME,
            ModuleNodeKind.INSTANCE,
        }:
            continue
        if child.kind is ModuleNodeKind.INSTANCE:
            definition = index.definition(child.target_key) if child.target_key is not None else None
            if definition is None:
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.UNRESOLVED,
                    reason=OutcomeReason.NO_SELECTED_OWNER,
                    target=child.name,
                    owner=info.unit_key,
                    unit=info.program,
                    library=info.library,
                    path=child.path,
                    detail="module-type instance has no selected target",
                )
                moduletype_name = None
                moduletype_owner = None
            else:
                outcome = ResolutionOutcome(
                    kind=OutcomeKind.RESOLVED,
                    reason=OutcomeReason.NONE,
                    target=definition.name,
                    owner=definition.owner,
                    unit=info.program,
                    library=info.library,
                    path=child.path,
                )
                moduletype_name = definition.name
                moduletype_owner = definition.owner
            children.append(
                ContractChildInstance(
                    owner=info.unit_key,
                    path=child.path,
                    name=child.name,
                    kind=child.kind.value,
                    moduletype_name=moduletype_name,
                    moduletype_owner=moduletype_owner,
                    span=None,
                    outcome=outcome,
                    bindings=(),
                    calls=(),
                )
            )
            continue
        outcome = ResolutionOutcome(
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            target=child.name,
            owner=info.unit_key,
            unit=info.program,
            library=info.library,
            path=child.path,
        )
        children.append(
            ContractChildInstance(
                owner=info.unit_key,
                path=child.path,
                name=child.name,
                kind=child.kind.value,
                moduletype_name=None,
                moduletype_owner=None,
                span=None,
                outcome=outcome,
                bindings=(),
                calls=(),
            )
        )
    return tuple(children)


def _instance_children(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
    *,
    budget: StorageBudget | None,
) -> tuple[ContractChildInstance, ...]:
    graph = index.instantiation_graph(info.unit_key, budget=budget)
    wanted = _folded_path(instance.path)
    subject_node = next(
        node for node in graph.nodes if node.owner == info.unit_key and _folded_path(node.module_path) == wanted
    )
    child_nodes = graph.children(subject_node.key)
    calls = index.instance_calls
    instances_by_path = {
        _folded_path(item.path): item for item in expansion.inventory.instances if item.unit == info.unit_key
    }
    rows: list[ContractChildInstance] = []
    for child in child_nodes:
        child_instance = instances_by_path[_folded_path(child.module_path)]
        rows.append(
            _instance_child_row(
                index,
                info,
                expansion,
                child,
                child_instance,
                calls,
            )
        )
    return tuple(rows)


def _instance_child_row(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    child: ModuleInstantiationNode,
    child_instance: ExpandedModuleInstance,
    calls: tuple[ResolvedCall, ...],
) -> ContractChildInstance:
    del index
    outcome = adapt_expanded_module_instance(child_instance, scope="instantiation")
    bindings = tuple(
        _child_binding(
            binding,
            child,
            expansion.inventory.locations,
        )
        for binding in child.parameter_bindings
    )
    child_calls = tuple(
        _contract_call(call)
        for call in calls
        if call.owner == info.unit_key
        and bool(call.instance_path)
        and _path_has_prefix(call.instance_path, child.module_path)
    )
    return ContractChildInstance(
        owner=child.owner,
        path=child.module_path,
        name=child.name,
        kind=child.kind.value,
        moduletype_name=child.moduletype_name,
        moduletype_owner=child.moduletype_owner,
        span=child.span,
        outcome=outcome,
        bindings=bindings,
        calls=child_calls,
    )


def _child_binding(
    binding: ResolvedParameterBinding,
    child: ModuleInstantiationNode,
    locations: tuple[StorageLocation, ...],
) -> ContractBinding:
    outcome = adapt_resolved_parameter_binding(
        binding,
        owner=child.owner,
        library=child.library,
        path=child.module_path,
        span=child.span,
        scope="parameter-binding",
    )
    source_storage = outcome.source_storage
    return ContractBinding(
        formal_name=binding.formal_name,
        formal_datatype=binding.formal_datatype,
        position=binding.position,
        source_kind=binding.source_kind,
        source_text=binding.source_text,
        source_storage=source_storage,
        source_datatype=binding.source_datatype,
        literal_value=binding.literal_value,
        alias_depth=binding.alias_depth,
        alias_paths=_alias_paths(source_storage, locations),
        outcome=outcome,
    )


def _contract_call(call: ResolvedCall) -> ContractCall:
    outcome = adapt_resolved_call(call)
    arguments = tuple(_call_argument(argument) for argument in call.argument_facts)
    return ContractCall(
        name=call.name,
        target=call.target,
        call_kind=call.call_kind.value,
        owner=call.owner,
        program=call.program,
        file=call.file,
        library=call.library,
        source=call.source,
        module_path=call.module_path,
        instance_path=call.instance_path,
        span=call.span,
        outcome=outcome,
        arguments=arguments,
    )


def _call_argument(argument: CallArgumentFact) -> ContractCallArgument:
    return ContractCallArgument(
        position=argument.position,
        kind=argument.kind.value,
        datatype=argument.datatype,
        direction=argument.direction,
        literal=argument.literal,
        reference_key=argument.reference_key,
        text=argument.text,
        span=argument.span,
    )


def _definition_unresolved_prefixes(
    info: _UnitInfo,
    expansion: StorageExpansion,
    node: ModuleNode,
) -> tuple[tuple[str, ...], ...]:
    if not any(segment.lower().startswith("typedef:") for segment in node.path):
        return (node.path,)
    if node.kind is ModuleNodeKind.MODULE_TYPE:
        moduletype_key = node.definition_key
        relative: tuple[str, ...] = ()
    else:
        typedef_position = next(
            position for position, segment in enumerate(node.path) if segment.lower().startswith("typedef:")
        )
        prefix = _folded_path(node.path[: typedef_position + 1])
        moduletype_keys = {
            _folded_path(candidate.path): candidate.definition_key
            for candidate in info.tree.nodes
            if candidate.kind is ModuleNodeKind.MODULE_TYPE
        }
        moduletype_key = moduletype_keys[prefix]
        relative = node.path[typedef_position + 1 :]
    return tuple(
        (*instance.path, *relative)
        for instance in expansion.inventory.instances
        if instance.unit == info.unit_key and instance.moduletype_key == moduletype_key
    )


def _unresolved_rows(
    expansion: StorageExpansion,
    prefixes: tuple[tuple[str, ...], ...],
) -> tuple[ContractUnresolved, ...]:
    rows: list[ContractUnresolved] = []
    for fact in expansion.inventory.unresolved:
        if fact.reason is not StorageUnresolvedReason.EXPANSION_LIMIT and not any(
            _path_has_prefix(fact.path, prefix) for prefix in prefixes
        ):
            continue
        rows.append(
            ContractUnresolved(
                kind=fact.kind,
                path=fact.path,
                owner=fact.unit,
                program=fact.program,
                outcome=adapt_storage_unresolved_fact(fact),
                detail=fact.detail,
                span=fact.span,
            )
        )
    return tuple(rows)


def _filter_formal(contract: ModuleContract, formal: str) -> ModuleContract:
    wanted = fold_identifier(formal)
    formals = tuple(item for item in contract.formals if fold_identifier(item.name) == wanted)
    if not formals:
        raise ContractQueryError(f"formal {formal!r} is not declared in the selected module")
    mappings = tuple(
        item
        for item in contract.mappings
        if item.formal_name is not None and fold_identifier(item.formal_name) == wanted
    )
    children = tuple(
        replace(
            child,
            bindings=tuple(binding for binding in child.bindings if fold_identifier(binding.formal_name) == wanted),
        )
        for child in contract.children
    )
    return replace(contract, formals=formals, mappings=mappings, children=children)


def _outcome_text(outcome: ResolutionOutcome) -> str:
    return f"{outcome.kind.value}/{outcome.reason.value}"


def _storage_text(storage: OutcomeStorage | None) -> str:
    if storage is None:
        return "-"
    return ".".join((*storage.module_path, *storage.segments)) or "-"


def _bool_text(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "true" if value else "false"
