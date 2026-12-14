"""Tests for the typed dataclass reflection helper."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from sattline_parser.models._reflection import (
    dataclass_field_items,
    dataclass_field_names,
    dataclass_field_value,
    dataclass_field_values,
    is_dataclass_instance,
)


@dataclass(frozen=True, slots=True)
class _Sample:
    name: str
    count: int


@dataclass(frozen=True, slots=True)
class _Empty:
    pass


def test_is_dataclass_instance_accepts_instances_only() -> None:
    assert is_dataclass_instance(_Sample("x", 2)) is True
    assert is_dataclass_instance(_Sample) is False
    assert is_dataclass_instance({"name": "x"}) is False
    assert is_dataclass_instance(None) is False


def test_field_names_preserve_declaration_order() -> None:
    assert dataclass_field_names(_Sample("value", 7)) == ("name", "count")
    assert dataclass_field_names(_Empty()) == ()


def test_field_items_preserve_declaration_order_and_values() -> None:
    sample = _Sample("value", 7)

    assert dataclass_field_items(sample) == (("name", "value"), ("count", 7))
    assert dataclass_field_items(_Empty()) == ()


def test_field_values_return_object_values() -> None:
    sample = _Sample("value", 7)

    assert dataclass_field_values(sample) == ("value", 7)
    assert dataclass_field_values(_Empty()) == ()


def test_field_value_returns_one_declared_field_or_raises() -> None:
    sample = _Sample("value", 7)

    assert dataclass_field_value(sample, "name") == "value"
    assert dataclass_field_value(sample, "count") == 7
    with pytest.raises(AttributeError, match="has no dataclass field 'missing'"):
        dataclass_field_value(sample, "missing")


def test_non_dataclass_inputs_are_rejected() -> None:
    with pytest.raises(TypeError, match="expected a dataclass instance, got dict"):
        dataclass_field_names({})
    with pytest.raises(TypeError, match="expected a dataclass instance, got dict"):
        dataclass_field_items({})
    with pytest.raises(TypeError, match="expected a dataclass instance, got type"):
        dataclass_field_values(_Sample)
    with pytest.raises(TypeError, match="expected a dataclass instance, got int"):
        dataclass_field_value(3, "name")
