"""``sattline search`` — conservative structural pattern search over a project."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from sattline_parser.cli._project_load import add_project_load_flags, load_project
from sattline_parser.project import LoadValidation, ProjectLoadError
from sattline_parser.project.search import (
    FieldConstraint,
    PatternSyntaxError,
    StructuralPattern,
    StructuralSearchError,
    StructuralSearchResult,
    parse_structural_pattern,
    search_structural,
    structural_node_catalog,
)

from .._errors import CliError
from .._exit import ExitCode
from .._findings import PROJECT_QUERY_RULE, Finding, bounded_message
from .._json import SCHEMA_PREFIX, write_document
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    emit_findings,
    positive_int,
    project_load_failure_finding,
)

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "search",
        help="search a loaded project's AST for exact structural pattern matches",
        epilog=(
            "Use --list-nodes to print every supported AST node kind and its fields. "
            "--node with repeatable --field NAME=VALUE builds a flat scalar pattern; "
            "use --pattern for nested constraints."
        ),
    )
    add_project_load_flags(parser)
    add_output_flags(parser)
    pattern_group = parser.add_mutually_exclusive_group()
    pattern_group.add_argument(
        "--pattern",
        metavar="JSON",
        help='conservative JSON structural pattern, e.g. \'{"node": "VarRef", "fields": {"name": "X"}}\'',
    )
    pattern_group.add_argument(
        "--pattern-file",
        metavar="PATH",
        help="read the JSON structural pattern from a file",
    )
    pattern_group.add_argument(
        "--node",
        metavar="NODE",
        help="AST node kind for a flat shorthand pattern constrained with --field",
    )
    parser.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help=(
            "exact top-level field constraint for --node; repeatable, values parse as JSON "
            "scalars when valid and otherwise match as strings"
        ),
    )
    parser.add_argument(
        "--list-nodes",
        action="store_true",
        help="print supported AST node kinds and fields, then exit",
    )
    parser.add_argument("--of", "--unit", dest="unit", metavar="NAME", help="search only this loaded unit")
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="keep matches under this module path prefix or module-type name",
    )
    parser.add_argument("--name", metavar="NAME", help="keep matches whose node name matches under the language fold")
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N matches")
    parser.add_argument(
        "--no-resolve",
        action="store_true",
        help="skip resolution evidence for VarRef, FuncCall, and ModuleTypeInstance matches",
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    if args.list_nodes:
        _emit_nodes()
        return int(ExitCode.OK)
    pattern = _pattern_from_args(args)
    try:
        project = load_project(args, validate=LoadValidation.NONE, load_graphics=False, load_distribution=False)
    except ProjectLoadError as exc:
        _emit_failure([project_load_failure_finding(exc)], pattern=pattern, args=args)
        return int(ExitCode.FINDINGS)
    try:
        result = search_structural(
            project,
            pattern,
            unit=args.unit,
            module=args.module,
            name=args.name,
            limit=args.limit,
            resolve=not args.no_resolve,
        )
    except StructuralSearchError as exc:
        finding = Finding(
            severity="error",
            message=bounded_message(str(exc)),
            rule=PROJECT_QUERY_RULE,
        )
        _emit_failure([finding], pattern=pattern, args=args)
        return int(ExitCode.FINDINGS)
    _emit_result(result, args=args)
    return int(ExitCode.OK)


def _emit_nodes() -> None:
    for name, fields in structural_node_catalog().items():
        print(f"{name}: {', '.join(fields)}")


def _pattern_from_args(args: argparse.Namespace) -> StructuralPattern:
    if args.node is not None:
        try:
            return StructuralPattern(node=args.node, fields=_field_constraints(args.field))
        except PatternSyntaxError as exc:
            raise CliError(str(exc)) from exc
    if args.field:
        raise CliError("--field requires --node")
    if args.pattern is None and args.pattern_file is None:
        raise CliError("expected --pattern, --pattern-file, or --node")
    text = _pattern_text(args)
    try:
        return parse_structural_pattern(text)
    except PatternSyntaxError as exc:
        raise CliError(str(exc)) from exc


def _field_constraints(raw_fields: list[str]) -> dict[str, FieldConstraint]:
    constraints: dict[str, FieldConstraint] = {}
    for item in raw_fields:
        name, separator, raw_value = item.partition("=")
        if not separator or not name:
            raise CliError(f"--field expects NAME=VALUE, got {item!r}")
        if name in constraints:
            raise CliError(f"duplicate --field constraint {name!r}")
        constraints[name] = _field_constraint(name, raw_value)
    return constraints


def _field_constraint(name: str, raw_value: str) -> FieldConstraint:
    if raw_value == "":
        return ""
    try:
        value = json.loads(raw_value)
    except json.JSONDecodeError:
        if raw_value.lstrip().startswith(("{", "[")):
            raise CliError(f"--field {name!r} value is not valid JSON") from None
        return raw_value
    if isinstance(value, (list, dict)):
        raise CliError(f"--field {name!r} accepts a scalar value; use --pattern for nested constraints")
    if isinstance(value, float) and not math.isfinite(value):
        raise CliError(f"--field {name!r} does not accept non-finite numbers")
    return value


def _pattern_text(args: argparse.Namespace) -> str:
    if args.pattern is not None:
        return args.pattern
    path = Path(args.pattern_file)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise CliError(f"cannot read pattern file {path}: {exc}") from exc


def _emit_failure(findings: list[Finding], *, pattern: StructuralPattern, args: argparse.Namespace) -> None:
    emit_findings(
        findings,
        args=args,
        schema="search",
        extra={
            "mode": args.mode,
            "pattern": pattern.to_json(),
            "rows": [],
            "count": 0,
        },
        jsonl_as_document=True,
    )


def _emit_result(result: StructuralSearchResult, *, args: argparse.Namespace) -> None:
    if args.json or args.jsonl:
        matches = [match.to_json() for match in result.matches]
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.search",
            "mode": args.mode,
            "pattern": result.pattern.to_json(),
            "ok": True,
            "counts": {"error": 0},
            "findings": [],
            "rows": matches,
            "count": result.count,
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"matches: {result.count}")
    for match in result.matches:
        print(sanitize_text(match.to_text()))
