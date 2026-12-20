"""Static CLI command metadata used before a command module is loaded."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

__all__ = [
    "COMMANDS",
    "COMMAND_NAMES",
    "COMMAND_SPECS",
    "SCHEMAS",
    "SCHEMA_PREFIX",
    "CommandSpec",
    "SubparserRegistry",
]

#: Every payload the CLI emits is tagged with a versioned schema id.
SCHEMA_PREFIX = "sattline.v1"


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """The name and top-level help line of one subcommand."""

    name: str
    help: str


COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("check", "decode, parse and validate sources"),
    CommandSpec("parse", "show the structure of one unit"),
    CommandSpec("query", "answer one structural question about a unit"),
    CommandSpec("search", "search a loaded project's AST for exact structural pattern matches"),
    CommandSpec("review", "dump a compact source-preserving review of one unit"),
    CommandSpec("project", "load a project tree: programs, artifacts, dependencies"),
    CommandSpec("facts", "query one policy-free project fact family"),
    CommandSpec("contract", "summarize one module definition or concrete module instance"),
    CommandSpec("graphics", "read a graphics companion: bindings and scan messages"),
    CommandSpec("decode", "decode a compact/coded source into plain text"),
    CommandSpec("diff", "compare the official and draft code files of one unit"),
    CommandSpec("corpus", "parse and validate a whole tree"),
    CommandSpec("rules", "list validator rules by id, name and status"),
    CommandSpec("version", "print the tool and JSON schema versions"),
    CommandSpec("completion", "print a static shell completion script"),
)

COMMANDS: tuple[str, ...] = tuple(spec.name for spec in COMMAND_SPECS)
COMMAND_NAMES: frozenset[str] = frozenset(COMMANDS)

#: Schema ids in the authoritative ``version --json`` order.
SCHEMAS: dict[str, str] = {
    name: f"{SCHEMA_PREFIX}.{name}"
    for name in (
        "version",
        "check",
        "parse",
        "query",
        "search",
        "review",
        "project",
        "project.partial",
        "facts",
        "contract",
        "graphics",
        "decode",
        "diff",
        "corpus",
        "rules",
    )
}


class SubparserRegistry(Protocol):
    """The slice of argparse's subparser action a command registers against."""

    add_parser: Callable[..., argparse.ArgumentParser]
