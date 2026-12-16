from typing import Protocol, runtime_checkable

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedInput

from sattline_parser import parse_and_validate
from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser import source_io as parser_api
from sattline_parser.api import create_parser
from sattline_parser.errors import describe_parse_error
from sattline_parser.grammar import constants as const
from sattline_parser.grammar import resolved as resolved_module
from sattline_parser.grammar.keywords import make_keywords_case_insensitive
from sattline_parser.grammar.sattline_lexer import _retype_raw_keyword, compact_provenance
from sattline_parser.models.ast_model import BasePicture, FloatLiteral, IntLiteral, ModuleTypeInstance
from sattline_parser.models.clauses import (
    Alignment,
    AssignClause,
    NestedClipping,
    NestedClippingValue,
)
from sattline_parser.models.expressions import Assignment, BinOp, TernaryOp, VarRef
from sattline_parser.models.tails import VarTail
from sattline_parser.validation import DiagnosticCode

from .._typing_support import assert_isinstance
from ._parser_core_test_support import _parse_to_basepicture, _repo_path


@runtime_checkable
class _TreeParser(Protocol):
    """The slice of Lark that returns a typed parse tree."""

    def parse(self, text: str) -> Tree[Token]: ...


def _always_compact(_start: int, _end: int) -> bool:
    return True


def _never_compact(_start: int, _end: int) -> bool:
    return False


def test_datecode_prefix_is_the_only_keyword_that_admits_a_digit_boundary() -> None:
    rewritten = make_keywords_case_insensitive(
        'DATECODE_PREFIX.50:         "DateCode_"\nENABLE_PREFIX.10:           "Enable_"'
    )

    assert "DATECODE_PREFIX.50: /(?i:DateCode_(?:(?!" in rewritten
    assert "|(?=\\d)))/" in rewritten
    assert "ENABLE_PREFIX.10: /(?i:Enable_(?![" in rewritten
    assert "\\b" not in rewritten


def test_ternary_if_has_lowest_precedence() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    A: integer := 0;
    B: integer := 1;
    C: integer := 2;
    D: integer := 3;
    X: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        X = IF A > 0 THEN B ELSE C + D ENDIF;
