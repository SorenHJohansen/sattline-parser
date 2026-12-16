"""``sattline query`` — answer one structural question about a unit."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from sattline_parser.api import parse_source_text, split_source_lines
from sattline_parser.ast import BasePicture
from sattline_parser.errors import PARSE_FAILURES

from .._ast_walk import QUERY_KINDS, QueryRow, iter_rows
from .._exit import ExitCode
from .._findings import DECODE_RULE, Finding, finding_from_parse_error
from .._io import SourceDecodeError, display_path, read_source
from .._json import SCHEMA_PREFIX, dumps
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_source_flags,
    emit_findings,
    finding_fields,
    positive_int,
    reject_companion,
)

__all__ = ["KINDS", "register", "run"]

#: The structural questions ``--what`` accepts.
KINDS: tuple[str, ...] = QUERY_KINDS


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("query", help="answer one structural question about a unit")
    parser.add_argument("path", metavar="PATH", help="source file, or '-' for stdin")
    add_source_flags(parser)
    add_output_flags(parser)
    parser.add_argument(
        "--what",
        choices=KINDS,
        default="symbols",
        help="what to look for (default: symbols)",
    )
    parser.add_argument("--name", dest="subject", metavar="NAME", help="only rows with this name (case-insensitive)")
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="only rows in this module path, e.g. 'StartMaster/Changelog'",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N rows")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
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
    rows = _collect(picture, args, name=name)
    _emit(rows, args=args, file=file)
    # A query with no rows is a successful empty result; the document's ok,
    # empty findings, and exit code agree.
    return int(ExitCode.OK)


def _collect(picture: BasePicture, args: argparse.Namespace, *, name: str) -> list[QueryRow]:
    rows: list[QueryRow] = []
    for row in iter_rows(picture, kinds=(args.what,), name=args.subject, module=args.module):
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
