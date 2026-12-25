"""Read-only root inventory built from the parser :class:`SourceIndex`.

The inventory describes the regular files directly under each effective root
without opening any file. Each entry carries the stat metadata recorded while
the root listing was scanned, its extension classification, and its language
unit identity. Collisions recorded by the source index are exposed alongside
the files in deterministic root and name order.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .formats import ArtifactKind
from .identity import UnitIdentity
from .models import LoadMode

__all__ = [
    "FileMetadata",
    "InventoryFile",
    "NameCollision",
    "RootInventory",
    "classify_extension",
]

_EXTENSION_CLASSIFICATION: dict[str, tuple[ArtifactKind, LoadMode]] = {
    ".s": (ArtifactKind.CODE, LoadMode.DRAFT),
    ".l": (ArtifactKind.DEPS, LoadMode.DRAFT),
    ".g": (ArtifactKind.GRAPHICS, LoadMode.DRAFT),
    ".p": (ArtifactKind.DISTRIBUTION, LoadMode.DRAFT),
    ".x": (ArtifactKind.CODE, LoadMode.OFFICIAL),
    ".z": (ArtifactKind.DEPS, LoadMode.OFFICIAL),
    ".y": (ArtifactKind.GRAPHICS, LoadMode.OFFICIAL),
    ".q": (ArtifactKind.DISTRIBUTION, LoadMode.OFFICIAL),
}


def classify_extension(extension: str) -> tuple[ArtifactKind | None, LoadMode | None]:
    """Classify one lowercase or uppercase file extension.

    Returns the artifact kind and its draft or official family. An extension
    that is not one of the SattLine artifact extensions classifies as
    ``(None, None)``.
    """
    return _EXTENSION_CLASSIFICATION.get(extension.lower(), (None, None))


@dataclass(frozen=True, slots=True)
class FileMetadata:
    """The stat metadata recorded for one regular file.

    The fields are the platform stat values a caller needs for size checks and
    metadata validation. Access time is deliberately absent because reading a
    file can change it.
    """

    size: int
    mtime_ns: int
    ctime_ns: int
    mode: int
    device: int
    inode: int

    @classmethod
    def from_stat(cls, status: os.stat_result) -> FileMetadata:
        """Build metadata from an ``os.stat_result``."""
        return cls(
            size=status.st_size,
            mtime_ns=status.st_mtime_ns,
            ctime_ns=status.st_ctime_ns,
            mode=status.st_mode,
            device=status.st_dev,
            inode=status.st_ino,
        )


@dataclass(frozen=True, slots=True)
class NameCollision:
    """Two or more files in one root that the language considers one unit.

    A collision means the filesystem holds more than one artifact for one unit
    name and extension. ``paths`` is in the index's deterministic order, so
    ``paths[0]`` is the file that resolves and the rest are unreachable through
    the index.
    """

    base: Path
    folded: str
    extension: str
    paths: tuple[Path, ...]

    @property
    def winner(self) -> Path:
        """The file the index resolves for this name."""
        return self.paths[0]


@dataclass(frozen=True, slots=True)
class InventoryFile:
    """One regular file under an effective root, described without reading it."""

    root: Path
    path: Path
    name: str
    extension: str
    artifact_kind: ArtifactKind | None
    family: LoadMode | None
    unit_identity: UnitIdentity
    unit_name_valid: bool
    metadata: FileMetadata

    @property
    def size(self) -> int:
        """The file size recorded for this entry, in bytes."""
        return self.metadata.size


@dataclass(frozen=True, slots=True)
class RootInventory:
    """A deterministic read-only snapshot of the files under effective roots.

    ``roots`` is in lookup order. ``files`` follows the same root order and is
    sorted by file name inside each root. ``sidecar_files`` selects the
    dependency sidecar files (``.l`` and ``.z``) from that same listing, so a
    reverse-consumer scan does not need another directory pass.
    """

    roots: tuple[Path, ...]
    files: tuple[InventoryFile, ...]
    collisions: tuple[NameCollision, ...]

    @property
    def sidecar_files(self) -> tuple[InventoryFile, ...]:
        """Dependency sidecar files in the inventory's deterministic order."""
        return tuple(file for file in self.files if file.artifact_kind is ArtifactKind.DEPS)

    @property
    def code_files(self) -> tuple[InventoryFile, ...]:
        """Code body files in the inventory's deterministic order."""
        return tuple(file for file in self.files if file.artifact_kind is ArtifactKind.CODE)
