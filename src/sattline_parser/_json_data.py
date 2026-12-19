"""Lower-layer model-to-JSON conversion shared by serializers and projections.

The public serializer re-exports :func:`to_jsonable` from here, and project
projections can convert model values without importing the layer-5 public
serialization façade. The rules are the structural conversion documented on
:func:`~sattline_parser.serialization.to_jsonable`.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from enum import Enum
from json.encoder import encode_basestring, encode_basestring_ascii
from pathlib import Path
from typing import Protocol, TypeGuard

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

__all__ = ["to_jsonable", "write_json"]

_FLUSH_CHARS = 4096
_INDENT = "  "


class _JsonSink(Protocol):
    """A text stream that accepts JSON text chunks."""

    def write(self, text: str, /) -> int: ...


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


class _StreamingJsonEncoder:
    """Write model values directly as JSON without building an intermediate tree."""

    def __init__(
        self,
        stream: _JsonSink,
        *,
        compact: bool,
        ensure_ascii: bool,
        allow_nan: bool,
    ) -> None:
        self._stream = stream
        self._compact = compact
        self._allow_nan = allow_nan
        self._encode_string: Callable[[str], str] = encode_basestring_ascii if ensure_ascii else encode_basestring
        self._chunks: list[str] = []
        self._pending_chars = 0

    def encode(self, value: object, *, depth: int | None) -> None:
        self._value(value, remaining=depth, child_indices=None, level=0)
        self._flush()

    def _emit(self, text: str) -> None:
        self._chunks.append(text)
        self._pending_chars += len(text)
        if self._pending_chars >= _FLUSH_CHARS:
            self._flush()

    def _flush(self) -> None:
        self._stream.write("".join(self._chunks))
        self._chunks.clear()
        self._pending_chars = 0

    def _separator(self, *, first: bool, level: int) -> None:
        if self._compact:
            if not first:
                self._emit(",")
            return
        if not first:
            self._emit(",")
        self._emit("\n")
        self._emit(_INDENT * level)

    def _close(self, bracket: str, *, nonempty: bool, level: int) -> None:
        if nonempty and not self._compact:
            self._emit("\n")
            self._emit(_INDENT * level)
        self._emit(bracket)

    def _colon(self) -> None:
        self._emit(":" if self._compact else ": ")

    def _value(
        self,
        value: object,
        *,
        remaining: int | None,
        child_indices: dict[int, int] | None,
        level: int,
    ) -> None:
        if isinstance(value, Enum):
            self._value(value.value, remaining=None, child_indices=None, level=level)
            return
        if isinstance(value, IntLiteral):
            self._emit(str(int(value)))
            return
        if isinstance(value, FloatLiteral):
            self._emit(_json_float(float(value), allow_nan=self._allow_nan))
            return
        if value is None:
            self._emit("null")
            return
        if isinstance(value, bool):
            self._emit("true" if value else "false")
            return
        if isinstance(value, int):
            self._emit(str(value))
            return
        if isinstance(value, float):
            self._emit(_json_float(value, allow_nan=self._allow_nan))
            return
        if isinstance(value, str):
            self._emit(self._encode_string(value))
            return
        if isinstance(value, SourceSpan):
            self._write_span(value, level=level)
            return
        if isinstance(value, Path):
            self._emit(self._encode_string(str(value)))
            return
        if isinstance(value, (bytes, bytearray)):
            self._emit(self._encode_string(value.hex()))
            return
        if remaining is not None and remaining <= 0:
            self._emit(self._encode_string(_placeholder(value)))
            return
        next_remaining = None if remaining is None else remaining - 1
        if _is_object_mapping(value):
            self._write_mapping(value, remaining=next_remaining, level=level)
            return
        if _is_object_set(value):
            self._write_array(sorted(value, key=_sort_key), remaining=next_remaining, child_indices=None, level=level)
            return
        if _is_object_sequence(value):
            self._write_array(value, remaining=next_remaining, child_indices=child_indices, level=level)
            return
        if is_dataclass_instance(value):
            self._write_dataclass(
                value,
                remaining=next_remaining,
                child_indices=child_indices,
                level=level,
            )
            return
        self._emit(self._encode_string(repr(value)[:200]))

    def _write_span(self, span: SourceSpan, *, level: int) -> None:
        fields: tuple[tuple[str, object], ...] = (
            ("start", span.start),
            ("end", span.end),
            ("line", span.line),
            ("column", span.column),
        )
        self._write_object(fields, remaining=None, child_indices=None, level=level)

    def _write_mapping(
        self,
        value: Mapping[object, object],
        *,
        remaining: int | None,
        level: int,
    ) -> None:
        string_keys = all(isinstance(key, str) for key in value)
        if string_keys:
            items: Iterable[tuple[str, object]] = ((str(key), item) for key, item in value.items())
        else:
            converted: dict[str, object] = {}
            for key, item in value.items():
                converted[str(key)] = item
            items = converted.items()
        self._write_object(items, remaining=remaining, child_indices=None, level=level)

    def _write_object(
        self,
        items: Iterable[tuple[str, object]],
        *,
        remaining: int | None,
        child_indices: dict[int, int] | None,
        level: int,
    ) -> None:
        self._emit("{")
        first = True
        for key, item in items:
            self._separator(first=first, level=level + 1)
            self._emit(self._encode_string(key))
            self._colon()
            self._value(item, remaining=remaining, child_indices=child_indices, level=level + 1)
            first = False
        self._close("}", nonempty=not first, level=level)

    def _write_array(
        self,
        items: Iterable[object],
        *,
        remaining: int | None,
        child_indices: dict[int, int] | None,
        level: int,
    ) -> None:
        self._emit("[")
        first = True
        for item in items:
            self._separator(first=first, level=level + 1)
            self._value(item, remaining=remaining, child_indices=child_indices, level=level + 1)
            first = False
        self._close("]", nonempty=not first, level=level)

    def _write_dataclass(
        self,
        value: object,
        *,
        remaining: int | None,
        child_indices: dict[int, int] | None,
        level: int,
    ) -> None:
        indices = None
        if isinstance(value, (BasePicture, FrameModule, SingleModule, ModuleTypeDef)) and value.sections:
            indices = {id(child): index for index, child in enumerate(value.submodules)}
        self._emit("{")
        first = True
        for name, item in dataclass_field_items(value):
            self._separator(first=first, level=level + 1)
            self._emit(self._encode_string(name))
            self._colon()
            if name == "submodules" and child_indices and _is_object_sequence(item):
                self._write_mapped_sequence(item, child_indices=child_indices, remaining=remaining, level=level + 1)
            else:
                self._value(
                    item,
                    remaining=remaining,
                    child_indices=indices if name == "sections" else None,
                    level=level + 1,
                )
            first = False
        self._close("}", nonempty=not first, level=level)

    def _write_mapped_sequence(
        self,
        items: Sequence[object],
        *,
        child_indices: dict[int, int],
        remaining: int | None,
        level: int,
    ) -> None:
        if remaining is not None and remaining <= 0:
            self._emit(self._encode_string(_placeholder(items)))
            return
        next_remaining = None if remaining is None else remaining - 1
        mapped: Iterable[object] = (child_indices.get(id(child), child) for child in items)
        self._write_array(
            mapped,
            remaining=next_remaining,
            child_indices=None,
            level=level,
        )


def _json_float(value: float, *, allow_nan: bool) -> str:
    """Encode one float exactly as :func:`json.dumps` does."""
    return json.dumps(value, allow_nan=allow_nan)


def write_json(
    value: object,
    stream: _JsonSink,
    *,
    depth: int | None = None,
    compact: bool = False,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> None:
    """Write *value* as JSON text without building an intermediate JSON tree.

    The conversion follows :func:`to_jsonable` for model values and matches
    :func:`json.dumps` for JSON scalars, containers, indentation, escaping, and
    the ``allow_nan`` contract. ``compact`` selects the one-line form with
    ``(",", ":")`` separators; otherwise the output is indented by two spaces.
    """
    _StreamingJsonEncoder(
        stream,
        compact=compact,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    ).encode(value, depth=depth)
