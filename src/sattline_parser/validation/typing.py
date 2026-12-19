"""Scalar type rules, literal inference, and expression typing.

An expression is rejected when the *static* type of an operand is wrong, before
any value is computed. This module owns the type facts the rules share:

* primitive families (numeric, boolean, string, temporal);
* literal inference, including duration and time literals;
* record field resolution through a :class:`~sattline_parser.validation.type_graph.TypeGraph`;
* assignment, builtin-argument, and branch compatibility;
* a bounded edit-distance suggestion for datatype names.

Only rules that are established live here. :func:`infer_expression_datatype`
returns ``None`` for anything it cannot determine, and every caller skips
``None``. Silence means unknown, never legal.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Sequence as AbcSequence
from datetime import date as _date
from enum import StrEnum
from typing import Protocol, TypeGuard

from sattline_parser.builtins.functions import BuiltinDirection, get_function_signature
from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import (
    DataType,
    FloatLiteral,
    IntLiteral,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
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
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.names import fold_identifier
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.type_rules import (
    TypeOutcome,
    assignment_outcome,
    conditional_outcome,
    mapped_literal_outcome,
)


class TypeFamily(StrEnum):
    """Coarse type classes the rules group primitives into."""

    NUMERIC = "numeric"
    BOOLEAN = "boolean"
    STRING = "string"
    TEMPORAL = "temporal"


#: Primitive -> family. Derived from :class:`ScalarDatatype` so a future
#: primitive cannot be silently forgotten; anything absent maps to ``None``.
_FAMILIES: dict[ScalarDatatype, TypeFamily] = {
    ScalarDatatype.INTEGER: TypeFamily.NUMERIC,
    ScalarDatatype.REAL: TypeFamily.NUMERIC,
    ScalarDatatype.BOOLEAN: TypeFamily.BOOLEAN,
    ScalarDatatype.STRING: TypeFamily.STRING,
    ScalarDatatype.IDENTSTRING: TypeFamily.STRING,
    ScalarDatatype.TAGSTRING: TypeFamily.STRING,
    ScalarDatatype.MAXSTRING: TypeFamily.STRING,
    ScalarDatatype.LINESTRING: TypeFamily.STRING,
    ScalarDatatype.TIME: TypeFamily.TEMPORAL,
    ScalarDatatype.DURATION: TypeFamily.TEMPORAL,
}

_STRING_SIMPLE_TYPES: frozenset[ScalarDatatype] = frozenset(
    {
        ScalarDatatype.IDENTSTRING,
        ScalarDatatype.TAGSTRING,
        ScalarDatatype.STRING,
        ScalarDatatype.LINESTRING,
        ScalarDatatype.MAXSTRING,
    }
)

_ANYTYPE = fold_identifier("anytype")


_PLAIN_DURATION_LITERAL_RE = re.compile(r"\d+(?:\.\d+)?")
_DURATION_UNITS: tuple[str, ...] = ("d", "h", "m", "s", "ms")
_TIME_LITERAL_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})-(\d{2}):(\d{2}):(\d{2})\.(\d{3})\Z")
_TYPO_SUGGESTION_MAX_DISTANCE = 2
_TIME_COMPONENT_ACCESSORS: frozenset[str] = frozenset(fold_identifier(name) for name in ("Date", "Time"))
_DURATION_COMPONENT_ACCESSORS: frozenset[str] = frozenset(fold_identifier(name) for name in ("Days", "Milliseconds"))


def datatype_family(datatype: ScalarDatatype | str) -> TypeFamily | None:
    """Family of a resolved datatype name, or ``None`` for records/unknowns."""
    try:
        member = ScalarDatatype.from_any(datatype)
    except ValueError:
        return None
    return _FAMILIES.get(member)


def family_of(datatype: ScalarDatatype | str | None) -> TypeFamily | None:
    return None if datatype is None else datatype_family(datatype)


def is_numeric(datatype: ScalarDatatype | str) -> bool:
    return datatype_family(datatype) is TypeFamily.NUMERIC


def is_boolean(datatype: ScalarDatatype | str) -> bool:
    return datatype_family(datatype) is TypeFamily.BOOLEAN


def _normalize(datatype: ScalarDatatype | str | None) -> ScalarDatatype | str | None:
    if datatype is None or isinstance(datatype, ScalarDatatype):
        return datatype
    return normalize_builtin_datatype(datatype)


def is_numeric_datatype(datatype: ScalarDatatype | str | None) -> bool:
    """``is_numeric`` for callers that may not have a datatype at all."""
    return datatype is not None and is_numeric(datatype)


def is_boolean_datatype(datatype: ScalarDatatype | str | None) -> bool:
    """``is_boolean`` for callers that may not have a datatype at all."""
    return datatype is not None and is_boolean(datatype)


def is_string_simple_type(datatype: ScalarDatatype | str | None) -> bool:
    normalized = _normalize(datatype)
    return isinstance(normalized, ScalarDatatype) and normalized in _STRING_SIMPLE_TYPES


def is_anytype_datatype(datatype: ScalarDatatype | str | None) -> bool:
    return datatype is not None and fold_identifier(format_datatype(datatype)) == _ANYTYPE


def normalize_builtin_datatype(datatype: str) -> ScalarDatatype | str:
    try:
        return ScalarDatatype.from_any(datatype)
    except ValueError:
        return datatype


def format_datatype(datatype: ScalarDatatype | str | None) -> str:
    if datatype is None:
        return "unknown"
    if isinstance(datatype, ScalarDatatype):
        return datatype.value
    return str(datatype)


def split_dotted_name(name: str) -> tuple[str, tuple[str, ...]]:
    parts = tuple(segment.spelling for segment in parse_identifier_segments(str(name)) if segment.spelling)
    if not parts:
        return "", ()
    return parts[0], parts[1:]


def _ref_parts(ref: VarRef) -> tuple[str, tuple[str, ...]]:
    parts = tuple(segment.spelling for segment in ref.segments if segment.spelling)
    if not parts:
        return "", ()
    return parts[0], parts[1:]


class FieldSpec(Protocol):
    """Structural view of one record field, for graph implementations."""

    @property
    def datatype(self) -> ScalarDatatype | str: ...

    @property
    def state(self) -> bool | None: ...

    @property
    def const(self) -> bool | None: ...


class FieldGraph(Protocol):
    """Structural view of a record field graph."""

    def field(self, record_type: str, field_name: str) -> FieldSpec | None: ...


def resolve_variable_field_datatype(
    variable: Variable,
    field_path: tuple[str, ...],
    type_graph: FieldGraph,
) -> ScalarDatatype | str | None:
    if isinstance(type_graph, TypeGraph):
        if not field_path:
            return variable.datatype
        chain = type_graph.resolve_field_path(variable.datatype, field_path)
        return None if chain is None else chain[-1].datatype
    current: ScalarDatatype | str = variable.datatype
    for field_name in field_path:
        if isinstance(current, ScalarDatatype):
            return None
        field = type_graph.field(str(current), field_name)
        if field is None:
            return None
        current = field.datatype
    return current


def resolve_ref_datatype(
    ref: VarRef,
    scope: Scope,
    type_graph: FieldGraph,
) -> ScalarDatatype | str | None:
    base_name, field_path = _ref_parts(ref)
    if not base_name:
        return None
    variable = scope.lookup(base_name)
    if variable is None:
        return None
    return resolve_variable_field_datatype(variable, field_path, type_graph)


def unresolved_reference_is_a_defect(ref: VarRef, scope: Scope, type_graph: TypeGraph) -> bool:
    """Whether an unresolved reference is provably wrong rather than unproven.

    A missing root name is undefined. A field path is walked one step at a time:
    a field on a scalar is invalid, a field absent from a record whose shape is
    known is undefined, and any step through a record whose shape is not
    modelled (an opaque system type or a record from a library that is not
    loaded) stays unproven, so the caller must remain silent. Temporal values
    expose date, time, and duration component accessors, so a dotted access on
    one is not a field typo.
    """
    base_name, field_path = _ref_parts(ref)
    base = scope.lookup(base_name)
    if base is None:
        return True
    if not field_path:
        return False
    current: ScalarDatatype | str = base.datatype
    owner: tuple[str | None, str | None, str | None] | None = None
    for field_name in field_path:
        if current is ScalarDatatype.TIME:
            if fold_identifier(field_name) not in _TIME_COMPONENT_ACCESSORS:
                return True
            current = ScalarDatatype.STRING
            continue
        if current is ScalarDatatype.DURATION:
            if fold_identifier(field_name) not in _DURATION_COMPONENT_ACCESSORS:
                return True
            current = ScalarDatatype.INTEGER
            continue
        if isinstance(current, ScalarDatatype):
            return True
        record = type_graph.record_in_context(str(current), owner)
        if record is None or not record.shape_known:
            return False
        field = record.fields_by_key.get(fold_identifier(field_name))
        if field is None:
            return True
        current = field.datatype
        owner = record.owner
    return False


def resolve_ref_state(
    ref: VarRef,
    scope: Scope,
    type_graph: FieldGraph,
) -> bool | None:
    """Whether a reference resolves to a ``State`` declaration.

    ``True`` for a State variable or State field, ``False`` for a resolved
    non-State declaration, and ``None`` when the reference or one of its fields
    does not resolve, so the caller stays silent instead of guessing. Only the
    leaf is read, matching the declaration the write target names.
    """
    base_name, field_path = _ref_parts(ref)
    if not base_name:
        return None
    variable = scope.lookup(base_name)
    if variable is None:
        return None
    if not field_path:
        return variable.state
    current: ScalarDatatype | str = variable.datatype
    state: bool | None = False
    if isinstance(type_graph, TypeGraph):
        chain = type_graph.resolve_field_path(variable.datatype, field_path)
        if chain is None:
            return None
        return chain[-1].state
    for field_name in field_path:
        if isinstance(current, ScalarDatatype):
            return None
        field = type_graph.field(str(current), field_name)
        if field is None:
            return None
        state = field.state
        current = field.datatype
    return state


def is_valid_duration_literal(value: object) -> bool:
    """Whether *value* is a well-formed duration payload.

    Components are ordered ``d``, ``h``, ``m``, ``s``, ``ms``. An underscore
    may separate components, only the final component may carry a fraction, and
    data after a fractional component is rejected. A standalone number is valid
    only when it is zero; every other standalone number requires a unit.
    """
    if not isinstance(value, str):
        return False

    text = value.strip()
    if not text:
        return False

    if text[0] in "+-":
        text = text[1:]
    if not text:
        return False

    if _PLAIN_DURATION_LITERAL_RE.fullmatch(text):
        return all(char in "0." for char in text)

    position = 0
    last_component = -1
    components = 0
    while position < len(text):
        if components > 0 and text[position] == "_":
            position += 1
            if position >= len(text) or text[position] == "_":
                return False
        digit_start = position
        while position < len(text) and text[position].isdigit():
            position += 1
        if position == digit_start:
            return False
        fractional = False
        if position < len(text) and text[position] == ".":
            fractional = True
            position += 1
            fraction_start = position
            while position < len(text) and text[position].isdigit():
                position += 1
            if position == fraction_start:
                return False
        remainder = text[position:].lower()
        if remainder.startswith("ms"):
            unit = "ms"
            position += 2
        elif remainder.startswith("d"):
            unit = "d"
            position += 1
        elif remainder.startswith("h"):
            unit = "h"
            position += 1
        elif remainder.startswith("m"):
            unit = "m"
            position += 1
        elif remainder.startswith("s"):
            unit = "s"
            position += 1
        else:
            return False
        component_index = _DURATION_UNITS.index(unit)
        if component_index <= last_component:
            return False
        last_component = component_index
        components += 1
        if fractional and position != len(text):
            return False
        if position < len(text) and text[position] not in {"_"} and not text[position].isdigit():
            return False

    return components > 0


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def has_time_literal_marker(value: object) -> bool:
    return _is_object_dict(value) and const.GRAMMAR_VALUE_TIME_VALUE in value


def extract_time_literal(value: object) -> str | None:
    if not _is_object_dict(value) or const.GRAMMAR_VALUE_TIME_VALUE not in value:
        return None
    literal = value.get(const.GRAMMAR_VALUE_TIME_VALUE)
    return literal if isinstance(literal, str) else None


def is_valid_time_literal(value: object) -> bool:
    """Whether *value* is a time payload with a real calendar date and clock time."""
    if not isinstance(value, str):
        return False
    match = _TIME_LITERAL_RE.fullmatch(value.strip())
    if match is None:
        return False
    year, month, day, hour, minute, second, _millisecond = (int(group) for group in match.groups())
    try:
        _date(year, month, day)
    except ValueError:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59


def infer_literal_datatype(value: object, *, is_duration: bool = False) -> ScalarDatatype | str | None:
    if isinstance(value, bool):
        return ScalarDatatype.BOOLEAN
    if isinstance(value, (IntLiteral, int)) and not isinstance(value, bool):
        return ScalarDatatype.INTEGER
    if isinstance(value, (FloatLiteral, float)):
        return ScalarDatatype.REAL
    if is_duration and isinstance(value, str) and is_valid_duration_literal(value):
        return ScalarDatatype.DURATION
    if isinstance(value, str):
        return ScalarDatatype.STRING
    if has_time_literal_marker(value):
        return const.GRAMMAR_VALUE_TIME_VALUE
    return None


def literal_matches_expected_datatype(
    literal: object,
    expected: ScalarDatatype | str | None,
    *,
    is_duration: bool = False,
) -> bool:
    if has_time_literal_marker(literal):
        if not is_valid_time_literal(extract_time_literal(literal)):
            return False
        return _is_time_datatype(expected)

    actual = infer_literal_datatype(literal, is_duration=is_duration)
    if actual is None or expected is None:
        return True
    normalized_actual = _normalize(actual)
    normalized_expected = _normalize(expected)
    if is_anytype_datatype(normalized_actual) or is_anytype_datatype(normalized_expected):
        return True
    if is_string_simple_type(normalized_actual) and is_string_simple_type(normalized_expected):
        return True
    outcome = mapped_literal_outcome(normalized_expected, normalized_actual)
    if outcome is TypeOutcome.ACCEPT or outcome is TypeOutcome.CONVERT:
        return True
    if isinstance(literal, str) and _is_duration_datatype(expected) and is_valid_duration_literal(literal):
        return True
    return bool(isinstance(literal, str) and _is_time_datatype(expected) and is_valid_time_literal(literal))


def _is_duration_datatype(datatype: ScalarDatatype | str | None) -> bool:
    if isinstance(datatype, ScalarDatatype):
        return datatype == ScalarDatatype.DURATION
    return isinstance(datatype, str) and fold_identifier(datatype) == fold_identifier(ScalarDatatype.DURATION.value)


def _is_time_datatype(datatype: ScalarDatatype | str | None) -> bool:
    if isinstance(datatype, ScalarDatatype):
        return datatype == ScalarDatatype.TIME
    return isinstance(datatype, str) and fold_identifier(datatype) == fold_identifier(ScalarDatatype.TIME.value)


def builtin_type_matches(
    actual: ScalarDatatype | str,
    expected: ScalarDatatype | str,
    *,
    direction: BuiltinDirection,
) -> bool:
    normalized_actual = _normalize(actual)
    normalized_expected = _normalize(expected)
    # ``AnyType`` proves nothing about the value on either side: the parameter
    # may accept anything, and an actual of that type may be anything. The
    # documented exemption is symmetrical, so both sides are waved through.
    if is_anytype_datatype(normalized_expected) or is_anytype_datatype(normalized_actual):
        return True
    expected_name = fold_identifier(format_datatype(normalized_expected))
    if expected_name == "TOBJECT":
        # tObject is the documented opaque base object: handles and record
        # values are passed where a tObject parameter is declared. A scalar is
        # not one of them, so it stays a mismatch instead of being waved through.
        return isinstance(normalized_actual, str)
    if expected_name == "ASYNCOPERATION" and normalized_actual == ScalarDatatype.INTEGER:
        # The asynchronous-operation handle is integer-backed in source code.
        return True

    if isinstance(normalized_expected, ScalarDatatype):
        if not isinstance(normalized_actual, ScalarDatatype):
            return False
        if normalized_actual == normalized_expected:
            return True
        if is_string_simple_type(normalized_actual) and is_string_simple_type(normalized_expected):
            return True
        return bool(
            direction == "in"
            and normalized_expected == ScalarDatatype.REAL
            and normalized_actual == ScalarDatatype.INTEGER
        )

    return fold_identifier(format_datatype(normalized_actual)) == fold_identifier(format_datatype(normalized_expected))


def assignment_type_matches(
    actual: ScalarDatatype | str | None,
    expected: ScalarDatatype | str | None,
) -> bool:
    """Ordinary assignment compatibility (actual source, expected destination)."""
    outcome = assignment_outcome(expected, actual)
    return outcome is TypeOutcome.ACCEPT or outcome is TypeOutcome.CONVERT or outcome is TypeOutcome.UNPROVEN


def merge_numeric_types(datatypes: AbcSequence[ScalarDatatype | str | None]) -> ScalarDatatype | None:
    numeric_types = {ScalarDatatype.INTEGER, ScalarDatatype.REAL}
    normalized = [_normalize(datatype) for datatype in datatypes]
    if not normalized or any(datatype not in numeric_types for datatype in normalized):
        return None
    return ScalarDatatype.REAL if ScalarDatatype.REAL in normalized else ScalarDatatype.INTEGER


def merge_compatible_types(
    datatypes: AbcSequence[ScalarDatatype | str | None],
) -> ScalarDatatype | str | None:
    """Conditional-expression branch result for compatible branches."""
    outcome, result = conditional_outcome(datatypes)
    if outcome is not TypeOutcome.ACCEPT:
        return None
    return result


def expression_is_zero_literal(node: object) -> bool:
    if isinstance(node, (IntLiteral, int)) and not isinstance(node, bool):
        return int(node) == 0
    if isinstance(node, (FloatLiteral, float)):
        return float(node) == 0.0
    if isinstance(node, UnaryOp) and node.op in {const.KEY_PLUS, const.KEY_MINUS, "+", "-"}:
        return expression_is_zero_literal(node.operand)
    return False


def infer_expression_datatype(
    expr: object,
    scope: Scope,
    type_graph: TypeGraph,
) -> ScalarDatatype | str | None:
    """Static datatype of an expression node, or ``None`` when unproven."""
    if isinstance(expr, bool):
        return ScalarDatatype.BOOLEAN
    if isinstance(expr, (IntLiteral, int)) and not isinstance(expr, bool):
        return ScalarDatatype.INTEGER
    if isinstance(expr, (FloatLiteral, float)):
        return ScalarDatatype.REAL
    if isinstance(expr, str):
        return ScalarDatatype.STRING
    if isinstance(expr, VarRef):
        return resolve_ref_datatype(expr, scope, type_graph)
    if isinstance(expr, (Compare, BoolOp, NotOp)):
        return ScalarDatatype.BOOLEAN
    if isinstance(expr, BinOp):
        return merge_numeric_types(
            [
                infer_expression_datatype(expr.left, scope, type_graph),
                infer_expression_datatype(expr.right, scope, type_graph),
            ]
        )
    if isinstance(expr, UnaryOp):
        return merge_numeric_types([infer_expression_datatype(expr.operand, scope, type_graph)])
    if isinstance(expr, TernaryOp):
        branch_types = [infer_expression_datatype(value, scope, type_graph) for _condition, value in expr.branches]
        if expr.else_expr is not None:
            branch_types.append(infer_expression_datatype(expr.else_expr, scope, type_graph))
        return merge_compatible_types(branch_types)
    if isinstance(expr, FuncCall):
        signature = get_function_signature(expr.name)
        if signature is None:
            return None
        if signature.return_rules:
            argument_types = [infer_expression_datatype(arg, scope, type_graph) for arg in expr.args]
            resolved = signature.resolve_return_type(argument_types)
            return None if resolved is None else normalize_builtin_datatype(resolved)
        if signature.return_type is None:
            return None
        return normalize_builtin_datatype(signature.return_type)
    return None


def infer_expr_type(
    expr: SLExpression,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> str | None:
    """The inferred datatype as a string, or ``None``."""
    graph = type_graph if type_graph is not None else TypeGraph.from_datatypes(records.values())
    inferred = infer_expression_datatype(expr, scope, graph)
    return None if inferred is None else format_datatype(inferred)


def operand_types(
    expr: Compare | BinOp,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> tuple[str | None, str | None]:
    """Static types of a binary operator's two operands."""
    return (
        infer_expr_type(expr.left, scope, records, type_graph),
        infer_expr_type(expr.right, scope, records, type_graph),
    )


