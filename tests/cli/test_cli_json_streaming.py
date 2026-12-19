"""Streaming JSON encoding for CLI documents and rows."""

from __future__ import annotations

import contextlib
import gc
import io
import json
import tracemalloc
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pytest

from sattline_parser import parse_source_text, to_jsonable
from sattline_parser.ast import FloatLiteral, IntLiteral, SourceSpan
from sattline_parser.cli import main
from sattline_parser.cli._json import dumps, write_document
from sattline_parser.serialization import write_json

from ._cli_support import write_source

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "valid" / "UnCompressedFullGrammar.s"


class _Colour(Enum):
    RED = "red"


@dataclass
class _Node:
    name: str
    child: object = None
    items: tuple[object, ...] = ()


class _CountingSink:
    """A text sink that counts output characters without retaining them."""

    def __init__(self) -> None:
        self.characters = 0

    def write(self, text: str, /) -> int:
        self.characters += len(text)
        return len(text)


def _reference_dumps(value: object, *, depth: int | None = None, compact: bool = False) -> str:
    payload = to_jsonable(value, depth=depth)
    if compact:
        return json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=True, allow_nan=False, indent=2)


def _stream_dumps(
    value: object,
    *,
    depth: int | None = None,
    compact: bool = False,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> str:
    buffer = io.StringIO()
    write_json(
        value,
        buffer,
        depth=depth,
        compact=compact,
        ensure_ascii=ensure_ascii,
        allow_nan=allow_nan,
    )
    return buffer.getvalue()


def _rich_value() -> object:
    span = SourceSpan(start=1, end=4, line=2, column=3)
    return _Node(
        name='Straße \u2028"quote"\nline',
        child=_Node(name="inner", items=(None, True, False, 7, 2.5, _Colour.RED)),
        items=(
            span,
            Path("/a/b"),
            b"\x01\xff",
            bytearray(b"\x02"),
            IntLiteral(9, span, False, "9"),
            FloatLiteral(1.25, span, False, "1.25"),
            {3, 1, 2},
            {"b": 1, "a": 2},
            [1, [2, 3]],
            (),
            {},
        ),
    )


@pytest.mark.parametrize("compact", [False, True])
def test_dumps_matches_the_public_jsonable_pipeline(compact: bool) -> None:
    value = _rich_value()

    assert dumps(value, compact=compact) == _reference_dumps(value, compact=compact)


@pytest.mark.parametrize("compact", [False, True])
def test_write_json_matches_json_dumps_for_plain_payloads(compact: bool) -> None:
    payload: dict[str, object] = {
        "text": 'a"b\\c\n\t\u00e9\ufffd',
        "numbers": [0, -1, 1.5, -0.0],
        "flags": [True, False, None],
        "nested": {"empty": [], "object": {}},
    }
    expected = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":") if compact else None,
        indent=None if compact else 2,
    )

    assert _stream_dumps(payload, compact=compact) == expected


def test_write_json_handles_mapping_key_conversion_like_to_jsonable() -> None:
    value: dict[object, object] = {1: "int", "1": "string", ("a",): 2}

    assert _stream_dumps(value) == _reference_dumps(value)


def test_write_json_depth_placeholders_match_to_jsonable() -> None:
    value = _rich_value()

    for depth in (0, 1, 2, 3):
        assert _stream_dumps(value, depth=depth) == _reference_dumps(value, depth=depth)
        assert _stream_dumps(value, depth=depth, compact=True) == _reference_dumps(value, depth=depth, compact=True)


def test_write_json_preserves_model_sections_and_submodule_indices() -> None:
    source = _FIXTURE.read_text(encoding="cp1252")
    picture = parse_source_text(source, log_failures=False)

    assert picture.sections
    assert picture.submodules
    assert _stream_dumps(picture) == _reference_dumps(picture)
    assert _stream_dumps(picture, compact=True) == _reference_dumps(picture, compact=True)
    assert _stream_dumps(picture, depth=3) == _reference_dumps(picture, depth=3)
    assert _stream_dumps(picture, depth=1) == _reference_dumps(picture, depth=1)


def test_write_json_handles_utf8_mode_and_non_finite_floats() -> None:
    text = "Straße \u2028"
    assert _stream_dumps(text, ensure_ascii=False) == json.dumps(text, ensure_ascii=False)
    assert _stream_dumps(float("nan")) == "NaN"
    assert _stream_dumps(float("inf")) == "Infinity"
    assert _stream_dumps(float("-inf")) == "-Infinity"

    with pytest.raises(ValueError, match="Out of range float values"):
        _stream_dumps(float("nan"), allow_nan=False)
    with pytest.raises(ValueError, match="Out of range float values"):
        write_json(float("nan"), io.StringIO(), allow_nan=False)


def test_write_json_falls_back_to_repr_for_unknown_values() -> None:
    class Opaque:
        def __repr__(self) -> str:
            return "opaque-value"

    assert _stream_dumps(Opaque()) == '"opaque-value"'


def test_write_document_streams_to_a_stream_or_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream = io.StringIO()
    write_document({"a": [1, 2]}, compact=True, stream=stream)
    assert stream.getvalue() == '{"a":[1,2]}\n'

    write_document({"a": 1})
    assert capsys.readouterr().out == '{\n  "a": 1\n}\n'


def test_write_document_flushes_large_output_in_bounded_chunks() -> None:
    payload = {"items": ["x" * 100 for _ in range(200)]}
    sink = _CountingSink()

    write_document(payload, compact=True, stream=sink)

    assert sink.characters == len(json.dumps(payload, separators=(",", ":"))) + 1


def _large_source() -> str:
    variables = "".join(f"   Value{index}: integer := 0;\n" for index in range(60))
    equations = "".join(f"      Value{index % 60} = Abs(Value{(index + 1) % 60});\n" for index in range(60))
    return (
        '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-04-23-12:00:00.000, name: LargeOutput"\n'
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n" + variables + "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n" + equations + "ENDDEF (*BasePicture*);\n"
    )


def test_large_tree_json_streaming_uses_less_peak_memory_and_matches_bytes(
    tmp_path: Path,
) -> None:
    source = _large_source()
    source_path = write_source(tmp_path, "LargeOutput.s", source)
    picture = parse_source_text(source, log_failures=False)
    document: dict[str, object] = {
        "schema": "sattline.v1.parse",
        "file": str(source_path),
        "tree": picture,
        "ok": True,
        "findings": [],
    }

    def old_intermediate_path() -> str:
        old_document: dict[str, object] = {
            "schema": "sattline.v1.parse",
            "file": str(source_path),
            "tree": to_jsonable(picture, depth=64),
            "ok": True,
            "findings": [],
        }
        return json.dumps(old_document, ensure_ascii=True, allow_nan=False, separators=(",", ":"))

    gc.collect()
    tracemalloc.start()
    try:
        old_text = old_intermediate_path()
        _current, old_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    sink = _CountingSink()
    gc.collect()
    tracemalloc.start()
    try:
        write_json(document, sink, depth=65, compact=True, ensure_ascii=True, allow_nan=False)
        _current, new_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert new_peak < old_peak // 2
    assert sink.characters == len(old_text)
    assert _stream_dumps(document, depth=65, compact=True) == old_text

    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        status = main(["parse", str(source_path), "--tree", "--depth", "64", "--compact"])
    assert status == 0
    assert captured.getvalue() == old_text + "\n"
