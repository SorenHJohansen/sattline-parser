"""Flag groups and output helpers shared by the subcommands."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from sattline_parser.api import PARSE_FAILURES, describe_parse_error

from ...validation.rules import RuleStatus, UnknownRuleError, require_rule
from .._errors import CliError
from .._findings import PROJECT_LOAD_RULE, Finding, bounded_message
from .._json import SCHEMA_PREFIX, write_document
from .._metadata import SubparserRegistry
from .._sarif import sarif_json
from .._text import sanitize_text

if TYPE_CHECKING:
    from ...project.errors import ProjectLoadError

__all__ = [
    "FAIL_ON_CHOICES",
    "SubparserRegistry",
    "add_fail_on",
    "add_finding_filters",
    "add_output_flags",
    "add_sarif_flag",
    "add_source_flags",
    "bounded_positive_int",
    "emit_findings",
    "emit_payload",
    "emit_sarif",
    "fail_on_value",
    "fails_on",
    "finding_fields",
    "non_negative_int",
    "positive_int",
    "project_load_failure_finding",
    "reject_companion",
    "require_companion",
    "require_plain_output",
    "resolve_rule_filters",
    "selected_findings",
    "split_module_path",
]


def split_module_path(value: str) -> tuple[str, ...]:
    """Keep separators in quoted names, including synthetic TypeDef paths."""
    parts = re.findall(r"\s*((?:TypeDef:)?'[^'\r\n]+'(?:#\d+)?|[^./\\]+)", value, re.IGNORECASE)
    return tuple(part.strip() for part in parts if part.strip())


def _namespace_flag(args: argparse.Namespace, name: str) -> bool:
    """Read an optional boolean option from an argparse namespace.

    Command namespaces carry different flag sets; a missing option reads as
    false without probing attributes dynamically.
    """
    return bool(vars(args).get(name, False))


def _namespace_limit(args: argparse.Namespace, name: str) -> int | None:
    """Read an optional integer option from an argparse namespace."""
    value: object = vars(args).get(name)
    return value if isinstance(value, int) else None


def project_load_failure_finding(exc: ProjectLoadError) -> Finding:
    """Describe a project load failure as the CLI finding shape.

    The wrapper carries the artifact path and the failing source line; the
    cause is the parse failure, so its sentence, line, column, and hint describe
    what is wrong in the source.
    """
    message = bounded_message(f"cannot load project: {exc}")
    file = str(exc.path) if exc.path is not None else None
    cause = exc.__cause__
    if not isinstance(cause, PARSE_FAILURES):
        return Finding(severity="error", message=message, rule=PROJECT_LOAD_RULE, file=file)
    details = describe_parse_error(cause)
    return Finding(
        severity="error",
        message=bounded_message(f"{message}: {details.sentence}") if details.sentence else message,
        rule=PROJECT_LOAD_RULE,
        file=file,
        line=details.line,
        column=details.column,
        hint=bounded_message(details.hint) if details.hint is not None else None,
        source_line=exc.source_line,
    )


def _input_name(target: str, stdin_name: str | None) -> str:
    """The name that decides the artifact family for one input.

    A path names itself. Stdin is named by ``--stdin-name``, or stays ``-`` when
    the caller has not supplied one; ``read_source`` reports the missing name.
    """
    return stdin_name if target == "-" and stdin_name is not None else target


#: Companion extensions hold graphics records or distribution data, not SattLine source.
#:
#: Each family is checked by its own set, so adding a companion kind never
#: mislabels an existing one.


@runtime_checkable
class _ProjectFormats(Protocol):
    """The format extension tables needed by companion input checks."""

    ALL_DEPS_EXTENSIONS: frozenset[str]
    ALL_DISTRIBUTION_EXTENSIONS: frozenset[str]
    ALL_GRAPHICS_EXTENSIONS: frozenset[str]


def _project_formats() -> _ProjectFormats:
    module = import_module("sattline_parser.project.formats")
    if not isinstance(module, _ProjectFormats):
        raise RuntimeError("project format tables are unavailable")
    return module


def reject_companion(target: str, *, stdin_name: str | None = None) -> None:
    """Refuse a companion before it is mis-reported as broken source.

    The name that decides the artifact family is the path itself, or
    ``--stdin-name`` when the input is stdin, so piped companion content is
    refused exactly like a companion path.
    """
    name = _input_name(target, stdin_name)
    if name == "-":
        return
    suffix = Path(name).suffix.lower()
    if suffix in {".s", ".x"}:
        return
    formats = _project_formats()
    if suffix in formats.ALL_DISTRIBUTION_EXTENSIONS:
        raise CliError(f"{name} is a distribution companion ({suffix}); this command reads SattLine source units")
    if suffix in formats.ALL_GRAPHICS_EXTENSIONS:
        raise CliError(f"{name} is a graphics companion ({suffix}); this command reads SattLine source units")
    if suffix in formats.ALL_DEPS_EXTENSIONS:
        raise CliError(f"{name} is a dependency sidecar ({suffix}); this command reads SattLine source units")


def require_companion(target: str, *, stdin_name: str | None = None) -> None:
    """Refuse source input for a command that only reads graphics companions.

    The same naming rule applies as for :func:`reject_companion`, so
    ``graphics --stdin-name x.s -`` is refused exactly like a ``.s`` path.
    """
    name = _input_name(target, stdin_name)
    if name == "-":
        return
    if Path(name).suffix.lower() not in _project_formats().ALL_GRAPHICS_EXTENSIONS:
        raise CliError(f"{name} is not a graphics companion (.g/.y)")


def positive_int(value: str) -> int:
    """argparse type for a count that must be at least one."""
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or greater")
    return number


def bounded_positive_int(maximum: int) -> Callable[[str], int]:
    """An argparse type for a count in ``1..maximum``.

    A process or thread count is a resource request, so a value far past the
    machine's capacity is a usage error rather than a load that exhausts memory.
    """

    def parse(value: str) -> int:
        number = positive_int(value)
        if number > maximum:
            raise argparse.ArgumentTypeError(f"must be {maximum} or less")
        return number

    return parse


def non_negative_int(value: str) -> int:
    """argparse type for a count that may be zero but not negative.

    ``--max-findings 0`` is the useful "report none, keep the exit code" case,
    while a negative value used to switch the cap off silently.
    """
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or greater")
    return number


#: Canonical values for ``--fail-on``, shared by every command that reports
#: findings so one spelling does not mean different things per subcommand.
FAIL_ON_CHOICES: tuple[str, ...] = ("none", "error")


def fail_on_value(value: str) -> str:
    """argparse type that accepts only the canonical ``--fail-on`` values."""
    if value not in FAIL_ON_CHOICES:
        raise argparse.ArgumentTypeError(f"expected one of {', '.join(FAIL_ON_CHOICES)}, got {value!r}")
    return value


def add_fail_on(parser: argparse.ArgumentParser) -> None:
    """Register the shared ``--fail-on`` flag."""
    parser.add_argument(
        "--fail-on",
        type=fail_on_value,
        choices=FAIL_ON_CHOICES,
        default="error",
        metavar="WHEN",
        help="which findings make the exit code 1: none or error (default: error)",
    )


def fails_on(errors: int, fail_on: str) -> bool:
    """Whether a run with *errors* findings fails under *fail_on*."""
    if fail_on == "none":
        return False
    return errors > 0


def add_source_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--stdin-name",
        dest="stdin_name",
        metavar="PATH",
        help="display name for stdin input ('-')",
    )
    # ``dest`` is not ``paths``: ``check`` already uses that name for its
    # positional file list.
    parser.add_argument(
        "--paths",
        dest="path_style",
        choices=("given", "absolute"),
        default="given",
        help="how to render source paths in findings and document-level file keys (default: as given)",
    )


def add_output_flags(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--json", action="store_true", help="emit one JSON document")
    group.add_argument("--jsonl", action="store_true", help="emit one JSON object per line")


def add_sarif_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--sarif",
        action="store_true",
        help="emit a SARIF 2.1.0 log for code scanning instead of text or JSON",
    )


def require_plain_output(args: argparse.Namespace) -> None:
    """Refuse ``--sarif`` combined with the tool's own JSON output.

    SARIF is a complete document of its own, so mixing the two would leave one
    silently ignored. The combination is a usage error instead.
    """
    if _namespace_flag(args, "sarif") and (_namespace_flag(args, "json") or _namespace_flag(args, "jsonl")):
        raise CliError("--sarif cannot be combined with --json or --jsonl")


def emit_sarif(findings: Sequence[Finding], *, version: str) -> None:
    """Write a SARIF log for *findings* to stdout."""
    print(sarif_json(findings, version=version))


def add_finding_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rule",
        action="append",
        metavar="RULE",
        help="only report this rule (SL-V### id or enum name, repeatable; see 'sattline rules')",
    )
    parser.add_argument(
        "--max-findings",
        type=non_negative_int,
        metavar="N",
        help="stop after printing N findings (the exit code still reflects them all)",
    )


def resolve_rule_filters(values: Sequence[str], *, synthetic: frozenset[str]) -> tuple[str, ...]:
    """Resolve ``--rule`` values to canonical finding rule ids.

    Both the ``SL-V###`` id and the enum name are accepted, case-insensitively.
    *synthetic* is the set of non-registry finding ids the calling command can
    actually emit, such as ``PARSE_ERROR``. An unknown value, a rule that can
    never produce a finding, or another command's synthetic id is a usage error,
    so a typo cannot silently pass with an empty report.
    """
    names: list[str] = []
    for value in values:
        candidate = value.upper()
        if candidate in synthetic:
            names.append(candidate)
            continue
        try:
            rule = require_rule(value)
        except UnknownRuleError as exc:
            raise CliError(f"{exc} (run 'sattline rules' to list rule ids)") from exc
        if rule.status is not RuleStatus.ACTIVE:
            detail = rule.details or rule.summary
            raise CliError(f"rule {rule.id} ({rule.name}) is {rule.status.value}: {detail}")
        names.append(rule.name)
    return tuple(names)


def selected_findings(
    findings: Sequence[Finding], args: argparse.Namespace, *, synthetic: frozenset[str]
) -> list[Finding]:
    """Apply the ``--rule`` filter."""
    selected = list(findings)
    if args.rule:
        wanted = set(resolve_rule_filters(args.rule, synthetic=synthetic))
        selected = [finding for finding in selected if finding.rule in wanted]
    return selected


def emit_findings(
    findings: Sequence[Finding],
    *,
    args: argparse.Namespace,
    schema: str,
    extra: Mapping[str, object] | None = None,
    include_warnings: bool = False,
    compact: bool = False,
    jsonl_as_document: bool = False,
) -> None:
    """Write findings as text, one JSON document, or JSON lines."""
    limited = _limited(findings, args)
    if args.json or (args.jsonl and jsonl_as_document):
        payload: dict[str, object] = {
            "schema": f"{SCHEMA_PREFIX}.{schema}",
            **finding_fields(findings, args=args, include_warnings=include_warnings, limited=limited),
        }
        payload.update(extra or {})
        write_document(payload, compact=compact or (bool(args.jsonl) and jsonl_as_document))
        return
    if args.jsonl:
        for finding in limited:
            write_document(finding.to_json(), compact=True)
        write_document(
            {
                "schema": f"{SCHEMA_PREFIX}.{schema}",
                "summary": True,
                "counts": _counts(findings, include_warnings=include_warnings),
            },
            compact=True,
        )
        return
    for finding in limited:
        _print_finding_text(finding)


def emit_payload(
    payload: Mapping[str, object], *, args: argparse.Namespace, schema: str, compact: bool = False
) -> None:
    """Write a JSON document unless the caller asked for text (handled before this)."""
    document = {"schema": f"{SCHEMA_PREFIX}.{schema}", **payload}
    write_document(document, compact=compact or _namespace_flag(args, "jsonl"))


def finding_fields(
    findings: Sequence[Finding],
    *,
    args: argparse.Namespace,
    include_warnings: bool = False,
    limited: Sequence[Finding] | None = None,
) -> dict[str, object]:
    """The JSON fields that report *findings* inside a larger document.

    ``limited`` lets a caller that already applied ``--max-findings`` reuse the
    result, so the withheld-count note is written exactly once.
    """
    shown = _limited(findings, args) if limited is None else list(limited)
    return {
        "ok": not findings,
        "counts": _counts(findings, include_warnings=include_warnings),
        "findings": [finding.to_json() for finding in shown],
    }


def _limited(findings: Sequence[Finding], args: argparse.Namespace) -> list[Finding]:
    limit = _namespace_limit(args, "max_findings")
    if limit is None or limit >= len(findings):
        return list(findings)
    withheld = len(findings) - limit
    print(f"note: {withheld} more finding(s) not shown", file=sys.stderr)
    return list(findings[:limit])


def _counts(findings: Sequence[Finding], *, include_warnings: bool = False) -> dict[str, int]:
    """Count findings, adding the warning bucket when the caller can emit one."""
    counts = {"error": sum(1 for finding in findings if finding.severity == "error")}
    if include_warnings:
        counts["warning"] = sum(1 for finding in findings if finding.severity == "warning")
    return counts


def _print_finding_text(finding: Finding) -> None:
    location = sanitize_text(finding.location())
    print(f"{location}{sanitize_text(finding.message)}")
    if finding.hint is not None:
        print(f"    help: {sanitize_text(finding.hint)}")
    if finding.source_line is not None:
        source_line = sanitize_text(finding.source_line)
        print(f"    {source_line.strip()}")
        if finding.column is not None:
            leading = len(source_line) - len(source_line.lstrip())
            prefix = sanitize_text(finding.source_line[: max(0, finding.column - 1)])
            offset = max(0, len(prefix) - leading)
            print(f"    {' ' * offset}^")
