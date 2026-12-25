"""Compact typed binary codec for the parser-owned AST cache.

The codec replaces a pickled object graph with a self-describing byte stream
that can only rebuild the model classes in a static registry. Each value is
tagged by its exact wire type, model dataclasses carry a static class tag and
their fields in declaration order, and repeated instances and equal string
values use an object reference table so shared spans, segments, tails, section
nodes, and strings keep their identity. Canonical storage slots are encoded
instead of the derived public views, and private caches are never written.

Payloads are bounded by byte length and object count. Every length, count,
tag, enum member, reference, container shape, and model field type is checked
while decoding, so a malformed, truncated, or forged payload raises
:class:`AstCodecError` instead of constructing an arbitrary object or a partial
model with a wrong field type.
"""

from __future__ import annotations

import dataclasses
import struct
import threading
import types
import typing
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from time import perf_counter
from typing import Never, TypeGuard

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
from sattline_parser.models.freeze import CanonicalFrozenNode, FrozenMapping, FrozenNode
from sattline_parser.models.header import HeaderInfo
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.tails import LitStringTail, VarTail

__all__ = [
    "AST_CODEC_MAGIC",
    "AST_CODEC_VERSION",
    "MAX_AST_OBJECT_COUNT",
    "MAX_AST_PAYLOAD_BYTES",
    "AstCodecError",
    "DecodeClassCost",
    "DecodeProfile",
    "decode_payload",
    "encode_payload",
    "profile_decode_payloads",
]

#: Prefix of every compact payload. It is distinct from both the old pickle
#: envelope magic and the pickle stream marker.
AST_CODEC_MAGIC = b"SATTLINE-AST-CODEC\n"
AST_CODEC_VERSION = 2

#: A payload larger than this is refused before any decoding work starts.
MAX_AST_PAYLOAD_BYTES = 64 * 1024 * 1024
#: Upper bound on reference-bearing values in one payload.
MAX_AST_OBJECT_COUNT = 1_000_000

# Value tags. 0x00..0x0F are distinct scalar or header tags; a referenceable
# string value uses _TAG_STR and occupies a reference-table slot, while repeated
# equal strings use _TAG_REF. 0x10..0x2F are small non-negative integers;
# 0x30..0xFF are registered model dataclass tags.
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

_FLOAT_STRUCT = struct.Struct("<d")
_HEADER_BYTES = AST_CODEC_MAGIC + bytes((AST_CODEC_VERSION,))


class AstCodecError(ValueError):
    """A compact AST cache payload could not be encoded or decoded safely."""


@dataclasses.dataclass(frozen=True, slots=True)
class DecodeClassCost:
    """Measured decode count and exclusive wall time for one decoded class."""

    name: str
    count: int
    exclusive_seconds: float


@dataclasses.dataclass(frozen=True, slots=True)
class DecodeProfile:
    """Profile of one or more compact AST payloads decoded in a single pass."""

    total_seconds: float = 0.0
    classes: tuple[DecodeClassCost, ...] = ()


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


def _slot_setter(cls: type[object], slot: str) -> Callable[[object, object], None]:
    for base in cls.__mro__:
        descriptor = base.__dict__.get(slot)
        if isinstance(descriptor, types.MemberDescriptorType):
            return descriptor.__set__
    raise AssertionError(f"missing slot descriptor {cls.__name__}.{slot}")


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
_CLASS_COUNT = len(_CLASS_INFOS)
_CLASS_KIND_NORMAL = 0
_CLASS_KIND_SOURCE_SPAN = 1
_CLASS_KIND_IDENTIFIER_SEGMENT = 2
_CLASS_KINDS: tuple[int, ...] = tuple(
    _CLASS_KIND_SOURCE_SPAN
    if info.cls is m.SourceSpan
    else _CLASS_KIND_IDENTIFIER_SEGMENT
    if info.cls is IdentifierSegment
    else _CLASS_KIND_NORMAL
    for info in _CLASS_INFOS
)
_SOURCE_SPAN_TAG = _CLASS_BY_TYPE[m.SourceSpan].tag
_CLASS_DECODE: tuple[tuple[type[object], tuple[Callable[[object, object], None], ...], bool], ...] = tuple(
    (
        info.cls,
        tuple(_slot_setter(info.cls, slot) for slot in info.slots),
        info.has_frozen_flag,
    )
    for info in _CLASS_INFOS
)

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
    strings: dict[str, int] = {}
    pending: set[int] = set()
    stack: list[object] = [root]
    while stack:
        current = stack.pop()
        if isinstance(current, _FinishRef):
            pending.discard(current.identity)
            continue
        value = current
        cls = type(value)
        if cls is str and isinstance(value, str):
            existing_text = strings.get(value)
            if existing_text is not None:
                out.append(_TAG_REF)
                _write_uvarint(out, existing_text)
                continue
            if len(seen) >= MAX_AST_OBJECT_COUNT:
                raise AstCodecError("AST payload exceeds the cache codec object bound")
            strings[value] = len(seen)
            seen[id(value)] = len(seen)
            out.append(_TAG_STR)
            _write_text(out, value)
            continue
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


