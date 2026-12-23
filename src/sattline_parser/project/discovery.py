"""SattLine artifact discovery across an ordered search path.

Per-root indexing, ordered lookup, the per-artifact draft→official fallback, and
the parser-owned file-lookup cache integration. The caller's root order is the
lookup order: an earlier root wins, exactly like the path list a SattLine
installation searches. This is the file-discovery layer; program loading and
dependency resolution build on it.
"""

from __future__ import annotations

import errno
import ntpath
import os
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

from sattline_parser.names import fold_identifier

from .errors import ProjectLoadError
from .formats import (
    ALL_CODE_EXTENSIONS,
    ALL_DEPS_EXTENSIONS,
    ArtifactKind,
    candidate_extensions,
    deps_extensions_for_code,
)
from .identity import ArtifactIdentity, UnitIdentity
from .inventory import FileMetadata, InventoryFile, NameCollision, RootInventory, classify_extension
from .load_stats import LoadStatsTracker
from .lookup_cache import FileLookupCache
from .models import LoadMode
from .unit_names import is_unit_name as _is_unit_name

#: Tracker used by standalone discovery calls outside a measured project load.
_DISCARD_STATS = LoadStatsTracker()


def _resolved(path: Path | None) -> Path | None:
    if path is None:
        return None
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        # ``resolve`` raises ``RuntimeError`` for a symlink loop on POSIX. Keep
        # the written path so the caller reports it as an unusable root instead
        # of leaking an implementation exception.
        return path


def _lookup_path_key(path: Path) -> str:
    """The filesystem identity of *path*, for comparing two directories.

    This is filesystem identity, not language identity: two roots are the same
    root when the platform says their resolved paths are the same. On a
    case-sensitive filesystem ``/lib`` and ``/Lib`` are different directories,
    so the key must not case-fold; on Windows the platform comparison is
    case-insensitive. Identifier comparison is a separate question and always
    uses :func:`sattline_parser.names.fold_identifier`.
    """
    return ArtifactIdentity.of(path).key


def _lexical_path_key(path: Path) -> str:
    """The spelling of *path* for a lexical comparison, with no filesystem access.

    Expands a leading ``~``, folds ``.`` and ``..`` textually, and applies the
    platform's case rule. This is the only comparison allowed on an untrusted
    path: :func:`_lookup_path_key` resolves its argument, and on Windows a
    planted UNC spelling would turn that into an outbound SMB connection. A
    lexical key keeps such a spelling a string.
    """
    return os.path.normcase(os.path.normpath(os.path.expanduser(str(path))))


def _names_configured_root(path_key: str, root: Path) -> bool:
    """Whether the lexical *path_key* names *root*.

    *root* is caller-supplied and therefore trusted, so its resolved lookup key
    may be computed. The recorded side is only ever compared as text. A hit on
    either spelling keeps a relative, symlinked, or trailing-separator root
    working: the cache stores the resolved path at write time, which matches
    the resolved key, while an exact spelling matches the lexical text.
    """
    if path_key == _lexical_path_key(root):
        return True
    resolved_root = _resolved(root)
    return resolved_root is not None and path_key == _lexical_path_key(resolved_root)


#: Stat errors that mean "there is no artifact at this path". Any other
#: failure (permission denied, I/O error) is an input problem and must surface
#: instead of silently becoming a missing artifact.
_ABSENT_STAT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG, errno.ELOOP})
#: Win32 ``ERROR_FILE_NOT_FOUND``, ``ERROR_PATH_NOT_FOUND``,
#: ``ERROR_INVALID_NAME``, and ``ERROR_FILENAME_EXCED_RANGE``.
_ABSENT_WINERRORS = frozenset({2, 3, 123, 206})


def _stat_is_absent(exc: OSError) -> bool:
    """Whether *exc* means the candidate path is absent rather than unreadable."""
    return exc.errno in _ABSENT_STAT_ERRNOS or getattr(exc, "winerror", None) in _ABSENT_WINERRORS


