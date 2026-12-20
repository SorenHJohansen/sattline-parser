"""``sattline project`` — what a tree contains and how it depends."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TypeGuard

from sattline_parser.__version__ import __version__
from sattline_parser.ast import SourceSpan
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    DistributionTarget,
    ExpandedModuleInstance,
    LoadDiagnostic,
    ModuleInstantiationEdge,
    ModuleInstantiationGraph,
    ModuleInstantiationNode,
    ModuleInstantiationUnresolved,
    ModuleNode,
    ProjectIndex,
    ProjectLoadError,
    ResolvedAccess,
    ResolvedDefinition,
    ResolvedParameterBinding,
    ResolvedReference,
    SattLineProgram,
    SattLineProject,
)
from sattline_parser.project.module_selectors import (
    ModuleSelector,
    classify_module_selector,
    instance_moduletype_names,
    instance_selector_paths,
    known_selector_paths,
    module_selector_matches_paths,
    parse_module_selector,
    split_module_path_segments,
)
from sattline_parser.project.validation_rows import validation_rows as project_validation_rows
from sattline_parser.validation.mapping_storage import StorageIdentity
from sattline_parser.validation.rules import RULES

from .._errors import CliError
from .._exit import ExitCode
from .._findings import PROJECT_QUERY_RULE, Finding
from .._json import SCHEMA_PREFIX, dumps, to_jsonable, write_document
from .._project_load import add_project_load_flags, load_project, load_project_many
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_sarif_flag,
    emit_findings,
    emit_sarif,
    fails_on,
    positive_int,
    project_load_failure_finding,
    require_plain_output,
    resolve_rule_filters,
)

__all__ = ["INSPECT_CHOICES", "INSPECT_KINDS", "register", "run"]

Edge = dict[str, str]

#: Canonical project inspection kinds, in help order.
INSPECT_KINDS: tuple[str, ...] = (
    "module-tree",
    "definitions",
    "references",
    "instances",
    "mappings",
    "accesses",
    "instantiation",
)

#: Values ``--inspect`` accepts, including aliases for the module tree.
INSPECT_CHOICES: tuple[str, ...] = (
    "module-tree",
    "module-trees",
    "tree",
    "definitions",
    "references",
    "instances",
    "mappings",
    "accesses",
    "instantiation",
)

_INSPECT_ALIASES: dict[str, str] = {"module-trees": "module-tree", "tree": "module-tree"}

#: Convenience boolean flags and the canonical kind each one selects.
_INSPECT_FLAG_KINDS: tuple[tuple[str, str], ...] = (
    ("module_tree", "module-tree"),
    ("definitions", "definitions"),
    ("references", "references"),
    ("instances", "instances"),
    ("mappings", "mappings"),
    ("accesses", "accesses"),
    ("instantiation", "instantiation"),
)

_INSPECT_NAMED_KEYS: dict[str, str] = {
    "module-tree": "module_trees",
    "definitions": "definitions",
    "references": "references",
    "instances": "instances",
    "mappings": "mappings",
    "accesses": "accesses",
}


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "project", help="load a project tree: programs, artifacts, dependencies"
    )
    add_project_load_flags(parser)
    add_output_flags(parser)
    add_sarif_flag(parser)
    parser.add_argument("--graph", action="store_true", help="print the dependency edges and validation rows")
    parser.add_argument(
        "--inspect",
        choices=INSPECT_CHOICES,
        help=(
            "inspect one resolved project fact kind: module-tree (aliases module-trees, tree), "
            "definitions, references, instances, mappings, accesses, or instantiation"
        ),
    )
    parser.add_argument("--module-tree", action="store_true", help="inspect each selected unit's module tree")
    parser.add_argument("--definitions", action="store_true", help="inspect resolved declarations")
    parser.add_argument("--references", action="store_true", help="inspect resolved name references")
    parser.add_argument("--instances", action="store_true", help="inspect expanded module instances")
    parser.add_argument("--mappings", action="store_true", help="inspect resolved parameter mappings")
    parser.add_argument("--accesses", action="store_true", help="inspect resolved variable accesses")
    parser.add_argument("--instantiation", action="store_true", help="inspect the concrete instantiation graph")
    parser.add_argument(
        "--name",
        metavar="NAME",
        help="only inspection rows with this name, folded with the language name table",
    )
    parser.add_argument(
        "--module",
        metavar="PATH",
        help="only inspection rows under this slash or dot separated module path prefix",
    )
    parser.add_argument("--limit", type=positive_int, metavar="N", help="stop after N inspection rows")
    parser.add_argument(
        "--of",
        metavar="NAME",
        help="restrict the graph, inspection, and validation rows to this program",
    )
    parser.add_argument(
        "--target",
        action="append",
        metavar="NAME",
        help="only validation rows for this program (and inspect only this unit); repeatable, comma-separated accepted",
    )
    parser.add_argument(
        "--rule",
        action="append",
        metavar="RULE",
        help="only validation rows for this active rule id or enum name; repeatable",
    )
    parser.add_argument(
        "--partial",
        action="store_true",
        help="load requested targets independently and report each target's outcome",
    )
    parser.add_argument("--reverse", action="store_true", help="follow dependents instead of dependencies")
    parser.add_argument("--depth", type=positive_int, metavar="N", help="limit the graph traversal depth")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    require_plain_output(args)
    inspection = _requested_inspection(args)
    if args.sarif and (args.of is not None or args.graph or inspection is not None):
        raise CliError("--sarif cannot be combined with --of, --graph, or inspection")
    if args.graph and inspection is not None:
        raise CliError("--graph cannot be combined with inspection options")
    if args.reverse and args.of is None:
        raise CliError("--reverse requires --of")
    if args.depth is not None and args.of is None:
        raise CliError("--depth requires --of")
    if inspection is not None and (args.reverse or args.depth is not None):
        raise CliError("--reverse and --depth apply only to --graph")
    if inspection is None and (args.name is not None or args.module is not None or args.limit is not None):
        raise CliError("--name, --module, and --limit require --inspect or an inspection flag")
    rule_ids = _resolve_rule_filter(args)
    target_names = _parse_filter_targets(args.target)
    if args.partial:
        if (
            args.graph
            or args.sarif
            or inspection is not None
            or args.of is not None
            or args.target is not None
            or args.reverse
            or args.depth is not None
            or args.name is not None
            or args.module is not None
            or args.limit is not None
        ):
            raise CliError("--partial supports only the project summary")
        return _run_partial(args, rule_ids)
    try:
        project = load_project(args)
    except CliError:
        raise
    except ProjectLoadError as exc:
        # A tree that cannot be loaded is a finding about the tree. Anything
        # else is a bug in this tool and must reach main()'s internal-error path.
        finding = project_load_failure_finding(exc)
        _report_findings(
            [finding],
            args=args,
            extra={"programs": [], "edges": [], "diagnostics": [], "validation": []},
        )
        return int(ExitCode.FINDINGS)
    programs = project.programs()
    load_diagnostics = project.diagnostics()
    scope_findings, of_program, target_programs = _resolve_query_scope(programs, args.of, target_names)
    if scope_findings:
        _report_findings(
            scope_findings,
            args=args,
            extra={"programs": [], "edges": [], "diagnostics": [], "validation": []},
        )
        return int(ExitCode.FINDINGS)
    scope_active = args.of is not None or bool(target_names)
    allowed = _allowed_program_names(programs, of_program, target_programs)
    validation_rows = _filter_validation_rows(_validation_rows(programs), allowed=allowed, rule_ids=rule_ids)
    selected_units = [
        program for program in programs.values() if allowed is None or fold_identifier(program.name) in allowed
    ]
    if inspection is not None:
        selector, selector_class, selector_valid = _inspection_module_selector(project, allowed, args)
        if not selector_valid:
            return int(ExitCode.FINDINGS)
        return _run_inspection(
            project,
            inspection,
            selected_units,
            validation_rows,
            scoped=scope_active,
            args=args,
            selector=selector,
            selector_class=selector_class,
        )
    edges = _edges(project, args)
    if args.sarif:
        emit_sarif(_sarif_findings(programs, allowed=allowed, rule_ids=rule_ids), version=__version__)
    elif args.graph:
        _emit_graph(edges, validation_rows, args=args)
    else:
        _emit_programs(programs, edges, load_diagnostics, validation_rows, args=args)
    failing = _validation_fails(validation_rows, args.fail_on)
    return int(ExitCode.FINDINGS if failing else ExitCode.OK)


def _run_partial(args: argparse.Namespace, rule_ids: frozenset[str] | None) -> int:
    results = load_project_many(args)
    rows: list[dict[str, object]] = []
    failed = False
    validation_failed = False
    for target, result in results.items():
        if result.project is None:
            failed = True
            error = result.error
            row: dict[str, object] = {
                "target": target,
                "ok": False,
                "error": None
                if error is None
                else {
                    "program": error.program,
                    "message": error.message,
                    "dependency": error.dependency,
                    "path": None if error.path is None else str(error.path),
                    "source_line": error.source_line,
                },
            }
            rows.append(row)
            continue
        project = result.project
        programs = project.programs()
        validation = _filter_validation_rows(_validation_rows(programs), allowed=None, rule_ids=rule_ids)
        validation_failed = validation_failed or _validation_fails(validation, args.fail_on)
        rows.append(
            {
                "target": target,
                "ok": True,
                "programs": [_program_row(program) for program in programs.values()],
                "diagnostics": [_diagnostic_row(item) for item in project.diagnostics()],
                "validation": validation,
            }
        )
    if args.json or args.jsonl:
        payload = {
            "schema": f"{SCHEMA_PREFIX}.project.partial",
            "mode": args.mode,
            "status": "failed"
            if failed and not any(bool(row["ok"]) for row in rows)
            else "partial"
            if failed
            else "ok",
            "targets": rows,
        }
        write_document(payload, compact=bool(args.jsonl))
    else:
        for target, result in results.items():
            if result.project is not None:
                print(f"{sanitize_text(target)}: ok programs={len(result.project.programs())}")
            elif result.error is not None:
                print(f"{sanitize_text(target)}: failed {sanitize_text(result.error.message)}")
            else:
                print(f"{sanitize_text(target)}: failed unknown error")
        print(f"targets: {len(rows)}")
    return int(ExitCode.FINDINGS if failed or validation_failed else ExitCode.OK)


def _inspection_module_selector(
    project: SattLineProject,
    allowed: frozenset[str] | None,
    args: argparse.Namespace,
) -> tuple[ModuleSelector | None, str | None, bool]:
    """Validate ``--module`` for inspection without building the index when unused."""
    if args.module is None:
        return None, None, True
    selector = _required_module_selector(args.module)
    index = project.index
    unit_programs = {
        key: program
        for key, program in index.programs_by_unit().items()
        if allowed is None or fold_identifier(program.name) in allowed
    }
    known_paths = known_selector_paths(
        index,
        unit_programs,
        all_programs=index.programs_by_unit(),
    )
    selector_class = classify_module_selector(selector, known_paths)
    if selector_class == "unknown":
        _report_findings(
            [
                Finding(
                    severity="error",
                    message=f"module selector {args.module!r} is not in the loaded project",
                    rule=PROJECT_QUERY_RULE,
                )
            ],
            args=args,
            extra={"rows": [], "validation": []},
        )
        return selector, selector_class, False
    return selector, selector_class, True


def _report_findings(findings: Sequence[Finding], *, args: argparse.Namespace, extra: Mapping[str, object]) -> None:
    """Emit one-off findings as SARIF, one project document, or text."""
    if args.sarif:
        emit_sarif(findings, version=__version__)
        return
    payload = {"mode": args.mode, **extra}
    emit_findings(
        findings,
        args=args,
        schema="project",
        extra=payload,
        jsonl_as_document=True,
    )


def _sarif_findings(
    programs: Mapping[str, SattLineProgram],
    *,
    allowed: frozenset[str] | None = None,
    rule_ids: frozenset[str] | None = None,
) -> list[Finding]:
    """Validation findings for a SARIF log, with each program's source path.

    The JSON rows carry the program name rather than the path, because a graph
    view is about units. SARIF annotates files, so the source path is the
    location here.
    """
    findings: list[Finding] = []
    for program in programs.values():
        if allowed is not None and fold_identifier(program.name) not in allowed:
            continue
        location = str(program.source_path) if program.source_path is not None else None
        for diagnostic in program.diagnostics:
            if rule_ids is not None and diagnostic.code.value not in rule_ids:
                continue
            span = diagnostic.span
            findings.append(
                Finding(
                    severity="error",
                    message=diagnostic.message,
                    rule=diagnostic.code.value,
                    file=location,
                    line=None if span is None else span.line,
                    column=None if span is None else span.column,
                )
            )
    return findings


def _validation_rows(programs: Mapping[str, SattLineProgram]) -> list[dict[str, object]]:
    return project_validation_rows(programs)


def _validation_fails(rows: Sequence[Mapping[str, object]], fail_on: str) -> bool:
    return fails_on(len(rows), fail_on)


def _edges(project: SattLineProject, args: argparse.Namespace) -> list[Edge]:
    """Every dependency edge, or the tree traversed from ``--of``.

    Edges use the graph's canonical (casefolded) identities throughout, so
    ``--of``, ``--graph`` and the JSON payload always agree.
    """
    edges: list[Edge] = [{"from": dependent, "to": dependency} for dependent, dependency in project.graph().edges]
    if args.of is None:
        return edges
    return _tree(edges, args.of.casefold(), reverse=args.reverse, depth=args.depth)


def _tree(edges: Sequence[Edge], start: str, *, reverse: bool, depth: int | None) -> list[Edge]:
    """The edges walked outwards from ``start`` (dependencies, or dependents)."""
    adjacency: dict[str, list[str]] = {}
    for edge in edges:
        source, target = (edge["to"], edge["from"]) if reverse else (edge["from"], edge["to"])
        adjacency.setdefault(source, []).append(target)
    limit = depth if depth is not None else len(edges) + 1
    visited = {start}
    frontier = [start]
    walked: list[Edge] = []
    for _step in range(limit):
        following: list[str] = []
        for name in frontier:
            for neighbour in adjacency.get(name, ()):
                walked.append({"from": neighbour, "to": name} if reverse else {"from": name, "to": neighbour})
                if neighbour not in visited:
                    visited.add(neighbour)
                    following.append(neighbour)
        if not following:
            break
        frontier = following
    return walked


def _program_row(program: SattLineProgram) -> dict[str, object]:
    return {
        "name": program.name,
        "code": program.format.code_ext,
        "graphics": program.format.graphics_ext,
        "deps": program.format.deps_ext,
        "distribution": program.format.distribution_ext,
        "sidecar": program.sidecar.value,
        "dependencies": list(program.dependencies),
        "source": str(program.source_path) if program.source_path is not None else None,
        "library": program.library,
        "resolved_base": str(program.resolved_base) if program.resolved_base is not None else None,
        "has_executing_system": program.has_executing_system,
        "executing_systems": [_executing_system_row(target) for target in _executing_targets(program)],
    }


def _executing_targets(program: SattLineProgram) -> Sequence[DistributionTarget]:
    if program.distribution is None:
        return ()
    return program.distribution.executing_systems


def _executing_system_row(target: DistributionTarget) -> dict[str, object]:
    return {
        "kind": target.kind,
        "name": target.name,
        "download": target.download,
    }


def _executing_summary(program: SattLineProgram) -> str:
    """A short text form of the executing-system answer: yes, no, or unknown."""
    answer = program.has_executing_system
    if answer is None:
        return "-"
    if not answer:
        return "no"
    return "yes (" + ", ".join(target.name for target in _executing_targets(program)) + ")"


def _diagnostic_row(diagnostic: LoadDiagnostic) -> dict[str, object]:
    return {
        "kind": diagnostic.kind.value,
        "program": diagnostic.program,
        "detail": diagnostic.detail,
        "path": str(diagnostic.path) if diagnostic.path is not None else None,
    }


def _emit_programs(
    programs: Mapping[str, SattLineProgram],
    edges: Sequence[Edge],
    diagnostics: Sequence[LoadDiagnostic],
    validation: Sequence[Mapping[str, object]],
    *,
    args: argparse.Namespace,
) -> None:
    rows = [_program_row(program) for program in programs.values()]
    diagnostics_rows = [_diagnostic_row(diagnostic) for diagnostic in diagnostics]
    if args.json or args.jsonl:
        payload = {
            "schema": f"{SCHEMA_PREFIX}.project",
            "mode": args.mode,
            "programs": rows,
            "edges": list(edges),
            "diagnostics": diagnostics_rows,
            "validation": list(validation),
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"programs: {len(rows)}")
    for program in programs.values():
        dependencies = ", ".join(sanitize_text(dep) for dep in program.dependencies) if program.dependencies else "-"
        library = sanitize_text(program.library or "-")
        executing = sanitize_text(_executing_summary(program))
        print(
            f"  {sanitize_text(program.name)}  library={library} code={program.format.code_ext or '-'} "
            f"graphics={program.format.graphics_ext or '-'} deps={program.format.deps_ext or '-'} "
            f"distribution={program.format.distribution_ext or '-'} exec={executing} "
            f"sidecar={program.sidecar.value} depends on: {dependencies}"
        )
    print(f"edges: {len(edges)}")
    if args.of is not None:
        for edge in edges:
            print(f"  {sanitize_text(edge['from'])} -> {sanitize_text(edge['to'])}")
    if diagnostics_rows:
        print("diagnostics:")
        for row in diagnostics_rows:
            print(
                f"  {sanitize_text(str(row['kind']))} {sanitize_text(str(row['program']))}: "
                f"{sanitize_text(str(row['detail']))}"
            )
    _print_validation(validation)


def _emit_graph(
    edges: Sequence[Edge],
    validation: Sequence[Mapping[str, object]],
    *,
    args: argparse.Namespace,
) -> None:
    if args.json or args.jsonl:
        payload = {
            "schema": f"{SCHEMA_PREFIX}.project",
            "mode": args.mode,
            "edges": list(edges),
            "validation": list(validation),
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    for edge in edges:
        print(f"{sanitize_text(edge['from'])} -> {sanitize_text(edge['to'])}")
    _print_validation(validation)


def _requested_inspection(args: argparse.Namespace) -> str | None:
    """Resolve ``--inspect`` and the convenience flags to one canonical kind."""
    flags = [kind for dest, kind in _INSPECT_FLAG_KINDS if bool(vars(args).get(dest, False))]
    if args.inspect is not None:
        if flags:
            raise CliError("--inspect cannot be combined with inspection flags")
        return _INSPECT_ALIASES.get(args.inspect, args.inspect)
    if len(flags) > 1:
        raise CliError("choose only one inspection flag")
    return flags[0] if flags else None


def _resolve_rule_filter(args: argparse.Namespace) -> frozenset[str] | None:
    """Validate ``--rule`` against the active registry and return canonical ids."""
    names = resolve_rule_filters(args.rule or (), synthetic=frozenset())
    if not names:
        return None
    wanted = set(names)
    return frozenset(rule.id for rule in RULES if rule.name in wanted)


def _parse_filter_targets(values: Sequence[str] | None) -> tuple[str, ...]:
    """Parse repeatable ``--target`` names; commas inside one value are accepted."""
    if not values:
        return ()
    names: list[str] = []
    for value in values:
        for part in value.split(","):
            name = part.strip()
            if name:
                names.append(name)
    if not names:
        raise CliError("--target requires at least one program name")
    return tuple(names)


def _resolve_program(programs: Mapping[str, SattLineProgram], name: str) -> SattLineProgram | None:
    """Find a loaded program by its language identity fold."""
    wanted = fold_identifier(name)
    for program in programs.values():
        if fold_identifier(program.name) == wanted:
            return program
    return None


def _resolve_query_scope(
    programs: Mapping[str, SattLineProgram],
    of_name: str | None,
    target_names: Sequence[str],
) -> tuple[list[Finding], SattLineProgram | None, list[SattLineProgram]]:
    """Validate ``--of`` and ``--target`` names, reporting missing units once each."""
    findings: list[Finding] = []
    of_program: SattLineProgram | None = None
    if of_name is not None:
        of_program = _resolve_program(programs, of_name)
        if of_program is None:
            findings.append(
                Finding(
                    severity="error",
                    message=f"program {of_name!r} is not in the loaded graph",
                    rule=PROJECT_QUERY_RULE,
                )
            )
    target_programs: list[SattLineProgram] = []
    for target in target_names:
        program = _resolve_program(programs, target)
        if program is None:
            findings.append(
                Finding(
                    severity="error",
                    message=f"program {target!r} is not in the loaded graph",
                    rule=PROJECT_QUERY_RULE,
                )
            )
        else:
            target_programs.append(program)
    return findings, of_program, target_programs


def _allowed_program_names(
    programs: Mapping[str, SattLineProgram],
    of_program: SattLineProgram | None,
    target_programs: Sequence[SattLineProgram],
) -> frozenset[str] | None:
    """Folded program names allowed by ``--of`` and ``--target``, or None for all."""
    if of_program is None and not target_programs:
        return None
    allowed = {fold_identifier(program.name) for program in programs.values()}
    if of_program is not None:
        allowed &= {fold_identifier(of_program.name)}
    if target_programs:
        allowed &= {fold_identifier(program.name) for program in target_programs}
    return frozenset(allowed)


def _filter_validation_rows(
    rows: Sequence[Mapping[str, object]],
    *,
    allowed: frozenset[str] | None,
    rule_ids: frozenset[str] | None,
) -> list[dict[str, object]]:
    """Apply the output-only validation target and rule filters."""
    filtered: list[dict[str, object]] = []
    for row in rows:
        program = row.get("program")
        code = row.get("code")
        if allowed is not None and (not isinstance(program, str) or fold_identifier(program) not in allowed):
            continue
        if rule_ids is not None and (not isinstance(code, str) or code not in rule_ids):
            continue
        filtered.append(dict(row))
    return filtered


def _inspect_index(project: SattLineProject) -> ProjectIndex:
    """The loaded project's resolved inspection index."""
    return project.index


