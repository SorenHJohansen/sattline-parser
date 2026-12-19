"""Source decoding and the parse pipeline (below the public façade).

This module owns the Lark parser cache and the source-to-``BasePicture``
pipeline. It deliberately imports neither :mod:`sattline_parser.api` nor
:mod:`sattline_parser.project` so both can build on it: the project layer
loads files through it, and the public ``api`` façade re-exports it.
"""

from __future__ import annotations

import getpass
import os
import stat
import sys
import time
from collections.abc import Callable, Collection, Generator
from contextlib import contextmanager, suppress
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir
from typing import BinaryIO, NoReturn, Protocol, cast

import regex as _regex
from lark import Lark, Token, Tree
from lark import __version__ as lark_version
from lark.exceptions import UnexpectedInput, VisitError

from sattline_parser.models._reflection import (
    dataclass_field_items,
    dataclass_field_value,
    is_dataclass_instance,
    is_immutable_leaf,
)
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.walk import MODULE_AGGREGATE_FIELDS, has_module_sections
from sattline_parser.source_document import (
    SourceDocument,
    mark_remapped,
    remap_parse_error,
    remap_tree_to_original,
)
from sattline_parser.transformer.sl_transformer import SLTransformer

from .__version__ import __version__
from ._cache_security import windows_ancestor_is_private, windows_directory_is_private
from .errors import (
    SourceTooDeepError,
)
from .errors import (
    log_parser_failure as _log_parser_failure,
)
from .grammar.resolved import grammar_fingerprint
from .grammar.resolved import resolved_grammar as _resolved_grammar
from .grammar.sattline_lexer import SattLineLexer, compact_provenance
from .preprocessing import is_coded, is_compressed, preprocess_source
from .preprocessing.coded import decode_coded_stream
from .preprocessing.compressed import closed_comment_spans

_CACHE_DIR_MODE = 0o700
_CACHE_DIR_NAME = "sattline-parser"
_LARK_STAGING_SUFFIX = ".tmp"

#: Maximum number of structural levels accepted from one source.
#:
#: ``walk`` is iterative, but validation type inference, the formatter,
#: dataclass ``repr``/``eq`` and the pickle-based AST cache still recurse.
#: The check follows every dataclass field, container, and raw grammar tree,
#: so property payloads such as interactor tails are covered too. A 256-level
#: structure keeps the recursive consumers inside CPython's default recursion
#: limit while staying far above any hand-written SattLine expression.
MAX_SOURCE_DEPTH = 256


#: Values that a recursive consumer never descends into.
_ATOMIC_TYPES = (bool, int, float, str, bytes)


def _first_too_deep_structure(root: object, limit: int) -> object | None:
    """Return the first value deeper than *limit*, or ``None``.

    The traversal is iterative, so the check itself cannot raise
    ``RecursionError``. It stops at the first offending value: the exact depth
    beyond the limit and the rest of the structure do not change the
    diagnostic. Children are pushed in reverse so the offending value reported
    is the first one in source order, and ``seen`` bounds the work on a value
    reachable by more than one path.
    """
    stack: list[tuple[object, int]] = [(root, 1)]
    seen: dict[int, int] = {}
    atomic = _ATOMIC_TYPES
    while stack:
        current, depth = stack.pop()
        if depth > limit:
            return current
        identity = id(current)
        if seen.get(identity, 0) >= depth:
            continue
        seen[identity] = depth

        if is_dataclass_instance(current) and not isinstance(current, Tree):
            use_sections = has_module_sections(current)
            if not use_sections:
                for _name, child in reversed(dataclass_field_items(current)):
                    if child is not None and not isinstance(child, atomic) and not is_immutable_leaf(child):
                        stack.append((child, depth + 1))
                continue
            sections_emitted = False
            children: list[object] = []
            for name, child in dataclass_field_items(current):
                if name in MODULE_AGGREGATE_FIELDS:
                    if not sections_emitted:
                        sections_emitted = True
                        children.append(dataclass_field_value(current, "sections"))
                    continue
                if name == "sections":
                    continue
                if child is not None and not isinstance(child, atomic) and not is_immutable_leaf(child):
                    children.append(child)
            for child in reversed(children):
                stack.append((child, depth + 1))
            continue

        if isinstance(current, Tree):
            children: list[object] = list(cast("Tree[object]", current).children)
        elif isinstance(current, dict):
            children = list(cast("dict[object, object]", current).values())
        elif isinstance(current, (list, tuple, set, frozenset)):
            children = list(cast("Collection[object]", current))
        else:
            continue

        for child in reversed(children):
            if child is not None and not isinstance(child, atomic):
                stack.append((child, depth + 1))
    return None


def _dataclass_field(value: object, name: str) -> object | None:
    """One named dataclass field as ``object``, or ``None`` when absent."""
    if not is_dataclass_instance(value):
        return None
    try:
        return dataclass_field_value(value, name)
    except AttributeError:
        return None