_SIMPLE_TAGS: tuple[object, object, object] = (None, False, True)


def _read_uvarint_slow(data: bytes, length: int, pos: int, result: int, shift: int) -> tuple[int, int]:
    """Finish a varint after two 7-bit groups have already been consumed."""
    for _ in range(7):
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, pos
        shift += 7
    if pos >= length:
        raise _DecodeError("truncated payload")
    byte = data[pos]
    pos += 1
    if byte & 0x80:
        raise _DecodeError("varint is too long")
    if byte > 1:
        raise _DecodeError("varint overflows 64 bits")
    return result | (byte << 63), pos


def _read_uvarint(data: bytes, length: int, pos: int) -> tuple[int, int]:
    """Decode one bounded unsigned varint, returning the value and new cursor."""
    if pos >= length:
        raise _DecodeError("truncated payload")
    byte = data[pos]
    pos += 1
    if byte < 0x80:
        return byte, pos
    result = byte & 0x7F
    if pos >= length:
        raise _DecodeError("truncated payload")
    byte = data[pos]
    pos += 1
    result |= (byte & 0x7F) << 7
    if byte < 0x80:
        return result, pos
    return _read_uvarint_slow(data, length, pos, result, 14)


def _read_text(data: bytes, length: int, pos: int) -> tuple[str, int]:
    """Decode one bounded UTF-8 string, returning the text and new cursor."""
    if pos >= length:
        raise _DecodeError("truncated payload")
    byte = data[pos]
    pos += 1
    if byte < 0x80:
        size = byte
    else:
        result = byte & 0x7F
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << 7
        if byte < 0x80:
            size = result
        else:
            size, pos = _read_uvarint_slow(data, length, pos, result, 14)
    if size > length - pos:
        raise _DecodeError("string extends past the payload")
    raw = data[pos : pos + size]
    pos += size
    try:
        return raw.decode("utf-8", "surrogatepass"), pos
    except UnicodeDecodeError as exc:
        raise _DecodeError("invalid UTF-8 string") from exc


def _read_blob(data: bytes, length: int, pos: int) -> tuple[bytes, int]:
    """Decode one bounded byte string, returning the bytes and new cursor."""
    size, pos = _read_uvarint(data, length, pos)
    if size > length - pos:
        raise _DecodeError("bytes extend past the payload")
    end = pos + size
    return data[pos:end], end


def _read_float64(data: bytes, length: int, pos: int) -> tuple[float, int]:
    """Decode one little-endian double, returning the value and new cursor."""
    if pos + 8 > length:
        raise _DecodeError("truncated payload")
    return _FLOAT_STRUCT.unpack_from(data, pos)[0], pos + 8


def _truncated() -> Never:
    raise _DecodeError("truncated payload")