ENDDEF (*BasePicture*);
"""
    bp = _parse_to_basepicture(code)
    module_code = bp.modulecode
    assert module_code is not None
    equation_blocks = module_code.equationblocks
    assert equation_blocks is not None
    stmt = equation_blocks[0].code[0]
    assert isinstance(stmt, Assignment)

    expr = stmt.value
    assert isinstance(expr, TernaryOp)

    else_expr = expr.else_expr
    assert isinstance(else_expr, BinOp)
    assert isinstance(else_expr.left, VarRef)
    assert else_expr.left.name.casefold() == "c"
    assert else_expr.op == "+"
    assert isinstance(else_expr.right, VarRef)
    assert else_expr.right.name.casefold() == "d"


def test_quoted_identifier_longer_than_20_chars_is_a_validation_finding() -> None:
    long_name = "'QuotedIdentifierLength21'"  # 25 chars without quotes
    code = f"""
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    {long_name}: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        {long_name} = 1;
ENDDEF (*BasePicture*);
"""
    picture, diagnostics = parse_and_validate(code)

    assert any(variable.name == long_name for variable in picture.localvariables)
    codes = [diagnostic.code for diagnostic in diagnostics]
    assert codes.count(DiagnosticCode.IDENTIFIER_TOO_LONG) == 1


def test_unquoted_identifier_longer_than_20_chars_is_a_validation_finding() -> None:
    long_name = "A" * 21
    code = f"""
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    {long_name}: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        {long_name} = 1;
ENDDEF (*BasePicture*);
"""
    _, diagnostics = parse_and_validate(code)

    finding = next(diagnostic for diagnostic in diagnostics if diagnostic.code is DiagnosticCode.IDENTIFIER_TOO_LONG)
    assert finding.message == f"Variable name {long_name!r} exceeds 20 bytes"
    assert finding.span is not None
    assert finding.span.line == 7


def test_parser_core_preserves_invocation_argument_flags() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0 IgnoreMaxModule) : MODULEDEFINITION DateCode_ 1
SUBMODULES
    Child Invocation (0.0,0.0,0.0,1.0,1.0 LayerModule) : ChildType;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.header.invocation_arguments == ("IgnoreMaxModule",)
    assert len(bp.submodules) == 1
    child = bp.submodules[0]
    assert isinstance(child, ModuleTypeInstance)
    assert child.header.invocation_arguments == ("LayerModule",)


def test_parser_core_keeps_invocation_assignment_arguments() -> None:
    """`Param1 = 5` is a header argument, not a tail to fold into the coordinates."""
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0 Param1 = 5) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.header.arguments.assigns == (AssignClause("Param1", 5),)
    assert bp.header.invoke_coord_tails == []


def test_parser_core_accepts_outline_colour_assignment_invar_tail() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    WidthSource: integer := 0;
    FormatSource: integer := 0;
    ColourSource: integer := 0;
ModuleDef
    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
    GraphObjects :
        TextObject ( 0.0 , 0.0 ) ( 1.0 , 1.0 )
            "Value" VarName Width_ = 5 : InVar_ "WidthSource"
            Format_String_ = "" : InVar_ "FormatSource"
            OutlineColour : Colour0 = 5 : InVar_ "ColourSource"
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert isinstance(bp, BasePicture)
    assert bp.moduledef is not None


def test_parser_core_accepts_clipping_bounds_and_interact_tail_sequences() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        '    ClippingBounds = ( -1.0 , -3.12 : InVar_ "PanelResize" '
        "ClippingBounds = -2.33 -3.12 0.0 : InVar_ 0.0 100.0 : InVar_ "
        "1.0 ) ( 1.0 , 0.22 )\n"
        "    InteractObjects :\n"
        "        TextBox_ ( 0.02 , 1.165 ) ( 0.48 , 1.245 )\n"
        "            Real_Value\n"
        '            "" : InVar_ LitString "+L2" 0\n'
        '            Variable = 0.0 : OutVar_ "Plant.Real1"\n'
        "            OpMin = 0.0 : InVar_ -1.0E+10\n"
        "            OpMax = 100.0 : InVar_ 1.0E+10\n"
        '            Event_Text_ = "" : InVar_ LitString "Real1"\n'
        '            Event_Severity_ = 0 : InVar_ "Severity"\n'
        "            LeftAligned Abs_ Decimal_\n"
        "ENDDEF (*BasePicture*);\n"
    )

    bp = parser_core_parse_source_text(code)

    assert isinstance(bp, BasePicture)
    assert bp.moduledef is not None
    assert bp.moduledef.interact_objects is not None
    assert len(bp.moduledef.interact_objects) == 1


def test_a_datecode_prefixed_digit_is_a_name_outside_the_datecode_slot() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   DateCode_1: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "   DateCode_1 = 1;\n"
        "ENDDEF;\n"
    )

    bp = parser_core_parse_source_text(code)

    assert [variable.name for variable in bp.localvariables] == ["DateCode_1"]


_PROGRAM_HEAD = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
)


def _equation_program(declarations: str, statement: str) -> str:
    return (
        _PROGRAM_HEAD + "LOCALVARIABLES\n" + declarations + "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        f"    {statement}\n"
        "ENDDEF;\n"
    )


@pytest.mark.parametrize("name", ["1E5", "2ABC", "9_Lives"])
def test_a_name_may_not_begin_with_a_digit(name: str) -> None:
    # A digit at the start of a name would be read as a numeric literal wherever
    # a literal may start, so the declaration is rejected instead of producing a
    # name that no expression can reference.
    code = _equation_program(f"    {name}: integer := 0;\n", "X = 1;")

    with pytest.raises(UnexpectedInput) as exc_info:
        parser_core_parse_source_text(code, log_failures=False)

    details = describe_parse_error(exc_info.value, code)
    assert details.found == name[0]
    assert details.line == 6


def test_a_digit_leading_token_is_a_number_in_an_expression() -> None:
    code = _equation_program("    X: integer := 0;\n", "X = 1E5;")

    bp = parser_core_parse_source_text(code)

    assert bp.modulecode is not None
    module_code = bp.modulecode
    equation_blocks = module_code.equationblocks
    assert equation_blocks is not None
    statement = equation_blocks[0].code[0]
    assert isinstance(statement, Assignment)
    assert isinstance(statement.value, FloatLiteral)
    assert float(statement.value) == 100000.0


def test_a_quoted_name_may_begin_with_a_digit() -> None:
    code = _equation_program("    X: integer := 0;\n    '1E5': integer := 0;\n", "X = '1E5' + 1;")

    bp, diagnostics = parse_and_validate(code)

    assert [variable.name for variable in bp.localvariables] == ["X", "'1E5'"]
    assert diagnostics == ()


def test_a_quoted_name_may_not_span_a_line_break() -> None:
    # The lexer and the compressed-source scanner share one boundary rule, and
    # that rule keeps a quoted name on one line.
    code = _equation_program("    X: integer := 0;\n", "X = 'open\n    name';")

    with pytest.raises(UnexpectedInput):
        parser_core_parse_source_text(code, log_failures=False)


def test_a_rejected_comment_opener_is_reported_as_the_comment() -> None:
    # Regression: the fallback lexer matched MULTIPLY first, so the diagnostic
    # named '*' instead of the comment the source wrote.
    code = _equation_program("    X: integer := 0;\n", "X = 1 + (* note *) 2;")

    with pytest.raises(UnexpectedInput) as exc_info:
        parser_core_parse_source_text(code, log_failures=False)

    details = describe_parse_error(exc_info.value, code)
    assert details.found == "(*"
    assert details.sentence.startswith("unexpected '(*'")


def test_a_rejected_comment_closer_is_reported_as_the_comment() -> None:
    code = (
        _PROGRAM_HEAD
        + "LOCALVARIABLES\n*) X: integer := 0;\nModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nENDDEF;\n"
    )

    with pytest.raises(UnexpectedInput) as exc_info:
        parser_core_parse_source_text(code, log_failures=False)

    details = describe_parse_error(exc_info.value, code)
    assert details.found == "*)"
    assert details.sentence.startswith("unexpected '*)'")


def test_parser_core_accepts_center_aligned_interactor_body() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "    InteractObjects :\n"
        "        TextBox_ ( 0.02 , 1.165 ) ( 0.48 , 1.245 )\n"
        "            CenterAligned\n"
        "ENDDEF;\n"
    )

    bp = parser_core_parse_source_text(code)

    assert bp.moduledef is not None
    assert bp.moduledef.interact_objects is not None
    assert bp.moduledef.interact_objects[0].properties.get(const.KEY_BODY) == [Alignment("center")]


def test_parser_core_preserves_interact_outvar_tails_for_output_bindings() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "    Changed: boolean := False;\n"
        "ModuleDef\n"
        "    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "    InteractObjects :\n"
        "        ComBut_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
        '            Value_Changed = True : OutVar_ "Changed"\n'
        "ENDDEF (*BasePicture*);\n"
    )

    bp = parser_core_parse_source_text(code)

    assert bp.moduledef is not None
    assert bp.moduledef.interact_objects is not None
    interact = bp.moduledef.interact_objects[0]
    body = interact.properties.get(const.KEY_BODY)
    assert body is not None

    assign = body[0]
    assert isinstance(assign, AssignClause)
    assert assign.name == "Value_Changed"
    assert assign.tail == VarTail("out", "Changed")
    assert interact.properties.get(const.KEY_TAILS) == [VarTail("out", "Changed")]


def test_parser_core_accepts_interact_flag_plus_textobject_assignment() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "    InteractObjects :\n"
        "        ComBut_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
        '            Abs_ TextObject = "" : InVar_ LitString "Start Sim"\n'
        "ENDDEF (*BasePicture*);\n"
    )

    bp = parser_core_parse_source_text(code)

    assert isinstance(bp, BasePicture)
    assert bp.moduledef is not None
    assert bp.moduledef.interact_objects is not None
    assert len(bp.moduledef.interact_objects) == 1


def test_parser_core_accepts_combutproc_mixed_plain_and_tailed_args() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "    InteractObjects :\n"
        "        ComButProc_ ( 0.0 , 0.0 ) ( 1.0 , 1.0 )\n"
        "            ToggleWindow\n"
        '            "" : InVar_ LitString "-+GainPanel" '
        '"" : InVar_ LitString "Calibration"\n'
        "            False : InVar_ True 0.0 0.0 0.0 : InVar_ 0.23 0.0 "
        "False 0 0 False 0\n"
        "            Variable = 0.0\n"
        "ENDDEF (*BasePicture*);\n"
    )

    bp = parser_core_parse_source_text(code)

    assert isinstance(bp, BasePicture)
    assert bp.moduledef is not None
    assert bp.moduledef.interact_objects is not None
    assert len(bp.moduledef.interact_objects) == 1


def test_parser_core_parse_source_text_accepts_valid_source() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    A: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        A = A + 1;
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert isinstance(bp, BasePicture)
    assert bp.name == "BasePicture"


def test_parser_core_accepts_combining_mark_identifier() -> None:
    identifier = "Cafe\u0301"
    code = f"""
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    {identifier}: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        {identifier} = {identifier} + 1;
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.localvariables[0].name == identifier


