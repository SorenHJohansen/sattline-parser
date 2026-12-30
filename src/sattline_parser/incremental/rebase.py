"""Immutable AST cloning with source-span rebasing.

Every span-bearing model value is rebuilt through its normal constructor in a
single memoized, post-order pass. The input tree is never mutated: cached or
frozen nodes stay untouched, shared objects stay shared in the result, and the
returned tree is unfrozen so the normal parse pipeline can continue with it.
"""

from __future__ import annotations

import types
from collections.abc import Callable, Collection, Mapping
from functools import cache
from typing import TypeAliasType, Union, cast, get_args, get_origin, get_type_hints, is_typeddict

from sattline_parser.models import ast_model as m
from sattline_parser.models import clauses, expressions, header, identifiers, properties, tails
from sattline_parser.models._reflection import (
    dataclass_field_items,
    dataclass_field_value,
    is_dataclass_instance,
    is_immutable_leaf,
)
from sattline_parser.models.clauses import ModuleArguments, NestedClipping
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.tails import Tail
from sattline_parser.models.walk import MODULE_AGGREGATE_FIELDS
from sattline_parser.source_document import SourceDocument

__all__ = ["map_ast_spans", "rebase_ast", "rebase_ast_with_map"]


type _SpanMapper = Callable[[m.SourceSpan], m.SourceSpan]

#: Public fields rebuilt through the normal module-container constructor.
#: Aggregate payload fields are included so aggregate-only containers with
#: empty sections keep their declarations and code through a rebase.
_CONTAINER_FIELDS: dict[type[object], tuple[str, ...]] = {
    m.BasePicture: (
        "header",
        "name",
        "program_name",
        "header_info",
        "position",
        "datatype_defs",
        "moduletype_defs",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "origin_file",
        "origin_lib",
        "trailing_comments",
        "datecode",
        "is_frame_module",
        "sections",
        "full_range",
    ),
    m.SingleModule: (
        "header",
        "datecode",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "parametermappings",
        "trailing_comments",
        "sections",
        "full_range",
    ),
    m.FrameModule: (
        "header",
        "datecode",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "parametermappings",
        "trailing_comments",
        "sections",
        "full_range",
    ),
    m.ModuleTypeDef: (
        "name",
        "datecode",
        "is_private",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "groupconn",
        "groupconn_global",
        "origin_file",
        "origin_lib",
        "declaration_span",
        "description_comments",
        "trailing_comments",
        "sections",
    ),
}


def _container_fields(value: object) -> tuple[str, ...] | None:
    fields = _CONTAINER_FIELDS.get(type(value))
    if fields is None:
        return None
    if dataclass_field_value(value, "sections"):
        return tuple(name for name in fields if name not in MODULE_AGGREGATE_FIELDS)
    return fields


_MODULE_HEADER_SLOTS: tuple[str, ...] = (
    "name",
    "invoke_coord",
    "declaration_span",
    "arguments",
    "groupconn",
    "groupconn_global",
    "description_comments",
    "coordinate_clippings",
    "_coordinate_tails",
    "_ungrouped_tails",
)

_COMPANION_TYPES: tuple[type[object], ...] = (
    m.GraphicsBinding,
    m.GraphicsPayloadPosition,
    m.GraphicsPayloadPositionMap,
)

_TYPE_NAMESPACE: dict[str, object] = {}
for _module in (m, clauses, expressions, header, identifiers, properties, tails):
    _TYPE_NAMESPACE.update(cast(dict[str, object], vars(_module)))


def map_ast_spans[T](node: T, mapper: _SpanMapper) -> T:
    """Return a clone of *node* with every ``SourceSpan`` replaced by *mapper*.

    The mapper receives each distinct span object once; shared spans, shared
    expressions, and shared tails remain shared in the result. Model nodes are
    rebuilt through their constructors and are not frozen.
    """
    return _clone_ast(node, mapper)


