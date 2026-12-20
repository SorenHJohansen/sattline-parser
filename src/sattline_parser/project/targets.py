"""Default target discovery for the SattLine project layer.

A target is named by a code file directly under one of the ordered lookup
roots. Discovery uses the same unit-name and extension rules as resolution, so
a file that cannot be a resolved unit is never offered as a target.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from .discovery import is_unit_name, ordered_lookup_bases
from .formats import code_ext_candidates
from .models import LoadMode


class TargetDiscoveryError(ValueError):
    """A discovery root cannot be read or is not a directory.

    ``root`` is the root that failed, and ``detail`` is the reason in the form
    the CLI reports after ``cannot read <root>:``.
    """

    root: Path
    detail: str

    def __init__(self, root: Path, detail: str) -> None:
        self.root = root
        self.detail = detail
        super().__init__(f"cannot read {root}: {detail}")


def discover_targets(
    roots: Sequence[Path],
    *,
    mode: LoadMode,
    strict: bool = True,
) -> tuple[str, ...]:
    """Return the sorted unique unit names directly under *roots*.

    Roots are checked in caller order and searched through
    :func:`ordered_lookup_bases`, so a root shadowed by an earlier library of
    the same name contributes no targets. Only direct file entries whose
    extension is a candidate for *mode* (honoring *strict*) and whose stem is a
    valid unit name count. An unreadable root or a root that is not a directory
    raises :class:`TargetDiscoveryError`.
    """
    for root in roots:
        try:
            present = root.exists()
            is_dir = root.is_dir()
        except OSError as exc:
            raise TargetDiscoveryError(root, exc.strerror or str(exc)) from exc
        if not present:
            raise TargetDiscoveryError(root, "no such file or directory")
        if not is_dir:
            raise TargetDiscoveryError(root, "not a directory")

    extensions = {extension.lower() for extension in code_ext_candidates(mode, strict=strict)}
    names: set[str] = set()
    for root in ordered_lookup_bases(roots):
        try:
            entries = list(root.iterdir())
        except OSError as exc:
            raise TargetDiscoveryError(root, exc.strerror or str(exc)) from exc
        names.update(
            path.stem
            for path in entries
            if path.is_file() and path.suffix.lower() in extensions and is_unit_name(path.stem)
        )
    return tuple(sorted(names))


__all__ = ["TargetDiscoveryError", "discover_targets"]
