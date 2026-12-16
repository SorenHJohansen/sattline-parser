"""Validation of tails attached to headers, graphics, interact, and module layout.

The walker emits every tail once, either through the clause that owns it or
through the flat ``properties["tails"]`` view. This module turns those events
into findings in the scope that encloses the container:

* expression tails are walked like any other expression, so undefined
  variables (SL-V019) and ordinary operator diagnostics fire;
* an ``Enable_`` tail must be boolean (SL-V030);
* a coordinate-position tail must be real (SL-V032);
* a bound ``InVar_``/``OutVar_`` name produces no diagnostic. The parser does
  not evidence how such a name resolves, so the query layer reports it as an
  unresolved use instead.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import TypeGuard

from sattline_parser.grammar import constants as const
from sattline_parser.models import ast_model as m
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.clauses import (
    AssignClause,
    ColourSpec,
    EnableClause,
    FlagClause,
    PolygonPoint,
    ProcedureCall,
    TailedClause,
)
from sattline_parser.models.expressions import (
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.tails import LitStringTail, Tail, VarTail, is_expression_tail
from sattline_parser.names import fold_identifier
from sattline_parser.validation.code import ValidationContext, walk_expression
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import infer_expr_type, is_anytype_datatype, is_boolean

__all__ = ["check_annotation_tails"]

#: The tail contexts that carry a type rule beyond the ordinary expression walk.
_ENABLE = "enable"
_COORDINATE = "coordinate"


def _is_object_sequence(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
    return isinstance(value, (list, tuple))


def _is_body_tail(value: object) -> bool:
    """True for a tail value in an interactor body, excluding a layer number."""
    if isinstance(value, m.LayerInfo):
        return False
    if type(value) is int:
        # A bare ``int`` is the ``Layer_`` body entry, not a literal tail.
        return False
    return isinstance(value, (VarTail, LitStringTail)) or is_expression_tail(value)


def _point_tails(point: PolygonPoint) -> tuple[Tail, ...]:
    """Every tail written on one polygon coordinate pair."""
    tails = (*point.x_tails, *point.y_tails)
    if tails:
        return tails
    clipped: list[Tail] = []
    for clipping in (*point.x_clippings, *point.y_clippings):
        clipped.extend(clipping.tails)
    return tuple(clipped)


def _coordinate_groups(node: m.GraphObject | m.InteractObject) -> tuple[tuple[Tail, ...], ...]:
    """The coordinate tail groups a graph or interact object carries."""
    raw = node.properties.get(const.KEY_COORD_TAILS)
    if raw:
        return tuple(tuple(group) for group in raw)
    clippings = node.properties.get(const.KEY_COORD_CLIPPINGS)
    if not clippings:
        return ()
    groups: list[tuple[Tail, ...]] = []
    for clipping_group in clippings:
        tails: list[Tail] = []
        for clipping in clipping_group:
            tails.extend(clipping.tails)
        groups.append(tuple(tails))
    return tuple(groups)


def _tail_occurrences(tails: list[tuple[object, str]]) -> Counter[int]:
    return Counter(id(tail) for tail, _context in tails)


def _yield_tail_list(
    structured: list[tuple[object, str]],
    flat: object,
    coordinate_ids: set[int],
) -> Iterator[tuple[object, str]]:
    """Yield structured tails, then any unowned entry in the flat view."""
    for tail, context in structured:
        yield tail, context
    if not _is_object_sequence(flat):
        return
    remaining = _tail_occurrences(structured)
    for tail in flat:
        identity = id(tail)
        if remaining[identity] > 0:
            remaining[identity] -= 1
            continue
        context = _COORDINATE if identity in coordinate_ids else "annotation"
        yield tail, context


def _graph_object_tails(node: m.GraphObject) -> Iterator[tuple[object, str]]:
    """Every tail reachable from one graph object, in walk order."""
    properties = node.properties
    structured: list[tuple[object, str]] = []
    enable_tail = properties.get(const.KEY_ENABLE_TAIL)
    if enable_tail is not None:
        structured.append((enable_tail, _ENABLE))
    for key in (const.KEY_WIDTH, const.KEY_VALUE_FRACTION, const.KEY_FORMAT_STRING):
        clause = properties.get(key)
        if isinstance(clause, TailedClause) and clause.tail is not None:
            structured.append((clause.tail, "annotation"))
    for colour in properties.get(const.KEY_COLOURS) or ():
        for tail in colour.tails:
            structured.append((tail, "annotation"))
    for point in properties.get(const.KEY_POINTS) or ():
        for tail in _point_tails(point):
            structured.append((tail, _COORDINATE))
    groups = _coordinate_groups(node)
    for group in groups:
        for tail in group:
            structured.append((tail, _COORDINATE))
    coordinate_ids = {id(tail) for group in groups for tail in group}
    yield from _yield_tail_list(structured, properties.get(const.KEY_TAILS), coordinate_ids)
    connection = properties.get(const.KEY_CONNECTION_NODE)
    if isinstance(connection, m.GraphObject):
        yield from _graph_object_tails(connection)


def _interact_object_tails(node: m.InteractObject) -> Iterator[tuple[object, str]]:
    """Every tail reachable from one interact object."""
    properties = node.properties
    structured: list[tuple[object, str]] = []
    procedure = properties.get(const.KEY_PROCEDURE)
    if isinstance(procedure, ProcedureCall):
        for argument in procedure.args:
            structured.append((argument, "annotation"))
    for key, context in (
        (const.KEY_ASSIGNS, "annotation"),
        (const.KEY_ENABLES, _ENABLE),
        (const.KEY_FLAGS, "annotation"),
    ):
        for clause in properties.get(key) or ():
            if isinstance(clause, (TailedClause, AssignClause, FlagClause, EnableClause)) and clause.tail is not None:
                structured.append((clause.tail, context))
    for colour in properties.get(const.KEY_COLOURS) or ():
        for tail in colour.tails:
            structured.append((tail, "annotation"))
    for entry in properties.get(const.KEY_BODY) or ():
        if isinstance(entry, EnableClause):
            if entry.tail is not None:
                structured.append((entry.tail, _ENABLE))
        elif isinstance(entry, (TailedClause, AssignClause, FlagClause)):
            if entry.tail is not None:
                structured.append((entry.tail, "annotation"))
        elif isinstance(entry, ColourSpec):
            for tail in entry.tails:
                structured.append((tail, "annotation"))
        elif isinstance(entry, ProcedureCall):
            for argument in entry.args:
                structured.append((argument, "annotation"))
        elif _is_body_tail(entry):
            structured.append((entry, "annotation"))
    groups = _coordinate_groups(node)
    for group in groups:
        for tail in group:
            structured.append((tail, _COORDINATE))
    coordinate_ids = {id(tail) for group in groups for tail in group}
    yield from _yield_tail_list(structured, properties.get(const.KEY_TAILS), coordinate_ids)


def _module_header_tails(header: m.ModuleHeader) -> Iterator[tuple[object, str]]:
    coordinate_tails: list[Tail] = list(header.invoke_coord_tails)
    if not coordinate_tails:
        for group in header.coordinate_tails:
            coordinate_tails.extend(group)
    for tail in coordinate_tails:
        yield tail, _COORDINATE
    arguments = header.arguments
    if arguments.enable is not None and arguments.enable.tail is not None:
        yield arguments.enable.tail, _ENABLE
    if arguments.module_in_view is not None and arguments.module_in_view.tail is not None:
        yield arguments.module_in_view.tail, "annotation"
    for assign in arguments.assigns:
        if assign.tail is not None:
            yield assign.tail, "annotation"


def _module_def_tails(module_def: m.ModuleDef) -> Iterator[tuple[object, str]]:
    clipping = module_def.clipping
    if clipping is not None:
        tails: list[Tail] = list(clipping.tails)
        if not tails:
            for group in clipping.corner_tails:
                tails.extend(group)
        for tail in tails:
            yield tail, _COORDINATE
    for graph_object in module_def.graph_objects:
        yield from _graph_object_tails(graph_object)
    for interact_object in module_def.interact_objects:
        yield from _interact_object_tails(interact_object)


def _iter_container_tails(
    container: m.ModuleHeader | m.ModuleDef | m.GraphObject | m.InteractObject,
) -> Iterator[tuple[object, str]]:
    if isinstance(container, m.ModuleHeader):
        yield from _module_header_tails(container)
    elif isinstance(container, m.ModuleDef):
        yield from _module_def_tails(container)
    elif isinstance(container, m.GraphObject):
        yield from _graph_object_tails(container)
    else:
        yield from _interact_object_tails(container)


def _check_coordinate_real(
    tail: SLExpression,
    scope: Scope,
    records: dict[str, m.DataType],
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> None:
    """A coordinate position must be real, never integer (SL-V032).

    ``AnyType`` is exempt, matching every other type rule that sees it: it
    proves nothing about the value, so a coordinate tail of that type is
    unproven rather than wrong. Whether the language accepts such a tail at all
    is an open question, so the rule stays silent instead of guessing.
    """
    inferred = infer_expr_type(tail, scope, records, type_graph)
    if (
        inferred is not None
        and not is_anytype_datatype(inferred)
        and fold_identifier(inferred) != fold_identifier(m.ScalarDatatype.REAL.value)
    ):
        errors.append(
            Diagnostic(
                code=DiagnosticCode.COORDINATE_NOT_REAL,
                message=(
                    f"Coordinate position is of an invalid type: it is {inferred}, but a coordinate must be a real"
                ),
                span=_expression_span(tail),
            )
        )


def _expression_span(expr: SLExpression) -> SourceSpan | None:
    """Span of a parsed expression node; primitives carry none."""
    if isinstance(
        expr, (VarRef, BoolOp, NotOp, Compare, BinOp, UnaryOp, FuncCall, TernaryOp, m.IntLiteral, m.FloatLiteral)
    ):
        span = expr.span
    else:
        return None
    return span if isinstance(span, SourceSpan) else None


def _check_enable_condition(
    tail: SLExpression,
    scope: Scope,
    records: dict[str, m.DataType],
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> None:
    """An ``Enable_`` expression tail must be boolean (SL-V030).

    ``AnyType`` is exempt, matching the condition, assignment, operand, logical,
    and builtin-argument rules.
    """
    inferred = infer_expr_type(tail, scope, records, type_graph)
    if inferred is not None and not is_boolean(inferred) and not is_anytype_datatype(inferred):
        errors.append(
            Diagnostic(
                code=DiagnosticCode.CONDITION_NOT_BOOLEAN,
                message=f"Enable_ tail condition is not boolean; expression is of type {inferred}",
                span=_expression_span(tail),
            )
        )


def _module_header_may_have_tail(header: m.ModuleHeader) -> bool:
    """True when walking *header* can reach an expression tail."""
    if header.invoke_coord_tails or any(header.coordinate_tails):
        return True
    arguments = header.arguments
    if arguments.enable is not None and arguments.enable.tail is not None:
        return True
    if arguments.module_in_view is not None and arguments.module_in_view.tail is not None:
        return True
    return any(clause.tail is not None for clause in arguments.assigns)


def _graph_object_may_have_tail(node: m.GraphObject) -> bool:
    """True when *node*'s properties can reach an expression tail."""
    properties = node.properties
    if properties.get(const.KEY_TAILS):
        return True
    if properties.get(const.KEY_COORD_TAILS) or properties.get(const.KEY_COORD_CLIPPINGS):
        return True
    if properties.get(const.KEY_ENABLE_TAIL) is not None:
        return True
    for clause in (
        properties.get(const.KEY_WIDTH),
        properties.get(const.KEY_VALUE_FRACTION),
        properties.get(const.KEY_FORMAT_STRING),
    ):
        if isinstance(clause, TailedClause) and clause.tail is not None:
            return True
    for colour in properties.get(const.KEY_COLOURS) or ():
        if colour.tails:
            return True
    for point in properties.get(const.KEY_POINTS) or ():
        if _point_tails(point):
            return True
    connection = properties.get(const.KEY_CONNECTION_NODE)
    return isinstance(connection, m.GraphObject) and _graph_object_may_have_tail(connection)


