"""String value facts and the confirmed core string operation table.

A string value carries its stored text, its own one-based byte cursor, and its
byte capacity. Lengths and positions count stored CP1252 bytes: every character
that a stored string contains maps to one byte in that code page. The facts are
policy-free and independent of parsed expressions: each operation returns a
status effect and separate argument effects over :class:`StringValue` values.

Only core operations confirmed by the language facts live here. Unknown
conversions, mutable ``ConstString`` behavior, formatting edge cases, partial
conversions, and unconfirmed status values stay outside the table and unproven.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final, Literal

from sattline_parser.builtins.functions import BuiltinArgumentEffect, BuiltinDirection
from sattline_parser.grammar.constants import REAL_MAX
from sattline_parser.models.freeze import FrozenMapping
from sattline_parser.names import fold_identifier

__all__ = [
    "ASCII_MAX",
    "ASCII_MIN",
    "CORE_STRING_OPERATIONS",
    "NATIONAL_CASE_NATION_CODE_MAX",
    "NATIONAL_CASE_NATION_CODE_MIN",
    "NUMERIC_STRING_WIDTH_MAX",
    "NUMERIC_STRING_WIDTH_MIN",
    "STRING_CAPACITIES",
    "STRING_POSITION_LIMIT",
    "STRING_STATUS_INVALID",
    "STRING_STATUS_RANGE",
    "STRING_STATUS_SUCCESS",
    "STRING_STATUS_TRUNCATED",
    "StringArgumentEffect",
    "StringOperationArgument",
    "StringOperationKind",
    "StringOperationOutcome",
    "StringOperationSpec",
    "StringStatusEffect",
    "StringValue",
    "clear_string",
    "concatenate",
    "copy_string",
    "cp1252_byte_length",
    "cp1252_decode",
    "cp1252_encode",
    "cut_string",
    "equal_strings",
    "extract_string",
    "get_ascii",
    "get_string_operation",
    "get_string_pos",
    "insert_ascii",
    "insert_string",
    "integer_to_string",
    "max_string_length",
    "national_lowercase",
    "national_uppercase",
    "put_blanks",
    "real_to_string",
    "set_string_pos",
    "string_capacity",
    "string_length",
    "string_match",
    "string_to_integer",
    "string_to_real",
]

#: Confirmed status codes. Operation-specific codes that are not established
#: here are never invented.
STRING_STATUS_SUCCESS: Final[int] = 1
#: Common invalid argument or range error.
STRING_STATUS_INVALID: Final[int] = -70
STRING_STATUS_RANGE: Final[int] = -70
STRING_STATUS_TRUNCATED: Final[int] = -13

STRING_POSITION_LIMIT: Final[int] = 65000
STRING_POSITION_MIN: Final[int] = 1
ASCII_MIN: Final[int] = 0
ASCII_MAX: Final[int] = 255
NUMERIC_STRING_WIDTH_MIN: Final[int] = 0
NUMERIC_STRING_WIDTH_MAX: Final[int] = 255
NATIONAL_CASE_NATION_CODE_MIN: Final[int] = 0
NATIONAL_CASE_NATION_CODE_MAX: Final[int] = 255

#: Default capacities in bytes for the native string datatypes.
STRING_CAPACITIES: Final[FrozenMapping[str, int]] = FrozenMapping(
    {
        "String": 40,
        "IdentString": 10,
        "TagString": 30,
        "LineString": 80,
        "MaxString": 140,
    }
)
_CAPACITY_BY_FOLDED: Final[dict[str, int]] = {
    fold_identifier(name): capacity for name, capacity in STRING_CAPACITIES.items()
}

_SPACE = 0x20
_POSITION_ERROR = STRING_STATUS_INVALID
_TRUNCATED = STRING_STATUS_TRUNCATED
_UNSUPPORTED_CP1252_BYTES: Final[frozenset[int]] = frozenset({0x81, 0x8D, 0x8F, 0x90, 0x9D})


def cp1252_encode(text: str) -> bytes:
    """Encode stored string text to its counted single-byte CP1252 form."""
    return text.encode("cp1252")


def cp1252_decode(data: bytes) -> str:
    """Decode CP1252 stored bytes to text."""
    return data.decode("cp1252")


def cp1252_byte_length(text: str) -> int:
    """Count stored bytes, using CP1252 single-byte mappings."""
    return len(cp1252_encode(text))


def string_capacity(datatype: str) -> int | None:
    """Default capacity for a string datatype name, or ``None`` for non-strings."""
    return _CAPACITY_BY_FOLDED.get(fold_identifier(datatype))


def _max_cursor(capacity: int) -> int:
    return max(1, min(capacity + 1, STRING_POSITION_LIMIT))


@dataclass(frozen=True, slots=True)
class StringValue:
    """One string value with an independent cursor and byte capacity."""

    text: str = ""
    cursor: int = 1
    capacity: int = 40

    def __post_init__(self) -> None:
        if self.capacity < 0:
            raise ValueError("string capacity must not be negative")
        if cp1252_byte_length(self.text) > self.capacity:
            raise ValueError("stored string text exceeds its capacity")
        if not STRING_POSITION_MIN <= self.cursor <= _max_cursor(self.capacity):
            raise ValueError("string cursor is outside its valid range")

    @classmethod
    def for_datatype(
        cls,
        datatype: str,
        text: str = "",
        cursor: int = 1,
    ) -> StringValue:
        """Create a value using a native string datatype's default capacity."""
        capacity = string_capacity(datatype)
        if capacity is None:
            raise ValueError(f"{datatype!r} is not a native string datatype")
        return cls(text=text, cursor=cursor, capacity=capacity)

    @property
    def byte_length(self) -> int:
        """Stored byte length, counted in CP1252 bytes."""
        return cp1252_byte_length(self.text)

    @property
    def length(self) -> int:
        """Alias for the stored byte length."""
        return self.byte_length

    @property
    def max_position(self) -> int:
        """Highest cursor value this value accepts."""
        return _max_cursor(self.capacity)

    def encode(self) -> bytes:
        """Return the stored CP1252 bytes."""
        return cp1252_encode(self.text)

    def with_bytes(self, data: bytes, *, cursor: int) -> StringValue:
        """Build a value with replaced stored bytes and cursor."""
        return replace(self, text=cp1252_decode(data), cursor=cursor)


