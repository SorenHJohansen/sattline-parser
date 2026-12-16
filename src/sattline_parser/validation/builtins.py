"""Builtin function and datatype tables used by the strict validation pass.

The signatures live in :mod:`sattline_parser.builtins`; this module adapts them
to the validator's arity and parameter view and keeps the datatype-name typo
helper. The adaptation is cached, so a call site asks once per signature rather
than rebuilding the view on every checked call.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from typing import Final

from sattline_parser.builtins.functions import (
    BuiltinFunction as _BuiltinFunction,
)
from sattline_parser.builtins.functions import (
    BuiltinParameter,
    BuiltinReturnRule,
    get_function_signature,
)
from sattline_parser.builtins.records import BUILTIN_DECLARED_DATATYPE_NAMES
from sattline_parser.models.ast_model import ScalarDatatype
from sattline_parser.names import fold_identifier
from sattline_parser.validation.typing import suggest_datatype_name

#: Canonical names of the primitive datatypes. ``Variable`` normalises recognised
#: names to ``ScalarDatatype`` at init; a near miss of any declared builtin name,
#: including a builtin record or system datatype, is still a typo candidate when
#: the name is not an exact match.
BUILTIN_DATATYPE_NAMES: Final[frozenset[str]] = frozenset(member.value for member in ScalarDatatype)


@dataclass(frozen=True, slots=True)
class BuiltinFunction:
    """Validator view of a documented builtin call.

    ``min_args`` / ``max_args`` bound the accepted argument count and
    ``parameters`` carries the documented direction and datatype for the
    argument-type rule. Both bounds are ``None`` when the documented arity is
    unknown, so a call is not rejected for a count the catalogue never recorded.
    A typed entry's lower bound is its leading required count; an untyped entry
    that records an arity pins both bounds to it. A written position is derived
    from the parameter direction, so the view carries no second copy of that
    fact.
    """

    name: str
    min_args: int | None
    max_args: int | None
    parameters: tuple[BuiltinParameter, ...] = ()
    kind: str = "function"
    return_type: str | None = None
    return_rules: tuple[BuiltinReturnRule, ...] = ()

    def resolve_return_type(self, argument_types: Sequence[object]) -> str | None:
        """Resolve a function result from argument datatypes."""
        if not self.return_rules:
            return self.return_type
        for rule in self.return_rules:
            index = rule.argument - 1
            if index >= len(argument_types):
                continue
            actual = argument_types[index]
            if actual is None:
                continue
            raw = actual.value if isinstance(actual, ScalarDatatype) else actual
            if fold_identifier(str(raw)) == fold_identifier(rule.datatype):
                return rule.return_type
        return None


@cache
def _adapt(signature: _BuiltinFunction) -> BuiltinFunction:
    arity = signature.arity
    if arity is None:
        min_args: int | None = None
        max_args: int | None = None
    elif signature.typed:
        required_args = 0
        for parameter in signature.parameters:
            if parameter.optional:
                break
            required_args += 1
        min_args = required_args
        max_args = arity
    else:
        # An untyped entry records only the count, with no per-argument
        # directions, so every documented argument is required.
        min_args = arity
        max_args = arity
    return BuiltinFunction(
        name=signature.name,
        min_args=min_args,
        max_args=max_args,
        parameters=signature.parameters,
        kind=signature.kind,
        return_type=signature.return_type,
        return_rules=signature.return_rules,
    )


_SCALAR_DATATYPE_NAMES: Final[tuple[str, ...]] = tuple(sorted(BUILTIN_DATATYPE_NAMES))
_RECORD_DATATYPE_NAMES: Final[tuple[str, ...]] = tuple(
    sorted(name for name in BUILTIN_DECLARED_DATATYPE_NAMES if name not in BUILTIN_DATATYPE_NAMES)
)


def builtin_function_signature(name: str) -> BuiltinFunction | None:
    """Return the validator signature for ``name``, including documented aliases."""
    signature = get_function_signature(name)
    return None if signature is None else _adapt(signature)


def builtin_datatype_typo(datatype: str) -> str | None:
    """Return the built-in datatype name a custom datatype string seems to misspell.

    Only fires for names that are not exact matches (exact matches return early
    in the declaration check). Scalars keep the two-edit bound; builtin record
    and system names are longer and are only suggested within one edit, so a
    short custom record name is not reported as a typo of an unrelated long
    builtin record.
    """
    scalar = suggest_datatype_name(datatype, _SCALAR_DATATYPE_NAMES)
    if scalar is not None:
        return scalar
    return suggest_datatype_name(datatype, _RECORD_DATATYPE_NAMES, max_distance=1)


__all__ = [
    "BUILTIN_DATATYPE_NAMES",
    "BuiltinFunction",
    "builtin_datatype_typo",
    "builtin_function_signature",
]