def _wanted_name(value: str | None) -> str | None:
    return None if value is None else fold_identifier(value)


def _required_module_selector(value: str) -> ModuleSelector:
    """Parse a non-optional slash or dot separated module selector."""
    try:
        return parse_module_selector(value)
    except ValueError as exc:
        raise CliError("--module requires a module path") from exc


def _module_selector(value: str | None) -> ModuleSelector | None:
    """Parse an optional module path or module-type selector."""
    if value is None:
        return None
    return _required_module_selector(value)


def _module_path_prefix(path: Sequence[str], wanted: ModuleSelector) -> bool:
    """Whether *path* matches the canonical module selector."""
    return wanted.matches_path(path)


def _display_path_prefix(display_path: str, wanted: ModuleSelector) -> bool:
    """Whether a dotted display path matches the canonical module selector."""
    parts = split_module_path_segments(display_path)
    return bool(parts) and wanted.matches_path(parts)


def _span_location(span: SourceSpan | None) -> tuple[int | None, int | None]:
    if span is None:
        return None, None
    return span.line, span.column


def _enum_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _enum_value(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    return value


def _definition_row(definition: ResolvedDefinition) -> dict[str, object]:
    span = definition.span
    return {
        "key": definition.key,
        "owner": definition.owner,
        "program": definition.program,
        "namespace": _enum_text(definition.namespace),
        "name": definition.name,
        "kind": _enum_text(definition.kind),
        "datatype": definition.datatype,
        "module_path": list(definition.module_path),
        "display_path": definition.display_path,
        "field_path": list(definition.field_path),
        "file": definition.file,
        "library": definition.library,
        "source": definition.source,
        "line": span.line if span is not None else None,
        "column": span.column if span is not None else None,
        "initializer": to_jsonable(definition.initializer),
        "modifiers": list(definition.modifiers),
    }


def _reference_row(reference: ResolvedReference) -> dict[str, object]:
    return {
        "owner": reference.owner,
        "program": reference.program,
        "source": reference.source,
        "file": reference.file,
        "library": reference.library,
        "kind": _enum_text(reference.kind),
        "text": reference.text,
        "name": reference.text,
        "state": reference.state,
        "access_role": _enum_text(reference.access_role),
        "line": reference.line,
        "column": reference.column,
        "length": reference.length,
        "module_path": list(reference.module_path),
        "module_context": ".".join(reference.module_path),
        "target_key": reference.target_key,
        "unresolved_reason": _enum_text(reference.unresolved_reason),
        "origin": _enum_text(reference.origin),
    }


def _tree_node_row(node: ModuleNode) -> dict[str, object]:
    return {
        "owner": node.owner,
        "kind": _enum_text(node.kind),
        "name": node.name,
        "path": list(node.path),
        "display_path": node.display_path,
        "parent_path": list(node.path[:-1]) if len(node.path) > 1 else None,
        "origin": node.origin,
        "definition_key": node.definition_key,
        "target_key": node.target_key,
    }


def _storage_identity_row(storage: StorageIdentity | None) -> dict[str, object] | None:
    if storage is None:
        return None
    return {
        "owner": storage.owner,
        "module_path": list(storage.module_path),
        "folded_segments": list(storage.folded_segments),
        "field_offset": {"folded_segments": list(storage.field_offset.folded_segments)},
    }


def _binding_row(binding: ResolvedParameterBinding) -> dict[str, object]:
    instance_path = list(binding.instance_path)
    return {
        "program": binding.instance_path[0] if binding.instance_path else None,
        "instance_path": instance_path,
        "display_path": ".".join(binding.instance_path),
        "formal_name": binding.formal_name,
        "formal_datatype": binding.formal_datatype,
        "position": binding.position,
        "source_kind": _enum_text(binding.source_kind),
        "source_text": binding.source_text,
        "source_storage": _storage_identity_row(binding.source_storage),
        "source_datatype": binding.source_datatype,
        "literal_value": to_jsonable(binding.literal_value),
        "status": _enum_text(binding.status),
        "reason": _enum_text(binding.reason),
        "unresolved_reason": _enum_text(binding.unresolved_reason),
        "alias_depth": binding.alias_depth,
    }


def _instance_row(instance: ExpandedModuleInstance) -> dict[str, object]:
    line, column = _span_location(instance.span)
    return {
        "unit": instance.unit,
        "program": instance.program,
        "library": instance.library,
        "file": instance.file,
        "source": instance.source,
        "path": list(instance.path),
        "display_path": ".".join(instance.path),
        "kind": _enum_text(instance.kind),
        "name": instance.name,
        "parent_path": list(instance.parent_path) if instance.parent_path is not None else None,
        "moduletype_name": instance.moduletype_name,
        "moduletype_key": instance.moduletype_key,
        "moduletype_owner": instance.moduletype_owner,
        "status": _enum_text(instance.status),
        "unresolved_reason": _enum_text(instance.unresolved_reason),
        "parameter_bindings": [_binding_row(binding) for binding in instance.parameter_bindings],
        "span": to_jsonable(instance.span),
        "line": line,
        "column": column,
    }


def _access_row(access: ResolvedAccess) -> dict[str, object]:
    return {
        "owner": access.owner,
        "program": access.program,
        "source": access.source,
        "file": access.file,
        "library": access.library,
        "module_path": list(access.module_path),
        "module_context": ".".join(access.module_path),
        "kind": _enum_text(access.kind),
        "text": access.text,
        "state": access.state,
        "role": _enum_text(access.role),
        "mode": _enum_text(access.mode),
        "line": access.line,
        "column": access.column,
        "length": access.length,
        "target_key": access.target_key,
        "unresolved_reason": _enum_text(access.unresolved_reason),
        "origin": _enum_text(access.origin),
    }


def _instantiation_node_row(node: ModuleInstantiationNode) -> dict[str, object]:
    line, column = _span_location(node.span)
    return {
        "key": node.key,
        "kind": _enum_text(node.kind),
        "name": node.name,
        "owner": node.owner,
        "program": node.program,
        "definition_key": node.definition_key,
        "module_path": list(node.module_path),
        "display_path": node.display_path,
        "span": to_jsonable(node.span),
        "line": line,
        "column": column,
        "status": _enum_text(node.status),
        "unresolved_reason": _enum_text(node.unresolved_reason),
        "moduletype_name": node.moduletype_name,
        "moduletype_owner": node.moduletype_owner,
        "parameter_bindings": [_binding_row(binding) for binding in node.parameter_bindings],
        "library": node.library,
        "file": node.file,
        "source": node.source,
    }


def _instantiation_edge_row(edge: ModuleInstantiationEdge) -> dict[str, object]:
    line, column = _span_location(edge.span)
    return {
        "source_key": edge.source_key,
        "target_key": edge.target_key,
        "owner": edge.owner,
        "program": edge.program,
        "instance_name": edge.instance_name,
        "moduletype_name": edge.moduletype_name,
        "module_name": edge.module_name,
        "module_path": list(edge.module_path),
        "display_path": edge.display_path,
        "resolved": edge.resolved,
        "status": _enum_text(edge.status),
        "unresolved_reason": _enum_text(edge.unresolved_reason),
        "cycle": edge.cycle,
        "span": to_jsonable(edge.span),
        "line": line,
        "column": column,
    }


def _unresolved_row(item: ModuleInstantiationUnresolved) -> dict[str, object]:
    return item.to_json()


@dataclass(slots=True)
class _SelectorState:
    """Whether a row passed the name filter but missed the module selector."""

    other_candidates: bool = False


def _mark_selector_miss(state: _SelectorState | None) -> None:
    if state is not None:
        state.other_candidates = True


def _collect_inspection(
    index: ProjectIndex,
    kind: str,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    if kind == "definitions":
        return _definition_rows(index, units, scoped=scoped, args=args, selector_state=selector_state)
    if kind == "references":
        return _reference_rows(index, units, scoped=scoped, args=args, selector_state=selector_state)
    if kind == "module-tree":
        return _module_tree_rows(index, units, args=args, selector_state=selector_state)
    if kind == "instances":
        return _instance_rows(index, units, args=args, selector_state=selector_state)
    if kind == "mappings":
        return _mapping_rows(index, units, scoped=scoped, args=args, selector_state=selector_state)
    if kind == "accesses":
        return _access_rows(index, units, scoped=scoped, args=args, selector_state=selector_state)
    return []


def _definition_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    definitions: list[ResolvedDefinition] = []
    if scoped:
        for unit in units:
            definitions.extend(index.definitions_for(unit.name))
    else:
        definitions.extend(index.definitions_for())
    rows: list[dict[str, object]] = []
    for definition in definitions:
        if wanted_name is not None and fold_identifier(definition.name) != wanted_name:
            continue
        if wanted_module is not None and not (
            _module_path_prefix(definition.module_path, wanted_module)
            or _display_path_prefix(definition.display_path, wanted_module)
        ):
            _mark_selector_miss(selector_state)
            continue
        rows.append(_definition_row(definition))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def _reference_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    references: list[ResolvedReference] = []
    if scoped:
        for unit in units:
            references.extend(index.references_for(unit.name))
    else:
        references.extend(index.references_for())
    rows: list[dict[str, object]] = []
    for reference in references:
        if wanted_name is not None and fold_identifier(reference.text) != wanted_name:
            continue
        if wanted_module is not None and not _module_path_prefix(reference.module_path, wanted_module):
            _mark_selector_miss(selector_state)
            continue
        rows.append(_reference_row(reference))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def _module_tree_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    rows: list[dict[str, object]] = []
    for unit in units:
        tree = index.module_tree(unit.name)
        for node in tree.nodes:
            if wanted_name is not None and fold_identifier(node.name) != wanted_name:
                continue
            if wanted_module is not None and not _module_path_prefix(node.path, wanted_module):
                _mark_selector_miss(selector_state)
                continue
            rows.append(_tree_node_row(node))
            if limit is not None and len(rows) >= limit:
                return rows
    return rows


def _instance_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    rows: list[dict[str, object]] = []
    for unit in units:
        inventory = index.storage_inventory_for(unit.name)
        instances = inventory.instances
        moduletype_names = instance_moduletype_names(
            (instance.path, instance.moduletype_name) for instance in instances
        )
        for instance in instances:
            if wanted_name is not None and fold_identifier(instance.name) != wanted_name:
                continue
            if wanted_module is not None and not module_selector_matches_paths(
                wanted_module,
                instance_selector_paths(
                    instance.path,
                    moduletype_names.get(instance.path, ()),
                    program=instance.program,
                    moduletype_owner=instance.moduletype_owner,
                ),
            ):
                _mark_selector_miss(selector_state)
                continue
            rows.append(_instance_row(instance))
            if limit is not None and len(rows) >= limit:
                return rows
    return rows


def _mapping_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    bindings: list[ResolvedParameterBinding] = []
    if scoped:
        for unit in units:
            bindings.extend(index.parameter_bindings(unit.name))
    else:
        bindings.extend(index.parameter_bindings())
    instance_moduletypes: dict[tuple[str, ...], tuple[str, ...]] = {}
    if wanted_module is not None:
        pairs: list[tuple[tuple[str, ...], str | None]] = []
        if scoped:
            for unit in units:
                pairs.extend(
                    (instance.path, instance.moduletype_name) for instance in index.expanded_module_instances(unit.name)
                )
        else:
            pairs.extend((instance.path, instance.moduletype_name) for instance in index.expanded_module_instances())
        instance_moduletypes = instance_moduletype_names(pairs)
    rows: list[dict[str, object]] = []
    for binding in bindings:
        if wanted_name is not None and fold_identifier(binding.formal_name) != wanted_name:
            continue
        if wanted_module is not None:
            program = binding.instance_path[0] if binding.instance_path else None
            paths = instance_selector_paths(
                binding.instance_path,
                instance_moduletypes.get(binding.instance_path, ()),
                program=program,
                moduletype_owner=None,
            )
            if not module_selector_matches_paths(wanted_module, paths):
                _mark_selector_miss(selector_state)
                continue
        rows.append(_binding_row(binding))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def _access_rows(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> list[dict[str, object]]:
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    limit: int | None = args.limit
    accesses: list[ResolvedAccess] = []
    if scoped:
        for unit in units:
            accesses.extend(index.accesses_for(unit.name))
    else:
        accesses.extend(index.accesses_for())
    rows: list[dict[str, object]] = []
    for access in accesses:
        if wanted_name is not None and fold_identifier(access.text) != wanted_name:
            continue
        if wanted_module is not None and not _module_path_prefix(access.module_path, wanted_module):
            _mark_selector_miss(selector_state)
            continue
        rows.append(_access_row(access))
        if limit is not None and len(rows) >= limit:
            break
    return rows


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _row_module_paths(row: Mapping[str, object]) -> tuple[tuple[str, ...], ...]:
    paths: list[tuple[str, ...]] = []
    for key in ("module_path", "instance_path", "path", "qualified_path", "parent_path"):
        value = row.get(key)
        if _is_object_list(value):
            parts = tuple(part for part in value if isinstance(part, str) and part)
            if parts:
                paths.append(parts)
    display = row.get("display_path")
    if isinstance(display, str) and display:
        parts = split_module_path_segments(display)
        if parts:
            paths.append(parts)
    for key in ("moduletype_name", "name", "instance_name", "module_name"):
        value = row.get(key)
        if isinstance(value, str) and value:
            paths.append((value,))
    return tuple(paths)


def _row_module_matches(row: Mapping[str, object], wanted: ModuleSelector) -> bool:
    return module_selector_matches_paths(wanted, _row_module_paths(row))


def _row_name_matches(row: Mapping[str, object], keys: Sequence[str], wanted: str) -> bool:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and fold_identifier(value) == wanted:
            return True
    return False


def _collect_instantiation(
    index: ProjectIndex,
    units: Sequence[SattLineProgram],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector_state: _SelectorState | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[object]]:
    graphs: list[ModuleInstantiationGraph] = []
    if not scoped:
        graphs.append(index.instantiation_graph())
    elif len(units) == 1:
        graphs.append(index.instantiation_graph(units[0].name))
    else:
        for unit in units:
            graphs.append(index.instantiation_graph(unit.name))
    wanted_name = _wanted_name(args.name)
    wanted_module = _module_selector(args.module)
    nodes: list[dict[str, object]] = []
    edges: list[dict[str, object]] = []
    unresolved: list[object] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[object, object, object]] = set()
    for graph in graphs:
        for node in graph.nodes:
            row = _instantiation_node_row(node)
            if wanted_name is not None and not _row_name_matches(row, ("name",), wanted_name):
                continue
            if wanted_module is not None and not _row_module_matches(row, wanted_module):
                _mark_selector_miss(selector_state)
                continue
            key = str(row.get("key"))
            if key in seen_nodes:
                continue
            seen_nodes.add(key)
            nodes.append(row)
        for edge in graph.edges:
            row = _instantiation_edge_row(edge)
            if wanted_name is not None and not _row_name_matches(
                row, ("instance_name", "moduletype_name"), wanted_name
            ):
                continue
            if wanted_module is not None and not _row_module_matches(row, wanted_module):
                _mark_selector_miss(selector_state)
                continue
            edge_key = (row.get("source_key"), row.get("target_key"), row.get("display_path"))
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            edges.append(row)
        for item in graph.unresolved:
            row = _unresolved_row(item)
            if wanted_name is not None and not _row_name_matches(row, ("name", "moduletype_name"), wanted_name):
                continue
            if wanted_module is not None and not _row_module_matches(row, wanted_module):
                _mark_selector_miss(selector_state)
                continue
            unresolved.append(row)
    if args.limit is not None:
        limit = args.limit
        nodes = nodes[:limit]
        edges = edges[:limit]
        unresolved = unresolved[:limit]
    return nodes, edges, unresolved


def _report_unmatched_selector(
    kind: str,
    *,
    args: argparse.Namespace,
    selector: ModuleSelector | None,
    selector_class: str | None,
    state: _SelectorState | None,
    has_rows: bool,
) -> bool:
    if selector is None or has_rows or state is None or not state.other_candidates:
        return False
    if selector_class == "relaxed":
        message = f"module selector {selector.display!r} is not in the loaded project"
    elif selector_class == "exact":
        message = (
            f"module selector {selector.display!r} names a known module or module type, "
            f"but no {kind} row has a matching module or instance path"
        )
    else:
        return False
    _report_findings(
        [
            Finding(
                severity="error",
                message=message,
                rule=PROJECT_QUERY_RULE,
            )
        ],
        args=args,
        extra={"rows": [], "validation": []},
    )
    return True


def _run_inspection(
    project: SattLineProject,
    kind: str,
    units: Sequence[SattLineProgram],
    validation: Sequence[Mapping[str, object]],
    *,
    scoped: bool,
    args: argparse.Namespace,
    selector: ModuleSelector | None = None,
    selector_class: str | None = None,
) -> int:
    index = _inspect_index(project)
    selector_state = _SelectorState() if selector is not None else None
    if kind == "instantiation":
        nodes, edges, unresolved = _collect_instantiation(
            index,
            units,
            scoped=scoped,
            args=args,
            selector_state=selector_state,
        )
        if _report_unmatched_selector(
            kind,
            args=args,
            selector=selector,
            selector_class=selector_class,
            state=selector_state,
            has_rows=bool(nodes or edges or unresolved),
        ):
            return int(ExitCode.FINDINGS)
        _emit_instantiation(
            nodes,
            edges,
            unresolved,
            validation,
            args=args,
        )
    else:
        rows = _collect_inspection(
            index,
            kind,
            units,
            scoped=scoped,
            args=args,
            selector_state=selector_state,
        )
        if _report_unmatched_selector(
            kind,
            args=args,
            selector=selector,
            selector_class=selector_class,
            state=selector_state,
            has_rows=bool(rows),
        ):
            return int(ExitCode.FINDINGS)
        _emit_inspection(kind, rows, validation, args=args)
    failing = _validation_fails(validation, args.fail_on)
    return int(ExitCode.FINDINGS if failing else ExitCode.OK)


def _emit_inspection(
    kind: str,
    rows: Sequence[Mapping[str, object]],
    validation: Sequence[Mapping[str, object]],
    *,
    args: argparse.Namespace,
) -> None:
    if args.json or args.jsonl:
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.project",
            "mode": args.mode,
            "inspect": kind,
            "rows": [dict(row) for row in rows],
            "validation": [dict(row) for row in validation],
        }
        payload[_INSPECT_NAMED_KEYS[kind]] = [dict(row) for row in rows]
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"{sanitize_text(kind)}: {len(rows)}")
    for row in rows:
        _print_inspection_row(kind, row)
    _print_validation(validation)


