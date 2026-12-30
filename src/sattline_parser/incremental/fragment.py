"""Parse one declaration fragment with the canonical grammar start rules.

The fragment parser uses the same ``sattline.lark`` rules, lexer, and
``SLTransformer`` as a full-file parse. Each declaration kind selects a
compiled parser cached by its start rule; no wrapper grammar or synthetic node
is introduced. Fragment spans are normalized to fragment-local offsets with
line and column recomputed using the repository line-break rule.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from functools import cache
from typing import Literal, Protocol, cast, overload

from lark import Lark, Token, Tree
from lark.exceptions import UnexpectedInput, VisitError

from sattline_parser.errors import SourceTooDeepError
from sattline_parser.models._reflection import dataclass_field_items, is_dataclass_instance, is_immutable_leaf
from sattline_parser.models.ast_model import (
    DataType,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)
from sattline_parser.models.walk import MODULE_AGGREGATE_FIELDS, has_module_sections
from sattline_parser.revisions import DeclarationKind
from sattline_parser.source_document import mark_remapped
from sattline_parser.source_io import MAX_SOURCE_DEPTH, build_lark_parser
from sattline_parser.transformer.sl_transformer import SLTransformer

from .rebase import rebase_ast

__all__ = ["DeclarationFragment", "parse_declaration_fragment", "parse_fragment_source"]

type DeclarationFragment = DataType | ModuleTypeDef | SingleModule | FrameModule | ModuleTypeInstance

_ATOMIC_TYPES = (bool, int, float, str, bytes)

_START_RULES: dict[DeclarationKind, str] = {
    DeclarationKind.RECORD: "record",
    DeclarationKind.MODULE_TYPE: "moduletype_definition",
    DeclarationKind.MODULE: "invocation_new_module",
    DeclarationKind.FRAME_MODULE: "invocation_new_module",
    DeclarationKind.MODULE_INSTANCE: "invocation_module_type",
}


class _ParserProtocol(Protocol):
    def parse(self, text: str) -> Tree[Token]: ...


@cache
def _fragment_parser(start: str) -> Lark:
    return build_lark_parser(start=start)


@overload
def parse_declaration_fragment(fragment_text: str, kind: Literal[DeclarationKind.RECORD]) -> DataType: ...


@overload
def parse_declaration_fragment(fragment_text: str, kind: Literal[DeclarationKind.MODULE_TYPE]) -> ModuleTypeDef: ...


@overload
def parse_declaration_fragment(fragment_text: str, kind: Literal[DeclarationKind.MODULE]) -> SingleModule: ...


@overload
def parse_declaration_fragment(fragment_text: str, kind: Literal[DeclarationKind.FRAME_MODULE]) -> FrameModule: ...


@overload
def parse_declaration_fragment(
    fragment_text: str,
    kind: Literal[DeclarationKind.MODULE_INSTANCE],
) -> ModuleTypeInstance: ...


@overload
def parse_declaration_fragment(fragment_text: str, kind: DeclarationKind) -> DeclarationFragment: ...


def parse_declaration_fragment(fragment_text: str, kind: DeclarationKind) -> DeclarationFragment:
    """Parse *fragment_text* as one declaration of *kind*.

    The returned node is validated against *kind* and has fragment-local spans
    (offsets relative to the fragment start, line and column recomputed from
    *fragment_text*). Parse, transform, and depth failures propagate so the
    caller can discard the fragment and run a full-file parse.
    """
    return parse_fragment_source(fragment_text, kind)


def parse_fragment_source(fragment_text: str, kind: DeclarationKind) -> DeclarationFragment:
    """Parse, transform, validate, and normalize one declaration fragment."""
    start = _START_RULES.get(kind)
    if start is None:
        raise ValueError(f"declaration kind {kind.value!r} has no fragment start rule")
    parser = cast(_ParserProtocol, _fragment_parser(start))
    tree = parser.parse(fragment_text)
    transformed = _transform_tree(SLTransformer(), tree)
    node = _validate_kind(transformed, kind)
    _reject_depth(node)
    return rebase_ast(node, source_text=fragment_text)


def _transform_tree(transformer: SLTransformer, tree: Tree[Token]) -> object:
    try:
        return transformer.transform(tree)
    except VisitError as exc:
        original = exc.orig_exc
        if isinstance(original, (ValueError, UnexpectedInput)):
            raise original from exc
        raise


def _validate_kind(node: object, kind: DeclarationKind) -> DeclarationFragment:
    if kind is DeclarationKind.RECORD and isinstance(node, DataType):
        return node
    if kind is DeclarationKind.MODULE_TYPE and isinstance(node, ModuleTypeDef):
        return node
    if kind is DeclarationKind.MODULE and isinstance(node, SingleModule):
        return node
    if kind is DeclarationKind.FRAME_MODULE and isinstance(node, FrameModule):
        return node
    if kind is DeclarationKind.MODULE_INSTANCE and isinstance(node, ModuleTypeInstance):
        return node
    expected = {
        DeclarationKind.RECORD: "DataType",
        DeclarationKind.MODULE_TYPE: "ModuleTypeDef",
        DeclarationKind.MODULE: "SingleModule",
        DeclarationKind.FRAME_MODULE: "FrameModule",
        DeclarationKind.MODULE_INSTANCE: "ModuleTypeInstance",
    }.get(kind, "declaration node")
    raise ValueError(f"fragment for declaration kind {kind.value!r} expected {expected}; got {type(node).__name__}")


def _reject_depth(node: DeclarationFragment) -> None:
    too_deep = _first_too_deep(node, MAX_SOURCE_DEPTH)
    if too_deep is None:
        return
    error = SourceTooDeepError(MAX_SOURCE_DEPTH, **_depth_position(too_deep))
    if error.pos_in_stream is not None:
        mark_remapped(error)
    raise error


def _first_too_deep(root: object, limit: int) -> object | None:
    stack: list[tuple[object, int]] = [(root, 1)]
    seen: dict[int, int] = {}
    while stack:
        current, depth = stack.pop()
        if depth > limit:
            return current
        identity = id(current)
        if seen.get(identity, 0) >= depth:
            continue
        seen[identity] = depth
        children: list[object]
        if is_dataclass_instance(current):
            use_sections = has_module_sections(current)
            children = []
            for name, child in dataclass_field_items(current):
                if use_sections and name in MODULE_AGGREGATE_FIELDS:
                    continue
                if _needs_depth_check(child):
                    children.append(child)
        elif isinstance(current, Mapping):
            children = list(cast(Mapping[object, object], current).values())
        elif isinstance(current, (list, tuple, set, frozenset)):
            children = list(cast(Collection[object], current))
        else:
            continue
        for child in reversed(children):
            if child is not None and not isinstance(child, _ATOMIC_TYPES):
                stack.append((child, depth + 1))
    return None


def _needs_depth_check(value: object) -> bool:
    return value is not None and not isinstance(value, _ATOMIC_TYPES) and not is_immutable_leaf(value)


def _depth_position(node: object) -> dict[str, int]:
    fields = _field_map(node)
    span_fields = _field_map(fields.get("span"))
    result: dict[str, int] = {}
    line = span_fields.get("line")
    column = span_fields.get("column")
    start = span_fields.get("start")
    if isinstance(line, int):
        result["line"] = line
    if isinstance(column, int):
        result["column"] = column
    if isinstance(start, int):
        result["pos_in_stream"] = start
    return result


def _field_map(value: object) -> dict[str, object]:
    if not is_dataclass_instance(value):
        return {}
    return dict(dataclass_field_items(value))