def _source_too_deep_error(node: object | None = None) -> SourceTooDeepError:
    """Build the clean parse failure for an over-deep structure."""
    line: int | None = None
    column: int | None = None
    pos_in_stream: int | None = None
    if node is not None:
        span = _dataclass_field(node, "span")
        line_value = _dataclass_field(span, "line")
        column_value = _dataclass_field(span, "column")
        start_value = _dataclass_field(span, "start")
        if isinstance(line_value, int):
            line = line_value
        if isinstance(column_value, int):
            column = column_value
        if isinstance(start_value, int):
            pos_in_stream = start_value
    error = SourceTooDeepError(
        MAX_SOURCE_DEPTH,
        line=line,
        column=column,
        pos_in_stream=pos_in_stream,
    )
    if pos_in_stream is not None:
        # AST spans are already in original coordinates; remapping again would
        # shift a second time.
        mark_remapped(error)
    return error


# ``os.getuid`` is POSIX-only. Resolving it once keeps the platform probe out of
# the hot path and lets the tests drive both cases on any platform. Windows has
# no POSIX owner check at all, so it is dispatched to the security-descriptor
# reader instead; the flag is resolved once for the same reason.
_getuid: Callable[[], int] | None = vars(os).get("getuid")
_IS_WINDOWS = os.name == "nt"


def _cache_owner_token() -> str:
    """A per-user token for the cache directory name."""
    if _getuid is None:
        return getpass.getuser()
    return str(_getuid())


def _ancestor_is_private(info: os.stat_result) -> bool:
    """Whether one ancestor directory cannot be changed by another user.

    A cache level is only as private as the directories above it: whoever can
    write a parent can rename the whole cache tree and put a forged copy in its
    place. This user's own directory (no group or world write bit) and a
    root-owned directory (no group or world write bit) both qualify. A
    root-owned sticky directory qualifies too, because another user cannot
    rename or delete an entry they do not own there, which is what makes a
    shared temporary root usable without making it a place to plant a cache.

    A group-writable directory owned by this user is refused even though it
    belongs to this user: another member of the group can replace the tree.
    """
    uid = _getuid
    if uid is None:
        return False
    if info.st_uid not in (uid(), 0):
        return False
    if not info.st_mode & 0o022:
        return True
    return info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)


def _ancestor_chain_is_private(path: Path) -> bool:
    """Whether every directory above *path* is private enough to hold it.

    The walk stops at the filesystem root, so a cache root whose parent chain
    cannot be proven private is refused rather than trusted. The path is
    resolved first, so a symlinked system ancestor is evaluated through the
    real directory it names instead of being rejected as a non-directory
    ``lstat``.
    """
    try:
        canonical = path.expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    current = canonical.parent
    while True:
        if _IS_WINDOWS:
            if not windows_ancestor_is_private(current):
                return False
        else:
            try:
                info = current.lstat()
            except OSError:
                return False
            if not stat.S_ISDIR(info.st_mode) or not _ancestor_is_private(info):
                return False
        parent = current.parent
        if parent == current:
            return True
        current = parent


def _private_directory(path: Path, *, create: bool = True) -> Path | None:
    """Create or validate one cache directory level as private.

    ``lstat`` is deliberate: a symlink is never followed, so a planted link
    cannot redirect a cache write into a directory this user did not create. A
    level that exists with the wrong owner or a mode other than ``0700``
    disables the cache (fail closed) instead of tightening a path this process
    may not own. A platform with no privacy check at all is refused rather than
    trusted. ``create=False`` is the read-only form: the directory must already
    exist and is never created or tightened.
    """
    if create:
        try:
            path.mkdir(mode=_CACHE_DIR_MODE)
        except FileExistsError:
            pass
        except OSError:
            return None
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return None
    if _IS_WINDOWS:
        # Windows reports ``0o777`` for every directory and only toggles the
        # read-only attribute through ``chmod``, so the owner and DACL are the
        # only real check: mode bits say nothing there.
        return path if windows_directory_is_private(path) else None
    if _getuid is None:
        # No POSIX owner check exists on this platform, so privacy cannot be
        # established. The cache is an optimisation and is disabled instead.
        return None
    if info.st_uid != _getuid():
        return None
    if (info.st_mode & 0o777) != _CACHE_DIR_MODE:
        return None
    return path