def _regular_metadata(path: Path, *, base: Path | None = None) -> FileMetadata | None:
    """The metadata of *path* when it is a regular file inside *base*.

    ``stat`` is called directly rather than through ``Path.is_file`` so a
    permission or I/O error can be distinguished from absence. With *base*, a
    symlink whose target resolves outside *base* is rejected.
    """
    try:
        status = path.stat()
    except OSError as exc:
        if _stat_is_absent(exc):
            return None
        raise
    if not stat.S_ISREG(status.st_mode):
        return None
    if base is not None and not _is_relative_to(path, base):
        return None
    return FileMetadata.from_stat(status)


def _is_regular_file(path: Path, *, base: Path | None = None) -> bool:
    """Whether *path* is a regular file inside *base*, treating absence as a miss."""
    return _regular_metadata(path, base=base) is not None


def _regular_or_root_error(
    path: Path,
    *,
    base: Path,
    stats: LoadStatsTracker = _DISCARD_STATS,
) -> bool:
    """Check *path* and report an unreadable base as a load error."""
    stats.files_stat_ed += 1
    try:
        return _is_regular_file(path, base=base)
    except OSError as exc:
        raise ProjectLoadError(
            base.name or str(base),
            f"cannot read {base}: {exc.strerror or exc}",
        ) from exc


def _is_relative_to(path: Path | None, root: Path | None) -> bool:
    resolved_path = _resolved(path)
    resolved_root = _resolved(root)
    if resolved_path is None or resolved_root is None:
        return False
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError:
        return False
    return True


def _is_allowed_base(roots: Sequence[Path], base: Path) -> bool:
    """Whether *base* names a configured root, decided lexically.

    *base* is recorded data from the cache and is untrusted, so it is compared
    as text against each trusted root's lexical and resolved spelling. It is
    never resolved, stat-ed, or opened here. Anything that does not match a
    configured root is rejected, and the caller falls back to the trusted roots.
    """
    recorded = _lexical_path_key(base)
    return any(_names_configured_root(recorded, root) for root in roots)


#: The length of a declared identifier is a language rule reported by
#: ``SL-V038`` at the declaration, not a resolution rule. Capping it here made a
#: unit whose name is 21 characters unresolvable, so this guard covers the
#: character set and the Windows device names only.
_IS_WINDOWS = os.name == "nt"


def is_unit_name(name: str) -> bool:
    """Whether *name* is a bare unit name that can resolve inside a lookup base.

    The resolver, the dependency model, and default target discovery share this
    one rule, so a file whose stem cannot be a unit name is never offered as a
    target. The same predicate refuses separators, drive or alternate-stream
    colons, UNC prefixes, parent references, control characters, and the
    Windows-invalid filename characters on every platform.
    """
    return _is_unit_name(name, windows=_IS_WINDOWS)


