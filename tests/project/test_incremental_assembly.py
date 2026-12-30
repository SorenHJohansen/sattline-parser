"""Focused tests for the Phase 2 incremental parse assembly layer."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from sattline_parser import parse_source_text, semantic_diff, semantic_fingerprint
from sattline_parser.incremental.fragment import DeclarationFragment
from sattline_parser.incremental.rebase import map_ast_spans, rebase_ast
from sattline_parser.incremental.scan import ScannedDeclaration, ScannedLayout, ScannedSection
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeComment,
    DataType,
    Equation,
    ModuleCode,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SLExpression,
    SourceSpan,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.walk import walk
from sattline_parser.preprocessing import SCANNER_TOKENS
from sattline_parser.project import (
    FragmentASTCache,
    FragmentDecision,
    IncrementalParseResult,
    LoadMode,
    build_fragment_state,
    parse_source_bytes_incremental,
)
from sattline_parser.project import fragment_cache as fc
from sattline_parser.project import incremental as incmod
from sattline_parser.revisions import DeclarationKind
from sattline_parser.serialization import to_jsonable
from sattline_parser.source_document import SourceDocument
from sattline_parser.source_io import MAX_SOURCE_DEPTH, parse_source_bytes

# ---------------------------------------------------------------------------
# Synthetic source fixtures
# ---------------------------------------------------------------------------


def _source(
    *,
    newline: str = "\n",
    base_datecode: int | None = 1,
    rec_a_datecode: int | None = 2,
    rec_a_fields: tuple[str, ...] = ("Field: integer;",),
    rec_a_comment: str = "rec A",
    rec_b_datecode: int | None = 3,
    outer_type_datecode: int | None = 4,
    inner_datecode: int | None = 5,
    inner_fields: tuple[str, ...] = ("InnerField: integer;",),
    single_datecode: int = 7,
    deep_datecode: int | None = 8,
    deep_fields: tuple[str, ...] = ("Deep: integer;",),
    frame_datecode: int = 9,
    instance_text: str = "InstA Invocation : OuterType (P => 1);",
    opaque_order: tuple[str, ...] = ("parameters", "locals"),
    modulecode_expr: str = "RootLocal = 1;",
    extra_record: bool = False,
    rename_rec_b: bool = False,
) -> str:
    base_dc = "" if base_datecode is None else f" DateCode_ {base_datecode}"
    rec_a_dc = "" if rec_a_datecode is None else f" DateCode_ {rec_a_datecode}"
    rec_b_dc = "" if rec_b_datecode is None else f" DateCode_ {rec_b_datecode}"
    outer_dc = "" if outer_type_datecode is None else f" DateCode_ {outer_type_datecode}"
    inner_dc = "" if inner_datecode is None else f" DateCode_ {inner_datecode}"
    deep_dc = "" if deep_datecode is None else f" DateCode_ {deep_datecode}"
    rec_b_name = "RecC" if rename_rec_b else "RecB"
    lines: list[str] = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: IncrementalAssembly"',
        f"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION{base_dc}",
        "TYPEDEFINITIONS",
        f"   RecA = RECORD{rec_a_dc}",
        *(f"      {field}" for field in rec_a_fields),
        f"   ENDDEF (* {rec_a_comment} *);",
        f"   {rec_b_name} = RECORD{rec_b_dc}",
        "      Other: integer;",
        "   ENDDEF (* rec B *);",
    ]
    if extra_record:
        lines.extend(
            [
                "   RecC = RECORD DateCode_ 10",
                "      ExtraRecordField: integer;",
                "   ENDDEF (* rec C *);",
            ]
        )
    lines.extend(
        [
            "TYPEDEFINITIONS",
            f"   OuterType (* type desc *) = MODULEDEFINITION{outer_dc}",
            "   TYPEDEFINITIONS",
            f"      InnerRec = RECORD{inner_dc}",
            *(f"         {field}" for field in inner_fields),
            "      ENDDEF (* inner rec *);",
            "   SUBMODULES",
            "      InnerInst Invocation : OuterType (P => 1);",
            "      InnerSingle Invocation : MODULEDEFINITION DateCode_ 6",
            "      ENDDEF (* inner single *);",
            "   ENDDEF (* outer type *);",
            "SUBMODULES",
            f"   SingleA Invocation : MODULEDEFINITION DateCode_ {single_datecode}",
            "   TYPEDEFINITIONS",
            f"      DeepRec = RECORD{deep_dc}",
            *(f"         {field}" for field in deep_fields),
            "      ENDDEF (* deep rec *);",
            "   ENDDEF (* single A *);",
            f"   FrameA Invocation : MODULEDEFINITION DateCode_ {frame_datecode} (Frame_Module)",
            "   ENDDEF (* frame A *);",
            f"   {instance_text}",
        ]
    )
    opaque_blocks: dict[str, list[str]] = {
        "parameters": ["MODULEPARAMETERS", "   RootParam: integer;"],
        "locals": ["LOCALVARIABLES", "   RootLocal: integer := 1;"],
        "extra_params": ["MODULEPARAMETERS", "   ExtraParam: integer;"],
    }
    for name in opaque_order:
        lines.extend(opaque_blocks[name])
    lines.extend(
        [
            "MODULEDEF",
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            "MODULECODE",
            "   EQUATIONBLOCK RootEq :",
            "      (* root code comment *)",
            f"      {modulecode_expr}",
            "ENDDEF (* BasePicture *);",
        ]
    )
    return newline.join(lines) + newline


def _parse_full(source: str) -> BasePicture:
    return parse_source_text(source, log_failures=False)


def _node_span(node: object) -> tuple[int, int, int, int] | None:
    for attribute in ("span", "declaration_span", "full_range"):
        value = getattr(node, attribute, None)
        if isinstance(value, SourceSpan):
            return (value.start, value.end, value.line, value.column)
    return None


def _walk_signature(picture: BasePicture) -> list[tuple[object, ...]]:
    signature: list[tuple[object, ...]] = []
    for event in walk(picture):
        node = event.node
        comment_text = node.text if isinstance(node, CodeComment) else None
        section_kind = (node.kind, node.definitions_kind, node.span) if isinstance(node, ModuleSection) else None
        signature.append(
            (
                type(node).__name__,
                event.relation,
                event.field,
                event.indices,
                _node_span(node),
                comment_text,
                section_kind,
            )
        )
    return signature


def _all_spans(picture: BasePicture) -> list[tuple[int, int, int, int]]:
    spans: list[tuple[int, int, int, int]] = []

    def collect(span: SourceSpan) -> SourceSpan:
        spans.append((span.start, span.end, span.line, span.column))
        return span

    map_ast_spans(picture, collect)
    return sorted(spans)


def _assert_exact_equivalence(incremental: BasePicture, full: BasePicture) -> None:
    assert to_jsonable(incremental) == to_jsonable(full)
    assert semantic_fingerprint(incremental) == semantic_fingerprint(full)
    assert not semantic_diff(incremental, full).changed
    assert _walk_signature(incremental) == _walk_signature(full)
    assert _all_spans(incremental) == _all_spans(full)


def _write(path: Path, source: str) -> bytes:
    raw = source.encode("cp1252")
    path.write_bytes(raw)
    return raw


def _seed_cache(
    tmp_path: Path,
    source: str,
    *,
    mode: LoadMode | str = "draft",
    filename: str = "Prog.s",
) -> tuple[Path, FragmentASTCache, IncrementalParseResult]:
    path = tmp_path / filename
    _write(path, source)
    cache = FragmentASTCache(tmp_path / "cache")
    result = parse_source_bytes_incremental(
        source.encode("cp1252"),
        source_path=path,
        mode=mode,
        cache=cache,
    )
    assert result.used_incremental is False
    assert result.fallback_reason == "no-cached-state"
    assert result.state is not None
    assert cache.save_state(path, mode.value if isinstance(mode, LoadMode) else mode, result.state)
    return path, cache, result


def _incremental_edit(
    path: Path,
    cache: FragmentASTCache,
    source: str,
    *,
    mode: LoadMode | str = "draft",
) -> IncrementalParseResult:
    raw = _write(path, source)
    return parse_source_bytes_incremental(raw, source_path=path, mode=mode, cache=cache)


def _decisions_by_name(result: IncrementalParseResult) -> dict[str, FragmentDecision]:
    return {decision.name: decision for decision in result.decisions}


def _spy_fragment_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[DeclarationKind, str]]:
    original = incmod.parse_declaration_fragment
    calls: list[tuple[DeclarationKind, str]] = []

    def spy(fragment_text: str, kind: DeclarationKind) -> DeclarationFragment:
        calls.append((kind, fragment_text))
        return original(fragment_text, kind)

    monkeypatch.setattr(incmod, "parse_declaration_fragment", spy)
    return calls


def _encode_coded(text: str) -> bytes:
    header = b"\x80 3.1"
    raw = bytearray()
    for key_index, character in enumerate(text):
        plain = ord(character) & 0x7F
        key = (7 * key_index + 8) % 128
        raw.append(((plain ^ key) & 0x7F) | 0x80)
    payload = bytearray()
    for start in range(0, len(raw), 100):
        block = raw[start : start + 100]
        block += b"\x01" * (100 - len(block))
        payload.extend(block)
        payload.extend(b"\r\n")
    return header + b"\r\n" + bytes(payload)


def _compress_source(source: str) -> str:
    compressed = source.replace('"Syntax version 2.23"', '"Syntax version 2.23 C"', 1)
    reverse = {
        word.lower(): code for code, word in SCANNER_TOKENS.items() if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", word)
    }
    pattern = re.compile(
        r"\b(?:" + "|".join(re.escape(word) for word in sorted(reverse, key=len, reverse=True)) + r")\b",
        re.IGNORECASE,
    )
    return pattern.sub(lambda match: reverse[match.group(0).lower()], compressed)


# ---------------------------------------------------------------------------
# Equivalence across edits
# ---------------------------------------------------------------------------


def test_unchanged_file_reuses_all_sections_without_fragment_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source()
    path, cache, _seeded = _seed_cache(tmp_path, source)
    calls = _spy_fragment_parser(monkeypatch)

    result = parse_source_bytes_incremental(
        source.encode("cp1252"),
        source_path=path,
        mode="draft",
        cache=cache,
    )

    assert result.used_incremental is True
    assert result.fallback_reason is None
    assert calls == []
    assert result.reparsed_count == 0
    assert result.reused_count == len(result.decisions) == 6
    assert {decision.outcome for decision in result.decisions} == {"reused"}
    assert {decision.reason for decision in result.decisions} == {"unchanged-section"}
    _assert_exact_equivalence(result.picture, _parse_full(source))


def test_same_named_parents_reuse_independent_fragments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def repeated_source(
        parent_datecodes: tuple[int, int, int, int],
        child_datecodes: tuple[int, int, int, int],
    ) -> str:
        lines = ["SUBMODULES"]
        for index in range(4):
            lines.extend(
                [
                    f"   CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ {parent_datecodes[index]}",
                    "   SUBMODULES",
                    f"      L1 Invocation : MODULEDEFINITION DateCode_ {child_datecodes[index]} (Frame_Module)",
                    "      ENDDEF (*L1*);",
                    f"   ENDDEF (*parent {index}*);",
                ]
            )
        prefix = _source().split("TYPEDEFINITIONS", 1)[0]
        body = "\n".join(lines)
        return f"{prefix}{body}\nENDDEF (*BasePicture*);\n"

    old_source = repeated_source((1, 2, 3, 4), (11, 12, 13, 14))
    path, cache, seeded = _seed_cache(tmp_path, old_source)
    assert seeded.state is not None
    calls = _spy_fragment_parser(monkeypatch)
    new_source = repeated_source((1, 20, 3, 4), (11, 99, 13, 14))

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    assert result.fallback_reason is None
    assert [decision.identity[1] for decision in result.decisions] == [(("CHANGELOG1", index),) for index in range(4)]
    assert [decision.outcome for decision in result.decisions] == [
        "reused",
        "reparsed",
        "reused",
        "reused",
    ]
    assert result.reparsed_count == 1
    assert result.reused_count == 3
    assert len(calls) == 1
    assert calls[0][0] is DeclarationKind.MODULE
    assert calls[0][1].startswith("CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ 20")
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_changed_record_reparses_once_and_reuses_siblings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seeded = _seed_cache(tmp_path, old_source)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(rec_a_datecode=20, rec_a_fields=("Field: integer;", "Extra: integer;"))

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    assert result.fallback_reason is None
    decisions = _decisions_by_name(result)
    assert decisions["RecA"].outcome == "reparsed"
    assert decisions["RecA"].reason == "datecode-changed"
    assert decisions["RecA"].old_effective_datecode == 2
    assert decisions["RecA"].new_effective_datecode == 20
    assert decisions["RecA"].old_written_datecode == 2
    assert decisions["RecA"].new_written_datecode == 20
    assert decisions["RecB"].outcome == "reused"
    assert decisions["RecB"].reason == "datecode-matched"
    assert result.reparsed_count == 1
    assert result.reused_count == 5
    assert len(calls) == 1
    kind, fragment = calls[0]
    assert kind is DeclarationKind.RECORD
    assert fragment.startswith("RecA = RECORD DateCode_ 20")
    assert "RecB" not in fragment
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_changed_module_type_reparses_parent_whole_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(
        outer_type_datecode=40,
        inner_datecode=5,
        inner_fields=("InnerField: integer;", "InnerExtra: integer;"),
    )

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    decisions = _decisions_by_name(result)
    assert decisions["OuterType"].outcome == "reparsed"
    assert decisions["RecA"].outcome == "reused"
    assert decisions["RecA"].reason == "unchanged-section"
    assert result.reparsed_count == 1
    assert len(calls) == 1
    assert calls[0][0] is DeclarationKind.MODULE_TYPE
    assert "InnerRec" in calls[0][1]
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_changed_module_and_frame_reparse_while_module_instance_reparses_in_rebuilt_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(single_datecode=70, frame_datecode=9)

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    decisions = _decisions_by_name(result)
    assert decisions["SingleA"].outcome == "reparsed"
    assert decisions["SingleA"].reason == "datecode-changed"
    assert decisions["FrameA"].outcome == "reused"
    assert decisions["FrameA"].reason == "datecode-matched"
    assert decisions["InstA"].outcome == "reparsed"
    assert decisions["InstA"].reason == "module-instance"
    assert result.reparsed_count == 2
    assert result.reused_count == 4
    assert [kind for kind, _text in calls] == [DeclarationKind.MODULE, DeclarationKind.MODULE_INSTANCE]
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_changed_frame_reparses_and_sibling_instance_reparses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(frame_datecode=90)

    result = _incremental_edit(path, cache, new_source)

    decisions = _decisions_by_name(result)
    assert decisions["FrameA"].outcome == "reparsed"
    assert decisions["SingleA"].outcome == "reused"
    assert decisions["InstA"].outcome == "reparsed"
    assert decisions["InstA"].old_datecode is None
    assert decisions["InstA"].new_datecode is None
    assert [kind for kind, _text in calls] == [DeclarationKind.FRAME_MODULE, DeclarationKind.MODULE_INSTANCE]
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_changed_module_instance_in_changed_submodules_section(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(instance_text="InstA Invocation : OuterType (P => 2);")

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    decisions = _decisions_by_name(result)
    assert decisions["InstA"].outcome == "reparsed"
    assert decisions["InstA"].reason == "module-instance"
    assert decisions["InstA"].identity[2] == "OUTERTYPE"
    assert decisions["SingleA"].outcome == "reused"
    assert decisions["SingleA"].reason == "datecode-matched"
    assert decisions["FrameA"].outcome == "reused"
    assert decisions["FrameA"].reason == "datecode-matched"
    assert result.reparsed_count == 1
    assert result.reused_count == 5
    assert len(calls) == 1
    assert calls[0][0] is DeclarationKind.MODULE_INSTANCE
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_comment_and_formatting_change_inside_declaration(tmp_path: Path) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = _source(
        rec_a_datecode=21,
        rec_a_fields=("Field: integer;   ",),
        rec_a_comment="rec A updated comment",
    )

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    decisions = _decisions_by_name(result)
    assert decisions["RecA"].outcome == "reparsed"
    assert decisions["RecB"].outcome == "reused"
    assert result.reparsed_count == 1
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_declaration_relocation_and_offset_shift_reuses_siblings(tmp_path: Path) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = _source(
        rec_a_datecode=22,
        rec_a_fields=("Field: integer;", "ExtraOne: integer;", "ExtraTwo: integer;"),
    )

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    decisions = _decisions_by_name(result)
    assert decisions["RecA"].outcome == "reparsed"
    assert decisions["RecB"].outcome == "reused"
    assert decisions["RecB"].reason == "datecode-matched"
    assert decisions["OuterType"].outcome == "reused"
    assert decisions["OuterType"].reason == "unchanged-section"
    assert result.reparsed_count == 1
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_line_endings_are_preserved_and_rebroadcast(tmp_path: Path, newline: str) -> None:
    old_source = _source(newline=newline)
    path, cache, _seed = _seed_cache(tmp_path, old_source, filename=f"Prog_{len(newline)}.s")
    new_source = _source(newline=newline, rec_a_datecode=23)

    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


def test_multiple_sections_keep_unchanged_opaque_sections_reused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source, mode=LoadMode.DRAFT)
    calls = _spy_fragment_parser(monkeypatch)
    new_source = _source(rec_a_datecode=24)

    result = _incremental_edit(path, cache, new_source, mode=LoadMode.DRAFT)

    assert result.used_incremental is True
    assert result.picture.sections[-4].kind == "moduleparameters"
    assert result.picture.sections[-3].kind == "localvariables"
    assert result.picture.sections[-2].kind == "moduledef"
    assert result.picture.sections[-1].kind == "modulecode"
    assert len(calls) == 1
    _assert_exact_equivalence(result.picture, _parse_full(new_source))


# ---------------------------------------------------------------------------
# Fallback behavior
# ---------------------------------------------------------------------------


def _assert_fallback_result(result: IncrementalParseResult, source: str) -> None:
    assert result.used_incremental is False
    assert result.fallback_reason is not None
    assert result.decisions == ()
    assert result.reused_count == 0
    assert result.reparsed_count == 0
    _assert_exact_equivalence(result.picture, _parse_full(source))


def _assert_fresh_state_reusable(
    path: Path,
    cache: FragmentASTCache,
    new_source: str,
    result: IncrementalParseResult,
) -> None:
    assert result.state is not None
    assert cache.save_state(path, "draft", result.state)
    newer_source = new_source.replace(
        "RecA = RECORD DateCode_ 2",
        "RecA = RECORD DateCode_ 32",
        1,
    )
    assert newer_source != new_source
    newer = _incremental_edit(path, cache, newer_source)
    assert newer.used_incremental is True
    _assert_exact_equivalence(newer.picture, _parse_full(newer_source))


@pytest.mark.parametrize(
    "new_source_factory",
    [
        lambda: _source().replace('"Syntax version 2.23"', '"Syntax version 2.24"', 1),
        lambda: _source().replace("ENDDEF (* BasePicture *);", "ENDDEF (* BasePicture changed *);"),
        lambda: _source(opaque_order=("locals", "parameters")),
        lambda: _source(extra_record=True),
        lambda: _source(rename_rec_b=True),
        lambda: _source(modulecode_expr="RootLocal = 2;"),
        lambda: _source().replace(
            "   RecB = RECORD DateCode_ 3",
            "\n   RecB = RECORD DateCode_ 3",
            1,
        ),
    ],
    ids=[
        "header",
        "footer",
        "section-order",
        "added-declaration",
        "renamed-declaration",
        "opaque-section",
        "changed-gap",
    ],
)
def test_structural_fallbacks_equal_full_parse_and_seed_reusable_state(
    tmp_path: Path,
    new_source_factory: Callable[[], str],
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = new_source_factory()

    result = _incremental_edit(path, cache, new_source)

    _assert_fallback_result(result, new_source)
    _assert_fresh_state_reusable(path, cache, new_source, result)


def test_no_cached_state_falls_back_and_returns_fresh_state(tmp_path: Path) -> None:
    source = _source()
    path = tmp_path / "Prog.s"
    _write(path, source)
    cache = FragmentASTCache(tmp_path / "cache")

    result = parse_source_bytes_incremental(
        source.encode("cp1252"),
        source_path=path,
        mode="draft",
        cache=cache,
    )

    _assert_fallback_result(result, source)
    assert result.fallback_reason == "no-cached-state"
    assert result.state is not None
    _assert_fresh_state_reusable(path, cache, source, result)


def test_missing_datecode_fallback_returns_no_state(tmp_path: Path) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = _source(rec_a_datecode=None)

    result = _incremental_edit(path, cache, new_source)

    _assert_fallback_result(result, new_source)
    assert result.state is None


def test_missing_nested_or_base_datecode_is_not_reusable(tmp_path: Path) -> None:
    for source in (
        _source(inner_datecode=None),
        _source(deep_datecode=None),
        _source(base_datecode=None),
    ):
        picture = _parse_full(source)
        assert build_fragment_state(picture, source) is None


def test_missing_module_instance_datecode_is_allowed(tmp_path: Path) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    result = _incremental_edit(path, cache, _source(instance_text="InstA Invocation : OuterType (P => 3);"))
    decisions = _decisions_by_name(result)
    assert decisions["InstA"].old_effective_datecode is None
    assert decisions["InstA"].new_effective_datecode is None


def test_duplicate_and_conflicting_declaration_groups_reject_state(tmp_path: Path) -> None:
    duplicate_source = _source(extra_record=True, rename_rec_b=False).replace(
        "   RecC = RECORD DateCode_ 10",
        "   RecA = RECORD DateCode_ 10",
        1,
    )
    duplicate_picture = _parse_full(duplicate_source)
    assert build_fragment_state(duplicate_picture, duplicate_source) is None

    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    nested_duplicate_source = old_source.replace(
        "      InnerRec = RECORD DateCode_ 5\n         InnerField: integer;\n      ENDDEF (* inner rec *);",
        "      InnerRec = RECORD DateCode_ 5\n         InnerField: integer;\n      ENDDEF (* inner rec *);\n"
        "      InnerRec = RECORD DateCode_ 6\n         InnerField: integer;\n      ENDDEF (* inner rec *);",
        1,
    ).replace(
        "OuterType (* type desc *) = MODULEDEFINITION DateCode_ 4",
        "OuterType (* type desc *) = MODULEDEFINITION DateCode_ 40",
        1,
    )
    result = _incremental_edit(path, cache, nested_duplicate_source)
    _assert_fallback_result(result, nested_duplicate_source)
    assert result.state is None


def test_malformed_fragment_falls_back_and_reports_error_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = _source(rec_a_datecode=25, rec_a_fields=("Field: integer;", "Extra: integer;"))
    original = incmod.parse_declaration_fragment

    def fail(_text: str, _kind: DeclarationKind) -> DeclarationFragment:
        raise ValueError("fragment parse exploded")

    monkeypatch.setattr(incmod, "parse_declaration_fragment", fail)
    result = _incremental_edit(path, cache, new_source)

    _assert_fallback_result(result, new_source)
    assert result.fallback_reason is not None
    assert "ValueError" in result.fallback_reason
    assert result.state is not None
    monkeypatch.setattr(incmod, "parse_declaration_fragment", original)
    assert cache.save_state(path, "draft", result.state)
    newer_source = _source(rec_a_datecode=26, rec_a_fields=("Field: integer;", "Later: integer;"))
    newer = _incremental_edit(path, cache, newer_source)
    assert newer.used_incremental is True
    _assert_exact_equivalence(newer.picture, _parse_full(newer_source))


def test_depth_check_failure_falls_back_to_full_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seed = _seed_cache(tmp_path, old_source)
    new_source = _source(rec_a_datecode=27)
    monkeypatch.setattr(incmod, "MAX_SOURCE_DEPTH", 2)

    result = _incremental_edit(path, cache, new_source)

    _assert_fallback_result(result, new_source)
    assert result.fallback_reason is not None
    assert "depth" in result.fallback_reason


def test_corrupt_or_missing_fragment_record_falls_back_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, seeded = _seed_cache(tmp_path, old_source)
    assert seeded.state is not None
    refs = fc._build_refs(cache, path, "draft", seeded.state)
    missing = cache.cache_dir / refs[0].name
    missing.unlink()
    new_source = _source(rec_a_datecode=28)

    result = _incremental_edit(path, cache, new_source)

    _assert_fallback_result(result, new_source)
    assert result.fallback_reason is not None
    assert result.state is not None
    assert cache.save_state(path, "draft", result.state)
    newer_source = _source(rec_a_datecode=29)
    newer = _incremental_edit(path, cache, newer_source)
    assert newer.used_incremental is True
    _assert_exact_equivalence(newer.picture, _parse_full(newer_source))


def test_coded_input_falls_back_without_state_and_matches_debug(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source()
    path = tmp_path / "Prog.x"
    raw = _encode_coded(source)
    path.write_bytes(raw)
    cache = FragmentASTCache(tmp_path / "cache")
    incremental_debug: list[str] = []
    full_debug: list[str] = []
    monkeypatch.setattr(incmod, "build_fragment_state", _fail_if_called)

    result = parse_source_bytes_incremental(
        raw,
        source_path=path,
        mode="official",
        cache=cache,
        debug=incremental_debug.append,
    )
    full = parse_source_bytes(raw, source_path=path, debug=full_debug.append, log_failures=False)

    assert result.used_incremental is False
    assert result.fallback_reason == "coded-input"
    assert result.state is None
    assert incremental_debug == full_debug
    assert to_jsonable(result.picture) == to_jsonable(full)
    assert semantic_fingerprint(result.picture) == semantic_fingerprint(full)


def test_compressed_input_falls_back_without_state_and_matches_debug(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _compress_source(_source())
    raw = source.encode("cp1252")
    path = tmp_path / "Prog.s"
    path.write_bytes(raw)
    cache = FragmentASTCache(tmp_path / "cache")
    monkeypatch.setattr(incmod, "build_fragment_state", _fail_if_called)
    incremental_debug: list[str] = []
    full_debug: list[str] = []

    result = parse_source_bytes_incremental(
        raw,
        source_path=path,
        mode="draft",
        cache=cache,
        debug=incremental_debug.append,
    )
    full = parse_source_bytes(raw, source_path=path, debug=full_debug.append, log_failures=False)

    assert result.used_incremental is False
    assert result.fallback_reason == "compressed-input"
    assert result.state is None
    assert incremental_debug == full_debug
    assert to_jsonable(result.picture) == to_jsonable(full)
    assert semantic_fingerprint(result.picture) == semantic_fingerprint(full)


def _fail_if_called(*_args: object, **_kwargs: object) -> fc.FragmentCacheState | None:
    raise AssertionError("build_fragment_state should not be called")


@pytest.mark.parametrize("cache_kind", ["none", "disabled"])
def test_missing_or_disabled_cache_does_not_pay_fragment_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cache_kind: str,
) -> None:
    source = _source()
    raw = source.encode("cp1252")
    path = tmp_path / "Prog.s"
    path.write_bytes(raw)
    cache = None if cache_kind == "none" else FragmentASTCache(tmp_path / "missing-cache", read_only=True)
    assert cache is None or not cache.enabled
    monkeypatch.setattr(incmod, "build_fragment_state", _fail_if_called)
    full = parse_source_bytes(raw, source_path=path, log_failures=False)

    result = parse_source_bytes_incremental(raw, source_path=path, mode="draft", cache=cache)

    assert result.used_incremental is False
    assert result.fallback_reason in ("cache-unavailable", "cache-disabled")
    assert result.state is None
    assert to_jsonable(result.picture) == to_jsonable(full)


# ---------------------------------------------------------------------------
# Cache round-trip, state construction, and localization
# ---------------------------------------------------------------------------


def test_cache_state_round_trip_then_incremental_edit_end_to_end(tmp_path: Path) -> None:
    old_source = _source()
    path, cache, seeded = _seed_cache(tmp_path, old_source)
    assert seeded.state is not None
    loaded = cache.load_state(path, "draft")
    assert loaded is not None
    assert loaded.layout == seeded.state.layout
    assert loaded.sections == seeded.state.sections
    assert loaded.declarations == seeded.state.declarations

    new_source = _source(rec_a_datecode=30, rec_a_fields=("Field: integer;", "Added: integer;"))
    result = _incremental_edit(path, cache, new_source)

    assert result.used_incremental is True
    assert result.reparsed_count == 1
    decisions = _decisions_by_name(result)
    assert decisions["RecA"].outcome == "reparsed"
    assert decisions["RecB"].outcome == "reused"
    _assert_exact_equivalence(result.picture, _parse_full(new_source))
    assert result.state is not None
    assert cache.save_state(path, "draft", result.state)
    newer_source = _source(rec_a_datecode=31, rec_a_fields=("Field: integer;", "Added: integer;", "More: integer;"))
    newer = _incremental_edit(path, cache, newer_source)
    assert newer.used_incremental is True
    _assert_exact_equivalence(newer.picture, _parse_full(newer_source))


def _assert_local_spans(node: object, local_text: str) -> None:
    document = SourceDocument.identity(local_text)
    seen: list[SourceSpan] = []

    def check(span: SourceSpan) -> SourceSpan:
        assert 0 <= span.start <= span.end <= len(local_text)
        assert (span.line, span.column) == document.line_col(span.start)
        seen.append(span)
        return span

    map_ast_spans(node, check)
    assert seen


def _declaration_span(node: DeclarationFragment) -> SourceSpan | None:
    if isinstance(node, (DataType, ModuleTypeDef)):
        return node.declaration_span
    return node.full_range


def test_state_construction_uses_global_root_shell_and_local_payloads(tmp_path: Path) -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout
    assert layout.unsafe_reason is None
    assert state.root_shell.sections == []
    assert state.root_shell.full_range == picture.full_range
    assert state.root_shell.header == picture.header
    assert state.root_shell.header_info == picture.header_info
    assert state.root_shell.trailing_comments == picture.trailing_comments
    assert state.root_shell.datecode == picture.datecode
    assert all(section.span is not None and section.span.start > 0 for section in picture.sections)
    assert len(state.sections) == len(layout.sections)
    for cached_section, scanned in zip(state.sections, layout.sections, strict=True):
        local_text = source[scanned.start : scanned.end]
        assert cached_section.span == SourceSpan(start=0, end=len(local_text), line=1, column=1)
        _assert_local_spans(cached_section, local_text)
    assert len(state.declarations) == 6
    for section in layout.sections:
        for descriptor in section.declarations:
            identity = fc.declaration_identity(descriptor)
            local_node = state.declarations[identity]
            local_text = source[descriptor.start : descriptor.end]
            span = _declaration_span(local_node)
            assert span == SourceSpan(start=0, end=len(local_text), line=1, column=1)
            _assert_local_spans(local_node, local_text)


def test_loaded_local_payloads_rebase_to_global_full_parse_spans(tmp_path: Path) -> None:
    source = _source()
    path = tmp_path / "Prog.s"
    _write(path, source)
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(path, "draft", state)
    loaded = cache.load_state(path, "draft")
    assert loaded is not None
    assert loaded.layout == state.layout

    for cached_section, full_section, scanned in zip(
        loaded.sections,
        picture.sections,
        loaded.layout.sections,
        strict=True,
    ):
        local_text = source[scanned.start : scanned.end]
        _assert_local_spans(cached_section, local_text)
        rebased_section = rebase_ast(cached_section, source_text=source, offset=scanned.start)
        assert to_jsonable(rebased_section) == to_jsonable(full_section)

    top_level_global: dict[fc.FragmentIdentity, object] = {}
    for full_section, scanned in zip(picture.sections, loaded.layout.sections, strict=True):
        if scanned.kind == "definitions":
            nodes = list(full_section.declarations)
        elif scanned.kind == "submodules":
            nodes = list(full_section.submodules)
        else:
            nodes = []
        for node, descriptor in zip(nodes, scanned.declarations, strict=True):
            top_level_global[fc.declaration_identity(descriptor)] = node

    for descriptor_section in loaded.layout.sections:
        for descriptor in descriptor_section.declarations:
            identity = fc.declaration_identity(descriptor)
            local_node = loaded.declarations[identity]
            local_text = source[descriptor.start : descriptor.end]
            _assert_local_spans(local_node, local_text)
            rebased = rebase_ast(local_node, source_text=source, offset=descriptor.start)
            assert to_jsonable(rebased) == to_jsonable(top_level_global[identity])


def test_state_construction_rejects_unsafe_span_layout(tmp_path: Path) -> None:
    source = _source()
    picture = _parse_full(source)
    missing_root_span = dataclasses.replace(picture, full_range=None)
    assert build_fragment_state(missing_root_span, source) is None
    record = picture.datatype_defs[0]
    broken_record = dataclasses.replace(record, declaration_span=None)
    broken_picture = dataclasses.replace(
        picture,
        sections=[
            dataclasses.replace(
                picture.sections[0], declarations=[broken_record, *picture.sections[0].declarations[1:]]
            )
        ],
    )
    assert build_fragment_state(broken_picture, source) is None


# ---------------------------------------------------------------------------
# Defensive validation, fallback, and malformed-state paths
# ---------------------------------------------------------------------------


def test_decode_and_preprocess_failures_fall_back_to_full_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source()
    raw = source.encode("cp1252")
    path = tmp_path / "Prog.s"
    path.write_bytes(raw)
    cache = FragmentASTCache(tmp_path / "cache")
    full = _parse_full(source)

    def fail_decode(*_args: object, **_kwargs: object) -> str:
        raise ValueError("decode exploded")

    with monkeypatch.context() as context:
        context.setattr(incmod, "decode_source_bytes", fail_decode)
        result = parse_source_bytes_incremental(raw, source_path=path, mode="draft", cache=cache)
    assert result.used_incremental is False
    assert result.fallback_reason == "decode-failed"
    assert result.state is None
    assert to_jsonable(result.picture) == to_jsonable(full)

    def fail_preprocess(*_args: object, **_kwargs: object) -> SourceDocument:
        raise ValueError("preprocess exploded")

    with monkeypatch.context() as context:
        context.setattr(incmod, "preprocess_source", fail_preprocess)
        result = parse_source_bytes_incremental(raw, source_path=path, mode="draft", cache=cache)
    assert result.used_incremental is False
    assert result.fallback_reason == "preprocess-failed"
    assert result.state is None
    assert to_jsonable(result.picture) == to_jsonable(full)


def test_build_fragment_state_rejects_section_layout_mismatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source()
    picture = _parse_full(source)
    layout = incmod.layout_from_parsed(picture, source)
    assert layout.unsafe_reason is None
    sections = list(picture.sections)
    first_section = sections[0]
    span = first_section.span
    assert span is not None

    def original_layout(_picture: BasePicture, _source_text: str) -> ScannedLayout:
        return layout

    def no_layout_problem(_layout: ScannedLayout, _source_length: int) -> str | None:
        return None

    short_layout = dataclasses.replace(layout, sections=layout.sections[:-1])

    def short_layout_from_parsed(_picture: BasePicture, _source_text: str) -> ScannedLayout:
        return short_layout

    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", short_layout_from_parsed)
        context.setattr(incmod, "_layout_reuse_problem", no_layout_problem)
        assert build_fragment_state(picture, source) is None

    end_mismatch = dataclasses.replace(first_section, span=dataclasses.replace(span, end=span.end + 1))
    end_picture = dataclasses.replace(picture, sections=[end_mismatch, *sections[1:]])
    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", original_layout)
        assert build_fragment_state(end_picture, source) is None

    line_mismatch = dataclasses.replace(first_section, span=dataclasses.replace(span, line=span.line + 1))
    line_picture = dataclasses.replace(picture, sections=[line_mismatch, *sections[1:]])
    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", original_layout)
        assert build_fragment_state(line_picture, source) is None

    column_mismatch = dataclasses.replace(first_section, span=dataclasses.replace(span, column=span.column + 1))
    column_picture = dataclasses.replace(picture, sections=[column_mismatch, *sections[1:]])
    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", original_layout)
        assert build_fragment_state(column_picture, source) is None


def test_build_fragment_state_rejects_section_node_mismatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source()
    picture = _parse_full(source)
    layout = incmod.layout_from_parsed(picture, source)
    sections = list(picture.sections)
    first_section = sections[0]
    declarations = list(first_section.declarations)

    def original_layout(_picture: BasePicture, _source_text: str) -> ScannedLayout:
        return layout

    def no_layout_problem(_layout: ScannedLayout, _source_length: int) -> str | None:
        return None

    fewer_section = dataclasses.replace(first_section, declarations=declarations[1:])
    fewer_picture = dataclasses.replace(picture, sections=[fewer_section, *sections[1:]])
    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", original_layout)
        assert build_fragment_state(fewer_picture, source) is None

    record = picture.datatype_defs[0]
    changed_record = dataclasses.replace(record, datecode=99)
    changed_section = dataclasses.replace(first_section, declarations=[changed_record, *declarations[1:]])
    changed_picture = dataclasses.replace(picture, sections=[changed_section, *sections[1:]])
    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", original_layout)
        assert build_fragment_state(changed_picture, source) is None

    scanned_section = layout.sections[0]
    first_descriptor = scanned_section.declarations[0]
    colliding_descriptor = dataclasses.replace(
        scanned_section.declarations[1],
        qualified_path_key=first_descriptor.qualified_path_key,
    )
    colliding_section = dataclasses.replace(
        scanned_section,
        declarations=(first_descriptor, colliding_descriptor, *scanned_section.declarations[2:]),
    )
    colliding_layout = dataclasses.replace(
        layout,
        sections=(colliding_section, *layout.sections[1:]),
    )

    def colliding_layout_from_parsed(_picture: BasePicture, _source_text: str) -> ScannedLayout:
        return colliding_layout

    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", colliding_layout_from_parsed)
        assert build_fragment_state(picture, source) is None

    with monkeypatch.context() as context:
        context.setattr(incmod, "layout_from_parsed", colliding_layout_from_parsed)
        context.setattr(incmod, "_layout_reuse_problem", no_layout_problem)
        assert build_fragment_state(picture, source) is None

    def fail_localize(*_args: object, **_kwargs: object) -> ModuleSection:
        raise RuntimeError("localize exploded")

    with monkeypatch.context() as context:
        context.setattr(incmod, "_localize_section", fail_localize)
        assert build_fragment_state(picture, source) is None


def test_assemble_incremental_rejects_unsafe_cached_state() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None

    def reject(candidate: fc.FragmentCacheState, message: str) -> None:
        with pytest.raises(incmod._IncrementalFallbackError, match=re.escape(message)):
            incmod._assemble_incremental(source, candidate)

    reject(
        dataclasses.replace(state, layout=dataclasses.replace(state.layout, unsafe_reason="tampered")),
        "layout-unsafe: tampered",
    )
    reject(
        dataclasses.replace(state, root_shell=dataclasses.replace(state.root_shell, datecode=None)),
        "reuse-rejected: base picture datecode is missing",
    )
    shell_with_sections = dataclasses.replace(state.root_shell, sections=[state.sections[0]])
    reject(
        dataclasses.replace(state, root_shell=shell_with_sections),
        "reuse-rejected: cached root shell has sections",
    )
    invalid_footer = dataclasses.replace(state.layout, footer_start=state.layout.file_end + 1)
    reject(
        dataclasses.replace(state, layout=invalid_footer),
        "reuse-rejected: footer bounds are invalid",
    )


def test_validate_cached_state_shape_rejects_tampered_sections() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None

    with pytest.raises(incmod._IncrementalFallbackError, match="cached section count mismatch"):
        incmod._validate_cached_state_shape(dataclasses.replace(state, sections=state.sections[:-1]))
    mismatched = dataclasses.replace(state.sections[0], definitions_kind="moduletype")
    with pytest.raises(incmod._IncrementalFallbackError, match="cached section kind mismatch"):
        incmod._validate_cached_state_shape(dataclasses.replace(state, sections=(mismatched, *state.sections[1:])))


def test_reuse_and_rebuild_section_reject_mismatched_descriptors() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout
    document = SourceDocument.identity(source)
    definitions = layout.sections[0]

    def reuse(candidate: ScannedSection, candidate_state: fc.FragmentCacheState, old_scanned: ScannedSection) -> None:
        global_sections: list[ModuleSection] = []
        local_sections: list[ModuleSection] = []
        declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {}
        decisions: list[FragmentDecision] = []
        incmod._reuse_whole_section(
            candidate_state,
            old_scanned,
            candidate,
            candidate_state.sections[0],
            source,
            document,
            global_sections,
            local_sections,
            declarations,
            decisions,
        )

    old_declaration = definitions.declarations[0]
    count_changed = dataclasses.replace(definitions, declarations=definitions.declarations[:-1])
    with pytest.raises(incmod._IncrementalFallbackError, match="declaration count changed in unchanged section"):
        reuse(count_changed, state, definitions)

    changed_identity = dataclasses.replace(
        old_declaration,
        path_key=(*old_declaration.path_key, "EXTRA"),
        qualified_path_key=(*old_declaration.qualified_path_key, ("EXTRA", 0)),
    )
    identity_changed = dataclasses.replace(
        definitions,
        declarations=(changed_identity, *definitions.declarations[1:]),
    )
    with pytest.raises(incmod._IncrementalFallbackError, match="declaration identity changed in unchanged section"):
        reuse(identity_changed, state, definitions)

    empty_declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {}
    missing_state = dataclasses.replace(state, declarations=empty_declarations)
    with pytest.raises(incmod._IncrementalFallbackError, match="missing cached fragment for 'RecA'"):
        reuse(definitions, missing_state, definitions)

    def rebuild(old_scanned: ScannedSection, candidate: ScannedSection) -> None:
        global_sections: list[ModuleSection] = []
        local_sections: list[ModuleSection] = []
        declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {}
        decisions: list[FragmentDecision] = []
        incmod._rebuild_changed_section(
            state,
            old_scanned,
            candidate,
            source,
            document,
            global_sections,
            local_sections,
            declarations,
            decisions,
        )

    opaque = layout.sections[-1]
    with pytest.raises(incmod._IncrementalFallbackError, match="changed opaque section modulecode"):
        rebuild(opaque, opaque)
    with pytest.raises(incmod._IncrementalFallbackError, match="declaration count changed in rebuilt section"):
        rebuild(definitions, count_changed)
    with pytest.raises(incmod._IncrementalFallbackError, match="declaration identity changed in rebuilt section"):
        rebuild(definitions, identity_changed)


def test_rebuild_declaration_and_cached_fragment_validation_paths() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout
    record_descriptor = layout.sections[0].declarations[0]
    record_identity = fc.declaration_identity(record_descriptor)
    record_node = state.declarations[record_identity]

    missing_old = dataclasses.replace(record_descriptor, datecode=None)
    with pytest.raises(incmod._IncrementalFallbackError, match="missing datecode for 'RecA'"):
        incmod._rebuild_declaration(state, missing_old, record_descriptor, record_identity, source)

    empty_declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {}
    missing_state = dataclasses.replace(state, declarations=empty_declarations)
    with pytest.raises(incmod._IncrementalFallbackError, match="missing cached fragment for 'RecA'"):
        incmod._rebuild_declaration(missing_state, record_descriptor, record_descriptor, record_identity, source)

    with pytest.raises(incmod._IncrementalFallbackError, match="cached fragment node type mismatch"):
        incmod._validate_cached_fragment(
            record_node,
            dataclasses.replace(record_descriptor, kind=DeclarationKind.MODULE_TYPE),
        )
    with pytest.raises(incmod._IncrementalFallbackError, match="cached fragment node type mismatch"):
        incmod._validate_cached_fragment(
            record_node,
            dataclasses.replace(record_descriptor, kind=DeclarationKind.BASE_PICTURE),
        )

    instance_descriptor = next(
        declaration
        for declaration in layout.sections[2].declarations
        if declaration.kind is DeclarationKind.MODULE_INSTANCE
    )
    instance_node = state.declarations[fc.declaration_identity(instance_descriptor)]
    incmod._validate_cached_fragment(instance_node, instance_descriptor)

    with pytest.raises(incmod._IncrementalFallbackError, match="cached fragment datecode mismatch"):
        incmod._validate_cached_fragment(record_node, dataclasses.replace(record_descriptor, datecode=99))

    with pytest.raises(incmod._IncrementalFallbackError, match="cannot rebuild opaque section modulecode"):
        incmod._build_section(layout.sections[-1], (), SourceSpan(start=0, end=1, line=1, column=1))


def test_assemble_picture_rejects_invalid_root_shell() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout
    document = SourceDocument.identity(source)

    bad_span = SourceSpan(start=0, end=len(source) + 1, line=1, column=1)
    bound_shell = dataclasses.replace(state.root_shell, full_range=bad_span)
    bound_state = dataclasses.replace(state, root_shell=bound_shell)
    with pytest.raises(incmod._IncrementalFallbackError, match="mapped root span is out of bounds"):
        incmod._assemble_picture(bound_state, layout, layout, list(state.sections), source, document)

    section_shell = dataclasses.replace(state.root_shell, sections=[state.sections[0]])
    section_state = dataclasses.replace(state, root_shell=section_shell)
    with pytest.raises(incmod._IncrementalFallbackError, match="mapped root shell has sections"):
        incmod._assemble_picture(section_state, layout, layout, list(state.sections), source, document)


def test_layout_reuse_problem_rejects_invalid_layouts() -> None:
    source = _source()
    picture = _parse_full(source)
    layout = incmod.layout_from_parsed(picture, source)
    source_length = len(source)

    assert (
        incmod._layout_reuse_problem(
            dataclasses.replace(layout, header_end=layout.root_body_start - 1),
            source_length,
        )
        == "root header bounds are invalid"
    )
    assert (
        incmod._layout_reuse_problem(dataclasses.replace(layout, footer_start=source_length + 1), source_length)
        == "footer bounds are invalid"
    )
    first_section = layout.sections[0]
    out_of_order_section = dataclasses.replace(first_section, end=first_section.start)
    assert (
        incmod._layout_reuse_problem(
            dataclasses.replace(layout, sections=(out_of_order_section, *layout.sections[1:])),
            source_length,
        )
        == "section 0 span is out of order or bounds"
    )
    bad_declaration = dataclasses.replace(first_section.declarations[0], start=first_section.start - 1)
    bad_section = dataclasses.replace(
        first_section,
        declarations=(bad_declaration, *first_section.declarations[1:]),
    )
    tree_problem = incmod._layout_reuse_problem(
        dataclasses.replace(layout, sections=(bad_section, *layout.sections[1:])),
        source_length,
    )
    assert tree_problem is not None
    assert tree_problem.startswith("section 0: declaration 'RecA' is out of order or bounds")

    assert incmod._layout_reuse_problem(dataclasses.replace(layout, sections=()), source_length) == "no sections"

    submodules = layout.sections[2]
    tampered_declarations = tuple(
        dataclasses.replace(declaration, datecode=5)
        if declaration.kind is DeclarationKind.MODULE_INSTANCE
        else declaration
        for declaration in submodules.declarations
    )
    tampered_layout = dataclasses.replace(
        layout,
        sections=(
            *layout.sections[:2],
            dataclasses.replace(submodules, declarations=tampered_declarations),
            *layout.sections[3:],
        ),
    )
    assert (
        incmod._layout_reuse_problem(tampered_layout, source_length)
        == "module instance 'InstA' unexpectedly has a datecode"
    )

    outer = layout.sections[1].declarations[0]
    child = next(item for item in outer.children if item.kind is DeclarationKind.MODULE)
    grandchild = dataclasses.replace(child, name="Grand", start=child.start - 1)
    nested_child = dataclasses.replace(child, children=(grandchild,))
    children = list(outer.children)
    children[children.index(child)] = nested_child
    bad_outer = dataclasses.replace(outer, children=tuple(children))
    nested_problem = incmod._scanned_tree_problem(
        (bad_outer,),
        layout.sections[1].start,
        layout.sections[1].end,
    )
    assert nested_problem is not None
    assert "nested declaration 'Grand'" in nested_problem


def test_localize_section_and_declaration_reject_span_mismatch() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout
    scanned_section = layout.sections[0]

    bad_section = dataclasses.replace(scanned_section, end=scanned_section.end + 1)
    with pytest.raises(ValueError, match="localized section span does not match its section slice"):
        incmod._localize_section(picture.sections[0], bad_section, source)

    descriptor = scanned_section.declarations[0]
    node = picture.datatype_defs[0]
    bad_descriptor = dataclasses.replace(descriptor, end=descriptor.end + 1)
    with pytest.raises(ValueError, match="localized declaration span does not match its declaration slice"):
        incmod._localize_declaration(node, bad_descriptor, source)


def test_declaration_problem_rejects_each_descriptor_mismatch() -> None:
    source = _source()
    picture = _parse_full(source)
    layout = incmod.layout_from_parsed(picture, source)
    document = SourceDocument.identity(source)
    record_descriptor = layout.sections[0].declarations[0]
    record_node = picture.datatype_defs[0]
    outer_descriptor = layout.sections[1].declarations[0]
    outer_node = picture.moduletype_defs[0]
    single_descriptor = next(
        declaration for declaration in layout.sections[2].declarations if declaration.kind is DeclarationKind.MODULE
    )
    instance_descriptor = next(
        declaration
        for declaration in layout.sections[2].declarations
        if declaration.kind is DeclarationKind.MODULE_INSTANCE
    )
    single_node = next(node for node in picture.submodules if isinstance(node, SingleModule))
    instance_node = next(node for node in picture.submodules if isinstance(node, ModuleTypeInstance))

    def assert_problem(node: object, descriptor: ScannedDeclaration, message: str) -> None:
        assert incmod._declaration_problem(node, descriptor, document) == message

    assert_problem(
        record_node,
        dataclasses.replace(record_descriptor, kind=DeclarationKind.BASE_PICTURE),
        "node type does not match declaration kind base-picture",
    )
    assert_problem(
        record_node,
        dataclasses.replace(record_descriptor, kind=DeclarationKind.MODULE_TYPE),
        "node type does not match declaration kind module-type",
    )
    assert_problem(
        instance_node,
        dataclasses.replace(instance_descriptor, moduletype_name="OtherType"),
        "module instance type does not match scanner descriptor",
    )
    assert_problem(
        record_node,
        dataclasses.replace(record_descriptor, datecode=99),
        "declaration datecode does not match scanner descriptor",
    )
    assert_problem(
        single_node,
        dataclasses.replace(single_descriptor, datecode=99),
        "declaration datecode does not match scanner descriptor",
    )
    assert_problem(
        record_node,
        dataclasses.replace(record_descriptor, name="Wrong"),
        "declaration name does not match scanner descriptor",
    )
    assert_problem(
        record_node,
        dataclasses.replace(record_descriptor, start=record_descriptor.start + 1),
        "declaration span does not match scanner descriptor",
    )
    assert_problem(
        dataclasses.replace(record_node, declaration_span=None),
        record_descriptor,
        "declaration span does not match scanner descriptor",
    )
    record_span = record_node.declaration_span
    assert record_span is not None
    bad_span_node = dataclasses.replace(
        record_node,
        declaration_span=dataclasses.replace(record_span, line=record_span.line + 1),
    )
    assert_problem(
        bad_span_node,
        record_descriptor,
        "declaration span line or column does not match source",
    )
    assert_problem(
        outer_node,
        dataclasses.replace(outer_descriptor, children=outer_descriptor.children[:-1]),
        "nested declaration count does not match scanner descriptor",
    )
    child = outer_descriptor.children[0]
    bad_child = dataclasses.replace(child, datecode=99)
    bad_outer = dataclasses.replace(outer_descriptor, children=(bad_child, *outer_descriptor.children[1:]))
    assert_problem(
        outer_node,
        bad_outer,
        "declaration datecode does not match scanner descriptor",
    )


def test_validate_assembled_picture_rejects_each_structural_problem() -> None:
    source = _source()
    picture = _parse_full(source)
    layout = incmod.layout_from_parsed(picture, source)
    document = SourceDocument.identity(source)

    def assert_fails(candidate_picture: BasePicture, candidate_layout: ScannedLayout, message: str) -> None:
        with pytest.raises(incmod._IncrementalFallbackError, match=re.escape(message)):
            incmod._validate_assembled_picture(candidate_picture, candidate_layout, source, document)

    assert_fails(
        dataclasses.replace(picture, sections=picture.sections[:-1]),
        layout,
        "sanity-failed: picture section count mismatch",
    )
    assert_fails(
        dataclasses.replace(picture, full_range=None),
        layout,
        "sanity-failed: root full range start mismatch",
    )
    full_range = picture.full_range
    assert full_range is not None
    assert_fails(
        dataclasses.replace(picture, full_range=dataclasses.replace(full_range, start=full_range.start + 1)),
        layout,
        "sanity-failed: root full range start mismatch",
    )
    assert_fails(
        dataclasses.replace(picture, full_range=dataclasses.replace(full_range, end=layout.footer_start - 1)),
        layout,
        "sanity-failed: root full range end is out of bounds",
    )

    first_scanned = layout.sections[0]
    kind_layout = dataclasses.replace(
        layout,
        sections=(dataclasses.replace(first_scanned, kind="submodules"), *layout.sections[1:]),
    )
    assert_fails(picture, kind_layout, "sanity-failed: section 0 kind mismatch")

    first_section = picture.sections[0]
    section_span = first_section.span
    assert section_span is not None
    span_picture = dataclasses.replace(
        picture,
        sections=[
            dataclasses.replace(first_section, span=dataclasses.replace(section_span, end=section_span.end + 1)),
            *picture.sections[1:],
        ],
    )
    assert_fails(span_picture, layout, "sanity-failed: section 0 span mismatch")

    last_section = picture.sections[-1]
    last_scanned = layout.sections[-1]
    last_span = last_section.span
    assert last_span is not None
    bad_last_span = dataclasses.replace(last_span, end=layout.footer_start + 1)
    bounds_picture = dataclasses.replace(
        picture,
        sections=[*picture.sections[:-1], dataclasses.replace(last_section, span=bad_last_span)],
    )
    bounds_layout = dataclasses.replace(
        layout,
        sections=(*layout.sections[:-1], dataclasses.replace(last_scanned, end=layout.footer_start + 1)),
    )
    assert_fails(bounds_picture, bounds_layout, "sanity-failed: section 6 out of order or bounds")

    count_layout = dataclasses.replace(
        layout,
        sections=(
            dataclasses.replace(first_scanned, declarations=first_scanned.declarations[:-1]),
            *layout.sections[1:],
        ),
    )
    assert_fails(picture, count_layout, "sanity-failed: section 0 declaration count mismatch")

    wrong_record = dataclasses.replace(picture.datatype_defs[0], name="Wrong")
    wrong_section = dataclasses.replace(
        first_section,
        declarations=[wrong_record, *list(first_section.declarations)[1:]],
    )
    wrong_picture = dataclasses.replace(picture, sections=[wrong_section, *picture.sections[1:]])
    assert_fails(wrong_picture, layout, "sanity-failed: declaration name does not match scanner descriptor")

    with pytest.raises(incmod._IncrementalFallbackError, match="probe span is out of bounds or order"):
        incmod._check_span_bounds_and_columns(
            SourceSpan(start=0, end=5, line=1, column=1),
            1,
            10,
            document,
            label="probe",
        )
    with pytest.raises(incmod._IncrementalFallbackError, match="probe span exceeds source"):
        incmod._check_span_bounds_and_columns(
            SourceSpan(start=0, end=len(source) + 1, line=1, column=1),
            0,
            len(source) + 10,
            document,
            label="probe",
        )
    with pytest.raises(incmod._IncrementalFallbackError, match="probe span line or column mismatch"):
        incmod._check_span_bounds_and_columns(
            SourceSpan(start=0, end=1, line=2, column=1),
            0,
            len(source),
            document,
            label="probe",
        )


def test_validate_new_state_rejects_each_tampered_field() -> None:
    source = _source()
    picture = _parse_full(source)
    state = build_fragment_state(picture, source)
    assert state is not None
    layout = state.layout

    def assert_fails(
        candidate_state: fc.FragmentCacheState,
        candidate_layout: ScannedLayout,
        candidate_declarations: Mapping[fc.FragmentIdentity, DeclarationFragment],
        message: str,
    ) -> None:
        with pytest.raises(incmod._IncrementalFallbackError, match=re.escape(message)):
            incmod._validate_new_state(candidate_state, candidate_layout, candidate_declarations, source)

    assert_fails(
        dataclasses.replace(state, sections=state.sections[:-1]),
        layout,
        state.declarations,
        "sanity-failed: cache state section count mismatch",
    )
    bad_kind = dataclasses.replace(state.sections[0], definitions_kind="moduletype")
    assert_fails(
        dataclasses.replace(state, sections=(bad_kind, *state.sections[1:])),
        layout,
        state.declarations,
        "sanity-failed: cache state section kind mismatch",
    )
    bad_span = dataclasses.replace(state.sections[0], span=SourceSpan(start=0, end=0, line=1, column=1))
    assert_fails(
        dataclasses.replace(state, sections=(bad_span, *state.sections[1:])),
        layout,
        state.declarations,
        "sanity-failed: cache state section span is not local",
    )

    record_descriptor = layout.sections[0].declarations[0]
    record_identity = fc.declaration_identity(record_descriptor)
    missing_first: dict[fc.FragmentIdentity, DeclarationFragment] = {
        key: node for key, node in state.declarations.items() if key != record_identity
    }
    assert_fails(state, layout, missing_first, "sanity-failed: cache state declaration map mismatch")

    outer_descriptor = layout.sections[1].declarations[0]
    outer_identity = fc.declaration_identity(outer_descriptor)
    wrong_type: dict[fc.FragmentIdentity, DeclarationFragment] = dict(state.declarations)
    wrong_type[record_identity] = state.declarations[outer_identity]
    assert_fails(state, layout, wrong_type, "sanity-failed: cached declaration node type mismatch")

    base_descriptor = dataclasses.replace(record_descriptor, kind=DeclarationKind.BASE_PICTURE)
    base_identity = fc.declaration_identity(base_descriptor)
    base_layout = dataclasses.replace(
        layout,
        sections=(
            dataclasses.replace(
                layout.sections[0],
                declarations=(base_descriptor, *layout.sections[0].declarations[1:]),
            ),
            *layout.sections[1:],
        ),
    )
    base_declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {
        key: node for key, node in state.declarations.items() if key != record_identity
    }
    base_declarations[base_identity] = state.declarations[record_identity]
    assert_fails(state, base_layout, base_declarations, "sanity-failed: cached declaration node type mismatch")

    record_node = state.declarations[record_identity]
    assert isinstance(record_node, DataType)
    bad_datecode: dict[fc.FragmentIdentity, DeclarationFragment] = dict(state.declarations)
    bad_datecode[record_identity] = dataclasses.replace(record_node, datecode=99)
    assert_fails(state, layout, bad_datecode, "sanity-failed: cached declaration datecode mismatch")

    record_span = record_node.declaration_span
    assert record_span is not None
    bad_local_span = dataclasses.replace(record_span, end=record_span.end - 1)
    bad_span_declarations: dict[fc.FragmentIdentity, DeclarationFragment] = dict(state.declarations)
    bad_span_declarations[record_identity] = dataclasses.replace(record_node, declaration_span=bad_local_span)
    assert_fails(state, layout, bad_span_declarations, "sanity-failed: cached declaration span is not local")

    shell_with_section = dataclasses.replace(state.root_shell, sections=[state.sections[0]])
    assert_fails(
        dataclasses.replace(state, root_shell=shell_with_section),
        layout,
        state.declarations,
        "sanity-failed: new root shell has sections",
    )


def test_validate_container_aggregates_rejects_each_mismatch() -> None:
    source = _source()
    picture = _parse_full(source)

    cases: list[tuple[BasePicture, str]] = [
        (dataclasses.replace(picture, datatype_defs=[]), "datatype aggregate mismatch"),
        (dataclasses.replace(picture, moduletype_defs=[]), "module type aggregate mismatch"),
        (dataclasses.replace(picture, moduleparameters=[]), "module parameter aggregate mismatch"),
        (dataclasses.replace(picture, localvariables=[]), "local variable aggregate mismatch"),
        (dataclasses.replace(picture, submodules=[]), "submodule aggregate mismatch"),
        (dataclasses.replace(picture, moduledef=None), "module definition aggregate mismatch"),
        (dataclasses.replace(picture, modulecode=None), "module code aggregate mismatch"),
    ]
    for candidate, message in cases:
        with pytest.raises(incmod._IncrementalFallbackError, match=message):
            incmod._validate_container_aggregates(candidate)


def test_first_too_deep_walks_mapping_children() -> None:
    inner: dict[str, object] = {"deeper": 1}
    found = incmod._first_too_deep({"root": inner}, 1)
    assert found is inner


def test_declaration_child_nodes_skips_opaque_sections() -> None:
    source = _source()
    picture = _parse_full(source)
    outer = picture.moduletype_defs[0]
    modulecode_section = picture.sections[-1]
    with_opaque = dataclasses.replace(outer, sections=[*outer.sections, modulecode_section])
    children = incmod._declaration_child_nodes(with_opaque)
    assert children


def _compact_source(*, include_record: bool, datecode: int = 2, comment: str = "rec") -> str:
    lines = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: Compact"',
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
    ]
    if include_record:
        lines.extend(
            [
                "TYPEDEFINITIONS",
                f"   RecOnly = RECORD DateCode_ {datecode}",
                "      Value: integer;",
                f"   ENDDEF (* {comment} *);",
            ]
        )
    lines.extend(
        [
            "MODULEDEF",
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            "ENDDEF (* Compact *);",
        ]
    )
    return "\n".join(lines) + "\n"


def test_optional_root_enddef_shrinking_and_growing_declarations_match_full_parse(tmp_path: Path) -> None:
    old_source = _source().replace("ENDDEF (* BasePicture *);\n", "   \n")
    path, cache, _seed = _seed_cache(tmp_path, old_source)

    smaller_source = _source(rec_a_datecode=21, rec_a_comment="r").replace("ENDDEF (* BasePicture *);\n", "   \n")
    shrunk = _incremental_edit(path, cache, smaller_source)
    assert shrunk.used_incremental is True
    assert shrunk.fallback_reason is None
    assert shrunk.state is not None
    full_smaller = _parse_full(smaller_source)
    assert shrunk.picture.full_range == full_smaller.full_range
    _assert_exact_equivalence(shrunk.picture, full_smaller)

    assert cache.save_state(path, "draft", shrunk.state)
    larger_source = _source(rec_a_datecode=22, rec_a_comment="rec A with a longer comment").replace(
        "ENDDEF (* BasePicture *);\n",
        "   \n",
    )
    grown = _incremental_edit(path, cache, larger_source)
    assert grown.used_incremental is True
    assert grown.fallback_reason is None
    full_larger = _parse_full(larger_source)
    assert grown.picture.full_range == full_larger.full_range
    _assert_exact_equivalence(grown.picture, full_larger)


def test_zero_and_one_declaration_layouts_round_trip_incrementally(tmp_path: Path) -> None:
    empty_source = _compact_source(include_record=False)
    empty_path, empty_cache, _empty_seed = _seed_cache(tmp_path, empty_source, filename="Empty.s")
    unchanged_empty = _incremental_edit(empty_path, empty_cache, empty_source)
    assert unchanged_empty.used_incremental is True
    assert unchanged_empty.fallback_reason is None
    assert unchanged_empty.decisions == ()
    assert unchanged_empty.reused_count == 0
    _assert_exact_equivalence(unchanged_empty.picture, _parse_full(empty_source))

    single_source = _compact_source(include_record=True)
    single_path, single_cache, _single_seed = _seed_cache(tmp_path, single_source, filename="Single.s")
    unchanged_single = _incremental_edit(single_path, single_cache, single_source)
    assert unchanged_single.used_incremental is True
    assert len(unchanged_single.decisions) == 1
    assert unchanged_single.reused_count == 1
    _assert_exact_equivalence(unchanged_single.picture, _parse_full(single_source))

    changed_source = _compact_source(include_record=True, datecode=20, comment="changed")
    changed = _incremental_edit(single_path, single_cache, changed_source)
    assert changed.used_incremental is True
    decisions = _decisions_by_name(changed)
    assert decisions["RecOnly"].outcome == "reparsed"
    assert decisions["RecOnly"].reason == "datecode-changed"
    _assert_exact_equivalence(changed.picture, _parse_full(changed_source))


def test_depth_limit_boundary_accepts_exact_depth_and_rejects_one_less(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_source = _source()
    path, cache, _seeded = _seed_cache(tmp_path, old_source)
    picture = _parse_full(old_source)
    depth = 1
    while incmod._first_too_deep(picture, depth) is not None:
        depth += 1
    assert depth > 1
    new_source = _source(rec_a_datecode=70)

    with monkeypatch.context() as context:
        context.setattr(incmod, "MAX_SOURCE_DEPTH", depth)
        accepted = _incremental_edit(path, cache, new_source)
    assert accepted.used_incremental is True
    assert accepted.fallback_reason is None
    _assert_exact_equivalence(accepted.picture, _parse_full(new_source))

    with monkeypatch.context() as context:
        context.setattr(incmod, "MAX_SOURCE_DEPTH", depth - 1)
        rejected = _incremental_edit(path, cache, new_source)
    _assert_fallback_result(rejected, new_source)
    assert rejected.fallback_reason is not None
    assert "depth" in rejected.fallback_reason


def test_incremental_depth_check_counts_immutable_leaf_segments_inside_containers() -> None:
    def module_type_with_unary_chain(wrappers: int) -> ModuleTypeDef:
        expression: SLExpression = VarRef("Source")
        for _ in range(wrappers):
            expression = UnaryOp("-", expression)
        assignment = Assignment(VarRef("Result"), expression)
        equation = Equation(code=[assignment])
        code = ModuleCode(items=[equation])
        return ModuleTypeDef("Rec", modulecode=code)

    too_deep = module_type_with_unary_chain(MAX_SOURCE_DEPTH - 8)
    deepest = incmod._first_too_deep(too_deep, MAX_SOURCE_DEPTH)
    assert isinstance(deepest, IdentifierSegment)
    at_limit = module_type_with_unary_chain(MAX_SOURCE_DEPTH - 9)
    assert incmod._first_too_deep(at_limit, MAX_SOURCE_DEPTH) is None


def test_first_too_deep_ignores_atomic_and_none_container_children() -> None:
    assert incmod._first_too_deep({"values": [None, 1, "text"]}, 10) is None