def _read_source_span(data: bytes, length: int, pos: int) -> tuple[m.SourceSpan, int]:
    """Decode one SourceSpan's four signed varints."""
    first = data[pos] if pos < length else _truncated()
    pos += 1
    if first < 0x80:
        e0 = first
    else:
        second = data[pos] if pos < length else _truncated()
        pos += 1
        e0 = (first & 0x7F) | ((second & 0x7F) << 7)
        if second >= 0x80:
            e0, pos = _read_uvarint_slow(data, length, pos, e0, 14)
    first = data[pos] if pos < length else _truncated()
    pos += 1
    if first < 0x80:
        e1 = first
    else:
        second = data[pos] if pos < length else _truncated()
        pos += 1
        e1 = (first & 0x7F) | ((second & 0x7F) << 7)
        if second >= 0x80:
            e1, pos = _read_uvarint_slow(data, length, pos, e1, 14)
    first = data[pos] if pos < length else _truncated()
    pos += 1
    if first < 0x80:
        e2 = first
    else:
        second = data[pos] if pos < length else _truncated()
        pos += 1
        e2 = (first & 0x7F) | ((second & 0x7F) << 7)
        if second >= 0x80:
            e2, pos = _read_uvarint_slow(data, length, pos, e2, 14)
    first = data[pos] if pos < length else _truncated()
    pos += 1
    if first < 0x80:
        e3 = first
    else:
        second = data[pos] if pos < length else _truncated()
        pos += 1
        e3 = (first & 0x7F) | ((second & 0x7F) << 7)
        if second >= 0x80:
            e3, pos = _read_uvarint_slow(data, length, pos, e3, 14)
    return (
        m.SourceSpan(
            (e0 >> 1) ^ -(e0 & 1),
            (e1 >> 1) ^ -(e1 & 1),
            (e2 >> 1) ^ -(e2 & 1),
            (e3 >> 1) ^ -(e3 & 1),
        ),
        pos,
    )


def _read_identifier_segment(data: bytes, length: int, pos: int) -> tuple[IdentifierSegment, int]:
    """Decode one IdentifierSegment's spelling and quoted flag."""
    spelling, pos = _read_text(data, length, pos)
    if pos >= length:
        raise _DecodeError("truncated payload")
    quoted_byte = data[pos]
    pos += 1
    if quoted_byte > 1:
        raise _DecodeError("IdentifierSegment quoted flag must be 0 or 1")
    return IdentifierSegment(spelling, quoted_byte == 1), pos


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