class SourceIndex:
    """Per-root artifact index of ``fold_identifier(stem) -> {ext -> Path}``.

    Only code and dependency extensions are indexed. Graphics companions are
    resolved via their code path and never appear here.

    The key is language identity (:func:`sattline_parser.names.fold_identifier`),
    not Unicode case folding. ``Straße`` and ``STRASSE`` are two entries, so a
    request for one never returns the other even though ``str.casefold`` equates
    them. Case differences the language folds, such as ``Util`` and ``UTIL``,
    do share one entry; when a root holds both files, the first in sorted name
    order wins and the pair is recorded as a :class:`NameCollision`.
    """

    INDEXED_EXTENSIONS = ALL_CODE_EXTENSIONS | ALL_DEPS_EXTENSIONS

    def __init__(self, roots: Sequence[Path], *, stats: LoadStatsTracker | None = None) -> None:
        self._roots = ordered_lookup_bases(roots)
        self._indexes: dict[Path, dict[str, dict[str, Path]]] = {}
        self._collisions: dict[Path, dict[tuple[str, str], NameCollision]] = {}
        self._unusable: dict[Path, tuple[Path, ...]] = {}
        self._root_files: dict[Path, tuple[tuple[Path, FileMetadata], ...]] = {}
        self._stats = LoadStatsTracker() if stats is None else stats

    def bind_stats(self, stats: LoadStatsTracker) -> None:
        """Route this index's discovery work to *stats* for the next load."""
        self._stats = stats

    def invalidate(self) -> None:
        """Forget every cached directory listing so the next lookup rescans.

        The index lives for one session; callers invalidate it after a
        workspace edit that must be visible to the next load in the session.
        """
        self._indexes.clear()
        self._collisions.clear()
        self._unusable.clear()
        self._root_files.clear()

    @property
    def roots(self) -> tuple[Path, ...]:
        return self._roots

    @property
    def collisions(self) -> tuple[NameCollision, ...]:
        """Every recorded name collision, in base then name order."""
        return tuple(
            collision for base in sorted(self._collisions) for _key, collision in sorted(self._collisions[base].items())
        )

    def _get_base_index(self, base: Path) -> dict[str, dict[str, Path]]:
        if base in self._indexes:
            return self._indexes[base]
        index: dict[str, dict[str, Path]] = {}
        collisions: dict[tuple[str, str], NameCollision] = {}
        unusable: list[Path] = []
        root_files: list[tuple[Path, FileMetadata]] = []
        try:
            status = base.stat()
            present = stat.S_ISDIR(status.st_mode)
            if present:
                self._stats.root_listings += 1
                # Sorted so the collision winner does not depend on directory order.
                entries = sorted(base.iterdir(), key=lambda entry: entry.name)
            else:
                entries = []
        except OSError as exc:
            if _stat_is_absent(exc):
                entries = []
            else:
                # A configured root that cannot be read is an input problem,
                # not an internal error: report it as a load failure about that
                # root.
                raise ProjectLoadError(
                    base.name or str(base),
                    f"cannot read {base}: {exc.strerror or exc}",
                ) from exc
        for entry in entries:
            self._stats.files_stat_ed += 1
            try:
                metadata = _regular_metadata(entry, base=base)
            except OSError as exc:
                raise ProjectLoadError(
                    base.name or str(base),
                    f"cannot read {base}: {exc.strerror or exc}",
                ) from exc
            if metadata is None:
                continue
            root_files.append((entry, metadata))
            ext = entry.suffix.lower()
            if ext not in self.INDEXED_EXTENSIONS:
                continue
            if ext in ALL_CODE_EXTENSIONS and not is_unit_name(entry.stem):
                # The resolver refuses this name, so the file can never be a
                # target. Keep the path so the planner can report it as a
                # skipped file instead of failing the load on it.
                unusable.append(entry)
            folded = UnitIdentity.of(entry.stem).key
            bucket = index.setdefault(folded, {})
            existing = bucket.get(ext)
            if existing is None:
                bucket[ext] = entry
                continue
            previous = collisions.get((folded, ext))
            paths = (*previous.paths, entry) if previous is not None else (existing, entry)
            collisions[(folded, ext)] = NameCollision(base=base, folded=folded, extension=ext, paths=paths)
        self._indexes[base] = index
        self._collisions[base] = collisions
        self._unusable[base] = tuple(unusable)
        self._root_files[base] = tuple(root_files)
        return index

    def find_in_index(self, *, base: Path, name: str, extensions: Sequence[str]) -> Path | None:
        folded = UnitIdentity.of(name).key
        entries = self._get_base_index(base).get(folded)
        if not entries:
            return None
        for ext in extensions:
            path = entries.get(ext)
            if path is not None:
                if _regular_or_root_error(path, base=base, stats=self._stats):
                    return path
                continue
            # A higher-priority extension that appeared after the directory
            # snapshot must beat a lower-priority indexed candidate, so a warm
            # index and a cold lookup agree.
            candidate = base / f"{name}{ext}"
            if _regular_or_root_error(candidate, base=base, stats=self._stats):
                entries[ext] = candidate
                return candidate
        return None

    def collisions_for_base(self, base: Path, name: str) -> tuple[NameCollision, ...]:
        """Name collisions recorded for *name* in *base*, one per extension."""
        self._get_base_index(base)
        folded = UnitIdentity.of(name).key
        return tuple(
            collision
            for (folded_name, _ext), collision in sorted(self._collisions.get(base, {}).items())
            if folded_name == folded
        )

    def unusable_code_files(self, base: Path) -> tuple[Path, ...]:
        """Code files in *base* whose stems are not unit names, in name order.

        The resolver refuses such a name on every platform, so the file can
        never resolve as a unit. It is recorded here rather than raised, because
        the load reports it as a skipped file and carries on.
        """
        self._get_base_index(base)
        return self._unusable.get(base, ())

    def inventory(self) -> RootInventory:
        """Build a read-only inventory of every regular file under the roots.

        The listing is taken from the cached per-root directory snapshot built
        by the source index, so building an inventory never opens a file and
        never performs a second directory scan. Files appear in effective root
        order and by name within each root; name collisions recorded by the
        index are included in the same deterministic order. Roots are validated
        with the same rule a project load applies. A late file discovered by
        lookup before invalidation does not change an already built snapshot;
        the next scan after invalidation includes it and its collisions.
        """
        validate_roots(self._roots)
        files: list[InventoryFile] = []
        collisions: list[NameCollision] = []
        for base in self._roots:
            self._get_base_index(base)
            for path, metadata in self._root_files.get(base, ()):
                extension = path.suffix.lower()
                artifact_kind, family = classify_extension(extension)
                files.append(
                    InventoryFile(
                        root=base,
                        path=path,
                        name=path.name,
                        extension=extension,
                        artifact_kind=artifact_kind,
                        family=family,
                        unit_identity=UnitIdentity.of(path.stem),
                        unit_name_valid=is_unit_name(path.stem),
                        metadata=metadata,
                    )
                )
            base_collisions = self._collisions.get(base, {})
            for key in sorted(base_collisions):
                collisions.append(base_collisions[key])
        return RootInventory(roots=self._roots, files=tuple(files), collisions=tuple(collisions))

    def add(self, *, base: Path, name: str, path: Path) -> None:
        index = self._get_base_index(base)
        index.setdefault(UnitIdentity.of(name).key, {})[path.suffix.lower()] = path