def test_parser_core_accepts_replacement_character_in_identifier() -> None:
    identifier = "UdluftDr\ufffdnTime"
    code = f"""
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    {identifier}: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        {identifier} = {identifier} + 1;
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.localvariables[0].name == identifier


def test_parser_core_sets_sequence_control_and_timer_flags() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
        SEQINITSTEP Start
        SEQTRANSITION Tr1 WAIT_FOR False
    ENDSEQUENCE
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.modulecode is not None
    assert bp.modulecode.sequences is not None
    seq = bp.modulecode.sequences[0]
    assert seq.seqcontrol is True
    assert seq.seqtimer is True


def test_parser_core_emits_declaration_and_reference_spans() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    Counter: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        Counter = Counter + 1;
ENDDEF (*BasePicture*);
""".strip()

    bp = parser_core_parse_source_text(code)
    declared = bp.localvariables[0]
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    assignment = bp.modulecode.equationblocks[0].code[0]
    assert isinstance(assignment, Assignment)

    assert declared.declaration_span is not None
    assert declared.declaration_span.line == 6
    assert declared.declaration_span.column == 5
    assert bp.header.declaration_span is not None
    assert bp.header.declaration_span.line == 4
    assert assignment.target.name == "Counter"
    assert assignment.target.span is not None
    assert assignment.target.span.line == 11
    assert assignment.target.span.column == 9
    assert assignment.span is not None
    assert assignment.span.line == 11
    assert assignment.span.column == 9
    assert assignment.span.start == assignment.target.span.start
    assert assignment.span.end > assignment.target.span.end
    assert code[assignment.span.start : assignment.span.end] == "Counter = Counter + 1"
    assert isinstance(assignment.value, BinOp)
    assert assignment.value.span is not None
    assert assignment.value.span.line == 11
    assert assignment.value.span.column == 19
    assert isinstance(assignment.value.left, VarRef)
    assert assignment.value.left.name == "Counter"
    assert assignment.value.left.span is not None
    assert assignment.value.left.span.start == assignment.value.span.start
    assert assignment.value.left.span.end < assignment.value.span.end
    assert code[assignment.value.left.span.start : assignment.value.left.span.end] == "Counter"
    assert isinstance(assignment.value.right, IntLiteral)
    assert assignment.value.right.span is not None
    assert assignment.value.right.span.line == 11
    assert assignment.value.right.span.column == 29


