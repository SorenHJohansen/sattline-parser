"""Tests for the builtin function registry."""

from __future__ import annotations

from sattline_parser._json_types import JsonObject, json_list_field, require_json_object, require_json_string
from sattline_parser.builtins import (
    BUILTIN_ALIASES,
    BUILTIN_FUNCTIONS,
    CATALOGUE_META,
    BuiltinFunction,
    get_function_signature,
    is_builtin_function,
)
from sattline_parser.validation.builtins import _adapt


def _meta_bucket(key: str) -> JsonObject:
    return require_json_object(CATALOGUE_META[key], path=f"catalogue.meta.{key}")


def _meta_names(key: str) -> list[str]:
    names = json_list_field(_meta_bucket(key), "names", path=f"catalogue.meta.{key}")
    return [require_json_string(name, path=f"catalogue.meta.{key}.names[{index}]") for index, name in enumerate(names)]


def test_catalogue_carries_every_entry_and_alias() -> None:
    assert len(BUILTIN_FUNCTIONS) == 371
    assert BUILTIN_ALIASES == {"EqualString": "equalstrings"}


def test_meta_buckets_partition_the_carried_names() -> None:
    buckets = [*_meta_names("not_located"), *_meta_names("internal")]
    assert len(buckets) == len(set(buckets))
    assert set(buckets) <= set(BUILTIN_FUNCTIONS)
    assert CATALOGUE_META["documented_total"] == len(BUILTIN_FUNCTIONS) - len(buckets)
    assert CATALOGUE_META["carried_total"] == len(BUILTIN_FUNCTIONS)


def test_meta_states_coverage_and_provenance() -> None:
    assert CATALOGUE_META["documented_total"] == 171
    assert CATALOGUE_META["carried_total"] == 371
    assert CATALOGUE_META["typed_entries"] == 369
    assert CATALOGUE_META["untyped_entries"] == 2
    assert CATALOGUE_META["omissions"] == []
    primary = _meta_bucket("primary_source")
    assert primary["title"] == "SattLine Language User manual"
    assert primary["edition"] == "System Version 3.1"
    not_located = _meta_bucket("not_located")
    assert not_located["count"] == 9
    internal = _meta_bucket("internal")
    assert internal["count"] == 191
    names = _meta_names("internal")
    assert names == sorted(names)


def test_lookup_is_case_insensitive() -> None:
    signature = get_function_signature("CoPyTiMe")
    assert signature is not None
    assert signature.name == "copytime"


def test_alias_resolves_to_the_canonical_signature() -> None:
    alias = get_function_signature("EqualString")
    canonical = get_function_signature("equalstrings")
    assert alias is canonical
    assert alias is not None
    assert alias.arity == 3


def test_unknown_name_returns_none() -> None:
    assert get_function_signature("NotABuiltin") is None
    assert is_builtin_function("NotABuiltin") is False


def test_is_builtin_function_accepts_canonical_names_and_aliases() -> None:
    assert is_builtin_function("StringLength") is True
    assert is_builtin_function("EqualString") is True


def test_signature_exposes_arity_and_written_positions() -> None:
    signature = get_function_signature("CopyVariable")
    assert isinstance(signature, BuiltinFunction)
    assert signature.kind == "procedure"
    assert signature.arity == 3
    assert signature.out_arg_positions == frozenset({2, 3})
    assert [parameter.name for parameter in signature.parameters] == ["Source", "Destination", "Status"]


def test_function_with_no_written_positions() -> None:
    signature = get_function_signature("Equal")
    assert signature is not None
    assert signature.out_arg_positions == frozenset()


def test_an_untyped_entry_with_a_recorded_arity_pins_both_bounds() -> None:
    signature = BuiltinFunction(
        name="Documented_Only",
        kind="procedure",
        return_type=None,
        precision_scangroup=False,
        typed=False,
        parameters=(),
        documented_arity=2,
    )

    adapted = _adapt(signature)

    assert (adapted.min_args, adapted.max_args) == (2, 2)


def test_an_unknown_arity_leaves_both_bounds_open() -> None:
    signature = BuiltinFunction(
        name="Unknown_Arity",
        kind="procedure",
        return_type=None,
        precision_scangroup=False,
        typed=False,
        parameters=(),
        documented_arity=None,
    )

    adapted = _adapt(signature)

    assert (adapted.min_args, adapted.max_args) == (None, None)


def test_untyped_entries_record_an_unknown_arity_rather_than_zero() -> None:
    """An untranscribed parameter list must not be read as "takes no arguments"."""
    get_flag = get_function_signature("GetPrivilegeFlag")
    reset_flag = get_function_signature("ResetPrivilegeFlag")
    assert get_flag is not None and get_flag.typed is False
    assert get_flag.arity is None
    assert get_flag.parameters == ()
    assert reset_flag is not None and reset_flag.kind == "procedure"
    assert reset_flag.arity is None


def test_trailing_optional_parameters_are_marked() -> None:
    signature = get_function_signature("writeline")
    assert signature is not None
    assert [(parameter.name, parameter.optional) for parameter in signature.parameters] == [
        ("FileRef", False),
        ("String", False),
        ("AsyncOperation", True),
        ("DebugStatus", True),
    ]


def test_precision_scangroup_flag_is_preserved() -> None:
    signature = get_function_signature("abs")
    assert signature is not None
    assert signature.precision_scangroup is True
    plain = get_function_signature("StringLength")
    assert plain is not None
    assert plain.precision_scangroup is False
