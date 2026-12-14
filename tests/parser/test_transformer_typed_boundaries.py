"""Focused tests for typed transformer extraction and validation boundaries."""

from __future__ import annotations

import pytest
from lark import Token
from lark.tree import Meta

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import GraphObject
from sattline_parser.models.clauses import TailedClause
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.tails import LitStringTail, VarTail
from sattline_parser.transformer._module_shared import (
    InterimCoords,
    TransformerItem,
    is_tail,
    is_time_value_mapping,
    require_expression,
    require_tail,
)

from .._typing_support import invalid_value
from ._parser_core_test_support import (
    _ExpressionsHarness,
    _GraphicsHarness,
    _ModulesHarness,
    _SFCHarness,
)


def test_require_expression_and_tail_validate_runtime_shapes() -> None:
    assert require_expression("Value", "context") == "Value"
    assert require_tail(1, "context") == 1
    assert is_tail(VarTail("in", "Bound")) is True
    assert is_tail(LitStringTail("LitString", "Symbol")) is True
    assert is_tail(object()) is False

    with pytest.raises(ValueError, match="context expected an expression"):
        require_expression(object(), "context")
    with pytest.raises(ValueError, match="context expected a tail"):
        require_tail(object(), "context")


def test_time_value_mapping_guard_validates_key_value_and_shape() -> None:
    assert is_time_value_mapping({const.GRAMMAR_VALUE_TIME_VALUE: "T#1S"}) is True
    assert is_time_value_mapping({const.GRAMMAR_VALUE_TIME_VALUE: None}) is True
    assert is_time_value_mapping({const.GRAMMAR_VALUE_TIME_VALUE: "T#1S", "Extra": "x"}) is False
    assert is_time_value_mapping({"Other": "T#1S"}) is False
    assert is_time_value_mapping({const.GRAMMAR_VALUE_TIME_VALUE: 3}) is False
    assert is_time_value_mapping({const.GRAMMAR_VALUE_TIME_VALUE: object()}) is False
    assert is_time_value_mapping(object()) is False


def test_expression_boundary_helpers_reject_malformed_children() -> None:
    mixin = _ExpressionsHarness()

    with pytest.raises(ValueError, match="value expected an expression"):
        mixin.value([object()])
    with pytest.raises(ValueError, match="boolean expression expected an expression"):
        mixin.or_expression(Meta(), [object()])
    with pytest.raises(ValueError, match="function_call expected an expression"):
        mixin.function_call(Meta(), ["Fn", [object()]])
    with pytest.raises(ValueError, match="argument_list expected an expression"):
        mixin.argument_list([object()])


def test_graphics_boundary_helpers_accept_pairs_and_reject_malformed_payloads() -> None:
    mixin = _GraphicsHarness()
    pair = InterimCoords(coords=(1.0, 2.0))
    bad_coords = InterimCoords(coords=invalid_value((1.0, 2.0, 3.0)))

    item = mixin.interact_simple_item(Meta(), ["Button_", pair])
    assert item.properties.get(const.KEY_COORDS) == [(1.0, 2.0)]
    with pytest.raises(ValueError, match="Expected a coordinate pair or box"):
        mixin.interact_simple_item(Meta(), ["Button_", bad_coords])

    assert mixin._colour_spec("outline", ["ignored"]) == mixin._colour_spec("outline", [])
    bad_assignment: list[TransformerItem] = [(TailedClause("Width_", 1), "bad")]
    with pytest.raises(ValueError, match="colour block expected TailedClause entries"):
        mixin._colour_spec("outline", bad_assignment)
    assert mixin.polygon_object([invalid_value([1])]).properties.get(const.KEY_POLYGON_TYPE) is None

    procedure = mixin.procedure_call(Meta(), ["OpenValve", ["argA", 2]])
    assert procedure.name == "OpenValve"
    assert procedure.args == ("argA", 2)
    with pytest.raises(ValueError, match="procedure_call expected a tail"):
        mixin.procedure_call(Meta(), [object()])
    with pytest.raises(ValueError, match="procedure_args expected a tail"):
        mixin.procedure_args([object()])
    with pytest.raises(ValueError, match="interact_body expected an interact body entry"):
        mixin.interact_body([object()])
    with pytest.raises(ValueError, match="interact_body_seq expected an interact body entry"):
        mixin.interact_body_seq([object()])
    with pytest.raises(ValueError, match="interact_simple_item expected an interact body entry"):
        mixin.interact_simple_item(Meta(), ["Button_", [object()]])


def test_module_boundary_helpers_validate_malformed_payloads() -> None:
    mixin = _ModulesHarness()
    graph = GraphObject(type="TextObject", properties={})

    with pytest.raises(ValueError, match="clippingbounds expected a coordinate box payload"):
        mixin.clippingbounds(Meta(), [InterimCoords(coords=(1.0, 2.0))])
    mixed_graphs: list[TransformerItem] = [graph, "bad"]
    with pytest.raises(ValueError, match="moduledef graph objects expected GraphObject items"):
        mixin.moduledef(Meta(), [mixed_graphs])

    with pytest.raises(ValueError, match="Expected datatype NAME in variable_group"):
        mixin.variable_group([("A", None, None)])
    with pytest.raises(ValueError, match="Expected datatype NAME in variable_group"):
        mixin.variable_group([("A", None, None), (5, None, None), "INT"])
    assert mixin.opt_var_init([None, (5, "x")]) == ((5, "x"), False)
    with pytest.raises(ValueError, match="unexpected source"):
        mixin.moduletype_par_transfer(Meta(), [VarRef("Target"), {const.GRAMMAR_VALUE_TIME_VALUE: 3}])


def test_sfc_boundary_helpers_reject_malformed_items() -> None:
    mixin = _SFCHarness()

    with pytest.raises(ValueError, match="seq_element expected an element"):
        mixin.seq_element(Meta(), ["not-an-element"])
    with pytest.raises(ValueError, match="seqsub unexpected item"):
        mixin.seqsub([Token("SUBSEQUENCE", "SUBSEQUENCE"), "Sub", object(), Token("END", "END")])
