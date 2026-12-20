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

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from sattline_parser._json_data import to_jsonable
from sattline_parser._json_types import JsonObject, JsonValue, require_json_object
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import ScalarDatatype, SourceSpan, Variable
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.module_selectors import ModuleSelector, canonical_module_segment, parse_module_selector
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
    adapt_expanded_module_instance_key,
    adapt_resolved_call,
    adapt_resolved_call_key,
    adapt_resolved_parameter_binding,
    adapt_resolved_parameter_binding_key,
    adapt_storage_unresolved_fact,
    adapt_storage_unresolved_fact_key,
)
from .project import SattLineProject
from .storage import (
    ExpandedModuleInstance,
    ResolvedParameterBinding,
    StorageBudget,
    StorageExpansion,
    StorageExpansionScope,
    StorageInstanceKind,
    StorageLocation,
    StorageUnresolvedFact,
    StorageUnresolvedReason,
)

__all__ = [
    "DEFAULT_UNRESOLVED_LIMIT",
    "ContractAccessStatus",
    "ContractBinding",
    "ContractCall",
    "ContractCallArgument",
    "ContractChildInstance",
    "ContractDirection",
    "ContractFormal",
    "ContractMapping",
    "ContractOptionError",
    "ContractOutcomeCount",
    "ContractQueryError",
    "ContractSummary",
    "ContractUnresolved",
    "ContractUnresolvedGroup",
    "ContractVariable",
    "ModuleContract",
    "module_contract",
]
DEFAULT_UNRESOLVED_LIMIT = 10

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
class ContractUnresolvedGroup:
    """Unresolved facts counted by shared outcome reason."""

    reason: str
    count: int


@dataclass(frozen=True, slots=True)
class ContractOutcomeCount:
    """Resolution outcomes counted by kind and reason."""

    kind: str
    reason: str
    count: int


@dataclass(frozen=True, slots=True)
class ContractSummary:
    """Counts by outcome, unresolved reason, and budget state."""

    outcomes: tuple[ContractOutcomeCount, ...]
    unresolved_by_reason: tuple[ContractUnresolvedGroup, ...]
    unresolved_total: int
    unresolved_shown: int
    unresolved_truncated: bool
    budget_exhausted: bool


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
    unresolved_summary: tuple[ContractUnresolvedGroup, ...] = ()
    unresolved_total: int = 0
    unresolved_truncated: bool = False
    summary: ContractSummary = field(default_factory=lambda: _EMPTY_CONTRACT_SUMMARY)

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
        for count in self.summary.outcomes:
            lines.append(f"summary outcome {count.kind}/{count.reason}: count={count.count}")
        for group in self.unresolved_summary:
            lines.append(f"summary unresolved reason={group.reason}: count={group.count}")
        lines.append(
            f"summary unresolved_total={self.unresolved_total} shown={len(self.unresolved)} "
            f"truncated={_bool_text(self.unresolved_truncated)} budget_exhausted={_bool_text(self.budget_exhausted)}"
        )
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
        if self.unresolved_truncated:
            lines.append(f"unresolved shown {len(self.unresolved)} of {self.unresolved_total}")
        lines.append(f"budget_exhausted={self.budget_exhausted}")
        return "\n".join(lines)


_EMPTY_CONTRACT_SUMMARY = ContractSummary(
    outcomes=(),
    unresolved_by_reason=(),
    unresolved_total=0,
    unresolved_shown=0,
    unresolved_truncated=False,
    budget_exhausted=False,
)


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
    unresolved_limit: int | None = None,
    unresolved_all: bool = False,
    show_unresolved: bool = False,
    unresolved_group_by: str = "reason",
    summary: bool = False,
) -> ModuleContract:
    """Summarize one module definition or concrete module instance.

    Exactly one of ``module_path`` and ``instance_path`` selects the subject;
    when both are ``None`` the unit's root module definition is summarized.
    ``formal`` narrows formals, mappings, and child bindings to one declared
    formal name. Unknown units, subjects, or formals raise
    :class:`ContractQueryError`; an invalid option combination raises
    :class:`ContractOptionError`.

    Unresolved detail rows default to at most ``DEFAULT_UNRESOLVED_LIMIT``;
    ``unresolved_limit``, ``unresolved_all``, and ``unresolved_group_by``
    control that projection while ``unresolved_summary`` and ``summary``
    always cover the full selected subject. ``summary=True`` drops detailed
    rows unless ``show_unresolved=True`` keeps the unresolved rows.
    """
    index = _split_project(project)
    _validate_output_options(
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        unresolved_group_by=unresolved_group_by,
    )
    if module_path is not None and instance_path is not None:
        raise ContractOptionError("module_path and instance_path cannot be combined")
    parsed_module = _parse_selector(module_path, label="module")
    parsed_instance = _parse_selector(instance_path, label="instance")
    info = _resolve_unit(index, unit)
    if parsed_instance is not None:
        subject = _resolve_instance_subject(index, info, parsed_instance)
        if formal is not None:
            _validate_formal_subject(index, subject, formal)
        expansion = index.storage_expansion(
            info.unit_key,
            budget=budget,
            scope=StorageExpansionScope(paths=(parsed_instance.parts,)),
        )
        if summary:
            return _instance_contract_summary(
                index,
                info,
                expansion,
                parsed_instance,
                formal=formal,
                unresolved_limit=unresolved_limit,
                unresolved_all=unresolved_all,
                show_unresolved=show_unresolved,
            )
        contract = _instance_contract(index, info, expansion, parsed_instance)
    else:
        node = _resolve_definition_node(info, parsed_module)
        scope_path = _scope_path_for_tree_path(node.path)
        if formal is not None:
            scope = index.scope_graph(info.unit_key).scope_at(scope_path).scope
            if scope is not None:
                _require_declared_formal(scope, formal)
        expansion = index.storage_expansion(
            info.unit_key,
            budget=budget,
            scope=_definition_expansion_scope(info, node),
        )
        if summary:
            return _definition_contract_summary(
                index,
                info,
                expansion,
                node,
                parsed_module,
                formal=formal,
                unresolved_limit=unresolved_limit,
                unresolved_all=unresolved_all,
                show_unresolved=show_unresolved,
            )
        contract = _definition_contract(index, info, expansion, node, parsed_module)
    if formal is not None:
        contract = _filter_formal(contract, formal)
    return _finalize_contract(
        contract,
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        show_unresolved=show_unresolved,
        unresolved_group_by=unresolved_group_by,
        summary=summary,
    )


