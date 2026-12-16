"""Structured errors for the SattLine project/artifact layer.

Every error identifies the affected program and, when known, the dependency
through which the failure surfaced, so the loading layer can produce precise
per-target reports.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal


class ProjectLoadError(Exception):
    """Base error for project loading failures.

    ``program`` is the affected program name; ``dependency`` is the dependency
    involved when the failure was observed through an edge of the graph. ``path``
    is the artifact the failure is about, and ``source_line`` is its source text
    at the failing line when the raise site could produce one cheaply. The CLI
    renders the path and the excerpt from these fields instead of re-reading the
    tree, so a finding names the file a load stopped on.
    """

    program: str
    message: str
    dependency: str | None
    path: Path | None
    source_line: str | None

    def __init__(
        self,
        program: str,
        message: str,
        *,
        dependency: str | None = None,
        path: Path | None = None,
        source_line: str | None = None,
    ) -> None:
        self.program = program
        self.message = message
        self.dependency = dependency
        self.path = path
        self.source_line = source_line
        prefix = f"{program}: {message}"
        super().__init__(prefix if dependency is None else f"{prefix} (dependency {dependency!r})")


class PlanFailureError(Exception):
    """A requester-neutral failure of one planned artifact.

    The planner and assembler know *what* failed (the artifact, the file path,
    the cause, and the kind of failure) but not who should be named in a
    per-target report. :meth:`to_error` builds the concrete
    :class:`ProjectLoadError` for one requester edge, so two targets that share
    a broken dependency receive separate errors with their own program and
    dependency spelling.
    """

    kind: Literal["parse", "graphics", "distribution"]
    name: str
    path: Path
    detail: str | None
    source_line: str | None
    cause: BaseException | None

    def __init__(
        self,
        kind: Literal["parse", "graphics", "distribution"],
        name: str,
        path: Path,
        *,
        detail: str | None = None,
        source_line: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.kind = kind
        self.name = name
        self.path = path
        self.detail = detail
        self.source_line = source_line
        self.cause = cause
        super().__init__(f"{kind} failure for {name} ({path.name})")

    def to_error(self, *, program: str, dependency: str | None) -> ProjectLoadError:
        """Build the load error for a *program* or its *dependency* edge."""
        if self.kind == "parse":
            if dependency is None:
                error: ProjectLoadError = ArtifactLoadError(
                    program,
                    f"failed to parse {self.path.name}",
                    path=self.path,
                    source_line=self.source_line,
                )
            else:
                error = DependencyParseError(
                    program,
                    f"failed to parse dependency {dependency!r}",
                    dependency=dependency,
                    path=self.path,
                    source_line=self.source_line,
                )
        elif self.kind == "graphics":
            if dependency is None:
                error = ArtifactLoadError(
                    program,
                    f"failed to read graphics companion {self.path.name} for {self.name!r}: {self.detail}",
                    path=self.path,
                )
            else:
                error = DependencyParseError(
                    program,
                    f"failed to read graphics companion for dependency {dependency!r}",
                    dependency=dependency,
                    path=self.path,
                )
        else:
            if dependency is None:
                error = ArtifactLoadError(
                    program,
                    f"failed to parse distribution companion {self.path.name} for {self.name!r}: {self.detail}",
                    path=self.path,
                )
            else:
                error = DependencyParseError(
                    program,
                    f"failed to parse distribution companion for dependency {dependency!r}: {self.detail}",
                    dependency=dependency,
                    path=self.path,
                )
        if self.cause is not None:
            error.__cause__ = self.cause
        return error


class StructuralProjectError(ProjectLoadError):
    """A structural error: the tree has no valid load order."""


class DependencyNotFoundError(ProjectLoadError):
    """A declared dependency could not be resolved under the configured roots."""


class DependencyParseError(ProjectLoadError):
    """A declared dependency exists but could not be parsed into a program."""


class ArtifactLoadError(ProjectLoadError):
    """A required companion artifact for a program could not be loaded."""


class DependencyCycleError(StructuralProjectError):
    """A dependency sidecar chain returns to a program that is still loading."""

    def __init__(self, cycle: Sequence[str]) -> None:
        self.cycle = tuple(cycle)
        super().__init__(self.cycle[0], f"dependency cycle: {' -> '.join(self.cycle)}")

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        """Preserve ``cycle`` across pickling."""
        return (_rebuild_dependency_cycle, (self.cycle,))


class ModuleTypeCycleError(StructuralProjectError):
    """A module type expands into itself through its submodule instances."""

    def __init__(self, program: str, cycle: Sequence[str]) -> None:
        self.cycle = tuple(cycle)
        super().__init__(program, f"module type instantiates itself recursively: {' -> '.join(self.cycle)}")

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        """Preserve ``program`` and ``cycle`` across pickling."""
        return (_rebuild_moduletype_cycle, (self.program, self.cycle))


def clone_load_error(error: ProjectLoadError) -> ProjectLoadError:
    """Return an independent copy of *error* with the same fields and cause."""
    if isinstance(error, DependencyCycleError):
        rebuilt: ProjectLoadError = DependencyCycleError(error.cycle)
    elif isinstance(error, ModuleTypeCycleError):
        rebuilt = ModuleTypeCycleError(error.program, error.cycle)
    else:
        rebuilt = type(error)(
            error.program,
            error.message,
            dependency=error.dependency,
            path=error.path,
            source_line=error.source_line,
        )
    rebuilt.__cause__ = error.__cause__
    return rebuilt


def _rebuild_dependency_cycle(cycle: tuple[str, ...]) -> DependencyCycleError:
    return DependencyCycleError(cycle)


def _rebuild_moduletype_cycle(program: str, cycle: tuple[str, ...]) -> ModuleTypeCycleError:
    return ModuleTypeCycleError(program, cycle)


__all__ = [
    "ArtifactLoadError",
    "DependencyCycleError",
    "DependencyNotFoundError",
    "DependencyParseError",
    "ModuleTypeCycleError",
    "PlanFailureError",
    "ProjectLoadError",
    "StructuralProjectError",
    "clone_load_error",
]