def private_cache_dir(path: Path, *, create: bool = True) -> Path | None:
    """Create ``path`` as a private directory, or return ``None``.

    The path is normalised once at this boundary (``expanduser().resolve()``),
    so relative paths, ``..``, ``~``, and symlinked system ancestors are
    evaluated against one canonical location. A symlink
    at the cache level itself is refused; a symlinked ancestor is accepted only
    when the canonical directory it names is private. The resolved path is what
    is created, validated, and returned, so every later operation uses the same
    stable location even if the working directory changes or a link is swapped.

    The final directory is created ``0700`` and reused only when it is a real
    directory owned by this user with mode ``0700``. Anything else (a loose
    directory, a read-only temp directory, a symlink, a directory planted by
    another user, a failed security-descriptor read) disables the cache instead
    of following or tightening a path this process does not own.

    Every directory above the level is checked too: whoever can write a parent
    can rename the whole cache tree and replace it, so a root under a
    group-writable or foreign-owned parent is refused even when the leaf itself
    looks private. A root-owned sticky parent such as the shared temporary
    directory is accepted, because another user cannot rename an entry they do
    not own there. All ancestor checks run before the leaf is created or
    validated, so a refused location is never mutated.

    ``create=False`` is for a reader such as a worker process: the directory
    must already exist and be private, and this call never creates or changes
    it.
    """
    try:
        expanded = Path(path).expanduser()
        try:
            leaf_info = expanded.lstat()
        except OSError:
            leaf_info = None
        if leaf_info is not None and stat.S_ISLNK(leaf_info.st_mode):
            return None
        canonical = expanded.resolve()
    except (OSError, RuntimeError):
        return None
    if create:
        missing: list[Path] = []
        ancestor = canonical.parent
        while True:
            try:
                info = ancestor.lstat()
            except FileNotFoundError:
                missing.append(ancestor)
                parent = ancestor.parent
                if parent == ancestor:
                    return None
                ancestor = parent
                continue
            except OSError:
                return None
            if not stat.S_ISDIR(info.st_mode):
                return None
            break
        if not _ancestor_chain_is_private(ancestor / canonical.name):
            return None
        for directory in reversed(missing):
            try:
                directory.mkdir(mode=_CACHE_DIR_MODE)
            except FileExistsError:
                pass
            except OSError:
                return None
            if _private_directory(directory, create=False) is None:
                return None
    if not _ancestor_chain_is_private(canonical):
        return None
    validated = _private_directory(canonical, create=create)
    if validated is None:
        return None
    return validated


def _parser_cache_dir() -> Path | None:
    """The per-user Lark cache directory, or ``None`` when it cannot be private.

    Lark's parser cache is a pickle, so it must not live in a directory another
    user of the machine can write to. Both levels are checked: the per-user
    directory has a predictable name under a shared temporary directory, which
    is exactly what another user can pre-create, and owning that parent would
    let them replace the ``lark-cache`` entry after it passed its own check.
    :func:`private_cache_dir` adds the ancestor walk, so a temporary root that
    only this user can change is required as well.
    """
    root = Path(gettempdir()) / f"{_CACHE_DIR_NAME}-{_cache_owner_token()}"
    secure_root = private_cache_dir(root)
    if secure_root is None:
        return None
    return private_cache_dir(secure_root / "lark-cache")


class _ParserProtocol(Protocol):
    """The slice of Lark's parser interface the pipeline calls."""

    def parse(self, text: str) -> Tree[Token]: ...


class _LarkCacheWriter(Protocol):
    """The Lark ``save`` method with a typed stream argument."""

    save: Callable[[BinaryIO], None]


class _LarkCacheLoader(Protocol):
    """The Lark ``load`` entry point with a typed stream argument."""

    load: Callable[[BinaryIO], Lark]


class _LexerScannerSource(Protocol):
    """One Lark basic lexer whose ``scanner`` property builds the matcher."""

    @property
    def scanner(self) -> object: ...


#: Files whose behaviour shapes the compiled parser. Their contents are folded
#: into the cache identity so a lexer fix, a decoder change, or a grammar
#: constant edit invalidates an old pickle even without a version bump.
_PARSER_KERNEL_FILES = (
    Path(__file__),
    Path(__file__).with_name("preprocessing") / "compressed.py",
    Path(__file__).with_name("preprocessing") / "coded.py",
    Path(__file__).with_name("grammar") / "resolved.py",
    Path(__file__).with_name("grammar") / "sattline_lexer.py",
    Path(__file__).with_name("grammar") / "constants.py",
    Path(__file__).with_name("grammar") / "keywords.py",
)

#: Fixed parser options saved with the cache header. Whenever these change, the
#: cache key changes too.
_PARSER_OPTIONS = "parser=lalr;lexer=contextual;regex=True;cache_grammar=True"


@lru_cache(maxsize=1)
def _parser_kernel_fingerprint() -> str:
    """A compact digest of the parser kernel files, read once per process."""
    digest = sha256()
    for path in _PARSER_KERNEL_FILES:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()


