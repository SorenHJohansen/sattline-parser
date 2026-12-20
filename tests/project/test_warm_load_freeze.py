from __future__ import annotations

from pathlib import Path

from sattline_parser.api import parse_source_file
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.project import FileASTCache
from sattline_parser.project.ast_cache import source_snapshot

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
    cached = cache.load_frozen(source, "draft")
    assert cached is not None
    assert freeze_ast(cached) is cached
