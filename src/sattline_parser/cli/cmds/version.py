"""``sattline version`` — tool and JSON schema versions."""

from __future__ import annotations

import argparse

from sattline_parser import __version__

from .._exit import ExitCode
from .._json import SCHEMA_PREFIX
from ._common import SubparserRegistry, emit_payload

__all__ = ["COMMANDS", "register", "run"]

COMMANDS = (
    "check",
    "parse",
    "query",
    "search",
    "review",
    "project",
    "facts",
    "contract",
    "graphics",
    "decode",
    "diff",
    "corpus",
    "rules",
    "version",
)

SCHEMAS = {
    "version": f"{SCHEMA_PREFIX}.version",
    "check": f"{SCHEMA_PREFIX}.check",
    "parse": f"{SCHEMA_PREFIX}.parse",
    "query": f"{SCHEMA_PREFIX}.query",
    "search": f"{SCHEMA_PREFIX}.search",
    "review": f"{SCHEMA_PREFIX}.review",
    "project": f"{SCHEMA_PREFIX}.project",
    "facts": f"{SCHEMA_PREFIX}.facts",
    "contract": f"{SCHEMA_PREFIX}.contract",
    "graphics": f"{SCHEMA_PREFIX}.graphics",
    "decode": f"{SCHEMA_PREFIX}.decode",
    "diff": f"{SCHEMA_PREFIX}.diff",
    "corpus": f"{SCHEMA_PREFIX}.corpus",
    "rules": f"{SCHEMA_PREFIX}.rules",
}


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("version", help="print the tool and JSON schema versions")
    parser.add_argument("--json", action="store_true", help="emit a JSON document")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    if args.json:
        emit_payload(
            {"tool": "sattline", "version": __version__, "commands": list(COMMANDS), "schemas": SCHEMAS},
            args=args,
            schema="version",
        )
    else:
        print(f"sattline {__version__}")
    return int(ExitCode.OK)