def _emit_instantiation(
    nodes: Sequence[Mapping[str, object]],
    edges: Sequence[Mapping[str, object]],
    unresolved: Sequence[object],
    validation: Sequence[Mapping[str, object]],
    *,
    args: argparse.Namespace,
) -> None:
    if args.json or args.jsonl:
        graph: dict[str, object] = {
            "nodes": [dict(row) for row in nodes],
            "edges": [dict(row) for row in edges],
            "unresolved": list(unresolved),
        }
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.project",
            "mode": args.mode,
            "inspect": "instantiation",
            "rows": [dict(row) for row in nodes],
            "nodes": [dict(row) for row in nodes],
            "edges": [dict(row) for row in edges],
            "unresolved": list(unresolved),
            "graph": graph,
            "instantiation": graph,
            "validation": [dict(row) for row in validation],
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"nodes: {len(nodes)}")
    for row in nodes:
        node_reason = row.get("unresolved_reason")
        reason_suffix = f" unresolved={_safe(node_reason)}" if node_reason is not None else ""
        print(
            f"  {_safe(row.get('kind'))} {_safe(row.get('display_path'))} "
            f"name={_safe(row.get('name'))} owner={_safe(row.get('owner'))} "
            f"program={_safe(row.get('program'))} status={_safe(row.get('status'))}{reason_suffix}"
        )
    print(f"edges: {len(edges)}")
    for row in edges:
        print(
            f"  {_safe(row.get('source_key'))} -> {_safe(row.get('target_key'))} "
            f"instance={_safe(row.get('instance_name'))} "
            f"moduletype={_safe(row.get('moduletype_name'))} "
            f"status={_safe(row.get('status'))} path={_safe(row.get('display_path'))}"
        )
    print(f"unresolved: {len(unresolved)}")
    for item in unresolved:
        print(f"  {sanitize_text(dumps(item, compact=True))}")
    _print_validation(validation)


