from pathlib import Path

from sattline_parser import parse_source_file, parse_source_text
from sattline_parser.formatting import formatter
from sattline_parser.models import ast_model
from sattline_parser.models.ast_model import IntLiteral
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)

_CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "valid"


class _FallbackNode:
    """A node the formatter has no typed branch for."""

    def __str__(self) -> str:
        return "FallbackNode"


_PROGRAM_TEMPLATE = """\"SyntaxVersion\"
\"OriginalFileDate\"
\"ProgramDate\"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
{body}
ENDDEF (*BasePicture*);
"""


def _round_trip(code: list[object]) -> list[object]:
    """Format statements, parse them back, and return the parsed code list."""
    body = "\n".join(formatter.format_expr(item) for item in code)
    picture = parse_source_text(_PROGRAM_TEMPLATE.format(body=body))
    module_code = picture.modulecode
    assert module_code is not None
    equationblocks = module_code.equationblocks
    assert equationblocks is not None
    return list(equationblocks[0].code)


def test_format_list_handles_empty_and_inline_rendering() -> None:
    assert formatter.format_list([]) == "[]"

    rendered = formatter.format_list(["A", "B"], inline_if_singleline=True)
    assert rendered == "[A, B]"


def test_format_list_aligns_variable_like_rows() -> None:
    vars_like = [
        ast_model.Variable(name="A", datatype="integer", global_var=True),
        ast_model.Variable(name="Longer", datatype="string", const=True, state=True),
    ]

    rendered = formatter.format_list(vars_like)

    assert rendered.startswith("[\n")
    assert "Name:" in rendered
    assert "Datatype:" in rendered
    assert "Global:" in rendered


def test_format_optional_and_literal_expression_rendering() -> None:
    assert formatter.format_optional(None) == "None"
    assert formatter.format_optional(5) == "5"

    assert formatter.format_expr(VarRef("MyVar")) == "MyVar"
    assert formatter.format_expr("Text") == '"Text"'
    assert formatter.format_expr(True) == "True"


def test_format_expr_handles_statements_and_operators() -> None:
    statement = Assignment(VarRef("A"), IntLiteral(4))
    if_stmt = IfStmt(
        branches=(
            (True, (statement,)),
            (False, (Assignment(VarRef("B"), IntLiteral(2)),)),
        ),
        else_block=(Assignment(VarRef("C"), IntLiteral(3)),),
    )
    ternary_expr = TernaryOp(branches=((True, "X"),), else_expr="Y")

    rendered_if = formatter.format_expr(if_stmt)
    rendered_ternary = formatter.format_expr(ternary_expr)
    rendered_or = formatter.format_expr(BoolOp("OR", ("A", "B")))
    rendered_and = formatter.format_expr(BoolOp("AND", ("A", "B")))
    rendered_not = formatter.format_expr(NotOp("A"))
    rendered_compare = formatter.format_expr(Compare("A", ">", 1))
    rendered_add = formatter.format_expr(BinOp(1, "+", 2))
    rendered_mul = formatter.format_expr(BinOp(2, "*", 3))
    rendered_call = formatter.format_expr(FuncCall("Fn", (IntLiteral(1), "x")))
    rendered_fallback = formatter.format_expr(("unknown-op", 1))

    assert "IF True" in rendered_if
    assert "ELSIF False" in rendered_if
    assert "ELSE" in rendered_if
    assert "ENDIF" in rendered_if
    assert "THEN" in rendered_ternary
    assert '"A" OR' in rendered_or
    assert '"A" AND' in rendered_and
    assert rendered_not == 'NOT("A")'
    assert rendered_compare == '"A" > 1'
    assert rendered_add == "(1 + 2)"
    assert rendered_mul == "(2 * 3)"
    assert rendered_call == 'Fn(1, "x")'
    assert rendered_fallback.startswith("('unknown-op', 1)")


def test_format_seq_nodes_renders_all_node_types() -> None:
    assign_stmt = Assignment(VarRef("A"), IntLiteral(1))
    step = ast_model.SFCStep(
        kind="init",
        name="Start",
        code=ast_model.SFCCodeBlocks(
            enter=[assign_stmt],
            active=[Assignment(VarRef("B"), IntLiteral(2))],
            exit=[Assignment(VarRef("C"), IntLiteral(3))],
        ),
    )
    forked_step = ast_model.SFCStep(
        kind="step",
        name="Forked",
        code=ast_model.SFCCodeBlocks(),
        fork=ast_model.SFCFork(targets=("Z",), has_break=True),
    )
    nodes = [
        step,
        ast_model.SFCTransition(name="T1", condition=True),
        ast_model.SFCTransition(name="T2", condition=None),
        ast_model.SFCAlternative(
            branches=[[ast_model.SFCStep(kind="step", name="BranchStep", code=ast_model.SFCCodeBlocks())]]
        ),
        ast_model.SFCParallel(
            branches=[[ast_model.SFCStep(kind="step", name="ParStep", code=ast_model.SFCCodeBlocks())]]
        ),
        ast_model.SFCSubsequence(
            name="Sub", body=[ast_model.SFCTransition(name="Inner", condition=True)], kind="sequence"
        ),
        ast_model.SFCSubsequence(
            name=None,
            body=[ast_model.SFCStep(kind="step", name="InnerStep", code=ast_model.SFCCodeBlocks())],
            kind="substep",
        ),
        ast_model.SFCTransitionSub(name="TS", body=[ast_model.SFCTransition(name="TSub", condition=None)]),
        forked_step,
        _FallbackNode(),
    ]

    rendered = formatter.format_seq_nodes(nodes)

    assert "InitStep Start" in rendered
    assert "Transition T1 WAIT_FOR True" in rendered
    assert "Alternative:" in rendered
    assert "EndAlternative" in rendered
    assert "Parallel:" in rendered
    assert "EndParallel" in rendered
    assert "Subsequence Sub:" in rendered
    assert "EndSubsequence" in rendered
    assert "TransitionSub TS:" in rendered
    assert "EndTransitionSub" in rendered
    assert "Transition T2" in rendered
    assert "Fork to Z Break" in rendered
    assert "Substep:" in rendered
    assert "EndSubstep" in rendered


