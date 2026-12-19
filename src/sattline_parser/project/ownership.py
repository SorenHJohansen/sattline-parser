"""One source-ownership convention for project rows and facts.

Validation rows, inspection rows, graphics facts, and instance-aware calls all
name the loaded unit's file, library, and source key the same way. Keeping the
derivation here prevents those projections from drifting apart.
"""

from __future__ import annotations

from .models import SattLineProgram

__all__ = [
    "program_file_name",
    "program_library_name",
    "program_ownership",
    "program_source_key",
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
