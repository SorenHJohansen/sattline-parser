"""Project-layer declaration revision facts coupled to source proofs.

The core :mod:`sattline_parser.revisions` module derives facts from a parsed
``BasePicture`` and the text supplied by its caller. This module adds the
project ownership context and verifies that the exact bytes and decoded text
belong to the loaded AST before returning trusted facts. A missing or
mismatched source proof raises :class:`StaleProjectError` instead of combining
mismatched data. A load-time recorded inventory is reused only after that
proof succeeds and the resolved context exactly equals the recorded context.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.revisions import (
    DeclarationRevisionInventory,
    RevisionUnitContext,
    UnitKind,
    declaration_revisions,
)
from sattline_parser.source_io import decode_source_bytes

from .models import SattLineProgram
from .ownership import unit_revision_context
from .session import StaleProjectError
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from .project import SattLineProject

__all__ = [
    "project_declaration_revisions",
    "unit_revision_context",
]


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
    before any facts are returned. This proof runs on every call, including
    calls that reuse a recording.

    When the load recorded a declaration revision inventory for the unit (see
    :attr:`~sattline_parser.project.SattLineProject.declaration_revision_inventories`)
    and the resolved context exactly equals the recorded inventory's context,
    the recorded inventory is returned instead of deriving again. Any
    difference in unit kind, owner or context overrides, or display metadata,
    a missing recording, or a project built without semantic reuse follows the
    ordinary derivation path, so a recording never weakens the freshness proof
    or the derive-or-raise behavior.
    """
    program = project.get(unit) if isinstance(unit, str) else unit
    decoded = _verified_source_text(project, program, source_text=source_text)
    resolved_context = context if context is not None else unit_revision_context(program, unit_kind=unit_kind)
    recorded = project.declaration_revision_inventory(program)
    if recorded is not None and recorded.context == resolved_context:
        return recorded
    return declaration_revisions(program.code, decoded, context=resolved_context)
