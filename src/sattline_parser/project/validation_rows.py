"""Project validation rows carrying the owning unit's source identity.

The owner of a validation row is the loaded ``SattLineProgram`` whose
diagnostics are reported. Its file, library, and source key follow the same
conventions as the resolved inspection rows in :mod:`sattline_parser.project.index`.
"""

from __future__ import annotations

from collections.abc import Mapping

from .models import SattLineProgram

__all__ = ["program_ownership", "validation_rows"]


def _file_name(program: SattLineProgram) -> str:
    if program.source_path is not None:
        return program.source_path.name
    if program.code.origin_file:
        return program.code.origin_file
    return program.name


def _library_name(program: SattLineProgram) -> str | None:
    return program.library if program.library is not None else program.code.origin_lib


def _source_key(file: str, library: str | None) -> str:
    return f"{library}/{file}" if library else file


def program_ownership(program: SattLineProgram) -> tuple[str, str | None, str]:
    """The ``(file, library, source)`` identity used by inspection rows."""
    file = _file_name(program)
    library = _library_name(program)
    return file, library, _source_key(file, library)


def validation_rows(programs: Mapping[str, SattLineProgram]) -> list[dict[str, object]]:
    """One row per diagnostic, attributed to the loaded program that owns it."""
    rows: list[dict[str, object]] = []
    for program in programs.values():
        file, library, source = program_ownership(program)
        for diagnostic in program.diagnostics:
            span = diagnostic.span
            rows.append(
                {
                    "program": program.name,
                    "code": diagnostic.code.value,
                    "message": diagnostic.message,
                    "line": None if span is None else span.line,
                    "column": None if span is None else span.column,
                    "file": file,
                    "library": library,
                    "source": source,
                }
            )
    return rows
