"""Pure operation-specific type decision tables.

Each language operation has its own table. The tables are pure and take
resolved datatypes; validator adapters turn their outcomes into diagnostics.
Keeping the operations separate prevents a rule proved for one position from
leaking into another, for example literal conversion into shared variable
storage or Boolean equality into numeric comparison.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from sattline_parser.models.ast_model import ScalarDatatype
from sattline_parser.names import fold_identifier

__all__ = [
    "TypeOutcome",
    "assignment_outcome",
    "comparison_operand_outcome",
    "comparison_outcome",
    "conditional_outcome",
    "function_argument_outcome",
    "mapped_literal_outcome",
    "mapped_variable_outcome",
]


class TypeOutcome(StrEnum):
    """Result of one operation's type decision table."""

    ACCEPT = "accept"
    CONVERT = "convert"
    REJECT = "reject"
    UNPROVEN = "unproven"

    @property
    def allowed(self) -> bool:
        return self is not TypeOutcome.REJECT


_STRING_SIMPLE_TYPES: frozenset[ScalarDatatype] = frozenset(
    {
        ScalarDatatype.STRING,
        ScalarDatatype.IDENTSTRING,
        ScalarDatatype.TAGSTRING,
        ScalarDatatype.MAXSTRING,
        ScalarDatatype.LINESTRING,
    }
)

_ANYTYPE = fold_identifier("anytype")


def _normalize(datatype: ScalarDatatype | str | None) -> ScalarDatatype | str | None:
    if datatype is None or isinstance(datatype, ScalarDatatype):
        return datatype
    try:
        return ScalarDatatype.from_any(datatype)
    except ValueError:
        return datatype


def _is_anytype(datatype: ScalarDatatype | str | None) -> bool:
    if datatype is None:
        return False
    if isinstance(datatype, ScalarDatatype):
        return False
    return fold_identifier(str(datatype)) == _ANYTYPE


def _same_type(left: ScalarDatatype | str, right: ScalarDatatype | str) -> bool:
    if isinstance(left, ScalarDatatype) and isinstance(right, ScalarDatatype):
        return left is right
    if isinstance(left, ScalarDatatype) or isinstance(right, ScalarDatatype):
        return False
    return fold_identifier(str(left)) == fold_identifier(str(right))


def _is_string(datatype: ScalarDatatype | str | None) -> bool:
    normalized = _normalize(datatype)
    return isinstance(normalized, ScalarDatatype) and normalized in _STRING_SIMPLE_TYPES


def _is_numeric(datatype: ScalarDatatype | str | None) -> bool:
    normalized = _normalize(datatype)
    return isinstance(normalized, ScalarDatatype) and normalized in {
        ScalarDatatype.INTEGER,
        ScalarDatatype.REAL,
    }


def _is_boolean(datatype: ScalarDatatype | str | None) -> bool:
    return _normalize(datatype) is ScalarDatatype.BOOLEAN


def assignment_outcome(
    destination: ScalarDatatype | str | None,
    source: ScalarDatatype | str | None,
) -> TypeOutcome:
    """Ordinary assignment table.

    Integer <- Integer accepts, Integer <- Real rejects, Real <- Integer
    converts, Real <- Real accepts, Boolean <- Boolean accepts, and record
    identity, Duration <- Duration, and Time <- Time reject.
    """
    normalized_destination = _normalize(destination)
    normalized_source = _normalize(source)
    if normalized_destination is None or normalized_source is None:
        return TypeOutcome.UNPROVEN
    if _is_anytype(normalized_destination) or _is_anytype(normalized_source):
        return TypeOutcome.UNPROVEN
    if normalized_destination is ScalarDatatype.INTEGER:
        return TypeOutcome.ACCEPT if normalized_source is ScalarDatatype.INTEGER else TypeOutcome.REJECT
    if normalized_destination is ScalarDatatype.REAL:
        if normalized_source is ScalarDatatype.REAL:
            return TypeOutcome.ACCEPT
        if normalized_source is ScalarDatatype.INTEGER:
            return TypeOutcome.CONVERT
        return TypeOutcome.REJECT
    if normalized_destination is ScalarDatatype.BOOLEAN:
        return TypeOutcome.ACCEPT if normalized_source is ScalarDatatype.BOOLEAN else TypeOutcome.REJECT
    if normalized_destination in {ScalarDatatype.DURATION, ScalarDatatype.TIME}:
        return TypeOutcome.REJECT
    if _is_string(normalized_destination):
        return TypeOutcome.REJECT
    # A record destination rejects the same resolved record identity and every
    # other source type.
    return TypeOutcome.REJECT