def _safe(value: object) -> str:
    if value is None:
        return "-"
    return sanitize_text(str(_enum_value(value)))


def _location_text(row: Mapping[str, object]) -> str:
    source = row.get("source")
    source_text = sanitize_text(str(source)) if isinstance(source, str) else "-"
    line = row.get("line")
    if isinstance(line, int):
        column = row.get("column")
        if isinstance(column, int):
            return f"{source_text}:{line}:{column}"
        return f"{source_text}:{line}"
    return source_text


def _print_inspection_row(kind: str, row: Mapping[str, object]) -> None:
    if kind == "definitions":
        modifiers = row.get("modifiers")
        modifier_text = sanitize_text(dumps(modifiers, compact=True)) if modifiers is not None else "-"
        print(
            f"  {_safe(row.get('kind'))} {_safe(row.get('display_path'))} "
            f"name={_safe(row.get('name'))} datatype={_safe(row.get('datatype'))} "
            f"source={_location_text(row)} modifiers={modifier_text}"
        )
        return
    if kind == "references":
        target = row.get("target_key")
        resolved_text = sanitize_text(str(target)) if isinstance(target, str) else _safe(row.get("unresolved_reason"))
        print(
            f"  {_safe(row.get('kind'))} {_safe(row.get('text'))} "
            f"[{_safe(row.get('module_context'))}] -> {resolved_text} "
            f"role={_safe(row.get('access_role'))} at {_location_text(row)}"
        )
        return
    if kind == "module-tree":
        print(
            f"  {_safe(row.get('kind'))} {_safe(row.get('display_path'))} "
            f"name={_safe(row.get('name'))} owner={_safe(row.get('owner'))} "
            f"origin={_safe(row.get('origin'))}"
        )
        return
    if kind == "instances":
        print(
            f"  {_safe(row.get('kind'))} {_safe(row.get('display_path'))} "
            f"name={_safe(row.get('name'))} moduletype={_safe(row.get('moduletype_name'))} "
            f"status={_safe(row.get('status'))} reason={_safe(row.get('unresolved_reason'))} "
            f"source={_location_text(row)}"
        )
        return
    if kind == "mappings":
        unresolved = row.get("unresolved_reason")
        reason_suffix = f" unresolved={_safe(unresolved)}" if unresolved is not None else ""
        print(
            f"  {_safe(row.get('display_path'))} {_safe(row.get('formal_name'))} <= "
            f"{_safe(row.get('source_text'))} status={_safe(row.get('status'))} "
            f"reason={_safe(row.get('reason'))}{reason_suffix}"
        )
        return
    if kind == "accesses":
        target = row.get("target_key")
        resolved_text = sanitize_text(str(target)) if isinstance(target, str) else _safe(row.get("unresolved_reason"))
        print(
            f"  {_safe(row.get('role'))}/{_safe(row.get('mode'))} {_safe(row.get('text'))} "
            f"[{_safe(row.get('module_context'))}] -> {resolved_text} at {_location_text(row)}"
        )
        return
    print(f"  {_safe(row.get('name'))}")


def _print_validation(validation: Sequence[Mapping[str, object]]) -> None:
    if not validation:
        return
    print("validation:")
    for row in validation:
        location = ""
        if row["line"] is not None:
            location = f" {row['line']}:{row['column']}"
        print(
            f"  {sanitize_text(str(row['code']))} {sanitize_text(str(row['program']))}{location}: "
            f"{sanitize_text(str(row['message']))}"
        )