def _validate_output_options(
    *,
    unresolved_limit: int | None,
    unresolved_all: bool,
    unresolved_group_by: str,
) -> None:
    if unresolved_limit is not None and unresolved_limit < 0:
        raise ContractOptionError("unresolved_limit must be 0 or greater")
    if unresolved_all and unresolved_limit is not None:
        raise ContractOptionError("unresolved_limit and unresolved_all cannot be combined")
    if unresolved_group_by != "reason":
        raise ContractOptionError(f"unresolved_group_by must be 'reason', got {unresolved_group_by!r}")


def _split_project(project: object) -> ProjectIndex:
    if isinstance(project, SattLineProject):
        return project.index
    if isinstance(project, ProjectIndex):
        return project
    raise TypeError(f"expected SattLineProject or ProjectIndex, got {type(project).__name__}")


def _parse_selector(value: str | Sequence[str] | None, *, label: str) -> ModuleSelector | None:
    if value is None:
        return None
    try:
        return parse_module_selector(value)
    except ValueError as exc:
        raise ContractOptionError(f"{label} selector requires a path") from exc


def _folded_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(fold_identifier(segment) for segment in path)


def _path_has_prefix(path: Sequence[str], prefix: Sequence[str]) -> bool:
    if len(path) < len(prefix):
        return False
    return _folded_path(path[: len(prefix)]) == _folded_path(prefix)


def _scope_path_for_tree_path(path: Sequence[str]) -> tuple[str, ...]:
    typedef_position = -1
    for index, segment in enumerate(path):
        if segment.lower().startswith("typedef:"):
            typedef_position = index
    if typedef_position < 0:
        return tuple(path)
    segment = path[typedef_position]
    return (segment.split(":", 1)[1], *path[typedef_position + 1 :])


@dataclass(frozen=True, slots=True)
class _InstanceSubject:
    node: ModuleNode
    scope_owner: str | None
    scope_path: tuple[str, ...] | None


_RUNTIME_CHILD_KINDS = frozenset(
    {
        ModuleNodeKind.MODULE,
        ModuleNodeKind.FRAME,
        ModuleNodeKind.INSTANCE,
    }
)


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


def _canonical_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(canonical_module_segment(segment) for segment in path)


def _find_module_node(tree: ModuleTree, selector: ModuleSelector) -> ModuleNode | None:
    wanted = selector.parts
    for node in tree.nodes:
        if node.kind not in _DEFINITION_NODE_KINDS:
            continue
        scope_path = _scope_path_for_tree_path(node.path)
        candidates = {_canonical_path(node.path), _canonical_path(scope_path)}
        if wanted in candidates:
            return node
    if len(wanted) != 1:
        return None
    for node in tree.nodes:
        if node.kind not in _DEFINITION_NODE_KINDS:
            continue
        if canonical_module_segment(node.name) == wanted[0]:
            return node
    return None


def _resolve_definition_node(info: _UnitInfo, selector: ModuleSelector | None) -> ModuleNode:
    if selector is None:
        return info.tree.root
    node = _find_module_node(info.tree, selector)
    if node is None:
        raise ContractQueryError(f"module {selector.display!r} is not in the loaded project")
    return node


def _enclosing_moduletype_node(
    info: _UnitInfo,
    node: ModuleNode,
) -> tuple[ModuleNode, tuple[str, ...]] | None:
    enclosing: ModuleNode | None = None
    for candidate in info.tree.nodes:
        if candidate.kind is not ModuleNodeKind.MODULE_TYPE:
            continue
        if not _path_has_prefix(node.path, candidate.path):
            continue
        if enclosing is None or len(candidate.path) > len(enclosing.path):
            enclosing = candidate
    if enclosing is None or enclosing.definition_key is None:
        return None
    return enclosing, node.path[len(enclosing.path) :]