def test_parser_core_preserves_invar_tails_in_invoke_coords_and_clipping_bounds() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0 : InVar_ "PosX",0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    PosX: integer := 0;
    PanelResize: integer := 0;
ModuleDef
    ClippingBounds = ( -1.0 , -1.0 : InVar_ "PanelResize" ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.header.invoke_coord_tails == [VarTail("in", "PosX")]
    assert bp.moduledef is not None
    assert bp.moduledef.clipping_tails == (VarTail("in", "PanelResize"),)


def test_parser_core_keeps_numeric_coordinate_tails_out_of_the_coordinate_value() -> None:
    """Lark drops the commas, so a numeric tail must not become the next coordinate."""
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
    ClippingBounds = ( -1.0 : 2.5 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.moduledef is not None
    assert bp.moduledef.clipping_bounds == ((-1.0, -1.0), (1.0, 1.0))
    assert bp.moduledef.clipping_tails == (2.5,)


def test_parser_core_models_nested_clipping_bounds_values_and_tails() -> None:
    """A nested `ClippingBounds = <values>` annotation keeps every value.

    The annotation's own tails stay in the coordinate's flat tail view, so a
    consumer that only counts references is unchanged while the formatter can
    write the values back.
    """
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (3.48 : InVar_ "XVar" ClippingBounds = 3.48 3.48 0.0 : InVar_ "XMin"
   100.0 : InVar_ "XMax",1.08,0.0,0.36,0.36) : MODULEDEFINITION DateCode_ 1
ModuleDef
    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert bp.header.invoke_coord == (3.48, 1.08, 0.0, 0.36, 0.36)
    assert bp.header.invoke_coord_tails == [
        VarTail("in", "XVar"),
        VarTail("in", "XMin"),
        VarTail("in", "XMax"),
    ]
    assert bp.header.coordinate_clippings[0] == (
        NestedClipping(
            (
                NestedClippingValue(3.48),
                NestedClippingValue(3.48),
                NestedClippingValue(0.0, VarTail("in", "XMin")),
                NestedClippingValue(100.0, VarTail("in", "XMax")),
            )
        ),
    )
    assert bp.header.coordinate_clippings[1:] == ((), (), (), ())


def test_parser_core_preserves_outvar_tails_in_module_invocation_arguments() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    Allow: PrivilegeType := 0;
SUBMODULES
    Child Invocation (0.1,0.1,0.0,0.9,0.9 Module_In_View = True : OutVar_ "Allow.RecpSupParameters") : ChildType;
ModuleDef
    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

    bp = parser_core_parse_source_text(code)

    assert len(bp.submodules) == 1
    child = bp.submodules[0]
    assert isinstance(child, ModuleTypeInstance)
    assert child.header.invoke_coord_tails == []
    assert child.header.arguments.module_in_view is not None
    assert child.header.arguments.module_in_view.tail == VarTail("out", "Allow.RecpSupParameters")


def test_parser_core_parses_nested_submodule_fixture_through_split_module_mixins() -> None:
    fixture_path = _repo_path("tests", "fixtures", "corpus", "valid", "NestedSubmodules.s")

    bp = parser_core_parse_source_text(fixture_path.read_text(encoding="utf-8"))

    assert [moduletype.name for moduletype in bp.moduletype_defs] == ["MiddleType"]
    assert len(bp.submodules) == 1
    middle = bp.submodules[0]
    assert isinstance(middle, ModuleTypeInstance)
    assert middle.moduletype_name == "MiddleType"
    middle_type = bp.moduletype_defs[0]
    assert [sub.header.name for sub in middle_type.submodules] == ["Inner"]
    assert middle_type.moduledef is not None
    assert middle_type.modulecode is not None


def test_parser_builds_the_single_authoritative_grammar() -> None:
    # There is exactly one parser: comments are legal where sattline.lark places
    # them, and the API exposes no strict/comment-free mode.
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "    Counter: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "        Counter = Counter + 1;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    parser = create_parser()
    assert assert_isinstance(parser, _TreeParser).parse(code).data == "start"


def test_authoritative_grammar_is_sattline_lark_with_constants_resolved() -> None:
    # The resolved grammar is the single grammar file plus constant substitution;
    # no comment rules are stripped or rewritten at any point.
    resolved = parser_api._resolved_grammar()
    for rule in (
        "comment:",
        "?comment_content:",
        "comments:",
        "code_comment:",
        "comment_stmt:",
        "change_description:",
        "module_typedescription:",
        "module_end_comment:",
    ):
        assert any(line.strip().startswith(rule) for line in resolved.splitlines()), rule
    assert "COMMENT_START:" in resolved
    assert "COMMENT_END:" in resolved
    assert "COMMENT_TEXT:" in resolved


def test_parser_resolves_grammar_constants_into_terminal_definitions() -> None:
    resolved = parser_api._resolved_grammar()
    assert "{GRAMMAR_VALUE_MODULEDEF}" not in resolved
    assert "{GRAMMAR_REGEX_NAME}" not in resolved
    assert "{GRAMMAR_" not in resolved, "every grammar placeholder must be substituted"
    assert resolved.count('COMMENT_START: "(*"') == 1


def test_grammar_template_leaves_literal_braces_alone() -> None:
    # Braces are not template syntax unless their body names a constant, so a
    # regex quantifier needs no doubling and reaches Lark as written.
    text = 'WORD: /\\w{2,3}/ "x"\nIF: "{GRAMMAR_VALUE_IF}"\n'
    resolved = resolved_module._substitute_placeholders(text, {"GRAMMAR_VALUE_IF": "IF"})

    assert resolved == 'WORD: /\\w{2,3}/ "x"\nIF: "IF"\n'


def test_grammar_template_rejects_an_unknown_placeholder() -> None:
    with pytest.raises(RuntimeError, match="Unknown grammar placeholder"):
        resolved_module._substitute_placeholders("IF: {GRAMMAR_VALUE_TYPO}", {"GRAMMAR_VALUE_IF": "IF"})


def test_retype_raw_keyword_keeps_a_token_without_positions() -> None:
    token = Token("IF", "IF")
    with compact_provenance(_always_compact):
        assert _retype_raw_keyword(token, "IF", "", 0) == "IF"


def test_retype_raw_keyword_keeps_a_datecode_prefix_before_its_digit() -> None:
    # The datecode rule is `DATECODE_PREFIX SL_DATECODE`, so a raw prefix with a
    # digit after it is the keyword half of the pair, not an identifier. The
    # lookahead is a match at an offset in the source text, so no token is lexed
    # ahead and no state is guessed.
    with compact_provenance(_never_compact):
        for following in ("1", " 1", "\r\n 42"):
            token = Token("DATECODE_PREFIX", "DateCode_", 0, 1, 1)
            token.end_pos = len("DateCode_")
            assert _retype_raw_keyword(token, "DATECODE_PREFIX", following, 0) == "DATECODE_PREFIX"
        token = Token("DATECODE_PREFIX", "DateCode_", 0, 1, 1)
        token.end_pos = len("DateCode_")
        assert _retype_raw_keyword(token, "DATECODE_PREFIX", " = 1", 0) == "NAME"
        assert token.type == "NAME"
