"""Tests for the public AST serializer (``sattline_parser.serialization``)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from sattline_parser import parse_source_text, semantic_fingerprint, to_json, to_jsonable
from sattline_parser.ast import (
    BasePicture,
    FloatLiteral,
    IdentifierSegment,
    IntLiteral,
    ModuleDef,
    ModuleSection,
    SourceSpan,
    VarRef,
)


class _Colour(StrEnum):
    RED = "red"


@dataclass(frozen=True)
class _Leaf:
    name: str
    colour: _Colour
    span: SourceSpan


def test_serializer_emits_a_dataclass_field_by_field() -> None:
    leaf = _Leaf(name="X", colour=_Colour.RED, span=SourceSpan(1, 2, 3, 4))

    assert to_jsonable(leaf) == {
        "name": "X",
        "colour": "red",
        "span": {"start": 1, "end": 2, "line": 3, "column": 4},
    }


def test_serializer_is_unlimited_by_default_and_bounded_on_request() -> None:
    leaf = _Leaf(name="X", colour=_Colour.RED, span=SourceSpan(1, 2, 3, 4))

    unlimited = to_jsonable(leaf)
    assert isinstance(unlimited, dict)
    assert unlimited["name"] == "X"
    # A span is a leaf: it is emitted in full even at the depth limit.
    assert to_jsonable(leaf, depth=1) == {
        "name": "X",
        "colour": "red",
        "span": {"start": 1, "end": 2, "line": 3, "column": 4},
    }
    # A composite at the limit is a placeholder, never a dropped value.
    assert to_jsonable(leaf, depth=0) == "<_Leaf>"


def test_serializer_emits_a_str_enum_member_as_its_plain_value_at_any_depth() -> None:
    # ``StrEnum`` members are ``str`` subclasses, so the enum branch must run
    # before the scalar shortcut; otherwise the member object leaks through.
    value = to_jsonable(_Colour.RED, depth=0)

    assert value == "red"
    assert type(value) is str


def test_serializer_emits_leaves_in_full_at_the_depth_limit() -> None:
    assert to_jsonable(SourceSpan(1, 2, 3, 4), depth=0) == {"start": 1, "end": 2, "line": 3, "column": 4}
    assert to_jsonable(Path("/a/b"), depth=0) == str(Path("/a/b"))
    assert to_jsonable(b"\x01\x02", depth=0) == "0102"


def test_serializer_handles_paths_and_mappings() -> None:
    assert to_jsonable(Path("/a/b")) == str(Path("/a/b"))
    assert to_jsonable({"key": Path("/a/b")}) == {"key": str(Path("/a/b"))}


def test_serializer_returns_plain_numbers_for_literal_leaves() -> None:
    """A literal subclass carries metadata but the data view is a plain number."""
    span = SourceSpan(1, 2, 3, 4)
    integer = to_jsonable(IntLiteral(7, span, False, "7"))
    real = to_jsonable(FloatLiteral(1.5, span, False, "1.5"))

    assert integer == 7 and type(integer) is int
    assert real == 1.5 and type(real) is float


_SOURCE = """"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    X: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        X = 1;
ENDDEF (*BasePicture*);
"""


def test_serializer_covers_wave2_nodes_and_identifier_segments() -> None:
    assert to_jsonable(IdentifierSegment("'A.B'", True)) == {"spelling": "'A.B'", "quoted": True}

    section_payload = to_jsonable(ModuleSection(kind="moduledef", moduledef=ModuleDef(), span=SourceSpan(0, 3, 1, 1)))
    assert isinstance(section_payload, dict)
    assert section_payload["kind"] == "moduledef"
    assert isinstance(section_payload["moduledef"], dict)
    assert section_payload["span"] == {"start": 0, "end": 3, "line": 1, "column": 1}

    reference_payload = to_jsonable(VarRef("A.'B.C'"))
    assert isinstance(reference_payload, dict)
    assert reference_payload["segments"] == [
        {"spelling": "A", "quoted": False},
        {"spelling": "'B.C'", "quoted": True},
    ]


def test_serializer_covers_a_whole_picture() -> None:
    picture = parse_source_text(_SOURCE)

    payload = to_jsonable(picture)

    assert isinstance(picture, BasePicture)
    assert isinstance(payload, dict)
    assert payload["name"] == "BasePicture"
    assert isinstance(payload["header_info"], dict)
    # The serializer is a data view, so the payload must survive a JSON round trip.
    assert json.loads(json.dumps(payload)) == payload


def test_nested_module_bodies_are_encoded_once_per_level() -> None:
    child = "SUBMODULES\n Child Invocation : MODULEDEFINITION DateCode_ 1\n"
    body = child * 8 + "LOCALVARIABLES\n Innermost: integer;\n" + "ENDDEF (*Child*);\n" * 8
    picture = parse_source_text(_SOURCE.replace("LOCALVARIABLES", body + "LOCALVARIABLES"))

    assert semantic_fingerprint(picture).count(b"Innermost") == 1
    payload = json.loads(to_json(picture, compact=True))
    for _ in range(8):
        assert payload["sections"][0]["submodules"] == [0]
        [payload] = payload["submodules"]
    assert payload["localvariables"][0]["name"] == "Innermost"


def test_to_json_is_valid_json_text() -> None:
    picture = parse_source_text(_SOURCE)

    text = to_json(picture, compact=True)

    assert "\n" not in text
    assert json.loads(text)["name"] == "BasePicture"


def test_serializer_placeholder_names_the_elided_value() -> None:
    @dataclass(frozen=True)
    class Holder:
        items: tuple[int, ...]
        mapping: dict[str, int]

    payload = to_jsonable(Holder(items=(1, 2, 3), mapping={"a": 1}), depth=1)

    assert payload == {"items": "<3 items>", "mapping": "<1 keys>"}


def test_serializer_handles_bytes_and_sets_stably() -> None:
    assert to_jsonable(b"\x00\xff") == "00ff"
    assert to_jsonable({3, 1, 2}) == [1, 2, 3]
    assert to_jsonable({"b", "a"}) == ["a", "b"]


def test_serializer_placeholder_counts_a_set() -> None:
    assert to_jsonable({1, 2, 3}, depth=0) == "<3 items>"


def test_to_json_pretty_is_indented() -> None:
    text = to_json({"name": "X"})

    assert "\n" in text
    assert json.loads(text) == {"name": "X"}


def test_serializer_falls_back_to_repr_for_an_unknown_value() -> None:
    class Opaque:
        def __repr__(self) -> str:
            return "opaque"

    assert to_jsonable(Opaque()) == "opaque"


def test_serializer_emits_a_literal_as_its_plain_value() -> None:
    """The data view drops a literal's spelling metadata on purpose.

    ``IntLiteral``/``FloatLiteral`` are ``int``/``float`` subclasses, so the
    structural view emits the number. ``span``, ``clamped``, and ``written`` are
    model attributes for source text and provenance, and a JSON consumer that
    needs them reads the model. See docs/ast.md.
    """
    span = SourceSpan(0, 11, 1, 1)
    integer = IntLiteral(2147483647, span=span, clamped=True, written="2147483648")
    real = FloatLiteral(1.5, span=span)

    assert to_jsonable(integer) == 2147483647
    assert to_jsonable(real) == 1.5
    payload = to_jsonable({"big": integer})
    assert payload == {"big": 2147483647}
    assert "clamped" not in json.dumps(payload)
    assert "written" not in json.dumps(payload)