def test_format_expr_handles_new_typed_expression_nodes() -> None:
    assert formatter.format_expr(VarRef("Pump.State")) == "Pump.State"
    assert formatter.format_expr(VarRef("X", state="old")) == "X:Old"
    assert formatter.format_expr(VarRef("X", state="new")) == "X:New"
    assert formatter.format_expr(Assignment(VarRef("A"), 1)) == "A = 1"
    assert formatter.format_expr(FuncCallStmt(FuncCall("Reset", ()))) == "Reset()"
    assert formatter.format_expr(BoolOp("OR", (VarRef("A"), VarRef("B")))) == "A OR \nB"
    assert formatter.format_expr(BoolOp("AND", (VarRef("A"), VarRef("B")))) == "A AND \nB"
    assert formatter.format_expr(NotOp(VarRef("X"))) == "NOT(X)"
    assert formatter.format_expr(Compare(VarRef("A"), ">", 0)) == "A > 0"
    assert formatter.format_expr(BinOp(VarRef("A"), "+", 1)) == "(A + 1)"
    assert formatter.format_expr(UnaryOp("-", VarRef("X"))) == "-X"
    assert formatter.format_expr(FuncCall("Get", (VarRef("A"),))) == "Get(A)"
    ternary = TernaryOp(branches=((VarRef("C"), VarRef("A")),), else_expr=VarRef("B"))
    rendered_t = formatter.format_expr(ternary)
    assert "IF C" in rendered_t and "THEN" in rendered_t and "ELSE" in rendered_t

    if_stmt = IfStmt(
        branches=((VarRef("Cond"), (Assignment(VarRef("X"), 1),)),),
        else_block=(Assignment(VarRef("X"), 0),),
    )
    rendered_if = formatter.format_expr(if_stmt)
    assert "IF Cond" in rendered_if and "THEN" in rendered_if and "ELSE" in rendered_if


def test_formatted_precedence_round_trips() -> None:
    expressions = (
        BoolOp("AND", (BoolOp("OR", (VarRef("A"), VarRef("B"))), VarRef("C"))),
        Compare(VarRef("A"), "==", BoolOp("AND", (VarRef("B"), VarRef("C")))),
        BinOp(BoolOp("OR", (VarRef("A"), VarRef("B"))), "+", 1),
        UnaryOp("-", Compare(VarRef("A"), "==", VarRef("B"))),
        UnaryOp("-", UnaryOp("-", VarRef("A"))),
        Compare(NotOp(VarRef("A")), "==", VarRef("B")),
        BoolOp("AND", (VarRef("A"), BoolOp("AND", (VarRef("B"), VarRef("C"))))),
        BoolOp(
            "AND",
            (
                TernaryOp(branches=((VarRef("Cond"), VarRef("A")),), else_expr=VarRef("B")),
                VarRef("C"),
            ),
        ),
    )

    for expression in expressions:
        code = _round_trip([Assignment(VarRef("Result"), expression)])
        assert code == [Assignment(VarRef("Result"), expression)]


def test_format_expr_parenthesises_a_lower_precedence_boolean_child() -> None:
    expression = BoolOp("AND", (BoolOp("OR", (VarRef("A"), VarRef("B"))), VarRef("C")))

    assert formatter.format_expr(expression) == "(A OR \nB) AND \nC"


def test_formatted_control_flow_parses_back_to_the_same_tree() -> None:
    picture = parse_source_file(_CORPUS / "ControlFlow.s")
    module_code = picture.modulecode
    assert module_code is not None
    equationblocks = module_code.equationblocks
    assert equationblocks is not None
    equation = equationblocks[0]

    assert _round_trip(list(equation.code)) == list(equation.code)


def test_formatted_state_suffix_round_trips() -> None:
    assert formatter.format_expr(VarRef("X", state="old")) == "X:Old"

    code = _round_trip([Assignment(VarRef("X", state="old"), 1)])

    assert code == [Assignment(VarRef("X", state="old"), 1)]


def test_formatted_string_literal_round_trips() -> None:
    text = 'say "hi"'
    assert formatter.format_expr(text) == '"say ""hi"""'

    code = _round_trip([Assignment(VarRef("Message"), text)])

    assert code == [Assignment(VarRef("Message"), text)]


def test_formatted_comment_round_trips() -> None:
    comment = CodeComment("(* kept *)")

    code = _round_trip([comment])

    assert code == [comment]