def rebase_ast_with_map[T](node: T, mapper: _SpanMapper) -> T:
    """Alias for :func:`map_ast_spans` for callers that read the pass as a rebase."""
    return _clone_ast(node, mapper)


def rebase_ast[T](node: T, *, source_text: str, offset: int = 0) -> T:
    """Return a clone of *node* with spans moved by *offset* into *source_text*.

    Span offsets are shifted by *offset* and one-based line and column are
    recomputed from *source_text* using the repository line-break rule (CRLF,
    LF, or lone CR). A rebased span must stay inside *source_text*.
    """
    document = SourceDocument.identity(source_text)
    text_length = len(source_text)

    def rebase(span: m.SourceSpan) -> m.SourceSpan:
        start = span.start + offset
        end = span.end + offset
        if start < 0 or end < start or end > text_length:
            raise ValueError(f"rebased span [{start}, {end}) is outside source_text of length {text_length}")
        line, column = document.line_col(start)
        return m.SourceSpan(start=start, end=end, line=line, column=column)

    return _clone_ast(node, rebase)


def _clone_ast[T](root: T, span_mapper: _SpanMapper) -> T:
    if not _is_clonable(root):
        return root
    memo: dict[int, object] = {}
    pending: list[tuple[object, bool]] = [(root, False)]
    while pending:
        current, rebuild = pending.pop()
        identity = id(current)
        if rebuild:
            memo[identity] = _rebuild(current, memo, span_mapper)
            continue
        if identity in memo:
            continue
        pending.append((current, True))
        for child in _children(current):
            if _is_clonable(child):
                pending.append((child, False))
    return cast(T, memo[id(root)])


def _is_clonable(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, m.SourceSpan):
        return True
    if isinstance(value, _COMPANION_TYPES):
        return False
    if is_immutable_leaf(value):
        return False
    if isinstance(value, (m.IntLiteral, m.FloatLiteral)):
        return True
    if isinstance(value, (bool, int, float, str, bytes)):
        return False
    if isinstance(value, (list, tuple, Mapping, set, frozenset)):
        return True
    return is_dataclass_instance(value)


def _read_slot(value: object, name: str) -> object:
    return object.__getattribute__(value, name)


