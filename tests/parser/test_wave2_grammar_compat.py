"""Wave 2 grammar and AST compatibility tests.

Each test pins one accepted or rejected reader form from the frozen grammar
contract and, where the model carries a written distinction, one formatter
round trip and one source span check.
"""

from __future__ import annotations

import pytest
from lark.exceptions import UnexpectedInput

from sattline_parser.api import parse_source_text
from sattline_parser.ast import (
    Assignment,
    BasePicture,
    DataType,
    Equation,
    FloatLiteral,
    FrameModule,
    IdentifierSegment,
    IntLiteral,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    NotOp,
    Sequence,
    SingleModule,
    SourceSpan,
    UnaryOp,
    VarRef,
    parse_identifier_segments,
)
from sattline_parser.formatting import format_expr, format_source
from sattline_parser.grammar import constants as const

_HEADER = '"Syntax version 2.23"\n"Original file date: ---"\n"Program date: ---, name: Wave2Compat"\n'

_DECLARATIONS = (
    "LOCALVARIABLES\n"
    "   X: integer := 0;\n"
    "   Y: integer := 0;\n"
    "   R: real := 0.0;\n"
    "   Flag: boolean := False;\n"
    "   Sink: integer := 0;\n"
    "   SinkReal: real := 0.0;\n"
    "   SinkFlag: boolean := False;\n"
)

_MODULE_DEF = "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"


def _source(
    body: str,
    *,
    header_line: str = "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1",
) -> str:
    return _HEADER + header_line + "\n" + body + "ENDDEF (*BasePicture*);\n"


def _equations_source(statements: str) -> str:
    return _source(_DECLARATIONS + _MODULE_DEF + "ModuleCode\n" + "   EQUATIONBLOCK Main :\n" + statements)


def _round_trip(source: str) -> tuple[BasePicture, str]:
    picture = parse_source_text(source, log_failures=False)
    formatted = format_source(picture)
    reparsed = parse_source_text(formatted, log_failures=False)
    assert reparsed == picture
    assert format_source(reparsed) == formatted
    return picture, formatted


def _assert_span_points_at(source: str, span: SourceSpan | None, expected: str) -> None:
    assert span is not None
    assert source[span.start : span.end] == expected
    line_start = source.rfind("\n", 0, span.start) + 1
    assert span.line == source[: span.start].count("\n") + 1
    assert span.column == span.start - line_start + 1


def _assert_span_starts_at(source: str, span: SourceSpan | None, expected: str) -> None:
    assert span is not None
    assert source[span.start :].startswith(expected)
    line_start = source.rfind("\n", 0, span.start) + 1
    assert span.line == source[: span.start].count("\n") + 1
    assert span.column == span.start - line_start + 1


def _sequence_source(header_tail: str = " (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0") -> str:
    return _source(
        "LOCALVARIABLES\n"
        "   Flag: boolean := False;\n"
        + _MODULE_DEF
        + "ModuleCode\n"
        + f"   SEQUENCE Demo{header_tail}\n"
        + "      SEQINITSTEP Init\n"
        + "      SEQTRANSITION Tr WAIT_FOR Flag\n"
        + "   ENDSEQUENCE\n"
    )


def _equation_source(head: str = "EQUATIONBLOCK Main") -> str:
    return _source(
        "LOCALVARIABLES\n"
        "   Flag: boolean := False;\n" + _MODULE_DEF + "ModuleCode\n" + f"   {head} :\n" + "      Flag = True;\n"
    )


def _mapping_program(target_and_source: str) -> str:
    return _source(
        "LOCALVARIABLES\n"
        "   Source: integer := 0;\n"
        "TYPEDEFINITIONS\n"
        "   MT = MODULEDEFINITION DateCode_ 2\n"
        "   MODULEPARAMETERS\n"
        "      P: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*MT*);\n"
        "SUBMODULES\n"
        "   Child Invocation (0.0,0.0,0.0,1.0,1.0) : MT ( " + target_and_source + " );\n" + _MODULE_DEF
    )


# ---------------------------------------------------------------------------
# Numeric underscores
# ---------------------------------------------------------------------------


