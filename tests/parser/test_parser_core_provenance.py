"""Source-provenance tests.

Verify that preprocessing, parsing, AST spans, and diagnostics all refer to the
ORIGINAL source, including for compressed input. Each end-to-end test checks
``original -> preprocess -> parse -> AST node -> span -> slice original source``.
"""

from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar, LiteralString, Protocol, SupportsIndex, overload, runtime_checkable

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedEOF, UnexpectedInput

from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser import preprocessing
from sattline_parser.api import create_parser, parse_source_file
from sattline_parser.errors import describe_parse_error
from sattline_parser.models.ast_model import BasePicture, CodeComment
from sattline_parser.models.expressions import Assignment
from sattline_parser.preprocessing import SCANNER_TOKENS, preprocess_source
from sattline_parser.preprocessing.compressed import PreprocessError, scan_opaque_regions
from sattline_parser.source_document import GENERATED, SourceDocument, is_remapped, remap_tree_to_original

from .._typing_support import assert_isinstance


@runtime_checkable
class _TextParser(Protocol):
    def parse(self, text: str) -> Tree[Token]: ...


def _compress(text: str, targets: list[str] | None = None) -> str:
    """Naive compressor: single-pass longest-match replacement outside strings/comments.

    Mirrors the decoder's opaque-region handling so round-trips are exact.
    """
    reverse: dict[str, str] = {}
    for marker, word in SCANNER_TOKENS.items():
        if word and word not in reverse:
            reverse[word] = marker
    if targets is None:
        # Compress word-like keywords only, so punctuation stays literal and the
        # span assertions below can quote the original compact text directly.
        # Encode every identifier-like keyword, including the underscore-suffixed
        # ones (DateCode_, InVar_): in coded mode a raw word is an identifier, so a
        # compressor that leaves them raw would produce a different program.
        targets = sorted(
            (
                word
                for word in reverse
                if len(word) > 1
                and word.isidentifier()
                and word.casefold() not in {"true", "false", "on", "off", "default"}
            ),
            key=len,
            reverse=True,
        )
    pattern = re.compile("|".join(re.escape(w) for w in targets if w not in ("True", "False")))

    parts: list[str] = []
    last = 0
    for _kind, start, end in _opaque_regions(text):
        parts.append(pattern.sub(lambda m: reverse[m.group(0)], text[last:start]))
        parts.append(text[start:end])
        last = end
    parts.append(pattern.sub(lambda m: reverse[m.group(0)], text[last:]))
    return "".join(parts)


def _opaque_regions(text: str) -> list[tuple[str, int, int]]:
    return scan_opaque_regions(text)


_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "LOCALVARIABLES\n"
    "    Counter: integer := 0;\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "        Counter = Counter + 1;\n"
    "ENDDEF (*BasePicture*);\n"
)

_COMPRESSED = _compress(_PROGRAM)


def test_source_document_identity_maps_positions_exactly() -> None:
    doc = SourceDocument.identity("hello\nworld")
    assert doc.is_identity() is True
    assert doc.map_position(0) == 0
    assert doc.map_position(6) == 6
    assert doc.map_range(1, 5) == (1, 5)
    assert doc.map_range(5, 5) == (5, 5)
    assert doc.line_col(0) == (1, 1)
    assert doc.line_col(6) == (2, 1)


def test_source_document_identity_map_range_is_clamped_to_the_original_text() -> None:
    doc = SourceDocument.identity("hello")
    assert doc.map_range(-3, 99) == (0, 5)
    assert doc.map_range(3, 99) == (3, 5)
    assert doc.map_range(99, 99) == (5, 5)


def test_source_document_char_map_is_a_read_only_property() -> None:
    document = preprocess_source(_COMPRESSED)
    char_map = document.char_map
    assert isinstance(char_map, tuple)
    assert len(char_map) == len(document.normalized_text)
    assert char_map is document._char_map
    assert SourceDocument.identity("plain").char_map is None


