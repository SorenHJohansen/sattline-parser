"""Focused tests for the Wave 2 reflection and JSON boundary migrations."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonShapeError
from sattline_parser.builtins import functions
from sattline_parser.models.ast_model import FloatLiteral, IntLiteral, SourceSpan
from sattline_parser.models.expressions import SLExpression, VarRef
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.scope import _source_file_name
from sattline_parser.validation.annotations import _expression_span as annotation_expression_span
from sattline_parser.validation.code import _expression_span as code_expression_span

from ._typing_support import parse_picture

_SOURCE = """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Main"
Main Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*Main*);
"""


def _function_entry() -> dict[str, object]:
    return {
        "kind": "procedure",
        "return_type": None,
        "precision_scangroup": False,
        "typed": False,
        "parameters": [],
    }


def test_parse_parameter_rejects_non_object_input() -> None:
    with pytest.raises(JsonShapeError, match="parameter: expected an object, got list"):
        functions._parse_parameter([])


def test_parse_parameter_validates_direction_choice() -> None:
    entry: dict[str, object] = {
        "name": "Arg",
        "datatype": "Integer",
        "direction": "side",
        "sorting": "RS",
        "ownership": "RO",
    }

    with pytest.raises(JsonShapeError, match=r"parameter\.direction: expected one of"):
        functions._parse_parameter(entry)


def test_availability_from_missing_meta_defaults_to_incomplete() -> None:
    availability = functions._availability_from_meta({})

    assert availability.universal_complete is False
    assert availability.configuration_bound_count == 0
    assert availability.configuration_bound_included is False
    assert availability.configuration_bound_reason == ""


def test_parse_parameter_validates_collection_role_choice() -> None:
    entry: dict[str, object] = {
        "name": "Arg",
        "datatype": "Integer",
        "direction": "in",
        "sorting": "RS",
        "ownership": "RO",
        "collection_role": 1,
    }

    with pytest.raises(JsonShapeError, match=r"parameter\.collection_role: expected one of"):
        functions._parse_parameter(entry)


def test_parse_function_validates_parameters_and_kind() -> None:
    bad_parameters = _function_entry()
    bad_parameters["parameters"] = "not-an-array"
    with pytest.raises(JsonShapeError, match=r"function Demo\.parameters: expected an array, got str"):
        functions._parse_function("Demo", bad_parameters)

    bad_kind = _function_entry()
    bad_kind["kind"] = "macro"
    with pytest.raises(JsonShapeError, match=r"function Demo\.kind: expected one of"):
        functions._parse_function("Demo", bad_kind)


def test_load_catalogue_defaults_missing_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalogue.json"
    path.write_text(
        json.dumps({"functions": {"Demo": _function_entry()}, "meta": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(functions, "_CATALOGUE_PATH", path)

    parsed, aliases, meta = functions._load_catalogue()

    assert aliases == {}
    assert meta == {}
    assert set(parsed) == {"Demo"}
    assert parsed["Demo"].typed is False
    assert parsed["Demo"].arity is None


def test_load_catalogue_rejects_non_string_alias(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalogue.json"
    path.write_text(
        json.dumps({"functions": {}, "meta": {"aliases": {"EqualString": 1}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(functions, "_CATALOGUE_PATH", path)

    with pytest.raises(JsonShapeError, match=r"catalogue\.meta\.aliases\.EqualString: expected a string, got int"):
        functions._load_catalogue()


def test_source_file_name_rejects_missing_source_path() -> None:
    program = SattLineProgram(name="Main", code=parse_picture(_SOURCE))

    with pytest.raises(AttributeError, match=r"'NoneType' object has no attribute 'name'"):
        _source_file_name(program)


def test_expression_span_extracts_node_and_literal_spans() -> None:
    span = SourceSpan(start=2, end=5, line=1, column=3)
    var = VarRef("Counter", span=span)
    integer = IntLiteral(7, span)
    real = FloatLiteral(1.5, span)
    extractors: tuple[Callable[[SLExpression], SourceSpan | None], ...] = (
        annotation_expression_span,
        code_expression_span,
    )

    for extract in extractors:
        assert extract(var) == span
        assert extract(integer) == span
        assert extract(real) == span
        assert extract(VarRef("NoSpan")) is None
        assert extract(True) is None
        assert extract(7) is None
        assert extract("text") is None