def test_numeric_underscores_keep_their_written_spelling() -> None:
    source = _source(
        "LOCALVARIABLES\n"
        "   IntVal: integer := 1_000;\n"
        "   NegIntVal: integer := -1_000;\n"
        "   RealVal: real := 1_2.3_4e5_6;\n"
        "   SignedReal: real := +1_2.3_4e1_0;\n"
        "   ExpVal: real := 2_5e1_0;\n"
    )

    picture, formatted = _round_trip(source)

    int_val, neg_int_val, real_val, signed_real, exp_val = [v.init_value for v in picture.localvariables]
    assert isinstance(int_val, IntLiteral)
    assert int_val == 1000
    assert int_val.written == "1_000"
    assert isinstance(neg_int_val, IntLiteral)
    assert neg_int_val == -1000
    assert neg_int_val.written == "-1_000"
    assert isinstance(real_val, FloatLiteral)
    assert real_val == const.REAL_MAX
    assert real_val.clamped is True
    assert real_val.written == "1_2.3_4e5_6"
    assert isinstance(signed_real, FloatLiteral)
    assert signed_real == 1.234e11
    assert signed_real.written == "+1_2.3_4e1_0"
    assert isinstance(exp_val, FloatLiteral)
    assert exp_val == 25e10
    assert exp_val.written == "2_5e1_0"
    for spelling in ("1_000", "-1_000", "1_2.3_4e5_6", "+1_2.3_4e1_0", "2_5e1_0"):
        assert spelling in formatted

    reparsed = parse_source_text(formatted, log_failures=False)
    reparsed_values = [v.init_value for v in reparsed.localvariables]
    assert [value.written for value in reparsed_values if isinstance(value, (IntLiteral, FloatLiteral))] == [
        "1_000",
        "-1_000",
        "1_2.3_4e5_6",
        "+1_2.3_4e1_0",
        "2_5e1_0",
    ]


def test_formatter_keeps_distinct_written_spellings_in_adjacent_declarations() -> None:
    source = _source("LOCALVARIABLES\n   First: integer := 1_000;\n   Second: integer := 1_0_0_0;\n")
    picture = parse_source_text(source, log_failures=False)
    formatted = format_source(picture)

    assert "1_000" in formatted
    assert "1_0_0_0" in formatted
    reparsed = parse_source_text(formatted, log_failures=False)
    reparsed_values = [variable.init_value for variable in reparsed.localvariables]
    assert [value.written for value in reparsed_values if isinstance(value, IntLiteral)] == ["1_000", "1_0_0_0"]


def test_formatter_uses_written_numeric_spelling_for_literals() -> None:
    assert format_expr(IntLiteral(1000, written="1_000")) == "1_000"
    assert format_expr(FloatLiteral(12.34, written="1_2.3_4e5_6")) == "1_2.3_4e5_6"
    assert format_expr(Assignment(VarRef("Sink"), IntLiteral(1000, written="1_000"))) == "Sink = 1_000"


def test_numeric_layout_spelling_is_preserved_and_formatted() -> None:
    source = _source(
        _MODULE_DEF,
        header_line="BasePicture Invocation (1_0.0, 0.0, 0.0, 1_0.0, 1.0) : MODULEDEFINITION DateCode_ 1",
    ).replace(
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
        "ClippingBounds = ( -1_0.0 , -1_0.0 ) ( 1_0.0 , 1_0.0 )",
    )
    source = source.replace(
        "ModuleCode\n",
        "ModuleCode\n   EQUATIONBLOCK Eq COORD 1_0.0, 0.0 OBJSIZE 1_0.0, 1_0.0 :\n      Sink = 1;\n",
    )
    picture, formatted = _round_trip(source)
    assert picture.header.invoke_coord is not None
    first = picture.header.invoke_coord[0]
    assert isinstance(first, FloatLiteral)
    assert first.written == "1_0.0"
    assert "1_0.0" in formatted
    assert picture.moduledef is not None
    assert picture.moduledef.clipping_bounds is not None
    assert "1_0.0" in formatted


def test_numeric_literal_span_covers_the_written_underscore_text() -> None:
    source = _equations_source("      Sink = 1_000;\n")
    picture = parse_source_text(source, log_failures=False)
    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    statement = picture.modulecode.equationblocks[0].code[0]
    assert isinstance(statement, Assignment)
    value = statement.value
    assert isinstance(value, IntLiteral)
    _assert_span_points_at(source, value.span, "1_000")


@pytest.mark.parametrize(
    "literal",
    [
        "_1.0",
        "1_",
        "1__0",
        "1_.0",
        "1._0",
        "1.0_",
        "1__0.0",
        "1_e2",
        "1e_2",
        "1e2_",
        "1e2__3",
    ],
)
def test_invalid_numeric_underscores_are_rejected(literal: str) -> None:
    source = _equations_source(f"      Sink = {literal};\n")
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


