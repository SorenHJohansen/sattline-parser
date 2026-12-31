"""Unit tests for the incremental fragment cache (``project/fragment_cache.py``)."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import os
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from sattline_parser.api import parse_source_file, parse_source_text
from sattline_parser.incremental.fragment import DeclarationFragment, parse_fragment_source
from sattline_parser.incremental.rebase import map_ast_spans
from sattline_parser.incremental.scan import ScannedLayout, layout_from_parsed
from sattline_parser.models.ast_model import BasePicture, ModuleSection, SourceSpan
from sattline_parser.project import FileASTCache
from sattline_parser.project import fragment_cache as fc
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.fragment_cache import (
    FRAGMENT_CACHE_VERSION,
    FragmentASTCache,
    FragmentCacheState,
    declaration_identity,
    fragment_identity,
)
from sattline_parser.project.source_proof import source_snapshot
from sattline_parser.revisions import DeclarationKind
from sattline_parser.source_document import SourceDocument

from .._typing_support import invalid_value

_SOURCE = "\n".join(
    [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        '"Program date: ---, name: FragmentCacheFixture"',
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
        "TYPEDEFINITIONS",
        "   OuterRec = RECORD DateCode_ 2",
        "      Field: integer;",
        "   ENDDEF (*outer rec*);",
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
        "   InstA Invocation : OuterType (P => 1);",
        "MODULEDEF",
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
        "ENDDEF (*BasePicture*);",
        "",
    ]
)

_ALL_IDENTITIES = (
    (DeclarationKind.RECORD, (("TYPEDEF:OUTERREC", 0),), None),
    (DeclarationKind.MODULE_TYPE, (("TYPEDEF:OUTERTYPE", 0),), None),
    (DeclarationKind.MODULE, (("SINGLEA", 0),), None),
    (DeclarationKind.FRAME_MODULE, (("FRAMEA", 0),), None),
    (DeclarationKind.MODULE_INSTANCE, (("INSTA", 0),), "OUTERTYPE"),
)


def _write_code(directory: Path, name: str = "Prog.s") -> Path:
    path = directory / name
    path.write_bytes(_SOURCE.encode("utf-8"))
    return path


def _root_shell(picture: BasePicture, *, name: str | None = None) -> BasePicture:
    return BasePicture(
        header=picture.header,
        name=picture.name if name is None else name,
        program_name=picture.program_name,
        header_info=picture.header_info,
        position=picture.position,
        origin_file=picture.origin_file,
        origin_lib=picture.origin_lib,
        trailing_comments=list(picture.trailing_comments),
        datecode=picture.datecode,
        is_frame_module=picture.is_frame_module,
        sections=[],
        full_range=picture.full_range,
    )


def _localize_section(section: ModuleSection, start: int, source: str) -> ModuleSection:
    section_text = source[start:]
    document = SourceDocument.identity(section_text)

    def mapper(span: SourceSpan) -> SourceSpan:
        local_start = span.start - start
        local_end = span.end - start
        line, column = document.line_col(local_start)
        return SourceSpan(start=local_start, end=local_end, line=line, column=column)

    return map_ast_spans(section, mapper)


def _state_and_picture(source: str = _SOURCE) -> tuple[FragmentCacheState, BasePicture, ScannedLayout]:
    picture = parse_source_text(source, log_failures=False)
    layout = layout_from_parsed(picture, source)
    assert layout.unsafe_reason is None
    sections = tuple(
        _localize_section(section, scanned.start, source)
        for section, scanned in zip(picture.sections, layout.sections, strict=True)
    )
    declarations: dict[fc.FragmentIdentity, DeclarationFragment] = {}
    for scanned_section in layout.sections:
        for declaration in scanned_section.declarations:
            declaration_text = source[declaration.start : declaration.end]
            declarations[declaration_identity(declaration)] = parse_fragment_source(
                declaration_text,
                declaration.kind,
            )
    state = FragmentCacheState(
        layout=layout,
        root_shell=_root_shell(picture),
        sections=sections,
        declarations=declarations,
    )
    return state, picture, layout


def _state() -> FragmentCacheState:
    return _state_and_picture()[0]


def _entry_names(cache: FragmentASTCache, code_path: Path, state: FragmentCacheState) -> tuple[str, str, list[str]]:
    root_name = cache._root_entry_name(code_path, "draft", fc._root_shell_check(state.root_shell))
    refs = fc._build_refs(cache, code_path, "draft", state)
    return (
        cache._layout_entry_name(code_path, "draft"),
        root_name,
        [ref.name for ref in refs],
    )


def _open_directory(cache: FragmentASTCache) -> PrivateDirectory:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    return directory


def _rewrite_layout(
    cache: FragmentASTCache,
    code_path: Path,
    state: FragmentCacheState,
    mutate: Callable[[dict[str, object]], None],
    *,
    meta: dict[str, object] | None = None,
) -> None:
    layout_name, root_name, _fragment_names = _entry_names(cache, code_path, state)
    refs = fc._build_refs(cache, code_path, "draft", state)
    record: dict[str, object] = {
        "layout": fc._layout_to_plain(state.layout),
        "sections": list(state.sections),
        "root_shell_ref": {
            "role": "root-shell",
            "path": fc._code_path_key(code_path),
            "mode": "draft",
            "shell_check": fc._root_shell_check(state.root_shell),
            "entry": root_name,
        },
        "fragment_refs": [fc._ref_to_plain(ref) for ref in refs],
    }
    mutate(record)
    directory = _open_directory(cache)
    try:
        key = fc._read_key(directory)
        assert key is not None
        snapshot = source_snapshot(code_path)
        assert snapshot is not None
        payload = {
            "version": FRAGMENT_CACHE_VERSION,
            "meta": meta if meta is not None else fc._layout_meta(code_path, "draft", cache._fingerprint, snapshot),
            "record": record,
        }
        fc._write_entry(directory, layout_name, payload, key=key)
    finally:
        directory.close()


def test_save_and_load_state_round_trip_preserves_layout_shell_sections_and_fragments(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state, _picture, layout = _state_and_picture()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.enabled
    assert not cache.read_only
    assert cache.save_state(code_path, "draft", state) is True

    loaded = cache.load_state(code_path, "draft")

    assert loaded is not None
    assert loaded.layout == state.layout
    assert loaded.root_shell == state.root_shell
    assert loaded.sections == state.sections
    assert loaded.declarations == state.declarations
    assert set(loaded.declarations) == set(_ALL_IDENTITIES)
    assert loaded.root_shell.sections == []
    assert loaded.root_shell.full_range == state.root_shell.full_range
    assert loaded.root_shell.header == state.root_shell.header
    assert loaded.root_shell.header_info == state.root_shell.header_info
    assert loaded.root_shell.trailing_comments == state.root_shell.trailing_comments
    assert loaded.layout.header_prefix_check == layout.header_prefix_check
    assert loaded.layout.root_header_check == layout.root_header_check
    assert loaded.layout.footer_check == layout.footer_check
    for saved_section, loaded_section in zip(state.sections, loaded.sections, strict=True):
        assert isinstance(loaded_section, ModuleSection)
        assert loaded_section.span == saved_section.span
        assert loaded_section.kind == saved_section.kind
    for identity, node in loaded.declarations.items():
        assert node == state.declarations[identity]
    outer_type = next(
        declaration
        for section in loaded.layout.sections
        for declaration in section.declarations
        if declaration.kind is DeclarationKind.MODULE_TYPE
    )
    assert [child.name for child in outer_type.children] == ["InnerRec", "InnerInst"]
    assert [child.kind for child in outer_type.children] == [
        DeclarationKind.RECORD,
        DeclarationKind.MODULE_INSTANCE,
    ]
    assert cache.hits == 1
    assert cache.misses == 0
    assert cache.load_state(code_path, "official") is None
    assert cache.hits == 1
    assert cache.misses == 1


def test_round_trip_accepts_same_named_top_level_modules(tmp_path: Path) -> None:
    lines = ["SUBMODULES"]
    for index in range(4):
        lines.extend(
            [
                f"   CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ {index + 1}",
                "   SUBMODULES",
                f"      L1 Invocation : MODULEDEFINITION DateCode_ {index + 11} (Frame_Module)",
                "      ENDDEF (*L1*);",
                f"   ENDDEF (*parent {index}*);",
            ]
        )
    prefix = _SOURCE.split("TYPEDEFINITIONS", 1)[0]
    body = "\n".join(lines)
    source = f"{prefix}{body}\nENDDEF (*BasePicture*);\n"
    state, _picture, _layout = _state_and_picture(source)
    code_path = tmp_path / "Prog.s"
    code_path.write_text(source, encoding="utf-8")
    cache = FragmentASTCache(tmp_path / "cache")

    assert cache.save_state(code_path, "draft", state) is True
    loaded = cache.load_state(code_path, "draft")

    assert loaded is not None
    assert len(loaded.declarations) == 4
    assert [identity[1] for identity in loaded.declarations] == [(("CHANGELOG1", index),) for index in range(4)]


def test_load_state_is_a_miss_after_the_source_changes(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    code_path.write_bytes((_SOURCE + "\n").encode("utf-8"))
    assert cache.load_state(code_path, "draft") is None


def test_fragment_identity_folds_path_and_instance_type() -> None:
    first = fragment_identity(
        DeclarationKind.MODULE_INSTANCE,
        (("TypeDef:OuterType", 0), ("InnerInst", 1)),
        "OuterType",
    )
    second = fragment_identity(
        DeclarationKind.MODULE_INSTANCE,
        (("typedef:outertype", 0), ("innerinst", 1)),
        "outertype",
    )
    assert first == second
    assert first[1] == (("TYPEDEF:OUTERTYPE", 0), ("INNERINST", 1))
    assert first[2] == "OUTERTYPE"
    assert fragment_identity(DeclarationKind.RECORD, (("TypeDef:X", 0),))[2] is None


def test_read_only_handle_loads_without_mutating_and_refuses_writes(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    writer = FragmentASTCache(tmp_path / "cache")
    assert writer.save_state(code_path, "draft", state) is True
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}

    reader = FragmentASTCache(tmp_path / "cache", read_only=True)

    assert reader.enabled
    assert reader.read_only
    loaded = reader.load_state(code_path, "draft")
    assert loaded is not None
    assert loaded.layout == state.layout
    assert reader.hits == 1
    assert reader.save_state(code_path, "draft", state) is False
    assert reader.prune_stale_entries() == 0
    assert reader._prune_temporary_files() == 0
    assert reader._enforce_entry_cap() == 0
    assert reader.drain_startup_pruned_entries() == 0
    after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in writer.cache_dir.iterdir()}
    assert after == before


def test_read_only_handle_never_creates_a_cache_directory(tmp_path: Path) -> None:
    reader = FragmentASTCache(tmp_path / "cache", read_only=True)

    assert not reader.enabled
    assert not (tmp_path / "cache").exists()


def test_disabled_and_non_private_cache_roots_stay_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    monkeypatch.setattr("sattline_parser.source_io._IS_WINDOWS", False)
    monkeypatch.setattr("sattline_parser.source_io._getuid", lambda: -1)

    cache = FragmentASTCache(tmp_path / "cache")

    assert not cache.enabled
    assert cache.save_state(code_path, "draft", state) is False
    assert cache.load_state(code_path, "draft") is None
    assert not (tmp_path / "cache").exists()


def test_cache_is_disabled_when_the_fragments_store_is_not_a_directory(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    root.mkdir()
    (root / "fragments").write_text("not a directory", encoding="utf-8")

    cache = FragmentASTCache(root)

    assert not cache.enabled
    assert cache.load_state(_write_code(tmp_path), "draft") is None


@pytest.mark.parametrize("target", ["layout", "root", "fragment"])
@pytest.mark.parametrize(
    "damage",
    ["missing", "truncated", "foreign_magic", "bad_signature", "bad_payload"],
)
def test_corrupt_or_missing_records_return_none(tmp_path: Path, target: str, damage: str) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    layout_name, root_name, fragment_names = _entry_names(cache, code_path, state)
    name = {"layout": layout_name, "root": root_name, "fragment": fragment_names[0]}[target]
    entry = cache.cache_dir / name
    raw = entry.read_bytes()
    if damage == "missing":
        entry.unlink()
    elif damage == "truncated":
        entry.write_bytes(raw[: len(raw) // 2])
    elif damage == "foreign_magic":
        entry.write_bytes(b"SATTLINE-PARSER-AST-V2\n" + raw[len(fc._CACHE_MAGIC) :])
    elif damage == "bad_signature":
        modified = bytearray(raw)
        modified[len(fc._CACHE_MAGIC) + 3] ^= 0xFF
        entry.write_bytes(bytes(modified))
    else:
        modified = bytearray(raw)
        modified[-1] ^= 0xFF
        entry.write_bytes(bytes(modified))

    assert cache.load_state(code_path, "draft") is None


def test_outer_record_payload_tampering_returns_none(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    layout_name, _, _ = _entry_names(cache, code_path, state)
    entry = cache.cache_dir / layout_name
    raw = entry.read_bytes()
    entry.write_bytes(raw[:-1] + b"\x00")

    assert cache.load_state(code_path, "draft") is None


def test_mismatched_layout_fragment_references_return_none(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True

    def wrong_content_check(record: dict[str, object]) -> None:
        refs = cast("list[dict[str, object]]", record["fragment_refs"])
        refs[0]["content_check"] = "0" * 64

    _rewrite_layout(cache, code_path, state, wrong_content_check)
    assert cache.load_state(code_path, "draft") is None

    assert cache.save_state(code_path, "draft", state) is True

    def wrong_identity_kind(record: dict[str, object]) -> None:
        refs = cast("list[dict[str, object]]", record["fragment_refs"])
        refs[0]["kind"] = DeclarationKind.MODULE.value

    _rewrite_layout(cache, code_path, state, wrong_identity_kind)
    assert cache.load_state(code_path, "draft") is None

    assert cache.save_state(code_path, "draft", state) is True

    def wrong_fragment_name(record: dict[str, object]) -> None:
        refs = cast("list[dict[str, object]]", record["fragment_refs"])
        refs[0]["name"] = refs[1]["name"]

    _rewrite_layout(cache, code_path, state, wrong_fragment_name)
    assert cache.load_state(code_path, "draft") is None


def test_mismatched_root_shell_references_and_content_return_none(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state, picture, _layout = _state_and_picture()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True

    def wrong_root_shell_check(record: dict[str, object]) -> None:
        ref = cast("dict[str, object]", record["root_shell_ref"])
        ref["shell_check"] = "0" * 64

    _rewrite_layout(cache, code_path, state, wrong_root_shell_check)
    assert cache.load_state(code_path, "draft") is None

    assert cache.save_state(code_path, "draft", state) is True

    def wrong_root_entry(record: dict[str, object]) -> None:
        ref = cast("dict[str, object]", record["root_shell_ref"])
        ref["entry"] = cast("list[dict[str, object]]", record["fragment_refs"])[0]["name"]

    _rewrite_layout(cache, code_path, state, wrong_root_entry)
    assert cache.load_state(code_path, "draft") is None

    assert cache.save_state(code_path, "draft", state) is True
    root_name = cache._root_entry_name(
        code_path,
        "draft",
        fc._root_shell_check(state.root_shell),
    )
    directory = _open_directory(cache)
    try:
        key = fc._read_key(directory)
        assert key is not None
        other_root = _root_shell(picture, name="ChangedBase")
        payload = {
            "version": FRAGMENT_CACHE_VERSION,
            "meta": fc._root_meta(
                code_path,
                "draft",
                cache._fingerprint,
                fc._root_shell_check(state.root_shell),
            ),
            "record": other_root,
        }
        fc._write_entry(directory, root_name, payload, key=key)
    finally:
        directory.close()
    assert cache.load_state(code_path, "draft") is None


def test_mismatched_fragment_record_metadata_returns_none(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    refs = fc._build_refs(cache, code_path, "draft", state)
    directory = _open_directory(cache)
    try:
        key = fc._read_key(directory)
        assert key is not None
        payload = {
            "version": FRAGMENT_CACHE_VERSION,
            "meta": fc._fragment_meta(code_path, "draft", cache._fingerprint, refs[1]),
            "record": state.declarations[refs[0].identity],
        }
        fc._write_entry(directory, refs[0].name, payload, key=key)
    finally:
        directory.close()

    assert cache.load_state(code_path, "draft") is None


def test_fragment_cache_version_is_part_of_identity_and_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    first_dir = tmp_path / "first"
    writer = FragmentASTCache(first_dir)
    assert writer.save_state(code_path, "draft", state) is True
    first_layout_name = writer._layout_entry_name(code_path, "draft")

    monkeypatch.setattr(fc, "FRAGMENT_CACHE_VERSION", FRAGMENT_CACHE_VERSION + 1)
    reader = FragmentASTCache(first_dir)
    assert reader._layout_entry_name(code_path, "draft") != first_layout_name
    assert reader.load_state(code_path, "draft") is None

    second_dir = tmp_path / "second"
    newer_writer = FragmentASTCache(second_dir)
    assert newer_writer.save_state(code_path, "draft", state) is True

    monkeypatch.setattr(fc, "FRAGMENT_CACHE_VERSION", FRAGMENT_CACHE_VERSION)
    older_reader = FragmentASTCache(second_dir)
    assert older_reader.load_state(code_path, "draft") is None


def test_cache_identity_and_entry_names_change_with_parser_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    root_check = fc._root_shell_check(state.root_shell)
    ref = fc._build_refs(cache, code_path, "draft", state)[0]
    identity_text = cache._identity_text()
    layout_name = cache._layout_entry_name(code_path, "draft")
    root_name = cache._root_entry_name(code_path, "draft", root_check)
    fragment_name = cache.fragment_entry_name(code_path, "draft", ref)

    changes: list[tuple[str, object]] = [
        ("__version__", "0.0.0"),
        ("grammar_fingerprint", lambda: "0" * 64),
        ("AST_CODEC_VERSION", fc.AST_CODEC_VERSION + 1),
    ]
    for attribute, value in changes:
        with monkeypatch.context() as context:
            context.setattr(fc, attribute, value)
            assert cache._identity_text() != identity_text
            assert cache._layout_entry_name(code_path, "draft") != layout_name
            assert cache._root_entry_name(code_path, "draft", root_check) != root_name
            assert cache.fragment_entry_name(code_path, "draft", ref) != fragment_name

    with monkeypatch.context() as context:
        context.setattr(fc._ast_codec, "AST_CODEC_VERSION", fc.AST_CODEC_VERSION + 1)
        assert cache._identity_text() != identity_text
        assert cache._layout_entry_name(code_path, "draft") != layout_name

    with monkeypatch.context() as context:
        context.setattr(cache, "_fingerprint", "0" * 64)
        assert cache._identity_text() != identity_text
        assert cache._layout_entry_name(code_path, "draft") != layout_name


def test_prune_removes_foreign_old_abandoned_and_vanished_entries(tmp_path: Path) -> None:
    code_a = _write_code(tmp_path, "A.s")
    code_b = _write_code(tmp_path, "B.s")
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_a, "draft", state) is True
    assert cache.save_state(code_b, "draft", state) is True
    foreign_old = cache.cache_dir / f"{'1' * 64}-foreign.pickle"
    foreign_fresh = cache.cache_dir / f"{'0' * 64}-foreign.pickle"
    temp_old = cache.cache_dir / "abandoned.pickle.tmp"
    temp_fresh = cache.cache_dir / "inflight.pickle.tmp"
    for path in (foreign_old, foreign_fresh, temp_old, temp_fresh):
        path.write_bytes(b"x")
    old = time.time() - 7200
    for path in (foreign_old, temp_old):
        os.utime(path, (old, old))
    code_b.unlink()

    removed = cache.prune_stale_entries()

    assert removed >= 2
    assert not foreign_old.exists()
    assert foreign_fresh.exists()
    assert not temp_old.exists()
    assert temp_fresh.exists()
    assert cache.load_state(code_a, "draft") is not None
    assert cache.load_state(code_b, "draft") is None


def test_entry_cap_bounds_startup_and_run_writes(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    writer = FragmentASTCache(tmp_path / "cache")
    assert writer.save_state(code_path, "draft", state) is True
    assert len(list(writer.cache_dir.glob("*.pickle"))) > 3

    restarted = FragmentASTCache(tmp_path / "cache", max_entries=3)

    assert restarted.enabled
    assert restarted.drain_startup_pruned_entries() > 0
    assert len(list(restarted.cache_dir.glob("*.pickle"))) <= 3

    capped = FragmentASTCache(tmp_path / "capped", max_entries=2)
    assert capped.save_state(code_path, "draft", state) is True
    assert len(list(capped.cache_dir.glob("*.pickle"))) <= 2


def test_failed_writes_return_false_and_leave_the_existing_state_loadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    layout_name, _, _ = _entry_names(cache, code_path, state)
    layout_path = cache.cache_dir / layout_name
    before = layout_path.read_bytes()

    with patch.object(fc, "_write_entry", side_effect=OSError("boom")):
        assert cache.save_state(code_path, "draft", state) is False
    assert layout_path.read_bytes() == before
    loaded = cache.load_state(code_path, "draft")
    assert loaded is not None
    assert loaded.layout == state.layout

    with patch.object(PrivateDirectory, "write_atomic", side_effect=OSError("boom")):
        assert cache.save_state(code_path, "draft", state) is False
    assert layout_path.read_bytes() == before
    loaded = cache.load_state(code_path, "draft")
    assert loaded is not None
    assert not list(cache.cache_dir.glob("*.tmp"))


def test_fragment_and_file_ast_caches_do_not_cross_read(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    shared = tmp_path / "cache"
    fragment_cache = FragmentASTCache(shared)
    assert fragment_cache.save_state(code_path, "draft", state) is True
    ast_cache = FileASTCache(shared)
    assert ast_cache.enabled
    assert ast_cache.load(code_path, "draft") is None

    picture = parse_source_file(code_path)
    ast_cache.save(code_path, "draft", picture, snapshot=source_snapshot(code_path))
    ast_entry = ast_cache._path(code_path, "draft").read_bytes()
    layout_name = fragment_cache._layout_entry_name(code_path, "draft")
    layout_path = fragment_cache.cache_dir / layout_name
    layout_path.write_bytes(ast_entry)
    assert fragment_cache.load_state(code_path, "draft") is None

    second = FragmentASTCache(tmp_path / "second")
    assert second.save_state(code_path, "draft", state) is True
    fragment_entry = (second.cache_dir / second._layout_entry_name(code_path, "draft")).read_bytes()
    ast_cache._path(code_path, "draft").write_bytes(fragment_entry)
    assert ast_cache.load(code_path, "draft") is None


def test_fragment_state_with_wrong_section_alignment_is_not_saved(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    bad_sections = dataclasses.replace(state, sections=state.sections[:-1])
    bad_root = dataclasses.replace(
        state, root_shell=BasePicture(header=state.root_shell.header, sections=[state.sections[0]])
    )

    assert cache.save_state(code_path, "draft", bad_sections) is False
    assert cache.save_state(code_path, "draft", bad_root) is False
    assert cache.load_state(code_path, "draft") is None
    assert cache.hits == 0
    assert cache.misses == 1


def _direct_envelope(header: bytes, key: bytes, *, payload: bytes = b"") -> bytes:
    header_signature = hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
    payload_signature = hmac.new(key, header + b"\n" + payload, hashlib.sha256).hexdigest().encode("ascii")
    return (
        fc._CACHE_MAGIC
        + header_signature
        + b"\n"
        + payload_signature
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + payload
    )


def _accept_meta(_meta: dict[str, object]) -> bool:
    return True


def _raise_meta(_meta: dict[str, object]) -> bool:
    raise RuntimeError("bad cache metadata")


def _no_key(_directory: PrivateDirectory) -> bytes | None:
    return None


def _some_key(_directory: PrivateDirectory) -> bytes | None:
    return b"k" * fc._HMAC_KEY_SIZE


def _create_raises_exists(self: PrivateDirectory, name: str, data: bytes) -> bool:
    del self, data
    raise FileExistsError(name)


def _create_returns_false(self: PrivateDirectory, name: str, data: bytes) -> bool:
    del self, name, data
    return False


def _create_only_auxiliary(self: PrivateDirectory, name: str, data: bytes) -> bool:
    del self, data
    return name != fc._HMAC_KEY_NAME


def _link_raises_exists(self: PrivateDirectory, source: str, target: str) -> None:
    del self, source
    raise FileExistsError(target)


def _link_unsupported(self: PrivateDirectory, source: str, target: str) -> None:
    del self, source, target
    raise OSError("links unsupported")


def _unlink_fails(self: PrivateDirectory, name: str) -> bool:
    del self, name
    return False


class _RepeatedDeclarations(Mapping[fc.FragmentIdentity, DeclarationFragment]):
    def __init__(self, identity: fc.FragmentIdentity, node: DeclarationFragment) -> None:
        self._identity = identity
        self._node = node

    def __getitem__(self, key: fc.FragmentIdentity) -> DeclarationFragment:
        del key
        return self._node

    def __iter__(self) -> Iterator[fc.FragmentIdentity]:
        yield self._identity
        yield self._identity

    def __len__(self) -> int:
        return 2


class _FingerprintEntry:
    def __init__(self, name: str, path: str, *, is_dir: bool = False, is_file: bool = False) -> None:
        self.name = name
        self.path = path
        self._is_dir = is_dir
        self._is_file = is_file

    def is_dir(self, *, follow_symlinks: bool = False) -> bool:
        del follow_symlinks
        return self._is_dir

    def is_file(self, *, follow_symlinks: bool = False) -> bool:
        del follow_symlinks
        return self._is_file


def test_fragment_identity_rejects_string_qualified_path_key() -> None:
    with pytest.raises(TypeError):
        fragment_identity(DeclarationKind.RECORD, invalid_value("TYPEDEF:X"))


def test_fragment_cache_state_default_declarations() -> None:
    state = _state()
    empty = FragmentCacheState(layout=state.layout, root_shell=state.root_shell)
    assert empty.sections == ()
    assert empty.declarations == {}


def test_code_fingerprint_handles_scan_open_and_skip_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "good.py").write_text("VALUE = 1\n", encoding="utf-8")
    root = str(package)
    entries = [
        _FingerprintEntry("nested", f"{root}/nested", is_dir=True),
        _FingerprintEntry("good.py", f"{root}/good.py", is_file=True),
        _FingerprintEntry("skip.pyc", f"{root}/skip.pyc", is_file=True),
        _FingerprintEntry("missing.py", f"{root}/missing.py", is_file=True),
        _FingerprintEntry("odd", f"{root}/odd"),
    ]

    def _scandir(path: str) -> list[_FingerprintEntry]:
        if path.endswith("/nested"):
            raise OSError("unreadable")
        return entries

    monkeypatch.setattr(fc, "_PACKAGE_ROOT", package)
    monkeypatch.setattr(fc.os, "scandir", _scandir)
    fc._code_fingerprint.cache_clear()
    try:
        digest = fc._code_fingerprint()
    finally:
        fc._code_fingerprint.cache_clear()
    assert len(digest) == 64


def test_code_path_key_falls_back_when_resolve_fails(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    with patch("sattline_parser.project.fragment_cache.Path.resolve", side_effect=RuntimeError("boom")):
        assert fc._code_path_key(code_path) == str(code_path)


def test_safe_stat_returns_none_for_missing_path(tmp_path: Path) -> None:
    assert fc._safe_stat(tmp_path / "missing") is None


def test_verified_source_snapshot_rejects_bad_metadata_read_and_digest(tmp_path: Path) -> None:
    path = tmp_path / "source.s"
    path.write_bytes(b"abc")
    info = path.stat()
    digest = hashlib.sha256(b"abc").hexdigest()

    assert (
        fc._verified_source_snapshot(
            path,
            mtime_ns="bad",
            size=info.st_size,
            digest=digest,
        )
        is None
    )
    assert (
        fc._verified_source_snapshot(
            path,
            mtime_ns=info.st_mtime_ns,
            size=info.st_size,
            digest=hashlib.sha256(b"abd").hexdigest(),
        )
        is None
    )
    with patch("sattline_parser.project.fragment_cache.Path.read_bytes", side_effect=OSError("boom")):
        assert (
            fc._verified_source_snapshot(
                path,
                mtime_ns=info.st_mtime_ns,
                size=info.st_size,
                digest=digest,
            )
            is None
        )


def test_envelope_and_payload_shape_validation() -> None:
    key = b"k" * fc._HMAC_KEY_SIZE
    magic = fc._CACHE_MAGIC
    assert fc._split_head(magic + b"short") is None
    assert fc._split_head(magic + b"h" * fc._SIGNATURE_SIZE + b"X") is None
    assert fc._split_head(magic + b"h" * fc._SIGNATURE_SIZE + b"\n" + b"short") is None
    assert (
        fc._split_head(magic + b"h" * fc._SIGNATURE_SIZE + b"\n" + b"p" * fc._SIGNATURE_SIZE + b"\n" + b"abcdefgh")
        is None
    )
    assert (
        fc._split_head(
            magic
            + b"h" * fc._SIGNATURE_SIZE
            + b"\n"
            + b"p" * fc._SIGNATURE_SIZE
            + b"\n"
            + f"{fc._MAX_HEADER_BYTES + 1:08d}".encode("ascii")
        )
        is None
    )
    with pytest.raises(TypeError, match="mapping"):
        fc._payload_body([])
    with pytest.raises(TypeError, match="integer"):
        fc._payload_body({"version": True, "record": {}})
    with pytest.raises(TypeError, match="record"):
        fc._payload_body({"version": 1})
    huge = {"version": 1, "meta": {"blob": "a" * (fc._MAX_HEADER_BYTES + 1)}, "record": {}}
    with pytest.raises(fc._FragmentCacheError):
        fc._encode_entry(huge, key)
    assert fc._parse_header_object(b"{not json") is None
    assert fc._parse_header_object(b"[]") is None
    with patch.object(fc.json, "loads", return_value={1: "v"}):
        assert fc._parse_header_object(b"{}") is None
    raw_valid = _direct_envelope(b"{}", key)
    assert fc._decode_header(raw_valid, key) == {}
    assert fc._decode_header(b"garbage", key) is None
    assert fc._decode_header(raw_valid, b"x" * fc._HMAC_KEY_SIZE) is None


def test_header_and_entry_helpers_cover_failure_paths(tmp_path: Path) -> None:
    payload: dict[str, object] = {"version": 1, "record": {}}
    cache = FragmentASTCache(tmp_path / "cache")
    directory = _open_directory(cache)
    try:
        assert fc._read_entry_header(directory, "missing.pickle") is None
        fc._write_entry(directory, "written.pickle", payload)
        assert fc._read_key(directory) is not None
        assert fc._read_entry_header(directory, "missing.pickle") is None
    finally:
        directory.close()
    bad_cache = FragmentASTCache(tmp_path / "bad-cache")
    (bad_cache.cache_dir / fc._HMAC_KEY_NAME).write_bytes(b"short")
    bad_directory = _open_directory(bad_cache)
    try:
        with pytest.raises(OSError):
            fc._write_entry(bad_directory, "written.pickle", payload)
    finally:
        bad_directory.close()


def test_decode_signed_record_failure_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = FragmentASTCache(tmp_path / "cache")
    directory = _open_directory(cache)
    key = b"k" * fc._HMAC_KEY_SIZE
    try:
        directory.write_atomic("badheader.pickle", _direct_envelope(b"{not json", key))
        assert fc._decode_signed_record(directory, "badheader.pickle", key, validate_meta=_accept_meta) is None
        directory.write_atomic("validheader.pickle", _direct_envelope(b"{}", key))
        assert fc._decode_signed_record(directory, "validheader.pickle", key, validate_meta=_raise_meta) is None
        real_read_from = PrivateDirectory.read_from

        def _none_body(self: PrivateDirectory, name: str, offset: int) -> bytes | None:
            if name == "validheader.pickle":
                return None
            return real_read_from(self, name, offset)

        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "read_from", _none_body)
            assert fc._decode_signed_record(directory, "validheader.pickle", key, validate_meta=_accept_meta) is None
        directory.write_atomic("badpayload.pickle", _direct_envelope(b"{}", key, payload=b"garbage"))
        assert fc._decode_signed_record(directory, "badpayload.pickle", key, validate_meta=_accept_meta) is None
    finally:
        directory.close()


def test_plain_shape_validation_rejects_malformed_values() -> None:
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_mapping([], ("a",), "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_mapping({1: 1}, ("a",), "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_mapping({"b": 1}, ("a",), "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_mapping({}, ("a",), "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_str(1, "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_int(True, "x")
    with pytest.raises(fc._FragmentCacheError):
        fc._expect_sequence("x", "x")

    state = _state()
    declaration = state.layout.sections[0].declarations[0]
    declaration_plain = fc._declaration_to_plain(declaration)
    declaration_plain["kind"] = "not-a-kind"
    with pytest.raises(fc._FragmentCacheError):
        fc._declaration_from_plain(declaration_plain)
    section = state.layout.sections[0]
    section_plain = fc._section_to_plain(section)
    section_plain["kind"] = "not-a-section"
    with pytest.raises(fc._FragmentCacheError):
        fc._section_from_plain(section_plain)
    definitions_plain = fc._section_to_plain(section)
    definitions_plain["definitions_kind"] = "not-a-definitions-kind"
    with pytest.raises(fc._FragmentCacheError):
        fc._section_from_plain(definitions_plain)
    with pytest.raises(fc._FragmentCacheError):
        fc._identity_from_plain("not-a-kind", [], None)


def test_state_layout_and_section_validation_errors() -> None:
    state = _state()
    section = state.layout.sections[0]
    duplicate = dataclasses.replace(section, declarations=(*section.declarations, section.declarations[0]))
    bad_layout = dataclasses.replace(state.layout, sections=(duplicate, *state.layout.sections[1:]))
    with pytest.raises(fc._FragmentCacheError, match="duplicate top-level"):
        fc._top_level_declarations(bad_layout)
    bad_section = dataclasses.replace(state.sections[0], kind="modulecode")
    bad_state = dataclasses.replace(state, sections=(bad_section, *state.sections[1:]))
    with pytest.raises(fc._FragmentCacheError, match="section kind"):
        fc._validate_state_input(bad_state)


def test_declaration_node_validation_errors() -> None:
    state = _state()
    record_identity = next(key for key in state.declarations if key[0] is DeclarationKind.RECORD)
    record_declaration = next(
        declaration
        for section in state.layout.sections
        for declaration in section.declarations
        if declaration_identity(declaration) == record_identity
    )
    record_node = state.declarations[record_identity]
    with pytest.raises(fc._FragmentCacheError):
        fc._validate_declaration_node(record_identity, object(), record_declaration)
    base_identity: fc.FragmentIdentity = (DeclarationKind.BASE_PICTURE, (("ROOT", 0),), None)
    with pytest.raises(fc._FragmentCacheError):
        fc._validate_declaration_node(base_identity, record_node, record_declaration)
    wrong_date = dataclasses.replace(record_declaration, datecode=(record_declaration.datecode or 0) + 1)
    with pytest.raises(fc._FragmentCacheError, match="datecode does not match"):
        fc._validate_declaration_node(record_identity, record_node, wrong_date)
    with (
        patch.object(fc, "effective_datecode", return_value=999),
        pytest.raises(fc._FragmentCacheError, match="effective datecode"),
    ):
        fc._validate_declaration_node(record_identity, record_node, record_declaration)
    instance_identity = next(key for key in state.declarations if key[0] is DeclarationKind.MODULE_INSTANCE)
    instance_declaration = next(
        declaration
        for section in state.layout.sections
        for declaration in section.declarations
        if declaration_identity(declaration) == instance_identity
    )
    instance_node = state.declarations[instance_identity]
    bad_instance = dataclasses.replace(instance_declaration, datecode=1)
    with pytest.raises(fc._FragmentCacheError, match="unexpected datecode"):
        fc._validate_declaration_node(instance_identity, instance_node, bad_instance)


def test_coerce_identity_and_build_refs_rejections(tmp_path: Path) -> None:
    bad_values: tuple[object, ...] = (
        object(),
        (DeclarationKind.RECORD,),
        ("record", (), None),
        (DeclarationKind.RECORD, "PATH", None),
        (DeclarationKind.RECORD, (1,), None),
        (DeclarationKind.RECORD, (("ONLY_NAME",),), None),
        (DeclarationKind.RECORD, (("NAME", -1),), None),
        (DeclarationKind.RECORD, (), 1),
    )
    for bad in bad_values:
        with pytest.raises(fc._FragmentCacheError):
            fc._coerce_identity(bad)

    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    identity = next(iter(state.declarations))
    node = state.declarations[identity]
    duplicate_state = dataclasses.replace(
        state,
        declarations=_RepeatedDeclarations(identity, node),
    )
    with pytest.raises(fc._FragmentCacheError, match="duplicate declaration"):
        fc._build_refs(cache, code_path, "draft", duplicate_state)
    extra_identity: fc.FragmentIdentity = (
        DeclarationKind.RECORD,
        (("TYPEDEF:NOTINLAYOUT", 0),),
        None,
    )
    missing_declarations: dict[fc.FragmentIdentity, DeclarationFragment] = dict(state.declarations)
    missing_declarations[extra_identity] = node
    missing_state = dataclasses.replace(state, declarations=missing_declarations)
    with pytest.raises(fc._FragmentCacheError, match="not in the scanned layout"):
        fc._build_refs(cache, code_path, "draft", missing_state)


def test_constructor_failure_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with patch("sattline_parser.project.fragment_cache.Path.resolve", side_effect=RuntimeError("no resolve")):
        resolve_cache = FragmentASTCache(tmp_path / "resolve-cache")
    assert not resolve_cache.enabled
    assert resolve_cache.cache_dir == (tmp_path / "resolve-cache") / "fragments"

    def _raise_open(
        cls: type[PrivateDirectory],
        path: Path,
        *,
        create: bool,
    ) -> PrivateDirectory | None:
        del cls, path, create
        raise OSError("boom")

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "open", classmethod(_raise_open))
        open_cache = FragmentASTCache(tmp_path / "open-cache")
    assert not open_cache.enabled

    root = tmp_path / "child-cache"
    root.mkdir()
    root.chmod(0o700)
    (root / "fragments").write_text("x", encoding="utf-8")
    child_cache = FragmentASTCache(root)
    assert not child_cache.enabled

    def _raise_fingerprint() -> str:
        raise OSError("boom")

    with monkeypatch.context() as context:
        context.setattr(fc, "_code_fingerprint", _raise_fingerprint)
        fingerprint_cache = FragmentASTCache(tmp_path / "fingerprint-cache")
    assert not fingerprint_cache.enabled

    def _raise_prune(self: FragmentASTCache, directory: PrivateDirectory) -> int:
        del self, directory
        raise OSError("boom")

    with monkeypatch.context() as context:
        context.setattr(FragmentASTCache, "_initial_prune", _raise_prune)
        prune_cache = FragmentASTCache(tmp_path / "prune-cache")
    assert not prune_cache.enabled


def test_load_or_create_key_branches(tmp_path: Path) -> None:
    key = b"k" * fc._HMAC_KEY_SIZE
    cache1 = FragmentASTCache(tmp_path / "c1")
    directory1 = _open_directory(cache1)
    directory1.close()
    assert fc._load_or_create_key(directory1) is None

    cache2 = FragmentASTCache(tmp_path / "c2")
    directory2 = _open_directory(cache2)
    try:
        directory2.write_atomic(fc._HMAC_KEY_NAME, key)
        assert fc._load_or_create_key(directory2) == key
    finally:
        directory2.close()

    cache3 = FragmentASTCache(tmp_path / "c3")
    directory3 = _open_directory(cache3)
    try:
        directory3.write_atomic(fc._HMAC_KEY_NAME, b"short")
        assert fc._load_or_create_key(directory3) is None
    finally:
        directory3.close()


def test_install_key_creation_failure_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = b"k" * fc._HMAC_KEY_SIZE

    cache1 = FragmentASTCache(tmp_path / "c1")
    directory1 = _open_directory(cache1)
    try:
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "create_exclusive", _create_raises_exists)
            assert fc._install_key(directory1, key) is None
    finally:
        directory1.close()

    cache2 = FragmentASTCache(tmp_path / "c2")
    directory2 = _open_directory(cache2)
    try:
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "create_exclusive", _create_returns_false)
            assert fc._install_key(directory2, key) is None
    finally:
        directory2.close()


def test_install_key_link_fallback_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = b"k" * fc._HMAC_KEY_SIZE

    cache3 = FragmentASTCache(tmp_path / "c3")
    directory3 = _open_directory(cache3)
    try:
        directory3.write_atomic(fc._HMAC_KEY_NAME, key)
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "link", _link_raises_exists)
            assert fc._install_key(directory3, key) == key
    finally:
        directory3.close()

    cache4 = FragmentASTCache(tmp_path / "c4")
    directory4 = _open_directory(cache4)
    try:
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "link", _link_unsupported)
            assert fc._install_key(directory4, key) == key
        assert fc._read_key(directory4) == key
    finally:
        directory4.close()

    cache5 = FragmentASTCache(tmp_path / "c5")
    directory5 = _open_directory(cache5)
    try:
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "link", _link_unsupported)
            context.setattr(PrivateDirectory, "create_exclusive", _create_only_auxiliary)
            assert fc._install_key(directory5, key) is None
    finally:
        directory5.close()

    cache6 = FragmentASTCache(tmp_path / "c6")
    directory6 = _open_directory(cache6)
    try:
        directory6.write_atomic(fc._HMAC_KEY_NAME, key)
        with monkeypatch.context() as context:
            context.setattr(PrivateDirectory, "link", _link_unsupported)
            assert fc._install_key(directory6, key) == key
    finally:
        directory6.close()


def test_directory_key_branches_and_save_with_invalid_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    key = b"k" * fc._HMAC_KEY_SIZE

    cache1 = FragmentASTCache(tmp_path / "c1")
    (cache1.cache_dir / fc._HMAC_KEY_NAME).write_bytes(b"short")
    directory1 = cache1._directory
    assert directory1 is not None
    assert cache1._directory_key(directory1) is None
    assert cache1.save_state(code_path, "draft", state) is False
    cache1.close()

    cache2 = FragmentASTCache(tmp_path / "c2")
    (cache2.cache_dir / fc._HMAC_KEY_NAME).mkdir(mode=0o700)
    directory2 = cache2._directory
    assert directory2 is not None
    assert cache2._directory_key(directory2) is None
    cache2.close()

    cache3 = FragmentASTCache(tmp_path / "c3")
    directory3 = cache3._directory
    assert directory3 is not None
    with monkeypatch.context() as context:
        context.setattr(fc._ENVELOPE, "load_or_create_key", _no_key)
        assert cache3._directory_key(directory3, create=True) is None
    cache3.close()

    cache4 = FragmentASTCache(tmp_path / "c4")
    directory4 = cache4._directory
    assert directory4 is not None
    with monkeypatch.context() as context:
        context.setattr(fc._ENVELOPE, "load_or_create_key", _some_key)
        assert cache4._directory_key(directory4, create=True) == key
    cache4.close()


def test_ready_directory_closed_and_disabled_paths(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    directory = cache._directory
    assert directory is not None
    directory.close()
    assert cache._load_state_validated(code_path, "draft") is None
    assert not cache.enabled
    assert cache._ready_directory() is None
    assert cache._save_state_validated(code_path, "draft", state, None) is False
    assert cache.prune_stale_entries() == 0
    assert cache._prune_vanished_sources() == 0


def test_layout_and_fragment_meta_matching(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache._layout_meta_matches({}, code_path, "draft") is False
    with pytest.raises(fc._FragmentCacheError):
        fc._layout_meta(code_path, "draft", cache._fingerprint, None)
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    full_meta = fc._layout_meta(code_path, "draft", cache._fingerprint, snapshot)
    assert cache._layout_meta_matches(full_meta, code_path, "draft") is True
    assert cache._layout_meta_matches(full_meta, code_path, "draft", verify_source_snapshot=False) is True
    for key in ("mtime_ns", "size", "sha256"):
        missing = dict(full_meta)
        del missing[key]
        assert cache._layout_meta_matches(missing, code_path, "draft") is False
        assert cache._layout_meta_matches(missing, code_path, "draft", verify_source_snapshot=False) is False
    bad_mtime = dict(full_meta)
    bad_mtime["mtime_ns"] = "bad"
    assert cache._layout_meta_matches(bad_mtime, code_path, "draft") is False
    bad_size = dict(full_meta)
    bad_size["size"] = "bad"
    assert cache._layout_meta_matches(bad_size, code_path, "draft") is False
    bad_digest = dict(full_meta)
    bad_digest["sha256"] = 1
    assert cache._layout_meta_matches(bad_digest, code_path, "draft") is False
    code_path.write_bytes((_SOURCE + "\n").encode("utf-8"))
    assert cache._layout_meta_matches(full_meta, code_path, "draft") is False
    assert cache._layout_meta_matches(full_meta, code_path, "draft", verify_source_snapshot=False) is True
    ref = fc._build_refs(cache, code_path, "draft", state)[0]
    assert cache._fragment_meta_matches({}, code_path, "draft", ref) is False


def test_save_state_rejects_snapshotless_source(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    code_path.unlink()
    assert cache.save_state(code_path, "draft", state) is False
    assert list(cache.cache_dir.glob("*.pickle")) == []


def test_load_state_for_reparse_requires_snapshot_metadata_shape(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True

    def _keep(record: dict[str, object]) -> None:
        del record

    snapshotless = fc._base_meta("layout", code_path, "draft", cache._fingerprint)
    _rewrite_layout(cache, code_path, state, _keep, meta=snapshotless)
    assert cache.load_state(code_path, "draft") is None
    assert cache.load_state_for_reparse(code_path, "draft") is None

    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    malformed = fc._layout_meta(code_path, "draft", cache._fingerprint, snapshot)
    malformed["mtime_ns"] = "bad"
    _rewrite_layout(cache, code_path, state, _keep, meta=malformed)
    assert cache.load_state(code_path, "draft") is None
    assert cache.load_state_for_reparse(code_path, "draft") is None

    valid_meta = fc._layout_meta(code_path, "draft", cache._fingerprint, snapshot)
    _rewrite_layout(cache, code_path, state, _keep, meta=valid_meta)
    assert cache.load_state_for_reparse(code_path, "draft") is not None
    code_path.write_bytes((_SOURCE + "\n").encode("utf-8"))
    assert cache.load_state(code_path, "draft") is None
    assert cache.load_state_for_reparse(code_path, "draft") is not None


def test_verify_ref_against_layout_mismatches(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    ref = fc._build_refs(cache, code_path, "draft", state)[0]
    layout = state.layout
    top_level = fc._top_level_declarations(layout)
    bad_section = dataclasses.replace(ref, section_index=ref.section_index + 1)
    with pytest.raises(fc._FragmentCacheError, match="section index"):
        cache._verify_ref_against_layout(bad_section, layout, top_level, code_path, "draft")
    bad_date = dataclasses.replace(ref, datecode=999 if ref.datecode != 999 else 1000)
    with pytest.raises(fc._FragmentCacheError, match="datecode does not match"):
        cache._verify_ref_against_layout(bad_date, layout, top_level, code_path, "draft")
    bad_effective = dataclasses.replace(
        ref,
        effective_datecode=999 if ref.effective_datecode != 999 else 1000,
    )
    with pytest.raises(fc._FragmentCacheError, match="effective datecode"):
        cache._verify_ref_against_layout(bad_effective, layout, top_level, code_path, "draft")


def test_load_refs_duplicate_and_load_sections_and_root_ref_mismatches(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    refs = fc._build_refs(cache, code_path, "draft", state)
    plain_ref = fc._ref_to_plain(refs[0])
    directory = _open_directory(cache)
    try:
        key = fc._read_key(directory)
        assert key is not None
        with pytest.raises(fc._FragmentCacheError, match="duplicate fragment reference"):
            cache._load_refs(directory, key, code_path, "draft", state.layout, [plain_ref, plain_ref])
        bad_root_ref: dict[str, object] = {
            "role": "wrong",
            "path": fc._code_path_key(code_path),
            "mode": "draft",
            "shell_check": "x",
            "entry": "y",
        }
        with pytest.raises(fc._FragmentCacheError, match="root shell reference metadata"):
            cache._load_root_shell(directory, key, code_path, "draft", bad_root_ref)
    finally:
        directory.close()
    with pytest.raises(fc._FragmentCacheError, match="not aligned"):
        cache._load_sections([], state.layout)
    not_section_items: list[object] = [object() for _ in state.layout.sections]
    with pytest.raises(fc._FragmentCacheError, match="must be a ModuleSection"):
        cache._load_sections(not_section_items, state.layout)
    bad_kind_section = dataclasses.replace(state.sections[0], kind="modulecode")
    bad_kind_items: list[object] = [bad_kind_section, *state.sections[1:]]
    with pytest.raises(fc._FragmentCacheError, match="kind does not match"):
        cache._load_sections(bad_kind_items, state.layout)


def test_initial_prune_handles_non_ascii_marker(tmp_path: Path) -> None:
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.enabled
    (cache.cache_dir / fc._IDENTITY_MARKER_NAME).write_bytes(b"\xff")
    restarted = FragmentASTCache(tmp_path / "cache")
    assert restarted.enabled


def test_prune_helpers_skip_non_regular_entries(tmp_path: Path) -> None:
    cache1 = FragmentASTCache(tmp_path / "c1")
    odd_temp = cache1.cache_dir / "odd.tmp"
    odd_temp.mkdir(mode=0o700)
    assert cache1._prune_temporary_files() == 0
    assert odd_temp.is_dir()

    cache2 = FragmentASTCache(tmp_path / "c2", max_entries=0)
    fake_entry = cache2.cache_dir / "fake.pickle"
    fake_entry.mkdir(mode=0o700)
    assert cache2._enforce_entry_cap() == 0
    assert fake_entry.is_dir()


def test_prune_vanished_sources_invalid_header_and_failed_unlink(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path, "B.s")
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    code_path.unlink()
    corrupt = cache.cache_dir / f"{cache._identity}-garbage.pickle"
    corrupt.write_bytes(b"garbage")
    with patch.object(PrivateDirectory, "unlink", _unlink_fails):
        assert cache._prune_vanished_sources() == 0
    assert corrupt.exists()


def test_prune_stale_entries_keeps_foreign_entry_when_unlink_fails(tmp_path: Path) -> None:
    code_path = _write_code(tmp_path)
    state = _state()
    cache = FragmentASTCache(tmp_path / "cache")
    assert cache.save_state(code_path, "draft", state) is True
    foreign = cache.cache_dir / f"{'1' * 64}-foreign.pickle"
    foreign.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(foreign, (old, old))
    with patch.object(PrivateDirectory, "unlink", _unlink_fails):
        assert cache.prune_stale_entries() == 0
    assert foreign.exists()
