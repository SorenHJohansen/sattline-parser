"""``sattline version`` — tool and JSON schema versions."""

from __future__ import annotations

import argparse
import json

from sattline_parser import __version__

from .._exit import ExitCode
from .._metadata import COMMANDS, SCHEMA_PREFIX, SCHEMAS, SubparserRegistry

__all__ = ["COMMANDS", "SCHEMAS", "register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("version", help="print the tool and JSON schema versions")
    parser.add_argument("--json", action="store_true", help="emit a JSON document")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    if args.json:
        payload = {
            "schema": f"{SCHEMA_PREFIX}.version",
            "tool": "sattline",
            "version": __version__,
            "commands": list(COMMANDS),
            "schemas": SCHEMAS,
        }
        print(json.dumps(payload, ensure_ascii=True, allow_nan=False, indent=2))
    else:
        print(f"sattline {__version__}")
    return int(ExitCode.OK)
