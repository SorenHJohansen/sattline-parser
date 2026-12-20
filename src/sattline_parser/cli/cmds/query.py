"""``sattline query`` — answer one structural question about a unit or project."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeGuard

from sattline_parser.api import parse_source_text, split_source_lines
from sattline_parser.ast import BasePicture
from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.project import LoadValidation, ProjectLoadError, SattLineProject
from sattline_parser.project.query_session import (
    PROJECT_QUERY_KINDS,
    ProjectQueryError,
    ProjectQueryOutcome,
    ProjectQueryRequest,
    ProjectQueryRequestError,
    ProjectQuerySession,
    parse_query_requests,
    project_unit_records,
    record_for_program,
    resolve_project_unit,
)

from .._ast_walk import QUERY_KINDS, QueryRow, iter_rows
from .._errors import CliError
from .._exit import ExitCode
from .._findings import DECODE_RULE, PROJECT_QUERY_RULE, Finding, bounded_message, finding_from_parse_error
from .._io import SourceDecodeError, display_path, read_source
from .._json import SCHEMA_PREFIX, write_document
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
)

__all__ = ["KINDS", "PROJECT_KINDS", "register", "run"]

#: The structural questions ``--what`` accepts.
KINDS: tuple[str, ...] = QUERY_KINDS

#: The project-mode questions ``--project-what`` accepts.
PROJECT_KINDS: tuple[str, ...] = PROJECT_QUERY_KINDS

_project_unit_records = project_unit_records
_resolve_project_unit = resolve_project_unit
_record_for_program = record_for_program


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_mapping(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, Mapping)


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
        "--queries-file",
        metavar="FILE",
        help="read newline-delimited JSON query requests ({what,target,module,name,limit}) and run them on one loaded project",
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
        help="only rows matching this module path prefix or module-type name",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N rows")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    project_mode = (
        bool(args.project_roots)
        or args.project_target is not None
        or args.project_what is not None
        or args.queries_file is not None
    )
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
        write_document(document)
        return
    if args.jsonl:
        for row in rows:
            write_document(row.to_json(), compact=True)
        write_document(
            {
                "schema": f"{SCHEMA_PREFIX}.query",
                "summary": True,
                "counts": {"error": 0},
            },
            compact=True,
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


def _request_from_args(args: argparse.Namespace) -> ProjectQueryRequest:
    return ProjectQueryRequest(
        what=args.project_what,
        target=args.project_target,
        module=args.module,
        name=args.subject,
        limit=args.limit,
    )


def _collect_project(project: SattLineProject, args: argparse.Namespace) -> list[dict[str, object]]:
    session = ProjectQuerySession(project)
    return list(session.query(_request_from_args(args)))


def _run_project_query(args: argparse.Namespace) -> int:
    if args.path is not None:
        raise CliError("project mode does not accept a source path; use --project-root")
    if args.what is not None:
        raise CliError("--what applies to single-file query; use --project-what")
    if args.queries_file is not None:
        return _run_batch_project_query(args)
    if args.project_what is None:
        raise CliError("project mode requires --project-what")
    if args.project_roots:
        args.root = list(args.project_roots)
    try:
        project = load_project(args, validate=LoadValidation.NONE, load_distribution=False)
    except ProjectLoadError as exc:
        _emit_project_failure([project_load_failure_finding(exc)], args=args)
        return int(ExitCode.FINDINGS)
    try:
        rows = _collect_project(project, args)
    except ProjectQueryError as exc:
        _emit_project_failure([_query_error_finding(exc)], args=args)
        return int(ExitCode.FINDINGS)
    _emit_project(rows, args=args)
    return int(ExitCode.OK)


def _run_batch_project_query(args: argparse.Namespace) -> int:
    if args.project_what is not None:
        raise CliError("--queries-file cannot be combined with --project-what")
    if args.project_target is not None or args.subject is not None or args.module is not None or args.limit is not None:
        raise CliError(
            "--queries-file carries per-query selectors; do not combine with "
            "--project-target, --name, --module, or --limit"
        )
    if args.project_roots:
        args.root = list(args.project_roots)
    try:
        text = Path(args.queries_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise CliError(f"cannot read queries file {args.queries_file}: {detail}") from exc
    try:
        requests = parse_query_requests(text)
    except ProjectQueryRequestError as exc:
        raise CliError(str(exc)) from exc
    try:
        project = load_project(args, validate=LoadValidation.NONE, load_distribution=False)
    except ProjectLoadError as exc:
        _emit_project_failure([project_load_failure_finding(exc)], args=args, batch=True)
        return int(ExitCode.FINDINGS)
    session = ProjectQuerySession(project)
    outcomes = session.execute_many(requests)
    return _emit_batch(outcomes, args=args)


def _query_error_finding(error: ProjectQueryError) -> Finding:
    return Finding(
        severity="error",
        message=bounded_message(str(error)),
        rule=PROJECT_QUERY_RULE,
    )


def _emit_project(rows: Sequence[Mapping[str, object]], *, args: argparse.Namespace) -> None:
    if args.json:
        document = {
            "schema": f"{SCHEMA_PREFIX}.query",
            "mode": args.mode,
            "what": args.project_what,
            **finding_fields((), args=args),
            "rows": [dict(row) for row in rows],
        }
        write_document(document)
        return
    if args.jsonl:
        for row in rows:
            write_document(dict(row), compact=True)
        write_document(
            {
                "schema": f"{SCHEMA_PREFIX}.query",
                "summary": True,
                "counts": {"error": 0},
            },
            compact=True,
        )
        return
    for row in rows:
        print(sanitize_text(_project_row_text(row)))


def _batch_result_payload(outcome: ProjectQueryOutcome, *, args: argparse.Namespace) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": f"{SCHEMA_PREFIX}.query",
        "mode": args.mode,
        "what": outcome.request.what,
    }
    if outcome.error is None:
        payload.update(finding_fields((), args=args))
        payload["rows"] = [dict(row) for row in outcome.rows]
    else:
        payload.update(finding_fields([_query_error_finding(outcome.error)], args=args))
        payload["rows"] = []
    return payload


def _emit_batch(outcomes: Sequence[ProjectQueryOutcome], *, args: argparse.Namespace) -> int:
    payloads = [_batch_result_payload(outcome, args=args) for outcome in outcomes]
    all_ok = all(outcome.ok for outcome in outcomes)
    if args.jsonl:
        for payload in payloads:
            write_document(payload, compact=True)
        return int(ExitCode.OK if all_ok else ExitCode.FINDINGS)
    if args.json:
        findings: list[object] = []
        errors = 0
        for outcome in outcomes:
            if outcome.error is not None:
                findings.append(_query_error_finding(outcome.error).to_json())
                errors += 1
        document = {
            "schema": f"{SCHEMA_PREFIX}.query",
            "mode": args.mode,
            "batch": True,
            "ok": all_ok,
            "counts": {"error": errors},
            "findings": findings,
            "count": len(payloads),
            "results": payloads,
        }
        write_document(document)
        return int(ExitCode.OK if all_ok else ExitCode.FINDINGS)
    for outcome in outcomes:
        if outcome.error is not None:
            print(sanitize_text(bounded_message(str(outcome.error))))
        else:
            for row in outcome.rows:
                print(sanitize_text(_project_row_text(row)))
    return int(ExitCode.OK if all_ok else ExitCode.FINDINGS)


def _emit_project_failure(
    findings: Sequence[Finding],
    *,
    args: argparse.Namespace,
    batch: bool = False,
) -> None:
    extra: dict[str, object] = {"mode": args.mode, "what": None if batch else args.project_what, "rows": []}
    if batch:
        extra["batch"] = True
        extra["results"] = []
    emit_findings(
        findings,
        args=args,
        schema="query",
        extra=extra,
        jsonl_as_document=batch,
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