def ordered_lookup_bases(roots: Sequence[Path]) -> tuple[Path, ...]:
    """The lookup path, in the caller's order, with each library present once.

    Earlier entries win. A repeated root is dropped, keeping its first position,
    so ``[A, B, A]`` searches ``A`` then ``B``. A root whose directory name
    matches an earlier root under the language name table is dropped as a
    whole, because the SattLine loading path holds one library per name: the
    first library of a given name is the only one the session can open. Its
    units are not merged with the shadowed root, so a later library contributes
    nothing, including units the earlier one does not define. A root with no
    directory name, such as a filesystem or drive root, is compared by path
    only.
    """
    ordered: list[Path] = []
    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    for resolved in (path for root in roots if (path := _resolved(root)) is not None):
        key = _lookup_path_key(resolved)
        if key in seen_paths:
            continue
        name = resolved.name
        if name:
            name_key = fold_identifier(name)
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
        seen_paths.add(key)
        ordered.append(resolved)
    return tuple(ordered)


def validate_roots(roots: Sequence[Path]) -> None:
    """Reject a configured root that is not a readable directory.

    A root that is a regular file, missing, or under a denied ancestor is an
    input problem about that root, not an empty root: ``Path.is_dir`` answers
    ``False`` for all three, so the message names the root and the failure
    happens before any target is resolved. Checking the effective roots keeps a
    shadowed root, which is not on the loading path, out of the question.
    """
    for root in ordered_lookup_bases(roots):
        try:
            is_directory = root.is_dir()
        except OSError as exc:
            # A denied ancestor makes stat fail; that is the same input problem
            # as a root that is not a directory, so name the root either way.
            raise ProjectLoadError(
                root.name or str(root),
                f"root is not a readable directory: {root} ({exc.strerror or exc})",
            ) from exc
        if is_directory:
            continue
        raise ProjectLoadError(
            root.name or str(root),
            f"root is not a readable directory: {root}",
        )