@dataclass(frozen=True, slots=True)
class StringArgumentEffect:
    """State effect on one string argument after an operation."""

    parameter: str
    value: StringValue


@dataclass(frozen=True, slots=True)
class StringStatusEffect:
    """Status code written to one status argument."""

    parameter: str
    code: int


@dataclass(frozen=True, slots=True)
class StringOperationOutcome:
    """Separate result, status effect, and argument effects of one operation.

    ``unsupported_ascii_code`` is ``None`` for normal operations and holds the
    requested byte value when an operation explicitly refuses a CP1252
    undefined byte. Such an outcome preserves its argument state unchanged and
    does not report success.
    """

    operation: str
    result: int | float | bool | None = None
    status: StringStatusEffect | None = None
    effects: tuple[StringArgumentEffect, ...] = ()
    unsupported_ascii_code: int | None = None

    @property
    def status_code(self) -> int | None:
        """Written status code, or ``None`` when the operation has no status."""
        return None if self.status is None else self.status.code

    @property
    def is_unsupported_ascii_byte(self) -> bool:
        """Whether this outcome explicitly refused an unsupported byte."""
        return self.unsupported_ascii_code is not None

    def state(self, parameter: str) -> StringValue | None:
        """Final state of a named string argument, if it was an argument."""
        key = fold_identifier(parameter)
        for effect in self.effects:
            if fold_identifier(effect.parameter) == key:
                return effect.value
        return None


class StringOperationKind(StrEnum):
    """Confirmed core string operation families."""

    POSITION_GET = "position_get"
    POSITION_SET = "position_set"
    LENGTH_GET = "length_get"
    CAPACITY_GET = "capacity_get"
    CLEAR = "clear"
    ASCII_READ = "ascii_read"
    ASCII_INSERT = "ascii_insert"
    BLANK_INSERT = "blank_insert"
    STRING_INSERT = "string_insert"
    CUT = "cut"
    EXTRACT = "extract"
    COPY = "copy"
    CONCATENATE = "concatenate"
    NUMERIC_TO_STRING = "numeric_to_string"
    STRING_TO_NUMERIC = "string_to_numeric"
    MATCH = "match"
    EQUAL = "equal"
    NATIONAL_CASE = "national_case"


@dataclass(frozen=True, slots=True)
class StringOperationArgument:
    """One documented argument of a core string operation."""

    name: str
    datatype: str
    direction: BuiltinDirection
    effects: tuple[BuiltinArgumentEffect, ...]


@dataclass(frozen=True, slots=True)
class StringOperationSpec:
    """Policy-free description of one confirmed core string operation."""

    name: str
    display_name: str
    operation: StringOperationKind
    kind: Literal["function", "procedure"]
    return_type: str | None
    arguments: tuple[StringOperationArgument, ...]
    statuses: tuple[int, ...]
    description: str
    status_parameter: str | None = None


def _arg(
    name: str,
    datatype: str,
    direction: BuiltinDirection,
    *effects: BuiltinArgumentEffect,
) -> StringOperationArgument:
    return StringOperationArgument(name=name, datatype=datatype, direction=direction, effects=effects)


