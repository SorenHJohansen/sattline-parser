"""Exact full declaration source ranges for module and declaration nodes."""

from __future__ import annotations

import dataclasses

from sattline_parser import parse_source_text, semantic_fingerprint
from sattline_parser.ast import (
    BasePicture,
    DataType,
    FieldRole,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
    field_role,
)
from sattline_parser.models.walk import _FIELD_SPECS

_SOURCE_LINES = (
    '"Syntax version 2.23"',
    '"Original file date: ---"',
    '"Program date: ---, name: FullRanges"',
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
    "TYPEDEFINITIONS",
    "   Rec = RECORD DateCode_ 1",
    "      Field: integer;",
    "   ENDDEF (*record end*);",
    "TYPEDEFINITIONS",
    "   TypeA = MODULEDEFINITION DateCode_ 1",
    "   ENDDEF (*type end*);",
    "SUBMODULES",
    "   SingleA Invocation : MODULEDEFINITION DateCode_ 1",
    "   ENDDEF (*single end*);",
    "   FrameA Invocation : MODULEDEFINITION DateCode_ 1 (Frame_Module)",
    "   ENDDEF (*frame end*);",
    "   InstA Invocation : TypeA (P => 1, Q => Source);",
    "ENDDEF (*BasePicture*);",
)

_SOURCE = "\n".join(_SOURCE_LINES) + "\n"


def _expected_span(source: str, text: str) -> SourceSpan:
    start = source.index(text)
    end = start + len(text)
    line_break = max(source.rfind("\n", 0, start), source.rfind("\r", 0, start))
    line = source.count("\n", 0, start) + 1
    column = start - line_break
    return SourceSpan(start=start, end=end, line=line, column=column)


def _full_span(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeInstance | DataType | ModuleTypeDef,
) -> SourceSpan:
    if isinstance(node, (DataType, ModuleTypeDef)):
        assert node.declaration_span is not None
        return node.declaration_span
    assert node.full_range is not None
    return node.full_range


def _picture(source: str = _SOURCE) -> BasePicture:
    return parse_source_text(source, log_failures=False)


def test_six_declaration_kinds_expose_exact_full_ranges() -> None:
    picture = _picture()
    record = picture.datatype_defs[0]
    moduletype = picture.moduletype_defs[0]
    single, frame, instance = picture.submodules

    expected = {
        id(picture): "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Field: integer;\n"
        "   ENDDEF (*record end*);\n"
        "TYPEDEFINITIONS\n"
        "   TypeA = MODULEDEFINITION DateCode_ 1\n"
        "   ENDDEF (*type end*);\n"
        "SUBMODULES\n"
        "   SingleA Invocation : MODULEDEFINITION DateCode_ 1\n"
        "   ENDDEF (*single end*);\n"
        "   FrameA Invocation : MODULEDEFINITION DateCode_ 1 (Frame_Module)\n"
        "   ENDDEF (*frame end*);\n"
        "   InstA Invocation : TypeA (P => 1, Q => Source);\n"
        "ENDDEF (*BasePicture*);",
        id(record): "Rec = RECORD DateCode_ 1\n      Field: integer;\n   ENDDEF (*record end*);",
        id(moduletype): "TypeA = MODULEDEFINITION DateCode_ 1\n   ENDDEF (*type end*);",
        id(single): "SingleA Invocation : MODULEDEFINITION DateCode_ 1\n   ENDDEF (*single end*);",
        id(frame): "FrameA Invocation : MODULEDEFINITION DateCode_ 1 (Frame_Module)\n   ENDDEF (*frame end*);",
        id(instance): "InstA Invocation : TypeA (P => 1, Q => Source);",
    }

    for node in (picture, record, moduletype, single, frame, instance):
        text = expected[id(node)]
        assert _full_span(node) == _expected_span(_SOURCE, text)
        assert text.endswith(";")
        assert "ENDDEF" in text or isinstance(node, ModuleTypeInstance)


def test_base_picture_full_range_excludes_header_lines() -> None:
    picture = _picture()
    assert picture.full_range is not None
    assert picture.full_range.start == _SOURCE.index("BasePicture Invocation")
    assert _SOURCE[picture.full_range.start : picture.full_range.end].startswith("BasePicture Invocation")
    assert "Syntax version" not in _SOURCE[picture.full_range.start : picture.full_range.end]
    assert picture.header.declaration_span is not None
    header_span = picture.header.declaration_span
    header_text = _SOURCE[header_span.start : header_span.end]
    assert header_text == "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 )"
    assert header_span.line == 4
    assert header_span.column == 1


def test_module_type_instance_full_range_includes_mappings_and_semicolon() -> None:
    picture = _picture()
    instance = picture.submodules[2]
    assert isinstance(instance, ModuleTypeInstance)
    assert instance.full_range is not None
    text = _SOURCE[instance.full_range.start : instance.full_range.end]
    assert text == "InstA Invocation : TypeA (P => 1, Q => Source);"
    assert text.endswith(");")
    assert "(P => 1, Q => Source);" in text


