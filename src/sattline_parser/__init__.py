"""Reusable SattLine parser-core package."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from .__version__ import __version__

if TYPE_CHECKING:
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
    from sattline_parser.names import fold_identifier
    from sattline_parser.preprocessing import (
        is_compressed,
        preprocess_sl_text,
        preprocess_source,
        render_ide_text,
    )
    from sattline_parser.revisions import (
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
    from sattline_parser.transformer.sl_transformer import SLTransformer
    from sattline_parser.validation import Diagnostic, DiagnosticCode, validate_basepicture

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
        parse_and_validate_file,
        parse_source_bytes,
        parse_source_file,
        parse_source_text,
        semantic_diff,
        split_source_lines,
    )
    from .grammar import constants
    from .project import (
        SourceSnapshot,
        parse_distribution_file,
        parse_distribution_syntax,
        parse_distribution_text,
        parse_graphics_file,
        parse_graphics_text,
        resolve_distribution_companion_path,
        resolve_graphics_companion_path,
        source_snapshot,
    )
    from .schemas import SCHEMA_IDS, SCHEMA_REGISTRY, SCHEMAS, schema_document, schema_ids
    from .serialization import to_json, to_jsonable

#: Lazy public exports: name -> defining module imported on first attribute access.
_EXPORT_MODULES: dict[str, str] = {
    "Assignment": "sattline_parser.models.expressions",
    "BasePicture": "sattline_parser.models.ast_model",
    "BinOp": "sattline_parser.models.expressions",
    "BoolOp": "sattline_parser.models.expressions",
    "Compare": "sattline_parser.models.expressions",
    "DatecodeConflictState": "sattline_parser.revisions",
    "DatecodePresence": "sattline_parser.revisions",
    "DeclarationKind": "sattline_parser.revisions",
    "DeclarationRevision": "sattline_parser.revisions",
    "DeclarationRevisionIdentity": "sattline_parser.revisions",
    "DeclarationRevisionInventory": "sattline_parser.revisions",
    "Diagnostic": "sattline_parser.validation",
    "DiagnosticCode": "sattline_parser.validation",
    "DiffChange": "sattline_parser.api",
    "ExpressionKind": "sattline_parser.models.semantics",
    "FieldRole": "sattline_parser.models.semantics",
    "FuncCall": "sattline_parser.models.expressions",
    "FuncCallStmt": "sattline_parser.models.expressions",
    "IfStmt": "sattline_parser.models.expressions",
    "MAX_SOURCE_DEPTH": "sattline_parser.api",
    "ModuleSemanticChange": "sattline_parser.api",
    "ModuleSemanticDiff": "sattline_parser.api",
    "ModuleSnapshot": "sattline_parser.api",
    "NodeVisitor": "sattline_parser.models",
    "NotOp": "sattline_parser.models.expressions",
    "RevisionComparison": "sattline_parser.revisions",
    "RevisionComparisonStatus": "sattline_parser.revisions",
    "RevisionFallbackReason": "sattline_parser.revisions",
    "RevisionUnitContext": "sattline_parser.revisions",
    "SCHEMA_IDS": "sattline_parser.schemas",
    "SCHEMA_REGISTRY": "sattline_parser.schemas",
    "SCHEMAS": "sattline_parser.schemas",
    "SEMANTIC_FINGERPRINT_VERSION": "sattline_parser.models.semantics",
    "SLExpression": "sattline_parser.models.expressions",
    "SLStmt": "sattline_parser.models.expressions",
    "SLTransformer": "sattline_parser.transformer.sl_transformer",
    "SourceSpan": "sattline_parser.models.ast_model",
    "SourceTooDeepError": "sattline_parser.api",
    "StatementKind": "sattline_parser.models.semantics",
    "TernaryOp": "sattline_parser.models.expressions",
    "UnaryOp": "sattline_parser.models.expressions",
    "UnitKind": "sattline_parser.revisions",
    "VarRef": "sattline_parser.models.expressions",
    "WalkEvent": "sattline_parser.models",
    "compare_declaration_revisions": "sattline_parser.revisions",
    "constants": "sattline_parser.grammar",
    "create_parser": "sattline_parser.api",
    "declaration_revisions": "sattline_parser.revisions",
    "describe_parse_error": "sattline_parser.api",
    "expression_kind": "sattline_parser.models.semantics",
    "field_role": "sattline_parser.models.semantics",
    "fold_identifier": "sattline_parser.names",
    "is_compressed": "sattline_parser.preprocessing",
    "iter_child_nodes": "sattline_parser.models",
    "module_fingerprints": "sattline_parser.api",
    "module_snapshots": "sattline_parser.api",
    "parse_and_validate": "sattline_parser.api",
    "parse_and_validate_file": "sattline_parser.api",
    "parse_source_bytes": "sattline_parser.api",
    "parse_source_file": "sattline_parser.api",
    "parse_source_text": "sattline_parser.api",
    "preprocess_sl_text": "sattline_parser.preprocessing",
    "preprocess_source": "sattline_parser.preprocessing",
    "render_ide_text": "sattline_parser.preprocessing",
    "semantic_diff": "sattline_parser.api",
    "schema_document": "sattline_parser.schemas",
    "schema_ids": "sattline_parser.schemas",
    "semantic_fingerprint": "sattline_parser.models.semantics",
    "split_source_lines": "sattline_parser.api",
    "statement_kind": "sattline_parser.models.semantics",
    "to_json": "sattline_parser.serialization",
    "to_jsonable": "sattline_parser.serialization",
    "validate_basepicture": "sattline_parser.validation",
    "walk": "sattline_parser.models",
}

#: Project-owned names resolved on first access. Importing this package, or
#: ``sattline_parser.api``, must not load the project layer.
_PROJECT_EXPORTS = frozenset(
    {
        "parse_distribution_file",
        "parse_distribution_syntax",
        "parse_distribution_text",
        "parse_graphics_file",
        "SourceSnapshot",
        "parse_graphics_text",
        "resolve_distribution_companion_path",
        "resolve_graphics_companion_path",
        "source_snapshot",
    }
)


def __getattr__(name: str) -> object:
    if name in _PROJECT_EXPORTS:
        from . import project  # noqa: PLC0415 - the import is the lazy boundary

        value = vars(project)[name]
    else:
        module_name = _EXPORT_MODULES.get(name)
        if module_name is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        module = import_module(module_name)
        value = vars(module)[name]
    globals()[name] = value
    return value


__all__ = [
    "MAX_SOURCE_DEPTH",
    "SCHEMAS",
    "SCHEMA_IDS",
    "SCHEMA_REGISTRY",
    "SEMANTIC_FINGERPRINT_VERSION",
    "Assignment",
    "BasePicture",
    "BinOp",
    "BoolOp",
    "Compare",
    "DatecodeConflictState",
    "DatecodePresence",
    "DeclarationKind",
    "DeclarationRevision",
    "DeclarationRevisionIdentity",
    "DeclarationRevisionInventory",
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
    "RevisionComparison",
    "RevisionComparisonStatus",
    "RevisionFallbackReason",
    "RevisionUnitContext",
    "SLExpression",
    "SLStmt",
    "SLTransformer",
    "SourceSnapshot",
    "SourceSpan",
    "SourceTooDeepError",
    "StatementKind",
    "TernaryOp",
    "UnaryOp",
    "UnitKind",
    "VarRef",
    "WalkEvent",
    "__version__",
    "compare_declaration_revisions",
    "constants",
    "create_parser",
    "declaration_revisions",
    "describe_parse_error",
    "expression_kind",
    "field_role",
    "fold_identifier",
    "is_compressed",
    "iter_child_nodes",
    "module_fingerprints",
    "module_snapshots",
    "parse_and_validate",
    "parse_and_validate_file",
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
    "schema_document",
    "schema_ids",
    "semantic_diff",
    "semantic_fingerprint",
    "source_snapshot",
    "split_source_lines",
    "statement_kind",
    "to_json",
    "to_jsonable",
    "validate_basepicture",
    "walk",
]
