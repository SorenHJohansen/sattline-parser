"""SattLine artifact format rules: preferred extensions and per-mode candidates.

The draft/official selection and the per-artifact fallback are decided here.
Discovery and the project loader read this table instead of carrying their own
extension lists.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .identity import UnitIdentity, resolved_is_within
from .load_stats import LoadStatsTracker
from .models import FallbackPolicy, LoadDiagnosticKind, LoadMode
from .source_proof import SourceSnapshot, snapshot_from_bytes


class ArtifactKind(Enum):
    """A distinct SattLine artifact type resolved for a program."""

    CODE = "code"
    GRAPHICS = "graphics"
    DEPS = "deps"
    DISTRIBUTION = "distribution"


#: Every extension an artifact kind may use, in any load mode. Callers that only
#: need to classify a path derive their sets from these instead of re-spelling
#: the literals.
ALL_CODE_EXTENSIONS: frozenset[str] = frozenset({".s", ".x"})
ALL_DEPS_EXTENSIONS: frozenset[str] = frozenset({".l", ".z"})
ALL_GRAPHICS_EXTENSIONS: frozenset[str] = frozenset({".g", ".y"})
ALL_DISTRIBUTION_EXTENSIONS: frozenset[str] = frozenset({".p", ".q"})


def code_ext(mode: LoadMode) -> str:
    """Preferred code extension for ``mode``: ``.s`` (draft) or ``.x`` (official)."""
    return ".x" if mode is LoadMode.OFFICIAL else ".s"


def deps_ext(mode: LoadMode) -> str:
    """Preferred dependency-file extension: ``.l`` (draft) or ``.z`` (official)."""
    return ".z" if mode is LoadMode.OFFICIAL else ".l"


def graphics_ext(mode: LoadMode) -> str:
    """Preferred graphics companion extension: ``.g`` (draft) or ``.y`` (official)."""
    return ".y" if mode is LoadMode.OFFICIAL else ".g"


def distribution_ext(mode: LoadMode) -> str:
    """Preferred distribution companion extension: ``.p`` (draft) or ``.q`` (official)."""
    return ".q" if mode is LoadMode.OFFICIAL else ".p"


def _strict_policy(strict: bool, fallback: FallbackPolicy | None) -> bool:
    """Resolve the explicit fallback policy, if supplied, over the boolean."""
    if fallback is None:
        return strict
    return fallback is FallbackPolicy.STRICT


def code_ext_candidates(
    mode: LoadMode,
    *,
    strict: bool = True,
    fallback: FallbackPolicy | None = None,
) -> tuple[str, ...]:
    """Candidate code extensions, most preferred first.

    The preferred extension is the mode's source extension (``.s`` draft,
    ``.x`` official). Draft selection keeps its one-way fallback from ``.s`` to
    ``.x``. Official selection is strict by default and rejects ``.s``; with
    ``strict=False`` it falls back from ``.x`` to ``.s``, so the selection
    routine can fall back in both directions. Fallback policy is separate from
    the mode itself.
    """
    strict = _strict_policy(strict, fallback)
    preferred = code_ext(mode)
    if mode is LoadMode.DRAFT:
        return (preferred, ".x")
    return (preferred,) if strict else (preferred, ".s")


def deps_ext_candidates(
    mode: LoadMode,
    *,
    strict: bool = True,
    fallback: FallbackPolicy | None = None,
) -> tuple[str, ...]:
    """Candidate dependency-file extensions, most preferred first.

    Draft keeps its ``.l`` → ``.z`` fallback. Official is strict by default and
    with ``strict=False`` falls back from ``.z`` to ``.l``.
    """
    strict = _strict_policy(strict, fallback)
    preferred = deps_ext(mode)
    if mode is LoadMode.DRAFT:
        return (preferred, ".z")
    return (preferred,) if strict else (preferred, ".l")


def graphics_ext_candidates(mode: LoadMode) -> tuple[str, ...]:
    """Candidate graphics companion extensions for ``mode``.

    A companion never crosses families, so the mode's own extension is the only
    candidate; the body's suffix selects the family through
    :func:`companion_extensions_for_code`.
    """
    return (graphics_ext(mode),)


def distribution_ext_candidates(mode: LoadMode) -> tuple[str, ...]:
    """Candidate distribution companion extensions for ``mode``.

    A companion never crosses families, so the mode's own extension is the only
    candidate; the body's suffix selects the family through
    :func:`distribution_extensions_for_code`.
    """
    return (distribution_ext(mode),)


def body_mode(code_suffix: str, mode: LoadMode) -> LoadMode:
    """The artifact family a resolved code body implies.

    The body's own suffix decides: ``.x`` is the official body format and ``.s``
    is the draft one, whatever mode the caller asked for. Any other suffix keeps
    the requested mode. The body is the anchor: sidecars and companions resolve
    only within the family it selects, so a draft body never pairs with an
    official artifact and an official body never pairs with a draft one.
    """
    lowered = code_suffix.lower()
    if lowered == code_ext(LoadMode.OFFICIAL):
        return LoadMode.OFFICIAL
    if lowered == code_ext(LoadMode.DRAFT):
        return LoadMode.DRAFT
    return mode


def find_companion_beside(
    code_path: Path,
    extensions: Sequence[str],
    *,
    index: CompanionIndex | None = None,
) -> Path | None:
    """The first companion beside *code_path* whose extension is in *extensions*.

    A companion is anchored to the body it belongs to: the name must match the
    body's stem under the language name table, exactly as code and sidecar
    lookup does, so a companion copied from a case-insensitive filesystem still
    pairs on Linux while ``Straße`` never pairs with ``STRASSE``. *extensions* is
    ordered by preference.

    The exact stem and extension are checked first, which is one ``stat`` and
    needs no directory scan. A case-variant file is found through *index*, the
    :class:`CompanionIndex` shared by a load or session; without one, a local
    index scans this directory once for the call. A directory that holds two
    case variants of one companion is ambiguous: the alphabetically first file
    wins and the index reports the collision when it has somewhere to report it.
    """
    scanner = index if index is not None else CompanionIndex()
    return scanner.find(code_path, extensions)


#: Extensions a companion index tracks. It serves graphics, distribution, and
#: the sidecar family probe, so every artifact resolved beside a body is in one
#: directory scan.
_COMPANION_EXTENSIONS: frozenset[str] = ALL_DEPS_EXTENSIONS | ALL_GRAPHICS_EXTENSIONS | ALL_DISTRIBUTION_EXTENSIONS


class CompanionReadError(ValueError):
    """A companion file is not a bounded regular file that can be read safely."""


def read_bounded_companion_file(path: Path, *, limit: int) -> tuple[bytes, SourceSnapshot]:
    """Read at most ``limit`` bytes and their exact source proof.

    The descriptor is opened once, checked with ``fstat`` for regularity and
    size, and read only up to ``limit + 1`` bytes so a file growing during the
    read cannot bypass the limit. ``OSError`` from opening or reading propagates
    unchanged; a non-regular file or an oversize companion raises
    :class:`CompanionReadError`.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise OSError(errno.EINVAL, "companion is not a regular file", str(path))
        if status.st_size > limit:
            raise CompanionReadError(f"companion is {status.st_size} bytes, over the {limit} byte limit")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > limit:
            raise CompanionReadError(f"companion is over the {limit} byte limit")
        snapshot = snapshot_from_bytes(
            path,
            raw,
            mtime_ns=status.st_mtime_ns,
            ctime_ns=status.st_ctime_ns,
        )
        return raw, snapshot
    finally:
        os.close(descriptor)


