"""``sattline_parser.review``: source-preserving compact review rows."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from sattline_parser.api import PARSE_FAILURES, parse_source_text
from sattline_parser.ast import IntLiteral, Variable
from sattline_parser.module_selectors import parse_module_selector
from sattline_parser.review import (
    ReviewDocument,
    ReviewFilterError,
    ReviewRow,
    ReviewText,
    _in_line_range,
    _is_literal_row,
    _literal_rows,
    _row_matches_module,
    review_source_file,
    review_source_picture,
    review_source_text,
)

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

_REVIEW_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: ReviewSample"\n'
    "(* Review description comment *)\n"
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Big: integer := 2147483648;\n"
    "   Huge: real := 1.0E+300;\n"
    "   Flag: boolean := False;\n"
    "   Count: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "TYPEDEFINITIONS\n"
    "   Child = MODULEDEFINITION DateCode_ 2\n"
    "   LOCALVARIABLES\n"
    "      InnerValue: integer := 0;\n"
    "   SUBMODULES\n"
    "      Deep Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 3\n"
    "      ModuleDef\n"
    "      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "      ModuleCode\n"
    "      EQUATIONBLOCK DeepEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "         InnerValue = 1;\n"
    "      ENDDEF (*Deep*);\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ModuleCode\n"
    "   EQUATIONBLOCK ChildEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      (* Child equation comment *)\n"
    "      InnerValue = 999999999999;\n"
    "   ENDDEF (*Child*);\n"
    "SUBMODULES\n"
    "   Inst Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : Child ;\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK FirstEq COORD 0.0, 0.0 OBJSIZE 1.0, 0.5 :\n"
    "      (* first equation comment *)\n"
    "      Big = 2147483648;\n"
    "      Flag = NOT Flag AND ( Count > 1 );\n"
    "   SEQUENCE Flow (SeqControl, SeqTimer) COORD 0.0, 0.5 OBJSIZE 1.0, 0.5\n"
    "      (* sequence comment *)\n"
    "      SEQINITSTEP Init\n"
    "         ENTERCODE\n"
    "            (* enter comment *)\n"
    "            Count = 0;\n"
    "      SEQTRANSITION Start WAIT_FOR Flag\n"
    "      SEQSTEP Run\n"
    "         ACTIVECODE\n"
    "            Count = Count + 1;\n"
    "      SEQTRANSITION Done WAIT_FOR Count >= 10\n"
    "   ENDSEQUENCE\n"
    "   EQUATIONBLOCK LastEq COORD 0.0, 0.0 OBJSIZE 1.0, 0.5 :\n"
    "      Huge = 1.0E+300;\n"
    "ENDDEF (*ReviewSample*);\n"
)

_ALL_FORMS_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: AllForms"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "   Count: integer := 0;\n"
    "   Total: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "SUBMODULES\n"
    "   FrameChild Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 2 (Frame_Module)\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ENDDEF (*FrameChild*);\n"
    "ModuleCode\n"
    "   SEQUENCE Forms (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
    "      (* forms comment *)\n"
    "      SUBSEQUENCE Sub\n"
    "         SEQSTEP SubStep\n"
    "      ENDSUBSEQUENCE\n"
    "      SUBSEQSTEP Group\n"
    "         SEQSTEP Grouped\n"
    "      ENDSUBSEQSTEP\n"
    "      SUBSEQTRANSITION TrSub\n"
    "         SEQTRANSITION EnterSub WAIT_FOR True\n"
    "         SEQSTEP InSub\n"
    "      ENDSUBSEQTRANSITION\n"
    "      PARALLELSEQ\n"
    "         SEQSTEP ParA\n"
    "      PARALLELBRANCH\n"
    "         SEQSTEP ParB\n"
    "      ENDPARALLEL\n"
    "      ALTERNATIVESEQ\n"
    "         SEQTRANSITION AltA WAIT_FOR Flag\n"
    "         SEQSTEP AltStepA\n"
    "      ALTERNATIVEBRANCH\n"
    "         SEQTRANSITION AltB WAIT_FOR Flag\n"
    "         SEQSTEP AltStepB\n"
    "      ENDALTERNATIVE\n"
    "      SEQTRANSITION NoGuard\n"
    "      SEQTRANSITION ForkTr WAIT_FOR Flag\n"
    "         SEQFORK Done SEQBREAK\n"
    "      SEQSTEP Done\n"
    "   ENDSEQUENCE\n"
    "   EQUATIONBLOCK FormsEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      Total = -Count;\n"
    "      Total = NOT Flag AND ( Count > 1 ) OR Flag;\n"
    "      Total = IF Flag THEN Count + 1 ELSE Count - 1 ENDIF;\n"
    "      Helper(Outer(Flag), Count);\n"
    "      IF Flag THEN\n"
    "         Total = 1;\n"
    "      ELSIF Count > 2 THEN\n"
    "         Total = 2;\n"
    "      ELSE\n"
    "         Total = 3;\n"
    "      ENDIF\n"
    "ENDDEF (*AllForms*);\n"
)

_COMPRESSED_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 C"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Compact"\n'
    "BasePicture #6? ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) #8= #71 DateCode_ 1\n"
    "#7<\n"
    "   Value: integer := 3000000000;\n"
    "#6>\n"
    "#65 = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "#84\n"
    "   #20 Calc #88 0.0, 0.0 #89 1.0, 1.0 :\n"
    "      Value = 3000000000;\n"
    "#85 (*Compact*);\n"
)

_CODED_TEXT = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: CodedSample"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK CodedEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      Value = 1;\n"
    "ENDDEF (*CodedSample*);\n"
)

_QUOTED_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Quoted"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "   'Quoted Name': integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK QuotedEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      'Quoted Name' = 'Quoted Name' + 1;\n"
    "ENDDEF (*Quoted*);\n"
)

_BARE_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Bare"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK Empty :\n"
    "   EQUATIONS Layer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2 :\n"
    "      X = 1;\n"
    "ENDDEF (*Bare*);\n"
)

_BROKEN_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Broken"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*Broken*)\n"
)

_CODED_HEADER = b"\x80 3.1\r\n"
_CODED_BLOCK_BYTES = 100


def _encode_coded(text: str) -> bytes:
    payload = bytearray()
    block = bytearray()
    for key_index, character in enumerate(text):
        key = (7 * key_index + 8) % 128
        block.append(((ord(character) & 0x7F) ^ key) | 0x80)
        if len(block) == _CODED_BLOCK_BYTES:
            payload.extend(block + b"\r\n")
            block.clear()
    block.extend(b"\x01" * (_CODED_BLOCK_BYTES - len(block)))
    payload.extend(block + b"\r\n")
    return _CODED_HEADER + bytes(payload)


def _assert_slices(rows: tuple[ReviewRow, ...], source: str) -> None:
    for row in rows:
        if row.start is not None and row.end is not None:
            assert row.source == source[row.start : row.end]


def test_review_rows_carry_exact_source_slices_and_all_fields() -> None:
    document = review_source_text(_REVIEW_SOURCE, name="Review.s")

    assert isinstance(document, ReviewDocument)
    assert document.name == "Review.s"
    assert document.encoding == "plain"
    assert document.program == "ReviewSample"
    _assert_slices(document.rows, _REVIEW_SOURCE)

    payload = document.to_json()
    assert set(payload) == {"file", "encoding", "program", "rows"}
    assert payload["file"] == "Review.s"
    for row in document.rows:
        assert set(row.to_json()) == _ROW_KEYS
    assert all(row.detail is None or isinstance(row.detail, Mapping) for row in document.rows)


def test_review_covers_nested_modules_equations_sequences_steps_and_transitions() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows

    modules = [(row.module_path, row.name) for row in rows if row.kind == "module"]
    assert modules == [(None, "BasePicture"), ("Child", "Child"), ("Child/Deep", "Deep")]
    equations = [(row.module_path, row.name) for row in rows if row.kind == "equation"]
    assert equations == [
        ("Child/Deep", "DeepEq"),
        ("Child", "ChildEq"),
        (None, "FirstEq"),
        (None, "LastEq"),
    ]
    sequence = next(row for row in rows if row.kind == "sequence")
    assert sequence.module_path is None
    assert sequence.name == "Flow"
    assert sequence.detail is not None
    assert sequence.detail["sequence_type"] == "SEQUENCE"
    assert sequence.detail["seq_options"] == ["SeqControl", "SeqTimer"]
    assert sequence.detail["seqcontrol"] is True
    assert sequence.detail["seqtimer"] is True
    assert sequence.detail["item_order"] == ["comment", "step", "transition", "step", "transition"]

    steps = [row.name for row in rows if row.kind == "step"]
    transitions = [row.name for row in rows if row.kind == "transition"]
    assert steps == ["Init", "Run"]
    assert transitions == ["Start", "Done"]
    init = next(row for row in rows if row.kind == "step" and row.name == "Init")
    assert init.detail is not None
    assert init.detail["step_kind"] == "init"
    assert init.detail["code_blocks"] == {
        "enter": {"count": 2, "order": ["comment", "assignment"]},
        "active": {"count": 0, "order": []},
        "exit": {"count": 0, "order": []},
    }
    instance = next(row for row in rows if row.kind == "module_instance")
    assert instance.module_path is None
    assert instance.name == "Inst"
    assert instance.detail is not None
    assert instance.detail["moduletype_name"] == "Child"


def test_review_exposes_empty_unknown_fields_explicitly() -> None:
    rows = review_source_text(_BARE_SOURCE).rows
    equations = [row for row in rows if row.kind == "equation"]

    empty, layered = equations
    assert empty.detail is not None
    assert empty.detail["equation_kind"] == "equationblock"
    assert empty.detail["description"] is None
    assert empty.detail["position"] is None
    assert empty.detail["size"] is None
    assert empty.detail["layer"] is None
    assert empty.detail["empty"] is True
    assert empty.detail["statement_count"] == 0
    assert empty.detail["item_order"] == []
    assert layered.detail is not None
    assert layered.detail["equation_kind"] == "equations"
    assert layered.detail["position"] == [0.0, 0.0]
    assert layered.detail["size"] == [1.0, 1.0]
    assert layered.detail["layer"] == 2
    assert layered.detail["empty"] is False


def test_review_preserves_literal_written_and_clamped_metadata() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows
    literals = [row for row in rows if row.kind == "expression" and row.written is not None]

    by_written: dict[str, list[ReviewRow]] = {}
    for row in literals:
        assert row.written is not None
        by_written.setdefault(row.written, []).append(row)
    integer = by_written["2147483648"][0]
    assert integer.clamped is True
    assert integer.source == "2147483648"
    assert integer.detail is not None
    assert integer.detail["expression_kind"] == "integer"
    assert integer.detail["literal_type"] == "IntLiteral"
    assert integer.detail["value"] == 2147483647

    real = by_written["1.0E+300"][0]
    assert real.clamped is True
    assert real.source == "1.0E+300"
    assert real.detail is not None
    assert real.detail["expression_kind"] == "real"
    assert real.detail["literal_type"] == "FloatLiteral"
    assert real.detail["value"] == pytest.approx(1.7014117e38)

    small = by_written["1"][0]
    assert small.clamped is False
    assert small.detail is not None
    assert small.detail["value"] == 1

    nested = next(row for row in literals if row.source == "999999999999")
    assert nested.module_path == "Child"
    assert nested.clamped is True
    assert nested.detail is not None
    assert nested.detail["value"] == 2147483647


def test_review_records_comments_and_attaches_them_to_owning_rows() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows
    comments = [row for row in rows if row.kind == "comment"]

    comment_sources = [row.source for row in comments]
    assert "(* Review description comment *)" in comment_sources
    assert "(* first equation comment *)" in comment_sources
    assert "(* sequence comment *)" in comment_sources
    assert "(* enter comment *)" in comment_sources
    assert "(* Child equation comment *)" in comment_sources
    assert "(*ReviewSample*)" in comment_sources
    assert all(row.comments == (row.source,) for row in comments)
    assert all(row.line is not None and row.column is not None for row in comments)

    first_equation = next(row for row in rows if row.kind == "equation" and row.name == "FirstEq")
    assert first_equation.comments == ("(* first equation comment *)",)
    sequence = next(row for row in rows if row.kind == "sequence")
    assert sequence.comments == ("(* sequence comment *)", "(* enter comment *)")
    init = next(row for row in rows if row.kind == "step" and row.name == "Init")
    assert init.comments == ("(* enter comment *)",)
    root = next(row for row in rows if row.kind == "module" and row.module_path is None)
    assert root.comments == ("(* Review description comment *)", "(*ReviewSample*)")


def test_review_covers_expressions_and_statements() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows

    statements = [row for row in rows if row.kind == "statement"]
    flag_statement = next(row for row in statements if row.name == "Flag")
    assert flag_statement.source == "Flag = NOT Flag AND ( Count > 1 )"
    assert flag_statement.detail is not None
    assert flag_statement.detail["statement_kind"] == "assignment"
    assert flag_statement.detail["target"] == "Flag"
    assert flag_statement.detail["value_kind"] == "bool_op"

    expression_kinds = {
        row.detail["expression_kind"] for row in rows if row.kind == "expression" and row.detail is not None
    }
    assert {"var_ref", "bool_op", "not_op", "compare", "bin_op", "integer", "real"} <= expression_kinds
    compare = next(
        row
        for row in rows
        if row.kind == "expression" and row.detail is not None and row.detail["expression_kind"] == "compare"
    )
    assert compare.name == ">"
    assert compare.source == "Count > 1"
    assert compare.detail is not None
    assert compare.detail["left_kind"] == "var_ref"
    assert compare.detail["right_kind"] == "integer"


def test_review_covers_every_expression_statement_and_sfc_form() -> None:
    document = review_source_text(_ALL_FORMS_SOURCE)
    _assert_slices(document.rows, _ALL_FORMS_SOURCE)

    frame = next(row for row in document.rows if row.kind == "module" and row.name == "FrameChild")
    assert frame.module_path == "FrameChild"
    assert frame.detail is not None
    assert frame.detail["module_kind"] == "frame"
    sequence = next(row for row in document.rows if row.kind == "sequence")
    assert sequence.detail is not None
    assert sequence.detail["item_order"] == [
        "comment",
        "sequence",
        "substep",
        "subtransition",
        "parallel",
        "alternative",
        "transition",
        "transition",
        "step",
    ]
    expression_kinds = {
        row.detail["expression_kind"] for row in document.rows if row.kind == "expression" and row.detail is not None
    }
    assert {"unary_op", "not_op", "bool_op", "compare", "bin_op", "func_call", "ternary_op"} <= expression_kinds
    statement_kinds = {
        row.detail["statement_kind"] for row in document.rows if row.kind == "statement" and row.detail is not None
    }
    assert statement_kinds == {"assignment", "func_call_stmt", "if_stmt"}

    transitions = [row for row in document.rows if row.kind == "transition"]
    subtransition = next(row for row in transitions if row.name == "TrSub")
    assert subtransition.detail is not None
    assert subtransition.detail["transition_kind"] == "subtransition"
    assert subtransition.detail["body_order"] == ["transition", "step"]
    no_guard = next(row for row in transitions if row.name == "NoGuard")
    assert no_guard.detail is not None
    assert no_guard.detail["has_condition"] is False
    assert no_guard.detail["condition_kind"] is None
    forked = next(row for row in transitions if row.name == "ForkTr")
    assert forked.detail is not None
    assert forked.detail["has_fork"] is True
    assert forked.detail["fork"] == {"targets": ["Done"], "has_break": True}

    subsequences = [row for row in document.rows if row.kind == "subsequence"]
    substeps = [row for row in document.rows if row.kind == "substep"]
    assert [row.name for row in subsequences] == ["Sub"]
    assert [row.name for row in substeps] == ["Group"]


def test_review_preserves_quoted_identifier_spelling() -> None:
    rows = review_source_text(_QUOTED_SOURCE).rows
    references = [
        row
        for row in rows
        if row.kind == "expression"
        and row.detail is not None
        and row.detail["expression_kind"] == "var_ref"
        and row.name == "'Quoted Name'"
    ]
    assert references
    reference = references[0]
    assert reference.source == "'Quoted Name'"
    assert reference.detail is not None
    assert reference.detail["state"] is None
    assert reference.detail["segments"] == [{"spelling": "'Quoted Name'", "quoted": True, "content": "Quoted Name"}]
    statement = next(
        row for row in rows if row.kind == "statement" and row.source and row.source.startswith("'Quoted Name' =")
    )
    assert statement.source == "'Quoted Name' = 'Quoted Name' + 1"


def test_review_records_varref_state_and_expression_variants() -> None:
    source = _REVIEW_SOURCE.replace("Count = Count + 1;", "Count = Count:Old + 1;")
    rows = review_source_text(source).rows
    stateful = [
        row
        for row in rows
        if row.kind == "expression"
        and row.name == "Count"
        and row.detail is not None
        and row.detail.get("state") == "old"
    ]
    assert stateful
    assert stateful[0].source == "Count:Old"


def test_review_module_selector_keeps_quoted_module_name_with_slash() -> None:
    source = _REVIEW_SOURCE.replace("   Child = MODULEDEFINITION", "   'Child/One' = MODULEDEFINITION")

    by_name = review_source_text(source, module="'Child/One'")
    assert by_name.rows
    _assert_slices(by_name.rows, source)
    assert {row.module_path for row in by_name.rows} == {"'Child/One'", "'Child/One'/Deep"}
    assert any(
        row.kind == "module" and row.module_path == "'Child/One'" and row.name == "'Child/One'" for row in by_name.rows
    )

    by_prefix = review_source_text(source, module="'child/one'//Deep")
    assert {row.module_path for row in by_prefix.rows} == {"'Child/One'/Deep"}
    assert any(row.kind == "module" and row.name == "Deep" for row in by_prefix.rows)


def test_review_source_text_strips_leading_bom_before_slicing() -> None:
    source = "\ufeff" + _QUOTED_SOURCE
    document = review_source_text(source)
    _assert_slices(document.rows, _QUOTED_SOURCE)
    assert document.encoding == "plain"


def test_review_module_and_limit_filters() -> None:
    document = review_source_text(_REVIEW_SOURCE, module="child", limit=4)
    assert len(document.rows) == 4
    assert all(row.module_path is not None and row.module_path.startswith("Child") for row in document.rows)

    deeper = review_source_text(_REVIEW_SOURCE, module="Child//Deep")
    assert deeper.rows
    assert all(row.module_path == "Child/Deep" for row in deeper.rows)

    by_type = review_source_text(_REVIEW_SOURCE, module="Child").rows
    assert any(row.kind == "module_instance" and row.name == "Inst" for row in by_type)
    assert all(
        (row.module_path is not None and row.module_path.startswith("Child"))
        or (row.kind == "module_instance" and row.detail is not None and row.detail["moduletype_name"] == "Child")
        for row in by_type
    )

    with pytest.raises(ReviewFilterError, match="requires a path"):
        review_source_text(_REVIEW_SOURCE, module="")
    with pytest.raises(ReviewFilterError, match="matched no rows"):
        review_source_text(_REVIEW_SOURCE, module="Absent")
    with pytest.raises(ReviewFilterError, match="matched no rows"):
        review_source_text(_REVIEW_SOURCE, module="Child/Deep/Absent")
    with pytest.raises(ValueError, match="limit must be 1 or greater"):
        review_source_text(_REVIEW_SOURCE, limit=0)


def test_review_rows_are_in_deterministic_source_order() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows

    assert all(row.start is not None and row.line is not None and row.column is not None for row in rows)
    keys = [(row.start, row.line, row.column) for row in rows]
    assert keys == sorted(keys)
    assert rows[0].kind == "comment"
    assert rows[0].line == 4
    assert rows[0].source == "(* Review description comment *)"
    assert rows[1].kind == "module"
    assert rows[1].line == 5

    same_start = [row for row in rows if row.start == 802]
    assert [(row.kind, row.name) for row in same_start] == [
        ("statement", "InnerValue"),
        ("expression", "InnerValue"),
    ]


def test_review_module_slices_keep_exact_overlaps_with_comment_rows() -> None:
    rows = review_source_text(_REVIEW_SOURCE).rows
    child = next(row for row in rows if row.kind == "module" and row.module_path == "Child")
    root = next(row for row in rows if row.kind == "module" and row.module_path is None)
    assert child.start is not None and child.end is not None

    _assert_slices(rows, _REVIEW_SOURCE)
    assert root.detail is not None and root.detail["span_scope"] == "header"
    assert root.source == "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )"
    assert child.detail is not None and child.detail["span_scope"] == "definition"
    assert child.source is not None
    assert child.source == _REVIEW_SOURCE[child.start : child.end]
    assert "(* Child equation comment *)" in child.source
    assert "(*Deep*)" in child.source
    assert "(*Child*)" in child.source
    comments = [row for row in rows if row.kind == "comment"]
    assert any(row.source == "(*Child*)" for row in comments)
    assert any(row.source is not None and row.source == "(*Deep*)" and row.source in child.source for row in comments)


def test_review_kind_filters_accept_aliases_commas_and_repetition() -> None:
    modules_and_equations = review_source_text(_REVIEW_SOURCE, kinds="modules,equations").rows
    assert {row.kind for row in modules_and_equations} == {"module", "equation"}
    repeated = review_source_text(_REVIEW_SOURCE, kinds=["module", "equation"]).rows
    assert [(row.kind, row.module_path, row.name) for row in modules_and_equations] == [
        (row.kind, row.module_path, row.name) for row in repeated
    ]

    literals = review_source_text(_REVIEW_SOURCE, kinds=["literals"]).rows
    assert literals
    assert all(row.kind == "expression" and _is_literal_row(row) for row in literals)
    expressions = review_source_text(_REVIEW_SOURCE, kinds="expression").rows
    assert {row.kind for row in expressions} == {"expression"}
    assert len(expressions) > len(literals)

    instances = review_source_text(_REVIEW_SOURCE, kinds="instances").rows
    assert [(row.kind, row.name) for row in instances] == [("module_instance", "Inst")]

    comments = review_source_text(_REVIEW_SOURCE, kinds=["comments"]).rows
    assert comments and all(row.kind == "comment" for row in comments)

    outline_subset = review_source_text(_REVIEW_SOURCE, kinds="equations").rows
    assert {row.kind for row in outline_subset} == {"equation"}

    with pytest.raises(ReviewFilterError, match="requires a non-empty kind"):
        review_source_text(_REVIEW_SOURCE, kinds=",")
    with pytest.raises(ReviewFilterError, match="requires at least one kind"):
        review_source_text(_REVIEW_SOURCE, kinds=[])
    with pytest.raises(ReviewFilterError, match="unknown review kind 'widget'"):
        review_source_text(_REVIEW_SOURCE, kinds="widget")
    with pytest.raises(ReviewFilterError, match="unknown review kind 'widgets'"):
        review_source_text(_REVIEW_SOURCE, kinds="widgets")


def test_review_no_comments_no_literals_and_outline_filters() -> None:
    without_comments = review_source_text(_REVIEW_SOURCE, include_comments=False).rows
    assert all(row.kind != "comment" for row in without_comments)
    assert any(row.kind == "module" for row in without_comments)

    without_literals = review_source_text(_REVIEW_SOURCE, include_literals=False).rows
    assert all(not _is_literal_row(row) for row in without_literals)
    assert any(row.kind == "expression" and not _is_literal_row(row) for row in without_literals)

    outline = review_source_text(_REVIEW_SOURCE, outline=True).rows
    assert {row.kind for row in outline} == {"module", "equation", "sequence", "step", "transition"}
    assert [row.name for row in outline if row.kind == "module"] == ["BasePicture", "Child", "Deep"]

    outline_equations = review_source_text(_REVIEW_SOURCE, outline=True, kinds="equations").rows
    assert {row.kind for row in outline_equations} == {"equation"}
    empty = review_source_text(_REVIEW_SOURCE, outline=True, kinds="literal")
    assert empty.rows == ()


def test_review_line_range_filters_and_validation() -> None:
    both = review_source_text(_REVIEW_SOURCE, start_line=41, end_line=44).rows
    assert [row.line for row in both] == [41, 43, 44, 44, 44]
    assert {row.kind for row in both} == {"step", "comment", "statement", "expression"}

    from_line = review_source_text(_REVIEW_SOURCE, start_line=50).rows
    assert from_line and all(row.line is not None and row.line >= 50 for row in from_line)
    to_line = review_source_text(_REVIEW_SOURCE, end_line=5).rows
    assert [row.line for row in to_line] == [4, 5]

    single = review_source_text(_REVIEW_SOURCE, start_line=4, end_line=4).rows
    assert [(row.kind, row.line) for row in single] == [("comment", 4)]

    with pytest.raises(ReviewFilterError, match="start line must be 1 or greater"):
        review_source_text(_REVIEW_SOURCE, start_line=0)
    with pytest.raises(ReviewFilterError, match="end line must be 1 or greater"):
        review_source_text(_REVIEW_SOURCE, end_line=0)
    with pytest.raises(ReviewFilterError, match="line range start 9 exceeds end 4"):
        review_source_text(_REVIEW_SOURCE, start_line=9, end_line=4)


def test_review_filter_helpers_handle_rows_without_lines_or_details() -> None:
    row = ReviewRow(
        kind="expression",
        module_path=None,
        name=None,
        line=None,
        column=None,
        start=None,
        end=None,
        source=None,
        written=None,
        clamped=None,
        comments=(),
        detail=None,
    )
    assert _in_line_range(row, start_line=1, end_line=2) is False
    assert _is_literal_row(row) is False
    assert _row_matches_module(row, parse_module_selector("MODULE")) is False
    assert (
        _row_matches_module(
            ReviewRow(
                kind="module_instance",
                module_path=None,
                name="Inst",
                line=1,
                column=1,
                start=0,
                end=1,
                source="x",
                written=None,
                clamped=None,
                comments=(),
                detail={},
            ),
            parse_module_selector("CHILD"),
        )
        is False
    )
    assert (
        _is_literal_row(
            ReviewRow(
                kind="expression",
                module_path=None,
                name="1",
                line=1,
                column=1,
                start=0,
                end=1,
                source="1",
                written="1",
                clamped=False,
                comments=(),
                detail={"literal_type": "IntLiteral"},
            )
        )
        is True
    )


def test_review_compressed_source_slices_the_original_marker_text() -> None:
    document = review_source_text(_COMPRESSED_SOURCE)

    assert document.encoding == "compressed"
    assert document.program == "Compact"
    _assert_slices(document.rows, _COMPRESSED_SOURCE)
    equation = next(row for row in document.rows if row.kind == "equation")
    assert equation.source is not None
    assert "#20 Calc" in equation.source
    assert equation.source.lstrip().startswith("#20 Calc")
    assert "EQUATIONBLOCK" not in equation.source
    literal = next(row for row in document.rows if row.written == "3000000000")
    assert literal.clamped is True
    assert literal.detail is not None
    assert literal.detail["value"] == 2147483647


def test_review_plain_and_coded_files_use_the_decoded_text_for_slices(tmp_path: Path) -> None:
    plain_path = tmp_path / "Plain.s"
    plain_path.write_bytes(_QUOTED_SOURCE.encode("cp1252"))
    plain = review_source_file(plain_path)
    assert plain.encoding == "plain"
    assert plain.program == "Quoted"
    assert plain.name == str(plain_path)
    _assert_slices(plain.rows, _QUOTED_SOURCE)

    coded_path = tmp_path / "Coded.x"
    coded_path.write_bytes(_encode_coded(_CODED_TEXT))
    coded = review_source_file(coded_path)
    assert coded.encoding == "coded"
    assert coded.program == "CodedSample"
    _assert_slices(coded.rows, _CODED_TEXT)
    equation = next(row for row in coded.rows if row.kind == "equation")
    assert equation.source is not None
    assert equation.source.startswith("EQUATIONBLOCK CodedEq")

    marked_path = tmp_path / "Marked.x"
    marked_path.write_bytes(b"\xef\xbb\xbf" + _encode_coded(_CODED_TEXT))
    marked = review_source_file(marked_path)
    assert marked.encoding == "coded"
    _assert_slices(marked.rows, _CODED_TEXT)


@pytest.mark.parametrize(
    ("source", "coded"),
    [
        (_REVIEW_SOURCE, False),
        (_COMPRESSED_SOURCE, False),
        (_CODED_TEXT, True),
    ],
)
def test_review_source_picture_matches_review_source_text(source: str, coded: bool) -> None:
    picture = parse_source_text(source, log_failures=False)
    expected = review_source_text(source, name="Sample.s", coded=coded)
    actual = review_source_picture(picture, source, name="Sample.s", coded=coded)
    assert actual.to_json() == expected.to_json()
    assert actual.to_text() == expected.to_text()


def test_review_source_picture_applies_the_same_filters() -> None:
    picture = parse_source_text(_REVIEW_SOURCE, log_failures=False)
    expected = review_source_text(
        _REVIEW_SOURCE,
        name="Sample.s",
        module="Child",
        kinds="comments,equations",
        start_line=4,
        limit=3,
    )
    actual = review_source_picture(
        picture,
        _REVIEW_SOURCE,
        name="Sample.s",
        module="Child",
        kinds="comments,equations",
        start_line=4,
        limit=3,
    )
    assert actual.to_json() == expected.to_json()
    assert actual.to_text() == expected.to_text()


def test_review_source_picture_does_not_parse_again(monkeypatch: pytest.MonkeyPatch) -> None:
    picture = parse_source_text(_REVIEW_SOURCE, log_failures=False)

    def fail_parse(*args: object, **kwargs: object) -> object:
        raise AssertionError("review_source_picture must not parse")

    monkeypatch.setattr("sattline_parser.review.parse_source_text", fail_parse)
    document = review_source_picture(picture, _REVIEW_SOURCE)
    assert document.program == "ReviewSample"
    assert document.rows


def test_review_text_value_model_and_decoding_metadata() -> None:
    source = ReviewText.from_bytes(_QUOTED_SOURCE.encode("cp1252"), name="Quoted.s")
    assert source.name == "Quoted.s"
    assert source.text == _QUOTED_SOURCE
    assert source.encoding == "plain"
    assert source.coded is False
    assert source.original_length == len(_QUOTED_SOURCE.encode("cp1252"))

    compressed = ReviewText.from_bytes(_COMPRESSED_SOURCE.encode("cp1252"), name="Compact.s")
    assert compressed.encoding == "compressed"
    assert compressed.coded is False


def test_review_text_output_shows_path_label_span_and_slice() -> None:
    document = review_source_text(_REVIEW_SOURCE)
    lines = document.to_text().splitlines()
    assert len(lines) == len(document.rows)
    assert any(line.startswith("Child equation FirstEq") or line.startswith("Child equation ChildEq") for line in lines)
    equation_line = next(line for line in lines if " equation ChildEq " in line)
    assert "EQUATIONBLOCK ChildEq" in equation_line
    assert "written=" in next(line for line in lines if " written=2147483648" in line)
    assert "clamped" in next(line for line in lines if " clamped" in line)

    none_row = ReviewRow(
        kind="expression",
        module_path=None,
        name=None,
        line=None,
        column=None,
        start=None,
        end=None,
        source=None,
        written=None,
        clamped=None,
        comments=(),
        detail=None,
    )
    assert none_row.to_text() == "- expression - [-]"


def test_review_row_detail_is_read_only_and_returns_copies() -> None:
    original_values = [1, 2]
    detail: dict[str, object] = {"values": original_values, "nested": {"flag": True}}
    row = ReviewRow(
        kind="expression",
        module_path=None,
        name=None,
        line=None,
        column=None,
        start=None,
        end=None,
        source=None,
        written=None,
        clamped=None,
        comments=(),
        detail=detail,
    )
    original_values.append(3)
    assert row.detail is not None
    assert len(row.detail) == 2
    assert repr(row.detail).startswith("FrozenDetail(")
    values = row.detail["values"]
    assert isinstance(values, list)
    assert values == [1, 2]
    assert values is not row.detail["values"]

    payload_detail = row.to_json()["detail"]
    assert isinstance(payload_detail, dict)
    assert payload_detail == {"values": [1, 2], "nested": {"flag": True}}
    assert payload_detail is not row.detail


def test_review_literal_without_a_span_keeps_the_unknown_fields_explicit() -> None:
    variable = Variable(name="Value", datatype="integer", init_value=IntLiteral(7))
    rows = _literal_rows(variable, module_path=None, source_text="")

    assert len(rows) == 1
    row = rows[0]
    assert row.written is None
    assert row.clamped is False
    assert row.line is None
    assert row.column is None
    assert row.start is None
    assert row.end is None
    assert row.source is None
    assert row.name == "7"
    assert row.detail is not None
    assert row.detail["value"] == 7


def test_review_failures_propagate_the_parse_failure_contract(tmp_path: Path) -> None:
    with pytest.raises(PARSE_FAILURES):
        review_source_text(_BROKEN_SOURCE, log_failures=False)
    with pytest.raises(PARSE_FAILURES):
        review_source_file(tmp_path / "Absent.s")

    broken = tmp_path / "Broken.s"
    broken.write_bytes(_BROKEN_SOURCE.encode("cp1252"))
    with pytest.raises(PARSE_FAILURES):
        review_source_file(broken, log_failures=False)
