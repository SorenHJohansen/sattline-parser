"""Incremental parsing primitives: layout scanning, fragments, and span rebasing."""

from __future__ import annotations

from .fragment import DeclarationFragment, parse_declaration_fragment, parse_fragment_source
from .rebase import map_ast_spans, rebase_ast, rebase_ast_with_map
from .scan import (
    ScannedDeclaration,
    ScannedLayout,
    ScannedSection,
    layout_content_check,
    layout_from_parsed,
    scan_layout,
)

__all__ = [
    "DeclarationFragment",
    "ScannedDeclaration",
    "ScannedLayout",
    "ScannedSection",
    "layout_content_check",
    "layout_from_parsed",
    "map_ast_spans",
    "parse_declaration_fragment",
    "parse_fragment_source",
    "rebase_ast",
    "rebase_ast_with_map",
    "scan_layout",
]
