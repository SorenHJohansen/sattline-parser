from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.api import parse_source_file
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.project import FileASTCache
from sattline_parser.project import ast_cache as ast_cache_module
from sattline_parser.project.source_proof import source_snapshot

from .._typing_support import invalid_value

_SOURCE = """\
"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: WarmFreeze"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*WarmFreeze*);
"""


def test_frozen_cache_entry_decodes_without_a_second_freeze(tmp_path: Path) -> None:
    source = tmp_path / "WarmFreeze.s"
    source.write_text(_SOURCE, encoding="cp1252")
    cache = FileASTCache(tmp_path / "cache")
    snapshot = source_snapshot(source, source.read_bytes())
    assert snapshot is not None
    cache.save_frozen(source, "draft", parse_source_file(source, log_failures=False), snapshot=snapshot)
    cached = cache.load(source, "draft")
    assert cached is not None
    assert freeze_ast(cached) is cached


def test_signed_cache_decode_skips_per_node_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "WarmFreeze.s"
    source.write_text(_SOURCE, encoding="cp1252")
    cache = FileASTCache(tmp_path / "cache")
    snapshot = source_snapshot(source, source.read_bytes())
    assert snapshot is not None
    cache.save_frozen(source, "draft", parse_source_file(source, log_failures=False), snapshot=snapshot)
    seen: list[bool] = []
    original = ast_cache_module.decode_payload

    def recording(data: bytes, *, expected_version: int, validate: bool = True) -> object:
        seen.append(validate)
        return original(data, expected_version=expected_version, validate=validate)

    monkeypatch.setattr(ast_cache_module, "decode_payload", recording)
    assert cache.load(source, "draft") is not None
    assert seen == [False]


def test_save_frozen_rejects_a_root_that_is_not_a_picture(tmp_path: Path) -> None:
    source = tmp_path / "WarmFreeze.s"
    source.write_text(_SOURCE, encoding="cp1252")
    cache = FileASTCache(tmp_path / "cache")
    snapshot = source_snapshot(source, source.read_bytes())
    assert snapshot is not None
    with pytest.raises(TypeError, match="AST cache root must be a BasePicture"):
        cache.save_frozen(source, "draft", invalid_value(object()), snapshot=snapshot)
    assert not list(cache.cache_dir.glob("*.pickle"))
