"""Project query helpers and conservative structural search.

Structural search matches parsed AST nodes in loaded project units. A pattern
is deterministic JSON data naming one AST node kind and exact constraints on its
fields:

.. code-block:: json

    {"node": "Assignment", "fields": {"target": {"node": "VarRef", "fields": {"name": "Flag"}}}}

Supported field constraints are exact JSON scalars (string, number, boolean, or
``null``), a nested node pattern object with ``node`` (and optional ``fields``),
``{"length": N}`` for an exact sequence length, and ``{"items": [...]}`` for an
exact sequence element-by-element match. No wildcard, regular expression,
approximate number, substring, or alternative construct is accepted, and
duplicate object keys are rejected. Unsupported or ambiguous constructs raise
:class:`PatternSyntaxError` as a usage error instead of producing an
approximate match.

The search walks the AST through the public model walker, never formatted
source text. Each match carries ownership, module and structural paths, the
node span, node and pattern evidence, and the shared
:class:`~sattline_parser.outcomes.ResolutionOutcome` when the matched node has a
project index fact for it.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar, Protocol, TypeGuard

import sattline_parser.ast as ast_module
from sattline_parser.ast import (
    BasePicture,
    DataType,
    FrameModule,
    FrozenMapping,
    FuncCall,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
    VarRef,
    WalkEvent,
    walk,
)
from sattline_parser.models._reflection import dataclass_field_value
from sattline_parser.module_selectors import ModuleSelector, parse_module_selector
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import ResolutionOutcome
from sattline_parser.serialization import to_jsonable

from .identity import UnitIdentity
from .index import ProjectIndex
from .introspection import (
    ReferenceOrigin,
    ResolvedCall,
    ResolvedReference,
)
from .models import SattLineProgram
from .outcome_adapters import adapt_resolved_call, adapt_resolved_reference
from .ownership import program_ownership
from .project import SattLineProject

__all__ = [
    "PatternSyntaxError",
    "SequenceItems",
    "SequenceLength",
    "StructuralMatch",
    "StructuralPattern",
    "StructuralSearchError",
    "StructuralSearchResult",
    "parse_structural_pattern",
    "search_structural",
    "structural_node_catalog",
]

_MAX_PATTERN_DEPTH = 32

#: Node class names the public AST walker can emit.
_NODE_NAMES: tuple[str, ...] = (
    "Alignment",
    "AssignClause",
    "Assignment",
    "BasePicture",
    "BinOp",
    "BoolOp",
    "ClippingClause",
    "CodeComment",
    "ColourSpec",
    "Compare",
    "DataType",
    "EnableClause",
    "Equation",
    "FlagClause",
    "FrameModule",
    "FuncCall",
    "FuncCallStmt",
    "GraphObject",
    "HeaderInfo",
    "IfStmt",
    "InteractObject",
    "LitStringTail",
    "ModuleArguments",
    "ModuleCode",
    "ModuleDef",
    "ModuleHeader",
    "ModuleInViewClause",
    "ModuleMarker",
    "ModuleSection",
    "ModuleTypeDef",
    "ModuleTypeInstance",
    "NotOp",
    "ParameterMapping",
    "PickButton",
    "PolygonPoint",
    "ProcedureCall",
    "SFCAlternative",
    "SFCCodeBlocks",
    "SFCFork",
    "SFCParallel",
    "SFCStep",
    "SFCSubsequence",
    "SFCTransition",
    "SFCTransitionSub",
    "ScaleSelector",
    "Sequence",
    "SingleModule",
    "TailedClause",
    "TernaryOp",
    "UnaryOp",
    "VarRef",
    "VarTail",
    "Variable",
    "ZoomLimits",
)


class _DataclassInstance(Protocol):
    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]


def _is_dataclass_type(value: object) -> TypeGuard[type[_DataclassInstance]]:
    return isinstance(value, type) and dataclasses.is_dataclass(value)


def _node_class(name: str) -> type[object]:
    value = vars(ast_module).get(name)
    if not isinstance(value, type):
        raise TypeError(f"sattline_parser.ast has no class {name!r}")
    return value


def _node_class_map() -> dict[str, type[object]]:
    return {name: _node_class(name) for name in dict.fromkeys(_NODE_NAMES)}


_NODE_CLASSES: dict[str, type[object]] = _node_class_map()


def _node_fields_for(cls: object) -> frozenset[str]:
    if not _is_dataclass_type(cls):
        raise TypeError(f"expected a dataclass node class, got {type(cls).__name__}")
    return frozenset(item.name for item in dataclasses.fields(cls))


def _node_fields() -> dict[str, frozenset[str]]:
    return {name: _node_fields_for(cls) for name, cls in _NODE_CLASSES.items()}


_NODE_FIELDS: dict[str, frozenset[str]] = _node_fields()

_REFERENCE_NODE_KINDS: frozenset[str] = frozenset({"VarRef", "ModuleTypeInstance"})
_CALL_NODE_KINDS: frozenset[str] = frozenset({"FuncCall"})
_RESOLVING_NODE_KINDS: frozenset[str] = _REFERENCE_NODE_KINDS | _CALL_NODE_KINDS


def structural_node_catalog() -> dict[str, tuple[str, ...]]:
    """Supported AST node kinds mapped to their sorted field names."""
    return {name: tuple(sorted(_NODE_FIELDS[name])) for name in sorted(_NODE_CLASSES)}


class PatternSyntaxError(ValueError):
    """A structural pattern is malformed, unsupported, or ambiguous."""


class StructuralSearchError(ValueError):
    """A structural search selector or argument is invalid for the project."""


@dataclass(frozen=True, slots=True)
class SequenceLength:
    """Match a sequence field only when its length equals ``length``."""

    length: int

    def __post_init__(self) -> None:
        if type(self.length) is not int or self.length < 0:
            raise PatternSyntaxError("sequence length must be a non-negative integer")

    def to_json(self) -> dict[str, object]:
        return {"length": self.length}


@dataclass(frozen=True, slots=True)
class SequenceItems:
    """Match a sequence field element by element with no extra or missing items."""

    items: tuple[FieldConstraint, ...]

    def __post_init__(self) -> None:
        if type(self.items) is not tuple:
            raise PatternSyntaxError("sequence items must be a tuple")
        for item in self.items:
            _validate_constraint(item)

    def to_json(self) -> dict[str, object]:
        return {"items": [_constraint_to_json(item) for item in self.items]}


type FieldConstraint = bool | int | float | str | StructuralPattern | SequenceLength | SequenceItems | None


def _empty_fields() -> Mapping[str, FieldConstraint]:
    return FrozenMapping()


@dataclass(frozen=True, slots=True)
class StructuralPattern:
    """One deterministic AST node pattern with exact field constraints."""

    node: str
    fields: Mapping[str, FieldConstraint] = field(default_factory=_empty_fields)

    def __post_init__(self) -> None:
        if type(self.node) is not str or self.node not in _NODE_CLASSES:
            raise PatternSyntaxError(f"unknown or unsupported node kind {self.node!r}")
        validated: dict[str, FieldConstraint] = {}
        for name, constraint in self.fields.items():
            if type(name) is not str:
                raise PatternSyntaxError("pattern field names must be strings")
            if name not in _NODE_FIELDS[self.node]:
                raise PatternSyntaxError(f"unsupported field {name!r} for node {self.node}")
            _validate_constraint(constraint)
            validated[name] = constraint
        object.__setattr__(self, "fields", FrozenMapping(validated))

    def matches(self, node: object) -> bool:
        """Return whether *node* has this exact class and matching field values."""
        cls = _NODE_CLASSES[self.node]
        if type(node) is not cls:
            return False
        return all(
            _matches_constraint(dataclass_field_value(node, name), constraint)
            for name, constraint in self.fields.items()
        )

    def to_json(self) -> dict[str, object]:
        """Return the canonical JSON-ready pattern document."""
        return {
            "node": self.node,
            "fields": {name: _constraint_to_json(value) for name, value in self.fields.items()},
        }


def _validate_constraint(value: object) -> None:
    if isinstance(value, (StructuralPattern, SequenceLength, SequenceItems)):
        return
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PatternSyntaxError("non-finite numbers are not supported in patterns")
        return
    raise PatternSyntaxError(f"unsupported field constraint {type(value).__name__}")


def _constraint_to_json(value: FieldConstraint) -> object:
    if isinstance(value, (StructuralPattern, SequenceLength, SequenceItems)):
        return value.to_json()
    return value


def _is_object_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _matches_constraint(actual: object, constraint: FieldConstraint) -> bool:
    if isinstance(constraint, StructuralPattern):
        return constraint.matches(actual)
    if isinstance(constraint, SequenceLength):
        return _is_object_sequence(actual) and len(actual) == constraint.length
    if isinstance(constraint, SequenceItems):
        if not _is_object_sequence(actual) or len(actual) != len(constraint.items):
            return False
        return all(_matches_constraint(item, part) for item, part in zip(actual, constraint.items, strict=True))
    if constraint is None:
        return actual is None
    if isinstance(constraint, bool):
        return isinstance(actual, bool) and actual == constraint
    if isinstance(constraint, int):
        return isinstance(actual, int) and not isinstance(actual, bool) and actual == constraint
    if isinstance(constraint, float):
        return isinstance(actual, float) and actual == constraint
    if isinstance(actual, Enum):
        return isinstance(actual.value, str) and actual.value == constraint
    return isinstance(actual, str) and actual == constraint


def _pairs_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PatternSyntaxError(f"duplicate pattern key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise PatternSyntaxError(f"unsupported numeric constant {value!r}")


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _compile_pattern(data: object, *, depth: int) -> StructuralPattern:
    if not _is_object_mapping(data):
        raise PatternSyntaxError("pattern must be a JSON object with a 'node' key")
    for key in data:
        if not isinstance(key, str) or key not in {"node", "fields"}:
            raise PatternSyntaxError(f"unsupported pattern key {key!r}")
    if "node" not in data:
        raise PatternSyntaxError("pattern requires a 'node' string")
    node = data["node"]
    if not isinstance(node, str):
        raise PatternSyntaxError("pattern 'node' must be a string")
    raw_fields = data.get("fields", {})
    if not _is_object_mapping(raw_fields):
        raise PatternSyntaxError("pattern 'fields' must be an object")
    fields: dict[str, FieldConstraint] = {}
    for key, value in raw_fields.items():
        if not isinstance(key, str):
            raise PatternSyntaxError("pattern field names must be strings")
        fields[key] = _compile_constraint(value, depth=depth + 1)
    return StructuralPattern(node=node, fields=fields)


def _compile_constraint(value: object, *, depth: int) -> FieldConstraint:
    if depth > _MAX_PATTERN_DEPTH:
        raise PatternSyntaxError("pattern nesting is too deep")
    if isinstance(value, list):
        raise PatternSyntaxError("bare arrays are not supported as field patterns; use {'items': [...]}")
    if _is_object_mapping(value):
        keys = set(value)
        if "node" in keys:
            return _compile_pattern(value, depth=depth)
        if keys == {"length"}:
            length = value["length"]
            if isinstance(length, bool) or not isinstance(length, int):
                raise PatternSyntaxError("sequence 'length' must be a non-negative integer")
            return SequenceLength(length)
        if keys == {"items"}:
            items = value["items"]
            if not _is_object_list(items):
                raise PatternSyntaxError("sequence 'items' must be an array")
            return SequenceItems(tuple(_compile_constraint(item, depth=depth + 1) for item in items))
        printable = ", ".join(sorted(str(key) for key in keys))
        raise PatternSyntaxError(f"unsupported field constraint keys: {printable or '<empty>'}")
    if value is None or isinstance(value, (bool, int, float, str)):
        _validate_constraint(value)
        return value
    raise PatternSyntaxError(f"unsupported field constraint {type(value).__name__}")


def parse_structural_pattern(text: str) -> StructuralPattern:
    """Parse and validate one conservative structural pattern."""
    if type(text) is not str:
        raise PatternSyntaxError("pattern must be JSON text")
    try:
        data = json.loads(
            text,
            object_pairs_hook=_pairs_without_duplicates,
            parse_constant=_reject_constant,
        )
    except PatternSyntaxError:
        raise
    except json.JSONDecodeError as exc:
        raise PatternSyntaxError(f"invalid pattern JSON: {exc.msg} at line {exc.lineno} column {exc.colno}") from exc
    except RecursionError:
        raise PatternSyntaxError("pattern nesting is too deep") from None
    return _compile_pattern(data, depth=0)


@dataclass(frozen=True, slots=True)
class StructuralMatch:
    """One proven structural match with ownership, spans, and resolution evidence."""

    owner: str
    program: str
    library: str | None
    source: str
    file: str | None
    module_path: tuple[str, ...]
    path: tuple[str, ...]
    relation: str
    node_kind: str
    span: SourceSpan | None
    target: str | None
    outcome: ResolutionOutcome | None
    instance_path: tuple[str, ...]
    evidence: Mapping[str, object]

    def to_json(self) -> dict[str, object]:
        span = self.span
        return {
            "owner": self.owner,
            "program": self.program,
            "library": self.library,
            "source": self.source,
            "file": self.file,
            "module_path": list(self.module_path),
            "path": list(self.path),
            "relation": self.relation,
            "node_kind": self.node_kind,
            "span": to_jsonable(span),
            "line": span.line if span is not None else None,
            "column": span.column if span is not None else None,
            "instance_path": list(self.instance_path),
            "target": self.target,
            "outcome": None if self.outcome is None else to_jsonable(self.outcome),
            "evidence": to_jsonable(dict(self.evidence)),
        }

    def to_text(self) -> str:
        source = self.source
        location = f"{source}:{self.span.line}:{self.span.column}" if self.span is not None else source
        module = ".".join(self.module_path) if self.module_path else "-"
        path = "/".join(self.path) if self.path else "-"
        target = self.target if self.target is not None else "-"
        outcome = "-" if self.outcome is None else f"{self.outcome.kind.value}/{self.outcome.reason.value}"
        return f"{location} {self.node_kind} module={module} path={path} target={target} outcome={outcome}"


@dataclass(frozen=True, slots=True)
class StructuralSearchResult:
    """The ordered matches of one structural search."""

    pattern: StructuralPattern
    matches: tuple[StructuralMatch, ...]

    @property
    def count(self) -> int:
        """Number of matches."""
        return len(self.matches)

    def __iter__(self) -> Iterator[StructuralMatch]:
        return iter(self.matches)

    def __len__(self) -> int:
        return len(self.matches)

    def to_json(self) -> dict[str, object]:
        return {
            "pattern": self.pattern.to_json(),
            "matches": [match.to_json() for match in self.matches],
            "count": self.count,
        }


@dataclass(frozen=True, slots=True)
class _UnitRecord:
    owner: str
    program: str
    library: str | None
    source: str
    file: str | None
    program_model: SattLineProgram


@dataclass(frozen=True, slots=True)
class _MatchCandidate:
    record: _UnitRecord
    event: WalkEvent
    path: tuple[str, ...]
    module_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _UnitResolution:
    references: Mapping[tuple[int, int, str], ResolvedReference]
    calls: Mapping[tuple[int, int, str], ResolvedCall]


def _unit_records(project: SattLineProject) -> dict[str, _UnitRecord]:
    ordered = sorted(
        project.programs().items(),
        key=lambda item: (UnitIdentity.of(item[1].name).key, item[0], item[1].name),
    )
    records: dict[str, _UnitRecord] = {}
    used_owners: set[str] = set()
    for mapping_key, program in ordered:
        owner = UnitIdentity.of(program.name).key
        if owner in used_owners:
            owner = f"{owner}\x00{mapping_key}"
        used_owners.add(owner)
        file, library, source = program_ownership(program)
        records[owner] = _UnitRecord(
            owner=owner,
            program=program.name,
            library=library,
            source=source,
            file=file,
            program_model=program,
        )
    return records


def _record_for_program(records: Mapping[str, _UnitRecord], program_name: str) -> _UnitRecord:
    folded = fold_identifier(program_name)
    for record in records.values():
        if fold_identifier(record.program) == folded:
            return record
    raise StructuralSearchError(f"program {program_name!r} is not in the loaded graph")


def _resolution_index(
    index: ProjectIndex,
    owner: str,
    *,
    references: bool = True,
    calls: bool = True,
) -> _UnitResolution:
    reference_map: dict[tuple[int, int, str], ResolvedReference] = {}
    if references:
        for reference in index.references_for(owner):
            span = reference.span
            if span is None or reference.origin is not ReferenceOrigin.SOURCE:
                continue
            reference_map.setdefault((span.start, span.end, fold_identifier(reference.text)), reference)
    call_map: dict[tuple[int, int, str], ResolvedCall] = {}
    if calls:
        for call in index.calls_for(owner):
            span = call.span
            if span is None or call.origin is not ReferenceOrigin.SOURCE:
                continue
            call_map.setdefault((span.start, span.end, fold_identifier(call.name)), call)
    return _UnitResolution(references=reference_map, calls=call_map)


def _parse_limit(value: int | None) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise StructuralSearchError("limit must be 1 or greater")
    return value


def _select_owner(project: SattLineProject, records: Mapping[str, _UnitRecord], unit: str | None) -> str | None:
    if unit is None:
        return None
    try:
        program = project.get(unit)
    except KeyError:
        raise StructuralSearchError(f"program {unit!r} is not in the loaded graph") from None
    record = _record_for_program(records, program.name)
    return record.owner


def _node_field_names(node: object) -> frozenset[str]:
    return _NODE_FIELDS.get(type(node).__name__, frozenset())


def _node_span(node: object) -> SourceSpan | None:
    if isinstance(node, ModuleTypeInstance):
        return node.header.declaration_span
    fields = _node_field_names(node)
    if "declaration_span" in fields:
        declaration = dataclass_field_value(node, "declaration_span")
        if isinstance(declaration, SourceSpan):
            return declaration
    if "span" in fields:
        span = dataclass_field_value(node, "span")
        if isinstance(span, SourceSpan):
            return span
    return None


def _node_name(node: object) -> str | None:
    fields = _node_field_names(node)
    if "name" in fields:
        name = dataclass_field_value(node, "name")
        if isinstance(name, str):
            return name
    if "moduletype_name" in fields:
        moduletype_name = dataclass_field_value(node, "moduletype_name")
        if isinstance(moduletype_name, str):
            return moduletype_name
    return None


def _node_module_path(node: object, parent_module_path: tuple[str, ...], program_name: str) -> tuple[str, ...]:
    if isinstance(node, BasePicture):
        return (program_name,)
    if isinstance(node, (SingleModule, FrameModule)):
        return (*parent_module_path, node.header.name)
    if isinstance(node, (ModuleTypeDef, DataType)):
        return (*parent_module_path, f"TypeDef:{node.name}")
    if isinstance(node, ModuleTypeInstance):
        return (*parent_module_path, node.header.name)
    return parent_module_path


def _fact_lookup(
    node: object,
    resolution: _UnitResolution,
) -> tuple[
    ResolvedReference | None,
    ResolvedCall | None,
    ResolutionOutcome | None,
    ResolutionOutcome | None,
]:
    if isinstance(node, VarRef):
        span = node.span
        if span is None:
            return None, None, None, None
        reference = resolution.references.get((span.start, span.end, fold_identifier(node.name)))
        if reference is None:
            return None, None, None, None
        return reference, None, adapt_resolved_reference(reference), None
    if isinstance(node, ModuleTypeInstance):
        span = node.header.declaration_span
        if span is None:
            return None, None, None, None
        reference = resolution.references.get((span.start, span.end, fold_identifier(node.moduletype_name)))
        if reference is None:
            return None, None, None, None
        return reference, None, adapt_resolved_reference(reference), None
    if isinstance(node, FuncCall):
        span = node.span
        if span is None:
            return None, None, None, None
        call = resolution.calls.get((span.start, span.end, fold_identifier(node.name)))
        if call is None:
            return None, None, None, None
        return None, call, None, adapt_resolved_call(call)
    return None, None, None, None


def _resolution_evidence(
    reference: ResolvedReference | None,
    call: ResolvedCall | None,
) -> dict[str, object] | None:
    if reference is not None:
        return {
            "fact": "reference",
            "kind": reference.kind.value,
            "origin": reference.origin.value,
            "access_role": reference.role.value,
            "access_mode": reference.mode.value,
            "module_path": list(reference.module_path),
        }
    if call is not None:
        return {
            "fact": "call",
            "call_kind": call.call_kind.value,
            "origin": call.origin.value,
            "instance_path": list(call.instance_path),
            "module_path": list(call.module_path),
        }
    return None


def _collect_candidates(
    record: _UnitRecord,
    pattern: StructuralPattern,
    *,
    wanted_module: ModuleSelector | None,
    wanted_name: str | None,
) -> tuple[list[_MatchCandidate], bool]:
    program = record.program_model
    candidates: list[_MatchCandidate] = []
    selector_matched = False
    paths_by_id: dict[int, tuple[str, ...]] = {}
    modules_by_id: dict[int, tuple[str, ...]] = {}
    for event in walk(program.code):
        node = event.node
        path = _event_path(event, paths_by_id)
        parent_module = _parent_module_path(event, modules_by_id, program.name)
        module_path = _node_module_path(node, parent_module, program.name)
        paths_by_id[id(node)] = path
        modules_by_id[id(node)] = module_path
        if wanted_module is not None and wanted_module.matches_path(module_path):
            selector_matched = True
        if not pattern.matches(node):
            continue
        if wanted_name is not None:
            node_name = _node_name(node)
            if node_name is None or fold_identifier(node_name) != wanted_name:
                continue
        candidates.append(
            _MatchCandidate(
                record=record,
                event=event,
                path=path,
                module_path=module_path,
            )
        )
    return candidates, selector_matched


def _build_match(
    candidate: _MatchCandidate,
    pattern: StructuralPattern,
    *,
    reference: ResolvedReference | None,
    call: ResolvedCall | None,
    reference_outcome: ResolutionOutcome | None,
    call_outcome: ResolutionOutcome | None,
) -> tuple[tuple[str, ...], StructuralMatch]:
    node = candidate.event.node
    record = candidate.record
    module_path = candidate.module_path
    if reference is not None:
        module_path = reference.module_path
    if call is not None:
        module_path = call.module_path
    outcome = reference_outcome if reference_outcome is not None else call_outcome
    evidence = _match_evidence(pattern, candidate.event, candidate.path, reference, call)
    return module_path, StructuralMatch(
        owner=record.owner,
        program=record.program,
        library=record.library,
        source=record.source,
        file=record.file,
        module_path=module_path,
        path=candidate.path,
        relation=candidate.event.relation,
        node_kind=type(node).__name__,
        span=_node_span(node),
        target=None if outcome is None else outcome.target,
        outcome=outcome,
        instance_path=() if call is None else call.instance_path,
        evidence=evidence,
    )


def _event_path(event: WalkEvent, paths_by_id: Mapping[int, tuple[str, ...]]) -> tuple[str, ...]:
    if not event.parents:
        return ()
    parent_path = paths_by_id.get(id(event.parents[-1]), ())
    if not event.relation:
        return parent_path
    return (*parent_path, event.relation)


def _parent_module_path(
    event: WalkEvent,
    modules_by_id: Mapping[int, tuple[str, ...]],
    program_name: str,
) -> tuple[str, ...]:
    if not event.parents:
        return (program_name,)
    return modules_by_id.get(id(event.parents[-1]), (program_name,))


def _match_evidence(
    pattern: StructuralPattern,
    event: WalkEvent,
    path: tuple[str, ...],
    reference: ResolvedReference | None,
    call: ResolvedCall | None,
) -> Mapping[str, object]:
    return {
        "node": {
            "kind": type(event.node).__name__,
            "relation": event.relation,
            "field": event.field,
            "indices": list(event.indices),
            "path": list(path),
        },
        "pattern": pattern.to_json(),
        "resolution": _resolution_evidence(reference, call),
    }


def _coerce_pattern(pattern: object) -> StructuralPattern:
    if isinstance(pattern, str):
        return parse_structural_pattern(pattern)
    if not isinstance(pattern, StructuralPattern):
        raise TypeError(f"expected StructuralPattern or str, got {type(pattern).__name__}")
    return pattern


def search_structural(
    project: SattLineProject,
    pattern: StructuralPattern | str,
    *,
    unit: str | None = None,
    module: str | Sequence[str] | None = None,
    name: str | None = None,
    limit: int | None = None,
    resolve: bool = True,
) -> StructuralSearchResult:
    """Search a loaded project's ASTs for exact structural pattern matches.

    ``pattern`` may be a compiled :class:`StructuralPattern` or JSON pattern
    text. ``unit`` restricts the search to one loaded unit; unknown units raise
    :class:`StructuralSearchError`. ``module`` selects a module path prefix or
    a module-type name; an unmatched selector raises
    :class:`StructuralSearchError`. ``name`` filters a node's written name with
    the language fold, and ``limit`` bounds the deterministic result count. A
    valid pattern with no matches returns an empty successful result. With
    ``resolve=False`` no project index is built and resolving node kinds carry
    no outcome, target, or resolution evidence.
    """
    if type(project) is not SattLineProject:
        raise TypeError(f"expected SattLineProject, got {type(project).__name__}")
    compiled = _coerce_pattern(pattern)
    resolved_limit = _parse_limit(limit)
    try:
        wanted_module = None if module is None else parse_module_selector(module)
    except ValueError as exc:
        raise StructuralSearchError(str(exc)) from None
    wanted_name = None if name is None else fold_identifier(name)
    records = _unit_records(project)
    selected_owner = _select_owner(project, records, unit)
    pending: list[_MatchCandidate] = []
    selector_matched = False
    for owner in sorted(records):
        if selected_owner is not None and owner != selected_owner:
            continue
        candidates, matched_selector = _collect_candidates(
            records[owner],
            compiled,
            wanted_module=wanted_module,
            wanted_name=wanted_name,
        )
        pending.extend(candidates)
        selector_matched = selector_matched or matched_selector
    if wanted_module is not None and not selector_matched:
        raise StructuralSearchError(f"module selector {wanted_module.display!r} is not in the loaded graph")
    needs_resolution = resolve and compiled.node in _RESOLVING_NODE_KINDS
    index: ProjectIndex | None = None
    resolutions: dict[str, _UnitResolution] = {}
    collected: list[StructuralMatch] = []
    for candidate in pending:
        if wanted_module is not None and not wanted_module.matches_path(candidate.module_path):
            continue
        reference: ResolvedReference | None = None
        call: ResolvedCall | None = None
        reference_outcome: ResolutionOutcome | None = None
        call_outcome: ResolutionOutcome | None = None
        if needs_resolution:
            if index is None:
                index = project.index
            owner = candidate.record.owner
            resolution = resolutions.get(owner)
            if resolution is None:
                resolution = _resolution_index(
                    index,
                    owner,
                    references=compiled.node in _REFERENCE_NODE_KINDS,
                    calls=compiled.node in _CALL_NODE_KINDS,
                )
                resolutions[owner] = resolution
            reference, call, reference_outcome, call_outcome = _fact_lookup(candidate.event.node, resolution)
        _, match = _build_match(
            candidate,
            compiled,
            reference=reference,
            call=call,
            reference_outcome=reference_outcome,
            call_outcome=call_outcome,
        )
        collected.append(match)
    collected.sort(
        key=lambda match: (
            match.owner,
            -1 if match.span is None else match.span.start,
            match.path,
            match.node_kind,
            match.relation,
        )
    )
    if resolved_limit is not None:
        collected = collected[:resolved_limit]
    return StructuralSearchResult(pattern=compiled, matches=tuple(collected))
