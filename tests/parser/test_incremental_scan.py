"""Incremental scanner and layout checks over synthetic SattLine sources."""

from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

from sattline_parser import declaration_revisions, parse_source_text
from sattline_parser.incremental import (
    ScannedDeclaration,
    ScannedLayout,
    ScannedSection,
    layout_content_check,
    layout_from_parsed,
    scan_layout,
)
from sattline_parser.incremental import scan as scan_module
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SourceSpan,
)
from sattline_parser.revisions import DeclarationKind

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
_SRC = _SOURCE_ROOT / "src"

_ALL_BODY = (
    "TYPEDEFINITIONS",
    "   OuterRec = RECORD DateCode_ 2",
    "      Field: integer;",
    "   ENDDEF (*outer rec*);",
    "   SecondRec = RECORD",
    "      Other: integer;",
    "   ENDDEF;",
    "TYPEDEFINITIONS",
    "   OuterType = MODULEDEFINITION DateCode_ 3",
    "   TYPEDEFINITIONS",
    "      InnerRec = RECORD DateCode_ 4",
    "         InnerField: integer;",
    "      ENDDEF (*inner rec*);",
    "   SUBMODULES",
    "      InnerInst Invocation : OuterType (P => 1);",
    "   ENDDEF (*outer type*);",
    "SUBMODULES",
    "   SingleA Invocation : MODULEDEFINITION DateCode_ 5",
    "   TYPEDEFINITIONS",
    "      DeepRec = RECORD DateCode_ 6",
    "         Deep: integer;",
    "      ENDDEF (*deep*);",
    "   ENDDEF (*single*);",
    "   FrameA Invocation : MODULEDEFINITION DateCode_ 7 (Frame_Module)",
    "   ENDDEF (*frame*);",
    "   InstA Invocation : OuterType (P => 1, Q => Source);",
    "MODULEPARAMETERS",
    "   Param: integer;",
    "LOCALVARIABLES",
    "   Local: integer := 1;",
    "MODULEDEF",
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
    "MODULECODE",
    "   EQUATIONBLOCK First :",
    "      Local = 1;",
)


def _source(
    body: tuple[str, ...] = _ALL_BODY,
    *,
    newline: str = "\n",
    footer: str = "ENDDEF (*BasePicture*);",
    header: tuple[str, ...] | None = None,
) -> str:
    lines = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: ScanFixture"',
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
        *body,
        footer,
    ]
    if header is not None:
        lines[:3] = list(header)
    return newline.join(lines) + newline


def _flatten(declarations: tuple[ScannedDeclaration, ...]) -> list[ScannedDeclaration]:
    flattened: list[ScannedDeclaration] = []
    for declaration in declarations:
        flattened.append(declaration)
        flattened.extend(_flatten(declaration.children))
    return flattened


def _section_declarations(layout: ScannedLayout) -> list[ScannedDeclaration]:
    flattened: list[ScannedDeclaration] = []
    for section in layout.sections:
        flattened.extend(_flatten(section.declarations))
    return flattened


def _parsed_layout(source: str) -> ScannedLayout:
    picture = parse_source_text(source, log_failures=False)
    return layout_from_parsed(picture, source)


def test_layout_content_check_is_deterministic_domain_separated_and_encoded() -> None:
    first = layout_content_check("alpha")
    assert len(first) == 64
    assert first == first.lower()
    assert int(first, 16) >= 0
    assert first == layout_content_check("alpha")
    assert first != layout_content_check("alpha ")
    assert first != layout_content_check("beta")
    assert layout_content_check("Ångström") == layout_content_check("Ångström")
    assert layout_content_check("Ångström") != layout_content_check("angstrom")


def test_layout_from_parsed_and_scan_agree_on_all_section_checks() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)

    assert layout.unsafe_reason is None
    assert layout.file_end == len(source)
    assert layout.root_body_start == source.index("BasePicture Invocation")
    assert layout.header_end == source.index("TYPEDEFINITIONS")
    assert layout.header_prefix_check == layout_content_check(source[: layout.root_body_start])
    assert layout.root_header_check == layout_content_check(source[layout.root_body_start : layout.header_end])
    assert source[layout.footer_start :] == "\nENDDEF (*BasePicture*);\n"
    assert layout.footer_check == layout_content_check(source[layout.footer_start :])
    assert [section.kind for section in layout.sections] == [
        "definitions",
        "definitions",
        "submodules",
        "moduleparameters",
        "localvariables",
        "moduledef",
        "modulecode",
    ]
    assert [section.definitions_kind for section in layout.sections] == [
        "record",
        "moduletype",
        None,
        None,
        None,
        None,
        None,
    ]

    for index, section in enumerate(layout.sections):
        assert isinstance(section, ScannedSection)
        assert section.content_check == layout_content_check(source[section.start : section.end])
        assert source[section.start : section.end].strip() == source[section.start : section.end]
        if section.declarations:
            assert section.head_check == layout_content_check(source[section.start : section.declarations[0].start])
            assert len(section.gap_checks) == len(section.declarations)
            for declaration_index, declaration in enumerate(section.declarations):
                gap_end = (
                    section.declarations[declaration_index + 1].start
                    if declaration_index + 1 < len(section.declarations)
                    else section.end
                )
                assert section.gap_checks[declaration_index] == layout_content_check(source[declaration.end : gap_end])
                assert declaration.section_index == index
        else:
            assert section.head_check == section.content_check
            assert section.gap_checks == ()

    rescanned = scan_layout(source, layout)
    assert rescanned.unsafe_reason is None
    assert rescanned == layout
    assert scan_layout(source, layout) == layout