def _parser_cache_digest(*, start: str, propagate_positions: bool) -> str:
    """The identity digest shared by the cache file name and its header."""
    digest = sha256()
    digest.update(f"version={__version__}\n".encode())
    digest.update(f"kernel={_parser_kernel_fingerprint()}\n".encode("ascii"))
    digest.update(f"grammar={grammar_fingerprint()}\n".encode("ascii"))
    digest.update(f"lark={lark_version}\n".encode())
    digest.update(f"regex={_regex.__version__}\n".encode())
    digest.update(f"python={sys.version_info[0]}.{sys.version_info[1]}\n".encode("ascii"))
    digest.update(f"start={start}\n".encode())
    digest.update(f"propagate_positions={propagate_positions}\n".encode("ascii"))
    digest.update(f"options={_PARSER_OPTIONS}\n".encode("ascii"))
    return digest.hexdigest()


def _parser_cache_path(
    *,
    start: str,
    propagate_positions: bool,
) -> str | None:
    """The cache file for this grammar and parser shape, or ``None`` if disabled."""
    directory = _parser_cache_dir()
    if directory is None:
        return None
    cache_key = _parser_cache_digest(start=start, propagate_positions=propagate_positions)
    return str(directory / f"{cache_key}.lark")


def _lark_staging_path(cache_path: Path) -> Path:
    """A unique sibling path the cache is built in before it is published."""
    return cache_path.with_name(f"{cache_path.name}.{os.getpid()}.{os.urandom(8).hex()}{_LARK_STAGING_SUFFIX}")


def _discard(path: Path) -> None:
    with suppress(OSError):
        path.unlink()


_LARK_CACHE_MAGIC = b"SATTLINE-LARK-CACHE-V1 "

#: A staging file younger than this may belong to a running writer, so a
#: cleanup pass leaves it alone.
_LARK_STAGING_MAX_AGE_SECONDS = 3600.0


def _lark_cache_header(*, start: str, propagate_positions: bool) -> bytes:
    """The header line that identifies the parser a cache file holds.

    The file name already isolates the package, parser kernel, grammar, parser
    options, Lark and regex versions, and interpreter version. The header
    repeats the same identity digest inside the file, so a file copied to the
    wrong name, written by an older format, or cut short is discarded instead
    of loaded.
    """
    digest = _parser_cache_digest(start=start, propagate_positions=propagate_positions)
    return _LARK_CACHE_MAGIC + digest.encode("ascii") + b"\n"


def _load_cached_lark_parser(
    cache_path: Path,
    *,
    start: str,
    propagate_positions: bool,
) -> Lark | None:
    """Load the saved parser, or return ``None`` when the file is unusable.

    Every failure is a cold cache: a truncated header, a partial pickle from an
    interrupted writer, an incompatible saved shape, or a file an older format
    wrote. The caller rebuilds and publishes a complete file, so a bad cache
    costs one rebuild and never a failed parse.
    """
    expected = _lark_cache_header(start=start, propagate_positions=propagate_positions)
    try:
        with cache_path.open("rb") as handle:
            # Read exactly one bounded header line; an unbounded ``readline``
            # would allocate whatever length a hostile file puts before a newline.
            if handle.read(len(expected)) != expected:
                return None
            # ``Lark.load`` restores the parser and the options the writer
            # saved, including the contextual-lexer plugin.
            loader = cast(_LarkCacheLoader, Lark)
            return loader.load(handle)
    except Exception:  # noqa: BLE001 - any unusable cache file is a miss
        return None


def _publish_lark_parser(cache_path: Path, parser: Lark, *, start: str, propagate_positions: bool) -> None:
    """Serialize *parser* to a staging file and publish it atomically.

    The cache file is an unsigned pickle in a directory whose privacy is the
    security boundary; a reader never trusts its contents beyond what
    ``Lark.load`` deserializes. Publishing through ``os.replace`` means a reader
    in another process sees either the previous complete file or the new
    complete file, never a partial pickle.
    """
    staging = _lark_staging_path(cache_path)
    try:
        with staging.open("wb") as handle:
            handle.write(_lark_cache_header(start=start, propagate_positions=propagate_positions))
            writer = cast(_LarkCacheWriter, parser)
            writer.save(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, cache_path)
    except Exception:  # noqa: BLE001 - a cache write failure must not fail a parse
        return
    finally:
        _discard(staging)


def _prune_lark_staging_files(directory: Path) -> None:
    """Remove abandoned staging siblings older than the writer grace period."""
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    cutoff = time.time() - _LARK_STAGING_MAX_AGE_SECONDS
    for entry in entries:
        if not entry.name.endswith(_LARK_STAGING_SUFFIX):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_mtime > cutoff:
                continue
            os.unlink(entry.path)
        except OSError:
            continue