def decode_companion_bytes(raw: bytes) -> str:
    """Decode companion bytes as strict cp1252 after removing a UTF-8 BOM."""
    bom = b"\xef\xbb\xbf"
    return (raw[len(bom) :] if raw.startswith(bom) else raw).decode("cp1252")


#: Tracker used by standalone companion resolution outside a measured load.
_DISCARD_STATS = LoadStatsTracker()


def _companion_is_file(path: Path, base: Path, *, stats: LoadStatsTracker = _DISCARD_STATS) -> bool:
    """Whether *path* is a regular file that resolves inside *base*."""
    stats.files_stat_ed += 1
    try:
        status = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(status.st_mode):
        return False
    return resolved_is_within(path, base)


#: A callback a companion scan uses to report an ambiguity it found.
CompanionDiagnose = Callable[[LoadDiagnosticKind, str, str, Path | None], None]


@dataclass(frozen=True, slots=True)
class CompanionCollision:
    """Two or more files in one directory that the language considers one name.

    ``paths`` is in sorted file-name order. ``preferred`` is the exact-spelling
    file when one was found directly; otherwise the alphabetically first file
    is the winner.
    """

    base: Path
    folded: str
    extension: str
    paths: tuple[Path, ...]
    preferred: Path | None = None

    @property
    def winner(self) -> Path:
        """The file the index pairs for this name."""
        return self.preferred if self.preferred is not None else self.paths[0]