def test_scanner_declarations_and_paths_match_revision_facts() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)
    top_level = [declaration for section in layout.sections for declaration in section.declarations]
    assert [(declaration.kind, declaration.name) for declaration in top_level] == [
        (DeclarationKind.RECORD, "OuterRec"),
        (DeclarationKind.RECORD, "SecondRec"),
        (DeclarationKind.MODULE_TYPE, "OuterType"),
        (DeclarationKind.MODULE, "SingleA"),
        (DeclarationKind.FRAME_MODULE, "FrameA"),
        (DeclarationKind.MODULE_INSTANCE, "InstA"),
    ]
    assert top_level[0].datecode == 2
    assert top_level[1].datecode is None
    assert top_level[2].children[0].kind is DeclarationKind.RECORD
    assert top_level[2].children[0].path_key == ("TYPEDEF:OUTERTYPE", "TYPEDEF:INNERREC")
    assert top_level[2].children[0].path_spelling == ("TypeDef:OuterType", "TypeDef:InnerRec")
    assert top_level[2].children[1].kind is DeclarationKind.MODULE_INSTANCE
    assert top_level[2].children[1].moduletype_name == "OuterType"
    assert top_level[2].children[1].datecode is None
    assert top_level[3].children[0].path_key == ("SINGLEA", "TYPEDEF:DEEPREC")
    assert top_level[4].kind is DeclarationKind.FRAME_MODULE
    assert top_level[5].moduletype_name == "OuterType"
    assert top_level[5].path_key == ("INSTA",)
    assert source[top_level[0].start : top_level[0].end].startswith("OuterRec = RECORD")
    assert source[top_level[0].start : top_level[0].end].endswith("ENDDEF (*outer rec*);")

    revisions = [
        revision
        for revision in declaration_revisions(picture, source).revisions
        if revision.kind is not DeclarationKind.BASE_PICTURE
    ]
    scanned = _section_declarations(layout)
    assert len(scanned) == len(revisions)
    for declaration, revision in zip(scanned, revisions, strict=True):
        assert declaration.kind is revision.kind
        assert declaration.name == revision.name
        assert declaration.path_key == revision.identity.path_key
        assert declaration.qualified_path_key == revision.identity.qualified_path_key
        assert declaration.path_spelling == revision.identity.path_spelling
        assert declaration.datecode == revision.datecode
        assert declaration.moduletype_name == revision.moduletype_name
        assert revision.full_range is not None
        assert (declaration.start, declaration.end) == (revision.full_range.start, revision.full_range.end)


def test_repeated_parent_occurrences_span_sections_and_match_rescan() -> None:
    lines = ["SUBMODULES"]
    for index in range(4):
        if index == 2:
            lines.append("SUBMODULES")
        lines.extend(
            [
                f"   CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ {index + 1}",
                "   SUBMODULES",
                f"      L1 Invocation : MODULEDEFINITION DateCode_ {index + 11} (Frame_Module)",
                "      ENDDEF (*L1*);",
                f"   ENDDEF (*parent {index}*);",
            ]
        )
    source = _source(tuple(lines))
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)
    assert layout.unsafe_reason is None

    parents = [declaration for section in layout.sections for declaration in section.declarations]
    children = [parent.children[0] for parent in parents]
    assert [parent.qualified_path_key for parent in parents] == [(("CHANGELOG1", index),) for index in range(4)]
    assert [child.qualified_path_key for child in children] == [
        (("CHANGELOG1", index), ("L1", 0)) for index in range(4)
    ]

    rescanned = scan_layout(source, layout)
    assert rescanned.unsafe_reason is None
    assert rescanned == layout
    revisions = [
        revision
        for revision in declaration_revisions(picture, source).revisions
        if revision.kind is not DeclarationKind.BASE_PICTURE
    ]
    assert [declaration.qualified_path_key for declaration in _section_declarations(layout)] == [
        revision.identity.qualified_path_key for revision in revisions
    ]


def test_crlf_and_lone_cr_offsets_and_checks_agree() -> None:
    for newline in ("\r\n", "\r"):
        source = _source(newline=newline)
        layout = _parsed_layout(source)
        assert layout.unsafe_reason is None
        rescanned = scan_layout(source, layout)
        assert rescanned.unsafe_reason is None
        assert rescanned == layout
        for section in layout.sections:
            for declaration in section.declarations:
                text = source[declaration.start : declaration.end]
                assert text.endswith(";")
                assert text == source[declaration.start : declaration.end]
                assert not text.startswith(newline)
                assert not text.endswith(newline)


def test_comments_in_submodules_and_keyword_looking_text_in_comments_and_strings() -> None:
    body = (
        "TYPEDEFINITIONS",
        '   Rec "ENDDEF (* not a comment *) TYPEDEFINITIONS" = RECORD DateCode_ 2',
        '      Field "SUBMODULES MODULECODE ENDDEF" : integer;',
        "   ENDDEF (* TYPEDEFINITIONS ENDDEF DateCode_ 99 *) ;",
        "SUBMODULES",
        "   (* TYPEDEFINITIONS MODULEPARAMETERS ENDDEF *)",
        "   SingleA Invocation : MODULEDEFINITION DateCode_ 3",
        "   LOCALVARIABLES",
        '      Desc "ENDDEF DateCode_ 123" : integer;',
        "   ENDDEF (* MODULEPARAMETERS *) ;",
        "   (* between declarations ENDDEF *)",
        "   InstA Invocation : TypeA (* MODULECODE *) ;",
        "   (* after declarations *)",
    )
    source = _source(body)
    layout = _parsed_layout(source)
    assert layout.unsafe_reason is None
    submodules = layout.sections[1]
    assert submodules.kind == "submodules"
    assert [(declaration.name, declaration.kind) for declaration in submodules.declarations] == [
        ("SingleA", DeclarationKind.MODULE),
        ("InstA", DeclarationKind.MODULE_INSTANCE),
    ]
    assert "(* TYPEDEFINITIONS" in source[submodules.start : submodules.declarations[0].start]
    assert "(* between declarations" in source[submodules.declarations[0].end : submodules.declarations[1].start]
    assert source[submodules.declarations[-1].end : submodules.end].strip().startswith("(* after declarations *)")
    assert layout.sections[0].declarations[0].datecode == 2
    assert (
        "ENDDEF (* TYPEDEFINITIONS"
        in source[layout.sections[0].declarations[0].start : layout.sections[0].declarations[0].end]
    )
    rescanned = scan_layout(source, layout)
    assert rescanned.unsafe_reason is None
    assert rescanned == layout