def _warm_lark_lexers(parser: Lark) -> None:
    """Force every contextual lexer configuration's adaptive scanner to build.

    This is an explicit helper for tests and callers that want every adaptive
    scanner object ready before a fork. ``warm_default_parser`` prepares only
    the parser itself, so workers compile scanner patterns lazily on first use
    and do not pay for configurations their tasks never reach. Failures are
    ignored: an unusual parser shape still parses normally.
    """
    frontend = getattr(parser, "parser", None)
    lexer = getattr(frontend, "lexer", None)
    if lexer is None:
        return
    seen: set[int] = set()
    candidates: list[object] = []
    lexers = getattr(lexer, "lexers", None)
    if isinstance(lexers, dict):
        lexer_map = cast(dict[object, object], lexers)
        candidates.extend(lexer_map.values())
    for attribute in ("root_lexer", "_comment_lexer"):
        candidate = getattr(lexer, attribute, None)
        if candidate is not None:
            candidates.append(candidate)
    for basic in candidates:
        identity = id(basic)
        if identity in seen:
            continue
        seen.add(identity)
        with suppress(Exception):
            _ = cast(_LexerScannerSource, basic).scanner


def _build_cached_lark_parser(cache_path: str, *, start: str, propagate_positions: bool) -> Lark:
    """Load the saved parser when it is usable, otherwise build and publish one."""
    shared = Path(cache_path)
    _prune_lark_staging_files(shared.parent)
    cached = _load_cached_lark_parser(shared, start=start, propagate_positions=propagate_positions)
    if cached is not None:
        return cached
    parser = _make_lark_parser(
        cache=None,
        start=start,
        propagate_positions=propagate_positions,
    )
    _publish_lark_parser(shared, parser, start=start, propagate_positions=propagate_positions)
    return parser


def _make_lark_parser(*, cache: str | None, start: str, propagate_positions: bool) -> Lark:
    return Lark(
        _resolved_grammar(),
        start=start,
        parser="lalr",
        lexer="contextual",
        propagate_positions=propagate_positions,
        regex=True,
        cache=cache,
        # Lark rejects cache_grammar when no cache path is available.
        cache_grammar=cache is not None,
        # Lark's contextual-lexer plugin hook is private. The `<1.4` pin plus the
        # "Lark Compatibility" CI job that builds against the newest 1.3.x is what
        # keeps that dependency explicit instead of silently drifting.
        _plugins={"ContextualLexer": SattLineLexer},
    )


def build_lark_parser(
    *,
    start: str = "start",
    propagate_positions: bool = True,
) -> Lark:
    """Load and compile the single authoritative SattLine grammar.

    Every build uses :func:`_resolved_grammar` (comments legal exactly where
    ``sattline.lark`` places them) and the :class:`SattLineLexer` (structural,
    context-aware ``(* ... *)`` comment handling). The on-disk parser cache is
    read directly and written through a staging file published with
    ``os.replace``, so a reader in another process never sees a partial pickle;
    an unusable file is discarded and rebuilt.
    """
    cache_path = _parser_cache_path(start=start, propagate_positions=propagate_positions)
    if cache_path is None:
        parser = _make_lark_parser(
            cache=None,
            start=start,
            propagate_positions=propagate_positions,
        )
    else:
        parser = _build_cached_lark_parser(cache_path, start=start, propagate_positions=propagate_positions)
    return parser


def create_parser() -> Lark:
    """Load and compile the SattLine grammar."""
    return build_lark_parser()


@lru_cache(maxsize=1)
def _default_parser() -> Lark:
    return create_parser()


def warm_default_parser() -> None:
    """Prepare the shared parser for worker processes.

    Only the compiled grammar is shared eagerly. Scanner patterns compile
    lazily on first use, so a forked worker inherits the parser without paying
    for every lexer state, and a spawn or forkserver worker compiles only the
    states its own tasks reach.
    """
    try:
        _default_parser()
    except Exception:  # noqa: BLE001 - warming is an optimisation, never a load failure
        return


def _decode_compressed_source(
    src: str,
    *,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
) -> str:
    """Decode compressed *src*, returning the decoded text (no provenance).

    ``parse_source_text`` uses :func:`preprocess_source` instead so that
    original-source provenance is preserved; this helper exists for
    :func:`load_source_text` callers that only need the decoded text.
    """
    if not is_compressed(src):
        return src
    if debug is not None:
        debug("Compressed format detected; decoding before parsing")
    try:
        return preprocess_source(src).normalized_text
    except Exception as exc:
        if log_failures:
            _log_parser_failure(stage="decode", exc=exc, source_text=src, source_path=source_path)
        raise


def _decode_coded_file_bytes(
    raw_bytes: bytes,
    *,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
) -> str:
    """Decode the binary framing of a coded SattLine file (no provenance)."""
    if not is_coded(raw_bytes):
        raise ValueError("not a coded stream")
    if debug is not None:
        debug("Coded format detected; decoding binary stream")
    try:
        return decode_coded_stream(raw_bytes)
    except Exception as exc:
        if log_failures:
            _log_parser_failure(stage="decode", exc=exc, source_path=source_path)
        raise