def parse_search_path(text: str, *, base: Path | None = None) -> tuple[Path, ...]:
    """Parse a comma-separated search path into an ordered tuple of roots.

    Entries are trimmed, empty entries are ignored, and ``\\`` is accepted as the
    separator the Windows-style path list uses. A relative entry is resolved
    under *base* when one is given, otherwise under the current directory. The
    result keeps the written order and drops duplicates; an empty path raises
    ``ValueError``.
    """
    roots: list[Path] = []
    for raw in text.split(","):
        entry = raw.strip()
        if not entry:
            continue
        if os.name != "nt" and ntpath.splitdrive(entry)[0]:
            raise ValueError(f"search path entry {entry!r} is a Windows path; use a POSIX path on this platform")
        path = Path(entry.replace("\\", "/"))
        if base is not None and not path.is_absolute():
            path = base / path
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as exc:
            # A symlink loop or another unresolvable entry is a bad search-path
            # argument, not an internal failure.
            raise ValueError(f"search path entry {entry!r} is not resolvable: {exc}") from exc
        try:
            # Python 3.13's resolve() returns the written path for an ELOOP
            # instead of raising, so stat the entry to catch that case. A missing
            # entry stays acceptable here; the loader reports it as a bad root.
            path.stat()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ValueError(f"search path entry {entry!r} is not resolvable: {exc}") from exc
        roots.append(resolved)
    if not roots:
        raise ValueError("search path has no entries")
    return ordered_lookup_bases(roots)


