from __future__ import annotations

from typing import Protocol, runtime_checkable

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedInput

from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser.api import create_parser
from sattline_parser.models.ast_model import CodeComment, SingleModule, SourceSpan
from sattline_parser.models.expressions import Assignment
from sattline_parser.transformer._comments_mixin import build_code_comment, code_comments_from_run

from .._typing_support import assert_isinstance
from ._parser_core_test_support import _repo_path


@runtime_checkable
class _TextParser(Protocol):
    def parse(self, text: str) -> Tree[Token]: ...


def _tree(data: str, *children: Token | Tree[Token]) -> Tree[Token]:
    return Tree(data, list(children))


def test_comment_run_helpers_build_code_comments() -> None:
    inner = [Token("COMMENT_START", "(*"), Token("COMMENT_TEXT", " note "), Token("COMMENT_END", "*)")]
    comment = _tree("comment", *inner)

    assert [c.text for c in code_comments_from_run(_tree("comments", comment))] == ["(* note *)"]
    assert [c.text for c in code_comments_from_run(comment)] == ["(* note *)"]
    assert code_comments_from_run(["not a tree"]) == []
    assert code_comments_from_run(_tree("other")) == []

    empty = build_code_comment(_tree("comment"))
    assert empty.text == ""
    assert empty.span is None

    positioned = _tree("comment", Token("COMMENT_TEXT", "x", start_pos=10, line=2, column=3, end_pos=11))
    assert build_code_comment(positioned).span == SourceSpan(start=10, end=11, line=2, column=3)

    with pytest.raises(ValueError, match="structural comment tree"):
        build_code_comment("nope")


def test_code_comment_dataclass_exposes_full_text_and_inner_content() -> None:
    comment = CodeComment(text="(* outer (* nested *) text *)", span=SourceSpan(start=0, end=26, line=3, column=5))

    assert comment.content == " outer (* nested *) text "
    assert str(comment) == "(* outer (* nested *) text *)"
    assert comment.span == SourceSpan(start=0, end=26, line=3, column=5)
    assert CodeComment("plain").content == "plain"


