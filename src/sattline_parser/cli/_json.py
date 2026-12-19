"""JSON helpers: a versioned document envelope over the public serializer."""

from __future__ import annotations

import sys
from io import StringIO
from typing import Protocol

from sattline_parser.serialization import to_jsonable, write_json

from ._metadata import SCHEMA_PREFIX

__all__ = ["SCHEMA_PREFIX", "dumps", "to_jsonable", "write_document"]


class _TextStream(Protocol):
    """A text stream that accepts encoded JSON output."""

    def write(self, text: str, /) -> int: ...


def dumps(payload: object, *, compact: bool = False) -> str:
    """Serialise a payload; ``compact`` emits one line.

    The encoder streams directly from the model or payload into JSON text, so
    it does not build the intermediate ``to_jsonable`` tree first.
    """
    buffer = StringIO()
    write_json(payload, buffer, compact=compact, ensure_ascii=True, allow_nan=False)
    return buffer.getvalue()


def write_document(
    payload: object,
    *,
    compact: bool = False,
    depth: int | None = None,
    stream: _TextStream | None = None,
) -> None:
    """Write one JSON document and its newline directly to *stream* (or stdout)."""
    target: _TextStream = sys.stdout if stream is None else stream
    write_json(payload, target, depth=depth, compact=compact, ensure_ascii=True, allow_nan=False)
    target.write("\n")
