"""Focused regressions for parser and validation remediation items."""

from __future__ import annotations

import pytest
from lark.exceptions import UnexpectedEOF

from sattline_parser.api import parse_and_validate, parse_source_text
from sattline_parser.errors import describe_parse_error
from sattline_parser.formatting import format_module, format_source
from sattline_parser.formatting.source import UnsupportedFormattingError
from sattline_parser.models.ast_model import InteractObject, ModuleDef, ScalarDatatype
from sattline_parser.models.clauses import ColourSpec, FlagClause, TailedClause
from sattline_parser.models.expressions import Assignment, VarRef
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.models.tails import LitStringTail, VarTail
from sattline_parser.validation.typing import literal_matches_expected_datatype


def _program(
    *,
    args: str = "",
    extra: str = "",
    code: str = "",
    local: str = "   Source: integer;",
    header_coord: str = "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
) -> str:
    return (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: Regression"\n'
        f"BasePicture Invocation ( {header_coord}{args} ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        f"{local}\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"{extra}\n"
        f"{code}\n"
        "ENDDEF (*BasePicture*);\n"
    )


def _codes(source: str) -> list[str]:
    _bp, diagnostics = parse_and_validate(source, log_failures=False)
    return [diagnostic.code.value for diagnostic in diagnostics]


def test_literal_expression_tails_are_validated() -> None:
    enable = _program(extra="GraphObjects :\n   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Enable_ = True : ( 1 )")
    clipping = _program(
        extra="",
    ).replace(
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
        "ClippingBounds = ( -1.0 : 1 , -1.0 ) ( 1.0 , 1.0 )",
    )

    assert "SL-V030" in _codes(enable)
    assert "SL-V032" in _codes(clipping)


def test_boolean_tail_keeps_the_leading_enable_and_module_in_view_flags() -> None:
    enable_source = _program(
        extra="GraphObjects :\n   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Enable_ = True : ( False )"
    )
    bp = parse_source_text(enable_source, log_failures=False)
    assert bp.moduledef is not None
    graph_object = bp.moduledef.graph_objects[0]
    assert graph_object.properties.get("enable") is True
    assert graph_object.properties.get("enable_tail") is False

    view_source = _program(args=" Module_In_View = True : ( False )")
    view_bp = parse_source_text(view_source, log_failures=False)
    assert view_bp.header.module_in_view is True
    clause = view_bp.header.arguments.module_in_view
    assert clause is not None and clause.tail is False


def test_colour_tails_keep_the_grammar_order() -> None:
    colour = ColourSpec(
        "outline",
        width=TailedClause("Width_", 1, VarTail("in", "W")),
        assignments=(TailedClause("Colour0", 2, VarTail("in", "A")),),
        style=TailedClause("ColourStyle", 1.0, VarTail("in", "S")),
    )
    assert [tail.bound_name for tail in colour.tails if isinstance(tail, VarTail)] == ["W", "A", "S"]

    source = _program(
        extra=(
            "GraphObjects :\n"
            "   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) "
            'OutlineColour : ColourStyle = 1.0 : InVar_ "S" Enable_ = True : InVar_ "E"'
        )
    )
    bp = parse_source_text(source, log_failures=False)
    assert bp.moduledef is not None
    tails = bp.moduledef.graph_objects[0].properties.get("tails", ())
    assert [tail.bound_name for tail in tails if isinstance(tail, VarTail)] == ["S", "E"]


def test_graph_and_interact_coordinate_tails_receive_the_coordinate_rule() -> None:
    graph = _program(extra=("GraphObjects :\n   RectangleObject ( 0.0 : ( Source + 1 ) , 0.0 ) ( 1.0 , 1.0 )"))
    interact = _program(
        extra=("InteractObjects :\n   ComBut_ ( 0.0 : ( Source + 1 ) , 0.0 ) ( 1.0 , 1.0 )\n      Bool_Value")
    )

    assert "SL-V032" in _codes(graph)
    assert "SL-V032" in _codes(interact)


