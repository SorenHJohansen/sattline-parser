"""``sattline check`` — decode, parse and validate; the workhorse command."""

from __future__ import annotations

import argparse
import sys

from sattline_parser.__version__ import __version__

from .._errors import CliError
from .._exit import ExitCode
from .._findings import CHECK_RULE_IDS, DECODE_RULE, Finding
from .._io import SourceDecodeError, display_path, read_source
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
    add_fail_on(parser)
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    require_plain_output(args)
    absolute = args.path_style == "absolute"
    # Reject an unknown or inactive --rule before reading any source.
    resolve_rule_filters(args.rule or (), synthetic=CHECK_RULE_IDS)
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
