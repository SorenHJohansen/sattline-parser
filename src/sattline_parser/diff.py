"""Structural semantic diff by module path over semantic fingerprints.

A unit is reduced to one :class:`ModuleSnapshot` per module-tree node: the root
picture, every module and frame module, every module-type and record definition,
and every module-type instance. Each snapshot path follows the project index
convention, with synthetic ``TypeDef:<name>`` segments for definitions. Snapshot
fingerprints come from :func:`sattline_parser.models.semantics.semantic_fingerprint`,
so comments, layout, spans, and other presentation fields do not affect a diff.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from .models import ast_model as m
from .models.semantics import semantic_fingerprint
from .models.walk import walk

__all__ = [
    "DiffChange",
    "ModuleSemanticChange",
    "ModuleSemanticDiff",
    "ModuleSnapshot",
    "module_fingerprints",
    "module_snapshots",
    "semantic_diff",
]


class DiffChange(StrEnum):
    """How one module path differs between two units."""

    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"
    UNCHANGED = "unchanged"


@dataclass(frozen=True, slots=True)
class ModuleSnapshot:
    """One module-tree node and its presentation-free semantic fingerprint."""

    path: tuple[str, ...]
    display_path: str
    kind: str
    name: str
    node: object
    fingerprint: bytes


@dataclass(frozen=True, slots=True)
class ModuleSemanticChange:
    """The semantic comparison for one module path."""

    path: tuple[str, ...]
    display_path: str
    kind: str
    change: DiffChange
    old_fingerprint: bytes | None
    new_fingerprint: bytes | None
    old_node: object | None
    new_node: object | None

    def to_json(self) -> dict[str, object]:
        return {
            "path": list(self.path),
            "display_path": self.display_path,
            "kind": self.kind,
            "change": self.change.value,
            "old_fingerprint": _fingerprint_digest(self.old_fingerprint),
            "new_fingerprint": _fingerprint_digest(self.new_fingerprint),
        }


@dataclass(frozen=True, slots=True)
class ModuleSemanticDiff:
    """Every module path comparison in deterministic path order."""

    changes: tuple[ModuleSemanticChange, ...]

    def _with_change(self, change: DiffChange) -> tuple[ModuleSemanticChange, ...]:
        return tuple(entry for entry in self.changes if entry.change is change)

    @property
    def added_entries(self) -> tuple[ModuleSemanticChange, ...]:
        return self._with_change(DiffChange.ADDED)

    @property
    def removed_entries(self) -> tuple[ModuleSemanticChange, ...]:
        return self._with_change(DiffChange.REMOVED)

    @property
    def changed_entries(self) -> tuple[ModuleSemanticChange, ...]:
        return self._with_change(DiffChange.CHANGED)

    @property
    def unchanged_entries(self) -> tuple[ModuleSemanticChange, ...]:
        return self._with_change(DiffChange.UNCHANGED)

    @property
    def added(self) -> tuple[ModuleSemanticChange, ...]:
        return self.added_entries

    @property
    def removed(self) -> tuple[ModuleSemanticChange, ...]:
        return self.removed_entries

    @property
    def unchanged(self) -> tuple[ModuleSemanticChange, ...]:
        return self.unchanged_entries

    @property
    def changed(self) -> bool:
        return bool(self.added_entries or self.removed_entries or self.changed_entries)

    def to_json(self) -> dict[str, object]:
        return {
            "changed": self.changed,
            "entries": [entry.to_json() for entry in self.changes],
            "added": [entry.to_json() for entry in self.added_entries],
            "removed": [entry.to_json() for entry in self.removed_entries],
            "changed_entries": [entry.to_json() for entry in self.changed_entries],
            "unchanged": [entry.to_json() for entry in self.unchanged_entries],
        }


def _fingerprint_digest(fingerprint: bytes | None) -> str | None:
    if fingerprint is None:
        return None
    return hashlib.sha256(fingerprint).hexdigest()


def _structural_identity(node: object) -> tuple[str, str, str] | None:
    """Return ``(kind, name, path segment)`` for a structural node."""
    if isinstance(node, m.BasePicture):
        segment = node.program_name or node.name
        return "root", segment, segment
    if isinstance(node, m.SingleModule):
        return "module", node.header.name, node.header.name
    if isinstance(node, m.FrameModule):
        return "frame", node.header.name, node.header.name
    if isinstance(node, m.ModuleTypeDef):
        return "moduletype", node.name, f"TypeDef:{node.name}"
    if isinstance(node, m.DataType):
        return "record", node.name, f"TypeDef:{node.name}"
    if isinstance(node, m.ModuleTypeInstance):
        return "instance", node.header.name, node.header.name
    return None


def module_snapshots(picture: m.BasePicture) -> tuple[ModuleSnapshot, ...]:
    """Every structural module node in *picture* with its semantic fingerprint."""
    raw: list[tuple[tuple[str, ...], str, str, object, bytes]] = []
    paths_by_id: dict[int, tuple[str, ...]] = {}
    seen_ids: set[int] = set()
    for event in walk(picture):
        identity = _structural_identity(event.node)
        if identity is None:
            continue
        node = event.node
        identity_key = id(node)
        if identity_key in seen_ids:
            continue
        seen_ids.add(identity_key)
        kind, name, segment = identity
        if isinstance(node, m.BasePicture):
            path = (segment,)
        else:
            parent_path: tuple[str, ...] = ()
            for parent in event.parents:
                found = paths_by_id.get(id(parent))
                if found is not None:
                    parent_path = found
            path = (*parent_path, segment)
        paths_by_id[identity_key] = path
        raw.append((path, kind, name, node, semantic_fingerprint(node)))

    base_paths = {item[0] for item in raw}
    counts: dict[tuple[str, ...], int] = {}
    used: set[tuple[str, ...]] = set()
    snapshots: list[ModuleSnapshot] = []
    for path, kind, name, node, fingerprint in raw:
        count = counts.get(path, 0) + 1
        counts[path] = count
        final_path = path
        if count > 1:
            suffix = count
            candidate = (*path[:-1], f"{path[-1]}#{suffix}")
            while candidate in base_paths or candidate in used:
                suffix += 1
                candidate = (*path[:-1], f"{path[-1]}#{suffix}")
            final_path = candidate
        used.add(final_path)
        snapshots.append(
            ModuleSnapshot(
                path=final_path,
                display_path=".".join(final_path),
                kind=kind,
                name=name,
                node=node,
                fingerprint=fingerprint,
            )
        )
    snapshots.sort(key=lambda snapshot: snapshot.path)
    return tuple(snapshots)


def module_fingerprints(picture: m.BasePicture) -> dict[tuple[str, ...], bytes]:
    """Map every module path in *picture* to its semantic fingerprint."""
    return {snapshot.path: snapshot.fingerprint for snapshot in module_snapshots(picture)}


def _matches_module(path: tuple[str, ...], selector: tuple[str, ...]) -> bool:
    """True when *selector* appears as a contiguous module path segment slice."""
    if not selector:
        return False
    return any(path[index : index + len(selector)] == selector for index in range(len(path) - len(selector) + 1))


def semantic_diff(
    old: m.BasePicture,
    new: m.BasePicture,
    *,
    modules: Sequence[tuple[str, ...]] | None = None,
) -> ModuleSemanticDiff:
    """Compare two pictures by module path using their semantic fingerprints.

    ``modules`` limits the result to paths that contain one of the selectors as
    a contiguous segment sequence. An omitted root segment therefore matches a
    nested module path, and a leading selector matches its subtree.
    """
    old_snapshots = {snapshot.path: snapshot for snapshot in module_snapshots(old)}
    new_snapshots = {snapshot.path: snapshot for snapshot in module_snapshots(new)}
    changes: list[ModuleSemanticChange] = []
    for path in sorted(old_snapshots.keys() | new_snapshots.keys()):
        if modules is not None and not any(_matches_module(path, selector) for selector in modules):
            continue
        if path not in old_snapshots:
            new_snapshot = new_snapshots[path]
            changes.append(
                ModuleSemanticChange(
                    path=path,
                    display_path=new_snapshot.display_path,
                    kind=new_snapshot.kind,
                    change=DiffChange.ADDED,
                    old_fingerprint=None,
                    new_fingerprint=new_snapshot.fingerprint,
                    old_node=None,
                    new_node=new_snapshot.node,
                )
            )
            continue
        old_snapshot = old_snapshots[path]
        if path not in new_snapshots:
            changes.append(
                ModuleSemanticChange(
                    path=path,
                    display_path=old_snapshot.display_path,
                    kind=old_snapshot.kind,
                    change=DiffChange.REMOVED,
                    old_fingerprint=old_snapshot.fingerprint,
                    new_fingerprint=None,
                    old_node=old_snapshot.node,
                    new_node=None,
                )
            )
            continue
        new_snapshot = new_snapshots[path]
        change = DiffChange.UNCHANGED if old_snapshot.fingerprint == new_snapshot.fingerprint else DiffChange.CHANGED
        changes.append(
            ModuleSemanticChange(
                path=path,
                display_path=new_snapshot.display_path,
                kind=new_snapshot.kind,
                change=change,
                old_fingerprint=old_snapshot.fingerprint,
                new_fingerprint=new_snapshot.fingerprint,
                old_node=old_snapshot.node,
                new_node=new_snapshot.node,
            )
        )
    return ModuleSemanticDiff(changes=tuple(changes))
