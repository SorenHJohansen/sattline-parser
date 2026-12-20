"""A small focused JSON Schema validator for CLI schema tests.

The package has no jsonschema dependency, so the tests exercise the exported
documents with the subset of Draft 2020-12 keywords the registry uses:
``type``, ``const``, ``enum``, ``required``, ``properties``,
``additionalProperties``, ``items``, ``minimum``, ``anyOf``, ``allOf``,
``oneOf``, and local ``$ref`` resolution.
"""

from __future__ import annotations

from collections.abc import Sequence

from sattline_parser._json_types import JsonObject, JsonValue

__all__ = ["schema_errors"]


def _json_equal(left: JsonValue, right: JsonValue) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict) and isinstance(right, dict):
        return set(left) == set(right) and all(_json_equal(left[key], right[key]) for key in left)
    return left == right


def _matches_type(value: JsonValue, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    raise AssertionError(f"unsupported schema type {name!r}")


def _resolve_ref(ref: str, root: JsonObject) -> JsonObject:
    if ref == "#":
        return root
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise AssertionError(f"unsupported $ref {ref!r}")
    name = ref[len(prefix) :]
    defs = root.get("$defs")
    if not isinstance(defs, dict):
        raise AssertionError("schema has no $defs object")
    target = defs.get(name)
    if not isinstance(target, dict):
        raise AssertionError(f"unresolved $ref {ref!r}")
    return target


def _type_names(value: JsonValue) -> Sequence[str]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        names: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise AssertionError("schema 'type' list must contain strings")
            names.append(item)
        return names
    raise AssertionError("schema 'type' must be a string or string list")


def _branch_list(value: JsonValue | None, keyword: str) -> list[JsonObject]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise AssertionError(f"schema {keyword!r} must be a list")
    branches: list[JsonObject] = []
    for item in value:
        if not isinstance(item, dict):
            raise AssertionError(f"{keyword} entries must be objects")
        branches.append(item)
    return branches


def _property_names(properties: JsonValue | None) -> set[str]:
    names: set[str] = set()
    if isinstance(properties, dict):
        for key in properties:
            names.add(key)
    return names


def _const_errors(instance: JsonValue, schema: JsonObject, path: str) -> list[str]:
    errors: list[str] = []
    if "const" in schema:
        const = schema["const"]
        if not _json_equal(instance, const):
            errors.append(f"{path}: expected const {const!r}, got {instance!r}")
    enum = schema.get("enum")
    if isinstance(enum, list) and not any(_json_equal(instance, item) for item in enum):
        errors.append(f"{path}: expected one of {enum!r}, got {instance!r}")
    return errors


def _type_errors(instance: JsonValue, schema: JsonObject, path: str) -> list[str]:
    type_spec = schema.get("type")
    if type_spec is None:
        return []
    names = _type_names(type_spec)
    if any(_matches_type(instance, name) for name in names):
        return []
    return [f"{path}: expected type {names!r}, got {type(instance).__name__}"]


def _combinator_errors(instance: JsonValue, schema: JsonObject, *, root: JsonObject, path: str) -> list[str]:
    errors: list[str] = []
    any_of = _branch_list(schema.get("anyOf"), "anyOf")
    if any_of and not any(not schema_errors(instance, branch, root=root, path=path) for branch in any_of):
        errors.append(f"{path}: does not match any allowed schema branch")
    for branch in _branch_list(schema.get("allOf"), "allOf"):
        errors.extend(schema_errors(instance, branch, root=root, path=path))
    one_of = _branch_list(schema.get("oneOf"), "oneOf")
    if one_of:
        matches = sum(1 for branch in one_of if not schema_errors(instance, branch, root=root, path=path))
        if matches != 1:
            errors.append(f"{path}: expected exactly one oneOf branch, matched {matches}")
    return errors


def _object_errors(instance: dict[str, JsonValue], schema: JsonObject, *, root: JsonObject, path: str) -> list[str]:
    errors: list[str] = []
    required = schema.get("required")
    if isinstance(required, list):
        for key in required:
            if isinstance(key, str) and key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for key, subschema in properties.items():
            if key in instance and isinstance(subschema, dict):
                errors.extend(schema_errors(instance[key], subschema, root=root, path=f"{path}.{key}"))
    names = _property_names(properties)
    additional = schema.get("additionalProperties")
    if isinstance(additional, dict):
        for key, value in instance.items():
            if key not in names:
                errors.extend(schema_errors(value, additional, root=root, path=f"{path}.{key}"))
    elif additional is False:
        for key in instance:
            if key not in names:
                errors.append(f"{path}: unexpected property {key!r}")
    return errors


def _array_errors(instance: list[JsonValue], schema: JsonObject, *, root: JsonObject, path: str) -> list[str]:
    errors: list[str] = []
    minimum_items = schema.get("minItems")
    if isinstance(minimum_items, int) and len(instance) < minimum_items:
        errors.append(f"{path}: expected at least {minimum_items} items")
    items_schema = schema.get("items")
    if isinstance(items_schema, dict):
        for index, item in enumerate(instance):
            errors.extend(schema_errors(item, items_schema, root=root, path=f"{path}[{index}]"))
    return errors


def _scalar_errors(instance: JsonValue, schema: JsonObject, path: str) -> list[str]:
    errors: list[str] = []
    if isinstance(instance, str):
        minimum_length = schema.get("minLength")
        if isinstance(minimum_length, int) and len(instance) < minimum_length:
            errors.append(f"{path}: expected length at least {minimum_length}")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and instance < minimum:
            errors.append(f"{path}: expected value at least {minimum}")
    return errors


def schema_errors(
    instance: JsonValue, schema: JsonObject, *, root: JsonObject | None = None, path: str = "$"
) -> list[str]:
    """Return every validation error for *instance* against *schema*."""
    active_root = schema if root is None else root
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return schema_errors(instance, _resolve_ref(ref, active_root), root=active_root, path=path)

    errors = _const_errors(instance, schema, path)
    errors.extend(_type_errors(instance, schema, path))
    errors.extend(_combinator_errors(instance, schema, root=active_root, path=path))
    if isinstance(instance, dict):
        errors.extend(_object_errors(instance, schema, root=active_root, path=path))
    elif isinstance(instance, list):
        errors.extend(_array_errors(instance, schema, root=active_root, path=path))
    else:
        errors.extend(_scalar_errors(instance, schema, path))
    return errors
