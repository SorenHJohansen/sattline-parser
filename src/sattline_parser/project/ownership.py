"""One source-ownership convention for project rows and facts.

Validation rows, inspection rows, graphics facts, and instance-aware calls all
name the loaded unit's file, library, and source key the same way. Keeping the
derivation here prevents those projections from drifting apart. The revision
unit context lives here too, so the loader-side revision reuse consumer and
the project-level revision facts share one implementation without a circular
import through the project session. The graphics companion path and origin
triple derivation lives here as well, so the project index and the access
gate listing project the same graphics origin from one implementation.
"""

from __future__ import annotations

from pathlib import Path

from sattline_parser.names import fold_identifier
from sattline_parser.revisions import RevisionUnitContext, UnitKind

from .models import SattLineProgram

__all__ = [
    "graphics_companion_path",
    "graphics_origin",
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


def graphics_companion_path(program: SattLineProgram) -> Path | None:
    """The derived graphics companion path of *program*, or ``None``.

    The derivation mirrors the one the project index uses for the graphics
    origin triple: the recorded graphics extension of the program format when
    present, otherwise the family extension of the body suffix (``.s`` to
    ``.g``, ``.x`` to ``.y``). A missing source path or any other body suffix
    is underivable and returns ``None``. Like the index derivation, an
    invalid recorded extension raises ``ValueError`` from ``with_suffix``;
    callers that must fail closed catch it.
    """
    source_path = program.source_path
    if source_path is None:
        return None
    extension = program.format.graphics_ext
    if extension is None:
        suffix = source_path.suffix.lower()
        if suffix == ".s":
            extension = ".g"
        elif suffix == ".x":
            extension = ".y"
        else:
            return None
    return source_path.with_suffix(extension)


def graphics_origin(program: SattLineProgram) -> tuple[str, str, str | None] | None:
    """The derived ``(source, file, library)`` graphics origin triple of *program*.

    This is the shared pure derivation behind the project index graphics
    origin and the access gate listing, so both project the same triple from
    one implementation. It returns ``None`` when the companion path is
    underivable. The library component is ``None`` when the program has no
    library, matching the index derivation exactly.
    """
    graphics_path = graphics_companion_path(program)
    if graphics_path is None:
        return None
    file = graphics_path.name
    library = program_library_name(program)
    return program_source_key(file, library), file, library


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