def test_module_header_captures_description_comments() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture (* before invoke *) Invocation (* after invoke *) (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    bp = parser_core_parse_source_text(code)

    assert [c.text for c in bp.header.description_comments] == [
        "(* before invoke *)",
        "(* after invoke *)",
    ]
    assert bp.header.description_comments[0].content == " before invoke "


def test_base_picture_and_modules_capture_end_comments() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
    BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
    SUBMODULES
        Child Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 2
        ModuleDef
        ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
        ENDDEF (*child end*);
    ModuleDef
    ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
    ENDDEF (*root end*);
    """
    bp = parser_core_parse_source_text(code)

    assert [c.text for c in bp.trailing_comments] == ["(*root end*)"]
    child = bp.submodules[0]
    assert isinstance(child, SingleModule)
    assert [c.text for c in child.trailing_comments] == ["(*child end*)"]


def test_record_and_moduletype_definition_capture_role_comments() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
    TYPEDEFINITIONS
    Rec1 = RECORD DateCode_ 2
        A: integer;
    ENDDEF (*rec end*);
TYPEDEFINITIONS
    Type1 (* type desc *) = MODULEDEFINITION DateCode_ 3
        ModuleDef
        ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
        ENDDEF (*type end*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    bp = parser_core_parse_source_text(code)

    record = bp.datatype_defs[0]
    assert [c.text for c in record.trailing_comments] == ["(*rec end*)"]

    moduletype = bp.moduletype_defs[0]
    assert [c.text for c in moduletype.description_comments] == ["(* type desc *)"]
    assert [c.text for c in moduletype.trailing_comments] == ["(*type end*)"]


def test_modulecode_equation_block_preserves_code_comments() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
    ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        (* top comment *)
        A = 1;
        (* inline equation comment *)
ENDDEF (*BasePicture*);
"""
    bp = parser_core_parse_source_text(code)

    assert bp.modulecode is not None

    equation = bp.modulecode.equationblocks[0] if bp.modulecode.equationblocks else None
    assert equation is not None
    comment_items = [x for x in equation.code if isinstance(x, CodeComment)]
    assert [c.text for c in comment_items] == ["(* top comment *)", "(* inline equation comment *)"]


def test_header_metadata_is_reachable_from_the_root() -> None:
    """Every header line and the change description reach the AST."""
    source = _repo_path("tests", "fixtures", "corpus", "valid", "HeaderMetadata.s").read_text(encoding="utf-8")
    bp = parser_core_parse_source_text(source)

    header = bp.header_info
    assert header is not None
    assert header.syntax_version == "3.1"
    assert header.original_file_date == "2026-11-15-08:00:00.000"
    assert header.program_date == "2026-11-15-10:30:00.000"
    # The case-insensitive ``Name:`` field still drives the convenience view.
    assert header.program_name == "HeaderMetadata"
    assert bp.program_name == "HeaderMetadata"
    description = header.description
    assert isinstance(description, CodeComment)
    assert description.span is not None and description.span.line == 4
    assert description.text.startswith("(* A header with every field written:")


def test_comments_at_discard_sites_do_not_corrupt_ast() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
(* header line comment *)
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
(* moduledef comment *)
ENDDEF (* end comment *);
"""
    bp = parser_core_parse_source_text(code)

    assert bp.program_name is None
    assert bp.moduledef is not None
    assert bp.moduledef.clipping_bounds == ((-1.0, -1.0), (1.0, 1.0))
    assert [c.text for c in bp.trailing_comments] == ["(* end comment *)"]


def test_nested_comments_roundtrip_as_single_code_comment() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        (* outer (* nested *) comment *)
        A = 1;
ENDDEF (*BasePicture*);
"""
    bp = parser_core_parse_source_text(code)

    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    comment_items = [x for x in equation.code if isinstance(x, CodeComment)]
    assert [c.text for c in comment_items] == ["(* outer (* nested *) comment *)"]
    assert comment_items[0].content == " outer (* nested *) comment "


def test_comment_stmt_in_equation_block_is_treated_as_null_statement() -> None:
    code = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    X: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        (* comment as statement *);
        X = 1;
ENDDEF (*BasePicture*);
"""
    bp = parser_core_parse_source_text(code)

    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    comment_items = [x for x in equation.code if isinstance(x, CodeComment)]
    assert [c.text for c in comment_items] == ["(* comment as statement *)"]


def test_comments_are_legal_between_statements_and_preserved_as_code_comment() -> None:
    # Comments are explicit grammar elements at statement boundaries; they are
    # NOT whitespace that the lexer drops. A comment between two statements
    # must parse and be preserved as a CodeComment in the AST in order.
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "    X: integer := 0;\n"
        "    Y: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "        X = 1;\n"
        "        (* comment between statements *)\n"
        "        Y = 2;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(code)
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    assert isinstance(equation.code[0], Assignment)
    assert isinstance(equation.code[1], CodeComment)
    assert equation.code[1].text == "(* comment between statements *)"
    assert isinstance(equation.code[2], Assignment)


def test_comments_are_illegal_inside_an_expression() -> None:
    # A comment inside an expression is NOT legal: comments are not whitespace
    # and the grammar permits them only at explicit positions.
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "    X: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "        X = 1 (* comment inside expression *) + 2;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    with pytest.raises(UnexpectedInput):
        parser_core_parse_source_text(code)
    # Same rejection through the raw parser: comments are not whitespace.
    with pytest.raises(UnexpectedInput):
        assert_isinstance(create_parser(), _TextParser).parse(code)


def test_comments_are_illegal_between_operands_and_operator() -> None:
    code = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "    X: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "        X = 1 + (* comment *) 2;\n"
        "ENDDEF (*BasePicture*);\n"
    )
    with pytest.raises(UnexpectedInput):
        parser_core_parse_source_text(code)
