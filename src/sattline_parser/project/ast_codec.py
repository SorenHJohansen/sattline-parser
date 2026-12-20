"""Compact typed binary codec for the parser-owned AST cache.

The codec replaces a pickled object graph with a self-describing byte stream
that can only rebuild the model classes in a static registry. Each value is
tagged by its exact wire type, model dataclasses carry a static class tag and
their fields in declaration order, and repeated instances use an object
reference table so shared spans, segments, tails, and section nodes keep their
identity. Canonical storage slots are encoded instead of the derived public
views, and private caches are never written.

Payloads are bounded by byte length and object count. Every length, count,
tag, enum member, reference, container shape, and model field type is checked
while decoding, so a malformed, truncated, or forged payload raises
:class:`AstCodecError` instead of constructing an arbitrary object or a partial
model with a wrong field type.
"""

from __future__ import annotations

import dataclasses
import struct
import types
import typing
from collections.abc import Callable, Mapping
from enum import Enum
from typing import TypeGuard

from sattline_parser.models import _ast_model_support as _support
from sattline_parser.models import ast_model as m
from sattline_parser.models import clauses as _clauses
from sattline_parser.models import expressions as _expressions
from sattline_parser.models import freeze as _freeze
from sattline_parser.models import header as _header
from sattline_parser.models import identifiers as _identifiers
from sattline_parser.models import properties as _properties
from sattline_parser.models import tails as _tails
from sattline_parser.models._reflection import dataclass_field_names
from sattline_parser.models.clauses import (
    Alignment,
    AssignClause,
    ClippingClause,
    ColourSpec,
    EnableClause,
    FlagClause,
    ModuleArguments,
    ModuleInViewClause,
    ModuleMarker,
    NestedClipping,
    NestedClippingValue,
    PickButton,
    PolygonPoint,
    ProcedureCall,
    ScaleSelector,
    TailedClause,
    ZoomLimits,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.freeze import CanonicalFrozenNode, FrozenMapping, FrozenNode, freeze_ast
from sattline_parser.models.header import HeaderInfo
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.tails import LitStringTail, VarTail

__all__ = [
    "AST_CODEC_MAGIC",
    "AST_CODEC_VERSION",
    "MAX_AST_OBJECT_COUNT",
    "MAX_AST_PAYLOAD_BYTES",
    "AstCodecError",
    "decode_payload",
    "encode_payload",
]

#: Prefix of every compact payload. It is distinct from both the old pickle
#: envelope magic and the pickle stream marker.
AST_CODEC_MAGIC = b"SATTLINE-AST-CODEC\n"
AST_CODEC_VERSION = 1

#: A payload larger than this is refused before any decoding work starts.
MAX_AST_PAYLOAD_BYTES = 64 * 1024 * 1024
#: Upper bound on reference-bearing values in one payload.
MAX_AST_OBJECT_COUNT = 1_000_000

# Value tags. 0x00..0x0F are distinct non-referenceable values or headers;
# 0x10..0x2F are small non-negative integers; 0x30..0xFF are registered model
# dataclass tags.
_TAG_NONE = 0x00
_TAG_FALSE = 0x01
_TAG_TRUE = 0x02
_TAG_INT = 0x03
_TAG_FLOAT = 0x04
_TAG_STR = 0x05
_TAG_BYTES = 0x06
_TAG_LIST = 0x07
_TAG_TUPLE = 0x08
_TAG_DICT = 0x09
_TAG_FROZEN_MAPPING = 0x0A
_TAG_ENUM = 0x0B
_TAG_REF = 0x0C
_TAG_INT_LITERAL = 0x0D
_TAG_LAYER_INFO = 0x0E
_TAG_FLOAT_LITERAL = 0x0F

_TAG_SMALL_INT_BASE = 0x10
_TAG_SMALL_INT_MAX = 0x2F
_SMALL_INT_MAX = _TAG_SMALL_INT_MAX - _TAG_SMALL_INT_BASE
_TAG_CLASS_BASE = 0x30
_MAX_CLASS_TAGS = 0x100 - _TAG_CLASS_BASE

_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1
_UINT64_MAX = (1 << 64) - 1

_PENDING = object()
_WAIT = object()

_FLOAT_STRUCT = struct.Struct("<d")
_HEADER_BYTES = AST_CODEC_MAGIC + bytes((AST_CODEC_VERSION,))


class AstCodecError(ValueError):
    """A compact AST cache payload could not be encoded or decoded safely."""


class _DecodeError(Exception):
    """Internal wire-format failure converted to :class:`AstCodecError`."""


class _ClassInfo:
    """Static wire schema for one model dataclass."""

    __slots__ = ("cls", "has_frozen_flag", "slots", "tag")

    def __init__(self, cls: type[object], slots: tuple[str, ...], has_frozen_flag: bool, tag: int) -> None:
        self.cls = cls
        self.slots = slots
        self.has_frozen_flag = has_frozen_flag
        self.tag = tag


def _model_class_names() -> tuple[type[object], ...]:
    return (
        m.BasePicture,
        m.SingleModule,
        m.FrameModule,
        m.ModuleTypeDef,
        m.ModuleSection,
        m.ModuleTypeInstance,
        m.ModuleHeader,
        m.ModuleDef,
        m.ModuleCode,
        m.DataType,
        m.Variable,
        m.ParameterMapping,
        m.Sequence,
        m.Equation,
        m.GraphObject,
        m.InteractObject,
        m.GraphicsBinding,
        m.GraphicsPayloadPosition,
        m.GraphicsPayloadPositionMap,
        m.SourceSpan,
        m.SFCStep,
        m.SFCTransition,
        m.SFCAlternative,
        m.SFCParallel,
        m.SFCSubsequence,
        m.SFCTransitionSub,
        m.SFCFork,
        m.SFCCodeBlocks,
        IdentifierSegment,
        HeaderInfo,
        Alignment,
        AssignClause,
        ClippingClause,
        ColourSpec,
        EnableClause,
        FlagClause,
        ModuleArguments,
        ModuleInViewClause,
        ModuleMarker,
        NestedClipping,
        NestedClippingValue,
        PickButton,
        PolygonPoint,
        ProcedureCall,
        ScaleSelector,
        TailedClause,
        ZoomLimits,
        CodeComment,
        VarRef,
        BoolOp,
        NotOp,
        Compare,
        BinOp,
        UnaryOp,
        FuncCall,
        TernaryOp,
        Assignment,
        FuncCallStmt,
        IfStmt,
        LitStringTail,
        VarTail,
    )


def _schema_slots(cls: type[object]) -> tuple[str, ...]:
    if cls is VarRef:
        return ("_segments", "state", "span")
    if issubclass(cls, CanonicalFrozenNode):
        return cls.STATE_SLOTS
    return dataclass_field_names(object.__new__(cls))


def _build_registry() -> tuple[tuple[_ClassInfo, ...], dict[type[object], _ClassInfo]]:
    infos: list[_ClassInfo] = []
    by_type: dict[type[object], _ClassInfo] = {}
    classes = _model_class_names()
    if len(classes) > _MAX_CLASS_TAGS:
        raise AssertionError("AST class registry exceeds the one-byte tag space")
    for raw_cls in classes:
        cls = raw_cls
        if not dataclasses.is_dataclass(cls):
            raise AssertionError(f"registered AST class {cls.__name__} is not a dataclass")
        tag = _TAG_CLASS_BASE + len(infos)
        info = _ClassInfo(
            cls=cls,
            slots=_schema_slots(cls),
            has_frozen_flag=issubclass(cls, FrozenNode),
            tag=tag,
        )
        infos.append(info)
        by_type[cls] = info
    return tuple(infos), by_type


_CLASS_INFOS, _CLASS_BY_TYPE = _build_registry()

_LITERAL_TAGS: dict[type[object], tuple[int, bool]] = {
    m.IntLiteral: (_TAG_INT_LITERAL, False),
    m.LayerInfo: (_TAG_LAYER_INFO, False),
    m.FloatLiteral: (_TAG_FLOAT_LITERAL, True),
}

_ENUM_TYPES: tuple[type[Enum], ...] = (m.ScalarDatatype, m.MappingSource)
_ENUM_INDEX: dict[type[object], int] = {enum_cls: index for index, enum_cls in enumerate(_ENUM_TYPES)}
_ENUM_MEMBERS: tuple[tuple[Enum, ...], ...] = tuple(tuple(enum_cls) for enum_cls in _ENUM_TYPES)
_ENUM_MEMBER_INDEX: dict[type[object], dict[object, int]] = {
    enum_cls: {member: index for index, member in enumerate(members)}
    for enum_cls, members in zip(_ENUM_TYPES, _ENUM_MEMBERS, strict=True)
}

_MODULE_CONTAINER_TYPES: frozenset[type[object]] = frozenset(
    {m.BasePicture, m.SingleModule, m.FrameModule, m.ModuleTypeDef}
)

type _Predicate = Callable[[object], bool]


def _is_none(value: object) -> bool:
    return value is None


def _is_always(value: object) -> bool:
    del value
    return True


def _is_bool(value: object) -> bool:
    return type(value) is bool


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_float(value: object) -> bool:
    return isinstance(value, float)


def _is_str(value: object) -> bool:
    return isinstance(value, str)


def _is_bytes(value: object) -> bool:
    return type(value) is bytes


def _is_any_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _is_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return type(value) is tuple


def _is_class(value: object) -> TypeGuard[type[object]]:
    return isinstance(value, type)


def _is_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _sequence_tuple(item: _Predicate) -> _Predicate:
    def validates(value: object) -> bool:
        if not _is_tuple(value):
            return False
        return all(item(member) for member in value)

    return validates


def _sequence_list_or_tuple(item: _Predicate) -> _Predicate:
    def validates(value: object) -> bool:
        if not _is_any_sequence(value):
            return False
        return all(item(member) for member in value)

    return validates


def _compile_predicate(annotation: object, namespace: dict[str, object]) -> _Predicate:
    """Build a runtime type predicate for one resolved model field annotation."""
    if annotation is object:
        return _is_always
    if annotation is type(None):
        return _is_none
    if annotation is bool:
        return _is_bool
    if annotation is int:
        return _is_int
    if annotation is float:
        return _is_float
    if annotation is str:
        return _is_str
    if annotation is bytes:
        return _is_bytes
    if isinstance(annotation, typing.TypeAliasType):
        return _compile_predicate(annotation.__value__, namespace)
    if _is_class(annotation):
        if issubclass(annotation, Enum):
            return lambda value: isinstance(value, annotation)
        if typing.is_typeddict(annotation):
            raw_hints = typing.get_type_hints(annotation, globalns=namespace, localns=namespace)
            fields = {name: _compile_predicate(hint, namespace) for name, hint in raw_hints.items()}

            def typed_dict_valid(value: object) -> bool:
                if not _is_mapping(value):
                    return False
                for key, member in value.items():
                    if not isinstance(key, str):
                        return False
                    field_predicate = fields.get(key)
                    if field_predicate is not None and not field_predicate(member):
                        return False
                return True

            return typed_dict_valid
        return lambda value: isinstance(value, annotation)
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is typing.Union or origin is types.UnionType:
        predicates = tuple(_compile_predicate(arg, namespace) for arg in args)
        return lambda value: any(predicate(value) for predicate in predicates)
    if origin is typing.Literal:
        return lambda value: any(type(value) is type(item) and value == item for item in args)
    if origin is list:
        item = _compile_predicate(args[0], namespace)
        return _sequence_list_or_tuple(item)
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return _sequence_list_or_tuple(_compile_predicate(args[0], namespace))
        items = tuple(_compile_predicate(arg, namespace) for arg in args)

        def fixed_tuple_valid(value: object) -> bool:
            if not _is_any_sequence(value):
                return False
            if len(value) != len(items):
                return False
            return all(predicate(member) for predicate, member in zip(items, value, strict=True))

        return fixed_tuple_valid
    if origin is Mapping:
        key = _compile_predicate(args[0], namespace)
        member = _compile_predicate(args[1], namespace)

        def mapping_valid(value: object) -> bool:
            if not _is_mapping(value):
                return False
            return all(key(key_item) and member(member_item) for key_item, member_item in value.items())

        return mapping_valid
    raise TypeError(f"unsupported AST field annotation {annotation!r}")


def _build_slot_validators() -> dict[type[object], tuple[tuple[str, _Predicate], ...]]:
    namespace: dict[str, object] = {}
    for module in (m, _support, _clauses, _expressions, _freeze, _header, _identifiers, _properties, _tails):
        namespace.update(vars(module))
    for info in _CLASS_INFOS:
        namespace[info.cls.__name__] = info.cls
    result: dict[type[object], tuple[tuple[str, _Predicate], ...]] = {}
    for info in _CLASS_INFOS:
        hints = typing.get_type_hints(info.cls, globalns=namespace, localns=namespace)
        validators = tuple((slot, _compile_predicate(hints[slot], namespace)) for slot in info.slots if slot in hints)
        if info.cls is m.ModuleHeader:
            tail = _compile_predicate(namespace["Tail"], namespace)
            ungrouped = _sequence_list_or_tuple(tail)

            def optional_ungrouped(value: object, item: _Predicate = ungrouped) -> bool:
                return value is None or item(value)

            validators = (
                *validators,
                ("_coordinate_tails", _sequence_tuple(_sequence_tuple(tail))),
                ("_ungrouped_tails", optional_ungrouped),
            )
        result[info.cls] = validators
    return result


_SLOT_VALIDATORS: dict[type[object], tuple[tuple[str, _Predicate], ...]] = _build_slot_validators()


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_frozen_mapping(value: object) -> TypeGuard[FrozenMapping[object, object]]:
    return isinstance(value, FrozenMapping)


def _is_frozen_node(value: object) -> bool:
    try:
        return bool(object.__getattribute__(value, "_frozen"))
    except AttributeError:
        return False


def _write_uvarint(out: bytearray, value: int) -> None:
    if value < 0 or value > _UINT64_MAX:
        raise AstCodecError("integer is outside the cache codec range")
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def _write_svarint(out: bytearray, value: int) -> None:
    if value < _INT64_MIN or value > _INT64_MAX:
        raise AstCodecError("integer is outside the cache codec range")
    encoded = (value << 1) if value >= 0 else ((-value << 1) - 1)
    _write_uvarint(out, encoded)


def _write_text(out: bytearray, text: str) -> None:
    encoded = text.encode("utf-8", "surrogatepass")
    _write_uvarint(out, len(encoded))
    out.extend(encoded)


def _write_bytes(out: bytearray, data: bytes) -> None:
    _write_uvarint(out, len(data))
    out.extend(data)


class _FinishRef:
    """Stack marker that clears an object's in-progress state."""

    __slots__ = ("identity",)

    def __init__(self, identity: int) -> None:
        self.identity = identity


def _check_encode_bound(out: bytearray) -> None:
    if len(out) > MAX_AST_PAYLOAD_BYTES:
        raise AstCodecError("AST payload exceeds the cache codec byte bound")


def _push_container_children(stack: list[object], items: list[object] | tuple[object, ...]) -> None:
    for item in reversed(items):
        stack.append(item)


def _encode_scalar(value: object, cls: type[object], out: bytearray) -> bool:
    """Encode a value with no object identity, returning whether it matched."""
    if value is None:
        out.append(_TAG_NONE)
        return True
    if cls is bool:
        out.append(_TAG_TRUE if value else _TAG_FALSE)
        return True
    if cls is int and isinstance(value, int):
        if 0 <= value <= _SMALL_INT_MAX:
            out.append(_TAG_SMALL_INT_BASE + value)
        else:
            out.append(_TAG_INT)
            _write_svarint(out, value)
        return True
    if cls is float and isinstance(value, float):
        out.append(_TAG_FLOAT)
        out.extend(_FLOAT_STRUCT.pack(value))
        return True
    if cls is str and isinstance(value, str):
        out.append(_TAG_STR)
        _write_text(out, value)
        return True
    if cls is bytes and isinstance(value, bytes):
        out.append(_TAG_BYTES)
        _write_bytes(out, value)
        return True
    if isinstance(value, Enum):
        enum_index = _ENUM_INDEX.get(cls)
        if enum_index is None:
            raise AstCodecError(f"unregistered enum type {cls.__name__}")
        member_index = _ENUM_MEMBER_INDEX[cls].get(value)
        if member_index is None:
            raise AstCodecError(f"unregistered enum member {value!r}")
        out.append(_TAG_ENUM)
        _write_uvarint(out, enum_index)
        _write_uvarint(out, member_index)
        return True
    return False


def _begin_object_ref(identity: int, seen: dict[int, int], pending: set[int]) -> None:
    if len(seen) >= MAX_AST_OBJECT_COUNT:
        raise AstCodecError("AST payload exceeds the cache codec object bound")
    seen[identity] = len(seen)
    pending.add(identity)


def _encode_sequence(
    value: list[object] | tuple[object, ...],
    tag: int,
    out: bytearray,
    stack: list[object],
    identity: int,
    seen: dict[int, int],
    pending: set[int],
) -> None:
    _begin_object_ref(identity, seen, pending)
    out.append(tag)
    _write_uvarint(out, len(value))
    stack.append(_FinishRef(identity))
    _push_container_children(stack, value)


def _encode_mapping(
    value: Mapping[object, object],
    tag: int,
    out: bytearray,
    stack: list[object],
    identity: int,
    seen: dict[int, int],
    pending: set[int],
    *,
    label: str,
) -> None:
    pairs = list(value.items())
    for key, _item in pairs:
        if type(key) is not str:
            raise AstCodecError(f"{label} keys must be strings")
    _begin_object_ref(identity, seen, pending)
    out.append(tag)
    _write_uvarint(out, len(pairs))
    stack.append(_FinishRef(identity))
    for key, item in reversed(pairs):
        stack.append(item)
        stack.append(key)


def _encode_literal(
    value: object,
    literal_tag: int,
    is_float: bool,
    out: bytearray,
    identity: int,
    seen: dict[int, int],
    pending: set[int],
) -> None:
    _begin_object_ref(identity, seen, pending)
    out.append(literal_tag)
    if is_float:
        if not isinstance(value, float):
            raise AstCodecError("invalid float literal")
        out.extend(_FLOAT_STRUCT.pack(float(value)))
    else:
        if not isinstance(value, int):
            raise AstCodecError("invalid integer literal")
        _write_svarint(out, int(value))
    clamped = object.__getattribute__(value, "clamped")
    out.append(1 if clamped else 0)
    written = object.__getattribute__(value, "written")
    if written is None:
        out.append(0)
    elif type(written) is str:
        out.append(1)
        _write_text(out, written)
    else:
        raise AstCodecError("literal written spelling must be a string or None")
    _encode_span_leaf(object.__getattribute__(value, "span"), out, seen)
    pending.discard(identity)


def _encode_span_leaf(span: object, out: bytearray, seen: dict[int, int]) -> None:
    if span is None:
        out.append(_TAG_NONE)
        return
    if type(span) is not m.SourceSpan:
        raise AstCodecError("literal span must be a SourceSpan or None")
    identity = id(span)
    existing_ref = seen.get(identity)
    if existing_ref is not None:
        out.append(_TAG_REF)
        _write_uvarint(out, existing_ref)
        return
    if len(seen) >= MAX_AST_OBJECT_COUNT:
        raise AstCodecError("AST payload exceeds the cache codec object bound")
    seen[identity] = len(seen)
    info = _CLASS_BY_TYPE[m.SourceSpan]
    out.append(info.tag)
    for slot in info.slots:
        _write_svarint(out, object.__getattribute__(span, slot))


def _encode_dataclass(
    value: object,
    info: _ClassInfo,
    out: bytearray,
    stack: list[object],
    identity: int,
    seen: dict[int, int],
    pending: set[int],
) -> None:
    _begin_object_ref(identity, seen, pending)
    out.append(info.tag)
    if info.cls is m.SourceSpan:
        for slot in info.slots:
            _write_svarint(out, object.__getattribute__(value, slot))
        pending.discard(identity)
        return
    if info.cls is IdentifierSegment:
        _write_text(out, object.__getattribute__(value, "spelling"))
        out.append(1 if object.__getattribute__(value, "quoted") else 0)
        pending.discard(identity)
        return
    if info.has_frozen_flag:
        out.append(1 if _is_frozen_node(value) else 0)
    stack.append(_FinishRef(identity))
    for slot in reversed(info.slots):
        stack.append(object.__getattribute__(value, slot))


def _encode_reference_value(
    value: object,
    cls: type[object],
    out: bytearray,
    stack: list[object],
    identity: int,
    seen: dict[int, int],
    pending: set[int],
) -> None:
    if cls is list and _is_object_list(value):
        _encode_sequence(value, _TAG_LIST, out, stack, identity, seen, pending)
        return
    if cls is tuple and _is_object_tuple(value):
        _encode_sequence(value, _TAG_TUPLE, out, stack, identity, seen, pending)
        return
    if cls is dict and _is_object_dict(value):
        _encode_mapping(value, _TAG_DICT, out, stack, identity, seen, pending, label="AST property mapping")
        return
    if cls is FrozenMapping and _is_frozen_mapping(value):
        _encode_mapping(value, _TAG_FROZEN_MAPPING, out, stack, identity, seen, pending, label="frozen AST mapping")
        return
    literal_spec = _LITERAL_TAGS.get(cls)
    if literal_spec is not None:
        _encode_literal(value, literal_spec[0], literal_spec[1], out, identity, seen, pending)
        return
    info = _CLASS_BY_TYPE.get(cls)
    if info is None:
        raise AstCodecError(f"unsupported AST value type {cls.__name__}")
    _encode_dataclass(value, info, out, stack, identity, seen, pending)


def _encode_value(root: object, out: bytearray) -> None:
    seen: dict[int, int] = {}
    pending: set[int] = set()
    stack: list[object] = [root]
    while stack:
        current = stack.pop()
        if isinstance(current, _FinishRef):
            pending.discard(current.identity)
            continue
        value = current
        cls = type(value)
        if _encode_scalar(value, cls, out):
            continue
        identity = id(value)
        existing_ref = seen.get(identity)
        if existing_ref is not None:
            if identity in pending:
                raise AstCodecError("AST payload contains a reference cycle")
            out.append(_TAG_REF)
            _write_uvarint(out, existing_ref)
            continue
        _encode_reference_value(value, cls, out, stack, identity, seen, pending)
    _check_encode_bound(out)


def encode_payload(version: int, value: object) -> bytes:
    """Encode one cache payload record for *version* and root *value*."""
    if type(version) is not int or version < 0:
        raise AstCodecError("cache payload version must be a non-negative integer")
    out = bytearray(_HEADER_BYTES)
    _write_uvarint(out, version)
    _encode_value(value, out)
    return bytes(out)


class _Reader:
    """Bounds-checked cursor over one payload byte string."""

    __slots__ = ("data", "length", "pos")

    data: bytes
    length: int
    pos: int

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.length = len(data)
        self.pos = 0

    def remaining(self) -> int:
        return self.length - self.pos

    def advance(self, count: int) -> None:
        self.pos += count

    def byte(self) -> int:
        if self.pos >= self.length:
            raise _DecodeError("truncated payload")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def take(self, count: int) -> bytes:
        if count > self.remaining():
            raise _DecodeError("truncated payload")
        start = self.pos
        self.pos += count
        return self.data[start : start + count]

    def uvarint(self) -> int:
        pos = self.pos
        data = self.data
        length = self.length
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        if byte < 0x80:
            self.pos = pos
            return byte
        result = byte & 0x7F
        shift = 7
        for _ in range(8):
            if pos >= length:
                raise _DecodeError("truncated payload")
            byte = data[pos]
            pos += 1
            result |= (byte & 0x7F) << shift
            if byte < 0x80:
                self.pos = pos
                return result
            shift += 7
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        self.pos = pos
        if byte & 0x80:
            raise _DecodeError("varint is too long")
        if byte > 1:
            raise _DecodeError("varint overflows 64 bits")
        return result | (byte << 63)

    def svarint(self) -> int:
        encoded = self.uvarint()
        return (encoded >> 1) ^ -(encoded & 1)

    def float64(self) -> float:
        raw = self.take(8)
        return float(_FLOAT_STRUCT.unpack(raw)[0])

    def text(self) -> str:
        length = self.uvarint()
        if length > self.remaining():
            raise _DecodeError("string extends past the payload")
        raw = self.take(length)
        try:
            return raw.decode("utf-8", "surrogatepass")
        except UnicodeDecodeError as exc:
            raise _DecodeError("invalid UTF-8 string") from exc

    def blob(self) -> bytes:
        length = self.uvarint()
        if length > self.remaining():
            raise _DecodeError("bytes extend past the payload")
        return self.take(length)


def _register_ref(refs: list[object]) -> int:
    if len(refs) >= MAX_AST_OBJECT_COUNT:
        raise _DecodeError("payload exceeds the object bound")
    refs.append(_PENDING)
    return len(refs) - 1


class _ClassFrame:
    """Decodes the fixed ordered slots of one model dataclass."""

    __slots__ = ("frozen_flag", "index", "obj", "ref_id", "slots", "total")

    def __init__(
        self,
        *,
        obj: object,
        slots: tuple[str, ...],
        ref_id: int,
        frozen_flag: bool,
    ) -> None:
        self.obj = obj
        self.slots = slots
        self.ref_id = ref_id
        self.frozen_flag = frozen_flag
        self.index = 0
        self.total = len(slots)


class _SequenceFrame:
    """Decodes one list or tuple value."""

    __slots__ = ("as_tuple", "index", "items", "ref_id", "total")

    def __init__(self, *, as_tuple: bool, total: int, ref_id: int) -> None:
        self.as_tuple = as_tuple
        self.items: list[object] = []
        self.total = total
        self.ref_id = ref_id
        self.index = 0

    def accept(self, value: object, refs: list[object]) -> object:
        self.items.append(value)
        self.index += 1
        if self.index < self.total:
            return _WAIT
        result: object = tuple(self.items) if self.as_tuple else self.items
        refs[self.ref_id] = result
        return result


class _MappingFrame:
    """Decodes one dict or read-only FrozenMapping value."""

    __slots__ = ("as_frozen", "data", "index", "key", "ref_id", "total")

    def __init__(self, *, as_frozen: bool, pairs: int, ref_id: int) -> None:
        self.as_frozen = as_frozen
        self.data: dict[str, object] = {}
        self.total = pairs * 2
        self.ref_id = ref_id
        self.key = ""
        self.index = 0

    def accept(self, value: object, refs: list[object]) -> object:
        index = self.index
        if index % 2 == 0:
            if type(value) is not str:
                raise _DecodeError("mapping key must be a string")
            self.key = value
        else:
            key = self.key
            if key in self.data:
                raise _DecodeError("duplicate mapping key")
            self.data[key] = value
        self.index = index + 1
        if self.index < self.total:
            return _WAIT
        result: object
        if self.as_frozen:
            frozen: FrozenMapping[str, object] = FrozenMapping()
            object.__setattr__(frozen, "_data", self.data)
            result = frozen
        else:
            result = self.data
        refs[self.ref_id] = result
        return result


type _Frame = _ClassFrame | _SequenceFrame | _MappingFrame


def _new_frozen_mapping(data: dict[str, object]) -> FrozenMapping[str, object]:
    frozen: FrozenMapping[str, object] = FrozenMapping()
    object.__setattr__(frozen, "_data", data)
    return frozen


def _validate_varref(value: object) -> None:
    segments = object.__getattribute__(value, "_segments")
    if not _is_object_tuple(segments):
        raise _DecodeError("VarRef segments must be a tuple")
    for segment in segments:
        if type(segment) is not IdentifierSegment:
            raise _DecodeError("VarRef segment has the wrong type")
    state = object.__getattribute__(value, "state")
    if not (state is None or type(state) is str):
        raise _DecodeError("VarRef state must be a string or None")
    span = object.__getattribute__(value, "span")
    if not (span is None or type(span) is m.SourceSpan):
        raise _DecodeError("VarRef span must be a SourceSpan or None")


def _validate_module_container(value: object) -> None:
    if type(value) is not m.ModuleTypeDef and type(object.__getattribute__(value, "header")) is not m.ModuleHeader:
        raise _DecodeError("module header has the wrong type")
    raw_sections = object.__getattribute__(value, "_sections")
    if not (_is_object_list(raw_sections) or _is_object_tuple(raw_sections)):
        raise _DecodeError("module sections must be a sequence")
    for section in raw_sections:
        if type(section) is not m.ModuleSection:
            raise _DecodeError("module section has the wrong type")
    aggregate_state = object.__getattribute__(value, "_aggregate_state")
    if aggregate_state is not None and (
        not (_is_object_list(aggregate_state) or _is_object_tuple(aggregate_state)) or len(aggregate_state) != 7
    ):
        raise _DecodeError("module aggregate state must be None or a seven-item sequence")


def _validate_module_code(value: object) -> None:
    raw_items = object.__getattribute__(value, "items")
    if raw_items is not None:
        if not (_is_object_list(raw_items) or _is_object_tuple(raw_items)):
            raise _DecodeError("ModuleCode items must be a sequence or None")
        for item in raw_items:
            if type(item) not in (m.Sequence, m.Equation):
                raise _DecodeError("ModuleCode item has the wrong type")
    if type(object.__getattribute__(value, "_sequences_present")) is not bool:
        raise _DecodeError("ModuleCode sequence presence flag must be a boolean")
    if type(object.__getattribute__(value, "_equationblocks_present")) is not bool:
        raise _DecodeError("ModuleCode equation presence flag must be a boolean")


def _validate_instance(value: object) -> None:
    cls = type(value)
    if cls is VarRef:
        _validate_varref(value)
    elif cls in _MODULE_CONTAINER_TYPES:
        _validate_module_container(value)
    elif cls is m.ModuleCode:
        _validate_module_code(value)
    for slot, predicate in _SLOT_VALIDATORS.get(cls, ()):
        if not predicate(object.__getattribute__(value, slot)):
            raise _DecodeError(f"{cls.__name__}.{slot} has the wrong type")


def _read_enum_header(reader: _Reader) -> Enum:
    enum_index = reader.uvarint()
    if enum_index >= len(_ENUM_MEMBERS):
        raise _DecodeError("unknown enum class tag")
    members = _ENUM_MEMBERS[enum_index]
    member_index = reader.uvarint()
    if member_index >= len(members):
        raise _DecodeError("unknown enum member index")
    return members[member_index]


def _read_ref_header(reader: _Reader, refs: list[object]) -> object:
    ref_id = reader.uvarint()
    if ref_id >= len(refs):
        raise _DecodeError("reference points past the object table")
    target = refs[ref_id]
    if target is _PENDING:
        raise _DecodeError("forward or cyclic object reference")
    return target


def _read_sequence_header(
    reader: _Reader,
    refs: list[object],
    frames: list[_Frame],
    *,
    as_tuple: bool,
) -> object:
    count = reader.uvarint()
    if count > MAX_AST_OBJECT_COUNT or count > reader.remaining():
        raise _DecodeError("sequence length exceeds its bound")
    ref_id = _register_ref(refs)
    if count == 0:
        empty: object = () if as_tuple else []
        refs[ref_id] = empty
        return empty
    frames.append(_SequenceFrame(as_tuple=as_tuple, total=count, ref_id=ref_id))
    return _WAIT


def _read_mapping_header(
    reader: _Reader,
    refs: list[object],
    frames: list[_Frame],
    *,
    as_frozen: bool,
) -> object:
    pairs = reader.uvarint()
    if pairs > MAX_AST_OBJECT_COUNT or pairs > reader.remaining() // 2:
        raise _DecodeError("mapping length exceeds its bound")
    ref_id = _register_ref(refs)
    if pairs == 0:
        empty_map: object = _new_frozen_mapping({}) if as_frozen else {}
        refs[ref_id] = empty_map
        return empty_map
    frames.append(_MappingFrame(as_frozen=as_frozen, pairs=pairs, ref_id=ref_id))
    return _WAIT


def _read_literal_header(
    reader: _Reader,
    refs: list[object],
    frames: list[_Frame],
    tag: int,
) -> object:
    is_float = tag == _TAG_FLOAT_LITERAL
    raw_value: int | float = reader.float64() if is_float else reader.svarint()
    clamped_byte = reader.byte()
    if clamped_byte > 1:
        raise _DecodeError("literal clamped flag must be 0 or 1")
    written_marker = reader.byte()
    if written_marker == 0:
        written: str | None = None
    elif written_marker == 1:
        written = reader.text()
    else:
        raise _DecodeError("literal written marker must be 0 or 1")
    literal: object
    if is_float:
        literal = m.FloatLiteral(float(raw_value), None, bool(clamped_byte), written)
    elif tag == _TAG_LAYER_INFO:
        literal = m.LayerInfo(int(raw_value), None, bool(clamped_byte), written)
    else:
        literal = m.IntLiteral(int(raw_value), None, bool(clamped_byte), written)
    ref_id = _register_ref(refs)
    refs[ref_id] = literal
    span = _read_header(reader, refs, frames)
    if span is _WAIT or not (span is None or type(span) is m.SourceSpan):
        raise _DecodeError("literal span must be a SourceSpan or None")
    object.__setattr__(literal, "span", span)
    return literal


def _read_class_header(
    reader: _Reader,
    refs: list[object],
    frames: list[_Frame],
    tag: int,
) -> object:
    class_index = tag - _TAG_CLASS_BASE
    if class_index >= len(_CLASS_INFOS):
        raise _DecodeError("forged AST class tag")
    info = _CLASS_INFOS[class_index]
    if info.cls is m.SourceSpan:
        span = m.SourceSpan(reader.svarint(), reader.svarint(), reader.svarint(), reader.svarint())
        ref_id = _register_ref(refs)
        refs[ref_id] = span
        return span
    if info.cls is IdentifierSegment:
        spelling = reader.text()
        quoted_byte = reader.byte()
        if quoted_byte > 1:
            raise _DecodeError("IdentifierSegment quoted flag must be 0 or 1")
        segment = IdentifierSegment(spelling, quoted_byte == 1)
        ref_id = _register_ref(refs)
        refs[ref_id] = segment
        return segment
    frozen_flag = False
    if info.has_frozen_flag:
        flag_byte = reader.byte()
        if flag_byte > 1:
            raise _DecodeError(f"frozen flag on {info.cls.__name__} must be 0 or 1")
        frozen_flag = flag_byte == 1
    obj = object.__new__(info.cls)
    ref_id = _register_ref(refs)
    frames.append(
        _ClassFrame(
            obj=obj,
            slots=info.slots,
            ref_id=ref_id,
            frozen_flag=frozen_flag,
        )
    )
    return _WAIT


def _read_header(reader: _Reader, refs: list[object], frames: list[_Frame]) -> object:
    pos = reader.pos
    if pos >= reader.length:
        raise _DecodeError("truncated payload")
    tag = reader.data[pos]
    reader.pos = pos + 1
    if tag >= _TAG_CLASS_BASE:
        return _read_class_header(reader, refs, frames, tag)
    if tag >= _TAG_SMALL_INT_BASE:
        return tag - _TAG_SMALL_INT_BASE
    if tag == _TAG_NONE:
        return None
    if tag == _TAG_FALSE:
        return False
    if tag == _TAG_TRUE:
        return True
    if tag == _TAG_INT:
        return reader.svarint()
    if tag == _TAG_FLOAT:
        return reader.float64()
    if tag == _TAG_STR:
        return reader.text()
    if tag == _TAG_BYTES:
        return reader.blob()
    if tag == _TAG_ENUM:
        return _read_enum_header(reader)
    if tag == _TAG_REF:
        return _read_ref_header(reader, refs)
    if tag in (_TAG_LIST, _TAG_TUPLE):
        return _read_sequence_header(reader, refs, frames, as_tuple=tag == _TAG_TUPLE)
    if tag in (_TAG_DICT, _TAG_FROZEN_MAPPING):
        return _read_mapping_header(reader, refs, frames, as_frozen=tag == _TAG_FROZEN_MAPPING)
    return _read_literal_header(reader, refs, frames, tag)


def _decode_ast_value(reader: _Reader) -> object:
    refs: list[object] = []
    frames: list[_Frame] = []
    read_header = _read_header
    value = read_header(reader, refs, frames)
    if value is not _WAIT:
        if reader.remaining() != 0:
            raise _DecodeError("trailing bytes after the root value")
        return value
    while True:
        value = read_header(reader, refs, frames)
        if value is _WAIT:
            continue
        while True:
            if not frames:
                if reader.remaining() != 0:
                    raise _DecodeError("trailing bytes after the root value")
                return value
            frame = frames[-1]
            if isinstance(frame, _ClassFrame):
                index = frame.index
                object.__setattr__(frame.obj, frame.slots[index], value)
                index += 1
                frame.index = index
                if index < frame.total:
                    break
                frames.pop()
                _validate_instance(frame.obj)
                if frame.frozen_flag:
                    object.__setattr__(frame.obj, "_frozen", True)
                refs[frame.ref_id] = frame.obj
                value = frame.obj
                continue
            completed = frame.accept(value, refs)
            if completed is _WAIT:
                break
            frames.pop()
            value = completed


def decode_payload(data: bytes, *, expected_version: int) -> object:
    """Decode one compact payload record and return its root value.

    Raises :class:`AstCodecError` for a wrong magic, unsupported codec
    version, mismatched cache version, malformed structure, out-of-bounds
    length or count, forged tag, or forward/cyclic object reference.
    """
    if type(data) is not bytes:
        raise AstCodecError("AST payload must be bytes")
    if len(data) > MAX_AST_PAYLOAD_BYTES:
        raise AstCodecError("AST payload exceeds the cache codec byte bound")
    if not data.startswith(_HEADER_BYTES):
        raise AstCodecError("foreign or unsupported AST codec header")
    reader = _Reader(data)
    reader.advance(len(_HEADER_BYTES))
    try:
        version = reader.uvarint()
        if version != expected_version:
            raise AstCodecError("AST cache payload version mismatch")
        return _decode_ast_value(reader)
    except _DecodeError as exc:
        raise AstCodecError(str(exc)) from exc


def decode_payload_frozen(data: bytes, *, expected_version: int) -> object:
    """Decode a cache payload and return a tree whose nodes are all frozen.

    A payload written from a frozen snapshot already carries every lock flag, so
    this is the ordinary decode. Older payloads are frozen once here instead of
    later during project assembly.
    """
    value = decode_payload(data, expected_version=expected_version)
    return freeze_ast(value)