# ---------------------------------------------------------------------------
# Sequence options
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "order", "control", "timer"),
    [
        ("(SeqControl)", ("seqcontrol",), True, False),
        ("(SeqTimer)", ("seqtimer",), False, True),
        ("(SeqControl, SeqTimer)", ("seqcontrol", "seqtimer"), True, True),
        ("(SeqTimer, SeqControl)", ("seqtimer", "seqcontrol"), True, True),
        ("(SeqControl, SeqControl)", ("seqcontrol", "seqcontrol"), True, False),
        ("(SeqTimer, SeqTimer)", ("seqtimer", "seqtimer"), False, True),
        (
            "(SeqTimer, SeqControl, SeqTimer)",
            ("seqtimer", "seqcontrol", "seqtimer"),
            True,
            True,
        ),
    ],
)
def test_sequence_options_accept_any_order_and_repetition(
    options: str, order: tuple[str, ...], control: bool, timer: bool
) -> None:
    source = _sequence_source(f" {options} COORD 0.0, 0.0 OBJSIZE 1.0, 1.0")
    picture = parse_source_text(source, log_failures=False)

    assert picture.modulecode is not None
    assert picture.modulecode.sequences is not None
    sequence = picture.modulecode.sequences[0]
    assert tuple(option.casefold() for option in sequence.seq_options) == order
    assert sequence.seqcontrol is control
    assert sequence.seqtimer is timer


@pytest.mark.parametrize(
    "options",
    [
        "()",
        "(,)",
        "(SeqControl SeqTimer)",
        "(SeqControl,)",
        "(,SeqTimer)",
        "(SeqControl,,SeqTimer)",
    ],
)
def test_sequence_options_reject_empty_comma_only_and_unseparated_forms(options: str) -> None:
    source = _sequence_source(f" {options} COORD 0.0, 0.0 OBJSIZE 1.0, 1.0")
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


def test_sequence_options_order_and_repetition_roundtrip() -> None:
    source = _sequence_source(" (SeqTimer, SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0")
    picture, formatted = _round_trip(source)

    assert picture.modulecode is not None
    assert picture.modulecode.sequences is not None
    sequence = picture.modulecode.sequences[0]
    assert tuple(option.casefold() for option in sequence.seq_options) == (
        "seqtimer",
        "seqcontrol",
        "seqtimer",
    )
    reparsed = parse_source_text(formatted, log_failures=False)
    assert reparsed.modulecode is not None
    assert reparsed.modulecode.sequences is not None
    assert tuple(option.casefold() for option in reparsed.modulecode.sequences[0].seq_options) == (
        "seqtimer",
        "seqcontrol",
        "seqtimer",
    )


# ---------------------------------------------------------------------------
# Sequence and equation layout and description
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header_tail", "description", "position", "size"),
    [
        (' "described"', "described", None, None),
        (' ""', "", None, None),
        (' "located" COORD 0.0, 0.0 OBJSIZE 1.0, 1.0', "located", (0.0, 0.0), (1.0, 1.0)),
        (" COORD 0.0, 0.0 OBJSIZE 1.0, 1.0", None, (0.0, 0.0), (1.0, 1.0)),
        (' "with option" (SeqControl)', "with option", None, None),
    ],
)
def test_sequence_description_and_optional_layout(
    header_tail: str,
    description: str | None,
    position: tuple[float, float] | None,
    size: tuple[float, float] | None,
) -> None:
    source = _sequence_source(header_tail)
    picture, formatted = _round_trip(source)

    assert picture.modulecode is not None
    assert picture.modulecode.sequences is not None
    sequence = picture.modulecode.sequences[0]
    assert sequence.description == description
    assert sequence.position == position
    assert sequence.size == size
    if description is not None:
        assert f'"{description}"' in formatted
    if position is None:
        assert "COORD" not in formatted
        assert "OBJSIZE" not in formatted


@pytest.mark.parametrize(
    ("header", "description", "position", "size"),
    [
        ('EQUATIONBLOCK Main "described"', "described", None, None),
        ('EQUATIONBLOCK Main ""', "", None, None),
        (
            'EQUATIONBLOCK Main "located" COORD 0.0, 0.0 OBJSIZE 1.0, 1.0',
            "located",
            (0.0, 0.0),
            (1.0, 1.0),
        ),
        ("EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0", None, (0.0, 0.0), (1.0, 1.0)),
    ],
)
def test_equation_description_and_optional_layout(
    header: str,
    description: str | None,
    position: tuple[float, float] | None,
    size: tuple[float, float] | None,
) -> None:
    source = _equation_source(header)
    picture, formatted = _round_trip(source)

    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    equation = picture.modulecode.equationblocks[0]
    assert equation.description == description
    assert equation.position == position
    assert equation.size == size
    if description is not None:
        assert f'"{description}"' in formatted
    if position is None:
        assert "COORD" not in formatted
        assert "OBJSIZE" not in formatted


