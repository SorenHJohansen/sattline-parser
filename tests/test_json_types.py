"""Tests for recursive JSON types and validation helpers."""

from __future__ import annotations

import json

import pytest

from sattline_parser._json_types import (
    JsonShapeError,
    JsonValue,
    json_bool_field,
    json_choice_field,
    json_field,
    json_int_field,
    json_list_field,
    json_object_field,
    json_optional_bool_field,
    json_optional_int_field,
    json_optional_string_field,
    json_string_field,
    load_json_object,
    require_json_bool,
    require_json_choice,
    require_json_int,
    require_json_list,
    require_json_object,
    require_json_optional_int,
    require_json_optional_string,
    require_json_string,
    validate_json,
)
from sattline_parser.cli._json import dumps as cli_dumps

_DIRECTIONS: tuple[str, str, str, str] = ("in", "in var", "out", "inout")


def test_validate_json_accepts_scalars_and_returns_their_values() -> None:
    assert validate_json(None) is None
    assert validate_json(True) is True
    assert validate_json(12) == 12
    assert validate_json(1.5) == 1.5
    assert validate_json("text") == "text"


def test_validate_json_recurses_into_lists_and_objects() -> None:
    payload: object = {"name": "demo", "values": [1, "two", None, {"ok": True}]}

    validated = validate_json(payload, path="root")

    assert validated == payload
    assert isinstance(validated, dict)
    assert isinstance(validated["values"], list)


def test_validate_json_returns_independent_nested_containers() -> None:
    source_values: list[object] = [1, {"ok": True}]
    source_nested: dict[str, object] = {"values": source_values}
    payload: object = {"nested": source_nested}

    validated = require_json_object(payload, path="document")

    nested = validated["nested"]
    assert isinstance(nested, dict)
    assert nested is not source_nested
    assert nested["values"] is not source_values
    source_values.append(2)
    assert nested["values"] == [1, {"ok": True}]


def test_validate_json_accepts_finite_float_values() -> None:
    assert validate_json(1.5) == 1.5
    assert validate_json({"value": -0.25}, path="document") == {"value": -0.25}


def test_validate_json_rejects_non_finite_floats() -> None:
    for value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(JsonShapeError, match=r"root\.value: expected a finite number, got float"):
            validate_json(value, path="root.value")

    with pytest.raises(JsonShapeError, match=r"document\.items\[1\]: expected a finite number, got float"):
        validate_json({"items": [1.0, float("inf")]}, path="document")


@pytest.mark.parametrize("text", ['{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}', '{"x": 1e400}'])
def test_load_json_object_rejects_non_finite_numbers(text: str) -> None:
    with pytest.raises(JsonShapeError, match=r"catalogue\.x: expected a finite number, got float"):
        load_json_object(text, path="catalogue")


def test_cli_dumps_rejects_non_finite_numbers() -> None:
    for compact in (False, True):
        with pytest.raises(ValueError, match="Out of range float values"):
            cli_dumps({"value": float("nan")}, compact=compact)


def test_validate_json_rejects_unsupported_types_and_non_string_keys() -> None:
    with pytest.raises(JsonShapeError, match=r"root\.value: expected a JSON value, got tuple"):
        validate_json((1, 2), path="root.value")
    with pytest.raises(JsonShapeError, match=r"root\[key\]: expected a string object key, got int"):
        validate_json({1: "value"}, path="root")
    with pytest.raises(JsonShapeError, match=r"root\.items\[1\]: expected a JSON value, got set"):
        validate_json({"items": [1, {2}]}, path="root")


def test_require_json_object_validates_top_level_and_nested_values() -> None:
    source: object = {"name": "demo", "nested": {"count": 2}}

    result = require_json_object(source, path="document")

    assert result == {"name": "demo", "nested": {"count": 2}}
    assert result is not source
    with pytest.raises(JsonShapeError, match=r"document: expected an object, got list"):
        require_json_object([], path="document")
    with pytest.raises(JsonShapeError, match=r"document\[key\]: expected a string object key, got int"):
        require_json_object({1: "value"}, path="document")
    with pytest.raises(JsonShapeError, match=r"document\.nested: expected a JSON value, got object"):
        require_json_object({"nested": object()}, path="document")


def test_require_json_list_validates_items() -> None:
    assert require_json_list([1, "two", None], path="items") == [1, "two", None]
    with pytest.raises(JsonShapeError, match=r"items: expected an array, got tuple"):
        require_json_list((1,), path="items")
    with pytest.raises(JsonShapeError, match=r"items\[1\]: expected a JSON value, got object"):
        require_json_list([1, object()], path="items")


