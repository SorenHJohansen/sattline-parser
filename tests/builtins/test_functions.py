"""Tests for the builtin function registry."""

from __future__ import annotations

from sattline_parser._json_types import JsonObject, json_list_field, require_json_object, require_json_string
from sattline_parser.builtins import (
    BUILTIN_ALIASES,
    BUILTIN_FUNCTIONS,
    CATALOGUE_AVAILABILITY,
    CATALOGUE_META,
    BuiltinFunction,
    BuiltinNameStatus,
    classify_builtin_call,
    get_function_signature,
    is_builtin_function,
)
from sattline_parser.models.ast_model import ScalarDatatype
from sattline_parser.validation.builtins import _adapt, builtin_function_signature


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


def test_privilege_registrations_record_zero_arguments() -> None:
    """The known zero-argument privilege calls are recorded without a parameter list."""
    get_flag = get_function_signature("GetPrivilegeFlag")
    reset_flag = get_function_signature("ResetPrivilegeFlag")
    assert get_flag is not None and get_flag.typed is False
    assert get_flag.arity == 0
    assert get_flag.parameters == ()
    assert reset_flag is not None and reset_flag.kind == "procedure"
    assert reset_flag.arity == 0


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


def test_abs_records_argument_dependent_return_and_permitted_types() -> None:
    signature = get_function_signature("abs")
    assert signature is not None
    assert signature.return_type is None
    assert [(rule.argument, rule.datatype, rule.return_type) for rule in signature.return_rules] == [
        (1, "Integer", "Integer"),
        (1, "Real", "Real"),
    ]
    assert signature.parameters[0].permitted_types == ("Integer", "Real")
    assert signature.resolve_return_type([ScalarDatatype.INTEGER]) == "Integer"
    assert signature.resolve_return_type(["Real"]) == "Real"
    assert signature.resolve_return_type(["Boolean"]) is None
    assert signature.resolve_return_type([None]) is None
    assert signature.resolve_return_type([]) is None
    assert signature.resolve_return_type(["Integer", "Real"]) == "Integer"


def test_return_type_falls_back_when_a_signature_has_no_rules() -> None:
    signature = get_function_signature("StringLength")
    assert signature is not None
    assert signature.return_rules == ()
    assert signature.resolve_return_type([]) == "Integer"


def test_catalogue_availability_and_unknown_name_resolution() -> None:
    assert CATALOGUE_AVAILABILITY.universal_complete is False
    assert CATALOGUE_AVAILABILITY.configuration_bound_count == 133
    assert CATALOGUE_AVAILABILITY.configuration_bound_included is False
    assert CATALOGUE_AVAILABILITY.configuration_bound_reason
    assert CATALOGUE_AVAILABILITY.is_complete_with() is False
    assert CATALOGUE_AVAILABILITY.is_complete_with(("Extra",)) is False
    meta_availability = _meta_bucket("availability")
    configuration_bound = _meta_bucket("availability")["configuration_bound"]
    assert meta_availability["universal_complete"] is False
    assert isinstance(configuration_bound, dict)
    assert configuration_bound["count"] == 133
    assert configuration_bound["included"] is False

    known = classify_builtin_call("StringLength")
    assert known.status is BuiltinNameStatus.KNOWN
    assert known.signature is not None
    assert known.is_definitive_missing is False

    unresolved = classify_builtin_call("UserProcedure")
    assert unresolved.status is BuiltinNameStatus.UNRESOLVED
    assert unresolved.is_definitive_missing is False

    explicit_unknown = classify_builtin_call("UserProcedure", active_catalogue_complete=True)
    assert explicit_unknown.status is BuiltinNameStatus.UNKNOWN
    assert explicit_unknown.is_definitive_missing is True

    configured = classify_builtin_call("ConfiguredBuiltin", configured_names=("configuredbuiltin",))
    assert configured.status is BuiltinNameStatus.CONFIGURATION_BOUND
    assert configured.is_definitive_missing is False

    configured_remains_bound = classify_builtin_call(
        "ConfiguredBuiltin",
        configured_names=("ConfiguredBuiltin",),
        active_catalogue_complete=True,
    )
    assert configured_remains_bound.status is BuiltinNameStatus.CONFIGURATION_BOUND

    configured_other_unknown = classify_builtin_call(
        "OtherName",
        configured_names=("ConfiguredBuiltin",),
        active_catalogue_complete=True,
    )
    assert configured_other_unknown.status is BuiltinNameStatus.UNRESOLVED

    explicit_incomplete = classify_builtin_call("OtherName", active_catalogue_complete=False)
    assert explicit_incomplete.status is BuiltinNameStatus.UNRESOLVED


def test_parameter_effects_and_collection_roles_are_separate_from_direction() -> None:
    get_pos = get_function_signature("GetStringPos")
    assert get_pos is not None
    assert get_pos.parameters[0].direction == "inout"
    assert get_pos.parameters[0].effects == ("reads_cursor",)

    set_pos = get_function_signature("SetStringPos")
    assert set_pos is not None
    assert set_pos.parameters[0].effects == ("reads_cursor", "writes_cursor")
    assert set_pos.parameters[1].effects == ("reads_value",)
    assert set_pos.parameters[2].effects == ("writes_status",)

    copy_time = get_function_signature("CopyTime")
    assert copy_time is not None
    assert copy_time.parameters[0].effects == ("reads_value",)
    assert copy_time.parameters[1].effects == ("writes_value",)

    copy_variable = get_function_signature("CopyVariable")
    assert copy_variable is not None
    assert copy_variable.parameters[0].effects == ("reads_value",)
    assert copy_variable.parameters[1].effects == ("writes_value",)

    get_array = get_function_signature("GetArray")
    assert get_array is not None
    assert [(parameter.name, parameter.collection_role) for parameter in get_array.parameters] == [
        ("Array", "collection"),
        ("Index", "index"),
        ("ArrayElement", "element"),
        ("Status", "none"),
    ]

    create_queue = get_function_signature("CreateQueue")
    assert create_queue is not None
    assert [(parameter.name, parameter.collection_role) for parameter in create_queue.parameters] == [
        ("Queue", "collection"),
        ("Size", "count"),
        ("QueueElement", "element"),
        ("Status", "none"),
    ]


def test_validation_adapter_keeps_return_rules_and_resolves_them() -> None:
    signature = builtin_function_signature("Abs")
    assert signature is not None
    assert signature.return_rules
    assert signature.resolve_return_type(["Integer"]) == "Integer"
    assert signature.resolve_return_type(["Real"]) == "Real"
    assert signature.resolve_return_type(["Boolean"]) is None
    assert signature.resolve_return_type([None]) is None
    assert signature.resolve_return_type([]) is None

    plain = builtin_function_signature("StringLength")
    assert plain is not None
    assert plain.resolve_return_type([]) == "Integer"