def _outcome(
    operation: str,
    *,
    status_parameter: str | None = None,
    status: int = STRING_STATUS_SUCCESS,
    result: int | float | bool | None = None,
    effects: Sequence[tuple[str, StringValue]] = (),
    unsupported_ascii_code: int | None = None,
) -> StringOperationOutcome:
    status_effect = None if status_parameter is None else StringStatusEffect(parameter=status_parameter, code=status)
    argument_effects = tuple(StringArgumentEffect(parameter=name, value=value) for name, value in effects)
    return StringOperationOutcome(
        operation=operation,
        result=result,
        status=status_effect,
        effects=argument_effects,
        unsupported_ascii_code=unsupported_ascii_code,
    )


def _status_arg() -> StringOperationArgument:
    return _arg("Status", "Integer", "out", "writes_status")


def get_string_pos(string: StringValue) -> StringOperationOutcome:
    """Return the one-based cursor without changing it."""
    return _outcome("get_string_pos", result=string.cursor)


def set_string_pos(string: StringValue, position: int) -> StringOperationOutcome:
    """Set the cursor to 1..min(capacity + 1, 65000); failure preserves it."""
    if STRING_POSITION_MIN <= position <= min(string.capacity + 1, STRING_POSITION_LIMIT):
        new_value = replace(string, cursor=position)
        return _outcome(
            "set_string_pos",
            status_parameter="Status",
            effects=(("String", new_value),),
        )
    return _outcome(
        "set_string_pos",
        status_parameter="Status",
        status=_POSITION_ERROR,
        effects=(("String", string),),
    )


def string_length(string: StringValue) -> StringOperationOutcome:
    """Return the stored byte length without changing the cursor."""
    return _outcome("string_length", result=string.byte_length)


def max_string_length(string: StringValue) -> StringOperationOutcome:
    """Return the byte capacity without changing the cursor."""
    return _outcome("max_string_length", result=string.capacity)


def clear_string(string: StringValue) -> StringOperationOutcome:
    """Clear the text and reset the cursor to 1, keeping the capacity."""
    cleared = StringValue(text="", cursor=1, capacity=string.capacity)
    return _outcome("clear_string", effects=(("String", cleared),))


def _advance_ascii_cursor(string: StringValue) -> int:
    return min(string.cursor + 1, string.max_position)


def get_ascii(string: StringValue) -> StringOperationOutcome:
    """Read the byte at the cursor; out of range returns space and an error."""
    data = string.encode()
    if 1 <= string.cursor <= string.capacity:
        value = data[string.cursor - 1] if string.cursor - 1 < len(data) else _SPACE
        next_cursor = string.cursor + 1 if string.cursor < string.capacity else string.cursor
        updated = replace(string, cursor=next_cursor)
        return _outcome(
            "get_ascii",
            status_parameter="Status",
            result=value,
            effects=(("Str", updated),),
        )
    return _outcome(
        "get_ascii",
        status_parameter="Status",
        status=_POSITION_ERROR,
        result=_SPACE,
        effects=(("Str", string),),
    )


def insert_ascii(string: StringValue, ascii_code: int) -> StringOperationOutcome:
    """Insert one byte at the cursor, shifting or space-padding as needed."""
    if not ASCII_MIN <= ascii_code <= ASCII_MAX:
        updated = replace(string, cursor=_advance_ascii_cursor(string))
        return _outcome(
            "insert_ascii",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("Str", updated),),
        )
    if ascii_code in _UNSUPPORTED_CP1252_BYTES:
        return _outcome(
            "insert_ascii",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("Str", string),),
            unsupported_ascii_code=ascii_code,
        )
    if string.cursor > string.capacity:
        return _outcome(
            "insert_ascii",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("Str", string),),
        )
    data = string.encode()
    position = string.cursor - 1
    prefix = data[:position].ljust(position, b" ")
    tail = data[position:]
    candidate = prefix + bytes((ascii_code,)) + tail
    next_cursor = min(string.cursor + 1, max(1, string.capacity))
    if len(candidate) > string.capacity:
        updated = StringValue(
            text=cp1252_decode(candidate[: string.capacity]),
            cursor=next_cursor,
            capacity=string.capacity,
        )
        return _outcome(
            "insert_ascii",
            status_parameter="Status",
            status=_TRUNCATED,
            effects=(("Str", updated),),
        )
    updated = StringValue(
        text=cp1252_decode(candidate),
        cursor=next_cursor,
        capacity=string.capacity,
    )
    return _outcome(
        "insert_ascii",
        status_parameter="Status",
        effects=(("Str", updated),),
    )