def test_nested_declarations_and_crlf_offsets_line_and_column() -> None:
    lines = (
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: CrlfFullRanges"',
        "BasePicture Invocation : MODULEDEFINITION DateCode_ 1",
        "TYPEDEFINITIONS",
        "   OuterType = MODULEDEFINITION DateCode_ 1",
        "TYPEDEFINITIONS",
        "      InnerRec = RECORD DateCode_ 1",
        "         Value: integer;",
        "      ENDDEF (*inner*);",
        "SUBMODULES",
        "      InnerInst Invocation : OuterType (P => 7);",
        "   ENDDEF (*outer*);",
        "SUBMODULES",
        "   NestedSingle Invocation : MODULEDEFINITION DateCode_ 2",
        "   TYPEDEFINITIONS",
        "      DeepRec = RECORD DateCode_ 3",
        "         Field: integer;",
        "      ENDDEF (*deep*);",
        "   ENDDEF (*nested single*);",
        "ENDDEF (*root*);",
    )
    source = "\r\n".join(lines) + "\r\n"
    picture = _picture(source)
    outer = picture.moduletype_defs[0]
    inner_record = outer.sections[0].declarations[0]
    assert isinstance(inner_record, DataType)
    inner_instance = outer.submodules[0]
    assert isinstance(inner_instance, ModuleTypeInstance)
    nested_single = picture.submodules[0]
    assert isinstance(nested_single, SingleModule)
    deep_record = nested_single.sections[0].declarations[0]
    assert isinstance(deep_record, DataType)

    cases = (
        (
            picture,
            "BasePicture Invocation : MODULEDEFINITION DateCode_ 1\r\n"
            "TYPEDEFINITIONS\r\n"
            "   OuterType = MODULEDEFINITION DateCode_ 1\r\n"
            "TYPEDEFINITIONS\r\n"
            "      InnerRec = RECORD DateCode_ 1\r\n"
            "         Value: integer;\r\n"
            "      ENDDEF (*inner*);\r\n"
            "SUBMODULES\r\n"
            "      InnerInst Invocation : OuterType (P => 7);\r\n"
            "   ENDDEF (*outer*);\r\n"
            "SUBMODULES\r\n"
            "   NestedSingle Invocation : MODULEDEFINITION DateCode_ 2\r\n"
            "   TYPEDEFINITIONS\r\n"
            "      DeepRec = RECORD DateCode_ 3\r\n"
            "         Field: integer;\r\n"
            "      ENDDEF (*deep*);\r\n"
            "   ENDDEF (*nested single*);\r\n"
            "ENDDEF (*root*);",
        ),
        (
            outer,
            "OuterType = MODULEDEFINITION DateCode_ 1\r\n"
            "TYPEDEFINITIONS\r\n"
            "      InnerRec = RECORD DateCode_ 1\r\n"
            "         Value: integer;\r\n"
            "      ENDDEF (*inner*);\r\n"
            "SUBMODULES\r\n"
            "      InnerInst Invocation : OuterType (P => 7);\r\n"
            "   ENDDEF (*outer*);",
        ),
        (
            inner_record,
            "InnerRec = RECORD DateCode_ 1\r\n         Value: integer;\r\n      ENDDEF (*inner*);",
        ),
        (inner_instance, "InnerInst Invocation : OuterType (P => 7);"),
        (
            nested_single,
            "NestedSingle Invocation : MODULEDEFINITION DateCode_ 2\r\n"
            "   TYPEDEFINITIONS\r\n"
            "      DeepRec = RECORD DateCode_ 3\r\n"
            "         Field: integer;\r\n"
            "      ENDDEF (*deep*);\r\n"
            "   ENDDEF (*nested single*);",
        ),
        (
            deep_record,
            "DeepRec = RECORD DateCode_ 3\r\n         Field: integer;\r\n      ENDDEF (*deep*);",
        ),
    )
    for node, text in cases:
        expected = _expected_span(source, text)
        assert _full_span(node) == expected
        assert source[expected.start : expected.end] == text


def test_full_range_is_layout_only_and_absent_on_other_declarations() -> None:
    for cls in (BasePicture, SingleModule, FrameModule, ModuleTypeInstance):
        field = next(item for item in dataclasses.fields(cls) if item.name == "full_range")
        assert field.metadata.get("layout") is True
        assert field.compare is False
        assert field_role(cls, "full_range") is FieldRole.PRESENTATION
        assert _FIELD_SPECS[cls]["full_range"] == "leaf"
    assert "full_range" not in {field.name for field in dataclasses.fields(DataType)}
    assert "full_range" not in {field.name for field in dataclasses.fields(ModuleTypeDef)}
    assert "declaration_span" in {field.name for field in dataclasses.fields(DataType)}
    assert "declaration_span" in {field.name for field in dataclasses.fields(ModuleTypeDef)}


def test_semantic_fingerprint_ignores_added_and_moved_full_ranges() -> None:
    picture = _picture()
    shifted = _picture("\n\n" + _SOURCE.replace('"Syntax version 2.23"', '"Syntax version 9.99"'))
    assert semantic_fingerprint(shifted) == semantic_fingerprint(picture)
    assert shifted.full_range != picture.full_range

    single, frame, instance = picture.submodules
    moved_span = SourceSpan(start=999, end=1000, line=9, column=9)
    for node in (picture, single, frame, instance):
        moved = dataclasses.replace(node, full_range=moved_span)
        assert moved.full_range is moved_span
        assert moved == node
        assert semantic_fingerprint(moved) == semantic_fingerprint(node)