class ProjectLookup:
    """Resolves a program's artifacts across ordered roots.

    The mode selects candidate extensions; each artifact falls back per artifact
    (``.s`` → ``.x`` etc. in draft mode) and across roots in the caller's order.
    Path order dominates extension preference: earlier roots are scanned before
    any later root is considered. A root whose directory name repeats an earlier
    root is shadowed and never searched, because the loading path holds one
    library per name. An optional parser-owned ``FileLookupCache``
    short-circuits the ordered scan: a cached resolution is trusted only when
    its base is still a configured root, is still present in the current ordered
    bases, and the artifact still exists, and after confirming no
    higher-precedence base holds it. Misses fall through to the full ordered
    scan, which refreshes the cache.

    Only code bodies and dependency sidecars resolve through the ordered roots.
    Graphics and distribution companions are anchored to the body that owns
    them, so a root-ordered search for either is refused rather than answered
    with another unit's companion.
    """

    #: Artifact kinds that must never resolve through the ordered roots.
    _BODY_ANCHORED_KINDS = frozenset({ArtifactKind.GRAPHICS, ArtifactKind.DISTRIBUTION})

    def __init__(
        self,
        roots: Sequence[Path],
        mode: LoadMode,
        *,
        index: SourceIndex | None = None,
        cache: FileLookupCache | None = None,
        debug: Callable[[str], None] | None = None,
        strict: bool = True,
        stats: LoadStatsTracker | None = None,
    ) -> None:
        #: The effective roots. A later root with a name an earlier root already
        #: holds is shadowed and never searched.
        self._roots = ordered_lookup_bases(roots)
        #: The lookup path. It does not depend on the requester, so one lookup
        #: resolves every name in the same order.
        self._ordered = self._roots
        self._mode = mode
        #: Whether source selection rejects the other artifact family. Fallback
        #: policy is separate from the selected mode.
        self._strict = strict
        self._stats = LoadStatsTracker() if stats is None else stats
        self._index = index if index is not None else SourceIndex(self._roots, stats=self._stats)
        self._index.bind_stats(self._stats)
        self._cache = cache
        self._debug = debug

    @property
    def roots(self) -> tuple[Path, ...]:
        """The effective roots in lookup order."""
        return self._roots

    @property
    def mode(self) -> LoadMode:
        """The requested artifact mode."""
        return self._mode

    @property
    def index(self) -> SourceIndex:
        """The per-root source index shared by this lookup."""
        return self._index

    @property
    def cache(self) -> FileLookupCache | None:
        """The lookup cache handle attached to this lookup, when any."""
        return self._cache

    def inventory(self) -> RootInventory:
        """Return the read-only inventory of the effective roots."""
        validate_roots(self._roots)
        return self._index.inventory()

    def set_cache(self, cache: FileLookupCache | None) -> None:
        """Attach *cache* to this lookup for subsequent resolutions."""
        self._cache = cache

    @property
    def strict(self) -> bool:
        """Whether source selection rejects the other artifact family."""
        return self._strict

    def bind_stats(self, stats: LoadStatsTracker) -> None:
        """Route this lookup's next load activity to *stats*."""
        self._stats = stats
        self._index.bind_stats(stats)

    def invalidate(self) -> None:
        """Forget cached root directory listings after a workspace edit."""
        self._index.invalidate()

    def _dbg(self, message: str) -> None:
        if self._debug is not None:
            self._debug(message)

    @property
    def _cache_mode(self) -> str:
        """The cache key suffix, distinct for strict and two-way selection."""
        return self._mode.value if self._strict else f"{self._mode.value}:fallback"

    def _find_in_base(self, name: str, extensions: Sequence[str], base: Path, *, kind: str) -> Path | None:
        """Resolve ``name`` against a single base via its index, then a stat fallback."""
        if not is_unit_name(name):
            self._dbg(f"Refusing {kind} name {name!r}: a unit name may not carry a path")
            return None
        indexed = self._index.find_in_index(base=base, name=name, extensions=extensions)
        if indexed is not None and _regular_or_root_error(indexed, base=base, stats=self._stats):
            self._dbg(f"Using ordered lookup file: {indexed}")
            self._remember(kind, name, base, indexed.suffix.lower())
            return indexed
        for ext in extensions:
            candidate = base / f"{name}{ext}"
            # Only a regular file that resolves inside the base is an artifact:
            # a directory, a FIFO, or a symlink escaping the root must not
            # shadow a real body in a later root.
            if _regular_or_root_error(candidate, base=base, stats=self._stats):
                self._dbg(f"Using ordered lookup file: {candidate}")
                self._remember(kind, name, base, ext)
                self._index.add(base=base, name=name, path=candidate)
                return candidate
        return None

    def collisions_for(self, name: str, base: Path) -> tuple[NameCollision, ...]:
        """Files in *base* whose stems fold to *name*'s unit identity."""
        return self._index.collisions_for_base(base, name)

    def unusable_code_files(self) -> tuple[Path, ...]:
        """Code files in every effective root whose stems are not unit names.

        Each root is indexed once here, so the answer is complete regardless of
        which targets the caller asked for. A shadowed root contributes
        nothing, because it is not on the loading path.
        """
        files: list[Path] = []
        for base in self._roots:
            files.extend(self._index.unusable_code_files(base))
        return tuple(files)

    def _find_in_cached_base(
        self,
        kind: str,
        name: str,
        extensions: Sequence[str],
        *,
        ordered: Sequence[Path],
    ) -> tuple[Path, Path] | None:
        """Trust a cached resolution only when it still holds under current ordering.

        The cached base must be a configured root that is still present in the
        ordered bases, and no higher-precedence (earlier) base may hold the
        artifact. This preserves path precedence while skipping the scan of
        every base after the cached one. On any failure the entry is forgotten
        and the caller falls through to the full ordered scan.
        """
        if self._cache is None:
            return None
        cached = self._cache.get(kind, name, self._cache_mode)
        if not cached:
            return None
        base = Path(cached["base_dir"])
        if not cached["base_dir"] or not _is_allowed_base(self._roots, base):
            self._cache.forget(kind, name, self._cache_mode)
            return None
        # The position is matched lexically too, so a rejected or accepted
        # recorded base is never resolved: only the trusted ordered roots are.
        recorded = _lexical_path_key(base)
        position = next(
            (index for index, root in enumerate(ordered) if _names_configured_root(recorded, root)),
            None,
        )
        if position is None:
            self._cache.forget(kind, name, self._cache_mode)
            return None
        for outranking in ordered[:position]:
            found = self._find_in_base(name, extensions, outranking, kind=kind)
            if found is not None:
                return found, outranking
        # Extension *preference* wins over the extension recorded in the cache:
        # an artifact that appeared after the cache was written must not be
        # shadowed by the cached one, or a warm lookup would disagree with a cold
        # one. The name is resolved through the same case-insensitive
        # index the cold scan uses, because a literal path check would miss a
        # file whose case differs from the dependency spelling and silently
        # fall through to a coarser extension. A stale index only costs a full
        # ordered scan: the caller forgets the entry and rescans.
        found = self._index.find_in_index(base=base, name=name, extensions=extensions)
        if found is not None and _regular_or_root_error(found, base=base, stats=self._stats):
            self._dbg(f"Using cached {kind} file: {found}")
            self._remember(kind, name, base, found.suffix.lower())
            return found, base
        self._cache.forget(kind, name, self._cache_mode)
        return None

    def _remember(self, kind: str, name: str, base: Path, ext: str) -> None:
        if self._cache is not None and self._cache.set(kind, name, self._cache_mode, base, ext):
            self._stats.lookup_remembered += 1

    def _find_with_base(self, name: str, kind: ArtifactKind) -> tuple[Path, Path] | None:
        """Resolve ``name`` and return ``(path, resolving_base)``, or ``None``."""
        self._stats.lookup_queries += 1
        if kind in self._BODY_ANCHORED_KINDS:
            raise ValueError(
                f"{kind.value} companions are resolved beside the body that owns them, "
                f"not through the ordered roots; use the companion resolver for the body"
            )
        extensions = candidate_extensions(kind, self._mode, strict=self._strict)
        kind_value = kind.value
        cached = self._find_in_cached_base(kind_value, name, extensions, ordered=self._ordered)
        if cached is not None:
            return cached
        for base in self._ordered:
            found = self._find_in_base(name, extensions, base, kind=kind_value)
            if found is not None:
                return found, base
        self._dbg(f"No {kind_value} file found for {name!r} in mode={self._mode.value}")
        return None

    def find(self, name: str, kind: ArtifactKind) -> Path | None:
        """Resolve ``name`` of ``kind`` across the ordered roots, or ``None``.

        The cache is consulted first (when present) so a stable layout skips the
        ordered scan entirely; only on a miss is the full ordered scan run, and
        every successful resolution refreshes the cache.

        Raises ``ValueError`` for a graphics or distribution companion, which has
        no root-ordered meaning.
        """
        result = self._find_with_base(name, kind)
        return None if result is None else result[0]

    def find_code(self, name: str) -> Path | None:
        return self.find(name, ArtifactKind.CODE)

    def find_code_with_base(self, name: str) -> tuple[Path, Path] | None:
        """Resolve a code file and the root directory that resolved it."""
        return self._find_with_base(name, ArtifactKind.CODE)

    def find_deps_beside(self, code_path: Path, name: str) -> Path | None:
        """Resolve the dependency sidecar at the selected body's own prefix.

        A SattLine library is a body plus a sidecar at *one* prefix.
        Resolving the sidecar through the whole ordered root list can pair a
        body with an unrelated library's sidecar, so the body prefix decides.
        :meth:`find_deps` keeps the ordered-root search for a caller that wants
        it.

        The body's own suffix selects the artifact family, so a ``.s`` body
        looks only for ``.l`` and an ``.x`` body only for ``.z``. A sidecar from
        the other family is never paired. A name that carries a path separator
        or a parent reference is refused rather than resolved beside the body.
        """
        self._stats.lookup_queries += 1
        if not is_unit_name(name):
            self._dbg(f"Refusing deps name {name!r}: a unit name may not carry a path")
            return None
        extensions = deps_extensions_for_code(code_path.suffix, self._mode)
        return self._find_in_base(name, extensions, code_path.parent, kind=ArtifactKind.DEPS.value)

    def find_deps(self, name: str) -> Path | None:
        return self.find(name, ArtifactKind.DEPS)


__all__ = [
    "NameCollision",
    "ProjectLookup",
    "SourceIndex",
    "is_unit_name",
    "ordered_lookup_bases",
    "parse_search_path",
    "validate_roots",
]