def put_blanks(string: StringValue, number_of_spaces: int) -> StringOperationOutcome:
    """Insert spaces at the cursor; negative or overflow rejects before edit."""
    if number_of_spaces < 0:
        return _outcome(
            "put_blanks",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", string),),
        )
    data = string.encode()
    position = string.cursor - 1
    prefix = data[:position].ljust(position, b" ")
    tail = data[position:]
    candidate = prefix + b" " * number_of_spaces + tail
    if len(candidate) > string.capacity:
        return _outcome(
            "put_blanks",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", string),),
        )
    next_cursor = string.cursor + number_of_spaces
    updated = StringValue(
        text=cp1252_decode(candidate),
        cursor=next_cursor,
        capacity=string.capacity,
    )
    return _outcome(
        "put_blanks",
        status_parameter="Status",
        effects=(("String", updated),),
    )


def insert_string(
    string: StringValue,
    string2: StringValue,
    length: int,
) -> StringOperationOutcome:
    """Insert from source position 1; success advances, truncation keeps position."""
    if length < 0:
        return _outcome(
            "insert_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", string),),
        )
    source = string2.encode()[:length]
    data = string.encode()
    position = string.cursor - 1
    prefix = data[:position].ljust(position, b" ")
    tail = data[position:]
    candidate = prefix + source + tail
    if len(candidate) > string.capacity:
        updated = StringValue(
            text=cp1252_decode(candidate[: string.capacity]),
            cursor=string.cursor,
            capacity=string.capacity,
        )
        return _outcome(
            "insert_string",
            status_parameter="Status",
            status=_TRUNCATED,
            effects=(("String", updated),),
        )
    next_cursor = min(string.cursor + len(source), _max_cursor(string.capacity))
    updated = StringValue(
        text=cp1252_decode(candidate),
        cursor=next_cursor,
        capacity=string.capacity,
    )
    return _outcome(
        "insert_string",
        status_parameter="Status",
        effects=(("String", updated),),
    )


def cut_string(string: StringValue, length: int) -> StringOperationOutcome:
    """Remove bytes from the cursor and keep the cut position."""
    if length < 0:
        return _outcome(
            "cut_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", string),),
        )
    data = string.encode()
    position = string.cursor - 1
    available = max(0, len(data) - position)
    if length > available:
        return _outcome(
            "cut_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", string),),
        )
    updated = StringValue(
        text=cp1252_decode(data[:position] + data[position + length :]),
        cursor=string.cursor,
        capacity=string.capacity,
    )
    return _outcome(
        "cut_string",
        status_parameter="Status",
        effects=(("String", updated),),
    )


def extract_string(
    destination: StringValue,
    source: StringValue,
    length: int,
) -> StringOperationOutcome:
    """Extract from the source cursor, replacing destination and resetting it."""
    if length < 0 or length > destination.capacity:
        return _outcome(
            "extract_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", destination),),
        )
    data = source.encode()
    position = source.cursor - 1
    remaining = max(0, len(data) - position)
    if length > remaining:
        return _outcome(
            "extract_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", destination),),
        )
    extracted = StringValue(
        text=cp1252_decode(data[position : position + length]),
        cursor=1,
        capacity=destination.capacity,
    )
    return _outcome(
        "extract_string",
        status_parameter="Status",
        effects=(("String", extracted),),
    )


def copy_string(source: StringValue, destination: StringValue) -> StringOperationOutcome:
    """Copy from source position 1 and reset destination; overflow truncates."""
    data = source.encode()
    status = STRING_STATUS_SUCCESS if len(data) <= destination.capacity else _TRUNCATED
    copied = StringValue(
        text=cp1252_decode(data[: destination.capacity]),
        cursor=1,
        capacity=destination.capacity,
    )
    return _outcome(
        "copy_string",
        status_parameter="Status",
        status=status,
        effects=(("Destination", copied),),
    )


def concatenate(
    string1: StringValue,
    string2: StringValue,
    result: StringValue,
) -> StringOperationOutcome:
    """Read both sources from cursors and write at the result cursor."""
    first = string1.encode()[max(0, string1.cursor - 1) :]
    second = string2.encode()[max(0, string2.cursor - 1) :]
    combined = first + second
    data = result.encode()
    position = result.cursor - 1
    prefix = data[:position].ljust(position, b" ")
    candidate = prefix + combined
    status = STRING_STATUS_SUCCESS if len(candidate) <= result.capacity else _TRUNCATED
    stored = candidate[: result.capacity]
    updated = StringValue(
        text=cp1252_decode(stored),
        cursor=len(stored) + 1,
        capacity=result.capacity,
    )
    return _outcome(
        "concatenate",
        status_parameter="Status",
        status=status,
        effects=(("Result", updated),),
    )