def test_single_declaration_edit_with_shifted_offsets_stays_safe() -> None:
    source = _source()
    previous = _parsed_layout(source)
    old_declarations = _section_declarations(previous)
    old_deep = next(declaration for declaration in old_declarations if declaration.name == "DeepRec")

    edited = source.replace(
        "         Deep: integer;",
        "         Deep: integer;\n         Extra: integer;\n         Another: integer;",
    )
    edited_picture = parse_source_text(edited, log_failures=False)
    expected = layout_from_parsed(edited_picture, edited)
    actual = scan_layout(edited, previous)

    assert actual.unsafe_reason is None
    assert actual == expected
    new_declarations = _section_declarations(actual)
    assert [declaration.path_key for declaration in new_declarations] == [
        declaration.path_key for declaration in old_declarations
    ]
    new_deep = next(declaration for declaration in new_declarations if declaration.name == "DeepRec")
    assert new_deep.start == old_deep.start
    assert new_deep.end > old_deep.end
    old_frame = next(declaration for declaration in old_declarations if declaration.name == "FrameA")
    new_frame = next(declaration for declaration in new_declarations if declaration.name == "FrameA")
    assert new_frame.start > old_frame.start
    assert actual.sections[2].content_check != previous.sections[2].content_check
    assert actual.footer_check == previous.footer_check
    assert actual.sections[2].gap_checks == previous.sections[2].gap_checks


def test_unsafe_header_prefix_and_root_header_changes() -> None:
    source = _source()
    layout = _parsed_layout(source)

    changed_prefix = source.replace('"Syntax version 2.23"', '"Syntax version 9.99"')
    prefix_layout = scan_layout(changed_prefix, layout)
    assert prefix_layout.unsafe_reason is not None
    assert prefix_layout.sections == ()

    changed_root = source.replace("DateCode_ 1", "DateCode_ 8", 1)
    root_layout = scan_layout(changed_root, layout)
    assert root_layout.unsafe_reason == "root header changed"
    assert root_layout.sections == ()


def test_unsafe_footer_change() -> None:
    source = _source()
    layout = _parsed_layout(source)

    changed_comment = _source(footer="ENDDEF (*different root comment*);")
    layout_comment = scan_layout(changed_comment, layout)
    assert layout_comment.unsafe_reason == "footer changed"
    assert len(layout_comment.sections) == len(layout.sections)

    changed_whitespace = _source() + "\n"
    layout_whitespace = scan_layout(changed_whitespace, layout)
    assert layout_whitespace.unsafe_reason == "footer changed"


def test_unsafe_section_change_opaque_change_and_declaration_add_remove() -> None:
    source = _source()
    layout = _parsed_layout(source)

    changed_kind = source.replace("MODULEPARAMETERS", "LOCALVARIABLES", 1)
    kind_layout = scan_layout(changed_kind, layout)
    assert kind_layout.unsafe_reason is not None

    changed_opaque = source.replace("   Local: integer := 1;", "   Local: integer := 2;")
    opaque_layout = scan_layout(changed_opaque, layout)
    assert opaque_layout.unsafe_reason is not None
    assert opaque_layout.sections[4].content_check != layout.sections[4].content_check

    added = _source(
        (
            *_ALL_BODY[:4],
            "   Added = RECORD DateCode_ 8",
            "      AddedField: integer;",
            "   ENDDEF;",
            *_ALL_BODY[4:],
        )
    )
    added_layout = scan_layout(added, layout)
    assert added_layout.unsafe_reason is not None

    removed = _source(_ALL_BODY[:1] + _ALL_BODY[4:])
    removed_layout = scan_layout(removed, layout)
    assert removed_layout.unsafe_reason is not None


def test_unsafe_malformed_and_unclosed_opaque_input() -> None:
    source = _source()
    layout = _parsed_layout(source)

    unclosed_comment = source.replace(
        "      Local = 1;",
        "      Local = 1; (* unclosed MODULECODE ENDDEF",
    )
    unclosed_layout = scan_layout(unclosed_comment, layout)
    assert unclosed_layout.unsafe_reason is not None

    malformed_variable = source.replace("   Param: integer;", "   Param integer;")
    variable_layout = scan_layout(malformed_variable, layout)
    assert variable_layout.unsafe_reason is not None

    malformed_modulecode = source.replace(
        "MODULECODE\n   EQUATIONBLOCK First :\n      Local = 1;",
        "MODULECODE ???",
    )
    modulecode_layout = scan_layout(malformed_modulecode, layout)
    assert modulecode_layout.unsafe_reason is not None

    trailing_garbage = source + "garbage\n"
    trailing_layout = scan_layout(trailing_garbage, layout)
    assert trailing_layout.unsafe_reason is not None


def test_layout_from_parsed_missing_spans_and_no_sections_are_unsafe() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)

    missing_root = layout_from_parsed(dataclasses.replace(picture, full_range=None), source)
    assert missing_root.unsafe_reason is not None
    assert missing_root.sections == ()

    bad_record = dataclasses.replace(picture.sections[0].declarations[0], declaration_span=None)
    bad_section = dataclasses.replace(picture.sections[0], declarations=[bad_record])
    bad_picture = dataclasses.replace(picture, sections=[bad_section, *picture.sections[1:]])
    missing_declaration = layout_from_parsed(bad_picture, source)
    assert missing_declaration.unsafe_reason is not None

    bad_span_section = dataclasses.replace(picture.sections[0], span=None)
    bad_span_picture = dataclasses.replace(picture, sections=[bad_span_section, *picture.sections[1:]])
    missing_section_span = layout_from_parsed(bad_span_picture, source)
    assert missing_section_span.unsafe_reason is not None

    no_sections_source = _source(body=())
    no_sections_picture = parse_source_text(no_sections_source, log_failures=False)
    no_sections = layout_from_parsed(no_sections_picture, no_sections_source)
    assert no_sections.unsafe_reason is not None
    assert no_sections.sections == ()


