"""Language facts about SattLine builtins.

This package owns the documented builtin function signatures, the confirmed
string value facts, and the builtin record field specifications. It carries no
validation policy: consumers decide what to do with a signature or a field
list.
"""

from __future__ import annotations

from .functions import (
    BUILTIN_ALIASES,
    BUILTIN_FUNCTIONS,
    CATALOGUE_AVAILABILITY,
    CATALOGUE_META,
    BuiltinAvailability,
    BuiltinFunction,
    BuiltinNameResolution,
    BuiltinNameStatus,
    BuiltinParameter,
    BuiltinReturnRule,
    classify_builtin_call,
    get_function_signature,
    is_builtin_function,
)
from .records import (
    BUILTIN_DECLARED_DATATYPE_NAMES,
    BUILTIN_RECORD_SPECS,
    FIELDLESS_BUILTIN_RECORD_NAMES,
    OPAQUE_BUILTIN_RECORD_NAMES,
    BuiltinFieldSpec,
)
from .strings import (
    CORE_STRING_OPERATIONS,
    STRING_CAPACITIES,
    STRING_STATUS_INVALID,
    STRING_STATUS_RANGE,
    STRING_STATUS_SUCCESS,
    STRING_STATUS_TRUNCATED,
    StringArgumentEffect,
    StringOperationArgument,
    StringOperationKind,
    StringOperationOutcome,
    StringOperationSpec,
    StringStatusEffect,
    StringValue,
    get_string_operation,
    string_capacity,
)

__all__ = [
    "BUILTIN_ALIASES",
    "BUILTIN_DECLARED_DATATYPE_NAMES",
    "BUILTIN_FUNCTIONS",
    "BUILTIN_RECORD_SPECS",
    "CATALOGUE_AVAILABILITY",
    "CATALOGUE_META",
    "CORE_STRING_OPERATIONS",
    "FIELDLESS_BUILTIN_RECORD_NAMES",
    "OPAQUE_BUILTIN_RECORD_NAMES",
    "STRING_CAPACITIES",
    "STRING_STATUS_INVALID",
    "STRING_STATUS_RANGE",
    "STRING_STATUS_SUCCESS",
    "STRING_STATUS_TRUNCATED",
    "BuiltinAvailability",
    "BuiltinFieldSpec",
    "BuiltinFunction",
    "BuiltinNameResolution",
    "BuiltinNameStatus",
    "BuiltinParameter",
    "BuiltinReturnRule",
    "StringArgumentEffect",
    "StringOperationArgument",
    "StringOperationKind",
    "StringOperationOutcome",
    "StringOperationSpec",
    "StringStatusEffect",
    "StringValue",
    "classify_builtin_call",
    "get_function_signature",
    "get_string_operation",
    "is_builtin_function",
    "string_capacity",
]