def _write_numeric_string(
    operation: str,
    destination: StringValue,
    formatted: str,
) -> StringOperationOutcome:
    payload = cp1252_encode(formatted)
    data = destination.encode()
    position = destination.cursor - 1
    prefix = data[:position].ljust(position, b" ")
    tail = data[position:]
    candidate = prefix + payload + tail
    if len(candidate) > destination.capacity:
        return _outcome(
            operation,
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", destination),),
        )
    updated = StringValue(
        text=cp1252_decode(candidate),
        cursor=min(destination.cursor + len(payload), _max_cursor(destination.capacity)),
        capacity=destination.capacity,
    )
    return _outcome(
        operation,
        status_parameter="Status",
        effects=(("String", updated),),
    )


def integer_to_string(destination: StringValue, value: int, width: int) -> StringOperationOutcome:
    """Format an integer at the cursor; width is a minimum and zero unpadded."""
    if not NUMERIC_STRING_WIDTH_MIN <= width <= NUMERIC_STRING_WIDTH_MAX:
        return _outcome(
            "integer_to_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", destination),),
        )
    digits = str(value)
    formatted = digits if width == 0 else digits.rjust(width, " ")
    return _write_numeric_string("integer_to_string", destination, formatted)


def real_to_string(
    destination: StringValue,
    value: float,
    width: int,
    fraction: int,
) -> StringOperationOutcome:
    """Format a real at the cursor with a minimum width; zero is unpadded.

    ``fraction`` is the documented fourth argument. Its decimal formatting
    semantics are not part of the confirmed operation facts, so it is accepted
    for signature parity without inventing rounding behavior.
    """
    del fraction
    if not NUMERIC_STRING_WIDTH_MIN <= width <= NUMERIC_STRING_WIDTH_MAX:
        return _outcome(
            "real_to_string",
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("String", destination),),
        )
    digits = str(value)
    formatted = digits if width == 0 else digits.rjust(width, " ")
    return _write_numeric_string("real_to_string", destination, formatted)


def _numeric_prefix(text: str, *, real: bool) -> tuple[str, int | float] | None:
    pattern = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?" if real else r"[+-]?\d+"
    match = re.match(pattern, text)
    if match is None:
        return None
    written = match.group(0)
    if real:
        mantissa = written.split("e", 1)[0].split("E", 1)[0]
        significant = mantissa.lstrip("+-").replace(".", "").lstrip("0")
        if len(significant) > 400:
            return None
        real_number = float(written)
        if not math.isfinite(real_number) or abs(real_number) > REAL_MAX:
            return None
        return written, real_number
    digits = written.lstrip("+-").lstrip("0") or "0"
    if len(digits) > 10:
        return None
    integer_number = int(written)
    if not -2147483648 <= integer_number <= 2147483647:
        return None
    return written, integer_number


def string_to_integer(string: StringValue) -> StringOperationOutcome:
    """Read an integer at the cursor and commit the cursor on success."""
    data = string.encode()
    position = string.cursor - 1
    remaining = data[position:] if position < len(data) else b""
    parsed = _numeric_prefix(cp1252_decode(remaining), real=False)
    if parsed is None:
        return _outcome(
            "string_to_integer",
            status_parameter="Status",
            status=_POSITION_ERROR,
            result=0,
            effects=(("String", string),),
        )
    written, number = parsed
    next_cursor = min(string.cursor + len(cp1252_encode(written)), _max_cursor(string.capacity))
    updated = replace(string, cursor=next_cursor)
    return _outcome(
        "string_to_integer",
        status_parameter="Status",
        result=number,
        effects=(("String", updated),),
    )


def string_to_real(string: StringValue) -> StringOperationOutcome:
    """Read a real at the cursor and commit the cursor on success."""
    data = string.encode()
    position = string.cursor - 1
    remaining = data[position:] if position < len(data) else b""
    parsed = _numeric_prefix(cp1252_decode(remaining), real=True)
    if parsed is None:
        return _outcome(
            "string_to_real",
            status_parameter="Status",
            status=_POSITION_ERROR,
            result=0.0,
            effects=(("String", string),),
        )
    written, number = parsed
    next_cursor = min(string.cursor + len(cp1252_encode(written)), _max_cursor(string.capacity))
    updated = replace(string, cursor=next_cursor)
    return _outcome(
        "string_to_real",
        status_parameter="Status",
        result=number,
        effects=(("String", updated),),
    )


def _fold_case_cp1252(text: str) -> str:
    return fold_identifier(text)


def _lower_case_cp1252(text: str) -> str:
    lowered: list[str] = []
    for char in text:
        byte = char.encode("cp1252")[0]
        if 0x41 <= byte <= 0x5A:
            mapped = byte + 0x20
        elif byte in (0x8A, 0x8C, 0x9F):
            mapped = {0x8A: 0x9A, 0x8C: 0x9C, 0x9F: 0xFF}[byte]
        elif 0xC0 <= byte <= 0xD6 or 0xD8 <= byte <= 0xDE:
            mapped = byte + 0x20
        else:
            mapped = byte
        lowered.append(bytes((mapped,)).decode("cp1252"))
    return "".join(lowered)


