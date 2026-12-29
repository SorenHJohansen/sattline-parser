"""One source-ownership convention for project rows and facts.

Validation rows, inspection rows, graphics facts, and instance-aware calls all
name the loaded unit's file, library, and source key the same way. Keeping the
derivation here prevents those projections from drifting apart. The revision
unit context lives here too, so the loader-side revision reuse consumer and
the project-level revision facts share one implementation without a circular
import through the project session.
"""

from __future__ import annotations

from sattline_parser.names import fold_identifier
from sattline_parser.revisions import RevisionUnitContext, UnitKind

from .models import SattLineProgram

__all__ = [
    "program_file_name",
    "program_library_name",
    "program_ownership",
    "program_source_key",
    "unit_revision_context",
]


def program_file_name(program: SattLineProgram) -> str:
    """The file name of *program* with the recorded origin and unit fallbacks."""
    if program.source_path is not None:
        return program.source_path.name
    if program.code.origin_file:
        return program.code.origin_file
    return program.name


def program_library_name(program: SattLineProgram) -> str | None:
    """The library name of *program*, including a recorded origin fallback."""
    return program.library if program.library is not None else program.code.origin_lib


def program_source_key(file: str, library: str | None) -> str:
    """The library-qualified source key for *file*."""
    return f"{library}/{file}" if library else file


def program_ownership(program: SattLineProgram) -> tuple[str, str | None, str]:
    """The ``(file, library, source)`` identity of *program*."""
    file = program_file_name(program)
    library = program_library_name(program)
    return file, library, program_source_key(file, library)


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