@pytest.mark.parametrize(
    "header_tail",
    [
        " COORD 0.0, 0.0",
        " OBJSIZE 1.0, 1.0",
    ],
)
def test_sequence_rejects_only_one_layout_half(header_tail: str) -> None:
    source = _sequence_source(header_tail)
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


@pytest.mark.parametrize(
    "head",
    [
        "EQUATIONBLOCK Main COORD 0.0, 0.0",
        "EQUATIONBLOCK Main OBJSIZE 1.0, 1.0",
    ],
)
def test_equation_rejects_only_one_layout_half(head: str) -> None:
    source = _equation_source(head)
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


def test_sequence_and_equation_declaration_spans_include_the_header() -> None:
    sequence_source = _sequence_source(' "desc" COORD 0.0, 0.0 OBJSIZE 1.0, 1.0')
    sequence_picture = parse_source_text(sequence_source, log_failures=False)
    assert sequence_picture.modulecode is not None
    assert sequence_picture.modulecode.sequences is not None
    sequence = sequence_picture.modulecode.sequences[0]
    _assert_span_starts_at(
        sequence_source,
        sequence.declaration_span,
        'SEQUENCE Demo "desc" COORD 0.0, 0.0 OBJSIZE 1.0, 1.0',
    )

    equation_source = _equation_source('EQUATIONBLOCK Main "desc"')
    equation_picture = parse_source_text(equation_source, log_failures=False)
    assert equation_picture.modulecode is not None
    assert equation_picture.modulecode.equationblocks is not None
    equation = equation_picture.modulecode.equationblocks[0]
    _assert_span_starts_at(
        equation_source,
        equation.declaration_span,
        'EQUATIONBLOCK Main "desc"',
    )


# ---------------------------------------------------------------------------
# ModuleHeader layout omission
# ---------------------------------------------------------------------------


def test_module_header_layout_is_optional_and_roundtrips() -> None:
    source = (
        _HEADER
        + "BasePicture Invocation : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "   MT = MODULEDEFINITION DateCode_ 2\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*MT*);\n"
        + "SUBMODULES\n"
        + "   Inst Invocation : MT;\n"
        + "   Child Invocation : MODULEDEFINITION DateCode_ 3\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*Child*);\n"
        + "ENDDEF (*BasePicture*);\n"
    )

    picture, formatted = _round_trip(source)

    assert picture.header.invoke_coord is None
    assert picture.submodules[0].header.invoke_coord is None
    assert picture.submodules[1].header.invoke_coord is None
    assert "BasePicture Invocation : MODULEDEFINITION" in formatted
    assert "Inst Invocation : MT;" in formatted
    assert "Child Invocation : MODULEDEFINITION" in formatted
    assert "Invocation (" not in formatted


def test_module_header_without_layout_carries_no_arguments() -> None:
    source = _source(_MODULE_DEF, header_line="BasePicture Invocation : MODULEDEFINITION DateCode_ 1")
    picture = parse_source_text(source, log_failures=False)

    assert picture.header.invoke_coord is None
    assert picture.header.arguments.layer is None
    assert picture.header.invoke_coord_tails == []


# ---------------------------------------------------------------------------
# Module body sections
# ---------------------------------------------------------------------------


def _module_sections_source() -> str:
    lines = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: Sections"',
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1",
        "MODULEPARAMETERS",
        "   P: integer := 0;",
        "TYPEDEFINITIONS",
        "   Rec = RECORD DateCode_ 1",
        "      V: integer;",
        "   ENDDEF;",
        "TYPEDEFINITIONS",
        "   MT = MODULEDEFINITION DateCode_ 2",
        "   ModuleDef",
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
        "   ENDDEF (*MT*);",
        "LOCALVARIABLES",
        "   X: integer := 0;",
        "SUBMODULES",
        "   Child Invocation (0.0,0.0,0.0,1.0,1.0) : MT ( P => X );",
        "ModuleDef",
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
        "ModuleCode",
        "   EQUATIONBLOCK First :",
        "      X = 1;",
        "ModuleDef",
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.2 , 1.2 )",
        "ModuleCode",
        "ENDDEF (*BasePicture*);",
    ]
    return "\n".join(lines) + "\n"