def test_source_document_is_importable_from_the_preprocessing_package() -> None:
    assert "SourceDocument" in preprocessing.__all__
    assert preprocessing.SourceDocument is SourceDocument


def test_source_document_is_identity_keys_on_the_map_not_on_the_text() -> None:
    # A caller-supplied identity map over unchanged text is a real map: the
    # remap must run, because the document cannot know the map is the identity.
    mapped = SourceDocument("abc", "abc", (0, 1, 2))
    assert mapped.is_identity() is False
    assert SourceDocument("abc", "abc", None).is_identity() is True


def test_source_document_builds_its_line_index_on_first_use() -> None:
    doc = SourceDocument.identity("a\nb")
    assert doc._line_starts is None
    assert doc.line_col(2) == (2, 1)
    assert doc._line_starts == (0, 2)
    assert doc.line_col(2) == (2, 1)


def test_source_document_rejects_mismatched_char_map() -> None:
    with pytest.raises(ValueError, match="char_map length"):
        SourceDocument("abc", "ab", (0, 1, 2))


def test_source_document_requires_a_map_when_the_texts_differ() -> None:
    with pytest.raises(ValueError, match="char_map is required"):
        SourceDocument("abc", "abd")
    # Equal texts default to the identity document.
    assert SourceDocument("abc", "abc").is_identity() is True


def test_source_document_derives_line_and_column_from_original_text() -> None:
    doc = SourceDocument("a\nb\ncdef", "a\nb\ncdef", tuple(range(8)))
    assert doc.line_col(0) == (1, 1)
    assert doc.line_col(2) == (2, 1)
    assert doc.line_col(4) == (3, 1)
    assert doc.line_col(8) == (3, 5)
    assert doc.line_col(100) == (3, 5)
    assert doc.line_col(-5) == (1, 1)


def test_source_document_map_position_anchors_generated_chars_backward() -> None:
    # "XY" is original, "G" is generated between X and Y.
    doc = SourceDocument("XY", "XGY", (0, GENERATED, 1))
    assert doc.map_position(1) == 0
    assert doc.map_position(2) == 1
    assert doc.map_range(1, 2) == (0, 2)


def test_source_document_map_range_fully_inside_generated_run() -> None:
    # A two-character generated run ";;" sits between the real chars "A" and "B".
    doc = SourceDocument("AB", "A;;B", (0, GENERATED, GENERATED, 1))
    # Entirely generated range: never invents an exact position; the start
    # anchors to the nearest preceding real char, the end to the following one.
    assert doc.map_range(1, 3) == (0, 2)
    assert doc.map_range(1, 2) == (0, 2)
    # Ranges on surviving real characters stay exact.
    assert doc.map_range(0, 1) == (0, 1)
    assert doc.map_range(3, 4) == (1, 2)
    # Start in the generated run, end at a real char: both anchors apply.
    assert doc.map_range(2, 4) == (0, 2)


def test_source_document_map_range_spans_deleted_region() -> None:
    # "X" is deleted from the original: it has no normalized counterpart.
    doc = SourceDocument("ABXCD", "ABCD", (0, 1, 3, 4))
    # A range spanning the surviving text around the deletion must include the
    # deleted region in its original-range result (no invented position).
    assert doc.map_range(1, 3) == (1, 4)
    assert doc.map_range(1, 2) == (1, 2)
    assert doc.map_range(2, 3) == (3, 4)


def test_preprocess_source_returns_identity_for_plain_text() -> None:
    doc = preprocess_source(_PROGRAM)
    assert doc.is_identity() is True
    assert doc.normalized_text == _PROGRAM


def test_preprocess_source_decodes_compressed_text_and_roundtrips() -> None:
    doc = preprocess_source(_COMPRESSED)
    assert doc.is_identity() is False
    assert doc.normalized_text == _PROGRAM
    assert doc._char_map is not None
    assert len(doc._char_map) == len(doc.normalized_text)