def comparison_operand_outcome(datatype: ScalarDatatype | str | None) -> TypeOutcome:
    """Every ordinary comparison operand must be numeric or unproven."""
    if datatype is None or _is_anytype(datatype):
        return TypeOutcome.UNPROVEN
    if _is_numeric(datatype):
        return TypeOutcome.ACCEPT
    return TypeOutcome.REJECT


def comparison_outcome(
    left: ScalarDatatype | str | None,
    right: ScalarDatatype | str | None,
) -> TypeOutcome:
    """Both operands of any ordinary comparison must be numeric."""
    left_outcome = comparison_operand_outcome(left)
    right_outcome = comparison_operand_outcome(right)
    if left_outcome is TypeOutcome.REJECT or right_outcome is TypeOutcome.REJECT:
        return TypeOutcome.REJECT
    if left_outcome is TypeOutcome.UNPROVEN or right_outcome is TypeOutcome.UNPROVEN:
        return TypeOutcome.UNPROVEN
    return TypeOutcome.ACCEPT


def conditional_outcome(
    branch_types: Sequence[ScalarDatatype | str | None],
) -> tuple[TypeOutcome, ScalarDatatype | None]:
    """Value-producing conditional expression branch table.

    Boolean branches produce Boolean. Numeric branches produce Integer or Real
    after Integer/Real promotion. Strings, records, temporal values, and mixed
    Boolean/numeric branches reject. An AnyType or unknown branch proves
    nothing and is left out of the decision.
    """
    known: list[ScalarDatatype | str] = []
    for datatype in branch_types:
        if datatype is None or _is_anytype(datatype):
            continue
        normalized = _normalize(datatype)
        if normalized is None:
            continue
        known.append(normalized)
    if not known:
        return TypeOutcome.UNPROVEN, None
    if all(_is_boolean(datatype) for datatype in known):
        return TypeOutcome.ACCEPT, ScalarDatatype.BOOLEAN
    if all(_is_numeric(datatype) for datatype in known):
        if any(_normalize(datatype) is ScalarDatatype.REAL for datatype in known):
            return TypeOutcome.ACCEPT, ScalarDatatype.REAL
        return TypeOutcome.ACCEPT, ScalarDatatype.INTEGER
    return TypeOutcome.REJECT, None


def mapped_variable_outcome(
    formal: ScalarDatatype | str | None,
    actual: ScalarDatatype | str | None,
) -> TypeOutcome:
    """Typed variable mapping table.

    Equal resolved types accept in both directions, and the native string
    families are value-compatible with one another.
    """
    if formal is None or actual is None:
        return TypeOutcome.UNPROVEN
    if _is_anytype(formal) or _is_anytype(actual):
        return TypeOutcome.UNPROVEN
    normalized_formal = _normalize(formal)
    normalized_actual = _normalize(actual)
    if normalized_formal is None or normalized_actual is None:
        return TypeOutcome.UNPROVEN
    if _same_type(normalized_formal, normalized_actual):
        return TypeOutcome.ACCEPT
    if _is_string(normalized_formal) and _is_string(normalized_actual):
        return TypeOutcome.ACCEPT
    return TypeOutcome.REJECT


def mapped_literal_outcome(
    formal: ScalarDatatype | str | None,
    literal_type: ScalarDatatype | str | None,
) -> TypeOutcome:
    """Mapped literal table: equal types or Integer literal to Real conversion."""
    if formal is None or literal_type is None:
        return TypeOutcome.UNPROVEN
    if _is_anytype(formal) or _is_anytype(literal_type):
        return TypeOutcome.UNPROVEN
    normalized_formal = _normalize(formal)
    normalized_literal = _normalize(literal_type)
    if normalized_formal is None or normalized_literal is None:
        return TypeOutcome.UNPROVEN
    if _same_type(normalized_formal, normalized_literal):
        return TypeOutcome.ACCEPT
    if normalized_formal is ScalarDatatype.REAL and normalized_literal is ScalarDatatype.INTEGER:
        return TypeOutcome.CONVERT
    if normalized_formal is ScalarDatatype.INTEGER and normalized_literal is ScalarDatatype.REAL:
        return TypeOutcome.REJECT
    return TypeOutcome.REJECT


def function_argument_outcome(
    formal: ScalarDatatype | str | None,
    actual: ScalarDatatype | str | None,
) -> TypeOutcome:
    """Function-argument table (builtin argument compatibility is separate)."""
    return mapped_variable_outcome(formal, actual)
