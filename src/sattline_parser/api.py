"""Public parser-core entry points.

This façade re-exports the parse pipeline from
:mod:`sattline_parser.source_io` together with error description and
validation, so consumers have one door for parsing.

The dependency direction is downward only: this module builds on ``source_io``,
``errors``, ``preprocessing``, and ``validation``, and knows nothing about
:mod:`sattline_parser.project`. The package root in
:mod:`sattline_parser` composes this façade with the project layer, and the
project layer loads files through ``source_io`` rather than back through here,
so no import cycle exists at any point.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from pathlib import Path

from lark import Lark

from .diff import (
    DiffChange,
    ModuleSemanticChange,
    ModuleSemanticDiff,
    ModuleSnapshot,
    module_fingerprints,
    module_snapshots,
    semantic_diff,
)
from .errors import PARSE_FAILURES, ParseErrorDetails, SourceTooDeepError, describe_parse_error, source_line_at
from .models.ast_model import BasePicture, DataType, ModuleTypeDef
from .models.semantics import SEMANTIC_FINGERPRINT_VERSION, semantic_fingerprint
from .preprocessing import render_ide_text
from .revisions import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionIdentity,
    DeclarationRevisionInventory,
    RevisionComparison,
    RevisionComparisonStatus,
    RevisionFallbackReason,
    RevisionUnitContext,
    UnitKind,
    compare_declaration_revisions,
    declaration_revisions,
)
from .source_document import split_source_lines
from .source_io import (
    MAX_SOURCE_DEPTH,
    build_lark_parser,
    create_parser,
    decode_source_bytes,
    load_source_text,
    parse_source_bytes,
    parse_source_file,
    parse_source_text,
    read_text_cp1252,
    source_text_for_parse,
)
from .transformer.sl_transformer import SLTransformer
from .validation import Diagnostic, validate_basepicture


def parse_and_validate(
    src: str,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
    external_datatypes: Sequence[DataType] = (),
    external_moduletype_defs: Sequence[ModuleTypeDef] = (),
    allow_unresolved_external_datatypes: bool = False,
    rules: Collection[str] | None = None,
) -> tuple[BasePicture, tuple[Diagnostic, ...]]:
    """Parse a SattLine source and run strict single-source validation.

    This is the façade that composes ``source_io`` with the validator, so
    ``source_io`` stays a parse-only floor and the project layer never imports
    the public façade back. ``rules`` optionally narrows the returned
    diagnostics to active rule ids or enum names; ``None`` keeps every rule.
    """
    basepic = parse_source_text(
        src,
        parser=parser,
        transformer=transformer,
        debug=debug,
        source_path=source_path,
        log_failures=log_failures,
    )
    return basepic, validate_basepicture(
        basepic,
        external_datatypes=external_datatypes,
        external_moduletype_defs=external_moduletype_defs,
        allow_unresolved_external_datatypes=allow_unresolved_external_datatypes,
        rules=rules,
    )


def parse_and_validate_file(
    path: Path | str,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    debug: Callable[[str], None] | None = None,
    log_failures: bool = True,
    external_datatypes: Sequence[DataType] = (),
    external_moduletype_defs: Sequence[ModuleTypeDef] = (),
    allow_unresolved_external_datatypes: bool = False,
    rules: Collection[str] | None = None,
) -> tuple[BasePicture, tuple[Diagnostic, ...]]:
    """Parse a SattLine source file and run strict single-source validation.

    Reads and decodes the file through :func:`parse_source_file`, then runs the
    same validation call as :func:`parse_and_validate`.
    """
    basepic = parse_source_file(
        Path(path),
        parser=parser,
        transformer=transformer,
        debug=debug,
        log_failures=log_failures,
    )
    return basepic, validate_basepicture(
        basepic,
        external_datatypes=external_datatypes,
        external_moduletype_defs=external_moduletype_defs,
        allow_unresolved_external_datatypes=allow_unresolved_external_datatypes,
        rules=rules,
    )


__all__ = [
    "MAX_SOURCE_DEPTH",
    "PARSE_FAILURES",
    "SEMANTIC_FINGERPRINT_VERSION",
    "DatecodeConflictState",
    "DatecodePresence",
    "DeclarationKind",
    "DeclarationRevision",
    "DeclarationRevisionIdentity",
    "DeclarationRevisionInventory",
    "DiffChange",
    "ModuleSemanticChange",
    "ModuleSemanticDiff",
    "ModuleSnapshot",
    "ParseErrorDetails",
    "RevisionComparison",
    "RevisionComparisonStatus",
    "RevisionFallbackReason",
    "RevisionUnitContext",
    "SourceTooDeepError",
    "UnitKind",
    "build_lark_parser",
    "compare_declaration_revisions",
    "create_parser",
    "declaration_revisions",
    "decode_source_bytes",
    "describe_parse_error",
    "load_source_text",
    "module_fingerprints",
    "module_snapshots",
    "parse_and_validate",
    "parse_and_validate_file",
    "parse_source_bytes",
    "parse_source_file",
    "parse_source_text",
    "read_text_cp1252",
    "render_ide_text",
    "semantic_diff",
    "semantic_fingerprint",
    "source_line_at",
    "source_text_for_parse",
    "split_source_lines",
    "validate_basepicture",
]
