"""``sattline search`` — conservative structural pattern search over a project."""

from __future__ import annotations

import argparse
from pathlib import Path

from sattline_parser.cli._project_load import add_project_load_flags, load_project
from sattline_parser.project import ProjectLoadError
from sattline_parser.project.search import (
    PatternSyntaxError,
    StructuralPattern,
    StructuralSearchError,
    StructuralSearchResult,
    parse_structural_pattern,
    search_structural,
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
    )
    add_project_load_flags(parser)
    add_output_flags(parser)
    pattern_group = parser.add_mutually_exclusive_group(required=True)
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
    parser.add_argument("--of", "--unit", dest="unit", metavar="NAME", help="search only this loaded unit")
    parser.add_argument("--module", metavar="PATH", help="keep matches under this module path prefix")
    parser.add_argument("--name", metavar="NAME", help="keep matches whose node name matches under the language fold")
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N matches")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    try:
        pattern = parse_structural_pattern(_pattern_text(args))
    except PatternSyntaxError as exc:
        raise CliError(str(exc)) from exc
    try:
        project = load_project(args)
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
            "matches": [],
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
            "matches": matches,
            "count": result.count,
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"matches: {result.count}")
    for match in result.matches:
        print(sanitize_text(match.to_text()))
