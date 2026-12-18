"""``sattline review``: compact source-preserving dump, JSON, and refusals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, require_json_list, require_json_object, require_json_string
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode

from ._cli_support import DECODE_ERROR_SOURCE, PARSE_ERROR_SOURCE, FakeStdin, encode_coded, write_coded, write_source

_DOCUMENT_KEYS = {
    "schema",
    "file",
    "encoding",
    "program",
    "ok",
    "counts",
    "findings",
    "rows",
}
_ROW_KEYS = {
    "kind",
    "module_path",
    "name",
    "line",
    "column",
    "start",
    "end",
    "source",
    "written",
    "clamped",
    "comments",
    "detail",
}

_CLI_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: ReviewCli"\n'
    "(* cli description *)\n"
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Big: integer := 2147483648;\n"
    "   Flag: boolean := False;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "TYPEDEFINITIONS\n"
    "   Child = MODULEDEFINITION DateCode_ 2\n"
    "   LOCALVARIABLES\n"
    "      Inner: integer := 0;\n"
    "   SUBMODULES\n"
    "      Deep Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 3\n"
    "      ModuleDef\n"
    "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "      ModuleCode\n"
    "      EQUATIONBLOCK DeepEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "         Inner = 1;\n"
    "      ENDDEF (*Deep*);\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ENDDEF (*Child*);\n"
    "SUBMODULES\n"
    "   Inst Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : Child ;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK Calc COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      (* eq comment *)\n"
    "      Big = 2147483648;\n"
    "   SEQUENCE Seq (SeqControl) COORD 0.0, 0.5 OBJSIZE 1.0, 0.5\n"
    "      SEQINITSTEP Init\n"
    "      SEQTRANSITION Tr WAIT_FOR Flag\n"
    "   ENDSEQUENCE\n"
    "ENDDEF (*ReviewCli*);\n"
)

_COMPRESSED_CLI_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 C"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: CompactCli"\n'
    "BasePicture #6? ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) #8= #71 DateCode_ 1\n"
    "#6>\n"
    "#65 = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "#84\n"
    "   #20 Calc #88 0.0, 0.0 #89 1.0, 1.0 :\n"
    "      Value = 3000000000;\n"
    "#85 (*CompactCli*);\n"
)

_CODED_CLI_TEXT = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: CodedCli"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK CodedEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      Value = 1;\n"
    "ENDDEF (*CodedCli*);\n"
)


def _assert_row_shape(row: JsonObject) -> None:
    assert set(row) == _ROW_KEYS
    assert isinstance(row["kind"], str)
    assert isinstance(row["comments"], list)
    assert row["detail"] is None or isinstance(row["detail"], dict)


def _assert_document(
    payload: JsonObject,
    *,
    text: str,
    file: str,
    encoding: str,
    program: str,
) -> list[JsonObject]:
    assert set(payload) == _DOCUMENT_KEYS
    assert payload["schema"] == "sattline.v1.review"
    assert payload["file"] == file
    assert payload["encoding"] == encoding
    assert payload["program"] == program
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    rows = require_json_list(payload["rows"])
    assert rows
    typed_rows = [require_json_object(row) for row in rows]
    for row in typed_rows:
        _assert_row_shape(row)
        start = row["start"]
        end = row["end"]
        if isinstance(start, int) and isinstance(end, int):
            assert row["source"] == text[start:end]
        else:
            assert row["source"] is None
    return typed_rows


def test_review_text_output_is_compact_and_includes_path_label_span_and_slice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = write_source(tmp_path, "Review.s", _CLI_SOURCE)

    assert main(["review", str(source)]) == ExitCode.OK

    lines = capsys.readouterr().out.splitlines()
    assert lines
    assert any(line.startswith("Child/Deep module Deep ") for line in lines)
    equation_line = next(line for line in lines if " equation Calc " in line)
    assert "[" in equation_line and "]" in equation_line
    assert "EQUATIONBLOCK Calc" in equation_line
    assert any("(* eq comment *)" in line for line in lines)
    assert any("written=2147483648" in line and "clamped" in line for line in lines)


def test_review_json_document_carries_schema_metadata_and_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = write_source(tmp_path, "Review.s", _CLI_SOURCE)

    assert main(["review", str(source), "--json"]) == ExitCode.OK

    payload = json.loads(capsys.readouterr().out)
    rows = _assert_document(
        payload,
        text=_CLI_SOURCE,
        file=str(source),
        encoding="plain",
        program="ReviewCli",
    )
    assert {require_json_string(row["kind"]) for row in rows} >= {
        "module",
        "module_instance",
        "equation",
        "sequence",
        "step",
        "transition",
        "expression",
        "statement",
        "comment",
    }
    assert [row["module_path"] for row in rows if row["kind"] == "module"] == [None, "Child", "Child/Deep"]
    literal = next(row for row in rows if row["written"] == "2147483648")
    assert literal["clamped"] is True
    assert literal["source"] == "2147483648"
    comment = next(row for row in rows if row["kind"] == "comment" and row["source"] == "(* eq comment *)")
    assert comment["comments"] == ["(* eq comment *)"]
    nested = next(row for row in rows if row["kind"] == "equation" and row["name"] == "DeepEq")
    assert nested["module_path"] == "Child/Deep"


def test_review_jsonl_streams_rows_then_a_schema_tagged_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = write_source(tmp_path, "Review.s", _CLI_SOURCE)

    assert main(["review", str(source), "--jsonl"]) == ExitCode.OK

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) >= 2
    parsed = [json.loads(line) for line in lines]
    [summary] = parsed[-1:]
    assert summary == {
        "schema": "sattline.v1.review",
        "summary": True,
        "counts": {"error": 0},
    }
    rows = parsed[:-1]
    assert rows
    for row in rows:
        assert "schema" not in row
        _assert_row_shape(row)
        if isinstance(row["start"], int) and isinstance(row["end"], int):
            assert row["source"] == _CLI_SOURCE[row["start"] : row["end"]]


def test_review_central_report_handles_parse_and_decode_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)

    assert main(["review", str(broken)]) == ExitCode.FINDINGS
    assert "unexpected end of file" in capsys.readouterr().out

    assert main(["review", str(broken), "--json"]) == ExitCode.FINDINGS
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == _DOCUMENT_KEYS
    assert payload["schema"] == "sattline.v1.review"
    assert payload["file"] == str(broken)
    assert payload["encoding"] == "plain"
    assert payload["program"] is None
    assert payload["ok"] is False
    assert payload["counts"] == {"error": 1}
    assert payload["rows"] == []
    [finding] = payload["findings"]
    assert finding["rule"] == "PARSE_ERROR"
    assert finding["file"] == str(broken)
    assert (finding["line"], finding["column"]) == (7, 21)
    assert finding["source_line"] == "ENDDEF (*BasePicture*)"

    assert main(["review", str(broken), "--jsonl"]) == ExitCode.FINDINGS
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(lines) == 2
    assert lines[0]["rule"] == "PARSE_ERROR"
    assert lines[1] == {
        "schema": "sattline.v1.review",
        "summary": True,
        "counts": {"error": 1},
    }

    broken_coded = tmp_path / "Broken.x"
    broken_coded.write_bytes(b"\x80 3.1\r\n" + b"\x80" * 3)
    assert main(["review", str(broken_coded), "--json"]) == ExitCode.FINDINGS
    decoded = json.loads(capsys.readouterr().out)
    assert decoded["encoding"] is None
    assert decoded["program"] is None
    assert decoded["ok"] is False
    assert decoded["rows"] == []
    [coded_finding] = decoded["findings"]
    assert coded_finding["rule"] == "DECODE_ERROR"
    assert coded_finding["file"] == str(broken_coded)

    malformed_compressed = write_source(tmp_path, "BrokenCompact.s", DECODE_ERROR_SOURCE)
    assert main(["review", str(malformed_compressed), "--json"]) == ExitCode.FINDINGS
    compressed = json.loads(capsys.readouterr().out)
    assert compressed["encoding"] == "compressed"
    assert compressed["ok"] is False
    [compressed_finding] = compressed["findings"]
    assert compressed_finding["rule"] == "DECODE_ERROR"


def test_review_refuses_companions_and_requires_a_stdin_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    graphics = tmp_path / "M.y"
    graphics.write_text("", encoding="utf-8")
    assert main(["review", str(graphics)]) == ExitCode.USAGE
    assert "graphics companion" in capsys.readouterr().err

    distribution = tmp_path / "M.p"
    distribution.write_text("", encoding="utf-8")
    assert main(["review", str(distribution)]) == ExitCode.USAGE
    assert "distribution companion" in capsys.readouterr().err

    assert main(["review", "-", "--stdin-name", "Piped.y"]) == ExitCode.USAGE
    assert "Piped.y is a graphics companion" in capsys.readouterr().err

    assert main(["review", "-"]) == ExitCode.USAGE
    assert "requires --stdin-name" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", FakeStdin(_CLI_SOURCE.encode("cp1252")))
    assert main(["review", "-", "--stdin-name", "Piped.s", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["file"] == "Piped.s"
    assert payload["program"] == "ReviewCli"


def test_review_stdin_path_display_and_absolute_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    write_source(tmp_path, "Review.s", _CLI_SOURCE)

    assert main(["review", "Review.s", "--json", "--paths", "absolute"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["file"] == str((tmp_path / "Review.s").resolve())
    rows = _assert_document(
        payload,
        text=_CLI_SOURCE,
        file=str((tmp_path / "Review.s").resolve()),
        encoding="plain",
        program="ReviewCli",
    )
    assert rows[0]["kind"] == "module"

    monkeypatch.setattr("sys.stdin", FakeStdin(_CLI_SOURCE.encode("cp1252")))
    assert main(["review", "-", "--stdin-name", "Piped.s", "--json", "--paths", "absolute"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["file"] == "Piped.s"


def test_review_handles_compressed_and_coded_sources(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compressed_path = write_source(tmp_path, "Compact.s", _COMPRESSED_CLI_SOURCE)
    assert main(["review", str(compressed_path), "--json"]) == ExitCode.OK
    compressed = json.loads(capsys.readouterr().out)
    rows = _assert_document(
        compressed,
        text=_COMPRESSED_CLI_SOURCE,
        file=str(compressed_path),
        encoding="compressed",
        program="CompactCli",
    )
    equation = next(row for row in rows if row["kind"] == "equation")
    assert isinstance(equation["source"], str)
    assert equation["source"].lstrip().startswith("#20 Calc")
    assert "EQUATIONBLOCK" not in equation["source"]
    literal = next(row for row in rows if row["written"] == "3000000000")
    assert literal["clamped"] is True
    assert literal["source"] == "3000000000"

    coded_path = write_coded(tmp_path, "Coded.x", _CODED_CLI_TEXT)
    assert main(["review", str(coded_path), "--json"]) == ExitCode.OK
    coded = json.loads(capsys.readouterr().out)
    rows = _assert_document(
        coded,
        text=_CODED_CLI_TEXT,
        file=str(coded_path),
        encoding="coded",
        program="CodedCli",
    )
    equation = next(row for row in rows if row["kind"] == "equation")
    assert equation["source"] is not None
    assert str(equation["source"]).startswith("EQUATIONBLOCK CodedEq")

    monkeypatch.setattr("sys.stdin", FakeStdin(encode_coded(_CODED_CLI_TEXT)))
    assert main(["review", "-", "--stdin-name", "Piped.x", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["encoding"] == "coded"
    assert payload["file"] == "Piped.x"


def test_review_module_and_limit_filters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Review.s", _CLI_SOURCE)

    assert main(["review", str(source), "--module", "Child", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    rows = _assert_document(
        payload,
        text=_CLI_SOURCE,
        file=str(source),
        encoding="plain",
        program="ReviewCli",
    )
    assert rows
    assert all(str(row["module_path"]).startswith("Child") for row in rows)

    assert main(["review", str(source), "--limit", "1", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["rows"]) == 1

    assert main(["review", str(source), "--module", "Absent", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["rows"] == []

    assert main(["review", str(source), "--module", "Absent"]) == ExitCode.OK
    assert capsys.readouterr().out == ""

    assert main(["review", str(source), "--limit", "0"]) == ExitCode.USAGE
    assert "must be 1 or greater" in capsys.readouterr().err

    assert main(["review", str(source), "--limit", "many"]) == ExitCode.USAGE
    assert "expected an integer" in capsys.readouterr().err


def test_review_is_registered_in_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert "review" in payload["commands"]
    assert payload["schemas"]["review"] == "sattline.v1.review"
