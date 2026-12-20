"""``sattline schema``: print the exported CLI payload JSON Schema documents."""

from __future__ import annotations

import argparse

from sattline_parser.schemas import SCHEMAS, schema_document

from .._errors import CliError
from .._exit import ExitCode
from .._json import write_document
from ._common import SubparserRegistry

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("schema", help="print the JSON Schema for a CLI payload")
    parser.add_argument(
        "schema_id",
        nargs="?",
        metavar="ID",
        help="schema id such as sattline.v1.check, or the short command name such as check",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="print every schema document, one compact JSON document per line",
    )
    parser.set_defaults(handler=run)


def _resolve(value: str) -> str:
    if value in SCHEMAS:
        return SCHEMAS[value]
    if value in SCHEMAS.values():
        return value
    known = ", ".join(SCHEMAS.values())
    raise CliError(f"unknown schema id {value!r} (known ids: {known})")


def run(args: argparse.Namespace) -> int:
    if args.all:
        if args.schema_id is not None:
            raise CliError("--all cannot be combined with a schema id")
        for schema_id in SCHEMAS.values():
            write_document(schema_document(schema_id), compact=True)
        return int(ExitCode.OK)
    if args.schema_id is None:
        known = ", ".join(SCHEMAS.values())
        raise CliError(f"expected a schema id or --all (known ids: {known})")
    write_document(schema_document(_resolve(args.schema_id)))
    return int(ExitCode.OK)
