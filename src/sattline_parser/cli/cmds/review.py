"""The ``sattline review`` command: a compact source-preserving dump of one unit."""

from __future__ import annotations

import argparse

from sattline_parser.api import split_source_lines
from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.review import ReviewDocument, review_source_text

from .._exit import ExitCode
from .._findings import DECODE_RULE, Finding, finding_from_parse_error
from .._io import SourceDecodeError, display_path, encoding_name, read_source
from .._json import SCHEMA_PREFIX, dumps
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_source_flags,
    emit_findings,
    positive_int,
    reject_companion,
)

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "review", help="dump a compact source-preserving review of one unit"
    )
    parser.add_argument("path", metavar="PATH", help="source file, or '-' for stdin")
    add_source_flags(parser)
    add_output_flags(parser)
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="only rows in this module path or its subtree, e.g. 'StartMaster/Changelog'",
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
        _emit_failure(finding, args=args, file=file, encoding=None)
        return int(ExitCode.FINDINGS)
    name, text = source.name, source.text
    file = display_path(name, absolute=absolute, stdin=source.from_stdin)
    encoding = encoding_name(text, coded=source.coded)
    try:
        document = review_source_text(
            text,
            name=name,
            coded=source.coded,
            module=args.module,
            limit=args.limit,
            log_failures=False,
        )
    except PARSE_FAILURES as exc:
        finding = finding_from_parse_error(
            exc,
            text,
            file=name,
            absolute_paths=absolute,
            stdin=source.from_stdin,
            source_lines=split_source_lines(text),
        )
        _emit_failure(finding, args=args, file=file, encoding=encoding)
        return int(ExitCode.FINDINGS)
    _emit_document(document, args=args, file=file)
    return int(ExitCode.OK)


def _emit_failure(finding: Finding, *, args: argparse.Namespace, file: str, encoding: str | None) -> None:
    emit_findings(
        [finding],
        args=args,
        schema="review",
        extra={"file": file, "encoding": encoding, "program": None, "rows": []},
    )


def _emit_document(document: ReviewDocument, *, args: argparse.Namespace, file: str) -> None:
    if args.json:
        print(
            dumps(
                {
                    "schema": f"{SCHEMA_PREFIX}.review",
                    "file": file,
                    "encoding": document.encoding,
                    "program": document.program,
                    "ok": True,
                    "counts": {"error": 0},
                    "findings": [],
                    "rows": [row.to_json() for row in document.rows],
                }
            )
        )
        return
    if args.jsonl:
        for row in document.rows:
            print(dumps(row.to_json(), compact=True))
        print(
            dumps(
                {
                    "schema": f"{SCHEMA_PREFIX}.review",
                    "summary": True,
                    "counts": {"error": 0},
                },
                compact=True,
            )
        )
        return
    for row in document.rows:
        print(sanitize_text(row.to_text()))
