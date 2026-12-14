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

from sattline_parser._json_types import JsonObject, JsonValue, load_json_object
from sattline_parser.builtins.records import BUILTIN_DECLARED_DATATYPE_NAMES

_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
_SOURCE_PATH: Final[Path] = _ROOT / "scripts" / "builtin_catalogue_source.json"
_OUT_PATH: Final[Path] = _ROOT / "src" / "sattline_parser" / "builtins" / "catalogue.json"

_DIRECTIONS: Final[frozenset[str]] = frozenset({"in", "in var", "out", "inout"})
_SORTING: Final[frozenset[str]] = frozenset({"RS", "WS", "RS/WS", "NoS"})
_OWNERSHIP: Final[frozenset[str]] = frozenset({"RO", "WO", "RO/WO", "NoO"})
_KINDS: Final[frozenset[str]] = frozenset({"function", "procedure"})

#: Every datatype a signature may name: a scalar, a declared builtin record, or
#: the explicit ``AnyType`` wildcard. A name outside this set is a typo or an
#: unmodelled type, and the validator could never satisfy it.
_KNOWN_DATATYPES: Final[frozenset[str]] = frozenset(
    name.casefold() for name in (*BUILTIN_DECLARED_DATATYPE_NAMES, "AnyType")
)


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


def _require_strings(values: list[JsonValue], message: str) -> list[str]:
    names: list[str] = []
    for value in values:
        if not isinstance(value, str):
            _fail(message)
        names.append(value)
    return names


def _validate_datatype(owner: str, value: JsonValue | None, where: str) -> str:
    """Reject a datatype name no scalar, declared record, or ``AnyType`` covers."""
    text = _require_non_empty_string(value, f"{owner}: {where} is missing")
    _require(
        text.casefold() in _KNOWN_DATATYPES,
        f"{owner}: {where} {text!r} is not a scalar, a declared builtin record, or AnyType",
    )
    return text


def _validate_arity(value: JsonValue, message: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _fail(message)
    return value


def _validate_parameter(name: str, parameter: JsonValue) -> JsonObject:
    entry = _require_object(parameter, f"{name}: parameter is not an object")
    param_name = _require_non_empty_string(entry.get("name"), f"{name}: parameter is missing name")
    raw_datatype = _require_non_empty_string(entry.get("datatype"), f"{name}: parameter is missing datatype")
    raw_direction = _require_non_empty_string(entry.get("direction"), f"{name}: parameter is missing direction")
    raw_sorting = _require_non_empty_string(entry.get("sorting"), f"{name}: parameter is missing sorting")
    raw_ownership = _require_non_empty_string(entry.get("ownership"), f"{name}: parameter is missing ownership")
    datatype = _validate_datatype(name, raw_datatype, f"parameter {param_name!r} datatype")
    direction = _require_choice(raw_direction, _DIRECTIONS, f"{name}: unknown direction {raw_direction!r}")
    sorting = _require_choice(raw_sorting, _SORTING, f"{name}: unknown sorting {raw_sorting!r}")
    ownership = _require_choice(raw_ownership, _OWNERSHIP, f"{name}: unknown ownership {raw_ownership!r}")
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
    if optional:
        validated["optional"] = True
    if accepts_const_string:
        validated["accepts_const_string"] = True
    return validated


def _validate_function(name: str, raw: JsonValue) -> JsonObject:
    entry = _require_object(raw, f"{name}: entry is not an object")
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
    if not typed:
        validated["arity"] = arity
    validated["parameters"] = list(validated_parameters)
    return validated


def build(source: JsonObject) -> JsonObject:
    """Build the shipped catalogue document from a validated source table."""
    primary_source = _require_object(source.get("primary_source"), "primary_source is missing")
    additional_sources = _require_list(source.get("additional_sources", []), "additional_sources must be a list")
    not_located = _require_list(source.get("not_located", []), "not_located must be a list")
    internal = _require_list(source.get("internal", []), "internal must be a list")
    aliases = _require_object(source.get("aliases", {}), "aliases must be an object")
    functions = _require_object(source.get("functions"), "functions must be an object")

    catalogue_functions: JsonObject = {}
    typed_entries = 0
    for name in sorted(functions):
        _require(name == name.casefold(), f"{name}: catalogue keys must be casefolded")
        validated_function = _validate_function(name, functions[name])
        if validated_function["typed"] is True:
            typed_entries += 1
        catalogue_functions[name] = validated_function

    not_located_names = sorted(_require_strings(not_located, "not_located must contain only strings"))
    for name in not_located_names:
        _require(name in catalogue_functions, f"{name}: listed as not_located but absent from functions")

    internal_names = sorted(_require_strings(internal, "internal must contain only strings"))
    for name in internal_names:
        _require(name == name.casefold(), f"{name}: internal names must be casefolded")
        _require(name in catalogue_functions, f"{name}: listed as internal but absent from functions")
        _require(name not in not_located_names, f"{name}: listed as both internal and not_located")

    alias_table: JsonObject = {}
    for alias, raw_target in aliases.items():
        if not isinstance(raw_target, str):
            _fail(f"{alias}: alias target {raw_target!r} is absent")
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
        "additional_sources": additional_sources,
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

    _OUT_PATH.write_text(rendered, encoding="utf-8")
    meta = _require_object(document.get("meta"), "meta is missing")
    not_located = _require_object(meta.get("not_located"), "not_located is missing")
    print(
        f"wrote {_OUT_PATH} ({meta['carried_total']} entries, "
        f"{meta['documented_total']} documented, {not_located['count']} not located)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