def test_module_body_sections_preserve_kind_order_payloads_and_spans() -> None:
    source = _module_sections_source()
    picture, formatted = _round_trip(source)

    sections = picture.sections
    assert [section.kind for section in sections] == [
        "moduleparameters",
        "definitions",
        "definitions",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "moduledef",
        "modulecode",
    ]
    assert [section.definitions_kind for section in sections if section.kind == "definitions"] == [
        "record",
        "moduletype",
    ]

    (
        module_parameters,
        record_definitions,
        moduletype_definitions,
        locals_section,
        submodules,
        first_def,
        first_code,
        second_def,
        second_code,
    ) = sections
    assert [variable.name for variable in module_parameters.variables] == ["P"]
    assert [declaration.name for declaration in record_definitions.declarations] == ["Rec"]
    assert [declaration.name for declaration in moduletype_definitions.declarations] == ["MT"]
    assert isinstance(record_definitions.declarations[0], DataType)
    assert isinstance(moduletype_definitions.declarations[0], ModuleTypeDef)
    assert [variable.name for variable in locals_section.variables] == ["X"]
    assert [submodule.header.name for submodule in submodules.submodules] == ["Child"]
    assert isinstance(submodules.submodules[0], ModuleTypeInstance)
    assert first_def.moduledef is not None
    assert first_code.modulecode is not None
    assert first_code.modulecode.equationblocks is not None
    assert [equation.name for equation in first_code.modulecode.equationblocks] == ["First"]
    assert second_def.moduledef is not None
    assert second_def.moduledef.clipping_bounds == ((-1.0, -1.0), (1.2, 1.2))
    assert second_code.modulecode is not None
    assert second_code.modulecode.sequences is None
    assert second_code.modulecode.equationblocks is None

    assert [variable.name for variable in picture.moduleparameters] == ["P"]
    assert [datatype.name for datatype in picture.datatype_defs] == ["Rec"]
    assert [moduletype.name for moduletype in picture.moduletype_defs] == ["MT"]
    assert [variable.name for variable in picture.localvariables] == ["X"]
    assert [submodule.header.name for submodule in picture.submodules] == ["Child"]
    assert picture.moduledef is not None
    assert picture.modulecode is not None

    expected_lines = [5, 7, 11, 16, 18, 20, 22, 25, 27]
    expected_starts = [
        "MODULEPARAMETERS",
        "TYPEDEFINITIONS",
        "TYPEDEFINITIONS",
        "LOCALVARIABLES",
        "SUBMODULES",
        "ModuleDef",
        "ModuleCode",
        "ModuleDef",
        "ModuleCode",
    ]
    for section, line, start in zip(sections, expected_lines, expected_starts, strict=True):
        assert section.span is not None
        assert section.span.line == line
        assert section.span.column == 1
        assert section.span.end > section.span.start
        assert source[section.span.start :].startswith(start)

    reparsed = parse_source_text(formatted, log_failures=False)
    assert [section.kind for section in reparsed.sections] == [section.kind for section in sections]
    assert reparsed == picture


def test_repeated_definitions_and_variables_sections_roundtrip() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   RecA = RECORD DateCode_ 1\n"
        "      A: integer;\n"
        "   ENDDEF;\n"
        "LOCALVARIABLES\n"
        "   A: integer := 0;\n"
        "TYPEDEFINITIONS\n"
        "   RecB = RECORD DateCode_ 2\n"
        "      B: real;\n"
        "   ENDDEF;\n"
        "LOCALVARIABLES\n"
        "   B: real := 0.0;\n"
    )
    picture, _formatted = _round_trip(source)

    assert [section.kind for section in picture.sections] == [
        "definitions",
        "localvariables",
        "definitions",
        "localvariables",
    ]
    assert [declaration.name for declaration in picture.sections[0].declarations] == ["RecA"]
    assert [variable.name for variable in picture.sections[1].variables] == ["A"]
    assert [declaration.name for declaration in picture.sections[2].declarations] == ["RecB"]
    assert [variable.name for variable in picture.sections[3].variables] == ["B"]
    assert [datatype.name for datatype in picture.datatype_defs] == ["RecA", "RecB"]
    assert [variable.name for variable in picture.localvariables] == ["A", "B"]


def test_mixed_typedefinitions_occurrence_is_rejected() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      V: integer;\n"
        "   ENDDEF;\n"
        "   MT = MODULEDEFINITION DateCode_ 2\n"
        "   ENDDEF (*MT*);\n"
    )
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


def test_standalone_record_module_section_is_rejected() -> None:
    source = _source("LOCALVARIABLES\n   X: integer;\nRec = RECORD DateCode_ 1\n   V: integer;\nENDDEF;\n")
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


@pytest.mark.parametrize(
    "section",
    [
        "MODULEPARAMETERS\n",
        "LOCALVARIABLES\n",
        "SUBMODULES\n",
    ],
)
def test_empty_non_modulecode_sections_are_rejected(section: str) -> None:
    source = _source(section + _MODULE_DEF)
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


