"""``sattline query``: structural questions over one unit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode

from ._cli_support import PARSE_ERROR_SOURCE, VALID_SOURCE, write_source

_MODULE_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Query"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "TYPEDEFINITIONS\n"
    "   Rec = RECORD DateCode_ 1\n"
    "      Field: integer := 0;\n"
    "   ENDDEF;\n"
    "TYPEDEFINITIONS\n"
    "   Child = MODULEDEFINITION DateCode_ 2\n"
    "   LOCALVARIABLES\n"
    "      Inner: integer := 0;\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   GraphObjects :\n"
    '      TextObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) "Hi" Layer_ = 3\n'
    "   InteractObjects :\n"
    "      ComBut_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
    "         Bool_Value\n"
    "   ENDDEF (*Child*);\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "SUBMODULES\n"
    "   Sub Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 3\n"
    "   LOCALVARIABLES\n"
    "      Deep: integer := 0;\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ENDDEF (*Sub*) ;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "SEQUENCE Demo COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
    "   SEQINITSTEP Start\n"
    "   SEQTRANSITION Gate WAIT_FOR Flag\n"
    "   SEQSTEP Run\n"
    "   SEQTRANSITION Go WAIT_FOR Flag\n"
    "ENDSEQUENCE\n"
    "EQUATIONBLOCK Calc COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "   Flag = True;\n"
    "   Helper(Flag);\n"
    "ENDDEF (*BasePicture*);\n"
)


_FULL_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Full"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "TYPEDEFINITIONS\n"
    "   Child = MODULEDEFINITION DateCode_ 2\n"
    "   MODULEPARAMETERS\n"
    "      Setpoint: real := 0.0;\n"
    "   LOCALVARIABLES\n"
    "      Inner: integer := 0;\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ENDDEF (*Child*);\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "   Count: integer := 0;\n"
    "   Total: integer := 0;\n"
    "SUBMODULES\n"
    "   Inst Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : Child ;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "SEQUENCE Flow COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
    "   SEQINITSTEP Init\n"
    "      ENTERCODE\n"
    "         Total = 0;\n"
    "   SEQTRANSITION TrStart WAIT_FOR Flag\n"
    "   SEQSTEP StepOne\n"
    "      ACTIVECODE\n"
    "         Total = Total + 1;\n"
    "   SUBSEQTRANSITION TrSub\n"
    "      SEQTRANSITION EnterSub WAIT_FOR True\n"
    "      SEQSTEP InSub\n"
    "   ENDSUBSEQTRANSITION\n"
    "   PARALLELSEQ\n"
    "      SEQSTEP ParA\n"
    "   PARALLELBRANCH\n"
    "      SEQSTEP ParB\n"
    "   ENDPARALLEL\n"
    "   ALTERNATIVESEQ\n"
    "      SEQTRANSITION AltA WAIT_FOR Flag\n"
    "      SEQSTEP AltStepA\n"
    "   ALTERNATIVEBRANCH\n"
    "      SEQTRANSITION AltB WAIT_FOR Flag\n"
    "      SEQSTEP AltStepB\n"
    "   ENDALTERNATIVE\n"
    "   SUBSEQUENCE Work\n"
    "      SEQSTEP WorkStep\n"
    "   ENDSUBSEQUENCE\n"
    "   SUBSEQSTEP Group\n"
    "      SEQSTEP Grouped\n"
    "   ENDSUBSEQSTEP\n"
    "ENDSEQUENCE\n"
    "EQUATIONBLOCK Calc COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "   Total = -Count;\n"
    "   Flag = NOT Flag AND ( Count > 1 ) OR Flag;\n"
    "   Total = IF Flag THEN Count + 1 ELSE Count - 1 ENDIF;\n"
    "   Wrapped(Outer(Flag), Count);\n"
    "   IF Flag THEN\n"
    "      Total = 1;\n"
    "   ELSIF Count > 2 THEN\n"
    "      Total = 2;\n"
    "   ELSE\n"
    "      Total = 3;\n"
    "   ENDIF\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_module_parameters_and_type_instances(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Full.s", _FULL_SOURCE)

    assert main(["query", str(source), "--what", "symbols"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "parameter Setpoint [Child]" in out
    assert "module_instance Inst" in out


def test_every_sfc_construct_is_walked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Full.s", _FULL_SOURCE)

    assert main(["query", str(source), "--what", "symbols"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "step StepOne" in out
    assert "transition TrSub" in out
    assert "step ParA" in out and "step ParB" in out
    assert "step AltStepA" in out and "step AltStepB" in out
    assert "subsequence Work" in out
    assert "substep Group" in out


def test_statements_and_expressions_are_walked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Full.s", _FULL_SOURCE)

    assert main(["query", str(source), "--what", "writers"]) == ExitCode.OK
    out = capsys.readouterr().out
    # Top-level statements and both IfStmt branches.
    assert out.count("writers Total") >= 6

    assert main(["query", str(source), "--what", "references", "--name", "Count"]) == ExitCode.OK
    out = capsys.readouterr().out
    # UnaryOp, BoolOp/Compare, TernaryOp, FuncCall arguments and IfStmt conditions.
    assert out.count("references Count") == 6

    assert main(["query", str(source), "--what", "callers"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "callers Wrapped" in out
    assert "callers Outer" in out


def test_symbols_cover_every_declaration_kind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "symbols"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "module_type Child" in out
    assert "submodule Sub" in out
    assert "variable Flag" in out
    assert "variable Inner [Child]" in out
    assert "step Run" in out
    assert "transition Gate" in out
    assert "datatype Rec" in out
    assert "record_field Field [Rec]" in out


def test_symbol_rows_carry_the_declaration_span(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--name", "Flag", "--json"]) == ExitCode.OK

    rows = json.loads(capsys.readouterr().out)["rows"]
    assert len(rows) == 1
    assert rows[0]["line"] == 22
    assert rows[0]["column"] == 4
    assert rows[0]["start"] is not None
    assert rows[0]["end"] is not None


def test_name_module_and_limit_filters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--name", "inner"]) == ExitCode.OK
    assert "Inner" in capsys.readouterr().out

    assert main(["query", str(source), "--what", "symbols", "--module", "Sub"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "Deep" in out
    assert "Flag" not in out

    assert main(["query", str(source), "--what", "symbols", "--limit", "1"]) == ExitCode.OK
    assert len(capsys.readouterr().out.strip().splitlines()) == 1


def test_sequences_report_the_sfc_structure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "sequences"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "sequences Demo" in out
    assert "4 element(s)" in out


def test_writers_follow_written_module_code_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source_text = (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: Ordered"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   Flag: boolean := False;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK FirstEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      FirstWrite = True;\n"
        "   SEQUENCE Flow COORD 0.0, 1.0 OBJSIZE 1.0, 1.0\n"
        "      SEQINITSTEP Init\n"
        "      ENTERCODE\n"
        "         SecondWrite = Flag;\n"
        "   ENDSEQUENCE\n"
        "   EQUATIONBLOCK SecondEq COORD 0.0, 2.0 OBJSIZE 1.0, 1.0 :\n"
        "      ThirdWrite = False;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    source = write_source(tmp_path, "Ordered.s", source_text)

    assert main(["query", str(source), "--what", "writers", "--json"]) == ExitCode.OK

    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [row["name"] for row in rows] == ["FirstWrite", "SecondWrite", "ThirdWrite"]


def test_symbols_returns_declarations_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--name", "Gate"]) == ExitCode.OK
    assert "transition Gate" in capsys.readouterr().out

    # A name that is both a symbol and a reference produces one declaration row.
    assert main(["query", str(source), "--what", "symbols", "--name", "Flag"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "variable Flag" in out
    assert "references Flag" not in out
    assert "writers Flag" not in out

    assert main(["query", str(source), "--what", "symbols", "--name", "Flag", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert {row["kind"] for row in payload["rows"]} == {"symbols"}


def test_definitions_is_no_longer_a_query_kind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "definitions"]) == ExitCode.USAGE
    assert "invalid choice" in capsys.readouterr().err


def test_references_writers_and_callers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "references", "--name", "Flag"]) == ExitCode.OK
    assert capsys.readouterr().out.count("references Flag") == 3

    assert main(["query", str(source), "--what", "writers", "--name", "Flag"]) == ExitCode.OK
    assert "writers Flag" in capsys.readouterr().out

    assert main(["query", str(source), "--what", "callers"]) == ExitCode.OK
    assert "callers Helper" in capsys.readouterr().out


def test_graph_and_interact_objects(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", _MODULE_SOURCE)

    assert main(["query", str(source), "--what", "graph-objects"]) == ExitCode.OK
    assert "graph-objects TextObject (layer 3) [Child]" in capsys.readouterr().out

    assert main(["query", str(source), "--what", "interact-objects"]) == ExitCode.OK
    assert "interact-objects ComBut_ [Child]" in capsys.readouterr().out

    assert main(["query", str(source), "--what", "interact-objects", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    row = next(row for row in payload["rows"] if row["kind"] == "interact-objects")
    assert row["line"] is not None


_ANNOTATION_TAIL_SOURCE = (
    '"Syntax version 2.23, date: 2026-11-04-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-11-04-00:00:00.000, name: AnnotationTails"\n'
    "BasePicture Invocation ( 0.0 : (HeaderCoord) , 0.0 , 0.0 , 1.0 , 1.0 Enable_ = True : (HeaderFlag) ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "   Count: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "GraphObjects :\n"
    '   TextObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) "Count" VarName\n'
    "      OutlineColour : Colour0 = 1 : (Flag)\n"
    "   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
    "      Enable_ = True : (Flag)\n"
    "InteractObjects :\n"
    "   TextBox_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
    "      Int_Value\n"
    '      Enable_ = True : InVar_ "ToggleBit"\n'
    '      IntObjPickButton = "PickVar" VarName\n'
    '      Value = 0 : InVar_ LitString "QuotedAssign"\n'
    "      Value2 = 0 : InVar_ 1\n"
    "      Value3 = 0 : (Flag)\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_references_include_annotation_tails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "AnnotationTails.s", _ANNOTATION_TAIL_SOURCE)

    assert main(["query", str(source), "--what", "references"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert "references HeaderCoord" in out
    assert "references HeaderFlag" in out
    assert "references Count" in out
    assert "references PickVar" in out
    assert "references ToggleBit (unresolved)" in out
    # A LitString tail is a quoted symbol, not a variable path.
    assert "QuotedAssign" not in out
    # The colour tail is also in the flat tails list; the walker must emit it once.
    assert out.count("references Flag") == 3


def test_json_and_jsonl_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", VALID_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "sattline.v1.query"
    assert payload["file"] == str(source)
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    assert any(row["name"] == "Init" and row["kind"] == "symbols" for row in payload["rows"])

    assert main(["query", str(source), "--what", "symbols", "--jsonl"]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert lines and json.loads(lines[0])["kind"] == "symbols"


_FOLDED_NAME_SOURCE = VALID_SOURCE.replace(
    "   Flag: boolean := False;\n",
    "   Straße: boolean := False;\n   STRASSE: integer := 0;\n",
)


def test_name_filter_uses_the_language_fold_not_unicode_casefold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``Straße`` and ``STRASSE`` are two identifiers, not one casefold key."""
    source = write_source(tmp_path, "Folded.s", _FOLDED_NAME_SOURCE)

    assert main(["query", str(source), "--what", "symbols", "--name", "Straße", "--json"]) == ExitCode.OK
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [row["name"] for row in rows] == ["Straße"]

    assert main(["query", str(source), "--what", "symbols", "--name", "STRASSE", "--json"]) == ExitCode.OK
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [row["name"] for row in rows] == ["STRASSE"]