def test_decode_compressed_marks_unknown_marker_as_error_not_space() -> None:
    # `#00` is a well-formed compact code that the scanner table does not
    # define, so it must be reported rather than replaced by whitespace.
    with pytest.raises(PreprocessError, match=r"Unknown compressed marker '#00'"):
        preprocess_source("#00")


def test_decode_compressed_never_rewrites_string_content() -> None:
    # Syntax-looking text inside strings/comments must survive untouched.
    source = _PROGRAM.replace('"SyntaxVersion"', '"ENDDEF; := TrueVar #71 duration := 5s"')
    source = source.replace("(*BasePicture*)", "(* ENDDEF; := TrueVar #71 duration := 5s *)")
    doc = preprocess_source(_compress(source))
    assert '"ENDDEF; := TrueVar #71 duration := 5s"' in doc.normalized_text
    assert "(* ENDDEF; := TrueVar #71 duration := 5s *)" in doc.normalized_text
    # The markers inside opaque regions must not have been decoded.
    assert "#71" in doc.normalized_text
    # No unknown marker error may surface for markers inside strings/comments.
    with pytest.raises(PreprocessError):
        preprocess_source(_compress(source) + " #00")  # a REAL unknown marker outside regions still errors


def test_decode_compressed_protects_nested_comments_and_escaped_quotes() -> None:
    source = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "(* outer (* nested #71 ENDDEF; *) comment *)\n"
        "LOCALVARIABLES\n"
        '    S: string := "a ""quoted"" ENDDEF; #71";\n'
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    doc = preprocess_source(_compress(source))
    assert "(* outer (* nested #71 ENDDEF; *) comment *)" in doc.normalized_text
    assert '"a ""quoted"" ENDDEF; #71"' in doc.normalized_text


def test_decode_compressed_only_rewrites_date_timestamps_after_arrow() -> None:
    # "=>" followed by a NON-timestamp string must not be rewritten to Time_Value.
    source = _PROGRAM.replace("Counter = Counter + 1;", 'P => "not-a-timestamp";')
    compressed = _compress(source)
    doc = preprocess_source(compressed)
    assert "=> Time_Value" not in doc.normalized_text
    assert 'P => "not-a-timestamp";' in doc.normalized_text


def test_parse_compressed_source_spans_slice_original_source() -> None:
    bp = parser_core_parse_source_text(_COMPRESSED)
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    assignment = bp.modulecode.equationblocks[0].code[0]
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    assert assignment.target.span is not None
    slice_text = _COMPRESSED[assignment.span.start : assignment.span.end]
    # "=" is stored as the "#8?" marker in the original compressed text.
    assert slice_text.replace("#8?", "=") == "Counter = Counter + 1"
    assert _COMPRESSED[assignment.target.span.start : assignment.target.span.end] == "Counter"
    assert bp.localvariables[0].declaration_span is not None
    assert _COMPRESSED[bp.localvariables[0].declaration_span.start : bp.localvariables[0].declaration_span.end] == (
        "Counter"
    )


def test_parse_plain_source_spans_slice_original_source() -> None:
    bp = parser_core_parse_source_text(_PROGRAM)
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    assignment = bp.modulecode.equationblocks[0].code[0]
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    assert assignment.target.span is not None
    assert _PROGRAM[assignment.span.start : assignment.span.end] == "Counter = Counter + 1"
    assert _PROGRAM[assignment.target.span.start : assignment.target.span.end] == "Counter"


def test_parse_compressed_source_multiline_construct_spans_slice_original() -> None:
    # A multi-line structural comment must slice the ORIGINAL source exactly.
    source = _PROGRAM.replace(
        "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n        Counter = Counter + 1;",
        "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "        (* first line\n           second line *)\n"
        "        Counter = Counter + 1;",
    )
    compressed = _compress(source)
    bp = parser_core_parse_source_text(compressed)
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    comment = next(item for item in equation.code if isinstance(item, CodeComment))
    assert comment.span is not None
    assert compressed[comment.span.start : comment.span.end] == "(* first line\n           second line *)"
    assignment = equation.code[1]
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    assert compressed[assignment.span.start : assignment.span.end].replace("#8?", "=") == "Counter = Counter + 1"


