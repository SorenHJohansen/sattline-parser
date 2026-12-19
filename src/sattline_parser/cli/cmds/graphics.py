"""``sattline graphics`` — inspect a graphics companion (.g / .y)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from sattline_parser.api import split_source_lines
from sattline_parser.project import GraphicsModel, parse_graphics_text
from sattline_parser.project.graphics_parsing import MAX_GRAPHICS_COMPANION_BYTES

from .._errors import CliError
from .._exit import ExitCode
from .._findings import GRAPHICS_SCAN_RULE, Finding
from .._io import Source, display_path, read_source
from .._json import SCHEMA_PREFIX, write_document
from .._text import sanitize_text
from ._common import (
    SubparserRegistry,
    add_output_flags,
    add_source_flags,
    emit_findings,
    finding_fields,
    require_companion,
)

__all__ = ["register", "run"]

#: Leading words of the expression parser's exception text, which the graphics
#: scanner appends to its message. A finding carries the source position and the
#: raw expression already, so the dump behind these words is not repeated.
_PARSER_DETAIL_PREFIXES: tuple[str, ...] = (
    "Unexpected",
    "No terminal",
    "Expected",
    "Parse",
    "VisitError",
    "Error",
    "Token",
)


def _normalize_scan_message(message: str) -> str:
    """Reduce a scan message to one sentence without the parser's token dump."""
    line = next((part.strip() for part in message.splitlines() if part.strip()), "")
    head, separator, detail = line.rpartition(": ")
    if separator and detail.startswith(_PARSER_DETAIL_PREFIXES):
        line = head
    return line


def register(subparsers: SubparserRegistry) -> None:
    parser: argparse.ArgumentParser = subparsers.add_parser(
        "graphics", help="read a graphics companion: bindings and scan messages"
    )
    parser.add_argument("path", metavar="PATH", help="companion file (.g/.y), or '-' for stdin")
    add_output_flags(parser)
    add_source_flags(parser)
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    model, source = _load_model(args)
    file = display_path(
        source.name,
        absolute=args.path_style == "absolute",
        stdin=source.from_stdin,
    )
    findings = _findings(model, name=file, source_text=source.text)
    _emit_document(model, args=args, name=file, findings=findings)
    return int(ExitCode.FINDINGS if findings else ExitCode.OK)


def _load_model(args: argparse.Namespace) -> tuple[GraphicsModel, Source]:
    require_companion(args.path, stdin_name=args.stdin_name)
    _refuse_oversized_path(args.path)
    source = read_source(args.path, name=args.stdin_name)
    _refuse_oversized(source.original_length, name=source.name)
    return parse_graphics_text(source.text), source


def _refuse_oversized_path(target: str) -> None:
    """Refuse an oversized companion from its size, before its bytes are read.

    The parser enforces the same limit after reading; this check is what keeps
    a pathological file from becoming a memory request in the first place. A
    path that cannot be stat'ed is left to ``read_source``, which reports it.
    """
    if target == "-":
        return
    try:
        size = Path(target).stat().st_size
    except OSError:
        return
    _refuse_oversized(size, name=target)


def _refuse_oversized(size: int, *, name: str) -> None:
    if size > MAX_GRAPHICS_COMPANION_BYTES:
        raise CliError(f"{name}: companion is {size} bytes, over the {MAX_GRAPHICS_COMPANION_BYTES} byte limit")


def _line_starts(text: str) -> tuple[int, ...]:
    """Zero-based offset of each CRLF/LF/CR-delimited line start."""
    starts = [0]
    index = 0
    length = len(text)
    while index < length:
        character = text[index]
        if character == "\r":
            if index + 1 < length and text[index + 1] == "\n":
                index += 2
            else:
                index += 1
            starts.append(index)
        elif character == "\n":
            index += 1
            starts.append(index)
        else:
            index += 1
    return tuple(starts)


def _findings(model: GraphicsModel, *, name: str, source_text: str) -> list[Finding]:
    lines = split_source_lines(source_text)
    starts = _line_starts(source_text)
    findings: list[Finding] = []
    for message in model.messages:
        source_line: str | None = None
        start: int | None = None
        end: int | None = None
        if 1 <= message.line <= len(lines) and message.line <= len(starts):
            source_line = lines[message.line - 1]
            line_start = starts[message.line - 1]
            line_end = line_start + len(source_line)
            column = max(1, message.column)
            start = min(line_start + column - 1, line_end)
            end = min(line_end, start + max(0, message.length))
        findings.append(
            Finding(
                severity=message.severity,
                message=_normalize_scan_message(message.message),
                rule=GRAPHICS_SCAN_RULE,
                file=name,
                line=message.line,
                column=message.column,
                start=start,
                end=end,
                source_line=source_line,
            )
        )
    return findings


def _binding_rows(model: GraphicsModel) -> list[dict[str, object]]:
    return [
        {
            "kind": binding.kind,
            "text": binding.raw_text,
            "line": binding.span.line if binding.span is not None else None,
            "column": binding.span.column if binding.span is not None else None,
        }
        for binding in model.bindings
    ]


def _message_rows(model: GraphicsModel) -> list[dict[str, object]]:
    return [
        {
            "severity": message.severity,
            "message": _normalize_scan_message(message.message),
            "line": message.line,
            "column": message.column,
        }
        for message in model.messages
    ]


def _emit_document(
    model: GraphicsModel,
    *,
    args: argparse.Namespace,
    name: str,
    findings: Sequence[Finding],
) -> None:
    """Write the model and its findings as exactly one document.

    ``--json``/``--jsonl`` must stay parseable: findings ride inside the same
    object as the bindings instead of being printed as a second document.
    """
    rows = _binding_rows(model)
    messages = _message_rows(model)
    if args.json or args.jsonl:
        payload = {
            "schema": f"{SCHEMA_PREFIX}.graphics",
            "file": name,
            "bindings": rows,
            "messages": messages,
            **finding_fields(findings, args=args, include_warnings=True),
        }
        write_document(payload, compact=bool(args.jsonl))
        return
    print(f"bindings: {len(rows)}")
    for row in rows:
        print(f"  {row['line']}:{row['column']} [{sanitize_text(str(row['kind']))}] {sanitize_text(str(row['text']))}")
    emit_findings(findings, args=args, schema="graphics", extra={"file": name})
