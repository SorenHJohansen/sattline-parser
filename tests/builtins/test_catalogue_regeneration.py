"""The committed catalogue must match the generator output."""

from __future__ import annotations

import importlib.util
from copy import deepcopy
from pathlib import Path
from typing import Protocol, runtime_checkable

import pytest

from sattline_parser._json_types import JsonObject, JsonValue, load_json_object
from sattline_parser.builtins import BUILTIN_FUNCTIONS

from .._typing_support import assert_isinstance

_ROOT = Path(__file__).resolve().parents[2]
_GENERATOR_PATH = _ROOT / "scripts" / "gen_builtin_catalogue.py"
_SOURCE_PATH = _ROOT / "scripts" / "builtin_catalogue_source.json"
_CATALOGUE_PATH = _ROOT / "src" / "sattline_parser" / "builtins" / "catalogue.json"


@runtime_checkable
class _GeneratorModule(Protocol):
    def build(self, source: JsonObject) -> JsonObject: ...

    def _render(self, document: JsonObject) -> str: ...

    def main(self, argv: list[str] | None = None) -> int: ...


def _load_generator() -> _GeneratorModule:
    spec = importlib.util.spec_from_file_location("gen_builtin_catalogue", _GENERATOR_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return assert_isinstance(module, _GeneratorModule)


def _source() -> JsonObject:
    return load_json_object(_SOURCE_PATH.read_text(encoding="utf-8"), path="builtin_catalogue_source")


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def _list(value: JsonValue) -> list[JsonValue]:
    assert isinstance(value, list)
    return value


def _function(document: JsonObject, name: str) -> JsonObject:
    functions = _object(document["functions"])
    return _object(functions[name])


def test_committed_catalogue_matches_the_generator() -> None:
    generator = _load_generator()
    rendered = generator._render(generator.build(_source()))
    assert rendered == _CATALOGUE_PATH.read_text(encoding="utf-8")


def test_check_mode_passes_on_the_committed_catalogue() -> None:
    generator = _load_generator()
    assert generator.main(["--check"]) == 0


def test_source_and_catalogue_carry_the_same_names() -> None:
    assert set(_object(_source()["functions"])) == set(BUILTIN_FUNCTIONS)


def test_generator_rejects_an_unknown_parameter_datatype() -> None:
    """A parameter datatype must be a scalar, a declared record, or AnyType."""
    generator = _load_generator()
    source = deepcopy(_source())
    parameters = _list(_function(source, "pid")["parameters"])
    _object(parameters[0])["datatype"] = "PidTypo"

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "PidTypo" in str(exc_info.value)


def test_generator_rejects_an_unknown_return_datatype() -> None:
    generator = _load_generator()
    source = deepcopy(_source())
    _function(source, "abs")["return_type"] = "NoSuchType"

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "NoSuchType" in str(exc_info.value)


def test_generator_rejects_an_untyped_entry_without_arity_evidence() -> None:
    """An untranscribed parameter list must not silently mean "no arguments"."""
    generator = _load_generator()
    source = deepcopy(_source())
    del _function(source, "getprivilegeflag")["arity"]

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "must record arity" in str(exc_info.value)


def test_generator_rejects_a_typed_entry_that_records_arity() -> None:
    """A typed entry derives its arity from its parameters; a second copy can drift."""
    generator = _load_generator()
    source = deepcopy(_source())
    _function(source, "pid")["arity"] = 1

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "derives its arity" in str(exc_info.value)


def test_generator_accepts_an_integer_arity_for_an_untyped_entry() -> None:
    """An untranscribed list may still have a documented count."""
    generator = _load_generator()
    source = deepcopy(_source())
    _function(source, "getprivilegeflag")["arity"] = 1

    built = generator.build(source)

    assert _function(built, "getprivilegeflag")["arity"] == 1


def test_generator_rejects_configuration_bound_entries_in_universal_table() -> None:
    generator = _load_generator()
    source = deepcopy(_source())
    availability = _object(source["availability"])
    configuration_bound = _object(availability["configuration_bound"])
    configuration_bound["included"] = True

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "included must be false" in str(exc_info.value)


def test_generator_rejects_return_rule_outside_permitted_types() -> None:
    generator = _load_generator()
    source = deepcopy(_source())
    parameters = _list(_function(source, "abs")["parameters"])
    _object(parameters[0])["permitted_types"] = ["Integer"]

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "not a permitted type" in str(exc_info.value)


def test_generator_rejects_duplicate_parameter_effects() -> None:
    generator = _load_generator()
    source = deepcopy(_source())
    parameters = _list(_function(source, "pid")["parameters"])
    _object(parameters[0])["effects"] = ["reads_value", "reads_value"]

    with pytest.raises(SystemExit) as exc_info:
        generator.build(source)

    assert "duplicate value" in str(exc_info.value)