def test_module_body_sections_work_on_every_module_container() -> None:
    source = (
        _HEADER
        + "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        + "TYPEDEFINITIONS\n"
        + "   MT = MODULEDEFINITION DateCode_ 2\n"
        + "   MODULEPARAMETERS\n"
        + "      P: integer;\n"
        + "   LOCALVARIABLES\n"
        + "      L: integer;\n"
        + "   ModuleCode\n"
        + "      EQUATIONBLOCK Eq :\n"
        + "         L = 1;\n"
        + "   ENDDEF (*MT*);\n"
        + "SUBMODULES\n"
        + "   SingleChild Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 3\n"
        + "   LOCALVARIABLES\n"
        + "      S: integer;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*SingleChild*);\n"
        + "   FrameChild Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 4 (Frame_Module)\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*FrameChild*);\n"
        + "ENDDEF (*BasePicture*);\n"
    )

    picture, _formatted = _round_trip(source)

    moduletype = picture.moduletype_defs[0]
    single = picture.submodules[0]
    frame = picture.submodules[1]
    assert isinstance(moduletype, ModuleTypeDef)
    assert isinstance(single, SingleModule)
    assert isinstance(frame, FrameModule)
    assert [section.kind for section in moduletype.sections] == [
        "moduleparameters",
        "localvariables",
        "modulecode",
    ]
    assert moduletype.moduledef is None
    assert moduletype.modulecode is not None
    assert [section.kind for section in single.sections] == ["localvariables", "moduledef"]
    assert single.modulecode is None
    assert [section.kind for section in frame.sections] == ["moduledef"]
    assert frame.moduledef is not None


def test_module_body_omitted_module_def_and_empty_module_code() -> None:
    source = _source(
        "LOCALVARIABLES\n   X: integer := 0;\nModuleCode\n   EQUATIONBLOCK First :\n      X = 1;\nModuleCode\n"
    )
    picture, formatted = _round_trip(source)

    assert picture.moduledef is None
    assert [section.kind for section in picture.sections] == ["localvariables", "modulecode", "modulecode"]
    first = picture.sections[1].modulecode
    empty = picture.sections[2].modulecode
    assert first is not None
    assert empty is not None
    assert first.equationblocks is not None
    assert [equation.name for equation in first.equationblocks] == ["First"]
    assert empty.sequences is None
    assert empty.equationblocks is None
    assert sum(1 for line in formatted.splitlines() if line.strip() == "ModuleCode") == 2


def test_module_code_can_repeat_without_a_module_def() -> None:
    source = _source("ModuleCode\n   EQUATIONBLOCK First :\n      Sink = 1;\nLOCALVARIABLES\n   Sink: integer := 0;\n")
    picture, _formatted = _round_trip(source)

    assert picture.moduledef is None
    assert [section.kind for section in picture.sections] == ["modulecode", "localvariables"]


# ---------------------------------------------------------------------------
# Missing semicolons
# ---------------------------------------------------------------------------


def _invocation_without_semicolon() -> str:
    return _source(
        "TYPEDEFINITIONS\n"
        "   MT = MODULEDEFINITION DateCode_ 2\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*MT*);\n"
        "SUBMODULES\n"
        "   Child Invocation : MT\n" + _MODULE_DEF
    )


def test_missing_final_invocation_semicolon_is_rejected() -> None:
    with pytest.raises(UnexpectedInput):
        parse_source_text(_invocation_without_semicolon(), log_failures=False)


def test_missing_base_picture_enddef_semicolon_is_rejected() -> None:
    source = (
        _HEADER + "BasePicture Invocation : MODULEDEFINITION DateCode_ 1\n" + _MODULE_DEF + "ENDDEF (*BasePicture*)\n"
    )
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


def test_missing_record_semicolon_is_rejected() -> None:
    source = _source("TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 1\n      V: integer;\n   ENDDEF\n" + _MODULE_DEF)
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


# ---------------------------------------------------------------------------
# Repeated unary and NOT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("expression", ["--X", "- -X", "-+X", "++X", "+-X"])
def test_repeated_unary_operator_without_parentheses_is_rejected(expression: str) -> None:
    source = _equations_source(f"      Sink = {expression};\n")
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


