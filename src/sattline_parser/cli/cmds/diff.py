"""``sattline diff`` — what changed between two versions of a unit."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from sattline_parser._json_types import validate_json

from .._exit import ExitCode
from .._findings import DECODE_RULE, Finding
from .._io import SourceDecodeError, display_path, read_source
from .._json import SCHEMA_PREFIX, dumps
from .._text import sanitize_text
from .._validate import Analysis, analyse
from ._common import SubparserRegistry, add_output_flags, add_source_flags, reject_companion

__all__ = ["DiffResult", "FindingDelta", "register", "run"]


@dataclass(frozen=True, slots=True)
class FindingDelta:
    """One rule+message pair whose occurrence count changed."""

    rule: str
    message: str
    count: int

    def to_json(self) -> dict[str, object]:
        return {"rule": self.rule, "message": self.message, "count": self.count}


@dataclass(frozen=True, slots=True)
class DiffResult:
    """Findings and structural counts added/removed between two units."""

    old_file: str
    new_file: str
    old_parsed: bool
    new_parsed: bool
    added: tuple[FindingDelta, ...]
    removed: tuple[FindingDelta, ...]
    #: ``(count name, old value, new value)`` for every summary count that moved.
    #: Empty when either side did not parse: there is no comparable summary, and
    #: the parse failure is already reported as a finding.
    counts_changed: tuple[tuple[str, object, object], ...]

    @property
    def changed(self) -> bool:
        if not self.old_parsed or not self.new_parsed:
            return True
        return bool(self.added or self.removed or self.counts_changed)

    def to_json(self) -> dict[str, object]:
        return {
            "old": {"file": self.old_file, "parsed": self.old_parsed},
            "new": {"file": self.new_file, "parsed": self.new_parsed},
            "findings": {
                "added": [delta.to_json() for delta in self.added],
                "removed": [delta.to_json() for delta in self.removed],
            },
            "counts": {
                "changed": {name: {"old": old, "new": new} for name, old, new in self.counts_changed},
            },
        }


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "diff", help="compare the official and draft code files of one unit"
    )
    parser.add_argument("old", metavar="OLD", help="the previous source")
    parser.add_argument("new", metavar="NEW", help="the current source")
    add_source_flags(parser)
    add_output_flags(parser)
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    reject_companion(args.old, stdin_name=args.stdin_name)
    reject_companion(args.new, stdin_name=args.stdin_name)
    absolute = args.path_style == "absolute"
    old_analysis, old_name = _analyse_target(args.old, stdin_name=args.stdin_name, absolute=absolute)
    new_analysis, new_name = _analyse_target(args.new, stdin_name=args.stdin_name, absolute=absolute)
    result = compare(old_analysis, new_analysis, old_name=old_name, new_name=new_name)
    if args.json or args.jsonl:
        print(dumps({"schema": f"{SCHEMA_PREFIX}.diff", **result.to_json()}, compact=bool(args.jsonl)))
    else:
        _print_text(result)
    return int(ExitCode.FINDINGS if result.changed else ExitCode.OK)


def _analyse_target(target: str, *, stdin_name: str | None, absolute: bool) -> tuple[Analysis, str]:
    """Analyse one side; a decode failure is a finding with no summary."""
    try:
        source = read_source(target, name=stdin_name)
    except SourceDecodeError as exc:
        display = display_path(exc.name, absolute=absolute, stdin=exc.from_stdin)
        finding = Finding(severity="error", message=exc.detail, rule=DECODE_RULE, file=display)
        return Analysis(findings=(finding,), summary=None), display
    display = display_path(source.name, absolute=absolute, stdin=source.from_stdin)
    return analyse(source.name, source.text, absolute=absolute, stdin=source.from_stdin), display


def compare(old: Analysis, new: Analysis, *, old_name: str, new_name: str) -> DiffResult:
    """Compare two analyses: findings by rule+message, plus structural count deltas."""
    old_counts = Counter((finding.rule, finding.message) for finding in old.findings)
    new_counts = Counter((finding.rule, finding.message) for finding in new.findings)
    added = tuple(
        FindingDelta(rule=rule, message=message, count=count)
        for (rule, message), count in sorted((new_counts - old_counts).items())
    )
    removed = tuple(
        FindingDelta(rule=rule, message=message, count=count)
        for (rule, message), count in sorted((old_counts - new_counts).items())
    )
    return DiffResult(
        old_file=old_name,
        new_file=new_name,
        old_parsed=old.summary is not None,
        new_parsed=new.summary is not None,
        added=added,
        removed=removed,
        counts_changed=_changed_counts(old, new),
    )


def _changed_counts(old: Analysis, new: Analysis) -> tuple[tuple[str, object, object], ...]:
    """Every structural count that moved, or nothing when a side did not parse.

    A missing summary is not a set of zero counts: reporting ``null -> 0`` for
    every key would describe the parse failure as seven separate changes.
    """
    if old.summary is None or new.summary is None:
        return ()
    old_map = _counts(old.summary)
    new_map = _counts(new.summary)
    return tuple(
        (key, old_map.get(key), new_map.get(key))
        for key in sorted({*old_map, *new_map})
        if old_map.get(key) != new_map.get(key)
    )


def _counts(summary: Mapping[str, object]) -> dict[str, object]:
    validated = validate_json(summary)
    if not isinstance(validated, dict):
        return {}
    counts = validated.get("counts")
    if not isinstance(counts, dict):
        return {}
    result: dict[str, object] = {}
    for key, value in counts.items():
        result[key] = value
    return result


def _print_text(result: DiffResult) -> None:
    if not result.changed:
        print("no differences")
        return
    if not result.old_parsed:
        print(f"- {sanitize_text(result.old_file)}: does not parse")
    if not result.new_parsed:
        print(f"+ {sanitize_text(result.new_file)}: does not parse")
    for delta in result.added:
        suffix = f" (x{delta.count})" if delta.count > 1 else ""
        print(f"+ {sanitize_text(delta.rule)}: {sanitize_text(delta.message)}{suffix}")
    for delta in result.removed:
        suffix = f" (x{delta.count})" if delta.count > 1 else ""
        print(f"- {sanitize_text(delta.rule)}: {sanitize_text(delta.message)}{suffix}")
    for name, old_value, new_value in result.counts_changed:
        print(f"~ {sanitize_text(str(name))}: {sanitize_text(str(old_value))} -> {sanitize_text(str(new_value))}")