def assignment_types(
    assignment: Assignment,
    scope: Scope,
    records: Mapping[str, DataType],
    type_graph: TypeGraph | None = None,
) -> tuple[str | None, str | None]:
    """(target type, source type) for an assignment, either side may be ``None``.

    The target resolves through the type graph rather than the flat record table,
    so a field of a datatype name declared twice is unproven and the comparison
    stays silent instead of reading whichever definition happened to win.
    """
    graph = type_graph if type_graph is not None else TypeGraph.from_datatypes(records.values())
    base_name, field_path = _ref_parts(assignment.target)
    variable = scope.lookup(base_name)
    target = None if variable is None else resolve_variable_field_datatype(variable, field_path, graph)
    source = infer_expr_type(assignment.value, scope, records, graph)
    return (None if target is None else format_datatype(target)), source


def _bounded_levenshtein(left: str, right: str, *, max_distance: int = _TYPO_SUGGESTION_MAX_DISTANCE) -> int | None:
    left_folded = fold_identifier(left)
    right_folded = fold_identifier(right)

    if left_folded == right_folded:
        return 0
    if abs(len(left_folded) - len(right_folded)) > max_distance:
        return None

    previous = list(range(len(right_folded) + 1))
    for row_index, left_char in enumerate(left_folded, start=1):
        current = [row_index]
        row_min = current[0]
        for col_index, right_char in enumerate(right_folded, start=1):
            cost = 0 if left_char == right_char else 1
            current_value = min(
                previous[col_index] + 1,
                current[col_index - 1] + 1,
                previous[col_index - 1] + cost,
            )
            current.append(current_value)
            row_min = min(row_min, current_value)
        if row_min > max_distance:
            return None
        previous = current

    distance = previous[-1]
    return distance if distance <= max_distance else None