class CompanionIndex:
    """Lazy per-directory companion lookup shared by loads in one session.

    One directory is listed once, in sorted file-name order, and indexed by
    language identity and extension. Graphics, distribution, and the sidecar
    family probe share the index, so a tree of units in one directory costs one
    scan rather than one scan per unit per role. A session or loader carries one
    index across its loads until :meth:`invalidate` clears the cached listings
    after a workspace edit; a new session starts with an empty index.
    """

    def __init__(
        self,
        diagnose: CompanionDiagnose | None = None,
        *,
        stats: LoadStatsTracker | None = None,
    ) -> None:
        self._diagnose = diagnose
        self._entries: dict[Path, dict[tuple[str, str], tuple[Path, ...]]] = {}
        self._reported: set[tuple[Path, str, str]] = set()
        self._stats = LoadStatsTracker() if stats is None else stats

    def begin_load(self, diagnose: CompanionDiagnose | None, stats: LoadStatsTracker) -> None:
        """Bind the active load's diagnostic sink and counters.

        The directory index stays shared across loads in a session. Collision
        reports are per load, so the reported set starts empty for each load.
        """
        self._diagnose = diagnose
        self._stats = stats
        self._reported.clear()

    def invalidate(self) -> None:
        """Forget cached directory listings and reported collisions."""
        self._entries.clear()
        self._reported.clear()

    def _scan(self, base: Path) -> dict[tuple[str, str], tuple[Path, ...]]:
        cached = self._entries.get(base)
        if cached is not None:
            return cached
        entries: dict[tuple[str, str], tuple[Path, ...]] = {}
        self._stats.root_listings += 1
        try:
            candidates = sorted(base.iterdir(), key=lambda entry: entry.name)
        except OSError:
            candidates = []
        for entry in candidates:
            extension = entry.suffix.lower()
            if extension not in _COMPANION_EXTENSIONS:
                continue
            if not _companion_is_file(entry, base, stats=self._stats):
                continue
            key = (UnitIdentity.of(entry.stem).key, extension)
            entries[key] = (*entries.get(key, ()), entry)
        self._entries[base] = entries
        return entries

    def find(self, code_path: Path, extensions: Sequence[str]) -> Path | None:
        """The companion of *code_path* among *extensions*, or ``None``.

        An exact stem-and-extension file wins without a directory scan. A
        case-variant file is resolved through the index by the body's language
        identity, so the winner is the alphabetically first file and does not
        depend on directory order. A directory read failure reports no companion,
        never an exception: companion data is optional.
        """
        wanted = tuple(extension.lower() for extension in extensions)
        base = code_path.parent
        folded = UnitIdentity.of(code_path.stem).key
        for extension in wanted:
            exact = code_path.with_suffix(extension)
            if _companion_is_file(exact, base, stats=self._stats):
                entries = self._scan(base)
                paths = entries.get((folded, extension))
                if paths:
                    self._report_collision(CompanionCollision(base, folded, extension, paths, preferred=exact))
                return exact
        entries = self._scan(base)
        for extension in wanted:
            paths = entries.get((folded, extension))
            if not paths:
                continue
            self._report_collision(CompanionCollision(base, folded, extension, paths))
            return paths[0]
        return None

    def _report_collision(self, collision: CompanionCollision) -> None:
        """Report one ambiguous companion name once per load."""
        if len(collision.paths) < 2:
            return
        key = (collision.base, collision.folded, collision.extension)
        if key in self._reported:
            return
        self._reported.add(key)
        if self._diagnose is None:
            return
        names = ", ".join(repr(path.name) for path in collision.paths)
        self._diagnose(
            LoadDiagnosticKind.FOLDED_NAME_COLLISION,
            collision.winner.stem,
            f"{names} fold to one unit name; using {collision.winner.name!r}",
            collision.winner,
        )


