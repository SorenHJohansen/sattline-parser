"""Recursive JSON value types and validation helpers.

The package reads small JSON documents such as the generated builtin
catalogue. ``json.loads`` returns untyped data; these helpers validate that
data at runtime and return precise Python types without casts. Every helper
rejects a malformed value with :class:`JsonShapeError`, which names the path
of the offending value.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import NoReturn, cast

__all__ = [
    "JsonObject",
    "JsonScalar",
    "JsonShapeError",
    "JsonValue",
    "json_bool_field",
    "json_choice_field",
    "json_field",
    "json_int_field",
    "json_list_field",
    "json_object_field",
    "json_optional_bool_field",
    "json_optional_int_field",
    "json_optional_string_field",
    "json_string_field",
    "load_json_object",
    "require_json_bool",
    "require_json_choice",
    "require_json_int",
    "require_json_list",
    "require_json_object",
    "require_json_optional_int",
    "require_json_optional_string",
    "require_json_string",
    "validate_json",
]

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]

#: Marker used to distinguish a missing optional field from an explicit null.
_MISSING = object()


class JsonShapeError(ValueError):
    """Raised when decoded JSON data does not have the required shape."""


def _expect(value: object, expected: str, *, path: str) -> NoReturn:
    """Raise a shape error naming *path* and both runtime types."""
    raise JsonShapeError(f"{path}: expected {expected}, got {type(value).__name__}")


def validate_json(value: object, *, path: str = "value") -> JsonValue:
    """Return *value* as a validated JSON value.

    Only JSON scalars, lists, and string-keyed objects are accepted. Object
    keys must be strings; unsupported runtime types raise
    :class:`JsonShapeError`.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _expect(value, "a finite number", path=path)
        return value
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [validate_json(item, path=f"{path}[{index}]") for index, item in enumerate(items)]
    if isinstance(value, dict):
        return _validate_object(cast("dict[object, object]", value), path=path)
    _expect(value, "a JSON value", path=path)


def _validate_object(value: object, *, path: str) -> JsonObject:
    """Validate an object mapping and return a typed copy."""
    if not isinstance(value, dict):
        _expect(value, "an object", path=path)
    pairs = cast("dict[object, object]", value)
    result: JsonObject = {}
    for key, item in pairs.items():
        if not isinstance(key, str):
            _expect(key, "a string object key", path=f"{path}[key]")
        result[key] = validate_json(item, path=f"{path}.{key}")
    return result


def require_json_object(value: object, *, path: str = "value") -> JsonObject:
    """Validate *value* as a JSON object and return a typed copy."""
    return _validate_object(value, path=path)


def require_json_list(value: object, *, path: str = "value") -> list[JsonValue]:
    """Validate *value* as a JSON array and return a typed list."""
    if not isinstance(value, list):
        _expect(value, "an array", path=path)
    items = cast("list[object]", value)
    return [validate_json(item, path=f"{path}[{index}]") for index, item in enumerate(items)]


def require_json_string(value: object, *, path: str = "value") -> str:
    """Validate *value* as a JSON string."""
    if not isinstance(value, str):
        _expect(value, "a string", path=path)
    return value


def require_json_bool(value: object, *, path: str = "value") -> bool:
    """Validate *value* as a JSON boolean."""
    if not isinstance(value, bool):
        _expect(value, "a boolean", path=path)
    return value


def require_json_int(value: object, *, path: str = "value") -> int:
    """Validate *value* as a JSON integer, rejecting booleans."""
    if isinstance(value, bool) or not isinstance(value, int):
        _expect(value, "an integer", path=path)
    return value


def require_json_optional_string(value: object, *, path: str = "value") -> str | None:
    """Validate *value* as a string or null."""
    if value is None:
        return None
    return require_json_string(value, path=path)


def require_json_optional_int(value: object, *, path: str = "value") -> int | None:
    """Validate *value* as an integer or null, rejecting booleans."""
    if value is None:
        return None
    return require_json_int(value, path=path)


def require_json_choice[T: str](value: object, choices: tuple[T, ...], *, path: str = "value") -> T:
    """Validate *value* as one of the string literals in *choices*."""
    if isinstance(value, str):
        for choice in choices:
            if value == choice:
                return choice
    expected = ", ".join(repr(choice) for choice in choices)
    raise JsonShapeError(f"{path}: expected one of {{{expected}}}, got {value!r}")


def json_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> JsonValue:
    """Return the required field *key* from *data*.

    Raises :class:`JsonShapeError` when the key is missing.
    """
    try:
        return data[key]
    except KeyError as exc:
        raise JsonShapeError(f"{path}: missing required key {key!r}") from exc


def _optional_field(data: Mapping[str, JsonValue], key: str) -> object:
    """Return a field value, or the missing marker when the key is absent."""
    if key not in data:
        return _MISSING
    return data[key]


def json_string_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> str:
    """Return the required string field *key* from *data*."""
    return require_json_string(json_field(data, key, path=path), path=f"{path}.{key}")


def json_bool_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> bool:
    """Return the required boolean field *key* from *data*."""
    return require_json_bool(json_field(data, key, path=path), path=f"{path}.{key}")


def json_int_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> int:
    """Return the required integer field *key* from *data*."""
    return require_json_int(json_field(data, key, path=path), path=f"{path}.{key}")


def json_list_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> list[JsonValue]:
    """Return the required array field *key* from *data*."""
    return require_json_list(json_field(data, key, path=path), path=f"{path}.{key}")


def json_object_field(data: Mapping[str, JsonValue], key: str, *, path: str = "object") -> JsonObject:
    """Return the required object field *key* from *data*."""
    return require_json_object(json_field(data, key, path=path), path=f"{path}.{key}")


def json_choice_field[T: str](
    data: Mapping[str, JsonValue],
    key: str,
    choices: tuple[T, ...],
    *,
    path: str = "object",
) -> T:
    """Return the required choice field *key* from *data*."""
    return require_json_choice(json_field(data, key, path=path), choices, path=f"{path}.{key}")


def json_optional_string_field(
    data: Mapping[str, JsonValue],
    key: str,
    *,
    path: str = "object",
) -> str | None:
    """Return a nullable string field, treating a missing key as ``None``."""
    raw = _optional_field(data, key)
    if raw is _MISSING:
        return None
    return require_json_optional_string(raw, path=f"{path}.{key}")


def json_optional_int_field(
    data: Mapping[str, JsonValue],
    key: str,
    *,
    path: str = "object",
) -> int | None:
    """Return a nullable integer field, treating a missing key as ``None``."""
    raw = _optional_field(data, key)
    if raw is _MISSING:
        return None
    return require_json_optional_int(raw, path=f"{path}.{key}")


def json_optional_bool_field(
    data: Mapping[str, JsonValue],
    key: str,
    *,
    path: str = "object",
    default: bool = False,
) -> bool:
    """Return a boolean field, using *default* only when the key is missing.

    An explicit null is rejected because it is not a boolean.
    """
    raw = _optional_field(data, key)
    if raw is _MISSING:
        return default
    return require_json_bool(raw, path=f"{path}.{key}")


def load_json_object(text: str, *, path: str = "JSON document") -> JsonObject:
    """Decode *text* and validate the result as a JSON object."""
    decoded: object = json.loads(text)
    return require_json_object(decoded, path=path)