def _definition_expansion_scope(info: _UnitInfo, node: ModuleNode) -> StorageExpansionScope:
    enclosing = _enclosing_moduletype_node(info, node)
    if enclosing is None:
        return StorageExpansionScope(paths=(node.path,))
    moduletype_node, relative_path = enclosing
    return StorageExpansionScope(
        moduletype_key=moduletype_node.definition_key,
        relative_path=relative_path,
    )


def _runtime_children(container: ModuleNode) -> tuple[tuple[str, ModuleNode], ...]:
    children = [child for child in container.children if child.kind in _RUNTIME_CHILD_KINDS]
    reserved = {fold_identifier(child.name) for child in children}
    counts: dict[str, int] = {}
    labelled: list[tuple[str, ModuleNode]] = []
    for child in children:
        key = fold_identifier(child.name)
        ordinal = counts.get(key, 0) + 1
        label = child.name
        if ordinal > 1:
            while fold_identifier(f"{child.name}#{ordinal}") in reserved:
                ordinal += 1
            label = f"{child.name}#{ordinal}"
        counts[key] = ordinal
        labelled.append((fold_identifier(label), child))
    return tuple(labelled)


def _moduletype_target_node(index: ProjectIndex, node: ModuleNode) -> ModuleNode | None:
    if node.target_key is None:
        return None
    definition = index.definition(node.target_key)
    if definition is None:
        return None
    tree = index.module_tree(definition.owner)
    return next(
        (
            candidate
            for candidate in tree.nodes
            if candidate.kind is ModuleNodeKind.MODULE_TYPE and candidate.definition_key == definition.key
        ),
        None,
    )


def _resolve_instance_subject(
    index: ProjectIndex,
    info: _UnitInfo,
    selector: ModuleSelector,
) -> _InstanceSubject:
    wanted = selector.parts
    root = info.tree.root
    if not wanted or wanted[0] != canonical_module_segment(root.path[0]):
        raise ContractQueryError(f"instance {selector.display!r} is not in the loaded project")
    node = root
    container = root
    for segment in wanted[1:]:
        child = next((candidate for label, candidate in _runtime_children(container) if label == segment), None)
        if child is None:
            raise ContractQueryError(f"instance {selector.display!r} is not in the loaded project")
        node = child
        if child.kind is ModuleNodeKind.INSTANCE:
            target = _moduletype_target_node(index, child)
            container = target if target is not None else child
        else:
            container = child
    return _instance_subject_for_node(index, node)


def _instance_subject_for_node(index: ProjectIndex, node: ModuleNode) -> _InstanceSubject:
    if node.kind is ModuleNodeKind.INSTANCE:
        target = _moduletype_target_node(index, node)
        if target is None:
            return _InstanceSubject(node=node, scope_owner=None, scope_path=None)
        return _InstanceSubject(
            node=node,
            scope_owner=target.owner,
            scope_path=_scope_path_for_tree_path(target.path),
        )
    if node.kind in {ModuleNodeKind.ROOT, ModuleNodeKind.MODULE, ModuleNodeKind.FRAME}:
        return _InstanceSubject(
            node=node,
            scope_owner=node.owner,
            scope_path=_scope_path_for_tree_path(node.path),
        )
    return _InstanceSubject(node=node, scope_owner=None, scope_path=None)


def _require_declared_formal(scope: LexicalScope, formal: str) -> None:
    wanted = fold_identifier(formal)
    if not any(fold_identifier(parameter.name) == wanted for parameter in scope.parameters):
        raise ContractQueryError(f"formal {formal!r} is not declared in the selected module")


def _validate_formal_subject(index: ProjectIndex, subject: _InstanceSubject, formal: str) -> None:
    if subject.scope_owner is None or subject.scope_path is None:
        raise ContractQueryError(f"formal {formal!r} is not declared in the selected module")
    scope = index.scope_graph(subject.scope_owner).scope_at(subject.scope_path).scope
    if scope is None:
        raise ContractQueryError(f"formal {formal!r} is not declared in the selected module")
    _require_declared_formal(scope, formal)


def _definition_contract(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    node: ModuleNode,
    selector: ModuleSelector | None,
) -> ModuleContract:
    scope_path = _scope_path_for_tree_path(node.path)
    scope_resolution = index.scope_graph(info.unit_key).scope_at(scope_path)
    scope = scope_resolution.scope
    if scope is None:
        label = selector.display if selector is not None else ".".join(node.path)
        raise ContractQueryError(f"module {label!r} has no lexical scope")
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
    selector: ModuleSelector,
) -> ModuleContract:
    wanted = selector.parts
    instance = next(
        (
            item
            for item in expansion.inventory.instances
            if item.unit == info.unit_key and _canonical_path(item.path) == wanted
        ),
        None,
    )
    if instance is None:
        raise ContractQueryError(f"instance {selector.display!r} is not in the loaded project")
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
    children = _instance_children(info, expansion, instance, index.instance_calls_for_expansion(expansion))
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


@dataclass(frozen=True, slots=True)
class _MappingFacet:
    mapping: ScopeMapping
    kind: OutcomeKind
    reason: OutcomeReason
    outcome: ResolutionOutcome | None
    source_text: str | None
    literal_value: InitValue | None