#: The UTF-8 byte-order mark, as bytes. Some editors write it in front of an
#: otherwise Windows-1252 file.
_UTF8_BOM = b"\xef\xbb\xbf"


def _strip_utf8_bom(raw: bytes) -> bytes:
    """Return *raw* without a leading UTF-8 byte-order mark."""
    return raw[len(_UTF8_BOM) :] if raw.startswith(_UTF8_BOM) else raw


def read_text_cp1252(path: Path) -> str:
    """Read a SattLine source file as **Windows-1252** (cp1252) text.

    Windows-1252 is the only encoding the real SattLine parser accepts, so this
    is a strict decode with **no encoding fallback**: a file whose bytes are
    not valid Windows-1252 (the undefined bytes ``0x81 0x8D 0x8F 0x90 0x9D``)
    raises :class:`UnicodeDecodeError` rather than being silently re-read as
    utf-8 or latin-1, which would decode a mis-encoded file into plausible but
    wrong text instead of reporting the problem.

    Reads in binary mode to preserve original line endings (CRLF). Python's
    ``path.read_text()`` performs universal newline translation which would
    silently convert CRLF to LF. A leading UTF-8 byte-order mark is removed
    first: no SattLine source starts with one, and decoding it as cp1252 would
    turn it into three characters the grammar rejects.
    """
    return _strip_utf8_bom(path.read_bytes()).decode("cp1252")


_UNDEFINED_LOW = "\udc80"
_UNDEFINED_HIGH = "\udcff"


def _decode_cp1252_comments_tolerant(raw: bytes) -> str:
    """Decode Windows-1252, tolerating undefined bytes **inside comments only**.

    The byte ``0x81`` is undefined in Windows-1252, yet a file is accepted when
    that byte sits inside a ``(* ... *)`` comment. So an undefined byte in a
    comment body is legal and must not fail the decode. Inside a comment body such a byte decodes to
    ``U+FFFD``; there is no encoding that maps it to a real character.

    Everywhere else the decode stays strict, and nothing is ever re-read as utf-8
    or latin-1. The scan reuses :func:`closed_comment_spans`, so it follows the
    same lexical rules as the rest of the pipeline: comment bodies nest, and a
    ``(*`` or ``*)`` inside a string literal is text, not a delimiter. A nested
    comment whose outer ``*)`` is missing is not closed, so it does not shield a
    byte either.

    An unterminated comment or string is not tolerated: there is no reliable
    boundary for it, so the strict decode error survives.
    """
    # surrogateescape never fails and maps one byte to one character, so a lone
    # surrogate marks exactly one undefined byte and keeps offsets aligned.
    text = raw.decode("cp1252", errors="surrogateescape")
    if not any(_UNDEFINED_LOW <= character <= _UNDEFINED_HIGH for character in text):
        return text

    comment_spans = closed_comment_spans(text)
    characters = list(text)
    span_index = 0
    for index, character in enumerate(characters):
        if not (_UNDEFINED_LOW <= character <= _UNDEFINED_HIGH):
            continue
        while span_index < len(comment_spans) and comment_spans[span_index][1] <= index:
            span_index += 1
        if span_index >= len(comment_spans) or comment_spans[span_index][0] > index:
            raise UnicodeDecodeError("cp1252", raw, index, index + 1, "character maps to <undefined>")
        characters[index] = "\ufffd"
    return "".join(characters)


def _decode_bytes_for_parse(raw: bytes) -> str:
    """Decode source bytes for the parse path, allowing undefined comment bytes."""
    raw = _strip_utf8_bom(raw)
    try:
        return raw.decode("cp1252")
    except UnicodeDecodeError:
        return _decode_cp1252_comments_tolerant(raw)


def _decode_source_bytes_for_parse(path: Path) -> str:
    """Read one source file and decode it for the parse path.

    The parse pipeline itself reads the bytes once and calls
    :func:`_decode_bytes_for_parse`, so classification and decoding share a
    snapshot. This read-and-decode form is a test helper for a caller that holds
    a path; it is not part of the parse path.
    """
    return _decode_bytes_for_parse(path.read_bytes())


#: Direct test entry points, referenced so they stay visible to static
#: analysis while remaining outside the production paths.
_TEST_HOOKS = (_decode_source_bytes_for_parse, _warm_lark_lexers)


def decode_source_bytes(
    raw_bytes: bytes,
    *,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
) -> str:
    """Decode raw source bytes into the text :func:`parse_source_text` expects.

    Byte-coded streams (the binary ``\\x80 3.1`` framing some ``.x`` files
    carry) are decoded first. Everything else is returned as written,
    including marker-compressed text, so provenance spans keep pointing into
    the original source. Undefined Windows-1252 bytes are tolerated inside
    comments only. A leading UTF-8 byte-order mark is removed before the decode.
    """
    raw_bytes = _strip_utf8_bom(raw_bytes)
    if is_coded(raw_bytes):
        return _decode_coded_file_bytes(raw_bytes, debug=debug, source_path=source_path, log_failures=log_failures)
    return _decode_bytes_for_parse(raw_bytes)


