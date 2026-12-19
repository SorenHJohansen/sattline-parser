"""Freeze a parsed AST at the project boundary.

A project exposes a parsed tree and a derived index over that tree. If a caller
can mutate the tree after the index is built, the two views disagree. A loaded
project therefore owns an immutable snapshot: every mutable model node carries a
lock flag, and every list and mapping reachable from the root is replaced by a
tuple or a read-only mapping.

The parser and transformer build mutable nodes. Only :func:`freeze_ast` locks
them, so construction is unchanged. ``from_programs`` copies and freezes in one
pass with :func:`copy_frozen_ast`, so the caller keeps ownership of the tree it
passed in.

The copy uses an explicit stack. A parsed tree may be as deep as the parser
accepts, and ``copy.deepcopy`` grows the Python call stack several frames per
level, so it overflows on a tree the parser accepts. Freezing in place is a
single frame per level and stays inside the limit.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, ClassVar, TypeGuard, overload

from ._reflection import dataclass_field_items, dataclass_field_values, is_dataclass_instance, is_immutable_leaf
from ._schema import FrozenPublicValue, public_state, restore_state

if TYPE_CHECKING:
    from .ast_model import FloatLiteral, IntLiteral

__all__ = ["CanonicalFrozenNode", "FrozenMapping", "FrozenNode", "copy_frozen_ast", "freeze_ast"]

_SCALAR_TYPES: frozenset[type] = frozenset({str, int, float, bool, type(None)})


def _frozen_flag(value: object) -> bool:
    """Slot-safe read of the ``FrozenNode`` lock flag."""
    try:
        return bool(object.__getattribute__(value, "_frozen"))
    except AttributeError:
        return False


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_frozen_mapping(value: object) -> TypeGuard[FrozenMapping[object, object]]:
    return isinstance(value, FrozenMapping)


@overload
def _freeze_nested[K, V](value: Mapping[K, V]) -> FrozenMapping[K, V]: ...
@overload
def _freeze_nested(value: list[object]) -> tuple[object, ...]: ...
@overload
def _freeze_nested(value: tuple[object, ...]) -> tuple[object, ...]: ...
@overload
def _freeze_nested[T](value: T) -> T: ...
def _freeze_nested(value: object) -> object:
    """Recursively freeze nested mappings and sequences in a frozen mapping."""
    if _is_frozen_mapping(value):
        return value
    if _is_object_mapping(value):
        return FrozenMapping({key: _freeze_nested(item) for key, item in value.items()})
    if _is_object_list(value):
        return tuple(_freeze_nested(item) for item in value)
    if _is_object_tuple(value):
        return tuple(_freeze_nested(item) for item in value)
    return value


class FrozenMapping[Key, Value](Mapping[Key, Value]):
    """A read-only mapping that still pickles and deep-copies.

    ``types.MappingProxyType`` supports neither, so a frozen tree that carries a
    parsed ``Time_Value`` payload could not be pickled, deep-copied, or passed
    through ``from_programs``. This class is the read-only replacement: item
    assignment and deletion raise ``TypeError`` the way the proxy does, and
    ``__reduce__`` rebuilds it from a plain dict, so ``pickle`` and
    ``copy.deepcopy`` round-trip. It is immutable, so both copy protocols return
    the same object. Nested mappings and lists are frozen as well, so a
    read-only view cannot hide a mutable child.
    """

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[Key, Value] | None = None) -> None:
        self._data: dict[Key, Value] = {key: _freeze_nested(item) for key, item in (data or {}).items()}

    def __getitem__(self, key: Key) -> Value:
        return self._data[key]

    def __iter__(self) -> Iterator[Key]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"FrozenMapping({self._data!r})"

    def __reduce__(self) -> tuple[type[FrozenMapping[Key, Value]], tuple[dict[Key, Value]]]:
        return (FrozenMapping, (dict(self._data),))

    def __copy__(self) -> FrozenMapping[Key, Value]:
        return self

    def __deepcopy__(self, memo: dict[int, object] | None = None) -> FrozenMapping[Key, Value]:
        del memo
        return self


class FrozenNode:
    """Mixin that rejects attribute mutation after :func:`freeze_ast` runs.

    The lock is an instance flag rather than a dataclass field, so it does not
    participate in equality, serialization, or field-coverage tests. It is a
    slot declared by the mixin, and every read uses a slot-safe probe so an
    uninitialised flag reads as not frozen.
    """

    __slots__ = ("_frozen",)
    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]

    def __setattr__(self, name: str, value: object) -> None:
        if _frozen_flag(self):
            raise dataclasses.FrozenInstanceError(f"cannot assign to field {name!r} on a frozen AST node")
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        if _frozen_flag(self):
            raise dataclasses.FrozenInstanceError(f"cannot delete field {name!r} on a frozen AST node")
        object.__delattr__(self, name)

    def _is_frozen(self) -> bool:
        """Whether this node has been locked by :func:`freeze_ast`."""
        return _frozen_flag(self)


class CanonicalFrozenNode(FrozenNode, FrozenPublicValue):
    """A mutable node with canonical slots and an installed public field view.

    Equality and repr come from the public view; pickling and copying carry the
    canonical slots only, so private caches never enter a payload.
    """

    __slots__ = ()
    STATE_SLOTS: ClassVar[tuple[str, ...]] = ()

    def __getstate__(self) -> dict[str, object]:
        return public_state(self, self.STATE_SLOTS)

    def __setstate__(self, state: dict[str, object]) -> None:
        restore_state(self, state)


def freeze_ast(value: object) -> object:
    """Return *value* with every reachable mutable node and container frozen.

    Lists become tuples, dictionaries become read-only mappings, and every
    ``FrozenNode`` is locked. The traversal is in place for nodes, so the
    identity of the parsed root is preserved. It is idempotent: freezing an
    already frozen tree is a no-op.
    """
    return _freeze(value, {})


def copy_frozen_ast(value: object) -> object:
    """Return a frozen deep copy of *value*.

    The copy keeps the caller's tree untouched and preserves object sharing, so
    two fields that held one tail object still hold one copied object after the
    copy. A dataclass is rebuilt from its fields with the copied children, and a
    ``FrozenNode`` copy is locked before it is returned. Immutable
    values (scalars, enum members, a ``FrozenMapping``) keep their identity.

    The traversal is post-order over an explicit stack, so a tree at the depth
    the parser accepts does not grow the Python call stack.
    """
    memo: dict[int, object] = {}
    pending: list[tuple[object, bool]] = [(value, False)]
    while pending:
        current, rebuild = pending.pop()
        if not _is_composite(current):
            continue
        identity = id(current)
        if rebuild:
            # A shared child can be scheduled by more than one owner. The first
            # copy wins, so both owners keep sharing one object.
            memo.setdefault(identity, _rebuild(current, memo))
            continue
        if identity in memo:
            continue
        pending.append((current, True))
        for child in _composite_children(current):
            pending.append((child, False))
    return memo[id(value)] if _is_composite(value) else value


def _is_composite(value: object) -> bool:
    """True for a value whose children have to be copied or frozen."""
    if type(value) in _SCALAR_TYPES:
        return False
    if _is_literal(value):
        return True
    if isinstance(value, (list, tuple, dict)):
        return True
    return is_dataclass_instance(value)


def _is_literal(value: object) -> TypeGuard[IntLiteral | FloatLiteral]:
    """True for a numeric literal that carries mutable source metadata.

    ``IntLiteral`` and ``FloatLiteral`` subclass ``int`` and ``float`` but hold
    ``span``, ``clamped``, and ``written`` as ordinary attributes. Treating them
    as immutable scalars would share them with the caller across the project
    boundary, where those attributes could then be changed on both sides.
    """
    return "_source_literal" in type(value).__dict__


def _copy_literal(value: IntLiteral | FloatLiteral) -> object:
    """A detached copy of an ``IntLiteral`` or ``FloatLiteral``."""
    if isinstance(value, float):
        return type(value)(float(value), value.span, value.clamped, value.written)
    return type(value)(int(value), value.span, value.clamped, value.written)


def _canonical_slot_values(value: CanonicalFrozenNode) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, name) for name in type(value).STATE_SLOTS)


def _composite_children(value: object) -> tuple[object, ...]:
    """The direct child values of a composite value."""
    if _is_literal(value):
        return ()
    if _is_object_dict(value):
        return tuple(value.values())
    if _is_object_list(value):
        return tuple(value)
    if _is_object_tuple(value):
        return tuple(value)
    if isinstance(value, CanonicalFrozenNode):
        return _canonical_slot_values(value)
    return dataclass_field_values(value)


def _resolve(value: object, memo: dict[int, object]) -> object:
    """Return the copied form of *value*, or *value* when it is immutable."""
    return memo[id(value)] if _is_composite(value) else value


def _rebuild(value: object, memo: dict[int, object]) -> object:
    """Build one composite from its already-copied children."""
    if _is_literal(value):
        return _copy_literal(value)
    if _is_object_list(value):
        return tuple(_resolve(item, memo) for item in value)
    if _is_object_tuple(value):
        return tuple(_resolve(item, memo) for item in value)
    if _is_object_dict(value):
        return FrozenMapping({key: _resolve(item, memo) for key, item in value.items()})
    if isinstance(value, CanonicalFrozenNode):
        copy: object = type(value).__new__(type(value))
        for name in type(value).STATE_SLOTS:
            item = object.__getattribute__(value, name)
            object.__setattr__(copy, name, _resolve(item, memo))
        object.__setattr__(copy, "_frozen", True)
        return copy
    fields = {name: _resolve(item, memo) for name, item in dataclass_field_items(value)}
    copy = type(value)(**fields)
    if isinstance(copy, FrozenNode):
        object.__setattr__(copy, "_frozen", True)
    return copy


def _freeze(value: object, memo: dict[int, object]) -> object:
    if type(value) in _SCALAR_TYPES:
        return value
    if is_immutable_leaf(value):
        return value
    identity = id(value)
    memo_hit = memo.get(identity)
    if memo_hit is not None:
        return memo_hit
    if _is_literal(value):
        copied = _copy_literal(value)
        memo[identity] = copied
        return copied
    if isinstance(value, FrozenNode):
        if _frozen_flag(value):
            memo[identity] = value
            return value
        memo[identity] = value
        if isinstance(value, CanonicalFrozenNode):
            for name in type(value).STATE_SLOTS:
                item = object.__getattribute__(value, name)
                if type(item) in _SCALAR_TYPES:
                    continue
                object.__setattr__(value, name, _freeze(item, memo))
        else:
            for name, item in dataclass_field_items(value):
                if type(item) in _SCALAR_TYPES:
                    continue
                object.__setattr__(value, name, _freeze(item, memo))
        object.__setattr__(value, "_frozen", True)
        return value
    if isinstance(value, FrozenPublicValue):
        memo[identity] = value
        return value
    if _is_object_list(value):
        frozen = tuple(item if type(item) in _SCALAR_TYPES else _freeze(item, memo) for item in value)
        memo[identity] = frozen
        return frozen
    if _is_object_tuple(value):
        frozen = tuple(item if type(item) in _SCALAR_TYPES else _freeze(item, memo) for item in value)
        memo[identity] = frozen
        return frozen
    if _is_object_dict(value):
        mapping = FrozenMapping(
            {key: item if type(item) in _SCALAR_TYPES else _freeze(item, memo) for key, item in value.items()}
        )
        memo[identity] = mapping
        return mapping
    if is_dataclass_instance(value):
        # Frozen dataclasses from the model layer still contain containers that
        # need the same treatment, but they cannot be locked again.
        memo[identity] = value
        for name, item in dataclass_field_items(value):
            if type(item) in _SCALAR_TYPES:
                continue
            object.__setattr__(value, name, _freeze(item, memo))
        return value
    return value