def _mapping_facets(
    scope: LexicalScope,
    *,
    instance: ExpandedModuleInstance | None,
    unit_key: str,
    library: str | None,
    build_outcome: bool,
) -> Iterator[_MappingFacet]:
    bindings: dict[tuple[str, int], ResolvedParameterBinding] = {}
    if instance is not None:
        for binding in instance.parameter_bindings:
            bindings[(fold_identifier(binding.formal_name), binding.position)] = binding
    for mapping in scope.mappings:
        selected = mapping.selected
        binding = None
        if selected and instance is not None:
            binding = bindings.get((fold_identifier(mapping.target_name), mapping.occurrence_index + 1))
        outcome: ResolutionOutcome | None
        if binding is not None:
            if build_outcome:
                outcome = adapt_resolved_parameter_binding(
                    binding,
                    owner=unit_key,
                    library=library,
                    scope="parameter-binding",
                )
                kind, reason = outcome.kind, outcome.reason
            else:
                outcome = None
                kind, reason = adapt_resolved_parameter_binding_key(binding)
            source_text = binding.source_text
            literal_value = binding.literal_value
        else:
            resolved = scope.resolve_mapping(
                mapping.target_name,
                occurrence_index=mapping.occurrence_index,
            )
            outcome = resolved.outcome
            kind, reason = outcome.kind, outcome.reason
            source_text = _mapping_source_text(mapping)
            literal_value = resolved.literal_value
        yield _MappingFacet(
            mapping=mapping,
            kind=kind,
            reason=reason,
            outcome=outcome,
            source_text=source_text,
            literal_value=literal_value,
        )


def _facet_outcome(facet: _MappingFacet) -> ResolutionOutcome:
    if facet.outcome is None:
        raise RuntimeError("mapping detail requires a full outcome")
    return facet.outcome


def _mapping_rows(
    scope: LexicalScope,
    *,
    instance: ExpandedModuleInstance | None,
    unit_key: str,
    library: str | None,
    locations: tuple[StorageLocation, ...],
) -> tuple[ContractMapping, ...]:
    rows: list[ContractMapping] = []
    for facet in _mapping_facets(
        scope,
        instance=instance,
        unit_key=unit_key,
        library=library,
        build_outcome=True,
    ):
        mapping = facet.mapping
        outcome = _facet_outcome(facet)
        source_storage = outcome.source_storage
        selected = mapping.selected
        extra = (not selected) and mapping.formals_known and mapping.target_declaration is None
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
                literal_value=facet.literal_value,
                target_datatype=mapping.target_datatype_text,
                declaring_module=mapping.declaring_module,
                caller_module=mapping.caller_module,
                field_offset=mapping.field_offset,
                source_text=facet.source_text,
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


@dataclass(frozen=True, slots=True)
class _DefinitionChildFacet:
    child: ModuleNode
    kind: OutcomeKind
    reason: OutcomeReason
    moduletype_name: str | None
    moduletype_owner: str | None


def _definition_child_facets(
    index: ProjectIndex,
    info: _UnitInfo,
    node: ModuleNode,
) -> Iterator[_DefinitionChildFacet]:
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
                yield _DefinitionChildFacet(
                    child=child,
                    kind=OutcomeKind.UNRESOLVED,
                    reason=OutcomeReason.NO_SELECTED_OWNER,
                    moduletype_name=None,
                    moduletype_owner=None,
                )
                continue
            yield _DefinitionChildFacet(
                child=child,
                kind=OutcomeKind.RESOLVED,
                reason=OutcomeReason.NONE,
                moduletype_name=definition.name,
                moduletype_owner=definition.owner,
            )
            continue
        yield _DefinitionChildFacet(
            child=child,
            kind=OutcomeKind.RESOLVED,
            reason=OutcomeReason.NONE,
            moduletype_name=None,
            moduletype_owner=None,
        )


def _definition_children(
    index: ProjectIndex,
    info: _UnitInfo,
    node: ModuleNode,
) -> tuple[ContractChildInstance, ...]:
    children: list[ContractChildInstance] = []
    for facet in _definition_child_facets(index, info, node):
        child = facet.child
        if child.kind is ModuleNodeKind.INSTANCE:
            if facet.moduletype_name is None:
                outcome = ResolutionOutcome(
                    kind=facet.kind,
                    reason=facet.reason,
                    target=child.name,
                    owner=info.unit_key,
                    unit=info.program,
                    library=info.library,
                    path=child.path,
                    detail="module-type instance has no selected target",
                )
            else:
                owner = facet.moduletype_owner
                if owner is None:
                    raise RuntimeError("resolved module-type child has no owner")
                outcome = ResolutionOutcome(
                    kind=facet.kind,
                    reason=facet.reason,
                    target=facet.moduletype_name,
                    owner=owner,
                    unit=info.program,
                    library=info.library,
                    path=child.path,
                )
        else:
            outcome = ResolutionOutcome(
                kind=facet.kind,
                reason=facet.reason,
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
                moduletype_name=facet.moduletype_name,
                moduletype_owner=facet.moduletype_owner,
                span=None,
                outcome=outcome,
                bindings=(),
                calls=(),
            )
        )
    return tuple(children)


