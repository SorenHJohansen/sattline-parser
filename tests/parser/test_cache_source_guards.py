"""Focused guards for source preprocessing, provenance, and parser cache changes."""

from __future__ import annotations

import os
import time
import tracemalloc
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest
from lark import Token, Tree

from sattline_parser import source_io
from sattline_parser.preprocessing import compressed
from sattline_parser.preprocessing.compressed import preprocess_source
from sattline_parser.source_document import (
    GENERATED,
    SourceDocument,
    remap_tree_to_original,
)
from sattline_parser.source_io import (
    _lark_staging_path,
    _load_cached_lark_parser,
    _parser_cache_path,
    _warm_lark_lexers,
    parse_source_text,
)

from .._typing_support import invalid_value

_HEADER_N = '"Syntax version 2.23, date: 2026-10-26-12:00:00.000 N"\n'
_HEADER_C = '"Syntax version 2.23, date: 2026-10-26-12:00:00.000 C"\n'
_PROGRAM = (
    _HEADER_N
    + '"Original file date: ---"\n'
    + '"Program date: 2026-04-23-12:00:00.000, name: MinimalProgram"\n'
    + "BasePicture Invocation\n"
    + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
    + "    ) : MODULEDEFINITION DateCode_ 1\n"
    + "ModuleDef\n"
    + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "ENDDEF (*BasePicture*);\n"
)


def test_parse_source_text_strips_a_leading_text_bom() -> None:
    picture = parse_source_text("\ufeff" + _PROGRAM, log_failures=False)

    assert picture.name == "BasePicture"


def test_preprocess_source_strips_a_leading_text_bom_before_classification() -> None:
    document = preprocess_source("\ufeff" + _HEADER_C + "Plain text without markers\n")

    assert document.is_identity()
    assert not document.original_text.startswith("\ufeff")
    assert document.normalized_text.startswith(_HEADER_C)


def test_source_document_rejects_a_bare_minus_one_as_generated() -> None:
    with pytest.raises(ValueError, match="GENERATED"):
        SourceDocument("XY", "XGY", (0, -1, 1))

    document = SourceDocument("XY", "XGY", (0, GENERATED, 1))
    assert document.map_position(1) == 0
    assert document.char_map == (0, GENERATED, 1)


def test_source_document_rejects_other_negative_and_non_integer_entries() -> None:
    with pytest.raises(ValueError, match="outside original_text"):
        SourceDocument("abc", "abc", (0, -2, 1))
    with pytest.raises(ValueError, match="outside original_text"):
        SourceDocument("abc", "abc", invalid_value((0, "1", 1)))


def test_header_c_markerless_source_never_builds_a_map_or_calls_the_decoder(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _HEADER_C + ("plain body line\n" * 120_000)
    source.encode("ascii")

    def _forbidden(*args: object, **kwargs: object) -> tuple[str, array[int]]:
        del args, kwargs
        raise AssertionError("must not decode markerless source")

    monkeypatch.setattr(compressed, "_decode_compact", _forbidden)

    tracemalloc.start()
    try:
        document = preprocess_source(source)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert document.is_identity()
    assert document.normalized_text is source
    assert peak < 8 * 1024 * 1024


def test_compact_decoded_map_does_not_materialize_python_integer_lists() -> None:
    fragment = "#71 Demo #84 Tail ENDIF; (* note #71 *)\n"
    source = _HEADER_C + fragment * 8_000
    tracemalloc.start()
    try:
        document = preprocess_source(source)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not document.is_identity()
    assert isinstance(document._compact_map, array)
    assert document._char_map_cache is None
    assert peak < 24 * 1024 * 1024


def test_markerless_header_c_with_markers_inside_opaque_text_is_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _HEADER_C + 'Var := "#71 not a marker"; (* #84 comment *)\n'

    def _refuse(*args: object, **kwargs: object) -> object:
        raise AssertionError("no marker outside opaque text, so no decode")

    monkeypatch.setattr(compressed, "_decode_compact", _refuse)
    document = preprocess_source(source)

    assert document.is_identity()
    assert document.normalized_text == source


def test_tree_remapping_does_not_call_map_position_per_node(monkeypatch: pytest.MonkeyPatch) -> None:
    document = SourceDocument("AxB", "AB", (0, 2))
    tree: Tree[Token] = Tree(
        "wrapper",
        [Token("NAME", "B", start_pos=1, end_pos=2, line=1, column=2)],
    )
    tree.meta.start_pos = 0
    tree.meta.end_pos = 2

    def _forbidden(self: SourceDocument, norm_offset: int) -> int | None:
        del self, norm_offset
        raise AssertionError("remap should use the cached anchor lookup")

    monkeypatch.setattr(SourceDocument, "map_position", _forbidden)
    monkeypatch.setattr(SourceDocument, "map_range", _forbidden)

    remap_tree_to_original(tree, document)

    token = tree.children[0]
    assert isinstance(token, Token)
    assert (token.start_pos, token.end_pos) == (2, 3)
    assert (token.line, token.column) == (1, 3)


def test_lark_cache_path_tracks_package_regex_and_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(source_io, "_parser_cache_dir", lambda: tmp_path)
    base = _parser_cache_path(start="start", propagate_positions=True)
    assert base is not None

    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "__version__", "0.0.0-test")
        assert _parser_cache_path(start="start", propagate_positions=True) != base

    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io._regex, "__version__", "0.0.0-test")
        assert _parser_cache_path(start="start", propagate_positions=True) != base

    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "_PARSER_OPTIONS", "parser=earley")
        assert _parser_cache_path(start="start", propagate_positions=True) != base


def test_lark_cache_header_read_is_bounded(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.lark"
    cache_path.write_bytes(b"x" * (2 * 1024 * 1024))

    tracemalloc.start()
    try:
        loaded = _load_cached_lark_parser(cache_path, start="start", propagate_positions=True)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert loaded is None
    assert peak < 256 * 1024


def test_abandoned_lark_staging_files_are_cleaned_and_inflight_ones_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_path = tmp_path / "cache.lark"

    def _path(*, start: str, propagate_positions: bool) -> str:
        del start, propagate_positions
        return str(cache_path)

    monkeypatch.setattr(source_io, "_parser_cache_path", _path)
    abandoned = _lark_staging_path(cache_path)
    abandoned.write_bytes(b"partial")
    old = time.time() - 7200
    os.utime(abandoned, (old, old))
    inflight = _lark_staging_path(cache_path)
    inflight.write_bytes(b"partial")

    source_io.build_lark_parser()

    assert not abandoned.exists()
    assert inflight.exists()
    assert cache_path.is_file()
    inflight.unlink()


def test_warming_a_lexer_builds_each_scanner_once() -> None:
    calls: list[int] = []

    class _Basic:
        @property
        def scanner(self) -> object:
            calls.append(id(self))
            return object()

    shared = _Basic()
    other = _Basic()
    lexer = SimpleNamespace(lexers={0: shared, 1: shared, 2: other}, root_lexer=shared, _comment_lexer=other)
    parser = SimpleNamespace(parser=SimpleNamespace(lexer=lexer))

    _warm_lark_lexers(invalid_value(parser))

    assert sorted(calls) == sorted([id(shared), id(other)])