def source_text_for_parse(
    code_path: Path,
    *,
    debug: Callable[[str], None] | None = None,
    log_failures: bool = True,
) -> str:
    """Read a source file into the text :func:`parse_source_file` parses.

    Handles the three on-disk flavors the editor produces: byte-coded streams,
    marker-compressed text and plain Windows-1252 text.
    """
    source_path = Path(code_path)
    return decode_source_bytes(
        source_path.read_bytes(),
        debug=debug,
        source_path=source_path,
        log_failures=log_failures,
    )


def load_source_text(
    code_path: Path,
    *,
    debug: Callable[[str], None] | None = None,
) -> str:
    """Read a source file and return the decoded plain text.

    This is the read-then-decode helper for callers that want the final text
    rather than a parse result: byte-coded streams and marker-compressed text
    both come back decoded, and undefined Windows-1252 bytes are tolerated
    inside comments. The file is read once, so the coded/compressed
    classification and the decoded bytes come from the same snapshot.
    :func:`source_text_for_parse` differs on purpose: it leaves
    marker-compressed text as written so provenance spans keep pointing into
    the original source.
    """
    source_path = Path(code_path)
    if debug is not None:
        debug(f"Parsing file: {source_path}")

    # The byte-order mark is removed before classification, exactly as
    # ``decode_source_bytes`` does. Otherwise three cp1252 characters would hide
    # the coded-stream header and the stream would decode as garbage.
    raw_bytes = _strip_utf8_bom(source_path.read_bytes())
    if is_coded(raw_bytes):
        src = _decode_coded_file_bytes(raw_bytes, debug=debug, source_path=source_path)
    else:
        src = _decode_bytes_for_parse(raw_bytes)
    # A coded stream can still hold marker-compressed text, so the coded and
    # plain branches share the marker expansion before the text is returned.
    return _decode_compressed_source(src, debug=debug, source_path=source_path)


def _recursion_cause(exc: Exception) -> RecursionError | None:
    """Return the recursion overflow behind *exc*, including a Lark wrapper."""
    if isinstance(exc, RecursionError):
        return exc
    if isinstance(exc, VisitError) and isinstance(exc.orig_exc, RecursionError):
        return exc.orig_exc
    return None


def _raise_source_too_deep(
    stage: str,
    exc: RecursionError,
    *,
    src: str,
    source_path: Path | None,
    log_failures: bool,
) -> NoReturn:
    """Convert a recursive-stage overflow into the ordinary nesting failure."""
    deep_error = _source_too_deep_error()
    if log_failures:
        _log_parser_failure(stage=stage, exc=deep_error, source_text=src, source_path=source_path)
    raise deep_error from exc


def _transform_tree(transformer: SLTransformer, tree: Tree[Token]) -> object:
    """Transform *tree*, reporting a transformer rejection as its own error.

    Lark wraps every exception raised inside a rule callback in
    :class:`~lark.exceptions.VisitError`, which is neither a ``ValueError`` nor
    an ``UnexpectedInput`` and would therefore escape as a parser crash. A
    rejection of the source, such as a duplicate singular clause or a second
    module block, is a statement about the source, so the original exception is
    re-raised from the wrapper and the rest of the pipeline classifies it as a
    parse failure. A ``RuntimeError`` stays wrapped: it marks a parser defect,
    and a defect must surface as a traceback instead of being reported as a
    broken source.
    """
    try:
        return transformer.transform(tree)
    except VisitError as exc:
        original = exc.orig_exc
        if isinstance(original, (ValueError, UnexpectedInput)):
            raise original from exc
        raise


@contextmanager
def _stage(
    stage: str,
    *,
    src: str,
    source_path: Path | None,
    log_failures: bool,
    source_document: SourceDocument | None = None,
    remap: Callable[[Exception], None] | None = None,
) -> Generator[None, None, None]:
    """Run one parse stage, mapping recursion and logging failures."""
    try:
        yield
    except Exception as exc:
        recursion = _recursion_cause(exc)
        if recursion is not None:
            _raise_source_too_deep(stage, recursion, src=src, source_path=source_path, log_failures=log_failures)
        if remap is not None:
            remap(exc)
        if log_failures:
            _log_parser_failure(
                stage=stage,
                exc=exc,
                source_text=src,
                source_path=source_path,
                source_document=source_document,
            )
        raise