def test_incremental_subpackage_does_not_import_project_layer() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import sattline_parser.incremental; print('sattline_parser.project' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": str(_SRC)},
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


@pytest.fixture(scope="module")
def default_source() -> str:
    return _source()


@pytest.fixture(scope="module")
def default_picture(default_source: str) -> BasePicture:
    return parse_source_text(default_source, log_failures=False)


@pytest.fixture(scope="module")
def default_layout(default_picture: BasePicture, default_source: str) -> ScannedLayout:
    return layout_from_parsed(default_picture, default_source)


def test_cursor_peek_bounds_and_advance_past_end() -> None:
    token = scan_module._Token("symbol", ";", 4, 5)
    cursor = scan_module._Cursor([token])
    assert cursor.peek(-1) is None
    assert cursor.peek() is token
    assert cursor.peek(1) is None
    assert cursor.advance() is token
    with pytest.raises(scan_module._ScanError, match="unexpected end of source"):
        cursor.advance()


def test_token_classification_strings_and_opaque_tokens() -> None:
    is_name = scan_module._is_name_token
    assert is_name(scan_module._Token("name", "'Quoted'", 0, 8))
    assert is_name(scan_module._Token("word", "Ordinary", 0, 8))
    assert not is_name(scan_module._Token("word", "TYPEDEFINITIONS", 0, 15))
    assert not is_name(scan_module._Token("word", "ENDDEF", 0, 6))
    assert not is_name(scan_module._Token("symbol", ";", 0, 1))
    assert not is_name(scan_module._Token("number", "1", 0, 1))
    assert not is_name(scan_module._Token("comment", "(*c*)", 0, 5))
    assert not is_name(scan_module._Token("string", '"x"', 0, 3))
    assert not is_name(scan_module._Token("string_crlf", '"x', 0, 2))

    assert not scan_module._is_closed_string('"')
    assert not scan_module._is_closed_string('abc"')
    assert not scan_module._is_closed_string('"abc')
    assert scan_module._is_closed_string('"a""b"')
    assert not scan_module._is_closed_string('"a"b"')
    assert scan_module._is_closed_string('"plain"')

    assert scan_module._opaque_token("'Quoted'", "S", 0, 8) == scan_module._Token("name", "'Quoted'", 0, 8)
    assert scan_module._opaque_token("(*c*)", "C", 0, 5).kind == "comment"
    assert scan_module._opaque_token('"abc" x', "S", 0, 5).kind == "string"
    assert scan_module._opaque_token('"abc\n', "S", 0, 4).kind == "string_crlf"
    with pytest.raises(scan_module._ScanError, match="unterminated string at offset 0"):
        scan_module._opaque_token('"abc', "S", 0, 4)
    with pytest.raises(scan_module._ScanError, match="ambiguous opaque region at offset 0"):
        scan_module._opaque_token("abc", "S", 0, 3)


def test_opaque_region_overlap_and_code_token_datecode_prefix() -> None:
    assert scan_module._region_overlaps([], 0, 0, 5) is False
    assert scan_module._region_overlaps([("S", 10, 12)], 0, 0, 5) is False
    assert scan_module._region_overlaps([("S", 0, 1), ("S", 20, 25)], 0, 5, 10) is False
    assert scan_module._region_overlaps([("S", 5, 10)], 0, 5, 10) is True
    assert scan_module._region_overlaps([("S", 0, 2), ("S", 5, 10)], 1, 5, 10) is True

    assert scan_module._datecode_prefix_end("DateCode_2", 0, [], 0) == 9
    assert scan_module._datecode_prefix_end("DateCode_2", 0, [("S", 2, 4)], 0) is None
    assert scan_module._datecode_prefix_end("DateCode_ 2", 0, [], 0) is None
    assert scan_module._datecode_prefix_end("DateCode_", 0, [], 0) is None

    token, next_index = scan_module._code_token("DateCode_2", 0, [], 0)
    assert token == scan_module._Token("word", "DateCode_", 0, 9)
    assert next_index == 9
    with pytest.raises(scan_module._ScanError, match="unrecognized character"):
        scan_module._code_token("@", 0, [], 0)


def test_tokenizer_rejects_unmatched_comment_terminator() -> None:
    with pytest.raises(scan_module._ScanError, match="unmatched comment terminator"):
        scan_module._tokenize("*)")


def test_tokenizer_rejects_misaligned_opaque_regions(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_regions(_text: str) -> list[tuple[str, int, int]]:
        return [("C", 0, 2), ("C", 1, 4)]

    def fake_comments(_text: str) -> list[tuple[int, int]]:
        return [(0, 2), (1, 4)]

    monkeypatch.setattr(scan_module, "scan_opaque_regions", fake_regions)
    monkeypatch.setattr(scan_module, "closed_comment_spans", fake_comments)
    with pytest.raises(scan_module._ScanError, match="opaque region misalignment at offset 2"):
        scan_module._tokenize("abcdef")


def test_scanner_name_and_keyword_error_branches() -> None:
    scanner = scan_module._Scanner("Name")
    cursor = scan_module._Cursor(scanner.tokens)
    with pytest.raises(scan_module._ScanError, match="expected 'Invocation'"):
        scanner._expect_keyword(cursor, "Invocation")

    empty = scan_module._Scanner("")
    with pytest.raises(scan_module._ScanError, match="expected 'Invocation' at offset 0"):
        empty._expect_keyword(scan_module._Cursor(empty.tokens), "Invocation")

    with pytest.raises(scan_module._ScanError, match="expected module name at end of source"):
        empty._consume_name(scan_module._Cursor(empty.tokens), "module name")

    symbol = scan_module._Scanner(";")
    with pytest.raises(scan_module._ScanError, match="expected module name at offset 0"):
        symbol._consume_name(scan_module._Cursor(symbol.tokens), "module name")


def test_scanner_balanced_group_error_branches() -> None:
    unclosed = scan_module._Scanner("(")
    with pytest.raises(scan_module._ScanError, match="unclosed parenthesis in test"):
        unclosed._consume_balanced_group(
            scan_module._Cursor(unclosed.tokens),
            context="test",
            allow_nested=True,
        )

    nested_source = "( ( ) )"
    nested = scan_module._Scanner(nested_source)
    with pytest.raises(scan_module._ScanError, match="nested parenthesis in test"):
        nested._consume_balanced_group(
            scan_module._Cursor(nested.tokens),
            context="test",
            allow_nested=False,
        )

    allowed_nested = scan_module._Scanner(nested_source)
    inner = allowed_nested._consume_balanced_group(
        scan_module._Cursor(allowed_nested.tokens),
        context="test",
        allow_nested=True,
    )
    assert [token.value for token in inner] == ["(", ")"]

    comment = scan_module._Scanner("( (*c*) )")
    with pytest.raises(scan_module._ScanError, match="comment inside test"):
        comment._consume_balanced_group(
            scan_module._Cursor(comment.tokens),
            context="test",
            allow_nested=False,
        )

    string_crlf = scan_module._Scanner('( "abc\n )')
    with pytest.raises(scan_module._ScanError, match="unterminated string inside test"):
        string_crlf._consume_balanced_group(
            scan_module._Cursor(string_crlf.tokens),
            context="test",
            allow_nested=False,
        )

    empty_group = scan_module._Scanner("( )")
    with pytest.raises(scan_module._ScanError, match="empty parenthesis group in test"):
        empty_group._consume_balanced_group(
            scan_module._Cursor(empty_group.tokens),
            context="test",
            allow_nested=False,
        )


def test_parse_datecode_error_branches() -> None:
    no_date = scan_module._Scanner("NoDate")
    assert no_date._parse_datecode(scan_module._Cursor(no_date.tokens)) is None

    for text in ("DateCode_", "DateCode_ Foo", "DateCode_ 1_2"):
        scanner = scan_module._Scanner(text)
        with pytest.raises(scan_module._ScanError, match="datecode prefix without digits"):
            scanner._parse_datecode(scan_module._Cursor(scanner.tokens))

    invalid_digits = scan_module._Scanner("")
    cursor = scan_module._Cursor(
        [
            scan_module._Token("word", "DateCode_", 0, 9),
            scan_module._Token("number", "²", 10, 11),
        ]
    )
    with pytest.raises(scan_module._ScanError, match="invalid datecode at offset 10"):
        invalid_digits._parse_datecode(cursor)


def test_validate_options_group_all_branches() -> None:
    validate = scan_module._Scanner("")._validate_options_group
    tokenize = scan_module._tokenize

    with pytest.raises(scan_module._ScanError, match="empty module options"):
        validate([], allow_frame=False)
    with pytest.raises(scan_module._ScanError, match="nested parenthesis in module options"):
        validate(tokenize("( )"), allow_frame=False)
    with pytest.raises(scan_module._ScanError, match="unexpected frame option"):
        validate(tokenize("Frame_Module"), allow_frame=False)

    assert validate(tokenize("Frame_Module"), allow_frame=True) == (True, 1)
    with pytest.raises(scan_module._ScanError, match="unexpected token in module options"):
        validate(tokenize("Foo"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="expected '=' after GroupConn"):
        validate(tokenize("GroupConn"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="expected '=' after GroupConn"):
        validate(tokenize("GroupConn Foo"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="expected variable name in module options"):
        validate(tokenize("GroupConn ="), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="expected variable name in module options"):
        validate(tokenize("GroupConn = ;"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match=r"expected name after '\.' in module options"):
        validate(tokenize("GroupConn = A . ;"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="expected New or Old state suffix in module options"):
        validate(tokenize("GroupConn = A : Bad"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="trailing comma in module options"):
        validate(tokenize("GroupConn = A ,"), allow_frame=True)
    with pytest.raises(scan_module._ScanError, match="unexpected token in module options"):
        validate(tokenize("Frame_Module Foo"), allow_frame=True)

    assert validate(tokenize("GroupConn = A"), allow_frame=True) == (False, 1)
    assert validate(tokenize("GroupConn = GLOBAL A . B : New"), allow_frame=True) == (False, 1)
    assert validate(tokenize("GroupConn = A : Old , Frame_Module"), allow_frame=True) == (True, 2)
    assert validate(tokenize("Frame_Module GroupConn = A"), allow_frame=True) == (True, 2)
    assert validate(tokenize("GroupConn = A Frame_Module"), allow_frame=True) == (True, 2)
    assert validate(tokenize("GroupConn = A, Frame_Module"), allow_frame=True) == (True, 2)


def test_ast_layout_invalid_spans_and_unsupported_nodes() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    source_length = len(source)

    invalid_line = layout_from_parsed(dataclasses.replace(picture, full_range=SourceSpan(0, 1, 0, 1)), source)
    assert invalid_line.unsafe_reason is not None
    assert "invalid start position" in invalid_line.unsafe_reason
    invalid_column = layout_from_parsed(dataclasses.replace(picture, full_range=SourceSpan(0, 1, 1, 0)), source)
    assert invalid_column.unsafe_reason is not None
    assert "invalid start position" in invalid_column.unsafe_reason

    out_of_bounds = layout_from_parsed(
        dataclasses.replace(picture, full_range=SourceSpan(-1, source_length, 1, 1)),
        source,
    )
    assert out_of_bounds.unsafe_reason is not None
    assert "out of bounds" in out_of_bounds.unsafe_reason

    empty = layout_from_parsed(dataclasses.replace(picture, full_range=SourceSpan(5, 5, 1, 1)), source)
    assert empty.unsafe_reason is not None
    assert "empty or reversed" in empty.unsafe_reason

    with pytest.raises(scan_module._LayoutError, match="unsupported declaration node"):
        scan_module._ast_declaration_info(object())


def test_ast_container_children_aggregate_base_picture() -> None:
    record = DataType("Rec", None, None)
    module_type = ModuleTypeDef("Type")
    instance = ModuleTypeInstance(ModuleHeader("Inst"), "Type")
    aggregate = BasePicture(
        ModuleHeader("Base"),
        datatype_defs=[record],
        moduletype_defs=[module_type],
        submodules=[instance],
    )
    assert scan_module._ast_container_children(aggregate) == [record, module_type, instance]


def test_ast_layout_rejects_invalid_declaration_and_section_layouts() -> None:
    source = _source()
    picture = parse_source_text(source, log_failures=False)
    sections = picture.sections
    record_section = sections[0]
    moduletype_section = sections[1]
    moduletype_declaration = moduletype_section.declarations[0]

    mismatched = layout_from_parsed(
        dataclasses.replace(
            picture,
            sections=[
                dataclasses.replace(record_section, declarations=[moduletype_declaration]),
                *sections[1:],
            ],
        ),
        source,
    )
    assert mismatched.unsafe_reason is not None
    assert "mismatched declaration kind" in mismatched.unsafe_reason

    reversed_declarations = layout_from_parsed(
        dataclasses.replace(
            picture,
            sections=[
                dataclasses.replace(record_section, declarations=list(reversed(record_section.declarations))),
                *sections[1:],
            ],
        ),
        source,
    )
    assert reversed_declarations.unsafe_reason is not None
    assert "declarations in section 0 are out of order" in reversed_declarations.unsafe_reason

    no_kind = layout_from_parsed(
        dataclasses.replace(
            picture,
            sections=[
                dataclasses.replace(record_section, definitions_kind=None),
                *sections[1:],
            ],
        ),
        source,
    )
    assert no_kind.unsafe_reason is not None
    assert "no definitions kind" in no_kind.unsafe_reason

    unknown_kind = layout_from_parsed(
        dataclasses.replace(
            picture,
            sections=[
                dataclasses.replace(record_section, kind="unknown"),
                *sections[1:],
            ],
        ),
        source,
    )
    assert unknown_kind.unsafe_reason is not None
    assert "unknown section kind" in unknown_kind.unsafe_reason

    reversed_sections = layout_from_parsed(
        dataclasses.replace(picture, sections=list(reversed(sections))),
        source,
    )
    assert reversed_sections.unsafe_reason is not None
    assert "out of order" in reversed_sections.unsafe_reason

    outer_type = moduletype_section.declarations[0]
    assert isinstance(outer_type, ModuleTypeDef)
    assert outer_type.declaration_span is not None
    outer_start = outer_type.declaration_span.start
    inner_submodules = next(section for section in outer_type.sections if section.kind == "submodules")
    inner_instance = inner_submodules.submodules[0]
    assert isinstance(inner_instance, ModuleTypeInstance)
    assert inner_instance.full_range is not None
    moved_instance = dataclasses.replace(
        inner_instance,
        full_range=SourceSpan(outer_start, inner_instance.full_range.end, 1, 1),
    )
    moved_submodules = dataclasses.replace(inner_submodules, submodules=[moved_instance])
    moved_outer = dataclasses.replace(
        outer_type,
        sections=[moved_submodules if section is inner_submodules else section for section in outer_type.sections],
    )
    moved_section = dataclasses.replace(moduletype_section, declarations=[moved_outer])
    moved_picture = dataclasses.replace(
        picture,
        sections=[record_section, moved_section, *sections[2:]],
    )
    nested = layout_from_parsed(moved_picture, source)
    assert nested.unsafe_reason is not None
    assert "out of order" in nested.unsafe_reason


def test_section_checks_rejects_overlapping_declarations() -> None:
    first = ScannedDeclaration(
        kind=DeclarationKind.RECORD,
        name="First",
        path_key=("TYPEDEF:FIRST",),
        qualified_path_key=(("TYPEDEF:FIRST", 0),),
        path_spelling=("TypeDef:First",),
        start=0,
        end=4,
        datecode=None,
        moduletype_name=None,
        children=(),
        section_index=0,
    )
    second = dataclasses.replace(first, name="Second", start=2, end=6)
    with pytest.raises(scan_module._LayoutError, match="section declarations are out of order"):
        scan_module._section_checks("abcdef", start=0, end=6, declarations=(first, second))


def test_parse_init_value_all_branches() -> None:
    def run(text: str) -> tuple[scan_module._Scanner, scan_module._Cursor]:
        scanner = scan_module._Scanner(text)
        return scanner, scan_module._Cursor(scanner.tokens)

    valid = (
        "Default",
        'Time_Value "1h"',
        'Duration_Value "1s"',
        '"text"',
        "True",
        "+5",
        "-5",
        "1.5",
        "1E5",
        "1E 5",
        "1E+5",
        "1E-5",
        "-1.5E+2",
    )
    for text in valid:
        scanner, cursor = run(text)
        scanner._parse_init_value(cursor)
        assert cursor.peek() is None, text

    invalid = (
        ("", "expected variable initial value at end of source"),
        ("(*comment*) 1", "unexpected comment in variable initial value"),
        ("Time_Value", "expected string after duration or time keyword"),
        ("Duration_Value 5", "expected string after duration or time keyword"),
        ('"unterminated\n', "unterminated string in variable initial value"),
        ("Foo", "invalid variable initial value"),
        ("+", "expected numeric value at offset 1"),
        ("+Foo", "expected numeric value at offset 1"),
        ("1.", "expected fractional digits in variable initial value"),
        ("1.Foo", "expected fractional digits in variable initial value"),
        ("1E+;", "expected exponent digits in variable initial value"),
        ("1E+", "expected exponent digits in variable initial value"),
        ("1E+Bad", "expected exponent digits in variable initial value"),
    )
    for text, message in invalid:
        scanner, cursor = run(text)
        with pytest.raises(scan_module._ScanError, match=message):
            scanner._parse_init_value(cursor)

    scanner, cursor = run("1E5x")
    scanner._parse_init_value(cursor)
    assert cursor.peek() is not None


def test_parse_body_requires_nested_section_index() -> None:
    scanner = scan_module._Scanner("MODULEPARAMETERS A: integer;")
    cursor = scan_module._Cursor(scanner.tokens)
    with pytest.raises(scan_module._ScanError, match="nested section index is missing"):
        scanner._parse_body(
            cursor,
            parent_path_key=(),
            parent_path_spelling=(),
            parent_qualified_path_key=(),
            top_level=False,
            section_index=None,
        )


def test_root_terminator_rejects_non_enddef_token() -> None:
    scanner = scan_module._Scanner("Trailing")
    cursor = scan_module._Cursor(scanner.tokens)
    with pytest.raises(scan_module._ScanError, match="unexpected trailing content"):
        scanner._parse_root_terminator(cursor)


def test_scanner_accepts_comments_coordinates_options_and_variables() -> None:
    body = (
        "SUBMODULES",
        "   Commented (* after name *) Invocation (* after keyword *) "
        "( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 4",
        "   MODULEPARAMETERS",
        "      ParamA, ParamB: GLOBAL integer Const State Secure OpSave;",
        "   LOCALVARIABLES",
        "      Defaulted: integer := Default;",
        '      TimeVal: Time_Value := Time_Value "1h";',
        '      DurVal: Duration_Value := Duration_Value "1s";',
        '      StrVal: string := "text";',
        "      BoolVal: boolean := True;",
        "      RealVal: real := -1.5E+2;",
        "      ExpVal: real := 1E5;",
        "   ENDDEF;",
        "   InstA Invocation : SomeType ( P => 1 ) ;",
    )
    source = _source(body)
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)
    assert layout.unsafe_reason is None
    assert scan_layout(source, layout) == layout
    section = layout.sections[0]
    assert section.kind == "submodules"
    assert [(declaration.name, declaration.kind) for declaration in section.declarations] == [
        ("Commented", DeclarationKind.MODULE),
        ("InstA", DeclarationKind.MODULE_INSTANCE),
    ]
    assert section.declarations[0].datecode == 4


def test_scanner_accepts_private_moduletype_options_and_plain_enddef() -> None:
    body = (
        "TYPEDEFINITIONS",
        "   PlainType = MODULEDEFINITION DateCode_ 2 ENDDEF;",
        "   PrivateType = PRIVATE_ MODULEDEFINITION DateCode_ 3 (GroupConn = GLOBAL Source.Field : Old) ENDDEF (*c*);",
    )
    source = _source(body)
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)
    assert layout.unsafe_reason is None
    assert scan_layout(source, layout) == layout
    section = layout.sections[0]
    assert section.kind == "definitions"
    assert section.definitions_kind == "moduletype"
    assert [(declaration.name, declaration.kind) for declaration in section.declarations] == [
        ("PlainType", DeclarationKind.MODULE_TYPE),
        ("PrivateType", DeclarationKind.MODULE_TYPE),
    ]


@pytest.mark.parametrize("keyword", ["SEQUENCE", "OPENSEQUENCE", "EQUATIONBLOCK", "EQUATIONS"])
def test_scanner_accepts_each_modulecode_leading_keyword(keyword: str, default_layout: ScannedLayout) -> None:
    result = scan_layout(_source(("MODULECODE", f"   {keyword}")), default_layout)
    assert result.unsafe_reason is not None
    assert result.sections
    assert result.sections[0].kind == "modulecode"


def test_scanner_accepts_empty_modulecode_section(default_layout: ScannedLayout) -> None:
    result = scan_layout(_source(("MODULECODE",)), default_layout)
    assert result.unsafe_reason is not None
    assert result.sections
    assert result.sections[0].kind == "modulecode"
    assert result.sections[0].declarations == ()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (("TYPEDEFINITIONS", ";"), "unexpected token in definitions section"),
        (
            (
                "TYPEDEFINITIONS",
                "   A = RECORD ENDDEF;",
                "   B = MODULEDEFINITION ENDDEF;",
            ),
            "mixed declaration kinds in definitions section",
        ),
        (("TYPEDEFINITIONS",), "definitions section has no declarations"),
        (("SUBMODULES", "   123"), "unexpected token in submodules section"),
        (("SUBMODULES",), "submodules section has no entries"),
        (("MODULEPARAMETERS",), "moduleparameters section has no variables"),
        (
            ("TYPEDEFINITIONS", "   Bad = PRIVATE_ RECORD DateCode_ 1 ENDDEF;"),
            "invalid record header",
        ),
        (
            ("TYPEDEFINITIONS", '   Bad "desc" = MODULEDEFINITION DateCode_ 1 ENDDEF;'),
            "invalid module type header",
        ),
        (("TYPEDEFINITIONS", "   Bad = UNKNOWN DateCode_ 1;"), "unexpected declaration kind"),
        (
            ("TYPEDEFINITIONS", '   Bad "unterminated', "   = RECORD ENDDEF;"),
            "unterminated record description",
        ),
        (
            (
                "TYPEDEFINITIONS",
                "   Bad = MODULEDEFINITION DateCode_ 2 (GroupConn = A) (GroupConn = B)",
            ),
            "too many module option groups",
        ),
        (
            (
                "TYPEDEFINITIONS",
                "   Bad = MODULEDEFINITION DateCode_ 2 (GroupConn = A GroupConn = B)",
            ),
            "module type options accept one group connection",
        ),
        (
            ("MODULECODE", "   ( MODULECODE"),
            "section keyword inside parentheses in modulecode section",
        ),
        (("MODULECODE", "   )"), "unmatched ')' in modulecode section"),
        (
            ("MODULEDEF", "ClippingBounds"),
            "moduledef section does not start with ClippingBounds",
        ),
        (
            ("MODULEDEF", "NotClipping = ( )"),
            "moduledef section does not start with ClippingBounds",
        ),
        (
            ("MODULEDEF", "ClippingBounds = ;"),
            "moduledef section does not start with ClippingBounds",
        ),
        (
            ("MODULECODE", "   Foo"),
            "modulecode section has unexpected leading token",
        ),
        (
            (
                "TYPEDEFINITIONS",
                "   Type = MODULEDEFINITION DateCode_ 2",
                "   BOGUS",
                "   ENDDEF;",
            ),
            "unexpected token at offset",
        ),
        (("BOGUS",), "root body does not start with a section"),
        (
            ("SUBMODULES", "   Bad MissingKeyword : SomeType ;"),
            "expected 'Invocation'",
        ),
        (
            ("SUBMODULES", "   Bad Invocation : ;"),
            "expected module type name",
        ),
    ],
)
def test_scanner_reports_malformed_body(
    body: tuple[str, ...],
    expected: str,
    default_layout: ScannedLayout,
) -> None:
    result = scan_layout(_source(body), default_layout)
    assert result.unsafe_reason is not None
    assert expected in result.unsafe_reason
    assert result.sections == ()


def test_scanner_reports_eof_and_truncated_sources(
    default_source: str,
    default_layout: ScannedLayout,
) -> None:
    prefix = default_source[: default_layout.header_end]
    cases = (
        (prefix + "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n", "record is missing ENDDEF"),
        (prefix + "TYPEDEFINITIONS\n   Bad =", "missing declaration kind at end of source"),
        (prefix + "SUBMODULES\n   Bad Invocation :", "missing submodule invocation after ':'"),
        (prefix + "SUBMODULES\n   Bad", "expected 'Invocation' at offset"),
        (prefix + "MODULEPARAMETERS\n   A,", "expected variable name at end of source"),
        (prefix + "MODULECODE\n   (", "unclosed parenthesis in modulecode section"),
    )
    for source, expected in cases:
        result = scan_layout(source, default_layout)
        assert result.unsafe_reason is not None
        assert expected in result.unsafe_reason
        assert result.sections == ()

    truncated = default_source[: default_source.index("ENDDEF (*BasePicture*);")]
    result = scan_layout(truncated, default_layout)
    assert result.unsafe_reason == "footer changed"
    assert result.sections == default_layout.sections


def test_scanner_accepts_plain_root_enddef_footer() -> None:
    source = _source(footer="ENDDEF;")
    layout = _parsed_layout(source)
    assert layout.unsafe_reason is None
    assert scan_layout(source, layout) == layout


def test_scan_layout_rejects_invalid_previous_bounds_and_unsafe_previous(
    default_source: str,
    default_layout: ScannedLayout,
) -> None:
    low_root = scan_layout(default_source, dataclasses.replace(default_layout, root_body_start=-1))
    assert low_root.unsafe_reason == "previous root body start is out of bounds"
    assert low_root.sections == ()

    high_root = scan_layout(
        default_source,
        dataclasses.replace(default_layout, root_body_start=len(default_source) + 1),
    )
    assert high_root.unsafe_reason == "previous root body start is out of bounds"

    low_header = scan_layout(
        default_source,
        dataclasses.replace(default_layout, header_end=default_layout.root_body_start - 1),
    )
    assert low_header.unsafe_reason == "previous root header end is out of bounds"

    high_header = scan_layout(
        default_source,
        dataclasses.replace(default_layout, header_end=len(default_source) + 1),
    )
    assert high_header.unsafe_reason == "previous root header end is out of bounds"

    unsafe_previous = scan_layout(
        default_source,
        dataclasses.replace(default_layout, unsafe_reason="old failure"),
    )
    assert unsafe_previous.unsafe_reason == "previous layout is unsafe: old failure"
    assert unsafe_previous.sections == ()


def test_scan_layout_missing_or_misplaced_root_section(
    default_source: str,
    default_layout: ScannedLayout,
) -> None:
    prefix = default_source[: default_layout.header_end]
    missing = scan_layout(prefix, default_layout)
    assert missing.unsafe_reason == "missing section at root header end"
    assert missing.sections == ()

    shifted = scan_layout(prefix + "   " + default_source[default_layout.header_end :], default_layout)
    assert shifted.unsafe_reason == "missing section at root header end"

    misplaced = scan_layout(prefix + "BOGUS " + default_source[default_layout.header_end :], default_layout)
    assert misplaced.unsafe_reason is not None
    assert "root body does not start with a section" in misplaced.unsafe_reason


def test_scan_layout_detects_section_count_and_definitions_kind_change() -> None:
    source = _source()
    previous = _parsed_layout(source)
    shorter = scan_layout(_source(_ALL_BODY[:-3]), previous)
    assert shorter.unsafe_reason == "section count changed"
    assert len(shorter.sections) == len(previous.sections) - 1

    changed_body = (
        "TYPEDEFINITIONS",
        "   OnlyType = MODULEDEFINITION DateCode_ 2",
        "   ENDDEF (*only*);",
        *_ALL_BODY[7:],
    )
    changed = scan_layout(_source(changed_body), previous)
    assert changed.unsafe_reason == "section definitions kind changed at index 0"


def test_layout_mismatch_reports_each_structural_difference(default_layout: ScannedLayout) -> None:
    def mismatch(current: ScannedLayout) -> str | None:
        return scan_module._layout_mismatch(default_layout, current)

    sections = default_layout.sections
    assert mismatch(dataclasses.replace(default_layout, sections=sections[:-1])) == "section count changed"
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[dataclasses.replace(sections[0], kind="modulecode"), *sections[1:]],
            )
        )
        == "section kind changed at index 0"
    )
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[
                    dataclasses.replace(sections[0], definitions_kind="moduletype"),
                    *sections[1:],
                ],
            )
        )
        == "section definitions kind changed at index 0"
    )
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[dataclasses.replace(sections[0], head_check="changed"), *sections[1:]],
            )
        )
        == "section head changed at index 0"
    )
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[dataclasses.replace(sections[0], gap_checks=("changed",)), *sections[1:]],
            )
        )
        == "section gaps changed at index 0"
    )
    opaque = sections[3]
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[
                    *sections[:3],
                    dataclasses.replace(opaque, content_check="changed"),
                    *sections[4:],
                ],
            )
        )
        == "opaque section changed at index 3"
    )
    record_section = sections[0]
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[
                    dataclasses.replace(
                        record_section,
                        declarations=record_section.declarations[:-1],
                    ),
                    *sections[1:],
                ],
            )
        )
        == "declaration count changed in section 0"
    )
    changed_declaration = dataclasses.replace(
        record_section.declarations[0],
        path_key=("CHANGED",),
        qualified_path_key=(("CHANGED", 0),),
    )
    assert (
        mismatch(
            dataclasses.replace(
                default_layout,
                sections=[
                    dataclasses.replace(
                        record_section,
                        declarations=[changed_declaration, *record_section.declarations[1:]],
                    ),
                    *sections[1:],
                ],
            )
        )
        == "declaration identity changed at section 0, declaration 0"
    )


def test_scan_layout_reports_deep_nesting(
    default_source: str,
    default_layout: ScannedLayout,
) -> None:
    prefix = default_source[: default_layout.header_end]
    depth = 700
    lines = ["TYPEDEFINITIONS"]
    for index in range(depth):
        lines.append(f"   T{index} = MODULEDEFINITION DateCode_ {index + 2}")
        if index + 1 < depth:
            lines.append("   TYPEDEFINITIONS")
    lines.extend(["   ENDDEF;"] * depth)
    deep_source = prefix + "\n".join(lines) + "\nENDDEF (*BasePicture*);\n"
    result = scan_layout(deep_source, default_layout)
    assert result.unsafe_reason == "nesting is too deep to scan"
    assert result.sections == ()
