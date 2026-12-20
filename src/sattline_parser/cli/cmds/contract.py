"""``sattline contract``: summarize one policy-free module contract."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from sattline_parser.cli._project_load import add_project_load_flags, load_project
from sattline_parser.project import LoadValidation, ProjectLoadError, StorageBudget
from sattline_parser.project.contracts import (
    ContractOptionError,
    ContractQueryError,
    ModuleContract,
    module_contract,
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
    non_negative_int,
    positive_int,
    project_load_failure_finding,
)

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "contract",
        help="summarize one module definition or concrete module instance",
    )
    add_project_load_flags(parser)
    add_output_flags(parser)
    parser.add_argument("--of", required=True, metavar="NAME", help="loaded unit to summarize")
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="module definition path; default: the unit root definition",
    )
    parser.add_argument(
        "--instance",
        metavar="PATH",
        help="concrete instance path; mutually exclusive with --module",
    )
    parser.add_argument(
        "--formal",
        metavar="NAME",
        help="restrict formals, mappings, and child bindings to one declared formal",
    )
    parser.add_argument(
        "--max-depth",
        type=positive_int,
        metavar="N",
        help="override the storage expansion depth limit",
    )
    parser.add_argument(
        "--max-instances",
        type=positive_int,
        metavar="N",
        help="override the storage expansion instance limit",
    )
    parser.add_argument(
        "--max-locations",
        type=positive_int,
        metavar="N",
        help="override the storage expansion location limit",
    )
    parser.add_argument(
        "--max-calls",
        type=positive_int,
        metavar="N",
        help="override the storage expansion call occurrence limit",
    )
    parser.add_argument(
        "--max-assignments",
        type=positive_int,
        metavar="N",
        help="override the storage expansion assignment occurrence limit",
    )
    parser.add_argument(
        "--max-code-blocks",
        type=positive_int,
        metavar="N",
        help="override the storage expansion code block limit",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="emit only counts by outcome, unresolved reason, and budget state",
    )
    parser.add_argument(
        "--show-unresolved",
        action="store_true",
        help="include unresolved detail rows, also when --summary is given",
    )
    parser.add_argument(
        "--unresolved-limit",
        type=non_negative_int,
        metavar="N",
        help="show at most N unresolved detail rows (default: 10; 0 shows none)",
    )
    parser.add_argument(
        "--unresolved-all",
        action="store_true",
        help="show every unresolved detail row",
    )
    parser.add_argument(
        "--unresolved-group-by",
        choices=("reason",),
        default="reason",
        metavar="DIM",
        help="group unresolved summary counts by reason (default: reason)",
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    if args.module is not None and args.instance is not None:
        raise CliError("--module and --instance cannot be combined")
    if args.unresolved_all and args.unresolved_limit is not None:
        raise CliError("--unresolved-all and --unresolved-limit cannot be combined")
    budget = _budget(args)
    try:
        project = load_project(args, validate=LoadValidation.NONE, load_distribution=False)
    except ProjectLoadError as exc:
        _emit_failure([project_load_failure_finding(exc)], args=args)
        return int(ExitCode.FINDINGS)
    try:
        contract = module_contract(
            project,
            unit=args.of,
            module_path=args.module,
            instance_path=args.instance,
            formal=args.formal,
            budget=budget,
            unresolved_limit=args.unresolved_limit,
            unresolved_all=args.unresolved_all,
            show_unresolved=args.show_unresolved,
            unresolved_group_by=args.unresolved_group_by,
            summary=args.summary,
        )
    except ContractOptionError as exc:
        raise CliError(str(exc)) from exc
    except ContractQueryError as exc:
        finding = Finding(
            severity="error",
            message=bounded_message(str(exc)),
            rule=PROJECT_QUERY_RULE,
        )
        _emit_failure([finding], args=args)
        return int(ExitCode.FINDINGS)
    _emit_contract(contract, args=args)
    return int(ExitCode.OK)


def _budget(args: argparse.Namespace) -> StorageBudget | None:
    limits = (
        args.max_depth,
        args.max_instances,
        args.max_locations,
        args.max_calls,
        args.max_assignments,
        args.max_code_blocks,
    )
    if all(limit is None for limit in limits):
        return None
    defaults = StorageBudget()
    return StorageBudget(
        max_depth=defaults.max_depth if args.max_depth is None else args.max_depth,
        max_instances=defaults.max_instances if args.max_instances is None else args.max_instances,
        max_locations=defaults.max_locations if args.max_locations is None else args.max_locations,
        max_calls=defaults.max_calls if args.max_calls is None else args.max_calls,
        max_assignments=defaults.max_assignments if args.max_assignments is None else args.max_assignments,
        max_code_blocks=defaults.max_code_blocks if args.max_code_blocks is None else args.max_code_blocks,
    )


def _emit_failure(findings: Sequence[Finding], *, args: argparse.Namespace) -> None:
    payload: dict[str, object] = {
        "schema": f"{SCHEMA_PREFIX}.contract",
        "mode": args.mode,
        "ok": False,
        "counts": {"error": len(findings)},
        "findings": [finding.to_json() for finding in findings],
        "subject_kind": None,
        "unit": args.of,
        "program": None,
        "module_path": None,
        "scope_path": None,
        "instance_path": None,
        "formals": [],
        "variables": [],
        "mappings": [],
        "children": [],
        "unresolved": [],
        "budget_exhausted": False,
        "unresolved_summary": [],
        "unresolved_total": 0,
        "unresolved_truncated": False,
        "summary": {
            "outcomes": [],
            "unresolved_by_reason": [],
            "unresolved_total": 0,
            "unresolved_shown": 0,
            "unresolved_truncated": False,
            "budget_exhausted": False,
        },
    }
    if args.json or args.jsonl:
        write_document(payload, compact=bool(args.jsonl))
        return
    emit_findings(findings, args=args, schema="contract", extra={}, jsonl_as_document=True)


def _emit_contract(contract: ModuleContract, *, args: argparse.Namespace) -> None:
    if args.json or args.jsonl:
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.contract",
            "mode": args.mode,
            "ok": True,
            "counts": {"error": 0},
            "findings": [],
            **contract.to_json(),
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(sanitize_text(contract.to_text()))
