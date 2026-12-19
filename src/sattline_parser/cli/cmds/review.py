"""The ``sattline review`` command: a compact source-preserving dump of one unit."""

from __future__ import annotations

import argparse

from sattline_parser.api import split_source_lines
from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.review import ReviewDocument, ReviewFilterError, review_source_text

from .._errors import CliError
from .._exit import ExitCode
from .._findings import DECODE_RULE, Finding, finding_from_parse_error
from .._io import SourceDecodeError, display_path, encoding_name, read_source
from .._json import SCHEMA_PREFIX, write_document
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
        help="only rows in this module path prefix or matching this module-type name",
    )
    parser.add_argument(
        "--kind",
        action="append",
        metavar="KIND",
        help=(
            "only rows of these kinds: module, module_instance, equation, sequence, step, "
            "transition, subsequence, substep, statement, expression, literal, comment "
            "(comma-separated or repeatable; singular or plural)"
        ),
    )
    parser.add_argument(
        "--lines",
        type=_line_range,
        metavar="START:END",
        help="only rows whose one-based start line is inside this inclusive range",
    )
    parser.add_argument(
        "--no-comments",
        action="store_true",
        help="omit comment rows",
    )
    parser.add_argument(
        "--no-literals",
        action="store_true",
        help="omit numeric literal rows",
    )
    parser.add_argument(
        "--outline",
        action="store_true",
        help="only structural outline rows: modules, equations, sequences, steps, and transitions",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N rows")
    parser.set_defaults(handler=run)


def _line_range(value: str) -> tuple[int, int]:
    """Parse an inclusive one-based ``START:END`` source line range."""
    pieces = value.split(":")
    if len(pieces) != 2:
        raise argparse.ArgumentTypeError(f"expected START:END, got {value!r}")
    try:
        start = int(pieces[0])
        end = int(pieces[1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected integer START:END, got {value!r}") from exc
    if start < 1 or end < 1:
        raise argparse.ArgumentTypeError("line numbers must be 1 or greater")
    if start > end:
        raise argparse.ArgumentTypeError(f"line range start {start} exceeds end {end}")
    return start, end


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
    start_line = None
    end_line = None
    if args.lines is not None:
        start_line, end_line = args.lines
    try:
        document = review_source_text(
            text,
            name=name,
            coded=source.coded,
            module=args.module,
            kinds=args.kind,
            start_line=start_line,
            end_line=end_line,
            outline=args.outline,
            include_comments=not args.no_comments,
            include_literals=not args.no_literals,
            limit=args.limit,
            log_failures=False,
        )
    except ReviewFilterError as exc:
        raise CliError(str(exc)) from exc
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
        write_document(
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
        return
    if args.jsonl:
        for row in document.rows:
            write_document(row.to_json(), compact=True)
        write_document(
            {
                "schema": f"{SCHEMA_PREFIX}.review",
                "summary": True,
                "counts": {"error": 0},
            },
            compact=True,
        )
        return
    for row in document.rows:
        print(sanitize_text(row.to_text()))