def test_parse_compressed_source_error_maps_to_original_source() -> None:
    bad = _COMPRESSED + " THIS IS GARBAGE !!!"
    with pytest.raises(UnexpectedInput) as exc_info:
        parser_core_parse_source_text(bad)
    exc = exc_info.value
    assert is_remapped(exc)
    original_lines = bad.splitlines()
    assert exc.line == len(original_lines)
    assert exc.column is not None
    details = describe_parse_error(exc, bad)
    assert details.line is not None
    assert details.line == len(original_lines)
    assert original_lines[details.line - 1] == " THIS IS GARBAGE !!!"


def test_parse_compressed_source_unknown_marker_raises_clear_error() -> None:
    with pytest.raises(PreprocessError, match="Unknown compressed marker"):
        parser_core_parse_source_text(_COMPRESSED.replace("#85", "#00"))


def test_parse_source_file_and_parse_source_text_have_consistent_provenance(tmp_path: Path) -> None:
    file_path = tmp_path / "Compressed.s"
    file_path.write_bytes(_COMPRESSED.encode("utf-8"))
    from_file = parse_source_file(file_path)
    from_text = parser_core_parse_source_text(_COMPRESSED)
    assert from_file.modulecode is not None
    assert from_text.modulecode is not None
    assert from_file.modulecode.equationblocks is not None
    assert from_text.modulecode.equationblocks is not None
    assert from_file.modulecode.equationblocks[0].code[0].span == from_text.modulecode.equationblocks[0].code[0].span
    # No double-decode: spans still point into the original compressed file text.
    raw = file_path.read_bytes().decode("utf-8")
    assignment = from_file.modulecode.equationblocks[0].code[0]
    assert assignment.span is not None
    assert raw[assignment.span.start : assignment.span.end].replace("#8?", "=") == "Counter = Counter + 1"


def test_describe_parse_error_maps_untagged_exception_with_source_document() -> None:
    bad = _COMPRESSED + " THIS IS GARBAGE !!!"
    source_doc = preprocess_source(bad)
    raw_parser = assert_isinstance(create_parser(), _TextParser)
    try:
        raw_parser.parse(source_doc.normalized_text)
    except UnexpectedInput as exc:
        # Raw exception carries normalized coordinates and is not tagged.
        assert not is_remapped(exc)
        details = describe_parse_error(exc, bad, source_document=source_doc)
        assert details.line is not None
        assert details.line == len(bad.splitlines())
        assert bad.splitlines()[details.line - 1] == " THIS IS GARBAGE !!!"
    else:
        pytest.fail("expected a parse error")


def test_parse_compressed_source_preserves_modulecode_from_source() -> None:
    # EQUATIONBLOCK with preceding ModuleCode is preserved as-is.
    source = _PROGRAM
    compressed = _compress(source)
    doc = preprocess_source(compressed)
    assert "ModuleCode" in doc.normalized_text
    bp = parser_core_parse_source_text(compressed)
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    assignment = equation.code[0]
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    block_slice = compressed[assignment.span.start : assignment.span.end]
    assert "Counter" in block_slice
    assert assignment.span.start < assignment.span.end


def test_describe_parse_error_with_source_document_but_no_offset() -> None:
    class FakeUnexpectedInput(UnexpectedEOF):
        def __init__(self) -> None:
            pass

        line = 3
        column = 5
        pos_in_stream = None

        def __str__(self) -> LiteralString:
            return "Unexpected end of input"

    details = describe_parse_error(
        FakeUnexpectedInput(),
        _PROGRAM,
        source_document=SourceDocument.identity(_PROGRAM),
    )
    assert details.line == 3
    assert details.column == 5


