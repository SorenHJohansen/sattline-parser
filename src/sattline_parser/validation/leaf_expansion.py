"""Reusable leaf expansion over the canonical record type graph.

The core walks a declared root datatype through its record fields and reports
every structural gap through a policy-free :class:`LeafExpansionIssue` tuple.
It serves the public expansion operation, the legacy ``TypeGraph`` leaf helper,
and project storage expansion; no consumer walks record fields on its own.

Issue order is deterministic and follows the active traversal:

* ``LeafOrder.SOURCE`` (the default) is depth-first in record field source
  order. A record issue is reported when its type is reached, before any of its
  fields; sibling branches follow in source order.
* ``LeafOrder.LEGACY`` preserves the historical helper order: scalar fields of
  a record are yielded before its nested records, and nested records are
  visited in reverse source order.

Only immutable structural results and the issue evidence tuple are cached, on
the immutable graph instance. The cache key carries the graph token, the
requested owner key, the root type, and every option. Callbacks are never
cached and the same issues are replayed to every callback invocation. The
cache is bounded per graph and is never process-global.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from sattline_parser.models.ast_model import ScalarDatatype, Variable
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import OutcomeCandidate, OutcomeReason

if TYPE_CHECKING:
    from sattline_parser.validation.type_graph import (
        FieldDef,
        OwnerKey,
        RecordDef,
        RecordOwner,
        TypeGraph,
    )


class LeafOrder(StrEnum):
    """Deterministic traversal order for one leaf expansion."""

    SOURCE = "source"
    LEGACY = "legacy"


class LeafIssueKind(StrEnum):
    """Closed issue kinds reported by leaf expansion."""

    CYCLE = "cycle"
    UNKNOWN_RECORD = "unknown_record"
    AMBIGUOUS_RECORD = "ambiguous_record"
    OPAQUE_TYPE = "opaque_type"
    UNKNOWN_FIELD = "unknown_field"
    UNPROVEN_SHAPE = "unproven_shape"


@dataclass(frozen=True, slots=True)
class LeafExpansionIssue:
    """One structural gap encountered while expanding record fields.

    ``owner`` names the record owner, ``path`` names the field path where the
    gap occurred, and ``cause`` is the closed shared outcome reason. The issue
    carries no severity, rule, or policy verdict.
    """

    kind: LeafIssueKind
    owner: RecordOwner
    path: tuple[str, ...]
    cause: OutcomeReason
    record: str | None = None
    field: str | None = None
    detail: str | None = None
    candidates: tuple[OutcomeCandidate, ...] = ()


@dataclass(frozen=True, slots=True)
class LeafPath:
    """One structural leaf path produced by leaf expansion."""

    path: tuple[str, ...]
    datatype: ScalarDatatype | str
    owner: RecordOwner | None = None
    modifiers: tuple[str, ...] = ()
    const: bool = False
    state: bool | None = None
    declaration: Variable | None = None
    terminal: bool = False

    @property
    def datatype_text(self) -> str:
        """The leaf datatype as text."""
        return self.datatype.value if isinstance(self.datatype, ScalarDatatype) else str(self.datatype)


@dataclass(frozen=True, slots=True)
class LeafExpansionOptions:
    """Options that identify one structural leaf expansion."""

    order: LeafOrder = LeafOrder.SOURCE
    emit_terminal_paths: bool = False
    max_depth: int | None = None
    field_path: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.max_depth is not None and self.max_depth < 0:
            raise ValueError(f"max_depth must be non-negative, got {self.max_depth}")


@dataclass(frozen=True, slots=True)
class LeafExpansion:
    """Immutable structural leaf expansion result and its issue evidence."""

    leaves: tuple[LeafPath, ...]
    issues: tuple[LeafExpansionIssue, ...]

    @property
    def has_issues(self) -> bool:
        return bool(self.issues)

    @property
    def paths(self) -> tuple[tuple[str, ...], ...]:
        return tuple(leaf.path for leaf in self.leaves)


@dataclass(frozen=True, slots=True)
class _Work:
    type_name: ScalarDatatype | str
    path: tuple[str, ...]
    owner: OwnerKey | None
    ancestors: frozenset[tuple[OwnerKey, str]]
    depth: int
    modifiers: tuple[str, ...]
    const: bool
    state: bool | None
    declaration: Variable | None


@dataclass(frozen=True, slots=True)
class _ResolvedStep:
    record: RecordDef
    owner: RecordOwner


@dataclass(frozen=True, slots=True)
class _IssueStep:
    kind: LeafIssueKind
    cause: OutcomeReason
    owner: RecordOwner
    detail: str
    record_name: str
    candidates: tuple[OutcomeCandidate, ...] = ()


type _RecordStep = _ResolvedStep | _IssueStep


@dataclass(frozen=True, slots=True)
class _PrefixResult:
    work: _Work | None
    issues: tuple[LeafExpansionIssue, ...]


def _as_scalar(datatype: ScalarDatatype | str) -> ScalarDatatype | None:
    if isinstance(datatype, ScalarDatatype):
        return datatype
    try:
        return ScalarDatatype.from_any(datatype)
    except ValueError:
        return None


def _root_type_key(root_type: ScalarDatatype | str) -> tuple[str, str]:
    if isinstance(root_type, ScalarDatatype):
        return ("scalar", root_type.value)
    return ("record", str(root_type))


def _resolve_record_step(
    graph: TypeGraph,
    type_name: str,
    owner_key: OwnerKey | None,
) -> _RecordStep:
    candidate = graph.resolve_record_candidate(type_name, owner_key)
    requested = graph.public_owner_for_key(owner_key)
    if candidate.ambiguous:
        candidates = tuple(graph.candidate_for_record(item) for item in candidate.candidates)
        return _IssueStep(
            kind=LeafIssueKind.AMBIGUOUS_RECORD,
            cause=OutcomeReason.AMBIGUOUS_CANDIDATES,
            owner=requested,
            detail=f"ambiguous local record {type_name!r}",
            record_name=type_name,
            candidates=candidates,
        )
    record = candidate.record
    if record is None:
        return _IssueStep(
            kind=LeafIssueKind.UNKNOWN_RECORD,
            cause=OutcomeReason.UNKNOWN_DATATYPE,
            owner=requested,
            detail=f"unknown record datatype {type_name!r}",
            record_name=type_name,
        )
    owner = graph.public_owner_for_key(record.owner)
    if record.shape_kind.value == "opaque":
        return _IssueStep(
            kind=LeafIssueKind.OPAQUE_TYPE,
            cause=OutcomeReason.UNPROVEN_SHAPE,
            owner=owner,
            detail=f"opaque record type {record.name!r} has no field shape",
            record_name=record.name,
        )
    if not record.shape_known:
        return _IssueStep(
            kind=LeafIssueKind.UNPROVEN_SHAPE,
            cause=OutcomeReason.UNMODELED_RECORD,
            owner=owner,
            detail=f"record shape for {record.name!r} is not modelled",
            record_name=record.name,
        )
    return _ResolvedStep(record=record, owner=owner)


def _issue(
    kind: LeafIssueKind,
    owner: RecordOwner,
    path: tuple[str, ...],
    cause: OutcomeReason,
    *,
    record: str | None = None,
    field: str | None = None,
    detail: str | None = None,
    candidates: tuple[OutcomeCandidate, ...] = (),
) -> LeafExpansionIssue:
    return LeafExpansionIssue(
        kind=kind,
        owner=owner,
        path=path,
        cause=cause,
        record=record,
        field=field,
        detail=detail,
        candidates=candidates,
    )


def _step_issue(step: _IssueStep, path: tuple[str, ...]) -> LeafExpansionIssue:
    return _issue(
        step.kind,
        step.owner,
        path,
        step.cause,
        record=step.record_name,
        detail=step.detail,
        candidates=step.candidates,
    )


def _child_work(
    graph: TypeGraph,
    work: _Work,
    record: RecordDef,
    record_key: tuple[OwnerKey, str],
    field: FieldDef,
) -> _Work:
    return _Work(
        type_name=field.datatype,
        path=(*work.path, field.name),
        owner=record.owner,
        ancestors=work.ancestors | {record_key},
        depth=work.depth + 1,
        modifiers=graph.merge_modifiers(work.modifiers, field.modifiers),
        const=work.const or bool(field.const),
        state=field.state,
        declaration=field.variable,
    )


def _leaf_for_work(work: _Work, graph: TypeGraph, *, datatype: ScalarDatatype | str, terminal: bool) -> LeafPath:
    return LeafPath(
        path=work.path,
        datatype=datatype,
        owner=graph.public_owner_for_key(work.owner),
        modifiers=work.modifiers,
        const=work.const,
        state=work.state,
        declaration=work.declaration,
        terminal=terminal,
    )


def _resolve_prefix(
    graph: TypeGraph,
    root_type: ScalarDatatype | str,
    owner_key: OwnerKey | None,
    options: LeafExpansionOptions,
) -> _PrefixResult:
    prefix_path: tuple[str, ...] = ()
    work_type: ScalarDatatype | str = root_type
    work_owner = owner_key
    work_ancestors: frozenset[tuple[OwnerKey, str]] = frozenset()
    work_depth = 0
    work_modifiers: tuple[str, ...] = ()
    work_const = False
    work_state: bool | None = None
    work_declaration: Variable | None = None
    for raw_name in options.field_path:
        if options.max_depth is not None and work_depth > options.max_depth:
            owner = graph.public_owner_for_key(work_owner)
            return _PrefixResult(
                work=None,
                issues=(
                    _issue(
                        LeafIssueKind.UNPROVEN_SHAPE,
                        owner,
                        prefix_path,
                        OutcomeReason.BUDGET_LIMIT,
                        record=str(work_type),
                        detail=f"expansion depth exceeds {options.max_depth}",
                    ),
                ),
            )
        scalar = _as_scalar(work_type)
        if scalar is not None:
            owner = graph.public_owner_for_key(work_owner)
            return _PrefixResult(
                work=None,
                issues=(
                    _issue(
                        LeafIssueKind.UNKNOWN_FIELD,
                        owner,
                        (*prefix_path, raw_name),
                        OutcomeReason.UNKNOWN_FIELD,
                        field=raw_name,
                        detail=f"field access on scalar datatype {scalar.value!r}",
                    ),
                ),
            )
        step = _resolve_record_step(graph, str(work_type), work_owner)
        if isinstance(step, _IssueStep):
            return _PrefixResult(work=None, issues=(_step_issue(step, prefix_path),))
        record = step.record
        record_key = (record.owner, fold_identifier(record.name))
        if record_key in work_ancestors:
            owner = graph.public_owner_for_key(record.owner)
            return _PrefixResult(
                work=None,
                issues=(
                    _issue(
                        LeafIssueKind.CYCLE,
                        owner,
                        prefix_path,
                        OutcomeReason.RECORD_CYCLE,
                        record=record.name,
                        detail=f"record cycle through {record.name!r}",
                    ),
                ),
            )
        work_ancestors = work_ancestors | {record_key}
        field = record.fields_by_key.get(fold_identifier(raw_name))
        if field is None:
            owner = graph.public_owner_for_key(record.owner)
            return _PrefixResult(
                work=None,
                issues=(
                    _issue(
                        LeafIssueKind.UNKNOWN_FIELD,
                        owner,
                        (*prefix_path, raw_name),
                        OutcomeReason.UNKNOWN_FIELD,
                        record=record.name,
                        field=raw_name,
                        detail=f"unknown field {raw_name!r} on record {record.name!r}",
                    ),
                ),
            )
        prefix_path = (*prefix_path, field.name)
        work_modifiers = graph.merge_modifiers(work_modifiers, field.modifiers)
        work_const = work_const or bool(field.const)
        work_state = field.state
        work_declaration = field.variable
        work_type = field.datatype
        work_owner = record.owner
        work_depth += 1
    return _PrefixResult(
        work=_Work(
            type_name=work_type,
            path=prefix_path,
            owner=work_owner,
            ancestors=work_ancestors,
            depth=work_depth,
            modifiers=work_modifiers,
            const=work_const,
            state=work_state,
            declaration=work_declaration,
        ),
        issues=(),
    )


def _step_work(
    graph: TypeGraph,
    work: _Work,
    options: LeafExpansionOptions,
) -> tuple[tuple[LeafPath, ...], LeafExpansionIssue | None, tuple[_Work, ...]]:
    if options.max_depth is not None and work.depth > options.max_depth:
        owner = graph.public_owner_for_key(work.owner)
        issue = _issue(
            LeafIssueKind.UNPROVEN_SHAPE,
            owner,
            work.path,
            OutcomeReason.BUDGET_LIMIT,
            record=str(work.type_name),
            detail=f"expansion depth exceeds {options.max_depth}",
        )
        terminal = (
            (_leaf_for_work(work, graph, datatype=work.type_name, terminal=True),)
            if options.emit_terminal_paths
            else ()
        )
        return terminal, issue, ()
    scalar = _as_scalar(work.type_name)
    if scalar is not None:
        return (_leaf_for_work(work, graph, datatype=scalar, terminal=False),), None, ()
    step = _resolve_record_step(graph, str(work.type_name), work.owner)
    if isinstance(step, _IssueStep):
        issue = _step_issue(step, work.path)
        terminal = (
            (_leaf_for_work(work, graph, datatype=step.record_name, terminal=True),)
            if options.emit_terminal_paths
            else ()
        )
        return terminal, issue, ()
    record = step.record
    record_key = (record.owner, fold_identifier(record.name))
    if record_key in work.ancestors:
        owner = graph.public_owner_for_key(record.owner)
        issue = _issue(
            LeafIssueKind.CYCLE,
            owner,
            work.path,
            OutcomeReason.RECORD_CYCLE,
            record=record.name,
            detail=f"record cycle through {record.name!r}",
        )
        terminal = (
            (_leaf_for_work(work, graph, datatype=record.name, terminal=True),) if options.emit_terminal_paths else ()
        )
        return terminal, issue, ()
    fields = tuple(record.fields_by_key.values())
    if not fields:
        terminal = (
            (_leaf_for_work(work, graph, datatype=record.name, terminal=True),) if options.emit_terminal_paths else ()
        )
        return terminal, None, ()
    if options.order is LeafOrder.SOURCE:
        return (), None, tuple(_child_work(graph, work, record, record_key, field) for field in reversed(fields))
    leaves: list[LeafPath] = []
    nested: list[_Work] = []
    for field in fields:
        child = _child_work(graph, work, record, record_key, field)
        field_scalar = _as_scalar(field.datatype)
        if field_scalar is not None:
            leaves.append(_leaf_for_work(child, graph, datatype=field_scalar, terminal=False))
        else:
            nested.append(child)
    return tuple(leaves), None, tuple(nested)


def _build_leaf_expansion(
    graph: TypeGraph,
    root_type: ScalarDatatype | str,
    owner_key: OwnerKey | None,
    options: LeafExpansionOptions,
) -> LeafExpansion:
    leaves: list[LeafPath] = []
    issues: list[LeafExpansionIssue] = []
    if options.field_path:
        prefix = _resolve_prefix(graph, root_type, owner_key, options)
        if prefix.work is None:
            return LeafExpansion(leaves=(), issues=prefix.issues)
        root_work = prefix.work
    else:
        root_work = _Work(
            type_name=root_type,
            path=(),
            owner=owner_key,
            ancestors=frozenset(),
            depth=0,
            modifiers=(),
            const=False,
            state=None,
            declaration=None,
        )
    stack: list[_Work] = [root_work]
    while stack:
        work = stack.pop()
        step_leaves, issue, children = _step_work(graph, work, options)
        leaves.extend(step_leaves)
        if issue is not None:
            issues.append(issue)
        stack.extend(children)
    return LeafExpansion(leaves=tuple(leaves), issues=tuple(issues))


def expand_leaf_paths_for_key(
    graph: TypeGraph,
    root_type: ScalarDatatype | str,
    *,
    owner_key: OwnerKey | None,
    options: LeafExpansionOptions = LeafExpansionOptions(),
) -> LeafExpansion:
    """Internal owner-key entry point shared by project storage and adapters."""
    cache_key = (graph.graph_token, owner_key, _root_type_key(root_type), options)
    cached = graph.leaf_cache_get(cache_key)
    if isinstance(cached, LeafExpansion):
        return cached
    expansion = _build_leaf_expansion(graph, root_type, owner_key, options)
    graph.leaf_cache_put(cache_key, expansion)
    return expansion


__all__ = [
    "LeafExpansion",
    "LeafExpansionIssue",
    "LeafExpansionOptions",
    "LeafIssueKind",
    "LeafOrder",
    "LeafPath",
    "expand_leaf_paths_for_key",
]
