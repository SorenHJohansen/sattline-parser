"""Focused regression tests for the CLI remediation items C1-C20 and O1-O9."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import NoReturn

import pytest

from sattline_parser import __version__
from sattline_parser.api import PARSE_FAILURES
from sattline_parser.cli import _findings as findings_module
from sattline_parser.cli import main
from sattline_parser.cli._errors import CliError
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli._findings import finding_from_diagnostic
from sattline_parser.cli._io import display_path
from sattline_parser.cli._sarif import _artifact_uri
from sattline_parser.cli.cmds import corpus as corpus_command
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.transformer.sl_transformer import SLTransformer
from sattline_parser.validation import Diagnostic, DiagnosticCode

from ._cli_support import (
    CONSECUTIVE_STEPS_SOURCE,
    DECODE_ERROR_SOURCE,
    PARSE_ERROR_SOURCE,
    VALID_SOURCE,
    FakeStdin,
    write_source,
)

_DUPLICATE_CLAUSE_SOURCE = VALID_SOURCE.replace(
    "( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )",
    "( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 Layer_ = 1 Layer_ = 2 )",
)


def _program(directory: Path, name: str, dependencies: str | None = None) -> None:
    source = VALID_SOURCE.replace("name: Sample", f"name: {name}")
    write_source(directory, f"{name}.s", source)
    if dependencies is not None:
        (directory / f"{name}.l").write_bytes(dependencies.encode("cp1252"))


# C1, C2 -------------------------------------------------------------------


@pytest.mark.parametrize("command", ["check", "parse", "query"])
def test_transformer_rejection_is_a_parse_error_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    source = write_source(tmp_path, "Duplicate.s", _DUPLICATE_CLAUSE_SOURCE)

    assert main([command, str(source), "--json"]) == ExitCode.FINDINGS

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    [finding] = payload["findings"]
    assert finding["rule"] == "PARSE_ERROR"
    assert "more than one Layer_" in finding["message"]


def test_transformer_rejection_message_is_bounded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_source(tmp_path, "Long.s", VALID_SOURCE)

    def reject(self: SLTransformer, items: object) -> NoReturn:
        raise ValueError("x" * 5000)

    monkeypatch.setattr(SLTransformer, "arguments", reject)

    assert main(["check", str(source), "--json"]) == ExitCode.FINDINGS
    [finding] = json.loads(capsys.readouterr().out)["findings"]
    assert finding["rule"] == "PARSE_ERROR"
    assert len(finding["message"]) <= findings_module.MAX_MESSAGE_CHARS
    assert finding["message"].endswith("...")


# C3 -----------------------------------------------------------------------


def test_query_failure_json_carries_an_empty_rows_array(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)

    assert main(["query", str(source), "--json"]) == ExitCode.FINDINGS
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert payload["findings"][0]["rule"] == "PARSE_ERROR"


def test_query_jsonl_success_ends_with_a_schema_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", VALID_SOURCE)

    assert main(["query", str(source), "--what", "references", "--name", "Flag", "--jsonl"]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) >= 2
    assert json.loads(lines[-1]) == {
        "schema": "sattline.v1.query",
        "summary": True,
        "counts": {"error": 0},
    }

    assert main(["query", str(source), "--what", "references", "--name", "Nowhere", "--jsonl"]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["schema"] == "sattline.v1.query"


# C5 -----------------------------------------------------------------------


def test_diff_marks_two_identically_unparsed_units_as_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = write_source(tmp_path, "Old.s", '"only one header"\n')
    new = write_source(tmp_path, "New.s", '"only one header"\n')

    assert main(["diff", str(old), str(new)]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert f"- {old}: does not parse" in out
    assert f"+ {new}: does not parse" in out

    assert main(["diff", str(old), str(new), "--json"]) == ExitCode.FINDINGS
    payload = json.loads(capsys.readouterr().out)
    assert payload["old"]["parsed"] is False
    assert payload["new"]["parsed"] is False


# C6 -----------------------------------------------------------------------


def test_read_and_parse_decode_failures_share_the_decode_finding_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_bytes = tmp_path / "BadBytes.s"
    bad_bytes.write_bytes(b"\x81")
    bad_marker = write_source(tmp_path, "BadMarker.s", DECODE_ERROR_SOURCE)
    good = write_source(tmp_path, "Good.s", VALID_SOURCE)

    for source in (bad_bytes, bad_marker):
        for command in ("check", "parse", "query"):
            assert main([command, str(source), "--json"]) == ExitCode.FINDINGS
            payload = json.loads(capsys.readouterr().out)
            [finding] = payload["findings"]
            assert finding["rule"] == "DECODE_ERROR"
            assert finding["line"] is None
            if command == "query":
                assert payload["rows"] == []

    assert main(["diff", str(bad_bytes), str(good), "--json"]) == ExitCode.FINDINGS
    payload = json.loads(capsys.readouterr().out)
    assert payload["old"]["parsed"] is False
    assert any(delta["rule"] == "DECODE_ERROR" for delta in payload["findings"]["removed"])

    root = tmp_path / "tree"
    root.mkdir()
    (root / "Bad.s").write_bytes(b"\x81")
    write_source(root, "Clean.s", VALID_SOURCE)
    assert main(["corpus", str(root), "--json"]) == ExitCode.FINDINGS
    rows = {Path(row["file"]).name: row for row in json.loads(capsys.readouterr().out)["results"]}
    assert rows["Bad.s"]["rules"] == {"DECODE_ERROR": 1}
    assert "not valid Windows-1252" in rows["Bad.s"]["detail"]


# C7 -----------------------------------------------------------------------


def test_check_batch_emits_collected_findings_before_a_read_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = write_source(tmp_path, "Steps.s", CONSECUTIVE_STEPS_SOURCE)
    missing = tmp_path / "Absent.s"

    assert main(["check", str(good), str(missing), "--json"]) == ExitCode.USAGE
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["files"] == [str(good)]
    assert payload["findings"][0]["rule"] == "CONSECUTIVE_SEQUENCE_STEPS"
    assert "cannot read" in captured.err


# C8 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "text", "stdin_name", "extra_args", "exit_code"),
    [
        ("parse", VALID_SOURCE, "Piped.s", ["--json"], ExitCode.OK),
        ("check", CONSECUTIVE_STEPS_SOURCE, "Piped.s", ["--json"], ExitCode.FINDINGS),
        ("query", VALID_SOURCE, "Piped.s", ["--json"], ExitCode.OK),
        ("decode", VALID_SOURCE, "Piped.s", ["--report"], ExitCode.OK),
        ("graphics", " Expr  True  3 (((\r\n", "Companion.y", ["--json"], ExitCode.FINDINGS),
    ],
)
def test_stdin_names_stay_synthetic_under_absolute_paths(
    command: str,
    text: str,
    stdin_name: str,
    extra_args: list[str],
    exit_code: ExitCode,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdin", FakeStdin(text.encode("cp1252")))
    args = [command, "-", "--stdin-name", stdin_name, "--paths", "absolute", *extra_args]

    assert main(args) == exit_code
    payload = json.loads(capsys.readouterr().out)
    if command == "check":
        assert payload["files"] == [stdin_name]
        assert payload["findings"][0]["file"] == stdin_name
    else:
        assert payload["file"] == stdin_name


# C9, O4 -------------------------------------------------------------------


def test_text_output_escapes_terminal_controls(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_source(
        tmp_path,
        "Escaped.s",
        VALID_SOURCE.replace("name: Sample", "name: Evil\x1b[31mRed"),
    )

    assert main(["parse", str(source)]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "Evil\\x1b[31mRed" in out

    monkeypatch.setattr(sys, "stdin", FakeStdin(CONSECUTIVE_STEPS_SOURCE.encode("cp1252")))
    assert main(["check", "-", "--stdin-name", "Bad\x1b[31m\nName.s"]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "Bad\\x1b[31m\\nName.s" in out


def test_stderr_input_errors_escape_controls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "Missing\x1b[31m.s"

    assert main(["parse", str(missing)]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "\\x1b" in err


# C10 ----------------------------------------------------------------------


def test_symlink_loop_paths_fall_back_to_the_written_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loop_a = tmp_path / "loop.s"
    loop_b = tmp_path / "loop2.s"
    try:
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)
    except OSError:
        pytest.skip("symlinks are unavailable")
    monkeypatch.chdir(tmp_path)

    assert display_path("loop.s", absolute=True) == "loop.s"
    assert _artifact_uri("loop.s") == "loop.s"

    monkeypatch.setattr(sys, "stdin", FakeStdin(VALID_SOURCE.encode("cp1252")))
    assert main(["check", "-", "--stdin-name", "loop.s", "--sarif"]) == ExitCode.OK
    capsys.readouterr()


# C11, C14, O3, O7 ---------------------------------------------------------


def test_project_graph_flags_require_of_and_text_shows_traversed_edges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _program(tmp_path, "Base")
    _program(tmp_path, "Child", "Base")
    _program(tmp_path, "Leaf", "Child")

    assert main(["project", str(tmp_path), "--reverse"]) == ExitCode.USAGE
    assert "--reverse requires --of" in capsys.readouterr().err
    assert main(["project", str(tmp_path), "--depth", "1"]) == ExitCode.USAGE
    assert "--depth requires --of" in capsys.readouterr().err

    assert main(["project", str(tmp_path), "--of", "Leaf", "--depth", "1"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "leaf -> child" in out
    assert "child -> base" not in out

    assert main(["project", str(tmp_path), "--graph", "--json"]) == ExitCode.OK
    assert json.loads(capsys.readouterr().out)["mode"] == "draft"


def test_project_failure_json_and_jsonl_share_one_document_shape(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _program(tmp_path, "Child", "MissingLib")

    assert main(["project", str(tmp_path), "--json"]) == ExitCode.FINDINGS
    json_payload = json.loads(capsys.readouterr().out)
    assert main(["project", str(tmp_path), "--jsonl"]) == ExitCode.FINDINGS
    raw_jsonl = capsys.readouterr().out
    assert len(raw_jsonl.strip().splitlines()) == 1
    jsonl_payload = json.loads(raw_jsonl)

    expected_keys = {
        "schema",
        "mode",
        "programs",
        "edges",
        "diagnostics",
        "validation",
        "ok",
        "counts",
        "findings",
    }
    assert json_payload.keys() >= expected_keys
    assert jsonl_payload.keys() >= expected_keys
    assert json_payload["mode"] == jsonl_payload["mode"] == "draft"
    assert jsonl_payload["findings"][0]["rule"] == "PROJECT_LOAD_ERROR"


def test_project_official_mode_empty_tree_explains_mode_and_extensions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _program(tmp_path, "DraftOnly")

    assert main(["project", str(tmp_path), "--mode", "official"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "mode official" in err
    assert ".x" in err
    assert "--mode draft" in err


def test_project_rejects_explicitly_empty_targets_and_search_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _program(tmp_path, "Alpha")

    for value in ("", " , "):
        assert main(["project", str(tmp_path), "--targets", value]) == ExitCode.USAGE
        assert "--targets requires at least one program name" in capsys.readouterr().err

    assert main(["project", "--search-path", ""]) == ExitCode.USAGE
    assert "no entries" in capsys.readouterr().err


# C12 ----------------------------------------------------------------------


def test_graphics_findings_carry_spans_and_source_excerpts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    companion = write_source(tmp_path, "Scan.y", " Expr  True  3 (((\r\n")

    assert main(["graphics", str(companion), "--json"]) == ExitCode.FINDINGS
    [finding] = json.loads(capsys.readouterr().out)["findings"]
    assert isinstance(finding["start"], int)
    assert isinstance(finding["end"], int)
    assert finding["end"] > finding["start"]
    assert finding["source_line"] == " Expr  True  3 ((("

    assert main(["graphics", str(companion)]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "Expr  True  3" in out
    assert "^" in out


# C13 ----------------------------------------------------------------------


def test_corpus_rows_keep_read_error_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "Bad.s").write_bytes(b"\x81")
    assert main(["corpus", str(tmp_path), "--json"]) == ExitCode.FINDINGS
    [row] = json.loads(capsys.readouterr().out)["results"]
    assert row["detail"] and "not valid Windows-1252" in row["detail"]

    def fail(_path: Path) -> NoReturn:
        raise CliError("cannot read denied.s: Permission denied")

    monkeypatch.setattr(corpus_command, "read_source_path", fail)
    row_model = corpus_command._analyse_path(Path("denied.s"))
    assert row_model.rules == (("READ_ERROR", 1),)
    assert row_model.detail == "cannot read denied.s: Permission denied"
    assert row_model.to_json()["detail"] == "cannot read denied.s: Permission denied"


# C15 ----------------------------------------------------------------------


def test_usage_errors_hint_the_named_subcommands_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["parse", "--depth", "zero"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "try 'sattline parse --help'" in err

    assert main(["check", "--not-an-option"]) == ExitCode.USAGE
    assert "try 'sattline check --help'" in capsys.readouterr().err


def test_rules_expose_synthetic_finding_ids(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["rules"]) == ExitCode.OK
    out = capsys.readouterr().out
    for rule_id in (
        "PARSE_ERROR",
        "DECODE_ERROR",
        "GRAPHICS_SCAN",
        "PROJECT_LOAD_ERROR",
        "PROJECT_QUERY_ERROR",
        "READ_ERROR",
    ):
        assert rule_id in out

    assert main(["rules", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert {row["id"] for row in payload["synthetic"]} >= {
        "PARSE_ERROR",
        "DECODE_ERROR",
        "GRAPHICS_SCAN",
        "PROJECT_LOAD_ERROR",
    }

    assert main(["rules", "--jsonl"]) == ExitCode.OK
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(row.get("id") == "PARSE_ERROR" and row.get("synthetic") for row in lines)


def test_top_level_version_and_debug_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0
    assert capsys.readouterr().out == f"sattline {__version__}\n"

    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "loader progress" in help_text
    assert "parser failure log" in help_text


# C19 ----------------------------------------------------------------------


def test_diagnostic_mapping_can_reuse_precomputed_source_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_text: str, _line: int | None) -> str | None:
        raise AssertionError("source_line_at must not be called when lines are supplied")

    monkeypatch.setattr(findings_module, "source_line_at", fail)
    diagnostic = Diagnostic(
        code=DiagnosticCode.CONSECUTIVE_SEQUENCE_STEPS,
        message="Consecutive SFC steps",
        span=SourceSpan(start=4, end=8, line=2, column=1),
    )

    finding = finding_from_diagnostic(
        diagnostic,
        file="M.s",
        source_text="one\ntwo\n",
        absolute_paths=False,
        source_lines=("one", "two", ""),
    )

    assert finding.source_line == "two"


# C20 ----------------------------------------------------------------------


def test_main_restores_reconfigured_output_streams(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Reconfigurable:
        def __init__(self) -> None:
            self.errors = "strict"
            self.calls: list[str | None] = []
            self.written: list[str] = []

        def write(self, text: str) -> int:
            self.written.append(text)
            return len(text)

        def flush(self) -> None:
            return None

        def reconfigure(self, *, errors: str | None = None) -> None:
            self.calls.append(errors)
            if errors is not None:
                self.errors = errors

    stream = Reconfigurable()
    monkeypatch.setattr(sys, "stdout", stream)

    assert main(["version"]) == ExitCode.OK
    assert stream.errors == "strict"
    assert stream.calls == ["backslashreplace", "strict"]
    capsys.readouterr()


def test_broken_pipe_does_not_redirect_an_embedded_stream(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(_args: object) -> int:
        raise BrokenPipeError

    opened: list[str] = []

    def record_open(path: str, _flags: int, _mode: int = 0o777) -> int:
        opened.append(path)
        raise OSError("should not be reached")

    monkeypatch.setattr("sattline_parser.cli.check.run", broken)
    monkeypatch.setattr("sattline_parser.cli.os.open", record_open)
    monkeypatch.setattr(sys, "stdout", io.StringIO())

    assert main(["check", "nowhere.s"]) == ExitCode.USAGE
    assert opened == []
    capsys.readouterr()


# O1 -----------------------------------------------------------------------


@pytest.mark.parametrize("suffix", [".l", ".z"])
@pytest.mark.parametrize("command", ["check", "parse", "query", "decode", "diff"])
def test_dependency_sidecars_are_refused_by_source_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], suffix: str, command: str
) -> None:
    sidecar = tmp_path / f"Unit{suffix}"
    sidecar.write_bytes(b"Dependency")
    args = [command, str(sidecar), str(sidecar)] if command == "diff" else [command, str(sidecar)]

    assert main(args) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "dependency sidecar" in err
    assert f"({suffix})" in err

    stdin_args = (
        [command, "-", "-", "--stdin-name", f"Unit{suffix}"]
        if command == "diff"
        else [command, "-", "--stdin-name", f"Unit{suffix}"]
    )
    assert main(stdin_args) == ExitCode.USAGE
    assert "dependency sidecar" in capsys.readouterr().err


# O2 -----------------------------------------------------------------------


def test_query_walks_parameter_mapping_sources(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "valid"
    submodule = fixtures / "SubmoduleParams.s"

    assert main(["query", str(submodule), "--what", "references", "--json"]) == ExitCode.OK
    names = {row["name"] for row in json.loads(capsys.readouterr().out)["rows"]}
    assert {"ProcessSetpoint", "ControlGain", "ControlEnabled", "GlobalSetpoint"} <= names

    multi = fixtures / "MultiTypedefBlocks.s"
    assert main(["query", str(multi), "--what", "references", "--name", "Sensor", "--json"]) == ExitCode.OK
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [row["name"] for row in rows] == ["Sensor"]


# O5 -----------------------------------------------------------------------


def test_parse_failure_honours_compact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)

    assert main(["parse", str(source), "--json", "--compact"]) == ExitCode.FINDINGS
    out = capsys.readouterr().out.strip()
    assert "\n" not in out
    payload = json.loads(out)
    assert payload["findings"][0]["rule"] == "PARSE_ERROR"


# O6 -----------------------------------------------------------------------


def _folded_module_source() -> str:
    nested = (
        "SUBMODULES\n"
        "   Straße Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 2\n"
        "   LOCALVARIABLES\n"
        "      Inside: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Straße*);\n"
    )
    return VALID_SOURCE.replace("ModuleDef\n", nested + "ModuleDef\n", 1)


def test_module_filter_uses_the_language_fold(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "FoldedModule.s", _folded_module_source())

    assert main(["query", str(source), "--what", "symbols", "--module", "Straße", "--json"]) == ExitCode.OK
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [row["name"] for row in rows] == ["Inside"]

    assert main(["query", str(source), "--what", "symbols", "--module", "STRASSE", "--json"]) == ExitCode.OK
    assert json.loads(capsys.readouterr().out)["rows"] == []


# O8 -----------------------------------------------------------------------


def test_sequence_rows_carry_declaration_spans(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", VALID_SOURCE)

    assert main(["query", str(source), "--what", "sequences", "--json"]) == ExitCode.OK
    [row] = json.loads(capsys.readouterr().out)["rows"]
    assert row["line"] is not None
    assert row["column"] is not None
    assert row["start"] is not None
    assert row["end"] is not None

    assert main(["query", str(source), "--what", "sequences"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert f"{source}:10:1: sequences Demo" in out


# Parse failure classification contract still covers PARSE_FAILURES --------


def test_parse_failures_contract_is_unchanged() -> None:
    assert issubclass(ValueError, PARSE_FAILURES)
    assert not issubclass(RuntimeError, PARSE_FAILURES)