@pytest.mark.parametrize(
    ("expression", "outer_op", "inner_op"),
    [
        ("-(-X)", "-", "-"),
        ("-(+X)", "-", "+"),
        ("+(-X)", "+", "-"),
        ("+(+X)", "+", "+"),
    ],
)
def test_parenthesised_repeated_unary_records_nested_operators(expression: str, outer_op: str, inner_op: str) -> None:
    source = _equations_source(f"      Sink = {expression};\n")
    picture = parse_source_text(source, log_failures=False)

    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    statement = picture.modulecode.equationblocks[0].code[0]
    assert isinstance(statement, Assignment)
    value = statement.value
    assert isinstance(value, UnaryOp)
    assert value.op == outer_op
    assert isinstance(value.operand, UnaryOp)
    assert value.operand.op == inner_op
    assert isinstance(value.operand.operand, VarRef)
    assert value.operand.operand.name == "X"
    _assert_span_points_at(source, value.span, expression)
    _assert_span_points_at(source, value.operand.span, expression[2:-1])


def test_nested_not_requires_parentheses_and_records_nested_operator() -> None:
    source = _equations_source("      Flag = NOT (NOT Flag);\n")
    picture = parse_source_text(source, log_failures=False)

    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    statement = picture.modulecode.equationblocks[0].code[0]
    assert isinstance(statement, Assignment)
    value = statement.value
    assert isinstance(value, NotOp)
    assert isinstance(value.operand, NotOp)
    assert isinstance(value.operand.operand, VarRef)
    assert value.operand.operand.name == "Flag"

    with pytest.raises(UnexpectedInput):
        parse_source_text(_equations_source("      Flag = NOT NOT Flag;\n"), log_failures=False)


def test_formatter_parenthesises_nested_unary_and_not_for_reparse() -> None:
    unary = UnaryOp("-", UnaryOp("-", VarRef("X")))
    not_expr = NotOp(NotOp(VarRef("Flag")))
    formatted_unary = format_expr(unary)
    formatted_not = format_expr(not_expr)

    assert "(" in formatted_unary and ")" in formatted_unary
    assert formatted_unary.count("-") == 2
    assert "(" in formatted_not and ")" in formatted_not
    unary_source = _equations_source(f"      Sink = {formatted_unary};\n      Flag = {formatted_not};\n")
    reparsed = parse_source_text(unary_source, log_failures=False)
    assert reparsed.modulecode is not None
    assert reparsed.modulecode.equationblocks is not None
    statements = reparsed.modulecode.equationblocks[0].code
    assert isinstance(statements[0], Assignment)
    assert statements[0].value == unary
    assert isinstance(statements[1], Assignment)
    assert statements[1].value == not_expr

    source = _equations_source("      Sink = -(-X);\n      Flag = NOT (NOT Flag);\n")
    picture, formatted = _round_trip(source)
    assert "(" in formatted and ")" in formatted
    reparsed_round_trip = parse_source_text(formatted, log_failures=False)
    assert reparsed_round_trip == picture


# ---------------------------------------------------------------------------
# Mapping targets and sources
# ---------------------------------------------------------------------------


def _single_mapping(target_and_source: str) -> tuple[BasePicture, VarRef]:
    picture = parse_source_text(_mapping_program(target_and_source), log_failures=False)
    assert len(picture.submodules) == 1
    instance = picture.submodules[0]
    assert isinstance(instance, ModuleTypeInstance)
    assert len(instance.parametermappings) == 1
    mapping = instance.parametermappings[0]
    assert mapping.target.segments
    return picture, mapping.target


def test_mapping_target_is_one_formal_identifier() -> None:
    _picture, target = _single_mapping("P => Source")

    assert target.name == "P"
    assert target.segments == (IdentifierSegment("P", False),)


def test_quoted_mapping_target_keeps_a_period_inside_one_segment() -> None:
    _picture, target = _single_mapping("'P.Field' => Source")

    assert target.name == "'P.Field'"
    assert target.segments == (IdentifierSegment("'P.Field'", True),)


def test_mapping_source_keeps_dotted_state_and_quoted_period_segments() -> None:
    picture = parse_source_text(
        _mapping_program("P => Record.Field:Old"),
        log_failures=False,
    )
    instance = picture.submodules[0]
    assert isinstance(instance, ModuleTypeInstance)
    mapping = instance.parametermappings[0]
    assert mapping.source is not None
    assert mapping.source.name == "Record.Field"
    assert mapping.source.state == "old"
    assert mapping.source.segments == (
        IdentifierSegment("Record", False),
        IdentifierSegment("Field", False),
    )

    quoted_picture = parse_source_text(
        _mapping_program("P => 'A.B'.C"),
        log_failures=False,
    )
    quoted_instance = quoted_picture.submodules[0]
    assert isinstance(quoted_instance, ModuleTypeInstance)
    quoted_mapping = quoted_instance.parametermappings[0]
    assert quoted_mapping.source is not None
    assert quoted_mapping.source.name == "'A.B'.C"
    assert quoted_mapping.source.segments == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )


