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

from sattline_parser.grammar import constants as const
from sattline_parser.models import WalkEvent, walk
from sattline_parser.models import ast_model as m
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.models.clauses import (
    AssignClause,
    ClippingClause,
    ColourSpec,
    EnableClause,
    FlagClause,
    ModuleInViewClause,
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
from sattline_parser.models.tails import is_expression_tail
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


def _tail_context(event: WalkEvent) -> str | None:
    """Name the rule context for a tail, or return ``None`` for a non-tail child.

    ``WalkEvent.field`` names the model field or property key that holds the
    value: a clause tail is ``tail``, a procedure argument ``args``, a header
    coordinate tail ``invoke_coord_tails``, a clipping tail ``tails``, and a
    property tail the property key (``enable_tail`` or ``tails``).
    """
    if not event.parents:
        return None
    parent = event.parents[-1]
    field = event.field

    if isinstance(parent, m.ModuleHeader):
        # Only the five invocation coordinates live here now. Enable_,
        # Module_In_View, and assignment tails are children of their clauses
        # under ``arguments``, so each gets its own rule below.
        return _COORDINATE if field == "invoke_coord_tails" else None

    if isinstance(parent, m.GraphObject):
        if field == "enable_tail":
            return _ENABLE
        if field == "tails":
            # The flat list mixes coordinate tails with attribute tails that
            # are not modelled as clauses, so no position rule applies here.
            return "annotation"
        return None

    if isinstance(parent, m.InteractObject):
        if field in {"tails", "body"}:
            return "annotation"
        return None

    if isinstance(parent, EnableClause):
        return _ENABLE if field == "tail" else None

    if isinstance(parent, ModuleInViewClause):
        return "annotation" if field == "tail" else None

    if isinstance(parent, (TailedClause, AssignClause, FlagClause)):
        return "annotation" if field == "tail" else None

    if isinstance(parent, ProcedureCall):
        return "annotation" if field == "args" else None

    if isinstance(parent, ClippingClause):
        return _COORDINATE if field == "tails" else None

    if isinstance(parent, PolygonPoint):
        return _COORDINATE if field in {"x_tails", "y_tails"} else None

    return None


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
    if header.invoke_coord_tails:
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
        if point.x_tails or point.y_tails:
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
        elif is_expression_tail(entry) and not isinstance(entry, (bool, int, float, str)):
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
    for event in walk(container):
        context = _tail_context(event)
        if context is None:
            continue
        if not is_expression_tail(event.node):
            continue
        tail = event.node
        walk_expression(tail, walk_context)
        if context == _ENABLE:
            _check_enable_condition(tail, scope, records, type_graph, errors)
        elif context == _COORDINATE:
            _check_coordinate_real(tail, scope, records, type_graph, errors)
