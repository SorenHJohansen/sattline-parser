"""Reusable SattLine parser-core package."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sattline_parser.models import NodeVisitor, WalkEvent, iter_child_nodes, walk
from sattline_parser.models.ast_model import BasePicture, SourceSpan
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    SLExpression,
    SLStmt,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.semantics import (
    SEMANTIC_FINGERPRINT_VERSION,
    ExpressionKind,
    FieldRole,
    StatementKind,
    expression_kind,
    field_role,
    semantic_fingerprint,
    statement_kind,
)
from sattline_parser.preprocessing import (
    is_compressed,
    preprocess_sl_text,
    preprocess_source,
    render_ide_text,
)
from sattline_parser.transformer.sl_transformer import SLTransformer
from sattline_parser.validation import Diagnostic, DiagnosticCode, validate_basepicture

from .__version__ import __version__
from .api import (
    MAX_SOURCE_DEPTH,
    DiffChange,
    ModuleSemanticChange,
    ModuleSemanticDiff,
    ModuleSnapshot,
    SourceTooDeepError,
    create_parser,
    describe_parse_error,
    module_fingerprints,
    module_snapshots,
    parse_and_validate,
    parse_source_bytes,
    parse_source_file,
    parse_source_text,
    semantic_diff,
    split_source_lines,
)
from .grammar import constants
from .serialization import to_json, to_jsonable

if TYPE_CHECKING:
    from .project import (
        parse_distribution_file,
        parse_distribution_syntax,
        parse_distribution_text,
        parse_graphics_file,
        parse_graphics_text,
        resolve_distribution_companion_path,
        resolve_graphics_companion_path,
    )

#: Project-owned names resolved on first access. Importing this package, or
#: ``sattline_parser.api``, must not load the project layer.
_PROJECT_EXPORTS = frozenset(
    {
        "parse_distribution_file",
        "parse_distribution_syntax",
        "parse_distribution_text",
        "parse_graphics_file",
        "parse_graphics_text",
        "resolve_distribution_companion_path",
        "resolve_graphics_companion_path",
    }
)


def __getattr__(name: str) -> object:
    if name not in _PROJECT_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from . import project  # noqa: PLC0415 - the import is the lazy boundary

    value = vars(project)[name]
    globals()[name] = value
    return value


__all__ = [
    "MAX_SOURCE_DEPTH",
    "SEMANTIC_FINGERPRINT_VERSION",
    "Assignment",
    "BasePicture",
    "BinOp",
    "BoolOp",
    "Compare",
    "Diagnostic",
    "DiagnosticCode",
    "DiffChange",
    "ExpressionKind",
    "FieldRole",
    "FuncCall",
    "FuncCallStmt",
    "IfStmt",
    "ModuleSemanticChange",
    "ModuleSemanticDiff",
    "ModuleSnapshot",
    "NodeVisitor",
    "NotOp",
    "SLExpression",
    "SLStmt",
    "SLTransformer",
    "SourceSpan",
    "SourceTooDeepError",
    "StatementKind",
    "TernaryOp",
    "UnaryOp",
    "VarRef",
    "WalkEvent",
    "__version__",
    "constants",
    "create_parser",
    "describe_parse_error",
    "expression_kind",
    "field_role",
    "is_compressed",
    "iter_child_nodes",
    "module_fingerprints",
    "module_snapshots",
    "parse_and_validate",
    "parse_distribution_file",
    "parse_distribution_syntax",
    "parse_distribution_text",
    "parse_graphics_file",
    "parse_graphics_text",
    "parse_source_bytes",
    "parse_source_file",
    "parse_source_text",
    "preprocess_sl_text",
    "preprocess_source",
    "render_ide_text",
    "resolve_distribution_companion_path",
    "resolve_graphics_companion_path",
    "semantic_diff",
    "semantic_fingerprint",
    "split_source_lines",
    "statement_kind",
    "to_json",
    "to_jsonable",
    "validate_basepicture",
    "walk",
]
