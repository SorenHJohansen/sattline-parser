"""Lower-layer model-to-JSON conversion shared by serializers and projections.

The public serializer re-exports :func:`to_jsonable` from here, and project
projections can convert model values without importing the layer-5 public
serialization façade. The rules are the structural conversion documented on
:func:`~sattline_parser.serialization.to_jsonable`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import TypeGuard

from .models._reflection import dataclass_field_items, is_dataclass_instance
from .models.ast_model import (
    BasePicture,
    FloatLiteral,
    FrameModule,
    IntLiteral,
    ModuleTypeDef,
    SingleModule,
    SourceSpan,
)

__all__ = ["to_jsonable"]


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _is_object_set(value: object) -> TypeGuard[set[object] | frozenset[object]]:
    return isinstance(value, (set, frozenset))


def _is_object_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, Sequence)


def to_jsonable(value: object, *, depth: int | None = None) -> object:
    """Convert a model value into JSON-friendly data.

    Scalars, enums, paths, and source spans are emitted in full; dataclasses and
    containers recurse. ``depth`` bounds how many levels are expanded: scalar
    values never count as a level, and at the limit a composite value becomes a
    placeholder string. ``None`` means no limit.

    A :class:`~sattline_parser.ast.WalkEvent` serialises like any other
    dataclass, so ``parents`` becomes a list of ancestor nodes. Serialise
    ``event.node`` instead when only the node is of interest.
    """
    return _convert(value, remaining=depth)


def _convert(value: object, *, remaining: int | None, child_indices: dict[int, int] | None = None) -> object:
    # Leaves are emitted in full even at the depth limit: the limit bounds
    # composites, not scalars. An enum is checked before the scalar shortcut so
    # a ``StrEnum``/``IntEnum`` member is emitted as its plain value rather than
    # as the member object, and before the limit so it is never a placeholder.
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, IntLiteral):
        return int(value)
    if isinstance(value, FloatLiteral):
        return float(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, SourceSpan):
        return _span(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if remaining is not None and remaining <= 0:
        return _placeholder(value)
    next_remaining = None if remaining is None else remaining - 1
    if _is_object_mapping(value):
        return {str(key): _convert(item, remaining=next_remaining) for key, item in value.items()}
    if _is_object_set(value):
        return [_convert(item, remaining=next_remaining) for item in sorted(value, key=_sort_key)]
    if _is_object_sequence(value):
        return [_convert(item, remaining=next_remaining, child_indices=child_indices) for item in value]
    if is_dataclass_instance(value):
        indices = None
        if isinstance(value, (BasePicture, FrameModule, SingleModule, ModuleTypeDef)) and value.sections:
            indices = {id(child): index for index, child in enumerate(value.submodules)}
        result: dict[str, object] = {}
        for name, item in dataclass_field_items(value):
            if name == "submodules" and child_indices and _is_object_sequence(item):
                item = [child_indices.get(id(child), child) for child in item]
            result[name] = _convert(
                item, remaining=next_remaining, child_indices=indices if name == "sections" else None
            )
        return result
    return repr(value)[:200]


def _sort_key(value: object) -> tuple[str, str]:
    """A stable order for a set, whose iteration order is not meaningful."""
    return (type(value).__name__, repr(value))


def _span(span: SourceSpan) -> dict[str, object]:
    return {"start": span.start, "end": span.end, "line": span.line, "column": span.column}


def _placeholder(value: object) -> str:
    if _is_object_mapping(value):
        return f"<{len(value)} keys>"
    if _is_object_sequence(value) and not isinstance(value, (str, bytes, bytearray)):
        return f"<{len(value)} items>"
    if _is_object_set(value):
        return f"<{len(value)} items>"
    return f"<{type(value).__name__}>"
