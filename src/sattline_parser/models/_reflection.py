"""Typed access to dataclass fields for model traversal.

AST nodes and clauses are dataclasses, and generic helpers such as freezing,
walking, serializing, and validation traverse them structurally. This module
isolates the runtime reflection in one place: each helper returns plain
``object`` values or ``(field name, value)`` pairs, so callers do not repeat
``dataclasses.fields``, ``getattr``, or casts.

Field names, the dataclass type test, and one ``operator.attrgetter`` per type
are cached because structural checks and walks visit every node of a parsed
tree.
"""

from __future__ import annotations

import dataclasses
import operator
from collections.abc import Callable
from functools import cache
from typing import ClassVar, Protocol, TypeGuard

__all__ = [
    "dataclass_field_items",
    "dataclass_field_names",
    "dataclass_field_value",
    "dataclass_field_values",
    "is_dataclass_instance",
    "is_immutable_leaf",
]


class _DataclassInstance(Protocol):
    """The protocol ``dataclasses.fields`` needs from a dataclass instance."""

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]


_DATACLASS_TYPE_CACHE: dict[type, bool] = {}


def is_dataclass_instance(value: object) -> TypeGuard[_DataclassInstance]:
    """Return whether *value* is an instance of a dataclass.

    A dataclass class object is not an instance and returns ``False``, matching
    the check callers need before reading fields from a runtime value. The
    result is cached per runtime type because the model has a fixed set of
    node classes.
    """
    cls = type(value)
    cached = _DATACLASS_TYPE_CACHE.get(cls)
    if cached is None:
        cached = dataclasses.is_dataclass(cls)
        _DATACLASS_TYPE_CACHE[cls] = cached
    return cached


_is_dataclass_instance = is_dataclass_instance


@cache
def _field_names_for_type(cls: type[_DataclassInstance]) -> tuple[str, ...]:
    """Return cached declared field names for one dataclass type."""
    return tuple(field.name for field in dataclasses.fields(cls))


def is_immutable_leaf(value: object) -> bool:
    """True for model value types whose fields need no recursive traversal."""
    return "_immutable_leaf" in type(value).__dict__


@cache
def _single_field_getter_for_type(cls: type[_DataclassInstance]) -> Callable[[object], object]:
    """Return a cached one-field reader for a dataclass type."""
    return operator.attrgetter(_field_names_for_type(cls)[0])


@cache
def _multi_field_getter_for_type(cls: type[_DataclassInstance]) -> Callable[[object], tuple[object, ...]]:
    """Return a cached all-fields reader for a dataclass type."""
    return operator.attrgetter(*_field_names_for_type(cls))


def _field_values_checked(value: _DataclassInstance) -> tuple[object, ...]:
    """Read every field of an already-checked dataclass instance."""
    cls = type(value)
    names = _field_names_for_type(cls)
    if not names:
        return ()
    if len(names) == 1:
        return (_single_field_getter_for_type(cls)(value),)
    return _multi_field_getter_for_type(cls)(value)


def dataclass_field_names(value: object) -> tuple[str, ...]:
    """Return the declared field names of *value* in declaration order.

    Raises :class:`TypeError` when *value* is not a dataclass instance.
    """
    if not _is_dataclass_instance(value):
        raise TypeError(f"expected a dataclass instance, got {type(value).__name__}")
    return _field_names_for_type(type(value))


def dataclass_field_items(value: object) -> tuple[tuple[str, object], ...]:
    """Return ``(field name, value)`` pairs in dataclass declaration order.

    Raises :class:`TypeError` when *value* is not a dataclass instance.
    """
    if not _is_dataclass_instance(value):
        raise TypeError(f"expected a dataclass instance, got {type(value).__name__}")
    names = _field_names_for_type(type(value))
    if not names:
        return ()
    return tuple(zip(names, _field_values_checked(value), strict=True))


def dataclass_field_values(value: object) -> tuple[object, ...]:
    """Return the field values of *value* in dataclass declaration order.

    Raises :class:`TypeError` when *value* is not a dataclass instance.
    """
    if not _is_dataclass_instance(value):
        raise TypeError(f"expected a dataclass instance, got {type(value).__name__}")
    return _field_values_checked(value)


def dataclass_field_value(value: object, name: str) -> object:
    """Return the dataclass field *name* of *value* as ``object``.

    Raises :class:`TypeError` when *value* is not a dataclass instance and
    :class:`AttributeError` when *name* is not one of its declared fields.
    """
    if not _is_dataclass_instance(value):
        raise TypeError(f"expected a dataclass instance, got {type(value).__name__}")
    if name not in _field_names_for_type(type(value)):
        raise AttributeError(f"{type(value).__name__!r} has no dataclass field {name!r}")
    return getattr(value, name)