def _instance_kind_text(kind: StorageInstanceKind) -> str:
    if kind is StorageInstanceKind.MODULE_TYPE:
        return "instance"
    return kind.value


def _direct_instance_children(
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
) -> tuple[ExpandedModuleInstance, ...]:
    wanted = _folded_path(instance.path)
    return tuple(
        child
        for child in expansion.inventory.instances
        if child.unit == info.unit_key and child.parent_path is not None and _folded_path(child.parent_path) == wanted
    )


def _child_calls(
    info: _UnitInfo,
    child: ExpandedModuleInstance,
    calls: tuple[ResolvedCall, ...],
) -> tuple[ResolvedCall, ...]:
    return tuple(
        call
        for call in calls
        if call.owner == info.unit_key and bool(call.instance_path) and _path_has_prefix(call.instance_path, child.path)
    )


def _instance_children(
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
    calls: tuple[ResolvedCall, ...],
) -> tuple[ContractChildInstance, ...]:
    return tuple(
        _instance_child_row(info, expansion, child, calls)
        for child in _direct_instance_children(info, expansion, instance)
    )


def _instance_child_row(
    info: _UnitInfo,
    expansion: StorageExpansion,
    child: ExpandedModuleInstance,
    calls: tuple[ResolvedCall, ...],
) -> ContractChildInstance:
    outcome = adapt_expanded_module_instance(child, scope="instantiation")
    bindings = tuple(
        _child_binding(
            binding,
            child,
            expansion.inventory.locations,
        )
        for binding in child.parameter_bindings
    )
    child_calls = tuple(_contract_call(call) for call in _child_calls(info, child, calls))
    return ContractChildInstance(
        owner=child.unit,
        path=child.path,
        name=child.name,
        kind=_instance_kind_text(child.kind),
        moduletype_name=child.moduletype_name,
        moduletype_owner=child.moduletype_owner,
        span=child.span,
        outcome=outcome,
        bindings=bindings,
        calls=child_calls,
    )


