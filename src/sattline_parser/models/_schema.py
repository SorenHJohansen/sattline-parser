"""Shared helpers for model classes with canonical storage slots.

Several model nodes expose public attributes that are derived views of a
smaller canonical store. Those classes keep the public dataclass field view for
reflection, serialization, field roles, and the walker, while the instance
stores only the canonical slots plus private cache slots. The helpers here keep
the generic equality, repr, state, and field-view plumbing in one place.
"""

from __future__ import annotations

import dataclasses
from typing import ClassVar, Protocol, cast

__all__ = [
    "FrozenPublicValue",
    "install_public_schema",
    "model_view",
    "model_view_optional",
    "public_hash",
    "public_state",
    "restore_state",
]


class _DataclassSchema(Protocol):
    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]


def install_public_schema(cls: type[object], schema: type[_DataclassSchema]) -> None:
    """Install *schema*'s public dataclass field view on *cls*.

    The actual class keeps its canonical slots and custom methods. Reflection
    consumers still see the documented field names, order, metadata, and type
    annotations from the shadow schema.
    """
    fields_by_name = schema.__dataclass_fields__
    type.__setattr__(cls, "__dataclass_fields__", fields_by_name)
    annotations: dict[str, object] = {name: field.type for name, field in fields_by_name.items()}
    type.__setattr__(cls, "__annotations__", annotations)


def _fields_tuple(cls: type[object]) -> tuple[dataclasses.Field[object], ...]:
    fields_by_name = cast("type[_DataclassSchema]", cls).__dataclass_fields__
    return tuple(fields_by_name.values())


def model_view[T](value: object, expected: type[T]) -> T:
    """Return a derived view with its documented public model type.

    A frozen node returns tuples where its mutable form returns lists; both
    views keep the source annotation of the corresponding public field.
    """
    del expected
    return cast("T", value)


def model_view_optional[T](value: object, expected: type[T]) -> T | None:
    """Return an optional derived view with its documented public model type."""
    del expected
    return cast("T | None", value)


def public_state(instance: object, slots: tuple[str, ...]) -> dict[str, object]:
    """Capture the canonical slots of *instance*, omitting private caches."""
    state: dict[str, object] = {name: object.__getattribute__(instance, name) for name in slots}
    try:
        frozen = bool(object.__getattribute__(instance, "_frozen"))
    except AttributeError:
        frozen = False
    if frozen:
        state["_frozen"] = True
    return state


def restore_state(instance: object, state: dict[str, object]) -> None:
    """Restore the canonical slots captured by :func:`public_state`."""
    for name, value in state.items():
        object.__setattr__(instance, name, value)


class FrozenPublicValue:
    """Generic equality and repr over the installed public dataclass view."""

    __slots__ = ()
    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return False
        for field in _fields_tuple(type(self)):
            if not field.compare:
                continue
            if object.__getattribute__(self, field.name) != object.__getattribute__(other, field.name):
                return False
        return True

    def __repr__(self) -> str:
        parts = [f"{field.name}={object.__getattribute__(self, field.name)!r}" for field in _fields_tuple(type(self))]
        return f"{type(self).__name__}({', '.join(parts)})"


def public_hash(instance: object) -> int:
    """Return the dataclass-style hash over compare-enabled public fields."""
    values = tuple(
        object.__getattribute__(instance, field.name) for field in _fields_tuple(type(instance)) if field.compare
    )
    return hash(values)