@pytest.mark.parametrize(
    "mapping",
    [
        "P.Field => Source",
        "P:Old => Source",
        "'P.Field':Old => Source",
    ],
)
def test_dotted_or_state_mapping_target_is_rejected(mapping: str) -> None:
    with pytest.raises(UnexpectedInput):
        parse_source_text(_mapping_program(mapping), log_failures=False)


def test_mapping_target_and_source_spelling_roundtrip() -> None:
    source = _mapping_program("'P.Field' => Record.Field:Old")
    picture, formatted = _round_trip(source)

    instance = picture.submodules[0]
    assert isinstance(instance, ModuleTypeInstance)
    assert instance.parametermappings[0].target.name == "'P.Field'"
    assert "'P.Field' => Record.Field:Old" in formatted


# ---------------------------------------------------------------------------
# Time_Value and Duration_Value quoted content
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declaration",
    [
        "   T: time := Time_Value;",
        "   D: duration := Duration_Value;",
    ],
)
def test_bare_time_and_duration_markers_are_rejected_in_declarations(declaration: str) -> None:
    source = _source("LOCALVARIABLES\n" + declaration + "\n")
    with pytest.raises(UnexpectedInput):
        parse_source_text(source, log_failures=False)


@pytest.mark.parametrize(
    "mapping",
    [
        "P => Time_Value",
        "P => Duration_Value",
    ],
)
def test_bare_time_and_duration_markers_are_rejected_in_mappings(mapping: str) -> None:
    with pytest.raises(UnexpectedInput):
        parse_source_text(_mapping_program(mapping), log_failures=False)


def test_quoted_time_and_duration_declarations_roundtrip() -> None:
    source = _source(
        "LOCALVARIABLES\n"
        '   T: time := Time_Value "2026-01-01-00:00:00.000";\n'
        '   D: duration := Duration_Value "500ms";\n'
    )
    picture, formatted = _round_trip(source)

    time_variable, duration_variable = picture.localvariables
    assert time_variable.init_value == {"Time_Value": "2026-01-01-00:00:00.000"}
    assert duration_variable.init_is_duration is True
    assert duration_variable.init_value == "500ms"
    assert 'Time_Value "2026-01-01-00:00:00.000"' in formatted
    assert 'Duration_Value "500ms"' in formatted


@pytest.mark.parametrize(
    ("mapping", "expected_literal", "is_duration", "expected_text"),
    [
        ('P => Time_Value "1h"', {"Time_Value": "1h"}, False, 'P => Time_Value "1h"'),
        ('P => Duration_Value "5m"', "5m", True, 'P => Duration_Value "5m"'),
    ],
)
def test_quoted_time_and_duration_mappings_roundtrip(
    mapping: str,
    expected_literal: object,
    is_duration: bool,
    expected_text: str,
) -> None:
    source = _mapping_program(mapping)
    picture, formatted = _round_trip(source)

    instance = picture.submodules[0]
    assert isinstance(instance, ModuleTypeInstance)
    parsed_mapping = instance.parametermappings[0]
    assert parsed_mapping.source_literal == expected_literal
    assert parsed_mapping.is_duration is is_duration
    assert expected_text in formatted


# ---------------------------------------------------------------------------
# Identifier segments
# ---------------------------------------------------------------------------


def test_parsed_reference_carries_identifier_segments() -> None:
    source = _equations_source("      Sink = Rec.'x.y';\n      Sink = 'A.B'.C;\n")
    picture = parse_source_text(source, log_failures=False)
    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    first, second = picture.modulecode.equationblocks[0].code
    assert isinstance(first, Assignment)
    assert isinstance(second, Assignment)
    assert isinstance(first.value, VarRef)
    assert first.value.segments == (
        IdentifierSegment("Rec", False),
        IdentifierSegment("'x.y'", True),
    )
    assert isinstance(second.value, VarRef)
    assert second.value.segments == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )
    assert parse_identifier_segments("'A.B'.C") == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )


# ---------------------------------------------------------------------------
# Confidence checks for model references used above
# ---------------------------------------------------------------------------


def test_wave2_models_are_reachable_from_the_ast_surface() -> None:
    assert ModuleSection is not None
    assert ModuleHeader(name="Bare", invoke_coord=None).invoke_coord is None
    assert Sequence(name="S", type="SEQUENCE", description="").description == ""
    assert Equation(name="E", description="").description == ""
    assert parse_identifier_segments("A.B") == (
        IdentifierSegment("A", False),
        IdentifierSegment("B", False),
    )
