"""Reusable project query session, request validation, and row projections."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sattline_parser._json_types import JsonShapeError, load_json_object
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import ResolutionOutcome
from sattline_parser.serialization import to_jsonable

from .index import ProjectIndex
from .introspection import ResolvedAccess, ResolvedCall, ResolvedDefinition, ResolvedReference
from .module_selectors import (
    ModuleSelector,
    classify_module_selector,
    instance_moduletype_names,
    instance_selector_paths,
    known_selector_paths,
    module_selector_matches_paths,
    parse_module_selector,
    split_module_path_segments,
)
from .outcome_adapters import (
    adapt_expanded_module_instance,
    adapt_resolved_access,
    adapt_resolved_call,
    adapt_resolved_parameter_binding,
    adapt_resolved_reference,
)
from .ownership import program_ownership
from .project import SattLineProject
from .storage import ExpandedModuleInstance, ResolvedParameterBinding

__all__ = [
    "PROJECT_QUERY_KINDS",
    "PROJECT_QUERY_REQUEST_KEYS",
    "ProjectQueryError",
    "ProjectQueryOutcome",
    "ProjectQueryRequest",
    "ProjectQueryRequestError",
    "ProjectQuerySession",
    "parse_query_requests",
    "project_unit_records",
    "record_for_program",
    "resolve_project_unit",
]

#: The project-mode questions ``--project-what`` accepts.
PROJECT_QUERY_KINDS: tuple[str, ...] = (
    "definitions",
    "references",
    "calls",
    "accesses",
    "instances",
    "mappings",
)

#: The exact keys a JSONL batch request object may carry.
PROJECT_QUERY_REQUEST_KEYS = frozenset({"what", "target", "module", "name", "limit"})


class ProjectQueryError(ValueError):
    """A project query selected an unknown unit, selector, or path shape."""


class ProjectQueryRequestError(ValueError):
    """A JSONL query request is malformed or carries an unknown field."""


@dataclass(frozen=True, slots=True)
class ProjectQueryRequest:
    """One validated project query request."""

    what: str
    target: str | None = None
    module: str | None = None
    name: str | None = None
    limit: int | None = None

    def __post_init__(self) -> None:
        if self.what not in PROJECT_QUERY_KINDS:
            raise ProjectQueryRequestError(f"unknown project query kind: {self.what!r}")
        for key, value in (
            ("target", self.target),
            ("module", self.module),
            ("name", self.name),
        ):
            if value is not None and type(value) is not str:
                raise ProjectQueryRequestError(f"query field {key!r} must be a string")
        if self.limit is not None and (type(self.limit) is not int or self.limit < 1):
            raise ProjectQueryRequestError("query field 'limit' must be a positive integer")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> ProjectQueryRequest:
        """Validate one decoded JSON request object."""
        unknown = sorted(set(payload) - PROJECT_QUERY_REQUEST_KEYS)
        if unknown:
            raise ProjectQueryRequestError(f"unknown query field: {unknown[0]!r}")
        if "what" not in payload:
            raise ProjectQueryRequestError("query request requires 'what'")
        what = payload["what"]
        if type(what) is not str:
            raise ProjectQueryRequestError("query field 'what' must be a string")
        target = _optional_request_string(payload, "target")
        module = _optional_request_string(payload, "module")
        name = _optional_request_string(payload, "name")
        raw_limit = payload.get("limit")
        if raw_limit is not None and type(raw_limit) is not int:
            raise ProjectQueryRequestError("query field 'limit' must be a positive integer")
        return cls(what=what, target=target, module=module, name=name, limit=raw_limit)


def _optional_request_string(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is not None and type(value) is not str:
        raise ProjectQueryRequestError(f"query field {key!r} must be a string")
    return value


def parse_query_requests(text: str) -> tuple[ProjectQueryRequest, ...]:
    """Parse and validate newline-delimited JSON project query requests."""
    requests: list[ProjectQueryRequest] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            decoded = load_json_object(line)
        except json.JSONDecodeError as exc:
            raise ProjectQueryRequestError(f"line {number}: invalid JSON: {exc.msg}") from exc
        except JsonShapeError:
            raise ProjectQueryRequestError(f"line {number}: request must be a JSON object") from None
        try:
            request = ProjectQueryRequest.from_mapping(decoded)
        except ProjectQueryRequestError as exc:
            raise ProjectQueryRequestError(f"line {number}: {exc}") from None
        requests.append(request)
    if not requests:
        raise ProjectQueryRequestError("queries file contains no requests")
    return tuple(requests)


@dataclass(frozen=True, slots=True)
class ProjectQueryOutcome:
    """One executed batch or session query: rows or a query error."""

    request: ProjectQueryRequest
    rows: tuple[dict[str, object], ...] = ()
    error: ProjectQueryError | None = None

    @property
    def ok(self) -> bool:
        """Whether the request completed without a query error."""
        return self.error is None


@dataclass(frozen=True, slots=True)
class _ProjectUnit:
    owner: str
    program: str
    library: str | None
    source: str
    file: str | None


@dataclass(slots=True)
class _SelectorState:
    other_candidates: bool = False


def project_unit_records(index: ProjectIndex) -> dict[str, _ProjectUnit]:
    """Loaded units keyed by identity from the lightweight program snapshot."""
    records: dict[str, _ProjectUnit] = {}
    for unit_key, program in index.programs_by_unit().items():
        file, library, source = program_ownership(program)
        records[unit_key] = _ProjectUnit(
            owner=unit_key,
            program=program.name,
            library=library,
            source=source,
            file=file,
        )
    return records


def resolve_project_unit(
    project: SattLineProject,
    records: Mapping[str, _ProjectUnit],
    selector: str | None,
) -> _ProjectUnit | None:
    """Resolve one project target spelling to its lightweight unit record."""
    if selector is None:
        return None
    try:
        program = project.get(selector)
    except KeyError:
        raise ProjectQueryError(f"program {selector!r} is not in the loaded graph") from None
    folded = fold_identifier(program.name)
    for record in records.values():
        if fold_identifier(record.program) == folded:
            return record
    raise ProjectQueryError(f"program {selector!r} is not in the loaded graph")


def record_for_program(records: Mapping[str, _ProjectUnit], program: str | None) -> _ProjectUnit | None:
    """Find the lightweight unit record whose program name matches *program*."""
    if program is None:
        return None
    folded = fold_identifier(program)
    for record in records.values():
        if fold_identifier(record.program) == folded:
            return record
    return None


def _project_row(
    *,
    owner: str | None,
    program: str | None,
    library: str | None,
    source: str | None,
    file: str | None,
    span: SourceSpan | None,
    outcome: ResolutionOutcome | None = None,
    fields: Mapping[str, object],
) -> dict[str, object]:
    row: dict[str, object] = {
        "owner": owner,
        "program": program,
        "library": library,
        "source": source,
        "file": file,
        "span": None if span is None else to_jsonable(span),
        "line": None if span is None else span.line,
        "column": None if span is None else span.column,
        "outcome": None if outcome is None else to_jsonable(outcome),
    }
    row.update(fields)
    return row


def _project_definition_row(definition: ResolvedDefinition) -> dict[str, object]:
    return _project_row(
        owner=definition.owner,
        program=definition.program,
        library=definition.library,
        source=definition.source,
        file=definition.file,
        span=definition.span,
        fields={
            "kind": "definition",
            "definition_kind": definition.kind.value,
            "namespace": definition.namespace.value,
            "name": definition.name,
            "key": definition.key,
            "target": definition.key,
            "target_key": definition.key,
            "datatype": definition.datatype,
            "module_path": list(definition.module_path),
            "display_path": definition.display_path,
            "field_path": list(definition.field_path),
            "initializer": to_jsonable(definition.initializer),
            "modifiers": list(definition.modifiers),
        },
    )


def _project_reference_row(reference: ResolvedReference) -> dict[str, object]:
    return _project_row(
        owner=reference.owner,
        program=reference.program,
        library=reference.library,
        source=reference.source,
        file=reference.file,
        span=reference.span,
        outcome=adapt_resolved_reference(reference),
        fields={
            "kind": "reference",
            "symbol_kind": reference.kind.value,
            "name": reference.text,
            "text": reference.text,
            "state": reference.state,
            "access_role": reference.role.value,
            "access_mode": reference.mode.value,
            "length": reference.length,
            "module_path": list(reference.module_path),
            "module_context": reference.module_context,
            "target": reference.target_key,
            "target_key": reference.target_key,
            "origin": reference.origin.value,
        },
    )


def _project_call_row(call: ResolvedCall) -> dict[str, object]:
    return _project_row(
        owner=call.owner,
        program=call.program,
        library=call.library,
        source=call.source,
        file=call.file,
        span=call.span,
        outcome=adapt_resolved_call(call),
        fields={
            "kind": "call",
            "name": call.name,
            "target": call.target,
            "target_key": call.target,
            "signature": None if call.signature is None else to_jsonable(call.signature),
            "call_kind": call.call_kind.value,
            "length": call.length,
            "module_path": list(call.module_path),
            "module_context": call.module_context,
            "instance_path": list(call.instance_path),
            "instance_display_path": call.instance_display_path,
            "origin": call.origin.value,
            "argument_facts": to_jsonable(call.argument_facts),
        },
    )


def _project_access_row(access: ResolvedAccess) -> dict[str, object]:
    return _project_row(
        owner=access.owner,
        program=access.program,
        library=access.library,
        source=access.source,
        file=access.file,
        span=access.span,
        outcome=adapt_resolved_access(access),
        fields={
            "kind": "access",
            "symbol_kind": access.kind.value,
            "name": access.text,
            "text": access.text,
            "state": access.state,
            "role": access.role.value,
            "mode": access.mode.value,
            "length": access.length,
            "module_path": list(access.module_path),
            "module_context": access.module_context,
            "target": access.target_key,
            "target_key": access.target_key,
            "origin": access.origin.value,
        },
    )


def _project_instance_row(
    instance: ExpandedModuleInstance,
    record: _ProjectUnit | None,
) -> dict[str, object]:
    return _project_row(
        owner=instance.unit,
        program=instance.program,
        library=record.library if record is not None else instance.library,
        source=record.source if record is not None else instance.source,
        file=record.file if record is not None else instance.file,
        span=instance.span,
        outcome=adapt_expanded_module_instance(instance),
        fields={
            "kind": "instance",
            "instance_kind": instance.kind.value,
            "name": instance.name,
            "path": list(instance.path),
            "display_path": instance.display_path,
            "parent_path": None if instance.parent_path is None else list(instance.parent_path),
            "moduletype_name": instance.moduletype_name,
            "moduletype_key": instance.moduletype_key,
            "moduletype_owner": instance.moduletype_owner,
            "target": instance.moduletype_key,
            "target_key": instance.moduletype_key,
        },
    )


def _project_mapping_row(
    binding: ResolvedParameterBinding,
    record: _ProjectUnit | None,
    instance: ExpandedModuleInstance | None = None,
) -> dict[str, object]:
    program = binding.instance_path[0] if binding.instance_path else None
    owner = None if record is None else record.owner
    library = None if record is None else record.library
    source = None if record is None else record.source
    file = None if record is None else record.file
    outcome = adapt_resolved_parameter_binding(
        binding,
        owner=owner,
        library=library,
        path=binding.instance_path,
        span=None,
        scope="parameter-binding",
    )
    return _project_row(
        owner=owner,
        program=program,
        library=library,
        source=source,
        file=file,
        span=None,
        outcome=outcome,
        fields={
            "kind": "mapping",
            "name": binding.formal_name,
            "formal_name": binding.formal_name,
            "formal_datatype": binding.formal_datatype,
            "position": binding.position,
            "instance_path": list(binding.instance_path),
            "display_path": ".".join(binding.instance_path),
            "moduletype_name": None if instance is None else instance.moduletype_name,
            "source_kind": binding.source_kind.value,
            "source_text": binding.source_text,
            "source_storage": None if binding.source_storage is None else to_jsonable(binding.source_storage),
            "source_datatype": binding.source_datatype,
            "literal_value": to_jsonable(binding.literal_value),
            "alias_depth": binding.alias_depth,
            "target": binding.formal_name,
            "target_key": binding.formal_name,
        },
    )


def _unit_owner(unit: _ProjectUnit | None) -> str | None:
    return None if unit is None else unit.owner


def _limit_reached(rows: Sequence[object], limit: int | None) -> bool:
    return limit is not None and len(rows) >= limit


def _paths_match(selector: ModuleSelector | None, paths: Iterable[Sequence[str]]) -> bool:
    return selector is None or module_selector_matches_paths(selector, paths)


def _project_definitions(
    index: ProjectIndex,
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for definition in index.definitions_for(_unit_owner(unit)):
        if name is not None and fold_identifier(definition.name) != name:
            continue
        paths = (definition.module_path, split_module_path_segments(definition.display_path))
        if not _paths_match(selector, paths):
            state.other_candidates = True
            continue
        rows.append(_project_definition_row(definition))
        if _limit_reached(rows, limit):
            break
    return rows


def _project_references(
    index: ProjectIndex,
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for reference in index.references_for(_unit_owner(unit)):
        if name is not None and fold_identifier(reference.text) != name:
            continue
        if not _paths_match(selector, (reference.module_path,)):
            state.other_candidates = True
            continue
        rows.append(_project_reference_row(reference))
        if _limit_reached(rows, limit):
            break
    return rows


def _project_calls(
    index: ProjectIndex,
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for call in index.calls_for(_unit_owner(unit)):
        if name is not None and fold_identifier(call.name) != name:
            continue
        if not _paths_match(selector, (call.module_path, call.instance_path)):
            state.other_candidates = True
            continue
        rows.append(_project_call_row(call))
        if _limit_reached(rows, limit):
            break
    return rows


def _project_accesses(
    index: ProjectIndex,
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for access in index.accesses_for(_unit_owner(unit)):
        if name is not None and fold_identifier(access.text) != name:
            continue
        if not _paths_match(selector, (access.module_path,)):
            state.other_candidates = True
            continue
        rows.append(_project_access_row(access))
        if _limit_reached(rows, limit):
            break
    return rows


def _project_instances(
    index: ProjectIndex,
    records: Mapping[str, _ProjectUnit],
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    expansion = index.storage_expansion(_unit_owner(unit))
    instances = expansion.inventory.instances
    moduletype_names = instance_moduletype_names((instance.path, instance.moduletype_name) for instance in instances)
    for instance in instances:
        if name is not None and fold_identifier(instance.name) != name:
            continue
        if not _paths_match(
            selector,
            instance_selector_paths(
                instance.path,
                moduletype_names.get(instance.path, ()),
                program=instance.program,
                moduletype_owner=instance.moduletype_owner,
            ),
        ):
            state.other_candidates = True
            continue
        rows.append(_project_instance_row(instance, records.get(instance.unit)))
        if _limit_reached(rows, limit):
            break
    return rows


def _project_mappings(
    index: ProjectIndex,
    records: Mapping[str, _ProjectUnit],
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    selector: ModuleSelector | None,
    state: _SelectorState,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    expansion = index.storage_expansion(_unit_owner(unit))
    instances = expansion.inventory.instances
    moduletype_names = instance_moduletype_names((instance.path, instance.moduletype_name) for instance in instances)
    for instance in instances:
        paths = instance_selector_paths(
            instance.path,
            moduletype_names.get(instance.path, ()),
            program=instance.program,
            moduletype_owner=instance.moduletype_owner,
        )
        for binding in instance.parameter_bindings:
            if name is not None and fold_identifier(binding.formal_name) != name:
                continue
            if not _paths_match(selector, paths):
                state.other_candidates = True
                continue
            program = binding.instance_path[0] if binding.instance_path else None
            rows.append(_project_mapping_row(binding, record_for_program(records, program), instance))
            if _limit_reached(rows, limit):
                return rows
    return rows


def _collect_project_query(
    project: SattLineProject,
    index: ProjectIndex,
    request: ProjectQueryRequest,
) -> tuple[dict[str, object], ...]:
    if type(project) is not SattLineProject:
        raise TypeError(f"expected SattLineProject, got {type(project).__name__}")
    records = project_unit_records(index)
    unit = resolve_project_unit(project, records, request.target)
    wanted_name = None if request.name is None else fold_identifier(request.name)
    try:
        selector = None if request.module is None else parse_module_selector(request.module)
    except ValueError as exc:
        raise ProjectQueryError(str(exc)) from None
    selector_class: str | None = None
    if selector is not None:
        programs = index.programs_by_unit()
        if unit is None:
            scoped_programs = programs
        else:
            owner = unit.owner
            scoped_programs = {key: program for key, program in programs.items() if key == owner}
        known_paths = known_selector_paths(index, scoped_programs, all_programs=programs)
        selector_class = classify_module_selector(selector, known_paths)
        if selector_class == "unknown":
            raise ProjectQueryError(f"module selector {selector.display!r} is not in the loaded graph")
    state = _SelectorState()
    what = request.what
    if what == "definitions":
        rows = _project_definitions(
            index,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    elif what == "references":
        rows = _project_references(
            index,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    elif what == "calls":
        rows = _project_calls(
            index,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    elif what == "accesses":
        rows = _project_accesses(
            index,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    elif what == "instances":
        rows = _project_instances(
            index,
            records,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    else:
        rows = _project_mappings(
            index,
            records,
            unit=unit,
            name=wanted_name,
            selector=selector,
            state=state,
            limit=request.limit,
        )
    if selector is not None and not rows:
        if selector_class == "relaxed":
            raise ProjectQueryError(f"module selector {selector.display!r} is not in the loaded graph")
        if selector_class == "exact" and state.other_candidates:
            raise ProjectQueryError(
                f"module selector {selector.display!r} names a known module or module type, "
                f"but no {what} row has a matching module or instance path"
            )
    return tuple(rows)


def _coerce_request(request: ProjectQueryRequest | Mapping[str, object]) -> ProjectQueryRequest:
    if isinstance(request, ProjectQueryRequest):
        return request
    return ProjectQueryRequest.from_mapping(request)


class ProjectQuerySession:
    """Run validated project queries against one loaded project and index."""

    def __init__(self, project: SattLineProject) -> None:
        if type(project) is not SattLineProject:
            raise TypeError(f"expected SattLineProject, got {type(project).__name__}")
        self._project = project
        self._index = project.index

    @property
    def project(self) -> SattLineProject:
        """The loaded project held for the session lifetime."""
        return self._project

    @property
    def index(self) -> ProjectIndex:
        """The one resolved index shared by every query in the session."""
        return self._index

    def query(self, request: ProjectQueryRequest | Mapping[str, object]) -> tuple[dict[str, object], ...]:
        """Run one query request and return its projected rows."""
        resolved = _coerce_request(request)
        return _collect_project_query(self._project, self._index, resolved)

    def execute(self, request: ProjectQueryRequest | Mapping[str, object]) -> ProjectQueryOutcome:
        """Run one request, returning rows or a captured query error."""
        resolved = _coerce_request(request)
        try:
            rows = _collect_project_query(self._project, self._index, resolved)
        except ProjectQueryError as exc:
            return ProjectQueryOutcome(request=resolved, error=exc)
        return ProjectQueryOutcome(request=resolved, rows=rows)

    def execute_many(
        self,
        requests: Iterable[ProjectQueryRequest | Mapping[str, object]],
    ) -> tuple[ProjectQueryOutcome, ...]:
        """Run every request in order on this session's single loaded index."""
        return tuple(self.execute(request) for request in requests)
