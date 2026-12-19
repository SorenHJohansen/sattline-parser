"""``sattline decode`` — turn a compact/coded source into plain text."""

from __future__ import annotations

import argparse
import sys

from sattline_parser.preprocessing import PreprocessError, preprocess_source

from .._errors import CliError
from .._exit import ExitCode
from .._io import display_path, encoding_name, read_source
from .._json import SCHEMA_PREFIX, write_document
from ._common import SubparserRegistry, add_source_flags, reject_companion

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "decode", help="decode a compact/coded source into plain text"
    )
    parser.add_argument("path", metavar="PATH", help="source file, or '-' for stdin")
    add_source_flags(parser)
    report = parser.add_mutually_exclusive_group()
    report.add_argument("--report", action="store_true", help="emit a JSON report instead of the text")
    report.add_argument("--json", action="store_true", help="emit the text inside a JSON document")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    reject_companion(args.path, stdin_name=args.stdin_name)
    source = read_source(args.path, name=args.stdin_name)
    try:
        document = preprocess_source(source.text)
    except PreprocessError as exc:
        raise CliError(f"{source.name}: {exc}") from exc
    report = {
        "schema": f"{SCHEMA_PREFIX}.decode",
        "file": display_path(
            source.name,
            absolute=args.path_style == "absolute",
            stdin=source.from_stdin,
        ),
        "encoding": encoding_name(source.text, coded=source.coded),
        "original_length": source.original_length,
        "decoded_length": len(document.normalized_text),
    }
    if args.report:
        write_document(report)
    elif args.json:
        write_document({**report, "decoded": document.normalized_text})
    else:
        sys.stdout.write(document.normalized_text)
    return int(ExitCode.OK)