def _child_binding(
    binding: ResolvedParameterBinding,
    child: ExpandedModuleInstance,
    locations: tuple[StorageLocation, ...],
) -> ContractBinding:
    outcome = adapt_resolved_parameter_binding(
        binding,
        owner=child.unit,
        library=child.library,
        path=child.path,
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
    enclosing = _enclosing_moduletype_node(info, node)
    if enclosing is None:
        return (node.path,)
    moduletype_node, relative_path = enclosing
    moduletype_key = moduletype_node.definition_key
    return tuple(
        (*instance.path, *relative_path)
        for instance in expansion.inventory.instances
        if instance.unit == info.unit_key and instance.moduletype_key == moduletype_key
    )


def _scoped_unresolved_facts(
    expansion: StorageExpansion,
    prefixes: tuple[tuple[str, ...], ...],
) -> tuple[StorageUnresolvedFact, ...]:
    return tuple(
        fact
        for fact in expansion.inventory.unresolved
        if fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        or any(_path_has_prefix(fact.path, prefix) for prefix in prefixes)
    )


def _unresolved_rows_from_facts(facts: Sequence[StorageUnresolvedFact]) -> tuple[ContractUnresolved, ...]:
    return tuple(
        ContractUnresolved(
            kind=fact.kind,
            path=fact.path,
            owner=fact.unit,
            program=fact.program,
            outcome=adapt_storage_unresolved_fact(fact),
            detail=fact.detail,
            span=fact.span,
        )
        for fact in facts
    )


def _unresolved_rows(
    expansion: StorageExpansion,
    prefixes: tuple[tuple[str, ...], ...],
) -> tuple[ContractUnresolved, ...]:
    return _unresolved_rows_from_facts(_scoped_unresolved_facts(expansion, prefixes))


class _OutcomeTally:
    __slots__ = ("_counts",)

    def __init__(self) -> None:
        self._counts: dict[tuple[str, str], int] = {}

    def add(self, kind: OutcomeKind, reason: OutcomeReason, count: int = 1) -> None:
        key = (kind.value, reason.value)
        self._counts[key] = self._counts.get(key, 0) + count

    def add_outcome(self, outcome: ResolutionOutcome) -> None:
        self.add(outcome.kind, outcome.reason)

    def counts(self) -> tuple[ContractOutcomeCount, ...]:
        return tuple(
            ContractOutcomeCount(kind=kind, reason=reason, count=self._counts[(kind, reason)])
            for kind, reason in sorted(self._counts)
        )


def _unresolved_shown_limit(
    total: int,
    *,
    unresolved_limit: int | None,
    unresolved_all: bool,
    show_unresolved: bool,
    summary: bool,
) -> int:
    if summary and not (show_unresolved or unresolved_all or unresolved_limit is not None):
        return 0
    if unresolved_all:
        return total
    limit = DEFAULT_UNRESOLVED_LIMIT if unresolved_limit is None else unresolved_limit
    return min(limit, total)


def _unresolved_groups_and_total(
    tally: _OutcomeTally,
    facts: tuple[StorageUnresolvedFact, ...],
) -> tuple[tuple[ContractUnresolvedGroup, ...], int]:
    reason_counts: dict[str, int] = {}
    for fact in facts:
        kind, reason = adapt_storage_unresolved_fact_key(fact)
        tally.add(kind, reason)
        reason_counts[reason.value] = reason_counts.get(reason.value, 0) + 1
    groups = tuple(
        ContractUnresolvedGroup(reason=reason, count=reason_counts[reason]) for reason in sorted(reason_counts)
    )
    return groups, len(facts)


def _summarize_unresolved_facts(
    tally: _OutcomeTally,
    facts: tuple[StorageUnresolvedFact, ...],
    *,
    unresolved_limit: int | None,
    unresolved_all: bool,
    show_unresolved: bool,
) -> tuple[tuple[ContractUnresolvedGroup, ...], int, tuple[ContractUnresolved, ...]]:
    groups, total = _unresolved_groups_and_total(tally, facts)
    limit = _unresolved_shown_limit(
        total,
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        show_unresolved=show_unresolved,
        summary=True,
    )
    return groups, total, _unresolved_rows_from_facts(facts[:limit])


def _validate_summary_declarations(context: _ScopeContext) -> None:
    for declaration in context.formals_scope.parameters:
        _require_variable(declaration)
    parameter_names = context.variables_scope.parameter_names
    for key, declaration in context.variables_scope.declarations.items():
        if key in parameter_names:
            continue
        _require_variable(declaration)


def _tally_definition_outcomes(
    tally: _OutcomeTally,
    index: ProjectIndex,
    info: _UnitInfo,
    scope: LexicalScope,
    node: ModuleNode,
    *,
    wanted: str | None,
) -> None:
    if wanted is None:
        formal_count = len(scope.parameters)
    else:
        formal_count = sum(1 for declaration in scope.parameters if fold_identifier(declaration.name) == wanted)
    if formal_count:
        tally.add(OutcomeKind.UNPROVEN, OutcomeReason.PARAMETER_UNRESOLVED, formal_count)
    for facet in _mapping_facets(
        scope,
        instance=None,
        unit_key=info.unit_key,
        library=info.library,
        build_outcome=False,
    ):
        declaration = facet.mapping.target_declaration
        formal_name = None if declaration is None else declaration.name
        if wanted is not None and (formal_name is None or fold_identifier(formal_name) != wanted):
            continue
        tally.add(facet.kind, facet.reason)
    for child in _definition_child_facets(index, info, node):
        tally.add(child.kind, child.reason)


@dataclass(frozen=True, slots=True)
class _DefinitionSummaryFacts:
    scope_path: tuple[str, ...]
    module_kind: str
    outcomes: tuple[ContractOutcomeCount, ...]
    groups: tuple[ContractUnresolvedGroup, ...]
    unresolved_facts: tuple[StorageUnresolvedFact, ...]
    budget_exhausted: bool


def _definition_summary_facts(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    context: _ScopeContext,
    node: ModuleNode,
    *,
    wanted: str | None,
) -> _DefinitionSummaryFacts:
    _validate_summary_declarations(context)
    tally = _OutcomeTally()
    tally.add(OutcomeKind.RESOLVED, OutcomeReason.NONE)
    _tally_definition_outcomes(tally, index, info, context.formals_scope, node, wanted=wanted)
    unresolved_facts = _scoped_unresolved_facts(expansion, _definition_unresolved_prefixes(info, expansion, node))
    groups, _total = _unresolved_groups_and_total(tally, unresolved_facts)
    return _DefinitionSummaryFacts(
        scope_path=context.variables_scope.module_path,
        module_kind=context.formals_scope.kind.value,
        outcomes=tally.counts(),
        groups=groups,
        unresolved_facts=unresolved_facts,
        budget_exhausted=expansion.budget_exhausted,
    )


def _definition_context(
    index: ProjectIndex,
    info: _UnitInfo,
    node: ModuleNode,
    selector: ModuleSelector | None,
) -> tuple[LexicalScope, _ScopeContext]:
    scope_path = _scope_path_for_tree_path(node.path)
    scope = index.scope_graph(info.unit_key).scope_at(scope_path).scope
    if scope is None:
        label = selector.display if selector is not None else ".".join(node.path)
        raise ContractQueryError(f"module {label!r} has no lexical scope")
    return scope, _ScopeContext(
        formals_scope=scope,
        variables_scope=scope,
        mapping_scope=scope,
        owner_unit=info.unit_key,
        owner_library=info.library,
        tree_module_path=node.path,
        definition_key=node.definition_key,
    )


def _definition_contract_summary(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    node: ModuleNode,
    selector: ModuleSelector | None,
    *,
    formal: str | None,
    unresolved_limit: int | None,
    unresolved_all: bool,
    show_unresolved: bool,
) -> ModuleContract:
    _scope, context = _definition_context(index, info, node, selector)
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
    wanted = None if formal is None else fold_identifier(formal)
    facts = _definition_summary_facts(index, info, expansion, context, node, wanted=wanted)
    total = len(facts.unresolved_facts)
    limit = _unresolved_shown_limit(
        total,
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        show_unresolved=show_unresolved,
        summary=True,
    )
    shown = _unresolved_rows_from_facts(facts.unresolved_facts[:limit])
    contract = ModuleContract(
        subject_kind=ContractSubjectKind.DEFINITION,
        subject_name=node.name,
        unit=info.unit_key,
        program=info.program,
        library=info.library,
        source=info.source,
        file=info.file,
        module_path=node.path,
        scope_path=facts.scope_path,
        instance_path=None,
        module_kind=facts.module_kind,
        definition_key=node.definition_key,
        moduletype_name=node.name if node.kind is ModuleNodeKind.MODULE_TYPE else None,
        moduletype_owner=info.unit_key if node.kind is ModuleNodeKind.MODULE_TYPE else None,
        span=span,
        outcome=outcome,
        formals=(),
        variables=(),
        mappings=(),
        children=(),
        unresolved=(),
        budget_exhausted=facts.budget_exhausted,
    )
    return _project_contract(
        contract,
        outcomes=facts.outcomes,
        groups=facts.groups,
        total=total,
        shown=shown,
        summary=True,
    )


def definition_contract_projection(
    project: SattLineProject | ProjectIndex,
    *,
    unit: str,
    module_path: str | Sequence[str] | None = None,
    budget: StorageBudget | None = None,
) -> JsonObject:
    """Return the canonical normalized summary payload for one definition.

    The result has the same non-identity fields as
    ``normalize_contract(module_contract(..., summary=True))`` without building
    the detailed contract rows or a ``ModuleContract`` object. Related search
    hashes this projection to compare definitions.
    """
    index = _split_project(project)
    parsed_module = _parse_selector(module_path, label="module")
    info = _resolve_unit(index, unit)
    node = _resolve_definition_node(info, parsed_module)
    _scope, context = _definition_context(index, info, node, parsed_module)
    expansion = index.storage_expansion(
        info.unit_key,
        budget=budget,
        scope=_definition_expansion_scope(info, node),
    )
    facts = _definition_summary_facts(index, info, expansion, context, node, wanted=None)
    total = len(facts.unresolved_facts)
    truncated = total > 0
    outcomes_payload: list[JsonValue] = [
        {"kind": item.kind, "reason": item.reason, "count": item.count} for item in facts.outcomes
    ]
    groups_payload: list[JsonValue] = [{"reason": item.reason, "count": item.count} for item in facts.groups]
    summary_groups_payload: list[JsonValue] = [{"reason": item.reason, "count": item.count} for item in facts.groups]
    return {
        "subject_kind": ContractSubjectKind.DEFINITION.value,
        "module_kind": facts.module_kind,
        "formals": [],
        "variables": [],
        "mappings": [],
        "children": [],
        "unresolved": [],
        "budget_exhausted": facts.budget_exhausted,
        "unresolved_summary": groups_payload,
        "unresolved_total": total,
        "unresolved_truncated": truncated,
        "summary": {
            "outcomes": outcomes_payload,
            "unresolved_by_reason": summary_groups_payload,
            "unresolved_total": total,
            "unresolved_shown": 0,
            "unresolved_truncated": truncated,
            "budget_exhausted": facts.budget_exhausted,
        },
    }


def _tally_instance_mappings(
    tally: _OutcomeTally,
    context: _ScopeContext,
    info: _UnitInfo,
    instance: ExpandedModuleInstance,
    *,
    wanted: str | None,
) -> dict[str, tuple[OutcomeKind, OutcomeReason]]:
    selected: dict[str, tuple[OutcomeKind, OutcomeReason]] = {}
    for facet in _mapping_facets(
        context.mapping_scope,
        instance=instance,
        unit_key=info.unit_key,
        library=info.library,
        build_outcome=False,
    ):
        declaration = facet.mapping.target_declaration
        formal_name = None if declaration is None else declaration.name
        if wanted is not None and (formal_name is None or fold_identifier(formal_name) != wanted):
            continue
        tally.add(facet.kind, facet.reason)
        if facet.mapping.selected and formal_name is not None:
            selected.setdefault(fold_identifier(formal_name), (facet.kind, facet.reason))
    return selected


def _tally_instance_formals(
    tally: _OutcomeTally,
    context: _ScopeContext,
    selected: dict[str, tuple[OutcomeKind, OutcomeReason]],
    *,
    wanted: str | None,
) -> None:
    for declaration in context.formals_scope.parameters:
        folded = fold_identifier(declaration.name)
        if wanted is not None and folded != wanted:
            continue
        binding = selected.get(folded)
        if binding is None:
            tally.add(OutcomeKind.UNRESOLVED, OutcomeReason.SOURCE_MISSING)
        else:
            tally.add(binding[0], binding[1])


def _tally_instance_children(
    tally: _OutcomeTally,
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    instance: ExpandedModuleInstance,
    *,
    wanted: str | None,
) -> None:
    children = _direct_instance_children(info, expansion, instance)
    if not children:
        return
    calls = index.instance_calls_for_expansion(expansion)
    for child in children:
        kind, reason = adapt_expanded_module_instance_key(child)
        tally.add(kind, reason)
        for binding in child.parameter_bindings:
            if wanted is not None and fold_identifier(binding.formal_name) != wanted:
                continue
            binding_kind, binding_reason = adapt_resolved_parameter_binding_key(binding)
            tally.add(binding_kind, binding_reason)
        for call in _child_calls(info, child, calls):
            call_kind, call_reason = adapt_resolved_call_key(call)
            tally.add(call_kind, call_reason)


def _instance_contract_summary(
    index: ProjectIndex,
    info: _UnitInfo,
    expansion: StorageExpansion,
    selector: ModuleSelector,
    *,
    formal: str | None,
    unresolved_limit: int | None,
    unresolved_all: bool,
    show_unresolved: bool,
) -> ModuleContract:
    wanted_selector = selector.parts
    instance = next(
        (
            item
            for item in expansion.inventory.instances
            if item.unit == info.unit_key and _canonical_path(item.path) == wanted_selector
        ),
        None,
    )
    if instance is None:
        raise ContractQueryError(f"instance {selector.display!r} is not in the loaded project")
    context = _instance_context(index, info, expansion, instance)
    outcome = adapt_expanded_module_instance(instance, scope=context.mapping_scope.kind.value)
    _validate_summary_declarations(context)
    tally = _OutcomeTally()
    tally.add_outcome(outcome)
    wanted = None if formal is None else fold_identifier(formal)
    selected = _tally_instance_mappings(tally, context, info, instance, wanted=wanted)
    _tally_instance_formals(tally, context, selected, wanted=wanted)
    _tally_instance_children(tally, index, info, expansion, instance, wanted=wanted)
    facts = _scoped_unresolved_facts(expansion, (instance.path,))
    groups, total, shown = _summarize_unresolved_facts(
        tally,
        facts,
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        show_unresolved=show_unresolved,
    )
    contract = ModuleContract(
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
        formals=(),
        variables=(),
        mappings=(),
        children=(),
        unresolved=(),
        budget_exhausted=expansion.budget_exhausted,
    )
    return _project_contract(
        contract,
        outcomes=tally.counts(),
        groups=groups,
        total=total,
        shown=shown,
        summary=True,
    )


def _project_contract(
    contract: ModuleContract,
    *,
    outcomes: tuple[ContractOutcomeCount, ...],
    groups: tuple[ContractUnresolvedGroup, ...],
    total: int,
    shown: tuple[ContractUnresolved, ...],
    summary: bool,
) -> ModuleContract:
    truncated = len(shown) < total
    summary_value = ContractSummary(
        outcomes=outcomes,
        unresolved_by_reason=groups,
        unresolved_total=total,
        unresolved_shown=len(shown),
        unresolved_truncated=truncated,
        budget_exhausted=contract.budget_exhausted,
    )
    if summary:
        contract = replace(contract, formals=(), variables=(), mappings=(), children=())
    return replace(
        contract,
        unresolved=shown,
        unresolved_summary=groups,
        unresolved_total=total,
        unresolved_truncated=truncated,
        summary=summary_value,
    )


def _finalize_contract(
    contract: ModuleContract,
    *,
    unresolved_limit: int | None,
    unresolved_all: bool,
    show_unresolved: bool,
    unresolved_group_by: str,
    summary: bool,
) -> ModuleContract:
    del unresolved_group_by
    total = len(contract.unresolved)
    groups = _unresolved_groups(contract.unresolved)
    outcomes = _outcome_counts(contract)
    limit = _unresolved_shown_limit(
        total,
        unresolved_limit=unresolved_limit,
        unresolved_all=unresolved_all,
        show_unresolved=show_unresolved,
        summary=summary,
    )
    shown = contract.unresolved[:limit]
    return _project_contract(
        contract,
        outcomes=outcomes,
        groups=groups,
        total=total,
        shown=shown,
        summary=summary,
    )


def _unresolved_groups(unresolved: tuple[ContractUnresolved, ...]) -> tuple[ContractUnresolvedGroup, ...]:
    counts: dict[str, int] = {}
    for item in unresolved:
        reason = item.outcome.reason.value
        counts[reason] = counts.get(reason, 0) + 1
    return tuple(ContractUnresolvedGroup(reason=reason, count=counts[reason]) for reason in sorted(counts))


def _outcome_counts(contract: ModuleContract) -> tuple[ContractOutcomeCount, ...]:
    counts: dict[tuple[str, str], int] = {}

    def add(outcome: ResolutionOutcome) -> None:
        key = (outcome.kind.value, outcome.reason.value)
        counts[key] = counts.get(key, 0) + 1

    add(contract.outcome)
    for formal in contract.formals:
        add(formal.binding)
    for mapping in contract.mappings:
        add(mapping.outcome)
    for child in contract.children:
        add(child.outcome)
        for binding in child.bindings:
            add(binding.outcome)
        for call in child.calls:
            add(call.outcome)
    for unresolved in contract.unresolved:
        add(unresolved.outcome)
    return tuple(
        ContractOutcomeCount(kind=kind, reason=reason, count=counts[(kind, reason)]) for kind, reason in sorted(counts)
    )


def _filter_formal(contract: ModuleContract, formal: str) -> ModuleContract:
    wanted = fold_identifier(formal)
    formals = tuple(item for item in contract.formals if fold_identifier(item.name) == wanted)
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
