"""Rule filtering for the single-source validator."""

from __future__ import annotations

import pytest

from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    Equation,
    ModuleCode,
    ModuleHeader,
    Variable,
)
from sattline_parser.models.expressions import BoolOp, UnaryOp, VarRef
from sattline_parser.validation import (
    DiagnosticCode,
    UnknownRuleError,
    filter_diagnostics,
    validate_basepicture,
)


def _bp() -> BasePicture:
    equation = Equation(
        name="Main",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            Assignment(VarRef("Sink"), UnaryOp("-", VarRef("Flag"))),
            Assignment(VarRef("Sink"), BoolOp("AND", (1, 2))),
        ],
    )
    picture = BasePicture(
        header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        localvariables=[
            Variable(name="Sink", datatype="integer"),
            Variable(name="Flag", datatype="boolean"),
        ],
    )
    picture.modulecode = ModuleCode(equationblocks=[equation])
    return picture


def test_validate_basepicture_filters_by_rule_id_and_name() -> None:
    bp = _bp()
    all_diagnostics = validate_basepicture(bp)
    assert [diagnostic.code for diagnostic in all_diagnostics] == [
        DiagnosticCode.OPERAND_NOT_NUMERIC,
        DiagnosticCode.ASSIGNMENT_TYPE_MISMATCH,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
    ]
    assert validate_basepicture(bp, rules=None) == all_diagnostics

    by_id = validate_basepicture(bp, rules=["SL-V028"])
    assert [diagnostic.code for diagnostic in by_id] == [DiagnosticCode.OPERAND_NOT_NUMERIC]
    by_name = validate_basepicture(bp, rules=["LOGICAL_OPERAND_NOT_BOOLEAN"])
    assert [diagnostic.code for diagnostic in by_name] == [
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
    ]
    lowered = validate_basepicture(bp, rules=["sl-v028", "logical_operand_not_boolean"])
    assert [diagnostic.code for diagnostic in lowered] == [
        DiagnosticCode.OPERAND_NOT_NUMERIC,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
    ]
    assert validate_basepicture(bp, rules=[]) == ()

    filtered = filter_diagnostics(all_diagnostics, ["SL-V043"])
    assert [diagnostic.code for diagnostic in filtered] == [
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
        DiagnosticCode.LOGICAL_OPERAND_NOT_BOOLEAN,
    ]


def test_unknown_and_inactive_rule_filters_raise() -> None:
    bp = _bp()
    with pytest.raises(UnknownRuleError):
        validate_basepicture(bp, rules=["SL-V999"])
    with pytest.raises(UnknownRuleError):
        validate_basepicture(bp, rules=["not_a_rule"])
    with pytest.raises(UnknownRuleError):
        validate_basepicture(bp, rules=["DUPLICATE_VARIABLE_NAME"])
    with pytest.raises(UnknownRuleError):
        filter_diagnostics((), ["SL-V999"])
    valid = BasePicture(header=ModuleHeader(name="Clean"))
    with pytest.raises(UnknownRuleError):
        validate_basepicture(valid, rules=["SL-V999"])