def _children(value: object) -> tuple[object, ...]:
    if isinstance(value, m.SourceSpan):
        return ()
    if isinstance(value, (m.IntLiteral, m.FloatLiteral)):
        span = value.span
        return () if span is None else (span,)
    if isinstance(value, m.ModuleCode):
        raw_items = _read_slot(value, "items")
        return () if raw_items is None else (raw_items,)
    if isinstance(value, m.ModuleHeader):
        return tuple(_read_slot(value, name) for name in _MODULE_HEADER_SLOTS)
    container_fields = _container_fields(value)
    if container_fields is not None:
        return tuple(dataclass_field_value(value, name) for name in container_fields)
    if isinstance(value, m.VarRef):
        return (_read_slot(value, "_segments"), _read_slot(value, "span"))
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return tuple(mapping.keys()) + tuple(mapping.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(cast(Collection[object], value))
    return tuple(item for _name, item in dataclass_field_items(value))


def _resolve(value: object, memo: Mapping[int, object]) -> object:
    if not _is_clonable(value):
        return value
    resolved = memo.get(id(value))
    if resolved is None:
        raise RuntimeError(f"child {type(value).__name__} was not cloned before its parent")
    return resolved


def _resolve_span(span: object, memo: Mapping[int, object]) -> m.SourceSpan | None:
    if span is None:
        return None
    resolved = _resolve(span, memo)
    if not isinstance(resolved, m.SourceSpan):
        raise TypeError(f"expected SourceSpan while cloning, got {type(resolved).__name__}")
    return resolved


def _rebuild(value: object, memo: Mapping[int, object], span_mapper: _SpanMapper) -> object:
    if isinstance(value, m.SourceSpan):
        return span_mapper(value)
    if isinstance(value, m.FloatLiteral):
        return m.FloatLiteral(float(value), _resolve_span(value.span, memo), value.clamped, value.written)
    if isinstance(value, m.LayerInfo):
        return m.LayerInfo(int(value), _resolve_span(value.span, memo), value.clamped, value.written)
    if isinstance(value, m.IntLiteral):
        return m.IntLiteral(int(value), _resolve_span(value.span, memo), value.clamped, value.written)
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        return {_resolve(key, memo): _resolve(item, memo) for key, item in mapping.items()}
    if isinstance(value, list):
        return [_resolve(item, memo) for item in cast(list[object], value)]
    if isinstance(value, tuple):
        return tuple(_resolve(item, memo) for item in cast(tuple[object, ...], value))
    if isinstance(value, set):
        return {_resolve(item, memo) for item in cast(set[object], value)}
    if isinstance(value, frozenset):
        return frozenset(_resolve(item, memo) for item in cast(frozenset[object], value))
    return _rebuild_dataclass(value, memo)


def _rebuild_dataclass(value: object, memo: Mapping[int, object]) -> object:
    if isinstance(value, m.ModuleCode):
        return _rebuild_module_code(value, memo)
    if isinstance(value, m.ModuleHeader):
        return _rebuild_module_header(value, memo)
    if isinstance(value, m.VarRef):
        return _rebuild_var_ref(value, memo)
    container_fields = _container_fields(value)
    if container_fields is not None:
        return _rebuild_container(value, container_fields, memo)
    hints = _field_hints(type(value))
    fields: dict[str, object] = {}
    for name, item in dataclass_field_items(value):
        resolved = _resolve(item, memo)
        fields[name] = _coerce_annotation_value(resolved, hints.get(name))
    return type(value)(**fields)


def _rebuild_container(value: object, container_fields: tuple[str, ...], memo: Mapping[int, object]) -> object:
    hints = _field_hints(type(value))
    fields: dict[str, object] = {}
    for name in container_fields:
        resolved = _resolve(dataclass_field_value(value, name), memo)
        fields[name] = _coerce_annotation_value(resolved, hints.get(name))
    return type(value)(**fields)


def _rebuild_var_ref(value: object, memo: Mapping[int, object]) -> object:
    hints = _field_hints(m.VarRef)
    segments = _coerce_annotation_value(_resolve(_read_slot(value, "_segments"), memo), hints.get("segments"))
    state = cast(str | None, _read_slot(value, "state"))
    span = _resolve_span(_read_slot(value, "span"), memo)
    return m.VarRef(
        "",
        state=state,
        span=span,
        segments=cast(tuple[IdentifierSegment, ...], segments),
    )


def _rebuild_module_code(value: object, memo: Mapping[int, object]) -> object:
    hints = _field_hints(m.ModuleCode)
    raw_items = _read_slot(value, "items")
    resolved_items = (
        None if raw_items is None else _coerce_annotation_value(_resolve(raw_items, memo), hints.get("items"))
    )
    sequences_present = bool(_read_slot(value, "_sequences_present"))
    equations_present = bool(_read_slot(value, "_equationblocks_present"))
    sequences: list[m.Sequence] | None = [] if sequences_present else None
    equations: list[m.Equation] | None = [] if equations_present else None
    return m.ModuleCode(
        items=cast("list[m.Sequence | m.Equation] | None", resolved_items),
        sequences=sequences,
        equationblocks=equations,
    )


def _rebuild_module_header(value: object, memo: Mapping[int, object]) -> object:
    hints = _field_hints(m.ModuleHeader)
    declaration_span = _resolve_span(_read_slot(value, "declaration_span"), memo)
    invoke_coord = _coerce_annotation_value(
        _resolve(_read_slot(value, "invoke_coord"), memo),
        hints.get("invoke_coord"),
    )
    arguments = cast(ModuleArguments, _resolve(_read_slot(value, "arguments"), memo))
    groupconn = cast(m.VarRef | None, _resolve(_read_slot(value, "groupconn"), memo))
    comments = _coerce_annotation_value(
        _resolve(_read_slot(value, "description_comments"), memo),
        hints.get("description_comments"),
    )
    coordinate_tails = _coerce_annotation_value(
        _resolve(_read_slot(value, "_coordinate_tails"), memo),
        hints.get("coordinate_tails"),
    )
    coordinate_clippings = _coerce_annotation_value(
        _resolve(_read_slot(value, "coordinate_clippings"), memo),
        hints.get("coordinate_clippings"),
    )
    raw_ungrouped = _read_slot(value, "_ungrouped_tails")
    ungrouped: list[Tail] | None = None
    if raw_ungrouped is not None:
        resolved_ungrouped = _resolve(raw_ungrouped, memo)
        ungrouped = list(cast("list[Tail] | tuple[Tail, ...]", resolved_ungrouped))
    return m.ModuleHeader(
        name=cast(str, _read_slot(value, "name")),
        invoke_coord=cast(
            "tuple[float, float, float, float, float] | None",
            invoke_coord,
        ),
        declaration_span=declaration_span,
        arguments=arguments,
        invoke_coord_tails=ungrouped,
        groupconn=groupconn,
        groupconn_global=bool(_read_slot(value, "groupconn_global")),
        description_comments=cast("list[m.CodeComment]", comments),
        coordinate_tails=cast("tuple[tuple[Tail, ...], ...]", coordinate_tails),
        coordinate_clippings=cast("tuple[tuple[NestedClipping, ...], ...]", coordinate_clippings),
    )


def _unwrap_type_alias(annotation: object) -> object:
    while isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    return annotation


@cache
def _field_hints(cls: type[object]) -> dict[str, object]:
    return cast(dict[str, object], get_type_hints(cls, globalns=_TYPE_NAMESPACE, localns=_TYPE_NAMESPACE))


@cache
def _typed_dict_hints(cls: type[object]) -> dict[str, object]:
    return cast(dict[str, object], get_type_hints(cls, globalns=_TYPE_NAMESPACE, localns=_TYPE_NAMESPACE))


def _coerce_annotation_value(value: object, annotation: object) -> object:
    """Restore mutable containers that a frozen input stored as tuples.

    Frozen AST nodes replace lists with tuples. Field annotations say which
    fields are lists and which are genuine tuples, so a frozen fragment rebased
    back into a mutable tree keeps the normal model shape.
    """
    if value is None or annotation is None:
        return value
    if not isinstance(value, (list, tuple, Mapping)):
        return value
    container = cast("list[object] | tuple[object, ...] | Mapping[object, object]", value)
    resolved = _unwrap_type_alias(annotation)
    origin = get_origin(resolved)
    args = get_args(resolved)
    if origin in (Union, types.UnionType):
        for option in args:
            if option is type(None):
                continue
            coerced = _coerce_annotation_value(container, option)
            if coerced is not container:
                return coerced
        return container
    if origin is list:
        if not isinstance(container, (list, tuple)):
            return container
        item_annotation = args[0] if args else None
        return [_coerce_annotation_value(item, item_annotation) for item in container]
    if origin is tuple:
        if not isinstance(container, (list, tuple)):
            return container
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_coerce_annotation_value(item, args[0]) for item in container)
        if args:
            return tuple(
                _coerce_annotation_value(item, args[index] if index < len(args) else None)
                for index, item in enumerate(container)
            )
        return tuple(container)
    if is_typeddict(resolved):
        return _coerce_typed_dict(container, cast(type[object], resolved))
    return container


def _coerce_typed_dict(value: object, typed_dict: type[object]) -> object:
    if not isinstance(value, Mapping):
        return value
    hints = _typed_dict_hints(typed_dict)
    mapping = cast(Mapping[object, object], value)
    result: dict[object, object] = {}
    for key, item in mapping.items():
        annotation = hints.get(key) if isinstance(key, str) else None
        result[key] = _coerce_annotation_value(item, annotation) if annotation is not None else item
    return result
