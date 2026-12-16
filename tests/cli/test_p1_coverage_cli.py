"""Focused coverage for CLI helper branches and malformed input paths."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from lark.exceptions import UnexpectedCharacters, UnexpectedInput

from sattline_parser import cli as cli_module
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli._findings import (
    PARSE_RULE,
    _failure_rule,
    finding_from_diagnostic,
    finding_from_parse_error,
)
from sattline_parser.cli._io import display_path
from sattline_parser.cli._sarif import _artifact_uri
from sattline_parser.cli._text import sanitize_text
from sattline_parser.cli.cmds.graphics import _findings as graphics_findings
from sattline_parser.cli.cmds.graphics import _line_starts
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import GraphicsMessage, GraphicsModel
from sattline_parser.validation import Diagnostic, DiagnosticCode


class _DescriptorStream:
    """A minimal stdout stand-in with a descriptor number."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor

    def fileno(self) -> int:
        return self._descriptor


def test_sanitize_text_escapes_line_breaks_tabs_and_unicode_separators() -> None:
    assert sanitize_text("") == ""
    assert sanitize_text("a\nb\rc\td") == "a\\nb\\rc\\td"
    assert sanitize_text("a\x00\x1f\x7f\x85\u2028\u2029") == "a\\x00\\x1f\\x7f\\x85\\u2028\\u2029"


def test_usage_help_hint_skips_a_leading_option_token(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--unknown-option", "check"]) == ExitCode.USAGE

    assert "try 'sattline check --help'" in capsys.readouterr().err


def test_finding_from_diagnostic_with_precomputed_lines_rejects_a_missing_line() -> None:
    diagnostic = Diagnostic(
        code=DiagnosticCode.SEQUENCE_POSITION_INVALID,
        message="far away",
        span=SourceSpan(start=0, end=0, line=9, column=1),
    )

    finding = finding_from_diagnostic(
        diagnostic,
        file="M.s",
        source_text="one line\n",
        absolute_paths=False,
        source_lines=("one line",),
    )

    assert finding.source_line is None


def test_finding_from_parse_error_falls_back_when_details_have_no_source_line() -> None:
    failure = UnexpectedCharacters("only one line", 0, 99, 1, allowed=set())

    finding = finding_from_parse_error(
        failure,
        "only one line",
        file="M.s",
        absolute_paths=False,
        source_lines=("only one line",),
    )

    assert finding.rule == PARSE_RULE
    assert finding.line == 99
    assert finding.source_line is None


def test_failure_rule_classifies_unexpected_input_as_a_parse_error() -> None:
    failure = UnexpectedCharacters("x", 0, 1, 1, allowed=set())
    assert isinstance(failure, UnexpectedInput)

    assert _failure_rule(failure) == PARSE_RULE


def test_sarif_uri_keeps_an_absolute_path_when_resolution_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_resolve(_self: Path, *, strict: bool = False) -> Path:
        del strict
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail_resolve)

    uri = _artifact_uri(str(tmp_path / "Unit.s"))

    assert uri.endswith("Unit.s")


def test_sarif_uri_falls_back_when_non_strict_resolution_also_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_strict_then_oserror(self: Path, *, strict: bool = False) -> Path:
        if strict:
            raise FileNotFoundError(self)
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail_strict_then_oserror)

    uri = _artifact_uri(str(tmp_path / "Unit.s"))

    assert uri.endswith("Unit.s")


def test_display_path_falls_back_for_missing_then_unresolvable_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert display_path("missing.s", absolute=True) == str(tmp_path / "missing.s")

    def fail_strict_then_oserror(self: Path, *, strict: bool = False) -> Path:
        if strict:
            raise FileNotFoundError(self)
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail_strict_then_oserror)

    assert display_path("missing.s", absolute=True) == "missing.s"


def test_graphics_line_starts_handles_crlf_lf_and_lone_cr() -> None:
    assert _line_starts("a\rb\nc\r\nd") == (0, 2, 4, 7)


def test_graphics_findings_skip_a_message_outside_the_source_lines() -> None:
    model = GraphicsModel(messages=(GraphicsMessage(severity="warning", message="stray", line=0, column=1),))

    findings = graphics_findings(model, name="M.y", source_text="one line\n")

    assert len(findings) == 1
    assert findings[0].source_line is None
    assert findings[0].start is None
    assert findings[0].end is None


def test_discard_stdout_redirects_the_interpreter_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _DescriptorStream(7)
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "__stdout__", stream)
    events: list[tuple[object, ...]] = []

    def fake_open(path: str, flags: int) -> int:
        events.append(("open", path, flags))
        return 11

    def fake_dup2(descriptor: int, target: int) -> None:
        events.append(("dup2", descriptor, target))

    def fake_close(descriptor: int) -> None:
        events.append(("close", descriptor))

    monkeypatch.setattr(
        cli_module,
        "os",
        SimpleNamespace(
            devnull=os.devnull,
            O_WRONLY=os.O_WRONLY,
            open=fake_open,
            dup2=fake_dup2,
            close=fake_close,
        ),
    )

    cli_module._discard_stdout()

    assert events == [("open", os.devnull, os.O_WRONLY), ("dup2", 11, 7), ("close", 11)]


def test_discard_stdout_returns_when_devnull_cannot_be_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _DescriptorStream(7)
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "__stdout__", stream)
    closed: list[int] = []

    def fail_open(_path: str, _flags: int) -> int:
        raise OSError("no devnull")

    monkeypatch.setattr(
        cli_module,
        "os",
        SimpleNamespace(
            devnull=os.devnull,
            O_WRONLY=os.O_WRONLY,
            open=fail_open,
            close=closed.append,
        ),
    )

    cli_module._discard_stdout()

    assert closed == []


def test_discard_stdout_closes_the_descriptor_when_dup2_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _DescriptorStream(7)
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "__stdout__", stream)
    closed: list[int] = []

    def fake_open(_path: str, _flags: int) -> int:
        return 13

    def fail_dup2(_descriptor: int, _target: int) -> None:
        raise OSError("bad descriptor")

    monkeypatch.setattr(
        cli_module,
        "os",
        SimpleNamespace(
            devnull=os.devnull,
            O_WRONLY=os.O_WRONLY,
            open=fake_open,
            dup2=fail_dup2,
            close=closed.append,
        ),
    )

    cli_module._discard_stdout()

    assert closed == [13]