def _reject_too_deep_structure(
    root: BasePicture,
    *,
    src: str,
    source_path: Path | None,
    log_failures: bool,
) -> None:
    """Raise :class:`SourceTooDeepError` when *root* exceeds the depth limit."""
    too_deep = _first_too_deep_structure(root, MAX_SOURCE_DEPTH)
    if too_deep is None:
        return
    deep_error = _source_too_deep_error(too_deep)
    if log_failures:
        _log_parser_failure(stage="depth", exc=deep_error, source_text=src, source_path=source_path)
    raise deep_error


def parse_source_text(
    src: str,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
) -> BasePicture:
    """Parse SattLine source text and transform it into a :class:`BasePicture`.

    The pipeline is preprocess, parse, remap, transform:

    * ``src`` is preprocessed first. A marker-compressed source is decoded into
      normalized text while the original text is kept for provenance.
    * The parse tree is produced from the normalized text. Parse errors are
      remapped from normalized coordinates back to the original source before
      they propagate, so ``line``/``column`` describe what the caller wrote.
    * When the source was decoded, AST positions are rewritten to original
      coordinates, so spans always point into ``src`` as given.
    * The tree is handed to an :class:`SLTransformer`, which must return a
      :class:`BasePicture`.
    * A result whose AST exceeds :data:`MAX_SOURCE_DEPTH` levels is rejected
      with :class:`SourceTooDeepError` rather than allowed to reach a
      recursively implemented consumer.

    ``parser`` and ``transformer`` default to a shared cached parser and a fresh
    transformer. ``debug`` receives progress messages. ``source_path`` is only
    used to label logged failures, and ``log_failures`` (default on) logs each
    stage failure with its source location before the exception propagates.

    This is a pure parse and transform entry point. Use
    :func:`sattline_parser.api.parse_and_validate` to also run strict
    single-source validation.
    """
    src = src[1:] if src.startswith("\ufeff") else src
    with _stage("decode", src=src, source_path=source_path, log_failures=log_failures):
        source_doc = preprocess_source(src)
    if debug is not None and not source_doc.is_identity():
        debug("Compressed format detected; decoding before parsing")

    active_parser = parser if parser is not None else _default_parser()
    active_transformer = transformer if transformer is not None else SLTransformer()
    parser_runner = cast(_ParserProtocol, active_parser)
    provenance = None if source_doc.is_identity() else source_doc.is_decoded_range
    with (
        _stage(
            "parse",
            src=src,
            source_path=source_path,
            log_failures=log_failures,
            source_document=source_doc,
            remap=lambda exc: remap_parse_error(exc, source_doc),
        ),
        compact_provenance(provenance),
    ):
        tree = parser_runner.parse(source_doc.normalized_text)

    # Rewrite every AST-visible position from normalized to original coordinates.
    with _stage("remap", src=src, source_path=source_path, log_failures=log_failures):
        remap_tree_to_original(tree, source_doc)

    if debug is not None:
        debug("Parse OK, transforming with SLTransformer")

    with _stage("transform", src=src, source_path=source_path, log_failures=log_failures):
        transformed = _transform_tree(active_transformer, tree)
        if not isinstance(transformed, BasePicture):
            raise RuntimeError("Transform result is not BasePicture; check transformer.start()")

    _reject_too_deep_structure(transformed, src=src, source_path=source_path, log_failures=log_failures)

    if debug is not None:
        debug(f"Transform result type: {type(transformed).__name__}")

    return transformed


def parse_source_bytes(
    raw_bytes: bytes,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    debug: Callable[[str], None] | None = None,
    source_path: Path | None = None,
    log_failures: bool = True,
) -> BasePicture:
    """Parse source bytes that the caller already read.

    :func:`parse_source_file` reads the file itself. This entry point exists for
    a caller that must keep the exact bytes it parses, such as the project
    cache, which identifies a cached AST by the digest of those bytes. Decoding
    and provenance are identical, and *source_path* only labels the source.
    """
    text = decode_source_bytes(raw_bytes, debug=debug, source_path=source_path, log_failures=log_failures)
    return parse_source_text(
        text,
        parser=parser,
        transformer=transformer,
        debug=debug,
        source_path=source_path,
        log_failures=log_failures,
    )


def parse_source_file(
    code_path: Path,
    *,
    parser: Lark | None = None,
    transformer: SLTransformer | None = None,
    debug: Callable[[str], None] | None = None,
    log_failures: bool = True,
) -> BasePicture:
    source_path = Path(code_path)
    if debug is not None:
        debug(f"Parsing file: {source_path}")
    # Read the raw file (byte-coded, compressed or strict Windows-1252) and hand
    # the resulting bytes to parse_source_bytes so compression/decoding and source
    # provenance happen exactly once and consistently with parse_source_text().
    return parse_source_bytes(
        source_path.read_bytes(),
        parser=parser,
        transformer=transformer,
        debug=debug,
        source_path=source_path,
        log_failures=log_failures,
    )