def _wildcard_match_end(pattern: str, text: str) -> int | None:
    """Earliest-ending match end of a ``*`` wildcard pattern in *text*, or None.

    ``*`` matches any run of characters. The search uses a linear-state
    transition per pattern character rather than a regex, so a pattern with many
    stars cannot trigger exponential backtracking.
    """
    for start in range(len(text) + 1):
        positions = {start}
        for token in pattern:
            if token == "*":  # nosec B105 - wildcard syntax, not a credential
                first = min(positions)
                positions = set(range(first, len(text) + 1))
                continue
            positions = {position + 1 for position in positions if position < len(text) and text[position] == token}
            if not positions:
                break
        if positions:
            return max(positions)
    return None


def string_match(
    pattern: StringValue,
    searchstring: StringValue,
    case_sensitive: bool,
) -> StringOperationOutcome:
    """Match a ``*`` pattern against search text read from its cursor."""
    if pattern.byte_length > 140 or searchstring.byte_length > 140:
        return _outcome(
            "string_match",
            status_parameter="Status",
            status=_POSITION_ERROR,
            result=False,
            effects=(("Searchstring", searchstring),),
        )
    search_data = searchstring.encode()
    search_position = searchstring.cursor - 1
    remaining = cp1252_decode(search_data[search_position:]) if search_position < len(search_data) else ""
    pattern_text = cp1252_encode(pattern.text).decode("cp1252")
    haystack = remaining if case_sensitive else _fold_case_cp1252(remaining)
    needle = pattern_text if case_sensitive else _fold_case_cp1252(pattern_text)
    match_end = _wildcard_match_end(needle, haystack)
    if match_end is None:
        return _outcome(
            "string_match",
            status_parameter="Status",
            result=False,
            effects=(("Searchstring", searchstring),),
        )
    consumed = len(cp1252_encode(remaining[:match_end]))
    next_cursor = min(searchstring.cursor + consumed, _max_cursor(searchstring.capacity))
    updated = replace(searchstring, cursor=next_cursor)
    return _outcome(
        "string_match",
        status_parameter="Status",
        result=True,
        effects=(("Searchstring", updated),),
    )


def equal_strings(
    string1: StringValue,
    string2: StringValue,
    case_sensitive: bool,
) -> StringOperationOutcome:
    """Compare full byte contents, optionally case-insensitively, preserving cursors."""
    left = string1.encode()
    right = string2.encode()
    equal = left == right if case_sensitive else _lower_case_cp1252(string1.text) == _lower_case_cp1252(string2.text)
    return _outcome("equal_strings", result=equal)


def _national_case(
    operation: str,
    source: StringValue,
    destination: StringValue,
    nation_code: int,
    *,
    upper: bool,
) -> StringOperationOutcome:
    if not NATIONAL_CASE_NATION_CODE_MIN <= nation_code <= NATIONAL_CASE_NATION_CODE_MAX:
        return _outcome(
            operation,
            status_parameter="Status",
            status=_POSITION_ERROR,
            effects=(("DestinationString", destination),),
        )
    data = source.encode()
    position = source.cursor - 1
    suffix = cp1252_decode(data[position:]) if position < len(data) else ""
    converted_text = _fold_case_cp1252(suffix) if upper else _lower_case_cp1252(suffix)
    converted = cp1252_encode(converted_text)
    status = STRING_STATUS_SUCCESS if len(converted) <= destination.capacity else _TRUNCATED
    stored = converted[: destination.capacity]
    clamped_cursor = max(1, min(source.cursor, len(stored)))
    updated = StringValue(
        text=cp1252_decode(stored),
        cursor=clamped_cursor,
        capacity=destination.capacity,
    )
    return _outcome(
        operation,
        status_parameter="Status",
        status=status,
        effects=(("DestinationString", updated),),
    )


def national_lowercase(
    source: StringValue,
    destination: StringValue,
    nation_code: int,
) -> StringOperationOutcome:
    """Convert a source suffix to lower case; destination cursor clamps."""
    return _national_case(
        "national_lowercase",
        source,
        destination,
        nation_code,
        upper=False,
    )


def national_uppercase(
    source: StringValue,
    destination: StringValue,
    nation_code: int,
) -> StringOperationOutcome:
    """Convert a source suffix to upper case; destination cursor clamps."""
    return _national_case(
        "national_uppercase",
        source,
        destination,
        nation_code,
        upper=True,
    )