def _decode_class_value(
    reader: _Reader,
    pos: int,
    tag: int,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> tuple[object, int]:
    data, length = reader.data, reader.length
    class_index = tag - _TAG_CLASS_BASE
    if class_index >= _CLASS_COUNT:
        raise _DecodeError("forged AST class tag")
    kind = _CLASS_KINDS[class_index]
    if kind == _CLASS_KIND_SOURCE_SPAN:
        span, pos = _read_source_span(data, length, pos)
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
        refs.append(span)
        return span, pos
    if kind == _CLASS_KIND_IDENTIFIER_SEGMENT:
        segment, pos = _read_identifier_segment(data, length, pos)
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
        refs.append(segment)
        return segment, pos
    cls, setters, has_frozen_flag = _CLASS_DECODE[class_index]
    frozen_flag = False
    if has_frozen_flag:
        if pos >= length:
            raise _DecodeError("truncated payload")
        flag_byte = data[pos]
        pos += 1
        if flag_byte > 1:
            raise _DecodeError(f"frozen flag on {cls.__name__} must be 0 or 1")
        frozen_flag = flag_byte == 1
    obj = object.__new__(cls)
    if len(refs) >= max_objects:
        raise _DecodeError("payload exceeds the object bound")
    ref_id = len(refs)
    refs.append(_PENDING)
    for setter in setters:
        if pos >= length:
            raise _DecodeError("truncated payload")
        field_tag = data[pos]
        pos += 1
        if field_tag >= _TAG_SMALL_INT_BASE and field_tag < _TAG_CLASS_BASE:
            value = field_tag - _TAG_SMALL_INT_BASE
        elif field_tag < 3:
            value = _SIMPLE_TAGS[field_tag]
        elif field_tag >= _TAG_CLASS_BASE:
            value, pos = _decode_class_value(reader, pos, field_tag, refs, max_objects, validate)
        else:
            reader.pos = pos - 1
            value = _decode_value(reader, refs, max_objects, validate)
            pos = reader.pos
        setter(obj, value)
    if validate:
        _validate_instance(obj)
    if frozen_flag:
        object.__setattr__(obj, "_frozen", True)
    refs[ref_id] = obj
    return obj, pos


def _decode_sequence_value(
    reader: _Reader,
    pos: int,
    tag: int,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> object:
    data = reader.data
    length = reader.length
    as_tuple = tag == _TAG_TUPLE
    if pos >= length:
        raise _DecodeError("truncated payload")
    first = data[pos]
    pos += 1
    if first < 0x80:
        count = first
    else:
        result = first & 0x7F
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << 7
        if byte < 0x80:
            count = result
        else:
            count, pos = _read_uvarint_slow(data, length, pos, result, 14)
    if count > max_objects or count > length - pos:
        raise _DecodeError("sequence length exceeds its bound")
    if len(refs) >= max_objects:
        raise _DecodeError("payload exceeds the object bound")
    ref_id = len(refs)
    if count == 0:
        value: object = () if as_tuple else []
        refs.append(value)
        reader.pos = pos
        return value
    refs.append(_PENDING)
    items: list[object] = []
    for _ in range(count):
        if pos >= length:
            raise _DecodeError("truncated payload")
        item_tag = data[pos]
        pos += 1
        item: object
        if item_tag >= _TAG_SMALL_INT_BASE and item_tag < _TAG_CLASS_BASE:
            item = item_tag - _TAG_SMALL_INT_BASE
        elif item_tag < 3:
            item = _SIMPLE_TAGS[item_tag]
        elif item_tag >= _TAG_CLASS_BASE:
            item, pos = _decode_class_value(reader, pos, item_tag, refs, max_objects, validate)
        else:
            reader.pos = pos - 1
            item = _decode_value(reader, refs, max_objects, validate)
            pos = reader.pos
        items.append(item)
    tuple_or_list: object = tuple(items) if as_tuple else items
    refs[ref_id] = tuple_or_list
    reader.pos = pos
    return tuple_or_list


def _decode_mapping_value(
    reader: _Reader,
    pos: int,
    tag: int,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> object:
    data = reader.data
    length = reader.length
    as_frozen = tag == _TAG_FROZEN_MAPPING
    pairs, pos = _read_uvarint(data, length, pos)
    if pairs > max_objects or pairs > (length - pos) // 2:
        raise _DecodeError("mapping length exceeds its bound")
    if len(refs) >= max_objects:
        raise _DecodeError("payload exceeds the object bound")
    ref_id = len(refs)
    if pairs == 0:
        empty_map: object = _new_frozen_mapping({}) if as_frozen else {}
        refs.append(empty_map)
        reader.pos = pos
        return empty_map
    refs.append(_PENDING)
    reader.pos = pos
    mapping: dict[str, object] = {}
    for _ in range(pairs):
        key = _decode_value(reader, refs, max_objects, validate)
        if type(key) is not str:
            raise _DecodeError("mapping key must be a string")
        member = _decode_value(reader, refs, max_objects, validate)
        if key in mapping:
            raise _DecodeError("duplicate mapping key")
        mapping[key] = member
    mapping_result: object = _new_frozen_mapping(mapping) if as_frozen else mapping
    refs[ref_id] = mapping_result
    return mapping_result


def _read_enum_header(data: bytes, length: int, pos: int) -> tuple[object, int]:
    enum_index, pos = _read_uvarint(data, length, pos)
    if enum_index >= len(_ENUM_MEMBERS):
        raise _DecodeError("unknown enum class tag")
    members = _ENUM_MEMBERS[enum_index]
    member_index, pos = _read_uvarint(data, length, pos)
    if member_index >= len(members):
        raise _DecodeError("unknown enum member index")
    return members[member_index], pos


def _read_ref_header(data: bytes, length: int, pos: int, refs: list[object]) -> tuple[object, int]:
    if pos >= length:
        raise _DecodeError("truncated payload")
    first = data[pos]
    pos += 1
    if first < 0x80:
        ref_id = first
    else:
        result = first & 0x7F
        if pos >= length:
            raise _DecodeError("truncated payload")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << 7
        if byte < 0x80:
            ref_id = result
        else:
            ref_id, pos = _read_uvarint_slow(data, length, pos, result, 14)
    if ref_id >= len(refs):
        raise _DecodeError("reference points past the object table")
    target = refs[ref_id]
    if target is _PENDING:
        raise _DecodeError("forward or cyclic object reference")
    return target, pos


def _decode_literal_span_other(
    reader: _Reader,
    pos: int,
    tag: int,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> None:
    data = reader.data
    length = reader.length
    if tag == _TAG_INT:
        _read_uvarint(data, length, pos)
    elif tag == _TAG_FLOAT:
        _read_float64(data, length, pos)
    elif tag == _TAG_STR:
        _read_text(data, length, pos)
    elif tag == _TAG_BYTES:
        _read_blob(data, length, pos)
    elif tag in (_TAG_LIST, _TAG_TUPLE):
        count, pos = _read_uvarint(data, length, pos)
        if count > max_objects or count > length - pos:
            raise _DecodeError("sequence length exceeds its bound")
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
    elif tag in (_TAG_DICT, _TAG_FROZEN_MAPPING):
        pairs, pos = _read_uvarint(data, length, pos)
        if pairs > max_objects or pairs > (length - pos) // 2:
            raise _DecodeError("mapping length exceeds its bound")
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
    elif tag == _TAG_ENUM:
        _read_enum_header(data, length, pos)
    elif tag >= _TAG_INT_LITERAL:
        reader.pos = pos
        _decode_literal_value(reader, pos, tag, refs, max_objects, validate)


def _decode_literal_span(
    reader: _Reader,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> object:
    data = reader.data
    length = reader.length
    pos = reader.pos
    if pos >= length:
        raise _DecodeError("truncated payload")
    tag = data[pos]
    pos += 1
    if tag == _TAG_NONE:
        reader.pos = pos
        return None
    if tag == _SOURCE_SPAN_TAG:
        span, pos = _read_source_span(data, length, pos)
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
        refs.append(span)
        reader.pos = pos
        return span
    if tag == _TAG_REF:
        target, pos = _read_ref_header(data, length, pos, refs)
        if target is None or type(target) is m.SourceSpan:
            reader.pos = pos
            return target
        raise _DecodeError("literal span must be a SourceSpan or None")
    if tag >= _TAG_CLASS_BASE:
        class_index = tag - _TAG_CLASS_BASE
        if class_index >= _CLASS_COUNT:
            raise _DecodeError("forged AST class tag")
        kind = _CLASS_KINDS[class_index]
        if kind == _CLASS_KIND_IDENTIFIER_SEGMENT:
            _segment, pos = _read_identifier_segment(data, length, pos)
            if len(refs) >= max_objects:
                raise _DecodeError("payload exceeds the object bound")
            raise _DecodeError("literal span must be a SourceSpan or None")
        cls, _setters, has_frozen_flag = _CLASS_DECODE[class_index]
        if has_frozen_flag:
            if pos >= length:
                raise _DecodeError("truncated payload")
            flag_byte = data[pos]
            pos += 1
            if flag_byte > 1:
                raise _DecodeError(f"frozen flag on {cls.__name__} must be 0 or 1")
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
        raise _DecodeError("literal span must be a SourceSpan or None")
    if tag < 3 or tag >= _TAG_SMALL_INT_BASE:
        raise _DecodeError("literal span must be a SourceSpan or None")
    _decode_literal_span_other(reader, pos, tag, refs, max_objects, validate)
    raise _DecodeError("literal span must be a SourceSpan or None")


def _decode_literal_value(
    reader: _Reader,
    pos: int,
    tag: int,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> object:
    data = reader.data
    length = reader.length
    is_float = tag == _TAG_FLOAT_LITERAL
    raw_value: int | float
    if is_float:
        raw_value, pos = _read_float64(data, length, pos)
    else:
        encoded, pos = _read_uvarint(data, length, pos)
        raw_value = (encoded >> 1) ^ -(encoded & 1)
    if pos >= length:
        raise _DecodeError("truncated payload")
    clamped_byte = data[pos]
    pos += 1
    if clamped_byte > 1:
        raise _DecodeError("literal clamped flag must be 0 or 1")
    if pos >= length:
        raise _DecodeError("truncated payload")
    written_marker = data[pos]
    pos += 1
    written: str | None
    if written_marker == 0:
        written = None
    elif written_marker == 1:
        written, pos = _read_text(data, length, pos)
    else:
        raise _DecodeError("literal written marker must be 0 or 1")
    clamped = clamped_byte == 1
    literal: object
    if is_float:
        literal = float.__new__(m.FloatLiteral, raw_value)
    elif tag == _TAG_LAYER_INFO:
        literal = int.__new__(m.LayerInfo, int(raw_value))
    else:
        literal = int.__new__(m.IntLiteral, int(raw_value))
    if len(refs) >= max_objects:
        raise _DecodeError("payload exceeds the object bound")
    ref_id = len(refs)
    refs.append(literal)
    reader.pos = pos
    span = _decode_literal_span(reader, refs, max_objects, validate)
    object.__setattr__(literal, "span", span)
    object.__setattr__(literal, "clamped", clamped)
    object.__setattr__(literal, "written", written)
    refs[ref_id] = literal
    return literal


def _decode_value(
    reader: _Reader,
    refs: list[object],
    max_objects: int,
    validate: bool,
) -> object:
    data = reader.data
    length = reader.length
    pos = reader.pos
    if pos >= length:
        raise _DecodeError("truncated payload")
    tag = data[pos]
    pos += 1
    if tag >= _TAG_CLASS_BASE:
        value, pos = _decode_class_value(reader, pos, tag, refs, max_objects, validate)
        reader.pos = pos
        return value
    value: object
    if tag >= _TAG_SMALL_INT_BASE:
        value = tag - _TAG_SMALL_INT_BASE
    elif tag < 3:
        value = _SIMPLE_TAGS[tag]
    elif tag == _TAG_INT:
        encoded, pos = _read_uvarint(data, length, pos)
        value = (encoded >> 1) ^ -(encoded & 1)
    elif tag == _TAG_STR:
        value, pos = _read_text(data, length, pos)
        if len(refs) >= max_objects:
            raise _DecodeError("payload exceeds the object bound")
        refs.append(value)
    elif tag in (_TAG_LIST, _TAG_TUPLE):
        return _decode_sequence_value(reader, pos, tag, refs, max_objects, validate)
    elif tag == _TAG_REF:
        value, pos = _read_ref_header(data, length, pos, refs)
    elif tag >= _TAG_INT_LITERAL:
        return _decode_literal_value(reader, pos, tag, refs, max_objects, validate)
    elif tag == _TAG_FLOAT:
        value, pos = _read_float64(data, length, pos)
    elif tag == _TAG_BYTES:
        value, pos = _read_blob(data, length, pos)
    elif tag in (_TAG_DICT, _TAG_FROZEN_MAPPING):
        return _decode_mapping_value(reader, pos, tag, refs, max_objects, validate)
    else:
        value, pos = _read_enum_header(data, length, pos)
    reader.pos = pos
    return value


def _decode_ast_value(reader: _Reader, *, validate: bool = True) -> object:
    value = _decode_value(reader, [], MAX_AST_OBJECT_COUNT, validate)
    if reader.pos != reader.length:
        raise _DecodeError("trailing bytes after the root value")
    return value


def decode_payload(data: bytes, *, expected_version: int, validate: bool = True) -> object:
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
    try:
        version, reader.pos = _read_uvarint(data, reader.length, len(_HEADER_BYTES))
        if version != expected_version:
            raise AstCodecError("AST cache payload version mismatch")
        return _decode_ast_value(reader, validate=validate)
    except _DecodeError as exc:
        raise AstCodecError(str(exc)) from exc
    except RecursionError as exc:
        raise AstCodecError("AST payload is nested too deeply") from exc


class _DecodeProfileCollector:
    """Exclusive-time accumulator for one profiled decode pass."""

    __slots__ = ("_children", "_starts", "counts", "exclusive_seconds")

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.exclusive_seconds: dict[str, float] = {}
        self._starts: list[float] = []
        self._children: list[float] = []

    def start(self) -> None:
        self._starts.append(perf_counter())
        self._children.append(0.0)

    def stop(self, label: str) -> None:
        elapsed = perf_counter() - self._starts.pop()
        child = self._children.pop()
        own = max(elapsed - child, 0.0)
        self.counts[label] = self.counts.get(label, 0) + 1
        self.exclusive_seconds[label] = self.exclusive_seconds.get(label, 0.0) + own
        if self._children:
            self._children[-1] += elapsed


_PROFILE_LOCK = threading.Lock()
_PROFILE_PRIMITIVE_LABELS: dict[int, str] = {
    _TAG_INT: "int",
    _TAG_FLOAT: "float",
    _TAG_STR: "str",
    _TAG_BYTES: "bytes",
}


class _DecodeProfiler:
    """Temporarily wrap codec dispatch with per-class exclusive timing."""

    __slots__ = (
        "_collector",
        "_original_class",
        "_original_identifier",
        "_original_literal",
        "_original_mapping",
        "_original_sequence",
        "_original_span",
        "_original_value",
        "_owner_thread",
    )

    def __init__(self, collector: _DecodeProfileCollector) -> None:
        self._collector = collector
        self._owner_thread = threading.get_ident()
        self._original_class = _decode_class_value
        self._original_sequence = _decode_sequence_value
        self._original_mapping = _decode_mapping_value
        self._original_literal = _decode_literal_value
        self._original_identifier = _read_identifier_segment
        self._original_span = _read_source_span
        self._original_value = _decode_value

    def install(self) -> None:
        global _decode_class_value, _decode_mapping_value, _decode_sequence_value
        global _decode_value, _decode_literal_value, _read_identifier_segment, _read_source_span
        _decode_class_value = self.class_value
        _decode_sequence_value = self.sequence_value
        _decode_mapping_value = self.mapping_value
        _decode_literal_value = self.literal_value
        _read_identifier_segment = self.identifier
        _read_source_span = self.span
        _decode_value = self.value

    def restore(self) -> None:
        global _decode_class_value, _decode_mapping_value, _decode_sequence_value
        global _decode_value, _decode_literal_value, _read_identifier_segment, _read_source_span
        _decode_class_value = self._original_class
        _decode_sequence_value = self._original_sequence
        _decode_mapping_value = self._original_mapping
        _decode_literal_value = self._original_literal
        _read_identifier_segment = self._original_identifier
        _read_source_span = self._original_span
        _decode_value = self._original_value

    def _owns_profile(self) -> bool:
        return threading.get_ident() == self._owner_thread

    def class_value(
        self,
        reader: _Reader,
        pos: int,
        tag: int,
        refs: list[object],
        max_objects: int,
        validate: bool,
    ) -> tuple[object, int]:
        class_index = tag - _TAG_CLASS_BASE
        if (
            not self._owns_profile()
            or not 0 <= class_index < _CLASS_COUNT
            or _CLASS_KINDS[class_index] != _CLASS_KIND_NORMAL
        ):
            return self._original_class(reader, pos, tag, refs, max_objects, validate)
        label = _CLASS_INFOS[class_index].cls.__name__
        self._collector.start()
        try:
            return self._original_class(reader, pos, tag, refs, max_objects, validate)
        finally:
            self._collector.stop(label)

    def sequence_value(
        self,
        reader: _Reader,
        pos: int,
        tag: int,
        refs: list[object],
        max_objects: int,
        validate: bool,
    ) -> object:
        if not self._owns_profile():
            return self._original_sequence(reader, pos, tag, refs, max_objects, validate)
        label = "tuple" if tag == _TAG_TUPLE else "list"
        self._collector.start()
        try:
            return self._original_sequence(reader, pos, tag, refs, max_objects, validate)
        finally:
            self._collector.stop(label)

    def mapping_value(
        self,
        reader: _Reader,
        pos: int,
        tag: int,
        refs: list[object],
        max_objects: int,
        validate: bool,
    ) -> object:
        if not self._owns_profile():
            return self._original_mapping(reader, pos, tag, refs, max_objects, validate)
        label = "FrozenMapping" if tag == _TAG_FROZEN_MAPPING else "dict"
        self._collector.start()
        try:
            return self._original_mapping(reader, pos, tag, refs, max_objects, validate)
        finally:
            self._collector.stop(label)

    def literal_value(
        self,
        reader: _Reader,
        pos: int,
        tag: int,
        refs: list[object],
        max_objects: int,
        validate: bool,
    ) -> object:
        if not self._owns_profile():
            return self._original_literal(reader, pos, tag, refs, max_objects, validate)
        if tag == _TAG_FLOAT_LITERAL:
            label = "FloatLiteral"
        elif tag == _TAG_LAYER_INFO:
            label = "LayerInfo"
        else:
            label = "IntLiteral"
        self._collector.start()
        try:
            return self._original_literal(reader, pos, tag, refs, max_objects, validate)
        finally:
            self._collector.stop(label)

    def identifier(self, data: bytes, length: int, pos: int) -> tuple[IdentifierSegment, int]:
        if not self._owns_profile():
            return self._original_identifier(data, length, pos)
        self._collector.start()
        try:
            return self._original_identifier(data, length, pos)
        finally:
            self._collector.stop("IdentifierSegment")

    def span(self, data: bytes, length: int, pos: int) -> tuple[m.SourceSpan, int]:
        if not self._owns_profile():
            return self._original_span(data, length, pos)
        self._collector.start()
        try:
            return self._original_span(data, length, pos)
        finally:
            self._collector.stop("SourceSpan")

    def value(
        self,
        reader: _Reader,
        refs: list[object],
        max_objects: int,
        validate: bool,
    ) -> object:
        if not self._owns_profile() or reader.pos >= reader.length:
            return self._original_value(reader, refs, max_objects, validate)
        tag = reader.data[reader.pos]
        label = _PROFILE_PRIMITIVE_LABELS.get(tag)
        if label is not None:
            self._collector.start()
            try:
                return self._original_value(reader, refs, max_objects, validate)
            finally:
                self._collector.stop(label)
        if tag == _TAG_ENUM:
            enum_label = "enum"
            self._collector.start()
            try:
                value = self._original_value(reader, refs, max_objects, validate)
                enum_label = type(value).__name__
                return value
            finally:
                self._collector.stop(enum_label)
        return self._original_value(reader, refs, max_objects, validate)


def profile_decode_payloads(
    payloads: Sequence[bytes],
    *,
    expected_version: int,
    validate: bool = True,
    repeats: int = 1,
) -> DecodeProfile:
    """Decode *payloads* and report exclusive cost by decoded class.

    The timed categories are every reference-table object and leaf class the
    codec constructs: model dataclasses, ``SourceSpan``, ``IdentifierSegment``,
    literal classes, strings, bytes, containers, mappings, and enum members.
    Inline scalar tags without their own decoded object are attributed to their
    containing class. The default decoder path is unchanged; instrumentation
    wraps the codec's internal dispatch only for the duration of this call.
    """
    if repeats <= 0:
        raise ValueError("repeats must be a positive integer")
    if not payloads:
        return DecodeProfile()
    collector = _DecodeProfileCollector()
    with _PROFILE_LOCK:
        profiler = _DecodeProfiler(collector)
        profiler.install()
        started = perf_counter()
        try:
            for _ in range(repeats):
                for payload in payloads:
                    decode_payload(payload, expected_version=expected_version, validate=validate)
        finally:
            total_seconds = (perf_counter() - started) / repeats
            profiler.restore()
    classes = tuple(
        DecodeClassCost(
            name=name,
            count=collector.counts[name] // repeats,
            exclusive_seconds=collector.exclusive_seconds[name] / repeats,
        )
        for name in sorted(collector.counts)
    )
    return DecodeProfile(total_seconds=total_seconds, classes=classes)
