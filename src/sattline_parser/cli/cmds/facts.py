"""``sattline facts`` - query one policy-free project fact family."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from sattline_parser.cli._project_load import add_project_load_flags, load_project
from sattline_parser.project import (
    FACT_FAMILIES,
    FactFamily,
    FactQueryError,
    FactQueryResult,
    LoadValidation,
    ProjectLoadError,
)
from sattline_parser.project.facts import query_facts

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
        "facts",
        help="query one policy-free project fact family",
    )
    add_project_load_flags(parser)
    add_output_flags(parser)
    parser.add_argument(
        "--family",
        required=True,
        choices=FACT_FAMILIES,
        help="fact family to project",
    )
    parser.add_argument(
        "--of",
        metavar="NAME",
        help="restrict the query to this loaded unit",
    )
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="keep rows under this slash or dot separated module path prefix",
    )
    parser.add_argument(
        "--name",
        metavar="NAME",
        help="keep rows whose name matches under the language fold",
    )
    parser.add_argument(
        "--instance",
        metavar="PATH",
        help="keep rows under this instance path prefix; unknown paths are a query error",
    )
    parser.add_argument(
        "--formal",
        metavar="NAME",
        help="keep parameter bindings for this formal name; only valid with parameter-bindings",
    )
    parser.add_argument(
        "--unresolved-only",
        action="store_true",
        help="keep rows whose shared outcome is unresolved, ambiguous, or unproven",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N rows")
    parser.add_argument(
        "--fields",
        metavar="FIELDS",
        help="comma-separated family fields to keep in row output; common row identity fields are always kept",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="emit counts by family, kind, and outcome instead of per-row payloads",
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    if args.formal is not None and args.family != FactFamily.PARAMETER_BINDINGS.value:
        raise CliError("--formal applies only to --family parameter-bindings")
    fields = _parse_fields(args.fields)
    try:
        project = load_project(args, validate=LoadValidation.NONE, load_distribution=False)
    except ProjectLoadError as exc:
        _emit_failure([project_load_failure_finding(exc)], args=args)
        return int(ExitCode.FINDINGS)
    try:
        result = query_facts(
            project,
            args.family,
            unit=args.of,
            module=args.module,
            name=args.name,
            instance=args.instance,
            formal=args.formal,
            unresolved_only=args.unresolved_only,
            limit=args.limit,
        )
    except FactQueryError as exc:
        finding = Finding(
            severity="error",
            message=bounded_message(str(exc)),
            rule=PROJECT_QUERY_RULE,
        )
        _emit_failure([finding], args=args)
        return int(ExitCode.FINDINGS)
    _emit_result(result, args=args, fields=fields)
    return int(ExitCode.OK)


def _parse_fields(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    fields = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    if not fields:
        raise CliError("--fields requires at least one field name")
    return fields


def _emit_failure(findings: Sequence[Finding], *, args: argparse.Namespace) -> None:
    emit_findings(
        findings,
        args=args,
        schema="facts",
        extra={
            "mode": args.mode,
            "family": args.family,
            "rows": [],
            "count": 0,
            "budget_exhausted": False,
        },
        jsonl_as_document=True,
    )


def _emit_result(
    result: FactQueryResult,
    *,
    args: argparse.Namespace,
    fields: tuple[str, ...] | None,
) -> None:
    rows = result.rows
    family = result.family
    count = result.count
    budget_exhausted = result.budget_exhausted
    summary_mode = bool(args.summary)
    if args.json or args.jsonl:
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.facts",
            "mode": args.mode,
            "family": family.value,
            "ok": True,
            "counts": {"error": 0},
            "findings": [],
            "rows": [] if summary_mode else [row.to_json(fields=fields) for row in rows],
            "count": count,
            "budget_exhausted": budget_exhausted,
            **result.metadata_fields(),
        }
        if summary_mode:
            payload["summary"] = result.summary()
            payload["rows_omitted"] = True
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"{sanitize_text(family.value)}: {count}")
    if summary_mode:
        for kind, kind_count in result.kind_counts().items():
            print(f"  kind {sanitize_text(kind)}: {kind_count}")
        for outcome, outcome_count in result.outcome_counts().items():
            print(f"  outcome {sanitize_text(outcome)}: {outcome_count}")
        return
    for row in rows:
        print(sanitize_text(row.to_text(fields=fields)))
