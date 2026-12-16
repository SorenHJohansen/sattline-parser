"""Release-audit regressions for authoritative graphics binding collection."""

from __future__ import annotations

from pathlib import Path

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import GraphicsBinding
from sattline_parser.project import (
    GraphicsCursor,
    GraphicsModel,
    GraphicsParseMode,
    LoadMode,
    ProgramFormat,
    ReferenceOrigin,
    SattLineProgram,
    SattLineProject,
    parse_graphics_bindings_text,
    parse_graphics_text,
)
from sattline_parser.project import graphics_parsing as parsing


def _join(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _selector_record(
    *,
    label: str = "Caption",
    integer_binding: str = " Var 0 8 IndexVar ",
    colour_binding: str = " Var 7 8 OnColour ",
) -> str:
    return _join(
        " 5",
        " None  True  0.0 0.0",
        "  0.0 0.5",
        " -3",
        " 1",
        label,
        "Fallback",
        "1",
        " 2",
        integer_binding,
        colour_binding,
        "0",
        "           0",
    )


def _picture_record_with_entry(entry: str) -> str:
    return _join(
        " 5",
        " None  True  0.1 0.2",
        "  0.3 0.4",
        " 7",
        " 2",
        " Var 0 8 EntryIdx  None -1     1",
        entry,
        " 0 fallback.wmf",
        " None  True",
        "t",
        "           0",
    )


def test_display_text_that_looks_like_a_binding_does_not_become_authoritative() -> None:
    model = parse_graphics_text(_selector_record(label="Var 0 4 Fuel"))

    assert model.position_lost is False
    assert model.errors == ()
    assert model.string_selectors[0].label == "Var 0 4 Fuel"
    assert [(binding.kind, binding.raw_text) for binding in model.bindings] == [
        ("var", "IndexVar"),
        ("var", "OnColour"),
    ]
    assert any(binding.kind == "var" and binding.raw_text == "Fuel" for binding in model.inspection_bindings)


def test_picture_display_literal_text_that_looks_like_a_binding_is_not_authoritative() -> None:
    model = parse_graphics_text(_picture_record_with_entry("0 0 Var 0 4 Fuel"))

    assert model.position_lost is False
    assert model.errors == ()
    picture = model.picture_display_records[0]
    assert picture.entries[0].target.raw_text == "Var 0 4 Fuel"
    assert all(binding.raw_text != "Fuel" for binding in model.bindings)
    assert any(binding.kind == "var" and binding.raw_text == "Fuel" for binding in model.inspection_bindings)


def test_binding_literal_payload_containing_binding_text_is_not_scanned_as_a_var() -> None:
    model = parse_graphics_text(" Lit  True  12 Var 0 4 Fuel\n")

    assert model.position_lost is False
    assert model.errors == ()
    assert [(binding.kind, binding.raw_text) for binding in model.bindings] == [
        ("lit", "Var 0 4 Fuel"),
    ]
    assert not any(binding.kind == "var" and binding.raw_text == "Fuel" for binding in model.inspection_bindings)


def test_binding_after_unknown_family_is_only_an_uncertain_inspection_result() -> None:
    text = _join(" 99", " Var 0 4 Fuel")

    strict = parse_graphics_text(text)
    assert strict.position_lost is True
    assert strict.errors
    assert strict.bindings == ()
    assert [binding.raw_text for binding in strict.inspection_bindings] == ["Fuel"]

    inspection = parse_graphics_text(text, mode=GraphicsParseMode.INSPECTION)
    assert inspection.position_lost is True
    assert inspection.bindings == ()
    assert inspection.raw_tail is not None and "Fuel" in inspection.raw_tail
    assert [binding.raw_text for binding in inspection.inspection_bindings] == ["Fuel"]


def test_malformed_top_level_binding_stops_authoritative_extraction() -> None:
    text = _join(" Var 0 -1 Bad", " Var 0 5 Later")

    model = parse_graphics_text(text)

    assert model.position_lost is True
    assert model.errors
    assert model.bindings == ()
    assert [binding.raw_text for binding in model.inspection_bindings] == ["Later"]


def test_missing_top_level_binding_separator_is_an_error() -> None:
    model = parse_graphics_text(" Var 0 4Fuel\n")

    assert model.position_lost is True
    assert model.errors
    assert "separator" in model.errors[0].message
    assert model.bindings == ()


def test_overflowing_top_level_binding_is_an_error_not_a_shortened_binding() -> None:
    model = parse_graphics_text(" Var 0 12 Fuel\n")

    assert model.position_lost is True
    assert model.errors
    assert "payload" in model.errors[0].message.lower()
    assert model.bindings == ()

    scanned, messages = parse_graphics_bindings_text(" Var 0 12 Fuel\n")
    assert scanned == ()
    assert len(messages) == 1
    assert messages[0].severity == "error"
    assert "12" in messages[0].message


def test_overflowing_record_binding_loses_position_and_keeps_no_authoritative_binding() -> None:
    text = "\n".join(
        [
            " 5",
            " None  True  0.0 0.0",
            "  0.0 0.5",
            " -3",
            " 1",
            "Caption",
            "Fallback",
            "1",
            " 2",
            " Var 0 12 Fuel",
        ]
    )

    model = parse_graphics_text(text)

    assert model.position_lost is True
    assert model.errors
    assert model.string_selectors == ()
    assert model.bindings == ()


def test_valid_top_level_bindings_remain_authoritative_and_span_their_payload() -> None:
    text = _join('" Syntax version 2.23 "', " Var 0 12 OprPathIndex  Lit 0 2 -1     2")

    model = parse_graphics_text(text)

    assert model.position_lost is False
    assert model.errors == ()
    assert [(binding.kind, binding.raw_text) for binding in model.bindings] == [
        ("var", "OprPathIndex"),
        ("lit", "-1"),
    ]
    first = model.bindings[0]
    assert isinstance(first, GraphicsBinding)
    assert first.span is not None
    assert first.span.start == text.index("OprPathIndex")
    assert first.span.end == text.index("OprPathIndex") + len("OprPathIndex")


def test_valid_record_bindings_are_authoritative_in_parse_order() -> None:
    model = parse_graphics_text(_selector_record())

    assert model.position_lost is False
    assert model.errors == ()
    assert [(binding.kind, binding.raw_text) for binding in model.bindings] == [
        ("var", "IndexVar"),
        ("var", "OnColour"),
    ]


def test_empty_payload_binding_is_not_authoritative() -> None:
    model = parse_graphics_text(" Var 0 0 \n")

    assert model.position_lost is False
    assert model.errors == ()
    assert model.bindings == ()


def test_private_cursor_binding_read_without_collector_keeps_expression_warning_out() -> None:
    field = parsing._read_binding(GraphicsCursor(" Expr 0 3 ((("))

    assert field.kind == "expr"
    assert field.parsed_value == "((("
    assert field.conversion == "unparsed"


def _program_with_graphics(
    tmp_path: Path,
    model: GraphicsModel,
) -> SattLineProject:
    source = (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-06-19-12:00:00.000, name: GfxUnit"\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   Fuel: integer;\n"
        "   IndexVar: integer;\n"
        "   OnColour: integer;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    program = SattLineProgram(
        name="GfxUnit",
        code=parse_source_text(source),
        source_path=tmp_path / "GfxUnit.s",
        graphics=model,
        format=ProgramFormat(mode=LoadMode.DRAFT, graphics_ext=".g"),
    )
    return SattLineProject.from_programs({"GfxUnit": program})


def test_display_text_and_lost_position_bindings_never_index_as_references(tmp_path: Path) -> None:
    authoritative = parse_graphics_text(_selector_record(label="Var 0 4 Fuel"))
    index = _program_with_graphics(tmp_path, authoritative).index
    graphics_refs = [ref for ref in index.references if ref.origin is ReferenceOrigin.GRAPHICS]
    assert {ref.text for ref in graphics_refs} == {"IndexVar", "OnColour"}
    assert all(ref.text != "Fuel" for ref in graphics_refs)

    lost = parse_graphics_text(_join(" 99", " Var 0 4 Fuel"))
    assert lost.bindings == ()
    lost_index = _program_with_graphics(tmp_path, lost).index
    assert [ref for ref in lost_index.references if ref.origin is ReferenceOrigin.GRAPHICS] == []