def _operation(
    name: str,
    display_name: str,
    operation: StringOperationKind,
    kind: Literal["function", "procedure"],
    return_type: str | None,
    arguments: tuple[StringOperationArgument, ...],
    statuses: tuple[int, ...],
    description: str,
    status_parameter: str | None = None,
) -> StringOperationSpec:
    return StringOperationSpec(
        name=name,
        display_name=display_name,
        operation=operation,
        kind=kind,
        return_type=return_type,
        arguments=arguments,
        statuses=statuses,
        description=description,
        status_parameter=status_parameter,
    )


_STRING_INPUT = _arg("String", "String", "in var", "reads_value")

_OPERATION_LIST: tuple[StringOperationSpec, ...] = (
    _operation(
        "getstringpos",
        "GetStringPos",
        StringOperationKind.POSITION_GET,
        "function",
        "Integer",
        (_arg("String", "String", "inout", "reads_cursor"),),
        (),
        "Return the one-based cursor and preserve it.",
    ),
    _operation(
        "setstringpos",
        "SetStringPos",
        StringOperationKind.POSITION_SET,
        "procedure",
        None,
        (
            _arg("String", "String", "inout", "reads_cursor", "writes_cursor"),
            _arg("Position", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Set the cursor to 1..min(capacity + 1, 65000) without padding; failure preserves it.",
        "Status",
    ),
    _operation(
        "stringlength",
        "StringLength",
        StringOperationKind.LENGTH_GET,
        "function",
        "Integer",
        (_STRING_INPUT,),
        (),
        "Return stored byte length; preserve cursor and take no status argument.",
    ),
    _operation(
        "maxstringlength",
        "MaxStringLength",
        StringOperationKind.CAPACITY_GET,
        "function",
        "Integer",
        (_STRING_INPUT,),
        (),
        "Return the byte capacity; preserve cursor and take no status argument.",
    ),
    _operation(
        "clearstring",
        "ClearString",
        StringOperationKind.CLEAR,
        "procedure",
        None,
        (_arg("String", "String", "out", "writes_value", "writes_cursor"),),
        (),
        "Clear the text, reset the cursor to 1, and keep the capacity.",
    ),
    _operation(
        "getascii",
        "GetASCII",
        StringOperationKind.ASCII_READ,
        "function",
        "Integer",
        (
            _arg("Str", "String", "in var", "reads_value", "reads_cursor", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Read the byte at the cursor and advance except at capacity; out of range returns space and error.",
        "Status",
    ),
    _operation(
        "insertascii",
        "InsertASCII",
        StringOperationKind.ASCII_INSERT,
        "procedure",
        None,
        (
            _arg("ASCII", "Integer", "in", "reads_value"),
            _arg("Str", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED, STRING_STATUS_INVALID),
        "Insert byte 0..255, shifting or padding; an error advances the cursor while text stays unchanged.",
        "Status",
    ),
    _operation(
        "putblanks",
        "PutBlanks",
        StringOperationKind.BLANK_INSERT,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _arg("NumberOfSpaces", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Insert spaces; negative or overflow fails before edit, success advances, zero count can pad to cursor.",
        "Status",
    ),
    _operation(
        "insertstring",
        "InsertString",
        StringOperationKind.STRING_INSERT,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _arg("String2", "String", "in var", "reads_value"),
            _arg("Length", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED, STRING_STATUS_INVALID),
        "Insert from source position 1, preserve source cursor, advance destination, truncation can keep position.",
        "Status",
    ),
    _operation(
        "cutstring",
        "CutString",
        StringOperationKind.CUT,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _arg("Length", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Remove from the cursor and shift the tail; keep the cut position, zero count at end succeeds.",
        "Status",
    ),
    _operation(
        "extractstring",
        "ExtractString",
        StringOperationKind.EXTRACT,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "writes_value", "writes_cursor"),
            _arg("String2", "String", "in var", "reads_value", "reads_cursor"),
            _arg("Length", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Extract from source cursor, preserve source cursor, replace destination and reset it; failure leaves it.",
        "Status",
    ),
    _operation(
        "copystring",
        "CopyString",
        StringOperationKind.COPY,
        "procedure",
        None,
        (
            _arg("Source", "String", "in", "reads_value"),
            _arg("Destination", "String", "out", "writes_value", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED),
        "Copy from position 1 and reset destination; fit succeeds, overflow keeps a prefix with truncation.",
        "Status",
    ),
    _operation(
        "copystringnosort",
        "CopyStringNoSort",
        StringOperationKind.COPY,
        "procedure",
        None,
        (
            _arg("Source", "String", "in var", "reads_value"),
            _arg("Destination", "String", "out", "writes_value", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED),
        "Copy from position 1 and reset destination; fit succeeds, overflow keeps a prefix with truncation.",
        "Status",
    ),
    _operation(
        "concatenate",
        "Concatenate",
        StringOperationKind.CONCATENATE,
        "procedure",
        None,
        (
            _arg("String1", "String", "in var", "reads_value", "reads_cursor"),
            _arg("String2", "String", "in var", "reads_value", "reads_cursor"),
            _arg("Result", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED),
        "Read both sources from cursors, write at result cursor with space prefix, end cursor after text.",
        "Status",
    ),
    _operation(
        "integertostring",
        "IntegerToString",
        StringOperationKind.NUMERIC_TO_STRING,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _arg("Value", "Integer", "in", "reads_value"),
            _arg("Width", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Width is a minimum, zero allows unpadded text, cursor advances by formatted width, width bounds are known.",
        "Status",
    ),
    _operation(
        "realtostring",
        "RealToString",
        StringOperationKind.NUMERIC_TO_STRING,
        "procedure",
        None,
        (
            _arg("String", "String", "out", "reads_value", "writes_value", "reads_cursor", "writes_cursor"),
            _arg("Value", "Real", "in", "reads_value"),
            _arg("Width", "Integer", "in", "reads_value"),
            _arg("Fraction", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Width is a minimum, zero allows unpadded text, cursor advances by formatted width, width bounds are known.",
        "Status",
    ),
    _operation(
        "stringtointeger",
        "StringToInteger",
        StringOperationKind.STRING_TO_NUMERIC,
        "function",
        "Integer",
        (
            _arg("String", "String", "in var", "reads_value", "reads_cursor", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Read at cursor and commit on success; failure preserves cursor and known overflow is an error.",
        "Status",
    ),
    _operation(
        "stringtoreal",
        "StringToReal",
        StringOperationKind.STRING_TO_NUMERIC,
        "function",
        "Real",
        (
            _arg("String", "String", "in var", "reads_value", "reads_cursor", "writes_cursor"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Read at cursor and commit on success; failure preserves cursor and known overflow is an error.",
        "Status",
    ),
    _operation(
        "stringmatch",
        "StringMatch",
        StringOperationKind.MATCH,
        "function",
        "Boolean",
        (
            _arg("Pattern", "String", "in var", "reads_value"),
            _arg("Searchstring", "String", "in var", "reads_value", "reads_cursor", "writes_cursor"),
            _arg("CaseSensitive", "Boolean", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_INVALID),
        "Pattern supports '*', search reads from cursor and updates on match; known size rejection is an error.",
        "Status",
    ),
    _operation(
        "equalstrings",
        "EqualString",
        StringOperationKind.EQUAL,
        "function",
        "Boolean",
        (
            _arg("String1", "String", "in", "reads_value"),
            _arg("String2", "String", "in", "reads_value"),
            _arg("CaseSensitive", "Boolean", "in", "reads_value"),
        ),
        (),
        "Compare full byte length and optional case folding; preserve cursors.",
    ),
    _operation(
        "nationallowercase",
        "NationalLowerCase",
        StringOperationKind.NATIONAL_CASE,
        "procedure",
        None,
        (
            _arg("SourceString", "String", "in var", "reads_value", "reads_cursor"),
            _arg("DestinationString", "String", "out", "writes_value", "writes_cursor"),
            _arg("NationCode", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED, STRING_STATUS_INVALID),
        "Convert source lower case; destination cursor clamps source position, nation code and size are checked.",
        "Status",
    ),
    _operation(
        "nationaluppercase",
        "NationalUpperCase",
        StringOperationKind.NATIONAL_CASE,
        "procedure",
        None,
        (
            _arg("SourceString", "String", "in var", "reads_value", "reads_cursor"),
            _arg("DestinationString", "String", "out", "writes_value", "writes_cursor"),
            _arg("NationCode", "Integer", "in", "reads_value"),
            _status_arg(),
        ),
        (STRING_STATUS_SUCCESS, STRING_STATUS_TRUNCATED, STRING_STATUS_INVALID),
        "Convert source upper case; destination cursor clamps source position, nation code and size are checked.",
        "Status",
    ),
)

CORE_STRING_OPERATIONS: Final[tuple[StringOperationSpec, ...]] = _OPERATION_LIST
_OPERATIONS_BY_NAME: Final[Mapping[str, StringOperationSpec]] = FrozenMapping(
    {fold_identifier(spec.name): spec for spec in CORE_STRING_OPERATIONS}
)
_ALIASES: Final[dict[str, str]] = {fold_identifier("EqualString"): "equalstrings"}


def get_string_operation(name: str) -> StringOperationSpec | None:
    """Return the confirmed core operation for a builtin name, or ``None``."""
    key = fold_identifier(name)
    canonical = _ALIASES.get(key, key)
    return _OPERATIONS_BY_NAME.get(fold_identifier(canonical))