def test_concurrent_parses_with_nested_comments_do_not_interfere() -> None:
    """Regression: the cached parser's lexer is shared across parses.

    Comment depth is per-parse state; concurrent parses of nested-comment
    sources must not corrupt each other.
    """
    source = _PROGRAM.replace(
        "Counter = Counter + 1;",
        "Counter = Counter + 1;\n"
        "        (* outer (* level 2 (* level 3 *) level 2 *) trailing *)\n"
        "        Counter = Counter * 2;",
    )
    results: list[BasePicture] = []

    def _worker(barrier: threading.Barrier) -> None:
        barrier.wait()
        for _ in range(20):
            results.append(parser_core_parse_source_text(source))

    thread_count = 8
    barrier = threading.Barrier(thread_count)
    with ThreadPoolExecutor(max_workers=thread_count) as pool:
        futures = [pool.submit(_worker, barrier) for _ in range(thread_count)]
        exceptions = [future.exception() for future in futures]
    errors = [exc for exc in exceptions if exc is not None]

    assert errors == []
    assert len(results) == thread_count * 20
    for bp in results:
        assert bp.modulecode is not None
        assert bp.modulecode.equationblocks is not None
        equation = bp.modulecode.equationblocks[0]
        comments = [item for item in equation.code if isinstance(item, CodeComment)]
        assert any("level 3" in c.text for c in comments)


def test_compressed_source_eof_maps_to_original_boundary() -> None:
    # EOF is a boundary position, not the position of the final character:
    # map_position(len(normalized)) must equal the end of the original source
    # when the trailing characters are real.
    doc = preprocess_source(_COMPRESSED)
    eof = doc.map_position(len(doc.normalized_text))
    assert eof is not None
    assert eof == len(_COMPRESSED)
    assert doc.normalized_text[-1] == "\n"
    assert _COMPRESSED[eof - 1] == "\n"


def test_compressed_source_decoded_keyword_has_generated_provenance() -> None:
    # ModuleCode decoded from #84 marker has GENERATED provenance because
    # the replacement text shares no characters with the marker.
    source = _PROGRAM
    compressed = _compress(source)
    doc = preprocess_source(compressed)
    assert "ModuleCode" in doc.normalized_text
    idx = doc.normalized_text.index("ModuleCode")
    assert doc._char_map is not None
    for i in range(idx, idx + len("ModuleCode")):
        assert doc._char_map[i] == -1
    # EOF still maps to the original boundary because the final characters are real.
    eof = doc.map_position(len(doc.normalized_text))
    assert eof == len(compressed)


def test_compressed_source_parser_error_at_eof_maps_into_original_source() -> None:
    # Truncate right after the EQUATIONBLOCK marker so the parser expects the
    # rest of the equation header but hits EOF.
    marker = next(marker for marker, word in SCANNER_TOKENS.items() if word == "EQUATIONBLOCK")
    code_pos = _COMPRESSED.index(marker) + len(marker)
    truncated = _COMPRESSED[:code_pos]
    assert truncated
    doc = preprocess_source(truncated)
    raw_parser = assert_isinstance(create_parser(), _TextParser)
    with pytest.raises(UnexpectedInput) as exc_info:
        raw_parser.parse(doc.normalized_text)
    exc = exc_info.value
    mapped = doc.map_position(exc.pos_in_stream or 0)
    assert mapped is not None
    assert 0 <= mapped <= len(truncated)
    details = describe_parse_error(exc, truncated, source_document=doc)
    assert details.line is not None
    assert 1 <= details.line <= len(truncated.splitlines())
    assert details.column is not None
    assert details.column >= 1


def test_remap_tree_to_original_is_noop_for_identity_documents() -> None:
    tree = assert_isinstance(create_parser(), _TextParser).parse(_PROGRAM)
    first = tree.children[0]
    assert isinstance(first, Tree)
    before = first.meta.start_pos
    remap_tree_to_original(tree, SourceDocument.identity(_PROGRAM))
    assert first.meta.start_pos == before


