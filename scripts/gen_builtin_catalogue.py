"""Regenerate ``src/sattline_parser/builtins/catalogue.json``.

The catalogue is a transcription of the public SattLine builtin function
documentation. The source table lives in ``builtin_catalogue_source.json``
next to this script; this script validates it, adds the provenance header, and
writes the shipped catalogue. It is the only writer of
``builtins/catalogue.json``.

Provenance
----------

The signatures are transcribed from the following public manuals:

* SattLine Language User manual, System Version 3.1, chapter 2
  "System procedures and functions" (sections 2.6-2.35).
* SattLine I/O and Communication User manual, System Version 3.1.
* SattLine General and Graphics User manual, System Version 3.1.
* SattLine 3.1 Additional features, System Version 3.1-2.

The generated header records the documented total, the sources cited, and the
reason for every name the catalogue does not document. Two buckets sit beside
the documented set:

* ``not_located``: names the source table carries but no public manual in the
  reference set documents.
* ``internal``: registrations the system exposes to compiled programs but does
  not publish as language built-ins. They are carried so calls in existing
  sources keep their arity and argument constraints.

Neither bucket is part of ``documented_total``.

Usage::

    python scripts/gen_builtin_catalogue.py          # write the catalogue
    python scripts/gen_builtin_catalogue.py --check  # fail if out of date
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Final, NoReturn

_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_SRC: Final[Path] = _ROOT / "src"
sys.path.insert(0, str(_SRC))

from sattline_parser._json_types import JsonObject, JsonValue, load_json_object  # noqa: E402
from sattline_parser.builtins.records import BUILTIN_DECLARED_DATATYPE_NAMES  # noqa: E402

_SOURCE_PATH: Final[Path] = _ROOT / "scripts" / "builtin_catalogue_source.json"
_OUT_PATH: Final[Path] = _ROOT / "src" / "sattline_parser" / "builtins" / "catalogue.json"

_DIRECTIONS: Final[frozenset[str]] = frozenset({"in", "in var", "out", "inout"})
_SORTING: Final[frozenset[str]] = frozenset({"RS", "WS", "RS/WS", "NoS"})
_OWNERSHIP: Final[frozenset[str]] = frozenset({"RO", "WO", "RO/WO", "NoO"})
_KINDS: Final[frozenset[str]] = frozenset({"function", "procedure"})
_EFFECTS: Final[frozenset[str]] = frozenset(
    {
        "reads_value",
        "writes_value",
        "reads_cursor",
        "writes_cursor",
        "writes_status",
        "reads_collection",
        "writes_collection",
        "reads_element",
        "writes_element",
    }
)
_COLLECTION_ROLES: Final[frozenset[str]] = frozenset(
    {"none", "collection", "element", "index", "count", "key", "result"}
)

#: Every datatype a signature may name: a declared builtin scalar, record, or
#: system datatype, or the explicit ``AnyType`` wildcard. A name outside this
#: set is a typo or an unmodelled type, and the validator could never satisfy
#: it.
_KNOWN_DATATYPES: Final[frozenset[str]] = frozenset(
    name.casefold() for name in (*BUILTIN_DECLARED_DATATYPE_NAMES, "AnyType")
)
_ALLOWED_TOP_KEYS: Final[frozenset[str]] = frozenset(
    {"primary_source", "additional_sources", "not_located", "aliases", "availability", "functions", "internal"}
)
_ALLOWED_FUNCTION_KEYS: Final[frozenset[str]] = frozenset(
    {"kind", "return_type", "precision_scangroup", "typed", "arity", "parameters", "return_rules"}
)
_ALLOWED_PARAMETER_KEYS: Final[frozenset[str]] = frozenset(
    {
        "name",
        "datatype",
        "direction",
        "sorting",
        "ownership",
        "permitted_types",
        "collection_role",
        "effects",
        "optional",
        "accepts_const_string",
    }
)
_ALLOWED_RETURN_RULE_KEYS: Final[frozenset[str]] = frozenset({"argument", "datatype", "return_type"})
_ALLOWED_AVAILABILITY_KEYS: Final[frozenset[str]] = frozenset({"universal_complete", "configuration_bound"})
_ALLOWED_CONFIGURATION_KEYS: Final[frozenset[str]] = frozenset({"count", "included", "reason"})
_ALLOWED_PRIMARY_SOURCE_KEYS: Final[frozenset[str]] = frozenset({"title", "edition", "sections"})
_ALLOWED_ADDITIONAL_SOURCE_KEYS: Final[frozenset[str]] = frozenset({"title", "edition", "names"})


def _fail(message: str) -> NoReturn:
    raise SystemExit(f"invalid builtin catalogue source: {message}")


def _require(condition: object, message: str) -> None:
    if not condition:
        _fail(message)


def _require_object(value: JsonValue | None, message: str) -> JsonObject:
    if not isinstance(value, dict):
        _fail(message)
    return value


def _require_list(value: JsonValue | None, message: str) -> list[JsonValue]:
    if not isinstance(value, list):
        _fail(message)
    return value


def _require_non_empty_string(value: JsonValue | None, message: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(message)
    return value


def _require_bool(value: JsonValue | None, message: str) -> bool:
    if not isinstance(value, bool):
        _fail(message)
    return value


def _require_choice(value: JsonValue | None, choices: frozenset[str], message: str) -> str:
    if not isinstance(value, str) or value not in choices:
        _fail(message)
    return value


def _require_allowed_keys(entry: JsonObject, allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(entry) - allowed)
    _require(not unknown, f"{where}: unknown keys {', '.join(unknown)}")


def _require_non_empty_strings(values: list[JsonValue], message: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value:
            _fail(message)
        if value != value.casefold():
            _fail(f"{message}: {value!r} must be casefolded")
        if value in seen:
            _fail(f"{message}: duplicate value {value!r}")
        seen.add(value)
        names.append(value)
    return names


def _validate_primary_source(value: JsonValue | None) -> JsonObject:
    primary = _require_object(value, "primary_source is missing")
    _require_allowed_keys(primary, _ALLOWED_PRIMARY_SOURCE_KEYS, "primary_source")
    validated: JsonObject = {}
    for key in ("title", "edition", "sections"):
        validated[key] = _require_non_empty_string(primary.get(key), f"primary_source.{key} is missing")
    return validated


def _validate_additional_sources(value: JsonValue | None) -> list[JsonObject]:
    entries = _require_list(value, "additional_sources must be a list")
    validated: list[JsonObject] = []
    for index, raw_entry in enumerate(entries):
        where = f"additional_sources[{index}]"
        entry = _require_object(raw_entry, f"{where} must be an object")
        _require_allowed_keys(entry, _ALLOWED_ADDITIONAL_SOURCE_KEYS, where)
        title = _require_non_empty_string(entry.get("title"), f"{where}.title is missing")
        edition = _require_non_empty_string(entry.get("edition"), f"{where}.edition is missing")
        raw_names = _require_list(entry.get("names"), f"{where}.names must be a list")
        names = _require_non_empty_strings(raw_names, f"{where}.names must contain only non-empty casefolded strings")
        validated.append({"title": title, "edition": edition, "names": list[JsonValue](names)})
    return validated


def _validate_datatype(owner: str, value: JsonValue | None, where: str) -> str:
    """Reject a datatype name not in the declared builtin set or ``AnyType``."""
    text = _require_non_empty_string(value, f"{owner}: {where} is missing")
    _require(
        text.casefold() in _KNOWN_DATATYPES,
        f"{owner}: {where} {text!r} is not a declared builtin datatype or AnyType",
    )
    return text


def _validate_arity(value: JsonValue, message: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail(message)
    return value


def _validate_string_choices(value: JsonValue | None, choices: frozenset[str], message: str) -> list[str]:
    items = _require_list(value, message)
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str) or item not in choices:
            _fail(f"{message}: unknown value {item!r}")
        if item in seen:
            _fail(f"{message}: duplicate value {item!r}")
        seen.add(item)
        result.append(item)
    return result


def _validate_permitted_types(owner: str, value: JsonValue | None) -> list[str]:
    if value is None:
        return []
    items = _require_list(value, f"{owner}: permitted_types must be a list")
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = _validate_datatype(owner, item, "permitted_types entry")
        folded = text.casefold()
        _require(folded not in seen, f"{owner}: duplicate permitted type {text!r}")
        seen.add(folded)
        result.append(text)
    _require(result, f"{owner}: permitted_types must not be empty")
    return result


def _validate_parameter(name: str, parameter: JsonValue) -> JsonObject:
    entry = _require_object(parameter, f"{name}: parameter is not an object")
    _require_allowed_keys(entry, _ALLOWED_PARAMETER_KEYS, f"{name}: parameter")
    param_name = _require_non_empty_string(entry.get("name"), f"{name}: parameter is missing name")
    raw_datatype = _require_non_empty_string(entry.get("datatype"), f"{name}: parameter is missing datatype")
    raw_direction = _require_non_empty_string(entry.get("direction"), f"{name}: parameter is missing direction")
    raw_sorting = _require_non_empty_string(entry.get("sorting"), f"{name}: parameter is missing sorting")
    raw_ownership = _require_non_empty_string(entry.get("ownership"), f"{name}: parameter is missing ownership")
    datatype = _validate_datatype(name, raw_datatype, f"parameter {param_name!r} datatype")
    direction = _require_choice(raw_direction, _DIRECTIONS, f"{name}: unknown direction {raw_direction!r}")
    sorting = _require_choice(raw_sorting, _SORTING, f"{name}: unknown sorting {raw_sorting!r}")
    ownership = _require_choice(raw_ownership, _OWNERSHIP, f"{name}: unknown ownership {raw_ownership!r}")
    permitted_types = _validate_permitted_types(name, entry.get("permitted_types"))
    raw_collection_role = entry.get("collection_role", "none")
    _require(isinstance(raw_collection_role, str), f"{name}: collection_role must be a string")
    collection_role = _require_choice(
        raw_collection_role,
        _COLLECTION_ROLES,
        f"{name}: unknown collection_role {raw_collection_role!r}",
    )
    raw_effects = entry.get("effects")
    effects = (
        [] if raw_effects is None else _validate_string_choices(raw_effects, _EFFECTS, f"{name}: parameter effects")
    )
    optional = _require_bool(entry.get("optional", False), f"{name}: parameter optional must be a boolean")
    accepts_const_string = _require_bool(
        entry.get("accepts_const_string", False),
        f"{name}: parameter accepts_const_string must be a boolean",
    )
    validated: JsonObject = {
        "name": param_name,
        "datatype": datatype,
        "direction": direction,
        "sorting": sorting,
        "ownership": ownership,
    }
    if permitted_types:
        validated["permitted_types"] = list(permitted_types)
    if collection_role != "none":
        validated["collection_role"] = collection_role
    if effects:
        validated["effects"] = list(effects)
    if optional:
        validated["optional"] = True
    if accepts_const_string:
        validated["accepts_const_string"] = True
    return validated


def _validate_return_rules(name: str, raw_rules: JsonValue | None, parameters: list[JsonObject]) -> list[JsonObject]:
    if raw_rules is None:
        return []
    rules = _require_list(raw_rules, f"{name}: return_rules must be a list")
    validated: list[JsonObject] = []
    seen: set[tuple[int, str]] = set()
    for raw_rule in rules:
        rule = _require_object(raw_rule, f"{name}: return rule is not an object")
        _require_allowed_keys(rule, _ALLOWED_RETURN_RULE_KEYS, f"{name}: return rule")
        argument = rule.get("argument")
        if isinstance(argument, bool) or not isinstance(argument, int):
            _fail(f"{name}: return rule argument must be a positive integer")
        _require(1 <= argument <= len(parameters), f"{name}: return rule argument {argument} is out of range")
        datatype = _validate_datatype(name, rule.get("datatype"), f"return rule argument {argument} datatype")
        return_type = _validate_datatype(name, rule.get("return_type"), "return rule return_type")
        key = (argument, datatype.casefold())
        _require(key not in seen, f"{name}: duplicate return rule for argument {argument} datatype {datatype!r}")
        seen.add(key)
        permitted = parameters[argument - 1].get("permitted_types")
        if isinstance(permitted, list):
            permitted_folded = {str(item).casefold() for item in permitted}
            _require(
                datatype.casefold() in permitted_folded,
                f"{name}: return rule datatype {datatype!r} is not a permitted type of argument {argument}",
            )
        validated.append({"argument": argument, "datatype": datatype, "return_type": return_type})
    return validated


def _validate_function(name: str, raw: JsonValue) -> JsonObject:
    entry = _require_object(raw, f"{name}: entry is not an object")
    _require_allowed_keys(entry, _ALLOWED_FUNCTION_KEYS, name)
    raw_kind = entry.get("kind")
    kind = _require_choice(raw_kind, _KINDS, f"{name}: unknown kind {raw_kind!r}")
    typed = _require_bool(entry.get("typed"), f"{name}: typed must be a boolean")
    return_type = entry.get("return_type")
    if return_type is not None and not isinstance(return_type, str):
        _fail(f"{name}: return_type must be a string or null")
    if return_type is not None:
        _validate_datatype(name, return_type, "return_type")
    precision_scangroup = _require_bool(
        entry.get("precision_scangroup"),
        f"{name}: precision_scangroup must be a boolean",
    )
    if kind == "procedure" and return_type is not None:
        _fail(f"{name}: a procedure must have a null return_type")
    # An untyped entry has no transcribed parameter list, so it must say what is
    # known about its arity: a non-negative integer, or ``null`` for unknown.
    # Without that evidence the validator cannot tell "no arguments" from "the
    # list was never transcribed", and it would reject every real call.
    arity: int | None = None
    if typed:
        _require("arity" not in entry, f"{name}: a typed entry derives its arity from its parameters")
    else:
        _require("arity" in entry, f"{name}: an untyped entry must record arity as an integer or null")
        arity = _validate_arity(entry["arity"], f"{name}: arity must be a non-negative integer or null")
    raw_parameters = _require_list(entry.get("parameters"), f"{name}: parameters must be a list")
    validated_parameters = [_validate_parameter(name, parameter) for parameter in raw_parameters]
    return_rules = _validate_return_rules(name, entry.get("return_rules"), validated_parameters)
    optional_seen = False
    for parameter in validated_parameters:
        if parameter.get("optional") is True:
            optional_seen = True
        elif optional_seen:
            _require(False, f"{name}: required parameter {parameter['name']!r} follows an optional parameter")
    validated: JsonObject = {
        "kind": kind,
        "return_type": return_type,
        "precision_scangroup": precision_scangroup,
        "typed": typed,
    }
    if return_rules:
        validated["return_rules"] = list(return_rules)
    if not typed:
        validated["arity"] = arity
    validated["parameters"] = list(validated_parameters)
    return validated


def _validate_availability(raw: JsonValue | None) -> JsonObject:
    availability = _require_object(raw, "availability is missing")
    _require_allowed_keys(availability, _ALLOWED_AVAILABILITY_KEYS, "availability")
    universal_complete = _require_bool(
        availability.get("universal_complete"),
        "availability.universal_complete must be a boolean",
    )
    configuration_bound = _require_object(
        availability.get("configuration_bound"),
        "availability.configuration_bound is missing",
    )
    _require_allowed_keys(
        configuration_bound,
        _ALLOWED_CONFIGURATION_KEYS,
        "availability.configuration_bound",
    )
    count = configuration_bound.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        _fail("availability.configuration_bound.count must be a non-negative integer")
    included = _require_bool(
        configuration_bound.get("included"),
        "availability.configuration_bound.included must be a boolean",
    )
    _require(
        not included,
        "availability.configuration_bound.included must be false; configuration-bound registrations stay out of the universal table",
    )
    reason = _require_non_empty_string(
        configuration_bound.get("reason"),
        "availability.configuration_bound.reason is missing",
    )
    return {
        "universal_complete": universal_complete,
        "configuration_bound": {
            "count": count,
            "included": included,
            "reason": reason,
        },
    }


def build(source: JsonObject) -> JsonObject:
    """Build the shipped catalogue document from a validated source table."""
    _require_allowed_keys(source, _ALLOWED_TOP_KEYS, "builtin catalogue source")
    primary_source = _validate_primary_source(source.get("primary_source"))
    additional_sources = _validate_additional_sources(source.get("additional_sources", []))
    not_located = _require_list(source.get("not_located", []), "not_located must be a list")
    internal = _require_list(source.get("internal", []), "internal must be a list")
    aliases = _require_object(source.get("aliases", {}), "aliases must be an object")
    availability = _validate_availability(source.get("availability"))
    functions = _require_object(source.get("functions"), "functions must be an object")

    catalogue_functions: JsonObject = {}
    typed_entries = 0
    for name in sorted(functions):
        _require(name == name.casefold(), f"{name}: catalogue keys must be casefolded")
        validated_function = _validate_function(name, functions[name])
        if validated_function["typed"] is True:
            typed_entries += 1
        catalogue_functions[name] = validated_function

    for entry in additional_sources:
        names = entry.get("names")
        if isinstance(names, list):
            for raw_name in names:
                if isinstance(raw_name, str):
                    _require(
                        raw_name in catalogue_functions,
                        f"{raw_name}: listed in additional_sources but absent from functions",
                    )

    not_located_names = sorted(
        _require_non_empty_strings(not_located, "not_located must contain only non-empty casefolded strings")
    )
    for name in not_located_names:
        _require(name in catalogue_functions, f"{name}: listed as not_located but absent from functions")

    internal_names = sorted(
        _require_non_empty_strings(internal, "internal must contain only non-empty casefolded strings")
    )
    for name in internal_names:
        _require(name in catalogue_functions, f"{name}: listed as internal but absent from functions")
        _require(name not in not_located_names, f"{name}: listed as both internal and not_located")

    alias_table: JsonObject = {}
    folded_functions = {name.casefold(): name for name in catalogue_functions}
    seen_aliases: set[str] = set()
    for alias, raw_target in aliases.items():
        _require(bool(alias.strip()), "alias names must be non-empty strings")
        folded_alias = alias.casefold()
        _require(folded_alias not in seen_aliases, f"{alias}: duplicate alias in casefold")
        _require(folded_alias not in folded_functions, f"{alias}: alias collides with a function name")
        seen_aliases.add(folded_alias)
        if not isinstance(raw_target, str) or not raw_target:
            _fail(f"{alias}: alias target {raw_target!r} is absent")
        _require(raw_target == raw_target.casefold(), f"{alias}: alias target must be casefolded")
        _require(raw_target in catalogue_functions, f"{alias}: alias target {raw_target!r} is absent")
        alias_table[alias] = raw_target

    undocumented = len(not_located_names) + len(internal_names)
    documented_total = len(catalogue_functions) - undocumented
    untyped_entries = len(catalogue_functions) - typed_entries

    meta: JsonObject = {
        "generated_by": "scripts/gen_builtin_catalogue.py",
        "documented_total": documented_total,
        "carried_total": len(catalogue_functions),
        "typed_entries": typed_entries,
        "untyped_entries": untyped_entries,
        "omissions": [],
        "primary_source": primary_source,
        "additional_sources": list[JsonValue](additional_sources),
        "not_located": {
            "count": len(not_located_names),
            "names": list(not_located_names),
            "reason": (
                "Carried from the transcribed table so arity checks keep working for them; "
                "no public manual in the reference set documents these names."
            ),
        },
        "internal": {
            "count": len(internal_names),
            "names": list(internal_names),
            "reason": (
                "Registrations the system binds for compiled programs but does not publish as "
                "language built-ins. Carried so arity and argument checks keep working for "
                "sources that call them; they are not part of the documented total."
            ),
        },
        "aliases": alias_table,
        "availability": availability,
    }
    return {"meta": meta, "functions": catalogue_functions}


def _render(document: JsonObject) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail if the committed catalogue is out of date")
    args = parser.parse_args(argv)

    source = load_json_object(_SOURCE_PATH.read_text(encoding="utf-8"), path="builtin_catalogue_source")
    document = build(source)
    rendered = _render(document)

    if args.check:
        current = _OUT_PATH.read_text(encoding="utf-8") if _OUT_PATH.exists() else ""
        if current != rendered:
            print(f"{_OUT_PATH} is out of date; run python scripts/gen_builtin_catalogue.py", file=sys.stderr)
            return 1
        print(f"{_OUT_PATH} is up to date")
        return 0

    _OUT_PATH.write_text(rendered, encoding="utf-8", newline="\n")
    meta = _require_object(document.get("meta"), "meta is missing")
    not_located = _require_object(meta.get("not_located"), "not_located is missing")
    print(
        f"wrote {_OUT_PATH} ({meta['carried_total']} entries, "
        f"{meta['documented_total']} documented, {not_located['count']} not located)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
