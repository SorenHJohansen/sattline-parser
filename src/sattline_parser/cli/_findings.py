"""The one finding shape the CLI emits, for parse errors and validator diagnostics alike.

A finding explains itself: ``message`` is a sentence about the source, ``hint``
carries the actionable part when there is one, and ``rule`` is a machine-only
identifier (never printed as text) for baselines and diffs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from lark.exceptions import UnexpectedInput

from sattline_parser.api import describe_parse_error, source_line_at
from sattline_parser.preprocessing import PreprocessError
from sattline_parser.validation import Diagnostic

from ._io import display_path

__all__ = [
    "CHECK_RULE_IDS",
    "DECODE_RULE",
    "GRAPHICS_SCAN_RULE",
    "PARSE_RULE",
    "PROJECT_LOAD_RULE",
    "PROJECT_QUERY_RULE",
    "PROJECT_UNRESOLVED_RULE",
    "READ_RULE",
    "SYNTHETIC_RULE_SUMMARIES",
    "Finding",
    "bounded_message",
    "finding_from_diagnostic",
    "finding_from_parse_error",
]

Severity = Literal["error", "warning"]

#: Rule id for a source that does not parse (no validator rule applies).
PARSE_RULE = "PARSE_ERROR"
#: Rule id for input the decoder refuses (malformed compact/coded stream).
DECODE_RULE = "DECODE_ERROR"
#: Rule id for a project tree that cannot be loaded.
PROJECT_LOAD_RULE = "PROJECT_LOAD_ERROR"
#: Rule id for a project question whose subject is not in the loaded graph.
PROJECT_QUERY_RULE = "PROJECT_QUERY_ERROR"
#: Rule id for a dependency left unresolved by an explicitly partial resolution.
PROJECT_UNRESOLVED_RULE = "PROJECT_UNRESOLVED"
#: Rule id for a graphics companion's own scan messages.
GRAPHICS_SCAN_RULE = "GRAPHICS_SCAN"
#: Rule id for a corpus file that cannot be read.
READ_RULE = "READ_ERROR"

#: Summaries for the finding ids that are not validation rules.
SYNTHETIC_RULE_SUMMARIES: dict[str, str] = {
    PARSE_RULE: "The source does not parse.",
    DECODE_RULE: "The source does not decode.",
    PROJECT_LOAD_RULE: "The project tree does not load.",
    PROJECT_QUERY_RULE: "The project graph has no such subject.",
    PROJECT_UNRESOLVED_RULE: "A dependency is outside the shallow project resolution scope.",
    READ_RULE: "The source cannot be read.",
    GRAPHICS_SCAN_RULE: "A graphics companion reported a scan message.",
}

#: Finding ids that do not come from the validation registry but can still be
#: selected with ``--rule``. Each command declares the subset it can emit, so an
#: id that belongs to another command is a usage error rather than a filter that
#: silently matches nothing. ``check`` reports parse and decode failures and a
#: shallow resolution's unresolved-dependency findings; the validator codes
#: themselves come from the registry.
CHECK_RULE_IDS: frozenset[str] = frozenset({PARSE_RULE, DECODE_RULE, PROJECT_UNRESOLVED_RULE})

#: Upper bound on a finding's message, so an unbounded source token embedded in
#: a transformer rejection cannot become the whole report or an internal error.
MAX_MESSAGE_CHARS = 240


def bounded_message(text: str, *, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Clip *text* to *limit* characters with an explicit continuation marker."""
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 3)]}..."


@dataclass(frozen=True, slots=True)
class Finding:
    """One reportable problem, shaped the same for every source of finding."""

    severity: Severity
    message: str
    rule: str
    file: str | None = None
    line: int | None = None
    column: int | None = None
    start: int | None = None
    end: int | None = None
    hint: str | None = None
    source_line: str | None = None

    @property
    def is_error(self) -> bool:
        return self.severity == "error"

    def location(self) -> str:
        """``path:line:col: `` prefix, or an empty string when there is no location."""
        if self.file is None:
            return ""
        if self.line is None:
            return f"{self.file}: "
        if self.column is None:
            return f"{self.file}:{self.line}: "
        return f"{self.file}:{self.line}:{self.column}: "

    def to_json(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "message": self.message,
            "rule": self.rule,
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "start": self.start,
            "end": self.end,
            "hint": self.hint,
            "source_line": self.source_line,
        }


def _line_at(
    source_text: str,
    line: int | None,
    source_lines: Sequence[str] | None,
) -> str | None:
    if line is None:
        return None
    if source_lines is not None:
        if line < 1 or line > len(source_lines):
            return None
        return source_lines[line - 1]
    return source_line_at(source_text, line)


def finding_from_diagnostic(
    diagnostic: Diagnostic,
    *,
    file: str,
    source_text: str,
    absolute_paths: bool,
    stdin: bool = False,
    source_lines: Sequence[str] | None = None,
) -> Finding:
    """Map a parser diagnostic onto the CLI finding shape."""
    span = diagnostic.span
    line = span.line if span is not None else None
    return Finding(
        severity="error",
        message=bounded_message(diagnostic.message),
        rule=diagnostic.code.name,
        file=display_path(file, absolute=absolute_paths, stdin=stdin),
        line=line,
        column=span.column if span is not None else None,
        start=span.start if span is not None else None,
        end=span.end if span is not None else None,
        source_line=_line_at(source_text, line, source_lines),
    )


def _failure_rule(exc: Exception) -> str:
    """Classify a failed parse: decoder failures decode, everything else parses."""
    if isinstance(exc, UnexpectedInput):
        return PARSE_RULE
    if isinstance(exc, (PreprocessError, UnicodeError)):
        return DECODE_RULE
    return PARSE_RULE


def finding_from_parse_error(
    exc: Exception,
    source_text: str,
    *,
    file: str,
    absolute_paths: bool,
    stdin: bool = False,
    source_lines: Sequence[str] | None = None,
) -> Finding:
    """Describe a parse (or decode) failure as a self-contained finding."""
    display = display_path(file, absolute=absolute_paths, stdin=stdin)
    if isinstance(exc, UnexpectedInput):
        details = describe_parse_error(exc, source_text)
        source_line = details.source_line
        if source_line is None:
            source_line = _line_at(source_text, details.line, source_lines)
        return Finding(
            severity="error",
            message=bounded_message(details.sentence or details.message.splitlines()[0]),
            rule=PARSE_RULE,
            file=display,
            line=details.line,
            column=details.column,
            hint=bounded_message(details.hint) if details.hint is not None else None,
            source_line=source_line,
        )
    rule = _failure_rule(exc)
    return Finding(
        severity="error",
        message=bounded_message(str(exc)),
        rule=rule,
        file=display,
    )