def preferred_extension(kind: ArtifactKind, mode: LoadMode) -> str:
    """The first/most-preferred extension for ``kind`` in ``mode``."""
    if kind is ArtifactKind.CODE:
        return code_ext(mode)
    if kind is ArtifactKind.GRAPHICS:
        return graphics_ext(mode)
    if kind is ArtifactKind.DISTRIBUTION:
        return distribution_ext(mode)
    return deps_ext(mode)


def candidate_extensions(
    kind: ArtifactKind,
    mode: LoadMode,
    *,
    strict: bool = True,
    fallback: FallbackPolicy | None = None,
) -> tuple[str, ...]:
    """Candidate extensions for ``kind`` in ``mode``, most preferred first.

    *strict* applies to source and dependency sidecar selection through the
    body-rooted ordered lookup. Graphics and distribution companions are always
    anchored to the resolved body's own family and never cross families.
    """
    if kind is ArtifactKind.CODE:
        return code_ext_candidates(mode, strict=strict, fallback=fallback)
    if kind is ArtifactKind.GRAPHICS:
        return graphics_ext_candidates(mode)
    if kind is ArtifactKind.DISTRIBUTION:
        return distribution_ext_candidates(mode)
    return deps_ext_candidates(mode, strict=strict, fallback=fallback)


__all__ = [
    "ALL_CODE_EXTENSIONS",
    "ALL_DEPS_EXTENSIONS",
    "ALL_DISTRIBUTION_EXTENSIONS",
    "ALL_GRAPHICS_EXTENSIONS",
    "ArtifactKind",
    "CompanionCollision",
    "CompanionIndex",
    "body_mode",
    "candidate_extensions",
    "code_ext",
    "code_ext_candidates",
    "companion_extensions_for_code",
    "deps_ext",
    "deps_ext_candidates",
    "deps_extensions_for_code",
    "distribution_ext",
    "distribution_ext_candidates",
    "distribution_extensions_for_code",
    "find_companion_beside",
    "graphics_ext",
    "graphics_ext_candidates",
    "preferred_extension",
]


def companion_extensions_for_code(code_suffix: str, mode: LoadMode) -> tuple[str, ...]:
    """Graphics companion candidates for a code file's own suffix.

    The body's suffix decides the artifact family, so a body never pairs with a
    companion from the other family: an official ``.x`` body pairs only with
    ``.y``, and a draft body pairs only with ``.g``.
    """
    return (graphics_ext(body_mode(code_suffix, mode)),)


def deps_extensions_for_code(code_suffix: str, mode: LoadMode) -> tuple[str, ...]:
    """Dependency sidecar candidates for a code file's own suffix.

    The body's suffix decides the artifact family, so a draft body never pairs
    with the official ``.z`` sidecar and an official body never pairs with
    ``.l``.
    """
    return (deps_ext(body_mode(code_suffix, mode)),)


def distribution_extensions_for_code(code_suffix: str, mode: LoadMode) -> tuple[str, ...]:
    """Distribution companion candidates for a code file's own suffix.

    The body's suffix decides the artifact family, so an official ``.x`` body
    pairs only with ``.q`` and a draft body pairs only with ``.p``.
    """
    return (distribution_ext(body_mode(code_suffix, mode)),)
