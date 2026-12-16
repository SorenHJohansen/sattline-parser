"""Focused coverage for formatter, payload, and interact mixin edge branches."""

from __future__ import annotations

from sattline_parser.ast import (
    CodeComment,
    ColourSpec,
    ProcedureCall,
    TailedClause,
    VarTail,
)
from sattline_parser.formatting import formatter
from sattline_parser.formatting import source as fmt
from sattline_parser.models.expressions import Assignment, IfStmt, VarRef
from sattline_parser.transformer._graphics_interact_mixin import _tails_of
from sattline_parser.transformer._payloads import CommonProperties

from ._parser_core_test_support import _GraphicsHarness


def test_if_body_preserves_comment_statements() -> None:
    statement = IfStmt(
        branches=((VarRef("Cond"), (CodeComment("(* note *)"), Assignment(VarRef("X"), 1))),),
        else_block=(CodeComment("(* else *)"),),
    )

    assert formatter.format_expr(statement) == ("IF Cond\nTHEN\n    (* note *)\n    X = 1\nELSE\n    (* else *)\nENDIF")


def test_entry_tails_for_a_procedure_call_are_its_arguments() -> None:
    argument = VarTail("in", "Arg")

    assert fmt._entry_tails(ProcedureCall("Call", (argument,))) == (argument,)


def test_common_properties_tails_flatten_colour_tails() -> None:
    tail = VarTail("in", "ColourTail")
    colour = ColourSpec(kind="fill", width=TailedClause("Width_", 1, tail))

    assert CommonProperties(colours=(colour,)).tails == (tail,)


def test_tails_of_a_procedure_call_returns_its_arguments() -> None:
    argument = VarTail("out", "Result")

    assert _tails_of(ProcedureCall("Call", (argument,))) == [argument]


def test_interact_type_simple_accepts_a_plain_string_after_a_non_string() -> None:
    mixin = _GraphicsHarness()

    assert mixin.interact_type_simple([1, "Button_"]) == "Button_"
