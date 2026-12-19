"""``sattline parse`` — the structure of one unit, without validation noise."""

from __future__ import annotations

import argparse

from sattline_parser._json_types import validate_json
from sattline_parser.api import parse_source_text, split_source_lines
from sattline_parser.errors import PARSE_FAILURES

from .._exit import ExitCode
from .._findings import DECODE_RULE, Finding, finding_from_parse_error
from .._io import SourceDecodeError, display_path, read_source
from .._json import SCHEMA_PREFIX, write_document
from .._text import sanitize_text
from .._validate import summarise
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_source_flags,
    emit_findings,
    emit_payload,
    positive_int,
    reject_companion,
)

__all__ = ["DEFAULT_DEPTH", "register", "run"]

DEFAULT_DEPTH = 5


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("parse", help="show the structure of one unit")
    parser.add_argument("path", metavar="PATH", help="source file, or '-' for stdin")
    add_source_flags(parser)
    add_output_flags(parser)
    parser.add_argument("--tree", action="store_true", help="emit the AST as JSON instead of a summary")
    parser.add_argument(
        "--depth",
        type=positive_int,
        default=DEFAULT_DEPTH,
        metavar="N",
        help=f"how deep to serialise with --tree (default: {DEFAULT_DEPTH})",
    )
    parser.add_argument("--compact", action="store_true", help="emit JSON on one line")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    reject_companion(args.path, stdin_name=args.stdin_name)
    absolute = args.path_style == "absolute"
    try:
        source = read_source(args.path, name=args.stdin_name)
    except SourceDecodeError as exc:
        display = display_path(exc.name, absolute=absolute, stdin=exc.from_stdin)
        finding = Finding(severity="error", message=exc.detail, rule=DECODE_RULE, file=display)
        emit_findings([finding], args=args, schema="parse", extra={"file": display}, compact=args.compact)
        return int(ExitCode.FINDINGS)
    name, text = source.name, source.text
    display = display_path(name, absolute=absolute, stdin=source.from_stdin)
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
        emit_findings([finding], args=args, schema="parse", extra={"file": display}, compact=args.compact)
        return int(ExitCode.FINDINGS)
    if args.tree:
        # The envelope adds one composite level above the tree; the CLI depth
        # argument bounds the tree itself, so encode the document one level deeper.
        write_document(
            {
                "schema": f"{SCHEMA_PREFIX}.parse",
                "file": display,
                "tree": picture,
                "ok": True,
                "findings": [],
            },
            compact=args.compact or bool(args.jsonl),
            depth=args.depth + 1,
        )
        return int(ExitCode.OK)
    summary = summarise(display, text, picture, coded=source.coded)
    if args.json or args.jsonl:
        emit_payload({**summary, "ok": True, "findings": []}, args=args, schema="parse", compact=args.compact)
        return int(ExitCode.OK)
    for label, value in summary.items():
        validated = validate_json(value)
        if isinstance(validated, dict):
            print(f"{sanitize_text(label)}:")
            for key, item in validated.items():
                print(f"  {sanitize_text(str(key))}: {sanitize_text(str(item))}")
        else:
            print(f"{sanitize_text(label)}: {sanitize_text(str(validated))}")
    return int(ExitCode.OK)