def test_is_decoded_range_separates_codes_from_raw_text() -> None:
    plain = SourceDocument("text", "text", None)
    assert plain.is_decoded_range(0, 4) is False

    document = preprocess_source('"Syntax version 2.23, date: 2026-10-27-12:00:00.000 C"\n#22 X\n')
    decoded_start = document.normalized_text.index("SEQUENCE")
    raw_start = document.normalized_text.index("X")

    assert document.is_decoded_range(decoded_start, decoded_start + len("SEQUENCE")) is True
    assert document.is_decoded_range(raw_start, raw_start + 1) is False
    assert document.is_decoded_range(-1, 4) is False
    assert document.is_decoded_range(5, 5) is False
    assert document.is_decoded_range(0, len(document.normalized_text) + 1) is False


# ---------------------------------------------------------------------------
# Anchoring cost: one index, logarithmic lookups
# ---------------------------------------------------------------------------


class _CountingCharMap(tuple[int, ...]):
    """A character map that counts how often a mapping reads a position."""

    reads: ClassVar[int] = 0

    @overload
    def __getitem__(self, key: SupportsIndex, /) -> int: ...

    @overload
    def __getitem__(self, key: slice[SupportsIndex | None], /) -> tuple[int, ...]: ...

    def __getitem__(self, key: SupportsIndex | slice[SupportsIndex | None], /) -> int | tuple[int, ...]:
        type(self).reads += 1
        if isinstance(key, slice):
            return super().__getitem__(key)
        return super().__getitem__(key)


def _generated_run_document(length: int) -> SourceDocument:
    """A document whose normalized text is one long generated run."""
    return SourceDocument("X", "G" * length, _CountingCharMap([GENERATED] * length))


def test_map_position_does_not_rescan_a_generated_run() -> None:
    # Regression: anchoring used to walk the map one entry at a time, so mapping
    # every offset of an N-character generated run cost O(N^2). The anchor index
    # is built once and each lookup reads a constant number of entries.
    document = _generated_run_document(2000)
    assert document.map_position(1999) == 0  # builds the anchor index
    _CountingCharMap.reads = 0

    for offset in range(2000):
        assert document.map_position(offset) == 0

    assert _CountingCharMap.reads <= 2000


def test_map_range_does_not_rescan_a_generated_run() -> None:
    document = _generated_run_document(2000)
    assert document.map_range(0, 2000) == (0, 1)  # builds the anchor index
    _CountingCharMap.reads = 0

    for end in range(1, 2001):
        assert document.map_range(0, end) == (0, 1)

    assert _CountingCharMap.reads <= 2000


def test_identity_documents_never_build_the_anchor_index() -> None:
    document = SourceDocument.identity(_PROGRAM)

    assert document.map_position(3) == 3
    assert document.map_range(0, 4) == (0, 4)
    assert document.is_decoded_range(0, 4) is False
    assert document._anchor_index is None


def test_compressed_adjacent_markers_decode_and_remap_to_the_original() -> None:
    # Markers written back to back (no separator) produce one long generated run.
    # Every span must still slice the original compact source.
    adjacent = _COMPRESSED.replace(
        "Counter = Counter + 1",
        "Counter = " + "#01" * 8 + " Counter + 1" + ")" * 8,
    )

    document = preprocess_source(adjacent)

    assert document.normalized_text.count("((((((((") == 1
    assert "Counter = " + "(" * 8 + " Counter + 1" + ")" * 8 in document.normalized_text
    # A generated character anchors to the nearest preceding real character.
    first_paren = document.normalized_text.index("(" * 8)
    anchor = document.map_position(first_paren)
    assert anchor is not None
    assert anchor == adjacent.index("#01") - 1
    assert adjacent[anchor] == " "

    picture = parser_core_parse_source_text(adjacent)
    assert picture.modulecode is not None
    assert picture.modulecode.equationblocks is not None
    assignment = picture.modulecode.equationblocks[0].code[0]
    assert isinstance(assignment, Assignment)
    assert assignment.span is not None
    assert adjacent[assignment.span.start : assignment.span.end] == (
        "Counter = " + "#01" * 8 + " Counter + 1" + ")" * 8
    )
