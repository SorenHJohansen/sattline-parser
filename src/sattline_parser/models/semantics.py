"""Semantic fingerprints, presentation field roles, and node kinds.

The semantic fingerprint encodes model values into deterministic, tagged
canonical bytes. Presentation metadata, such as source spans, comments,
descriptions, header lines, provenance, layout coordinates, fixed picture
labels, and literal spelling metadata, is omitted. Everything that states
program structure or values is encoded with an explicit type tag, so booleans
cannot collide with integers, integers cannot collide with reals, enums keep
their type and value, sequences keep their order, sets and mappings sort
canonically, and dataclasses keep their class and field identity.

Every model dataclass field has an explicit role in the classification
registry. A new field on a model dataclass fails until it is classified. The
field-role query exposes that classification, and the closed expression and
statement kind enums name every expression and statement alternative without
relying on ``isinstance`` chains in consumers.

The encoding is versioned and is never persisted into a cache. It is a
value-to-bytes function for comparison and normalization checks.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from enum import Enum, StrEnum
from typing import TypeGuard

from . import ast_model as m
from ._reflection import dataclass_field_items, is_dataclass_instance
from .clauses import (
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
from .expressions import (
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
from .header import HeaderInfo
from .identifiers import IdentifierSegment
from .interactor_properties import InteractorPropertySpec, TypedInteractorProperty
from .tails import LitStringTail, VarTail
from .walk import MODULE_AGGREGATE_FIELDS, LiteralLeaf, WalkEvent, has_module_sections

__all__ = [
    "SEMANTIC_FINGERPRINT_VERSION",
    "ExpressionKind",
    "FieldRole",
    "StatementKind",
    "expression_kind",
    "field_role",
    "semantic_fingerprint",
    "statement_kind",
]

#: Version of the tagged canonical fingerprint encoding. Bump when the byte
#: format changes; the version is part of every fingerprint header.
SEMANTIC_FINGERPRINT_VERSION = 2

_SEMANTIC = "semantic"
_PRESENTATION = "presentation"


class FieldRole(StrEnum):
    """Whether one model dataclass field carries program meaning.

    ``SEMANTIC`` fields participate in the semantic fingerprint.
    ``PRESENTATION`` fields are layout, spans, comments, descriptions, header
    text, provenance, fixed labels, or literal spelling metadata, and are
    omitted from the fingerprint.
    """

    SEMANTIC = _SEMANTIC
    PRESENTATION = _PRESENTATION


_S = FieldRole.SEMANTIC
_P = FieldRole.PRESENTATION

#: Every model dataclass and every one of its fields. The coverage check in
#: :func:`_class_roles` fails when a class has a field outside this table or a
#: table entry names a field the class no longer declares.
_FIELD_ROLES: dict[type[object], dict[str, FieldRole]] = {
    m.BasePicture: {
        "header": _S,
        "name": _P,
        "program_name": _P,
        "header_info": _P,
        "position": _P,
        "datatype_defs": _S,
        "moduletype_defs": _S,
        "moduleparameters": _S,
        "localvariables": _S,
        "submodules": _S,
        "moduledef": _S,
        "modulecode": _S,
        "origin_file": _P,
        "origin_lib": _P,
        "trailing_comments": _P,
        "datecode": _S,
        "is_frame_module": _S,
        "sections": _S,
        "full_range": _P,
    },
    m.DataType: {
        "name": _S,
        "description": _P,
        "datecode": _S,
        "var_list": _S,
        "origin_file": _P,
        "origin_lib": _P,
        "declaration_span": _P,
        "trailing_comments": _P,
    },
    m.Equation: {
        "kind": _S,
        "name": _S,
        "description": _P,
        "position": _P,
        "size": _P,
        "code": _S,
        "layer_info": _S,
        "declaration_span": _P,
    },
    m.FrameModule: {
        "header": _S,
        "datecode": _S,
        "moduleparameters": _S,
        "localvariables": _S,
        "submodules": _S,
        "moduledef": _S,
        "modulecode": _S,
        "parametermappings": _S,
        "trailing_comments": _P,
        "sections": _S,
        "full_range": _P,
    },
    m.GraphObject: {"type": _S, "properties": _S, "span": _P},
    m.GraphicsBinding: {
        "kind": _S,
        "raw_text": _P,
        "value": _S,
        "span": _P,
        "stored_value": _S,
        "declared_length": _S,
        "separator": _P,
        "payload": _S,
        "payload_bytes": _P,
        "effective_text": _P,
        "expected_datatype": _S,
        "parsed_value": _S,
        "conversion": _S,
        "normalized_payload": _P,
        "position_map": _P,
    },
    m.GraphicsPayloadPosition: {"offset": _P, "line": _P, "column": _P},
    m.GraphicsPayloadPositionMap: {"normalized_text": _P, "positions": _P, "end": _P},
    m.InteractObject: {"type": _S, "properties": _S, "span": _P},
    m.ModuleCode: {"items": _S, "sequences": _S, "equationblocks": _S},
    m.ModuleDef: {
        "clipping": _S,
        "zoom_limits": _S,
        "layer_limit": _S,
        "grid": _S,
        "zoomable": _S,
        "graph_objects": _S,
        "interact_objects": _S,
        "span": _P,
    },
    m.ModuleHeader: {
        "name": _S,
        "invoke_coord": _P,
        "declaration_span": _P,
        "arguments": _S,
        "invoke_coord_tails": _S,
        "groupconn": _S,
        "groupconn_global": _S,
        "description_comments": _P,
        "coordinate_tails": _S,
        "coordinate_clippings": _S,
    },
    m.ModuleSection: {
        "kind": _S,
        "definitions_kind": _S,
        "declarations": _S,
        "variables": _S,
        "submodules": _S,
        "moduledef": _S,
        "modulecode": _S,
        "span": _P,
    },
    m.ModuleTypeDef: {
        "name": _S,
        "datecode": _S,
        "is_private": _S,
        "moduleparameters": _S,
        "localvariables": _S,
        "submodules": _S,
        "moduledef": _S,
        "modulecode": _S,
        "groupconn": _S,
        "groupconn_global": _S,
        "origin_file": _P,
        "origin_lib": _P,
        "declaration_span": _P,
        "description_comments": _P,
        "trailing_comments": _P,
        "sections": _S,
    },
    m.ModuleTypeInstance: {
        "header": _S,
        "moduletype_name": _S,
        "parametermappings": _S,
        "full_range": _P,
    },
    m.ParameterMapping: {
        "target": _S,
        "source_type": _S,
        "is_duration": _S,
        "is_source_global": _S,
        "source": _S,
        "source_literal": _S,
        "span": _P,
    },
    m.SFCAlternative: {"branches": _S, "span": _P},
    m.SFCCodeBlocks: {"enter": _S, "active": _S, "exit": _S},
    m.SFCFork: {"targets": _S, "has_break": _S},
    m.SFCParallel: {"branches": _S, "span": _P},
    m.SFCStep: {"kind": _S, "name": _S, "code": _S, "fork": _S, "span": _P},
    m.SFCSubsequence: {"name": _S, "body": _S, "kind": _S, "span": _P},
    m.SFCTransition: {"name": _S, "condition": _S, "fork": _S, "span": _P},
    m.SFCTransitionSub: {"name": _S, "body": _S, "span": _P},
    m.Sequence: {
        "name": _S,
        "type": _S,
        "description": _P,
        "position": _P,
        "size": _P,
        "seq_options": _S,
        "seqcontrol": _S,
        "seqtimer": _S,
        "code": _S,
        "layer_info": _S,
        "declaration_span": _P,
    },
    m.SingleModule: {
        "header": _S,
        "datecode": _S,
        "moduleparameters": _S,
        "localvariables": _S,
        "submodules": _S,
        "moduledef": _S,
        "modulecode": _S,
        "parametermappings": _S,
        "trailing_comments": _P,
        "sections": _S,
        "full_range": _P,
    },
    m.SourceSpan: {"start": _P, "end": _P, "line": _P, "column": _P},
    m.Variable: {
        "name": _S,
        "datatype": _S,
        "global_var": _S,
        "const": _S,
        "state": _S,
        "opsave": _S,
        "secure": _S,
        "init_value": _S,
        "has_explicit_default": _S,
        "description": _P,
        "declaration_span": _P,
        "init_is_duration": _S,
        "attribute_order": _S,
    },
    Alignment: {"value": _S, "span": _P},
    AssignClause: {"name": _S, "value": _S, "tail": _S, "span": _P},
    ClippingClause: {
        "bounds": _P,
        "tails": _S,
        "span": _P,
        "corner_tails": _S,
        "corner_clippings": _S,
    },
    ColourSpec: {"kind": _S, "width": _S, "assignments": _S, "style": _S, "span": _P},
    EnableClause: {"enabled": _S, "tail": _S, "span": _P},
    FlagClause: {"name": _S, "tail": _S, "span": _P},
    ModuleArguments: {
        "layer": _S,
        "enable": _S,
        "module_in_view": _S,
        "zoom_limits": _S,
        "zoomable": _S,
        "markers": _S,
        "assigns": _S,
        "span": _P,
    },
    ModuleInViewClause: {"in_view": _S, "tail": _S, "span": _P},
    ModuleMarker: {"kind": _S, "span": _P},
    NestedClipping: {"values": _S},
    NestedClippingValue: {"value": _S, "tail": _S},
    PickButton: {"value": _S, "reference": _S, "span": _P},
    PolygonPoint: {
        "x": _S,
        "y": _S,
        "x_tails": _S,
        "y_tails": _S,
        "x_clippings": _S,
        "y_clippings": _S,
        "span": _P,
    },
    ProcedureCall: {"name": _S, "args": _S, "span": _P},
    ScaleSelector: {"mode": _S, "span": _P},
    TailedClause: {"key": _S, "value": _S, "tail": _S, "span": _P},
    ZoomLimits: {"minimum": _S, "maximum": _S, "span": _P},
    Assignment: {"target": _S, "value": _S, "span": _P},
    BinOp: {"left": _S, "op": _S, "right": _S, "span": _P},
    BoolOp: {"op": _S, "operands": _S, "span": _P},
    CodeComment: {"text": _P, "span": _P},
    Compare: {"left": _S, "op": _S, "right": _S, "span": _P},
    FuncCall: {"name": _S, "args": _S, "span": _P},
    FuncCallStmt: {"call": _S, "span": _P},
    IfStmt: {"branches": _S, "else_block": _S, "span": _P},
    NotOp: {"operand": _S, "span": _P},
    TernaryOp: {"branches": _S, "else_expr": _S, "span": _P},
    UnaryOp: {"op": _S, "operand": _S, "span": _P},
    VarRef: {"name": _S, "state": _S, "span": _P, "segments": _S},
    HeaderInfo: {
        "syntax_version_line": _P,
        "original_file_date_line": _P,
        "program_date_line": _P,
        "description": _P,
    },
    IdentifierSegment: {"spelling": _S, "quoted": _S},
    InteractorPropertySpec: {"name": _S, "kind": _S, "datatype": _S, "summary": _P},
    TypedInteractorProperty: {"clause": _S, "spec": _S},
    LitStringTail: {"keyword": _P, "text": _S, "span": _P},
    VarTail: {"direction": _S, "value": _S, "span": _P},
    LiteralLeaf: {"relation": _P, "field": _P, "indices": _P, "value": _S},
    WalkEvent: {
        "node": _S,
        "relation": _P,
        "parents": _S,
        "field": _P,
        "indices": _P,
        "phase": _P,
    },
}


class ExpressionKind(StrEnum):
    """Closed kind of every expression value in :data:`SLExpression`."""

    BOOLEAN = "boolean"
    INTEGER = "integer"
    REAL = "real"
    STRING = "string"
    VAR_REF = "var_ref"
    BOOL_OP = "bool_op"
    NOT_OP = "not_op"
    COMPARE = "compare"
    BIN_OP = "bin_op"
    UNARY_OP = "unary_op"
    FUNC_CALL = "func_call"
    TERNARY_OP = "ternary_op"


class StatementKind(StrEnum):
    """Closed kind of every statement in :data:`SLStmt`."""

    ASSIGNMENT = "assignment"
    FUNC_CALL_STMT = "func_call_stmt"
    IF_STMT = "if_stmt"


def _class_identity(cls: type[object]) -> bytes:
    """The stable identity of one class inside the encoding."""
    return f"{cls.__module__}.{cls.__qualname__}".encode()


def _declared_field_names(cls: type[object]) -> tuple[str, ...]:
    """Return the declared dataclass field names of *cls* in order."""
    if not dataclasses.is_dataclass(cls):
        raise TypeError(f"expected a dataclass type or instance, got {cls.__name__}")
    return tuple(field.name for field in dataclasses.fields(cls))


def _class_roles(cls: type[object]) -> dict[str, FieldRole]:
    """Return the complete field-role map for one dataclass class.

    A model dataclass must be registered and must have every declared field
    classified. Any mismatch raises :class:`ValueError`, so a new model field
    cannot silently fall out of the registry. A dataclass outside the model
    package is encoded generically with every field semantic.
    """
    names = _declared_field_names(cls)
    registered = _FIELD_ROLES.get(cls)
    if registered is None:
        if cls.__module__ == "sattline_parser.models" or cls.__module__.startswith("sattline_parser.models."):
            raise ValueError(f"model dataclass {cls.__name__} is not in the field-role registry")
        return dict.fromkeys(names, _S)
    declared = set(names)
    known = set(registered)
    missing = sorted(declared - known)
    stale = sorted(known - declared)
    if missing or stale:
        parts: list[str] = []
        if missing:
            parts.append(f"unclassified fields: {', '.join(missing)}")
        if stale:
            parts.append(f"stale registry entries: {', '.join(stale)}")
        raise ValueError(f"field-role registry mismatch for {cls.__name__}: {'; '.join(parts)}")
    return registered


def field_role(owner: object, name: str) -> FieldRole:
    """Return the role of one model dataclass field.

    *owner* may be a dataclass class or a dataclass instance. The field must be
    a declared field of a registered model dataclass. An unclassified or stale
    field raises :class:`ValueError`, a non-dataclass owner raises
    :class:`TypeError`, and an undeclared field raises :class:`AttributeError`.
    """
    if isinstance(owner, type):
        cls = owner
    elif is_dataclass_instance(owner):
        cls = type(owner)
    else:
        raise TypeError(f"expected a dataclass type or instance, got {type(owner).__name__}")
    names = _declared_field_names(cls)
    if name not in names:
        raise AttributeError(f"{cls!r} has no dataclass field {name!r}")
    if cls not in _FIELD_ROLES:
        raise ValueError(f"model dataclass {cls!r} is not in the field-role registry")
    roles = _class_roles(cls)
    return roles[name]


def expression_kind(value: object) -> ExpressionKind:
    """Return the closed kind of an expression value.

    Booleans, integers, reals, and strings are recognised before the node
    classes, with bool checked before int so ``True`` is a boolean and not an
    integer. A non-expression value raises :class:`TypeError`.
    """
    if isinstance(value, bool):
        return ExpressionKind.BOOLEAN
    if isinstance(value, Enum):
        raise TypeError(f"enum {type(value).__name__} is not an expression")
    if isinstance(value, (m.IntLiteral, int)):
        return ExpressionKind.INTEGER
    if isinstance(value, (m.FloatLiteral, float)):
        return ExpressionKind.REAL
    if isinstance(value, str):
        return ExpressionKind.STRING
    if isinstance(value, VarRef):
        return ExpressionKind.VAR_REF
    if isinstance(value, BoolOp):
        return ExpressionKind.BOOL_OP
    if isinstance(value, NotOp):
        return ExpressionKind.NOT_OP
    if isinstance(value, Compare):
        return ExpressionKind.COMPARE
    if isinstance(value, BinOp):
        return ExpressionKind.BIN_OP
    if isinstance(value, UnaryOp):
        return ExpressionKind.UNARY_OP
    if isinstance(value, FuncCall):
        return ExpressionKind.FUNC_CALL
    if isinstance(value, TernaryOp):
        return ExpressionKind.TERNARY_OP
    raise TypeError(f"value of type {type(value).__name__} is not an expression")


def statement_kind(value: object) -> StatementKind:
    """Return the closed kind of a statement node.

    A :class:`CodeComment` is a code item, not a statement, so it raises
    :class:`TypeError` like any other non-statement value.
    """
    if isinstance(value, Assignment):
        return StatementKind.ASSIGNMENT
    if isinstance(value, FuncCallStmt):
        return StatementKind.FUNC_CALL_STMT
    if isinstance(value, IfStmt):
        return StatementKind.IF_STMT
    raise TypeError(f"value of type {type(value).__name__} is not a statement")


_TAG_NONE = b"N"
_TAG_FALSE = b"F"
_TAG_TRUE = b"T"
_TAG_INTEGER = b"I"
_TAG_REAL = b"R"
_TAG_STRING = b"S"
_TAG_ENUM = b"E"
_TAG_SEQUENCE = b"L"
_TAG_SET = b"U"
_TAG_MAPPING = b"M"
_TAG_DATACLASS = b"D"

_MAGIC = b"SATTSEM\x00"
_HEADER = _MAGIC + SEMANTIC_FINGERPRINT_VERSION.to_bytes(4, "big")


def _unsigned(value: int) -> bytes:
    """Encode one non-negative integer as a fixed eight-byte big-endian value."""
    return value.to_bytes(8, "big")


def _framed(tag: bytes, payload: bytes) -> bytes:
    """Encode a tag, payload length, and payload."""
    return tag + _unsigned(len(payload)) + payload


class _Raw:
    """One already-encoded fragment on the iterative encoder stack."""

    __slots__ = ("data",)

    def __init__(self, data: bytes) -> None:
        self.data = data


def _is_list_or_tuple(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _is_object_set(value: object) -> TypeGuard[set[object] | frozenset[object]]:
    return isinstance(value, (set, frozenset))


def _is_object_mapping(value: object) -> TypeGuard[Mapping[object, object]]:
    return isinstance(value, Mapping)


def _encode_value(value: object, out: bytearray) -> None:
    """Encode one semantic value into *out* using an explicit stack."""
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, _Raw):
            out.extend(current.data)
            continue
        _push_value(current, out, stack)


def _encode_body(value: object) -> bytes:
    """Encode one nested value without the fingerprint version header."""
    out = bytearray()
    _encode_value(value, out)
    return bytes(out)


def _push_enum(value: Enum, out: bytearray) -> None:
    """Append one enum member, retaining its enum class type and value."""
    type_name = _class_identity(type(value))
    payload = bytearray(_unsigned(len(type_name)))
    payload.extend(type_name)
    payload.extend(_encode_body(value.value))
    out.extend(_framed(_TAG_ENUM, bytes(payload)))


def _push_sequence(value: list[object] | tuple[object, ...], out: bytearray, stack: list[object]) -> None:
    """Append one ordered sequence, omitting presentation-only comments."""
    items = [item for item in value if not isinstance(item, CodeComment)]
    out.extend(_TAG_SEQUENCE)
    out.extend(_unsigned(len(items)))
    for item in reversed(items):
        stack.append(item)


def _push_set(value: set[object] | frozenset[object], out: bytearray) -> None:
    """Append one set with canonically sorted encoded items."""
    encoded_items = sorted(_encode_body(item) for item in value)
    out.extend(_TAG_SET)
    out.extend(_unsigned(len(encoded_items)))
    for encoded in encoded_items:
        out.extend(_unsigned(len(encoded)))
        out.extend(encoded)


def _push_mapping(value: Mapping[object, object], out: bytearray) -> None:
    """Append one mapping with canonically sorted encoded pairs."""
    pairs = sorted(
        ((_encode_body(key), _encode_body(item)) for key, item in value.items()),
        key=lambda pair: (pair[0], pair[1]),
    )
    out.extend(_TAG_MAPPING)
    out.extend(_unsigned(len(pairs)))
    for key_bytes, value_bytes in pairs:
        out.extend(_unsigned(len(key_bytes)))
        out.extend(key_bytes)
        out.extend(_unsigned(len(value_bytes)))
        out.extend(value_bytes)


def _push_dataclass(value: object, out: bytearray, stack: list[object]) -> None:
    """Append one dataclass with its class and semantic field identity."""
    cls = type(value)
    roles = _class_roles(cls)
    included: list[tuple[str, object]] = []
    use_sections = has_module_sections(value)
    for field_name, field_value in dataclass_field_items(value):
        if use_sections and field_name in MODULE_AGGREGATE_FIELDS:
            continue
        if roles[field_name] is FieldRole.SEMANTIC:
            included.append((field_name, field_value))
    class_name = _class_identity(cls)
    out.extend(_TAG_DATACLASS)
    out.extend(_unsigned(len(class_name)))
    out.extend(class_name)
    out.extend(_unsigned(len(included)))
    for field_name, field_value in reversed(included):
        encoded_name = field_name.encode()
        stack.append(field_value)
        stack.append(_Raw(_unsigned(len(encoded_name)) + encoded_name))


def _push_value(value: object, out: bytearray, stack: list[object]) -> None:
    """Append the encoding header for *value* and queue its children."""
    if value is None:
        out.extend(_TAG_NONE)
        return
    if isinstance(value, bool):
        out.extend(_TAG_TRUE if value else _TAG_FALSE)
        return
    if isinstance(value, Enum):
        _push_enum(value, out)
        return
    if isinstance(value, (m.IntLiteral, int)):
        out.extend(_framed(_TAG_INTEGER, str(int(value)).encode("ascii")))
        return
    if isinstance(value, (m.FloatLiteral, float)):
        out.extend(_framed(_TAG_REAL, float(value).hex().encode("ascii")))
        return
    if isinstance(value, str):
        out.extend(_framed(_TAG_STRING, value.encode()))
        return
    if _is_list_or_tuple(value):
        _push_sequence(value, out, stack)
        return
    if _is_object_set(value):
        _push_set(value, out)
        return
    if _is_object_mapping(value):
        _push_mapping(value, out)
        return
    if is_dataclass_instance(value):
        _push_dataclass(value, out, stack)
        return
    raise TypeError(f"cannot encode semantic value of type {type(value).__name__}")


def semantic_fingerprint(value: object) -> bytes:
    """Return the versioned canonical semantic bytes for *value*.

    Presentation fields are omitted, booleans and integers are tagged
    separately, integers and reals retain their numeric type, enum members
    retain their type and value, sequences retain order, sets and mappings sort
    canonically, and dataclasses retain class and field identity. An unknown
    value type raises :class:`TypeError`.
    """
    out = bytearray(_HEADER)
    _encode_value(value, out)
    return bytes(out)