@pytest.mark.parametrize(
    ("extra", "code", "args", "header_coord"),
    [
        ("", "", " Layer_ = 2147483648", "0.0 , 0.0 , 0.0 , 1.0 , 1.0"),
        (
            "GraphObjects :\n   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Layer_ = 2147483648",
            "",
            "",
            "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
        ),
        (
            "",
            "ModuleCode\n   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2147483648 :\n      Source = 1;",
            "",
            "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
        ),
        (
            "",
            "ModuleCode\n   SEQUENCE S COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 Layer_ = 2147483648\n"
            "      SEQSTEP A\n      SEQTRANSITION T\n   ENDSEQUENCE",
            "",
            "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
        ),
        (
            "InteractObjects :\n   ComBut_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Layer_ = 2147483648",
            "",
            "",
            "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
        ),
        (
            "GraphObjects :\n   CompositeObject Layer_ = 2147483648",
            "",
            "",
            "0.0 , 0.0 , 0.0 , 1.0 , 1.0",
        ),
        ("", "", "", "1.0E39 , 0.0 , 0.0 , 1.0 , 1.0"),
        ("Grid = 1.0E39", "", "", "0.0 , 0.0 , 0.0 , 1.0 , 1.0"),
        ("Two_Layers_ LayerLimit_ = 1.0E39", "", "", "0.0 , 0.0 , 0.0 , 1.0 , 1.0"),
    ],
)
def test_clamped_numeric_literals_are_reported_once_per_position(
    extra: str,
    code: str,
    args: str,
    header_coord: str,
) -> None:
    source = _program(extra=extra, code=code, args=args, header_coord=header_coord)
    _bp, diagnostics = parse_and_validate(source, log_failures=False)

    clamped = [diagnostic for diagnostic in diagnostics if diagnostic.code.value == "SL-V059"]
    assert len(clamped) == 1
    assert "2147483648" in clamped[0].message or "1.0E39" in clamped[0].message