def test_scalar_requirements_accept_only_their_types() -> None:
    assert require_json_string("x", path="s") == "x"
    assert require_json_bool(False, path="b") is False
    assert require_json_int(3, path="i") == 3

    with pytest.raises(JsonShapeError, match="s: expected a string, got int"):
        require_json_string(1, path="s")
    with pytest.raises(JsonShapeError, match="b: expected a boolean, got int"):
        require_json_bool(1, path="b")
    with pytest.raises(JsonShapeError, match="i: expected an integer, got bool"):
        require_json_int(True, path="i")
    with pytest.raises(JsonShapeError, match="i: expected an integer, got str"):
        require_json_int("1", path="i")


def test_optional_scalar_requirements_accept_null_or_the_value() -> None:
    assert require_json_optional_string(None, path="s") is None
    assert require_json_optional_string("x", path="s") == "x"
    assert require_json_optional_int(None, path="i") is None
    assert require_json_optional_int(4, path="i") == 4

    with pytest.raises(JsonShapeError, match="s: expected a string, got bool"):
        require_json_optional_string(True, path="s")
    with pytest.raises(JsonShapeError, match="i: expected an integer, got bool"):
        require_json_optional_int(False, path="i")


def test_choice_requirement_returns_the_matching_literal() -> None:
    assert require_json_choice("out", _DIRECTIONS, path="direction") == "out"
    with pytest.raises(
        JsonShapeError, match=r"direction: expected one of \{'in', 'in var', 'out', 'inout'\}, got 'side'"
    ):
        require_json_choice("side", _DIRECTIONS, path="direction")
    with pytest.raises(JsonShapeError, match=r"direction: expected one of \{'in', 'in var', 'out', 'inout'\}, got 1"):
        require_json_choice(1, _DIRECTIONS, path="direction")


def test_json_field_returns_required_member_or_raises() -> None:
    data = {"name": "value"}

    assert json_field(data, "name", path="entry") == "value"
    with pytest.raises(JsonShapeError, match="entry: missing required key 'missing'") as exc_info:
        json_field(data, "missing", path="entry")
    assert isinstance(exc_info.value.__cause__, KeyError)


def test_required_field_helpers_validate_member_types() -> None:
    data: dict[str, JsonValue] = {
        "string": "value",
        "bool": True,
        "int": 5,
        "list": [1],
        "object": {"key": "value"},
        "choice": "out",
    }

    assert json_string_field(data, "string", path="entry") == "value"
    assert json_bool_field(data, "bool", path="entry") is True
    assert json_int_field(data, "int", path="entry") == 5
    assert json_list_field(data, "list", path="entry") == [1]
    assert json_object_field(data, "object", path="entry") == {"key": "value"}
    assert json_choice_field(data, "choice", _DIRECTIONS, path="entry") == "out"

    with pytest.raises(JsonShapeError, match=r"entry\.string: expected a string, got int"):
        json_string_field({"string": 1}, "string", path="entry")
    with pytest.raises(JsonShapeError, match=r"entry\.list: expected an array, got str"):
        json_list_field({"list": "x"}, "list", path="entry")
    with pytest.raises(JsonShapeError, match=r"entry\.object: expected an object, got list"):
        json_object_field({"object": []}, "object", path="entry")


def test_optional_field_helpers_distinguish_missing_null_and_wrong_types() -> None:
    data: dict[str, object] = {
        "string": "value",
        "null": None,
        "int": 5,
        "flag": True,
        "wrong": 1,
    }
    typed = validate_json(data)
    assert isinstance(typed, dict)

    assert json_optional_string_field(typed, "string", path="entry") == "value"
    assert json_optional_string_field(typed, "null", path="entry") is None
    assert json_optional_string_field(typed, "absent", path="entry") is None
    assert json_optional_int_field(typed, "int", path="entry") == 5
    assert json_optional_int_field(typed, "null", path="entry") is None
    assert json_optional_int_field(typed, "absent", path="entry") is None
    assert json_optional_bool_field(typed, "flag", path="entry") is True
    assert json_optional_bool_field(typed, "absent", path="entry") is False
    assert json_optional_bool_field(typed, "absent", path="entry", default=True) is True

    with pytest.raises(JsonShapeError, match=r"entry\.wrong: expected a string, got int"):
        json_optional_string_field(typed, "wrong", path="entry")
    with pytest.raises(JsonShapeError, match=r"entry\.string: expected an integer, got str"):
        json_optional_int_field(typed, "string", path="entry")
    with pytest.raises(JsonShapeError, match=r"entry\.null: expected a boolean, got NoneType"):
        json_optional_bool_field(typed, "null", path="entry")


def test_load_json_object_decodes_objects_and_rejects_other_shapes() -> None:
    assert load_json_object('{"name": "value"}', path="catalogue") == {"name": "value"}
    with pytest.raises(json.JSONDecodeError):
        load_json_object("{", path="catalogue")
    with pytest.raises(JsonShapeError, match="catalogue: expected an object, got list"):
        load_json_object("[]", path="catalogue")
