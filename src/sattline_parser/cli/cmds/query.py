"""``sattline query`` — answer one structural question about a unit or project."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeGuard

from sattline_parser.api import parse_source_text, split_source_lines
from sattline_parser.ast import BasePicture, SourceSpan
from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import ResolutionOutcome
from sattline_parser.project import (
    ExpandedModuleInstance,
    ProjectIndex,
    ProjectLoadError,
    ResolvedAccess,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedParameterBinding,
    ResolvedReference,
    SattLineProject,
    SymbolKind,
)
from sattline_parser.project.outcome_adapters import (
    adapt_expanded_module_instance,
    adapt_resolved_access,
    adapt_resolved_call,
    adapt_resolved_parameter_binding,
    adapt_resolved_reference,
)

from .._ast_walk import QUERY_KINDS, QueryRow, iter_rows
from .._errors import CliError
from .._exit import ExitCode
from .._findings import DECODE_RULE, PROJECT_QUERY_RULE, Finding, bounded_message, finding_from_parse_error
from .._io import SourceDecodeError, display_path, read_source
from .._json import SCHEMA_PREFIX, dumps, to_jsonable
from .._project_load import add_project_load_flags, load_project
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_source_flags,
    emit_findings,
    finding_fields,
    positive_int,
    project_load_failure_finding,
    reject_companion,
    split_module_path,
)

__all__ = ["KINDS", "PROJECT_KINDS", "register", "run"]

#: The structural questions ``--what`` accepts.
KINDS: tuple[str, ...] = QUERY_KINDS

#: The project-mode questions ``--project-what`` accepts.
PROJECT_KINDS: tuple[str, ...] = (
    "definitions",
    "references",
    "calls",
    "accesses",
    "instances",
    "mappings",
)


class ProjectQueryError(ValueError):
    """A project query selected an unknown unit or an invalid selector."""


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_mapping(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, Mapping)


@dataclass(frozen=True, slots=True)
class _ProjectUnit:
    owner: str
    program: str
    library: str | None
    source: str
    file: str | None


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("query", help="answer one structural question about a unit")
    parser.add_argument("path", nargs="?", metavar="PATH", help="source file, or '-' for stdin")
    add_source_flags(parser)
    add_output_flags(parser)
    add_project_load_flags(parser)
    parser.add_argument(
        "--what",
        choices=KINDS,
        default=None,
        help="what to look for in a single source (default: symbols)",
    )
    parser.add_argument(
        "--project-what",
        choices=PROJECT_KINDS,
        metavar="KIND",
        help="what to query in an explicitly loaded project (definitions, references, calls, accesses, instances, mappings)",
    )
    parser.add_argument(
        "--project-root",
        "--project-dir",
        dest="project_roots",
        action="append",
        metavar="DIR",
        help="load a project rooted at DIR, in lookup order; repeat for several libraries",
    )
    parser.add_argument(
        "--project-target",
        metavar="NAME",
        help="restrict the project query to this loaded unit; unknown names are query errors",
    )
    parser.add_argument("--name", dest="subject", metavar="NAME", help="only rows with this name (case-insensitive)")
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="only rows in this module path prefix, e.g. 'StartMaster/Changelog'",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N rows")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    project_mode = bool(args.project_roots) or args.project_target is not None or args.project_what is not None
    if project_mode:
        return _run_project_query(args)
    return _run_single_file_query(args)


def _run_single_file_query(args: argparse.Namespace) -> int:
    if args.path is None:
        raise CliError("expected a source path, or --project-root with --project-what")
    if args.root:
        raise CliError("use --project-root to name project roots")
    what = args.what or "symbols"
    reject_companion(args.path, stdin_name=args.stdin_name)
    absolute = args.path_style == "absolute"
    try:
        source = read_source(args.path, name=args.stdin_name)
    except SourceDecodeError as exc:
        file = display_path(exc.name, absolute=absolute, stdin=exc.from_stdin)
        finding = Finding(severity="error", message=exc.detail, rule=DECODE_RULE, file=file)
        emit_findings([finding], args=args, schema="query", extra={"file": file, "rows": []})
        return int(ExitCode.FINDINGS)
    name, text = source.name, source.text
    file = display_path(name, absolute=absolute, stdin=source.from_stdin)
    lines = split_source_lines(text)
    try:
        picture = parse_source_text(text, log_failures=False)
    except PARSE_FAILURES as exc:
        finding = finding_from_parse_error(
            exc,
            text,
            file=name,
            absolute_paths=absolute,
            stdin=source.from_stdin,
            source_lines=lines,
        )
        emit_findings([finding], args=args, schema="query", extra={"file": file, "rows": []})
        return int(ExitCode.FINDINGS)
    rows = _collect(picture, args, name=name, what=what)
    _emit(rows, args=args, file=file)
    # A query with no rows is a successful empty result; the document's ok,
    # empty findings, and exit code agree.
    return int(ExitCode.OK)


def _collect(picture: BasePicture, args: argparse.Namespace, *, name: str, what: str) -> list[QueryRow]:
    rows: list[QueryRow] = []
    for row in iter_rows(picture, kinds=(what,), name=args.subject, module=args.module):
        rows.append(row)
        if args.limit is not None and len(rows) >= args.limit:
            break
    return rows


def _emit(rows: Sequence[QueryRow], *, args: argparse.Namespace, file: str) -> None:
    if args.json:
        document = {
            "schema": f"{SCHEMA_PREFIX}.query",
            "file": file,
            **finding_fields((), args=args),
            "rows": [row.to_json() for row in rows],
        }
        print(dumps(document))
        return
    if args.jsonl:
        for row in rows:
            print(dumps(row.to_json(), compact=True))
        print(
            dumps(
                {
                    "schema": f"{SCHEMA_PREFIX}.query",
                    "summary": True,
                    "counts": {"error": 0},
                },
                compact=True,
            )
        )
        return
    file_text = sanitize_text(file)
    for row in rows:
        location = f"{file_text}:{row.line}:{row.column}: " if row.line is not None else f"{file_text}: "
        module = f" [{sanitize_text(row.module)}]" if row.module else ""
        # A symbol row's detail is its kind (variable, step, module_type, ...), which
        # reads better than repeating "symbols".
        label = row.detail if row.kind == "symbols" and row.detail else row.kind
        detail = f" ({sanitize_text(row.detail)})" if row.detail and row.kind != "symbols" else ""
        print(f"{location}{sanitize_text(label)} {sanitize_text(row.name)}{detail}{module}")


def _run_project_query(args: argparse.Namespace) -> int:
    if args.path is not None:
        raise CliError("project mode does not accept a source path; use --project-root")
    if args.what is not None:
        raise CliError("--what applies to single-file query; use --project-what")
    if args.project_what is None:
        raise CliError("project mode requires --project-what")
    if args.project_roots:
        args.root = list(args.project_roots)
    try:
        project = load_project(args)
    except ProjectLoadError as exc:
        _emit_project_failure([project_load_failure_finding(exc)], args=args)
        return int(ExitCode.FINDINGS)
    try:
        rows = _collect_project(project, args)
    except ProjectQueryError as exc:
        finding = Finding(
            severity="error",
            message=bounded_message(str(exc)),
            rule=PROJECT_QUERY_RULE,
        )
        _emit_project_failure([finding], args=args)
        return int(ExitCode.FINDINGS)
    _emit_project(rows, args=args)
    return int(ExitCode.OK)


def _project_unit_records(index: ProjectIndex) -> dict[str, _ProjectUnit]:
    records: dict[str, _ProjectUnit] = {}
    for definition in index.definitions_for():
        if definition.kind is not SymbolKind.PROGRAM or definition.owner in records:
            continue
        records[definition.owner] = _ProjectUnit(
            owner=definition.owner,
            program=definition.program,
            library=definition.library,
            source=definition.source,
            file=definition.file,
        )
    return records


def _resolve_project_unit(
    project: SattLineProject,
    records: Mapping[str, _ProjectUnit],
    selector: str | None,
) -> _ProjectUnit | None:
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


def _record_for_program(records: Mapping[str, _ProjectUnit], program: str | None) -> _ProjectUnit | None:
    if program is None:
        return None
    folded = fold_identifier(program)
    for record in records.values():
        if fold_identifier(record.program) == folded:
            return record
    return None


def _parse_project_module_selector(value: str) -> tuple[str, ...]:
    parts = split_module_path(value)
    if not parts:
        raise ProjectQueryError("module selector requires a path")
    return tuple(fold_identifier(part) for part in parts)


def _path_has_prefix(path: Sequence[str], wanted: Sequence[str]) -> bool:
    if len(path) < len(wanted):
        return False
    return tuple(fold_identifier(part) for part in path[: len(wanted)]) == tuple(wanted)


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


def _collect_project(project: SattLineProject, args: argparse.Namespace) -> list[dict[str, object]]:
    index = project.index
    records = _project_unit_records(index)
    unit = _resolve_project_unit(project, records, args.project_target)
    wanted_name = None if args.subject is None else fold_identifier(args.subject)
    wanted_module = None if args.module is None else _parse_project_module_selector(args.module)
    what = args.project_what
    if what == "definitions":
        return _project_definitions(index, unit=unit, name=wanted_name, module=wanted_module, limit=args.limit)
    if what == "references":
        return _project_references(index, unit=unit, name=wanted_name, module=wanted_module, limit=args.limit)
    if what == "calls":
        return _project_calls(index, unit=unit, name=wanted_name, module=wanted_module, limit=args.limit)
    if what == "accesses":
        return _project_accesses(index, unit=unit, name=wanted_name, module=wanted_module, limit=args.limit)
    if what == "instances":
        return _project_instances(
            index,
            records,
            unit=unit,
            name=wanted_name,
            module=wanted_module,
            limit=args.limit,
        )
    return _project_mappings(
        index,
        records,
        unit=unit,
        name=wanted_name,
        module=wanted_module,
        limit=args.limit,
    )


def _unit_owner(unit: _ProjectUnit | None) -> str | None:
    return None if unit is None else unit.owner


def _limit_reached(rows: Sequence[object], limit: int | None) -> bool:
    return limit is not None and len(rows) >= limit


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


def _project_definitions(
    index: ProjectIndex,
    *,
    unit: _ProjectUnit | None,
    name: str | None,
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for definition in index.definitions_for(_unit_owner(unit)):
        if name is not None and fold_identifier(definition.name) != name:
            continue
        if module is not None and not (
            _path_has_prefix(definition.module_path, module)
            or _path_has_prefix(split_module_path(definition.display_path), module)
        ):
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
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for reference in index.references_for(_unit_owner(unit)):
        if name is not None and fold_identifier(reference.text) != name:
            continue
        if module is not None and not _path_has_prefix(reference.module_path, module):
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
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for call in index.calls_for(_unit_owner(unit)):
        if name is not None and fold_identifier(call.name) != name:
            continue
        if module is not None and not _path_has_prefix(call.module_path, module):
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
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for access in index.accesses_for(_unit_owner(unit)):
        if name is not None and fold_identifier(access.text) != name:
            continue
        if module is not None and not _path_has_prefix(access.module_path, module):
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
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for instance in index.expanded_module_instances(_unit_owner(unit)):
        if name is not None and fold_identifier(instance.name) != name:
            continue
        if module is not None and not _path_has_prefix(instance.path, module):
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
    module: tuple[str, ...] | None,
    limit: int | None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for binding in index.parameter_bindings(_unit_owner(unit)):
        if name is not None and fold_identifier(binding.formal_name) != name:
            continue
        if module is not None and not _path_has_prefix(binding.instance_path, module):
            continue
        program = binding.instance_path[0] if binding.instance_path else None
        rows.append(_project_mapping_row(binding, _record_for_program(records, program)))
        if _limit_reached(rows, limit):
            break
    return rows


def _emit_project(rows: Sequence[Mapping[str, object]], *, args: argparse.Namespace) -> None:
    if args.json:
        document = {
            "schema": f"{SCHEMA_PREFIX}.query",
            "mode": args.mode,
            "what": args.project_what,
            **finding_fields((), args=args),
            "rows": [dict(row) for row in rows],
        }
        print(dumps(document))
        return
    if args.jsonl:
        for row in rows:
            print(dumps(dict(row), compact=True))
        print(
            dumps(
                {
                    "schema": f"{SCHEMA_PREFIX}.query",
                    "summary": True,
                    "counts": {"error": 0},
                },
                compact=True,
            )
        )
        return
    for row in rows:
        print(sanitize_text(_project_row_text(row)))


def _emit_project_failure(findings: Sequence[Finding], *, args: argparse.Namespace) -> None:
    emit_findings(
        findings,
        args=args,
        schema="query",
        extra={"mode": args.mode, "what": args.project_what, "rows": []},
    )


def _project_row_text(row: Mapping[str, object]) -> str:
    source = row.get("source")
    line = row.get("line")
    column = row.get("column")
    if isinstance(source, str):
        if isinstance(line, int):
            location = f"{source}:{line}:{column}" if isinstance(column, int) else f"{source}:{line}"
        else:
            location = source
    else:
        location = "-"
    parts = [f"{location}:", str(row.get("kind", "-"))]
    name = row.get("name")
    if isinstance(name, str):
        parts.append(name)
    owner = row.get("owner")
    if isinstance(owner, str):
        parts.append(f"owner={owner}")
    program = row.get("program")
    if isinstance(program, str):
        parts.append(f"program={program}")
    path = row.get("module_path")
    if not _is_object_list(path):
        path = row.get("instance_path")
    if _is_object_list(path) and path:
        parts.append(f"path={'.'.join(str(item) for item in path)}")
    target = row.get("target")
    if isinstance(target, str):
        parts.append(f"target={target}")
    outcome = row.get("outcome")
    if _is_object_mapping(outcome):
        parts.append(f"outcome={outcome.get('kind')}/{outcome.get('reason')}")
    return " ".join(parts)
