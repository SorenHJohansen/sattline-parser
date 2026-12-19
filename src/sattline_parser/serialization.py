"""Serialise the AST and the project model as JSON-friendly data.

``to_jsonable`` turns a :class:`~sattline_parser.ast.BasePicture`, a program, a
diagnostic, or any other model value into plain Python values that
:func:`json.dumps` accepts. ``to_json`` does the JSON encoding in one step. The
conversion is structural. Nested modules expand under ``submodules``. The
ordered sections refer to those children by index instead of repeating them.

The output is a data view, not a supported file format. Field names follow the
model and change with it; the documented JSON schemas under ``docs/cli.md`` are
the stable contract for the CLI, not this module.

Traversal stops at a ``depth`` limit. A composite value at the limit is replaced
by a placeholder such as ``"<ModuleDef>"`` or ``"<12 items>"`` instead of
disappearing, so a truncated payload still shows what was there. Leaves never
count as a level and are emitted in full at any depth: scalars, enum members
(always their plain value, including ``StrEnum``/``IntEnum``), source spans,
paths, and byte strings. The default is unlimited, which is what a consumer that
wants the whole tree should use.
"""

from __future__ import annotations

import json

from ._json_data import to_jsonable
from ._json_data import write_json as write_json

__all__ = ["to_json", "to_jsonable"]


def to_json(value: object, *, depth: int | None = None, compact: bool = False) -> str:
    """Serialise a model value to JSON text.

    ``compact`` emits one line; otherwise the output is indented for reading.
    ``depth`` is passed through to :func:`to_jsonable`.
    """
    payload = to_jsonable(value, depth=depth)
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)