def suggest_datatype_name(
    name: str,
    known_datatypes: AbcSequence[str],
    *,
    max_distance: int = _TYPO_SUGGESTION_MAX_DISTANCE,
) -> str | None:
    """Return the closest known datatype name within a bounded edit distance.

    Candidates that are a strict prefix of the unknown name are skipped: such
    names extend the candidate (``Timer`` extends ``time``) rather than
    misspelling it.

    Two candidates at the same closest distance are a tie, and a tie returns
    ``None``. The winner would otherwise be the first candidate the caller
    happened to pass in, so the suggestion would depend on iteration order
    rather than on evidence.
    """
    best_distance: int | None = None
    matches: list[str] = []
    name_folded = fold_identifier(name)
    for candidate in known_datatypes:
        distance = _bounded_levenshtein(name, candidate, max_distance=max_distance)
        if distance is None:
            continue
        candidate_folded = fold_identifier(candidate)
        if name_folded.startswith(candidate_folded):
            continue
        if best_distance is None or distance < best_distance:
            best_distance = distance
            matches = [candidate]
        elif distance == best_distance:
            folded_matches = {fold_identifier(match) for match in matches}
            if candidate_folded not in folded_matches:
                matches.append(candidate)
    return matches[0] if len(matches) == 1 else None


__all__ = [
    "FieldGraph",
    "FieldSpec",
    "TypeFamily",
    "assignment_type_matches",
    "assignment_types",
    "builtin_type_matches",
    "datatype_family",
    "expression_is_zero_literal",
    "extract_time_literal",
    "family_of",
    "format_datatype",
    "has_time_literal_marker",
    "infer_expr_type",
    "infer_expression_datatype",
    "infer_literal_datatype",
    "is_anytype_datatype",
    "is_boolean",
    "is_boolean_datatype",
    "is_numeric",
    "is_numeric_datatype",
    "is_string_simple_type",
    "is_valid_duration_literal",
    "is_valid_time_literal",
    "literal_matches_expected_datatype",
    "merge_compatible_types",
    "merge_numeric_types",
    "normalize_builtin_datatype",
    "operand_types",
    "resolve_ref_datatype",
    "resolve_ref_state",
    "resolve_variable_field_datatype",
    "split_dotted_name",
    "suggest_datatype_name",
    "unresolved_reference_is_a_defect",
]
