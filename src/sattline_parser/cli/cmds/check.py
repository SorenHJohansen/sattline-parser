"""``sattline check`` — decode, parse and validate; the workhorse command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sattline_parser.__version__ import __version__
from sattline_parser.project import LoadMode, LoadValidation, ProjectLoadError, SattLineProject

from .._errors import CliError
from .._exit import ExitCode
from .._findings import CHECK_RULE_IDS, DECODE_RULE, Finding, finding_from_diagnostic
from .._io import Source, SourceDecodeError, display_path, read_source
from .._text import sanitize_text
from .._validate import analyse
from ._common import (
    SubparserRegistry,
    add_fail_on,
    add_finding_filters,
    add_output_flags,
    add_sarif_flag,
    add_source_flags,
    emit_findings,
    emit_sarif,
    fails_on,
    project_load_failure_finding,
    reject_companion,
    require_plain_output,
    resolve_rule_filters,
    selected_findings,
)

__all__ = ["register", "run"]


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser("check", help="decode, parse and validate sources")
    parser.add_argument("paths", nargs="+", metavar="PATH", help="source files, or '-' for stdin")
    add_source_flags(parser)
    add_output_flags(parser)
    add_sarif_flag(parser)
    add_finding_filters(parser)
    parser.add_argument(
        "--project-root",
        "--project-dir",
        dest="project_roots",
        action="append",
        metavar="DIR",
        help=(
            "validate the file in a project rooted at DIR, in lookup order; repeat for several "
            "libraries (requires exactly one regular source file, never stdin)"
        ),
    )
    parser.add_argument(
        "--project-target",
        metavar="NAME",
        help="project unit name to validate (default: the input file stem)",
    )
    add_fail_on(parser)
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    require_plain_output(args)
    absolute = args.path_style == "absolute"
    # Reject an unknown or inactive --rule before reading any source.
    resolve_rule_filters(args.rule or (), synthetic=CHECK_RULE_IDS)
    if args.project_roots:
        return _run_project(args, absolute=absolute)
    findings: list[Finding] = []
    files: list[str] = []
    read_errors: list[str] = []
    for target in args.paths:
        reject_companion(target, stdin_name=args.stdin_name)
        try:
            source = read_source(target, name=args.stdin_name)
        except SourceDecodeError as exc:
            file = display_path(exc.name, absolute=absolute, stdin=exc.from_stdin)
            files.append(file)
            findings.append(Finding(severity="error", message=exc.detail, rule=DECODE_RULE, file=file))
            continue
        except CliError as exc:
            # One unreadable input in a batch must not discard the findings the
            # other inputs produced. Emit what was collected, then report the
            # input failure on stderr with the usage exit code.
            read_errors.append(str(exc))
            continue
        files.append(display_path(source.name, absolute=absolute, stdin=source.from_stdin))
        findings.extend(analyse(source.name, source.text, absolute=absolute, stdin=source.from_stdin).findings)
    reported = selected_findings(findings, args, synthetic=CHECK_RULE_IDS)
    if args.sarif:
        emit_sarif(reported, version=__version__)
    else:
        emit_findings(
            reported,
            args=args,
            schema="check",
            extra={"files": files},
        )
    if read_errors:
        for message in read_errors:
            print(f"sattline: {sanitize_text(message)}", file=sys.stderr)
        return int(ExitCode.USAGE)
    return int(
        ExitCode.FINDINGS if fails_on(sum(1 for finding in reported if finding.is_error), args.fail_on) else ExitCode.OK
    )


def _run_project(args: argparse.Namespace, *, absolute: bool) -> int:
    """Validate one file through a loaded project so dependencies are visible."""
    if len(args.paths) != 1:
        raise CliError("--project-root requires exactly one regular file path")
    target = args.paths[0]
    if target == "-":
        raise CliError("--project-root requires a regular file path, not stdin")
    reject_companion(target, stdin_name=args.stdin_name)
    path = Path(target)
    try:
        is_file = path.is_file()
    except OSError as exc:
        raise CliError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if not is_file:
        raise CliError(f"--project-root requires a regular file path: {target}")
    roots = _project_roots(args.project_roots)
    try:
        source = read_source(target, name=args.stdin_name)
    except SourceDecodeError as exc:
        file = display_path(exc.name, absolute=absolute, stdin=exc.from_stdin)
        finding = Finding(severity="error", message=exc.detail, rule=DECODE_RULE, file=file)
        return _emit_project_check([finding], files=[file], args=args)
    target_name = args.project_target if args.project_target is not None else path.stem
    mode = LoadMode.OFFICIAL if path.suffix.lower() == ".x" else LoadMode.DRAFT
    try:
        project = SattLineProject.load(
            roots,
            mode,
            (target_name,),
            cache_dir=None,
            validate=LoadValidation.INVOKED,
        )
    except ProjectLoadError as exc:
        finding = project_load_failure_finding(exc)
        return _emit_project_check([finding], files=[_displayed(source, absolute=absolute)], args=args)
    program = project.get(target_name)
    findings = [
        finding_from_diagnostic(
            diagnostic,
            file=source.name,
            source_text=source.text,
            absolute_paths=absolute,
        )
        for diagnostic in program.diagnostics
    ]
    files = [_displayed(source, absolute=absolute)]
    return _emit_project_check(findings, files=files, args=args)


def _displayed(source: Source, *, absolute: bool) -> str:
    return display_path(source.name, absolute=absolute, stdin=source.from_stdin)


def _project_roots(values: list[str]) -> list[Path]:
    roots = [Path(value) for value in values]
    for root in roots:
        try:
            present = root.exists()
            is_dir = root.is_dir()
        except OSError as exc:
            raise CliError(f"cannot read {root}: {exc.strerror or exc}") from exc
        if not present:
            raise CliError(f"cannot read {root}: no such file or directory")
        if not is_dir:
            raise CliError(f"cannot read {root}: not a directory")
    return roots


def _emit_project_check(findings: list[Finding], *, files: list[str], args: argparse.Namespace) -> int:
    reported = selected_findings(findings, args, synthetic=CHECK_RULE_IDS)
    if args.sarif:
        emit_sarif(reported, version=__version__)
    else:
        emit_findings(reported, args=args, schema="check", extra={"files": files})
    errors = sum(1 for finding in reported if finding.is_error)
    return int(ExitCode.FINDINGS if fails_on(errors, args.fail_on) else ExitCode.OK)