def test_query_failure_jsonl_streams_the_finding_then_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)

    assert main(["query", str(source), "--jsonl"]) == ExitCode.FINDINGS

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2
    [finding, summary] = (json.loads(line) for line in lines)
    assert finding["rule"] == "PARSE_ERROR"
    assert (finding["line"], finding["column"]) == (7, 21)
    assert finding["source_line"] == "ENDDEF (*BasePicture*)"
    assert summary == {
        "schema": "sattline.v1.query",
        "summary": True,
        "counts": {"error": 1},
    }


def test_no_match_is_a_consistent_empty_success(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Query.s", VALID_SOURCE)

    assert main(["query", str(source), "--what", "references", "--name", "Nowhere"]) == ExitCode.OK
    assert capsys.readouterr().out == ""

    assert main(["query", str(source), "--what", "references", "--name", "Nowhere", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["findings"] == []
    assert payload["rows"] == []


def test_paths_absolute_applies_to_the_document_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_source(tmp_path, "Query.s", VALID_SOURCE)
    monkeypatch.chdir(tmp_path)

    assert main(["query", "Query.s", "--what", "symbols", "--json", "--paths", "absolute"]) == ExitCode.OK

    payload = json.loads(capsys.readouterr().out)
    assert payload["file"] == str((tmp_path / "Query.s").resolve())


def test_query_on_a_broken_source_reports_the_parse_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)

    assert main(["query", str(source), "--what", "symbols"]) == ExitCode.FINDINGS
    assert "unexpected end of file" in capsys.readouterr().out


def test_companions_and_bad_limits_are_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    companion = tmp_path / "M.y"
    companion.write_text("", encoding="utf-8")
    assert main(["query", str(companion)]) == ExitCode.USAGE
    assert "graphics companion" in capsys.readouterr().err

    source = write_source(tmp_path, "Query.s", VALID_SOURCE)
    assert main(["query", str(source), "--limit", "0"]) == ExitCode.USAGE
    assert "must be 1 or greater" in capsys.readouterr().err

    assert main(["query", str(source), "--limit", "lots"]) == ExitCode.USAGE
    assert "expected an integer" in capsys.readouterr().err
