from sattline_parser.formatting.formatter import format_expr, format_list, format_optional, format_seq_nodes
from sattline_parser.models.ast_model import (
    IntLiteral,
    SFCAlternative,
    SFCCodeBlocks,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    IfStmt,
    NotOp,
    TernaryOp,
    VarRef,
)


class _FallbackNode:
    """An untyped node the formatter renders through ``str``."""

    def __str__(self) -> str:
        return "fallback"


def test_formatter_helpers_cover_variable_lists_optionals_and_expression_shapes() -> None:
    variables = [
        Variable(name="Alpha", datatype="integer", global_var=True, const=False, state=False, init_value=1),
        Variable(name="Beta", datatype="real", global_var=False, const=True, state=True, init_value=None),
    ]
    if_stmt = IfStmt(
        branches=(
            (VarRef("A"), (Assignment(VarRef("B"), IntLiteral(1)),)),
            (VarRef("C"), (Assignment(VarRef("D"), IntLiteral(2)),)),
        ),
        else_block=(Assignment(VarRef("E"), IntLiteral(3)),),
    )
    ternary_expr = TernaryOp(branches=((VarRef("Cond"), VarRef("Left")),), else_expr=VarRef("Right"))

    assert format_list([], inline_if_singleline=True) == "[]"
    assert "Name: 'Alpha'" in format_list(variables)
    assert format_list([1, "two"], inline_if_singleline=True) == "[1, two]"
    assert format_list(["one\ntwo"], inline_if_singleline=True).startswith("[\n")
    assert format_optional(None) == "None"
    assert format_optional(5) == "5"
    assert format_expr(Assignment(VarRef("Counter"), IntLiteral(1))) == "Counter = 1"
    assert format_expr(VarRef("Value")) == "Value"
    assert format_expr("hello") == '"hello"'
    assert format_expr(Assignment(VarRef("Value"), IntLiteral(5))) == "Value = 5"
    assert "ELSIF C" in format_expr(if_stmt)
    assert "ELSE" in format_expr(if_stmt)
    assert "ENDIF" in format_expr(ternary_expr)
    assert format_expr(BoolOp("OR", (True, False))) == "True OR \nFalse"
    assert format_expr(BoolOp("AND", (True, False))) == "True AND \nFalse"
    assert format_expr(NotOp(VarRef("Flag"))) == "NOT(Flag)"
    assert format_expr(Compare(VarRef("A"), ">", 1)) == "A > 1"
    assert format_expr(BinOp(1, "+", 2)) == "(1 + 2)"
    assert format_expr(BinOp(2, "*", 3)) == "(2 * 3)"
    assert format_expr(FuncCall("CopyVariable", (VarRef("A"), IntLiteral(1)))) == "CopyVariable(A, 1)"
    assert "('mystery', 1, 2)" in format_expr(("mystery", 1, 2))
    assert format_expr(_FallbackNode()) != ""


def test_format_seq_nodes_covers_sfc_rendering_variants() -> None:
    assign_stmt = Assignment(VarRef("Out"), IntLiteral(1))
    nodes = [
        SFCStep(
            kind="init",
            name="InitA",
            code=SFCCodeBlocks(enter=[assign_stmt], active=[assign_stmt], exit=[assign_stmt]),
        ),
        SFCTransition(name="ToRun", condition=VarRef("Ready")),
        SFCAlternative(branches=[[SFCStep(kind="step", name="BranchA", code=SFCCodeBlocks())]]),
        SFCParallel(branches=[[SFCStep(kind="step", name="P1", code=SFCCodeBlocks())]]),
        SFCSubsequence(name="SubA", body=[]),
        SFCSubsequence(name="SubStepA", body=[], kind="substep"),
        SFCTransitionSub(name="TransA", body=[]),
        SFCStep(kind="step", name="Forked", code=SFCCodeBlocks(), fork=SFCFork(targets=("NextStep",))),
        "fallback-node",
    ]

    rendered = format_seq_nodes(nodes)

    assert "InitStep InitA" in rendered
    assert "Enter:" in rendered
    assert "Active:" in rendered
    assert "Exit:" in rendered
    assert "Transition ToRun WAIT_FOR Ready" in rendered
    assert "Alternative:" in rendered
    assert "EndAlternative" in rendered
    assert "Parallel:" in rendered
    assert "EndParallel" in rendered
    assert "Subsequence SubA:" in rendered
    assert "EndSubsequence" in rendered
    assert "TransitionSub TransA:" in rendered
    assert "EndTransitionSub" in rendered
    assert "Fork to NextStep" in rendered
    assert "Substep SubStepA:" in rendered
    assert "fallback-node" in rendered