def test_time_value_literal_is_not_accepted_for_duration() -> None:
    literal = {"Time_Value": "2026-01-01-00:00:00.000"}
    assert literal_matches_expected_datatype(literal, ScalarDatatype.TIME) is True
    assert literal_matches_expected_datatype(literal, ScalarDatatype.DURATION) is False

    source = (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: TimeDuration"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   T = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Dur: duration;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*T*);\n"
        "SUBMODULES\n"
        "   Child Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : T "
        '( Dur => Time_Value "2026-01-01-00:00:00.000" );\n'
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    assert "SL-V050" in _codes(source)


def test_sfc_capability_checks_cover_annotations_and_mapping_sources() -> None:
    annotation = _program(
        extra=("GraphObjects :\n   RectangleObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Enable_ = True : ( Seq.Hold )"),
        code=("ModuleCode\n   SEQUENCE Seq\n      SEQSTEP A\n      SEQTRANSITION T\n   ENDSEQUENCE"),
    )
    assert "SL-V051" in _codes(annotation)

    mapping = (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: MappingCapability"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   ChildType = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      HoldFlag: boolean := False;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ChildType*);\n"
        "SUBMODULES\n"
        "   Consumer Invocation ( 0.5 , 0.1 , 0.0 , 0.4 , 0.4 ) : ChildType (\n"
        "      HoldFlag => StateSequence.Hold);\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "SEQUENCE StateSequence COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
        "   SEQINITSTEP Init\n"
        "   SEQTRANSITION TrDone WAIT_FOR True\n"
        "ENDSEQUENCE\n"
        "ENDDEF (*BasePicture*);\n"
    )
    assert "SL-V051" in _codes(mapping)


def test_builtin_record_near_miss_is_reported_as_a_typo() -> None:
    source = _program(local="   Bad: BooleanSignl;")
    _bp, diagnostics = parse_and_validate(source, log_failures=False)
    typos = [diagnostic for diagnostic in diagnostics if diagnostic.code.value == "SL-V018"]
    assert len(typos) == 1
    assert "BooleanSignal" in typos[0].message


def test_fork_target_identifier_is_not_validated_twice() -> None:
    source = _program(
        code=(
            "ModuleCode\n"
            "   SEQUENCE S COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "      SEQSTEP VeryLongStepNameMoreThan20\n"
            "      SEQTRANSITION T WAIT_FOR True\n"
            "         SEQFORK VeryLongStepNameMoreThan20\n"
            "   ENDSEQUENCE"
        )
    )
    assert _codes(source).count("SL-V038") == 1


def test_diagnostic_messages_render_source_casing_and_avoid_double_quoting() -> None:
    old_new = _program(
        code=("ModuleCode\n   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n      Source = Source:Old;")
    )
    _bp, diagnostics = parse_and_validate(old_new, log_failures=False)
    assert any(":Old is only valid on State variables" in d.message for d in diagnostics)

    long_source = _program(local="   'BBBBBBBBBBBBBBBBBBB': integer;")
    _bp, diagnostics = parse_and_validate(long_source, log_failures=False)
    message = next(d.message for d in diagnostics if d.code.value == "SL-V038")
    assert "'BBBBBBBBBBBBBBBBBBB'" in message
    assert "\"'BBBBBBBBBBBBBBBBBBB'\"" not in message


def test_code_comment_round_trip_preserves_line_terminators_and_nesting() -> None:
    for separator in ("\r\n", "\r", "\f", "\x85"):
        comment = f"(* line1{separator}line2 *)"
        source = _program(
            local="   Flag: boolean;",
            code=(
                "ModuleCode\n"
                "   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
                "      IF Flag THEN\n"
                f"         {comment}\n"
                "         Flag = False;\n"
                "      ENDIF"
            ),
        )
        picture = parse_source_text(source, log_failures=False)
        formatted = format_source(picture)
        reparsed = parse_source_text(formatted, log_failures=False)
        assert reparsed == picture
        assert format_source(reparsed) == formatted


def test_lowercase_litstring_keyword_round_trips() -> None:
    source = _program(
        extra=('GraphObjects :\n   RectangleObject ( 0.0 : invar_ litstring "Flag" , 0.0 ) ( 1.0 , 1.0 )')
    )
    picture = parse_source_text(source, log_failures=False)
    assert picture.moduledef is not None
    coord_tails = picture.moduledef.graph_objects[0].properties.get("coord_tails")
    assert coord_tails is not None
    tail = coord_tails[0][0]
    assert isinstance(tail, VarTail)
    assert isinstance(tail.value, LitStringTail)
    assert tail.value.keyword == "LitString"
    reparsed = parse_source_text(format_source(picture), log_failures=False)
    assert reparsed == picture


def test_interactor_flat_tails_include_body_and_procedure_arguments() -> None:
    body_source = _program(
        extra=('InteractObjects :\n   ComBut_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n      : InVar_ "TailVar"')
    )
    body_picture = parse_source_text(body_source, log_failures=False)
    assert body_picture.moduledef is not None
    body_object = body_picture.moduledef.interact_objects[0]
    body_tails = body_object.properties.get("tails")
    assert body_tails is not None
    assert len(body_tails) == 1
    first_body_tail = body_tails[0]
    assert isinstance(first_body_tail, VarTail)
    assert body_object.properties.get("body") == [VarTail("in", "TailVar", span=first_body_tail.span)]
    assert parse_source_text(format_source(body_picture), log_failures=False) == body_picture

    proc_source = _program(
        extra=('InteractObjects :\n   ComButProc_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 ) Proc : InVar_ "ProcArg"')
    )
    proc_picture = parse_source_text(proc_source, log_failures=False)
    assert proc_picture.moduledef is not None
    proc_object = proc_picture.moduledef.interact_objects[0]
    tails = proc_object.properties.get("tails", ())
    assert len(tails) == 1 and isinstance(tails[0], VarTail) and tails[0].value == "ProcArg"
    assert parse_source_text(format_source(proc_picture), log_failures=False) == proc_picture


def test_flag_clause_with_a_tail_is_refused_by_the_formatter() -> None:
    interact = InteractObject(
        "ComBut_",
        {"coords": [], "body": [FlagClause("Flag", VarTail("in", "X"))]},
    )
    with pytest.raises(UnsupportedFormattingError, match="no grammar tail"):
        format_module(ModuleDef(interact_objects=[interact]))


def test_unexpected_eof_is_described_as_end_of_file() -> None:
    details = describe_parse_error(UnexpectedEOF({"NAME"}), "abc")
    assert details.found is None
    assert details.sentence.startswith("unexpected end of file")


def test_keyword_boundaries_follow_the_identifier_character_set() -> None:
    for expression in ("On'X = 1;", "IF'X = 1;", "O'Brien = 1;", "AND\u00a6X = 1;"):
        source = _program(
            local="   Source: integer;",
            extra="ModuleCode\n   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :",
            code=f"      {expression}",
        )
        picture = parse_source_text(source, log_failures=False)
        assert picture.modulecode is not None
        assert picture.modulecode.equationblocks is not None
        assignment = picture.modulecode.equationblocks[0].code[0]
        assert isinstance(assignment, Assignment)
        assert isinstance(assignment.target, VarRef)
        assert assignment.target.name in expression


def test_identifier_segments_do_not_treat_a_leading_unclosed_quote_as_quoted() -> None:
    segments = parse_identifier_segments("'abc.V")
    assert [segment.spelling for segment in segments] == ["'abc", "V"]
    assert not any(segment.quoted for segment in segments)
    assert parse_identifier_segments("'A.B'.C") == (
        parse_identifier_segments("'A.B'")[0],
        parse_identifier_segments("C")[0],
    )


def test_long_datecode_token_rejection_message_is_bounded() -> None:
    source = _program().replace("DateCode_ 1", "DateCode_ " + "1" * 5000)
    with pytest.raises(ValueError) as exc_info:
        parse_source_text(source, log_failures=False)
    message = str(exc_info.value)
    assert message.startswith("Invalid SL_DATECODE value: '")
    assert "...'" in message
    assert len(message) < 200
