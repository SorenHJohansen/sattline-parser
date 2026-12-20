"""Default target discovery for the SattLine project layer.

A target is named by a code file directly under one of the ordered lookup
roots. Discovery uses the same unit-name and extension rules as resolution, so
a file that cannot be a resolved unit is never offered as a target.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .discovery import is_unit_name, ordered_lookup_bases
from .formats import code_ext_candidates
from .identity import UnitIdentity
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


class DefaultTargetSet(tuple[str, ...]):
    """Target names produced by default discovery for every source under roots."""

    __slots__ = ()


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
    return DefaultTargetSet(sorted(names))


@dataclass(frozen=True, slots=True)
class SourceDiscoveryScope:
    """The source discovery scope a loaded project was created under.

    ``target_identities`` is ``None`` for a default-discovery load, so any
    newly discovered direct-root unit name is selected. An explicit target set
    limits new units to those requested target identities. ``baseline`` holds
    the selected target identities that already existed at load time, so only a
    later addition is reported.
    """

    roots: tuple[Path, ...]
    mode: LoadMode
    strict: bool
    target_identities: frozenset[str] | None
    baseline: frozenset[str]

    def added_units(self) -> tuple[str, ...]:
        """Newly selected direct-root unit names under this scope, sorted.

        Discovery uses the same roots, mode, strictness, and unit-name rules as
        the load that built the scope. A root that can no longer be read adds
        no names here; existing unit snapshots report the removed files.
        """
        try:
            current = discover_targets(self.roots, mode=self.mode, strict=self.strict)
        except TargetDiscoveryError:
            return ()
        added: dict[str, str] = {}
        for name in current:
            identity = UnitIdentity.of(name).key
            if identity in self.baseline:
                continue
            if self.target_identities is not None and identity not in self.target_identities:
                continue
            added.setdefault(identity, name)
        return tuple(sorted(added.values()))


def source_discovery_scope(
    roots: Sequence[Path],
    *,
    mode: LoadMode,
    strict: bool,
    targets: Sequence[str],
    default_targets: bool,
) -> SourceDiscoveryScope:
    """Build the retained discovery scope for one loaded project or load."""
    effective_roots = ordered_lookup_bases(roots)
    if default_targets:
        baseline = frozenset(UnitIdentity.of(name).key for name in targets)
        return SourceDiscoveryScope(
            roots=effective_roots,
            mode=mode,
            strict=strict,
            target_identities=None,
            baseline=baseline,
        )
    try:
        discovered = discover_targets(effective_roots, mode=mode, strict=strict)
    except TargetDiscoveryError:
        discovered = ()
    discovered_ids = frozenset(UnitIdentity.of(name).key for name in discovered)
    target_ids = frozenset(UnitIdentity.of(name).key for name in targets)
    return SourceDiscoveryScope(
        roots=effective_roots,
        mode=mode,
        strict=strict,
        target_identities=target_ids,
        baseline=discovered_ids & target_ids,
    )


__all__ = ["TargetDiscoveryError", "discover_targets"]
