"""Companion path resolution and diagnostics shared by loading and planning.

Resolving a graphics or distribution companion path never reads the companion
content. Both project assembly and discovery-only planning use this module so
the paired path and every missing or family-mismatch diagnostic stay identical.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from .distribution import resolve_distribution_companion_path
from .formats import (
    ALL_DISTRIBUTION_EXTENSIONS,
    ALL_GRAPHICS_EXTENSIONS,
    CompanionIndex,
    companion_extensions_for_code,
    distribution_extensions_for_code,
)
from .graphics_parsing import resolve_graphics_companion_path
from .models import LoadDiagnosticKind, LoadMode

CompanionDiagnose = Callable[[LoadDiagnosticKind, str, str, Path | None], None]


def _report_family_mismatch(
    code_path: Path,
    *,
    name: str,
    wanted: Sequence[str],
    family: frozenset[str],
    companions: CompanionIndex,
    diagnose: CompanionDiagnose,
) -> None:
    """Report a companion that sits at the body prefix in the other family.

    The body's suffix decides the artifact family for the whole unit, so the
    companion is not paired. Saying so keeps the missing answer visible: a
    silent ignore would leave ``has_executing_system`` unknown with no
    explanation when a ``.q`` beside a ``.s`` body states the answer.
    """
    other = tuple(sorted(family - set(wanted)))
    stray = companions.find(code_path, other)
    if stray is None:
        return
    diagnose(
        LoadDiagnosticKind.COMPANION_FAMILY_MISMATCH,
        name,
        f"companion {stray.name!r} does not match the artifact family of body {code_path.name!r}; not paired",
        stray,
    )


def resolve_graphics_path(
    code_path: Path,
    *,
    name: str,
    mode: LoadMode,
    strict: bool,
    companions: CompanionIndex,
    diagnose: CompanionDiagnose,
) -> Path | None:
    """Resolve the graphics companion path and report path-only diagnostics."""
    graphics_path = resolve_graphics_companion_path(code_path, mode=mode, index=companions)
    if graphics_path is None:
        _report_family_mismatch(
            code_path,
            name=name,
            wanted=companion_extensions_for_code(code_path.suffix, mode),
            family=ALL_GRAPHICS_EXTENSIONS,
            companions=companions,
            diagnose=diagnose,
        )
        if strict:
            diagnose(
                LoadDiagnosticKind.GRAPHICS_MISSING,
                name,
                f"no graphics companion beside {code_path.name!r}; source loaded without graphics",
                code_path,
            )
        return None
    return graphics_path


def resolve_distribution_path(
    code_path: Path,
    *,
    name: str,
    mode: LoadMode,
    companions: CompanionIndex,
    diagnose: CompanionDiagnose,
) -> Path | None:
    """Resolve the distribution companion path and report family mismatches."""
    distribution_path = resolve_distribution_companion_path(code_path, mode=mode, index=companions)
    if distribution_path is None:
        _report_family_mismatch(
            code_path,
            name=name,
            wanted=distribution_extensions_for_code(code_path.suffix, mode),
            family=ALL_DISTRIBUTION_EXTENSIONS,
            companions=companions,
            diagnose=diagnose,
        )
        return None
    return distribution_path


__all__ = ["CompanionDiagnose", "resolve_distribution_path", "resolve_graphics_path"]
