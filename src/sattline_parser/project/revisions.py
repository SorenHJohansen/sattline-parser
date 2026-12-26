"""Project-layer declaration revision facts coupled to source proofs.

The core :mod:`sattline_parser.revisions` module derives facts from a parsed
``BasePicture`` and the text supplied by its caller. This module adds the
project ownership context and verifies that the exact bytes and decoded text
belong to the loaded AST before returning trusted facts. A missing or
mismatched source proof raises :class:`StaleProjectError` instead of combining
mismatched data.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.names import fold_identifier
from sattline_parser.revisions import (
    DeclarationRevisionInventory,
    RevisionUnitContext,
    UnitKind,
    declaration_revisions,
)
from sattline_parser.source_io import decode_source_bytes

from .models import SattLineProgram
from .ownership import program_ownership
from .session import StaleProjectError
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from .project import SattLineProject

__all__ = [
    "project_declaration_revisions",
    "unit_revision_context",
]


def unit_revision_context(
    program: SattLineProgram,
    *,
    unit_kind: UnitKind = UnitKind.UNKNOWN,
    owner_key: str | None = None,
    owner_spelling: str | None = None,
) -> RevisionUnitContext:
    """Build the owner, library, file, and source context of *program*.

    The owner defaults to ``program.identity`` and the library, file, and
    source label come from the shared project ownership helpers. A caller may
    override the folded owner key and its display spelling explicitly.
    """
    identity = program.identity
    file_name, library, source_key = program_ownership(program)
    resolved_key = identity.key if owner_key is None else fold_identifier(owner_key)
    if owner_spelling is not None:
        resolved_spelling = owner_spelling
    elif owner_key is None:
        resolved_spelling = identity.spelling
    else:
        resolved_spelling = owner_key
    return RevisionUnitContext(
        owner_key=resolved_key,
        owner_spelling=resolved_spelling,
        library_key=None if library is None else fold_identifier(library),
        library_spelling=library,
        file_name=file_name,
        source_key=source_key,
        unit_kind=unit_kind,
    )


def _verified_source_text(
    project: SattLineProject,
    program: SattLineProgram,
    *,
    source_text: str | None = None,
) -> str:
    path = program.source_path
    if path is None:
        raise StaleProjectError(f"unit {program.name!r} has no recorded source path; its AST cannot be proven")
    snapshot: SourceSnapshot | None = project.source_snapshots.get(path)
    if snapshot is None:
        raise StaleProjectError(f"no source snapshot is recorded for {path}; reload the project to prove its AST")
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise StaleProjectError(f"source {path} could not be read to prove the loaded AST") from exc
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if snapshot.path != path or snapshot.size != len(raw_bytes) or snapshot.sha256 != digest:
        raise StaleProjectError(f"source {path} changed after the loaded AST was parsed; reload the project")
    try:
        decoded = decode_source_bytes(raw_bytes, source_path=path, log_failures=False)
    except PARSE_FAILURES as exc:
        raise StaleProjectError(f"source {path} could not be decoded to prove the loaded AST") from exc
    if source_text is not None and source_text != decoded:
        raise StaleProjectError(f"supplied source text for {path} does not match the proven source bytes")
    return decoded


def project_declaration_revisions(
    project: SattLineProject,
    unit: str | SattLineProgram,
    *,
    source_text: str | None = None,
    unit_kind: UnitKind = UnitKind.UNKNOWN,
    context: RevisionUnitContext | None = None,
) -> DeclarationRevisionInventory:
    """Derive source-proven revision facts for one loaded project unit.

    *unit* is a loaded program name or a :class:`SattLineProgram`. The project's
    recorded source snapshot must prove the exact bytes currently on disk, the
    bytes are decoded with the parse pipeline's decoding rules, and a supplied
    *source_text* must equal that decoded text. A missing snapshot, unreadable
    source, changed bytes, or mismatched text raises :class:`StaleProjectError`
    before any facts are returned.
    """
    program = project.get(unit) if isinstance(unit, str) else unit
    decoded = _verified_source_text(project, program, source_text=source_text)
    resolved_context = context if context is not None else unit_revision_context(program, unit_kind=unit_kind)
    return declaration_revisions(program.code, decoded, context=resolved_context)