def _interact_object_may_have_tail(node: m.InteractObject) -> bool:
    """True when *node*'s properties can reach an expression tail."""
    properties = node.properties
    if properties.get(const.KEY_TAILS):
        return True
    for clauses in (
        properties.get(const.KEY_ASSIGNS) or (),
        properties.get(const.KEY_ENABLES) or (),
        properties.get(const.KEY_FLAGS) or (),
    ):
        for clause in clauses:
            if clause.tail is not None:
                return True
    for colour in properties.get(const.KEY_COLOURS) or ():
        if colour.tails:
            return True
    procedure = properties.get(const.KEY_PROCEDURE)
    if isinstance(procedure, ProcedureCall) and any(is_expression_tail(arg) for arg in procedure.args):
        return True
    for entry in properties.get(const.KEY_BODY) or ():
        if isinstance(entry, (TailedClause, AssignClause, EnableClause, FlagClause)):
            if entry.tail is not None:
                return True
        elif isinstance(entry, ColourSpec):
            if entry.tails:
                return True
        elif isinstance(entry, ProcedureCall):
            if any(is_expression_tail(arg) for arg in entry.args):
                return True
        elif _is_body_tail(entry):
            return True
    return False


def _module_def_may_have_tail(module_def: m.ModuleDef) -> bool:
    """True when walking *module_def* can reach an expression tail."""
    clipping = module_def.clipping
    if clipping is not None and (clipping.tails or clipping.corner_tails):
        return True
    if any(_graph_object_may_have_tail(graph_object) for graph_object in module_def.graph_objects):
        return True
    return any(_interact_object_may_have_tail(interact_object) for interact_object in module_def.interact_objects)


def check_annotation_tails(
    container: m.ModuleHeader | m.ModuleDef | m.GraphObject | m.InteractObject,
    scope: Scope,
    records: dict[str, m.DataType],
    type_graph: TypeGraph,
    errors: list[Diagnostic],
) -> None:
    """Check every expression tail attached to ``container`` in ``scope``.

    Bound ``VarTail``/``LitStringTail`` values are deliberately skipped: their
    names are references, not values, and the parser does not evidence how a
    name resolves.
    """
    if isinstance(container, m.ModuleHeader):
        if not _module_header_may_have_tail(container):
            return
    elif isinstance(container, m.ModuleDef) and not _module_def_may_have_tail(container):
        return
    walk_context = ValidationContext(
        scope=scope,
        records=records,
        type_graph=type_graph,
        errors=errors,
        sequence_declarations=scope.sequence_declarations,
    )
    for tail, context in _iter_container_tails(container):
        if not is_expression_tail(tail):
            continue
        walk_expression(tail, walk_context)
        if context == _ENABLE:
            _check_enable_condition(tail, scope, records, type_graph, errors)
        elif context == _COORDINATE:
            _check_coordinate_real(tail, scope, records, type_graph, errors)
