"""The parse phase: turn plans into parsed bodies, in workers when asked.

This module owns everything about parsing a planned body: the process pool, the
worker task, the picklable failure record, the AST cache, and the in-process
path. It never discovers, assembles, or validates, so its failure modes are the
ones that belong to reading and parsing a file.

A failure is carried back as data, not raised, because only the assembly phase
knows which dependency edge and which owning unit the message should name.
"""

from __future__ import annotations

import contextlib
import stat
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path
from typing import Protocol, cast

from lark import Token
from lark.exceptions import UnexpectedCharacters, UnexpectedEOF, UnexpectedInput, UnexpectedToken

from sattline_parser._lark_errors import parse_error_fields, set_parse_error_position
from sattline_parser.errors import PARSE_FAILURES, SourceTooDeepError, source_line_at
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.preprocessing.compressed import PreprocessError
from sattline_parser.source_io import decode_source_bytes, parse_source_bytes, warm_default_parser

from .ast_cache import FileASTCache
from .errors import ArtifactLoadError, DependencyParseError, ProjectLoadError
from .fragment_cache import FragmentASTCache, FragmentCacheState
from .incremental import parse_source_bytes_incremental
from .load_stats import LoadStats, LoadStatsTracker
from .models import LoadMode
from .parallel import pool_allowed
from .plan import Plan
from .source_proof import SourceSnapshot, source_snapshot

__all__ = [
    "ParseExecutor",
    "ParseFailure",
    "ParseOutcome",
    "parse_code_file",
    "rebuild_parse_failure",
]

_LOGGER = getLogger(__name__)

#: OSError subclasses a worker can report. The subclass carries meaning for the
#: caller (a permission problem, a vanished file, a directory where a file was
#: expected), so the parent rebuilds the same type instead of collapsing it.
_OSERROR_TYPES: dict[str, type[OSError]] = {
    "BlockingIOError": BlockingIOError,
    "BrokenPipeError": BrokenPipeError,
    "ChildProcessError": ChildProcessError,
    "ConnectionAbortedError": ConnectionAbortedError,
    "ConnectionError": ConnectionError,
    "ConnectionRefusedError": ConnectionRefusedError,
    "ConnectionResetError": ConnectionResetError,
    "FileExistsError": FileExistsError,
    "FileNotFoundError": FileNotFoundError,
    "InterruptedError": InterruptedError,
    "IsADirectoryError": IsADirectoryError,
    "NotADirectoryError": NotADirectoryError,
    "OSError": OSError,
    "PermissionError": PermissionError,
    "ProcessLookupError": ProcessLookupError,
    "TimeoutError": TimeoutError,
}


#: Bytes of a failing decode buffer a worker returns to the parent. The error
#: keeps its encoding, reason, and position; only the buffer itself is bounded,
#: because a decode failure can hold the whole file and the parent never reads
#: it.
MAX_UNICODE_ERROR_BYTES = 64

#: Debug messages a worker returns for one file. A parser emits a few lines per
#: body, so the cap keeps a pathological callback from turning the failure
#: channel into a log transport while preserving the order of what it did say.
MAX_WORKER_DEBUG_MESSAGES = 16

#: Bounds on failure text sent over the worker pipe. A malformed 200 KB line
#: must not become a 200 KB exception message (and three copies of it in the
#: outcome record); the token and its position remain for reconstruction.
MAX_FAILURE_MESSAGE = 512
MAX_FAILURE_TOKEN_VALUE = 256

#: Worker AST-cache handles are bounded and dropped when they become disabled,
#: so a long-lived process does not retain one per path forever.
_MAX_WORKER_CACHES = 8
_WORKER_TERMINATE_GRACE_SECONDS = 0.5


def _bounded_text(value: str, limit: int) -> str:
    """Return *value* shortened to at most *limit* characters."""
    if len(value) <= limit:
        return value
    if limit <= 3:
        return value[:limit]
    return value[: limit - 3] + "..."


def _append_bounded_debug(messages: list[str], message: str) -> None:
    """Append *message* while the per-file debug budget lasts."""
    if len(messages) < MAX_WORKER_DEBUG_MESSAGES:
        messages.append(message)


def _snapshot_matches_disk(code_path: Path, snapshot: SourceSnapshot) -> bool:
    """Whether the current file metadata still matches *snapshot*."""
    try:
        info = code_path.stat()
    except OSError:
        return False
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_size == snapshot.size
        and info.st_mtime_ns == snapshot.mtime_ns
        and info.st_ctime_ns == snapshot.ctime_ns
    )


@dataclass(frozen=True, slots=True)
class ParseFailure:
    """A picklable description of a parse failure raised in a worker.

    The exception object itself is not sent across the process boundary: Lark
    exceptions carry parser state and tokens. The record keeps the facts the
    parent needs to rebuild the same exception type and source position. A
    decode failure keeps only the first :data:`MAX_UNICODE_ERROR_BYTES` of its
    buffer, because that buffer can be the whole source file.
    """

    type_name: str
    message: str
    line: int | None = None
    column: int | None = None
    pos_in_stream: int | None = None
    token_type: str | None = None
    token_value: str | None = None
    expected: tuple[str, ...] = ()
    char: str | None = None
    limit: int | None = None
    unicode_error: tuple[str, bytes, int, int, str] | None = None


@dataclass(frozen=True, slots=True)
class ParseOutcome:
    """A parsed body, or the text of the failure that stopped it."""

    ast: BasePicture | None = None
    failure: str | None = None
    #: The original parse failure, kept when the parse ran in this process so a
    #: caller can still reach a ``SourceTooDeepError`` limit or a decode
    #: offset through ``__cause__``. A worker returns ``failure_record``.
    error: BaseException | None = None
    failure_record: ParseFailure | None = None
    #: The exact source proof for the artifact read by this parse or validated
    #: by a cache hit, so the parent can cache the parsed revision and the
    #: project can expose its load-time source proof without re-reading files.
    snapshot: SourceSnapshot | None = None
    #: The AST came from the cache, so it has nothing to store.
    cached: bool = False
    #: The incremental fragment state produced by a successful parse, for the
    #: parent to store through its fragment cache. A cache hit, a custom parser
    #: hook, or a failed parse carries no state.
    fragment_state: FragmentCacheState | None = None
    #: The failing source line, bounded by :data:`MAX_FAILURE_SOURCE_LINE`.
    #: The parent renders it as the load finding's excerpt without re-reading
    #: the file, and a worker sends one line instead of the source buffer.
    source_line: str | None = None
    #: Parser progress messages a worker collected, in the order it emitted
    #: them. The parent replays them through its own callback after the pool
    #: finishes, so ``--debug`` keeps one message per file without sending the
    #: callback across the process boundary.
    debug: tuple[str, ...] = ()
    #: Whether the worker actually attempted a read from its read-only cache.
    #: A disabled parent or a worker whose cache became unusable reports no
    #: attempt, so the parent's counters reflect what happened.
    cache_attempted: bool = False
    #: Work counters and measured times this outcome performed, so a parent
    #: load can include worker reads, hashes, and AST decodes in its summary.
    stats: LoadStats = field(default_factory=LoadStats)


#: Longest source line a failure carries back to the parent. A pathological
#: single-line source must not turn a failure record into a copy of the file.
MAX_FAILURE_SOURCE_LINE = 200


def failure_source_line(raw_bytes: bytes, line: int | None) -> str | None:
    """The original source line at *line*, or ``None`` when it is unavailable.

    The bytes are decoded with the parse path's own decoder, so a coded stream
    or a compressed source yields the text the parser saw. A decode that fails
    has no excerpt. The result is bounded, because it travels in a failure
    record and is display text rather than a re-parse input.
    """
    if line is None:
        return None
    try:
        text = decode_source_bytes(raw_bytes, log_failures=False)
    except PARSE_FAILURES:
        return None
    excerpt = source_line_at(text, line)
    if excerpt is None or len(excerpt) <= MAX_FAILURE_SOURCE_LINE:
        return excerpt
    return f"{excerpt[:MAX_FAILURE_SOURCE_LINE]}..."


def parse_failure_record(exc: BaseException) -> ParseFailure:
    """Describe *exc* without pickling parser state."""
    fields = parse_error_fields(exc)
    token = fields.token
    expected = fields.expected or fields.allowed
    unicode_error = (
        (exc.encoding, exc.object[:MAX_UNICODE_ERROR_BYTES], exc.start, exc.end, exc.reason)
        if isinstance(exc, UnicodeDecodeError)
        else None
    )
    message = str(exc) or type(exc).__name__
    token_value = str(token) if isinstance(token, Token) else None
    return ParseFailure(
        type_name=type(exc).__name__,
        message=_bounded_text(message, MAX_FAILURE_MESSAGE),
        line=fields.line,
        column=fields.column,
        pos_in_stream=fields.pos_in_stream,
        token_type=token.type if isinstance(token, Token) else None,
        token_value=_bounded_text(token_value, MAX_FAILURE_TOKEN_VALUE) if token_value is not None else None,
        expected=tuple(sorted(expected)),
        char=fields.char,
        limit=fields.limit,
        unicode_error=unicode_error,
    )


def rebuild_parse_failure(record: ParseFailure) -> BaseException:
    """Rebuild a worker failure so ``__cause__`` matches an in-process parse."""
    line = record.line if record.line is not None else 1
    column = record.column if record.column is not None else 1
    pos = record.pos_in_stream if record.pos_in_stream is not None else 0
    if record.unicode_error is not None:
        return UnicodeDecodeError(*record.unicode_error)
    if record.type_name == "SourceTooDeepError" and record.limit is not None:
        return SourceTooDeepError(
            record.limit,
            line=record.line,
            column=record.column,
            pos_in_stream=record.pos_in_stream,
        )
    if record.type_name == "UnexpectedToken" and record.token_type is not None:
        token = Token(record.token_type, record.token_value or "")
        token.line = line
        token.column = column
        token.start_pos = pos
        token.end_pos = pos + len(str(token))
        return UnexpectedToken(token, list(record.expected))
    if record.type_name == "UnexpectedCharacters":
        sequence = " " * pos + (record.char or " ")
        return UnexpectedCharacters(sequence, pos, line, column, allowed=list(record.expected) or None)
    if record.type_name == "UnexpectedEOF":
        return UnexpectedEOF(list(record.expected))
    if record.type_name == "UnexpectedInput":
        error = UnexpectedInput(record.message)
        set_parse_error_position(error, line=line, column=column, pos_in_stream=pos)
        return error
    if record.type_name == "PreprocessError":
        return PreprocessError(record.message)
    if record.type_name in {"UnicodeError", "UnicodeDecodeError"}:
        return UnicodeError(record.message)
    if record.type_name == "ValueError":
        return ValueError(record.message)
    error_type = _OSERROR_TYPES.get(record.type_name)
    if error_type is not None:
        # Preserve the subclass: the assembler chains this as the cause, and a
        # PermissionError or FileNotFoundError tells the operator what happened.
        return error_type(record.message)
    return RuntimeError(record.message)


#: One cache handle per worker process. Constructing a handle per task would
#: re-run the private-directory check for every file, and the handle is
#: read-only so a worker never prunes, touches, or writes an entry. Disabled
#: handles are not retained, so a transient failure or a repaired directory is
#: retried on the next task; the table is bounded and synchronized for callers
#: that use a worker function from multiple threads.
_WORKER_CACHES: dict[str, FileASTCache] = {}
_WORKER_CACHES_LOCK = threading.Lock()
_WORKER_FRAGMENT_CACHES: dict[str, FragmentASTCache] = {}
_WORKER_FRAGMENT_CACHES_LOCK = threading.Lock()


def _worker_cache(cache_text: str) -> FileASTCache:
    with _WORKER_CACHES_LOCK:
        cache = _WORKER_CACHES.get(cache_text)
        if cache is not None:
            if cache.enabled and cache.revalidate():
                _WORKER_CACHES.pop(cache_text, None)
                _WORKER_CACHES[cache_text] = cache
                return cache
            _WORKER_CACHES.pop(cache_text, None)
            cache.close()
        created = FileASTCache(Path(cache_text), read_only=True)
        if not created.enabled:
            return created
        while len(_WORKER_CACHES) >= _MAX_WORKER_CACHES:
            oldest_key = next(iter(_WORKER_CACHES))
            oldest = _WORKER_CACHES.pop(oldest_key)
            oldest.close()
        _WORKER_CACHES[cache_text] = created
        return created


def _worker_fragment_cache(cache_text: str) -> FragmentASTCache:
    with _WORKER_FRAGMENT_CACHES_LOCK:
        cache = _WORKER_FRAGMENT_CACHES.get(cache_text)
        if cache is not None:
            if cache.enabled and cache.revalidate():
                _WORKER_FRAGMENT_CACHES.pop(cache_text, None)
                _WORKER_FRAGMENT_CACHES[cache_text] = cache
                return cache
            _WORKER_FRAGMENT_CACHES.pop(cache_text, None)
            cache.close()
        created = FragmentASTCache(Path(cache_text), read_only=True)
        if not created.enabled:
            return created
        while len(_WORKER_FRAGMENT_CACHES) >= _MAX_WORKER_CACHES:
            oldest_key = next(iter(_WORKER_FRAGMENT_CACHES))
            oldest = _WORKER_FRAGMENT_CACHES.pop(oldest_key)
            oldest.close()
        _WORKER_FRAGMENT_CACHES[cache_text] = created
        return created


#: One worker task: code path, mode, cache directory (or ``None``), the parser
#: log choice, whether the parent wants the worker's debug messages, whether
#: the worker performs a whole-file cache read before parsing, and whether the
#: parent has an enabled fragment cache for incremental parsing. The parent sets
#: the lookup flag false for a plan it already missed, because a worker must not
#: duplicate the lookup while still computing the source snapshot from the
#: parsed bytes. A non-``None`` cache directory opens read-only whole-file and
#: fragment cache handles for the worker only when the parent enables them.
type ParseTask = tuple[str, str, str | None, bool, bool, bool, bool]
type _ParseTaskInput = ParseTask | tuple[str, str, str | None, bool, bool, bool]


def parse_code_file(
    task: _ParseTaskInput,
    *,
    parse_bytes: Callable[..., BasePicture] | None = None,
    snapshot: Callable[..., SourceSnapshot | None] | None = None,
) -> ParseOutcome:
    """Parse one code file into an AST.

    Runs in a child process when ``workers`` is greater than one, so it must not
    touch the loader or its registry. It reads the whole-file AST cache and the
    incremental fragment cache through read-only handles and never writes
    either: the parent owns every write, so the per-user cache keys are created
    and the entries are signed by a single process, and a worker neither prunes
    an entry nor moves its mtime. A task whose parent already missed the
    whole-file cache skips its own lookup; every successful parse still
    snapshots the exact bytes it read, and a cache hit returns the proof its
    validation checked. Without a custom parser hook and when the parent enables
    its fragment cache, a whole-file miss parses incrementally and returns the
    new fragment state for the parent to store. A failure comes back as text,
    because the error type and wording depend on the dependency edge and the
    parent owns both.
    ``log_failures`` mirrors the parent's choice: a plain load keeps stderr for
    the structured finding, and ``--debug`` keeps the parser traceback.
    ``collect_debug`` asks for the parser's progress messages, which the parent
    replays in plan order; the callback itself is not picklable and is never
    sent.
    """
    custom_parse = parse_bytes is not None
    if parse_bytes is None:
        parse_bytes = parse_source_bytes
    if snapshot is None:
        snapshot = source_snapshot
    if len(task) == 7:
        code_text, mode, cache_text, log_failures, collect_debug, lookup_cache, use_fragment_cache = task
    else:
        code_text, mode, cache_text, log_failures, collect_debug, lookup_cache = task
        use_fragment_cache = cache_text is not None
    code_path = Path(code_text)
    messages: list[str] = []
    stats = LoadStatsTracker()
    cache = _worker_cache(cache_text) if cache_text is not None else None
    fragment_cache = (
        _worker_fragment_cache(cache_text)
        if cache_text is not None and use_fragment_cache and not custom_parse
        else None
    )
    cache_attempted = False
    if cache is not None:
        cache.bind_stats(stats)
        if cache.enabled and lookup_cache:
            cache_attempted = True
            loaded = cache.load_with_snapshot(code_path, mode)
            if loaded is not None:
                cached, cached_snapshot = loaded
                if collect_debug:
                    _append_bounded_debug(messages, f"Using cached AST for: {code_path}")
                return ParseOutcome(
                    ast=cached,
                    cached=True,
                    snapshot=cached_snapshot,
                    debug=tuple(messages),
                    cache_attempted=True,
                    stats=stats.snapshot(),
                )
    if fragment_cache is not None:
        fragment_cache.bind_stats(stats)
    try:
        raw_bytes = code_path.read_bytes()
    except OSError as exc:
        return ParseOutcome(
            failure=_bounded_text(str(exc), MAX_FAILURE_MESSAGE),
            failure_record=parse_failure_record(exc),
            debug=tuple(messages),
            cache_attempted=cache_attempted,
            stats=stats.snapshot(),
        )
    stats.bytes_read += len(raw_bytes)
    if collect_debug:
        _append_bounded_debug(messages, f"Parsing: {code_path}")

    def collect(message: str) -> None:
        _append_bounded_debug(messages, message)

    fragment_state: FragmentCacheState | None = None
    try:
        if fragment_cache is not None and fragment_cache.enabled:
            result = parse_source_bytes_incremental(
                raw_bytes,
                source_path=code_path,
                mode=mode,
                cache=fragment_cache,
                debug=collect if collect_debug else None,
                log_failures=log_failures,
            )
            picture = result.picture
            fragment_state = result.state
        else:
            picture = parse_bytes(
                raw_bytes,
                source_path=code_path,
                debug=collect if collect_debug else None,
                log_failures=log_failures,
            )
    except PARSE_FAILURES as exc:
        record = parse_failure_record(exc)
        return ParseOutcome(
            failure=_bounded_text(str(exc) or type(exc).__name__, MAX_FAILURE_MESSAGE),
            failure_record=record,
            source_line=failure_source_line(raw_bytes, record.line),
            debug=tuple(messages),
            cache_attempted=cache_attempted,
            stats=stats.snapshot(),
        )
    # Every successful parse proves the exact bytes it read. A body with no
    # snapshot is not stored by the parent, and a failed parse above never
    # reaches this point.
    source_revision = snapshot(code_path, raw_bytes)
    stats.files_stat_ed += 1
    if source_revision is not None:
        stats.bytes_hashed += len(raw_bytes)
    return ParseOutcome(
        ast=picture,
        snapshot=source_revision,
        fragment_state=fragment_state,
        debug=tuple(messages),
        cache_attempted=cache_attempted,
        stats=stats.snapshot(),
    )


class _WorkerProcess(Protocol):
    """The process methods used to stop a pool worker after an interrupt."""

    def is_alive(self) -> bool: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def join(self, timeout: float | None = None) -> None: ...


def _pool_workers(pool: ProcessPoolExecutor) -> list[_WorkerProcess]:
    raw = getattr(pool, "_processes", None)
    if not isinstance(raw, dict):
        return []
    processes = cast(dict[object, object], raw)
    return [cast(_WorkerProcess, worker) for worker in processes.values()]


def _terminate_pool_workers(workers: Sequence[_WorkerProcess]) -> None:
    """Terminate then kill surviving workers after an interrupt or timeout."""
    for worker in workers:
        with contextlib.suppress(Exception):
            if worker.is_alive():
                worker.terminate()
    deadline = time.monotonic() + _WORKER_TERMINATE_GRACE_SECONDS
    for worker in workers:
        with contextlib.suppress(Exception):
            worker.join(timeout=max(0.0, deadline - time.monotonic()))
    for worker in workers:
        with contextlib.suppress(Exception):
            if worker.is_alive():
                worker.kill()


class ParseExecutor:
    """Parse every planned body, in this process or in a worker pool.

    The executor owns the outcomes, the whole-file AST cache writes, and the
    parent-side fragment cache writes for worker outcomes. It is constructed
    with the pool factory so a caller can substitute a fake pool without
    reaching into module globals.
    """

    def __init__(
        self,
        *,
        mode: LoadMode,
        workers: int,
        log_failures: bool,
        debug: Callable[[str], None] | None,
        ast_cache: FileASTCache | None,
        secure_cache_dir: Path | None,
        pool_factory: Callable[[int], ProcessPoolExecutor],
        fragment_cache: FragmentASTCache | None = None,
        nested: bool = False,
        stats: LoadStatsTracker | None = None,
    ) -> None:
        self._mode = mode
        self._workers = max(1, workers)
        self._log_failures = log_failures
        self._debug = debug
        self._ast_cache = ast_cache
        self._fragment_cache = fragment_cache
        self._secure_cache_dir = secure_cache_dir
        self._pool_factory = pool_factory
        self._stats = LoadStatsTracker() if stats is None else stats
        #: Whether this load was constructed inside another load's resolve. A
        #: nested load parses in place: a second pool would multiply processes.
        self._nested = nested
        #: Plan key -> the parsed body or the failure that stopped it.
        self.outcomes: dict[str, ParseOutcome] = {}
        #: AST-cache reads this load attempted. The parent pre-looks every plan
        #: in parallel loads, and the in-process path counts its own reads;
        #: workers skip a duplicate lookup and report no attempt for a known miss.
        self.ast_hits = 0
        self.ast_misses = 0
        #: Plan keys whose AST-cache lookup the parent already missed. A fallback
        #: parse in this process skips the duplicate lookup and does not count
        #: the same miss twice.
        self._parent_missed_keys: set[str] = set()

    def _dbg(self, message: str) -> None:
        if self._debug is not None:
            self._debug(message)

    def parse(self, plans: Sequence[Plan]) -> dict[str, ParseOutcome]:
        """Parse *plans* and return their outcomes, keyed by plan key."""
        self._parent_missed_keys.clear()
        self._parse_planned(plans)
        return self.outcomes

    def _parse_planned(self, plans: Sequence[Plan]) -> None:
        """Parse every planned body, in parallel when ``workers`` allows it.

        A failure is carried to the assembly phase, which raises it with the
        dependency edge and the unit name that the worker cannot know.
        """
        if not plans:
            return
        if self._workers <= 1 or len(plans) == 1:
            for plan in plans:
                self.outcomes[plan.key] = self._parse_in_process(plan)
            return
        if not pool_allowed(nested=self._nested):
            # A daemonic process cannot start children, and a process that is
            # already part of an outer pool must not multiply the process count.
            # Parsing here is slower but correct, and the caller already owns a
            # pool to run us on. Say so once, not per body: a silent serial load
            # looks like a clean parallel one.
            _LOGGER.warning(
                "worker pool not started (nested load or outer pool); parsing %d bodies in this process instead",
                len(plans),
            )
            self._dbg("Parsing in this process: this process may not start a worker pool")
            for plan in plans:
                self.outcomes[plan.key] = self._parse_in_process(plan)
            return

        hits, misses = self._lookup_parent_plans(plans)
        if not misses:
            for plan in plans:
                self._store_outcome(plan, hits[plan.key], save=False)
            return
        self._parse_misses_in_pool(plans, misses, hits)

    def _lookup_parent_plans(self, plans: Sequence[Plan]) -> tuple[dict[str, ParseOutcome], list[Plan]]:
        """Serve parent-side cache hits and collect the plans that missed."""
        hits: dict[str, ParseOutcome] = {}
        misses: list[Plan] = []
        for plan in plans:
            hit = self._parent_cache_hit(plan)
            if hit is not None:
                hits[plan.key] = hit
            else:
                misses.append(plan)
        self._parent_missed_keys.update(plan.key for plan in misses)
        return hits, misses

    def _parse_misses_in_pool(
        self, plans: Sequence[Plan], misses: Sequence[Plan], hits: Mapping[str, ParseOutcome]
    ) -> None:
        """Parse only parent-missed plans in a worker pool."""
        # Only pass the cache directory to workers when a parent cache handle is
        # enabled. A disabled parent must not have workers read entries the
        # parent itself refuses. Workers only receive plans the parent missed
        # and skip their own duplicate whole-file lookup; the directory is still
        # passed so they can compute the source snapshot from the bytes they
        # parsed.
        cache_text = None
        ast_cache_usable = self._ast_cache is not None and self._ast_cache.enabled
        fragment_cache_usable = self._fragment_cache is not None and self._fragment_cache.enabled
        if self._secure_cache_dir is not None and (ast_cache_usable or fragment_cache_usable):
            cache_text = str(self._secure_cache_dir)
        collect_debug = self._debug is not None
        tasks = [
            (
                str(plan.artifact.code_path),
                self._mode.value,
                cache_text,
                self._log_failures,
                collect_debug,
                False,
                fragment_cache_usable,
            )
            for plan in misses
        ]
        workers = min(self._workers, len(tasks))
        self._dbg(f"Parsing {len(tasks)} bodies in {workers} processes")
        # Warm the shared parser and its lexer scanners before the pool exists:
        # fork workers inherit the ready state, and forkserver/spawn workers
        # warm in the pool initializer before their first task.
        warm_default_parser()
        try:
            pool = self._pool_factory(workers)
        except (OSError, RuntimeError, ValueError) as exc:
            # A pool cannot always be created (no worker start method, a
            # restricted sandbox). Parsing is the load, not an optimisation
            # detail, so fall back to this process rather than failing. The
            # warning is not gated on --debug: a serial load is a real
            # performance regression the operator should see.
            _LOGGER.warning(
                "worker pool unavailable (%s); parsing %d bodies in this process instead",
                exc,
                len(misses),
            )
            self._dbg(f"Parallel parsing unavailable ({exc}); parsing in this process")
            self._fallback_with_hits(plans, hits)
            return
        try:
            outcomes = list(pool.map(parse_code_file, tasks, chunksize=1))
        except (BrokenProcessPool, OSError) as exc:
            # ``ProcessPoolExecutor`` starts its workers on the first submit, so
            # a missing worker start method, a denied fork, or an exhausted
            # process limit surfaces here rather than from the constructor. A
            # dead worker is the same story. On Python 3.14 and threaded
            # callers the default worker start re-imports the main module, so a
            # script without an ``if __name__ == "__main__":`` guard fails here.
            pool.shutdown(wait=True, cancel_futures=True)
            _LOGGER.warning(
                "worker pool failed (%s); if this is a script without an "
                "'if __name__ == \"__main__\"' guard, worker startup re-imports it; "
                "parsing %d bodies in this process instead",
                exc,
                len(misses),
            )
            self._dbg(f"Worker pool failed ({exc}); parsing in this process")
            self._fallback_with_hits(plans, hits)
            return
        except BaseException:
            # Interrupt: cancel queued bodies, then terminate workers that are
            # still running the current parse so they do not outlive the caller.
            workers_to_stop = _pool_workers(pool)
            pool.shutdown(wait=False, cancel_futures=True)
            _terminate_pool_workers(workers_to_stop)
            raise
        else:
            pool.shutdown(wait=True)
        miss_outcomes = {plan.key: outcome for plan, outcome in zip(misses, outcomes, strict=True)}
        for plan in plans:
            hit = hits.get(plan.key)
            if hit is not None:
                self._store_outcome(plan, hit, save=False)
            else:
                self._store_outcome(plan, miss_outcomes[plan.key], save=True)

    def _parent_cache_hit(self, plan: Plan) -> ParseOutcome | None:
        """Serve one plan from the parent's AST cache, or record a miss.

        The pre-lookup uses the cache's non-touching read: validation is the same
        signed-envelope and source digest check as a serial hit, counters match
        serial behavior, and cache maintenance state stays untouched. The
        validated source proof travels with the hit so the project can expose it.
        """
        cache = self._ast_cache
        if cache is None or not cache.enabled:
            return None
        code_path = plan.artifact.code_path
        loaded = cache.load_read_only_with_snapshot(code_path, self._mode.value)
        if loaded is None:
            self.ast_misses += 1
            self._stats.ast_misses += 1
            return None
        cached, snapshot = loaded
        self.ast_hits += 1
        self._stats.ast_hits += 1
        message = f"Using cached AST for: {code_path}"
        debug = (message,) if self._debug is not None else ()
        return ParseOutcome(ast=cached, cached=True, snapshot=snapshot, debug=debug)

    def _store_outcome(self, plan: Plan, outcome: ParseOutcome, *, save: bool) -> None:
        """Replay debug messages, record one outcome, and optionally store it."""
        for message in outcome.debug:
            self._dbg(message)
        self._stats.add_stats(outcome.stats)
        self.outcomes[plan.key] = outcome
        if save:
            self._save_cached(plan, outcome)

    def _fallback_with_hits(self, plans: Sequence[Plan], hits: Mapping[str, ParseOutcome]) -> None:
        """Parse missed plans in this process while keeping served hits in order."""
        for plan in plans:
            hit = hits.get(plan.key)
            if hit is not None:
                self._store_outcome(plan, hit, save=False)
            else:
                self.outcomes[plan.key] = self._parse_in_process(plan)

    def _parse_in_process(self, plan: Plan) -> ParseOutcome:
        """Parse one plan through the executor's own cache, parser, and errors."""
        artifact = plan.artifact
        program_name = plan.declared_by if plan.declared_by is not None else plan.name
        dependency = None if plan.declared_by is None else plan.name
        try:
            ast, snapshot, cached, fragment_state = self._load_ast(
                artifact.code_path,
                program_name=program_name,
                dependency=dependency,
                skip_cache_lookup=plan.key in self._parent_missed_keys,
            )
        except ProjectLoadError as exc:
            # ``_load_ast`` wraps the parser exception in a load error for its
            # other callers. Keep the parser exception itself as the cause, so
            # the in-process and worker paths expose the same chain, and hand the
            # artifact's failing line to the assembler.
            return ParseOutcome(
                failure=_bounded_text(str(exc), MAX_FAILURE_MESSAGE),
                error=exc.__cause__ or exc,
                source_line=exc.source_line,
            )
        return ParseOutcome(ast=ast, snapshot=snapshot, cached=cached, fragment_state=fragment_state)

    def _save_cached(self, plan: Plan, outcome: ParseOutcome) -> None:
        """Store a body the worker parsed and did not cache itself.

        A worker never writes either cache, so the per-user keys and the entry
        signatures stay single-process. The parent stores the incremental
        fragment state before freezing the whole-file tree, because the state
        can share nodes with it and freezing mutates owned nodes in place. A
        parse that came from the cache has nothing to store, and a body whose
        source changed while the worker was reading it is left uncached rather
        than stored under newer metadata. A worker that could not produce a
        source proof returns no snapshot, which is also a reason not to store
        either its body or its fragment state.
        """
        if outcome.ast is None or outcome.cached or outcome.snapshot is None:
            return
        code_path = plan.artifact.code_path
        self._save_fragment_state(code_path, outcome.snapshot, outcome.fragment_state)
        cache = self._ast_cache
        if cache is None or not cache.enabled:
            return
        self._freeze_owned(outcome.ast)
        try:
            cache.save(code_path, self._mode.value, outcome.ast, snapshot=outcome.snapshot)
        except OSError as exc:
            # The cache is an optimisation: a failed write must not turn a
            # successful parse into a load failure.
            self._dbg(f"Cache write failed for {code_path}: {exc}")

    def _save_fragment_state(
        self,
        code_path: Path,
        snapshot: SourceSnapshot | None,
        state: FragmentCacheState | None,
    ) -> None:
        """Store one incremental fragment state when the parent can write it."""
        cache = self._fragment_cache
        if (
            state is None
            or snapshot is None
            or cache is None
            or not cache.enabled
            or cache.read_only
            or not _snapshot_matches_disk(code_path, snapshot)
        ):
            return
        try:
            cache.save_state(code_path, self._mode.value, state, snapshot=snapshot)
        except Exception as exc:  # noqa: BLE001 - cache write failure must not fail a load
            self._dbg(f"Cache write failed for {code_path}: {exc}")

    def _freeze_owned(self, ast: BasePicture) -> None:
        """Freeze one load-owned tree in place and account for the time.

        The tree belongs to this load, so freezing it once before the cache
        write lets the encoder store the frozen shape and makes the project
        snapshot's later ``freeze_ast`` a no-op. A copied freeze is only needed
        by the public ``save_frozen`` path, where the caller keeps its tree.
        """
        started = time.perf_counter()
        freeze_ast(ast)
        self._stats.freeze_seconds += time.perf_counter() - started

    def _load_ast(
        self,
        code_path: Path,
        *,
        program_name: str,
        dependency: str | None,
        skip_cache_lookup: bool = False,
    ) -> tuple[BasePicture, SourceSnapshot | None, bool, FragmentCacheState | None]:
        cache = self._ast_cache
        if cache is not None and cache.enabled and not skip_cache_lookup:
            loaded = cache.load_with_snapshot(code_path, self._mode.value)
            if loaded is not None:
                cached, snapshot = loaded
                self.ast_hits += 1
                self._stats.ast_hits += 1
                self._dbg(f"Using cached AST for: {code_path}")
                return cached, snapshot, True, None
            self.ast_misses += 1
            self._stats.ast_misses += 1
        # Read the source once. The snapshot always proves the exact bytes a
        # successful parse read; a source that fails to parse is never hashed.
        try:
            raw_bytes = code_path.read_bytes()
        except OSError as exc:
            if dependency is None:
                raise ArtifactLoadError(program_name, f"unable to read {code_path.name}", path=code_path) from exc
            raise DependencyParseError(
                program_name,
                f"unable to read dependency {dependency!r}",
                dependency=dependency,
                path=code_path,
            ) from exc
        self._stats.bytes_read += len(raw_bytes)
        self._dbg(f"Parsing: {code_path}")
        fragment_cache = self._fragment_cache
        fragment_state: FragmentCacheState | None = None
        try:
            if fragment_cache is not None and fragment_cache.enabled:
                result = parse_source_bytes_incremental(
                    raw_bytes,
                    source_path=code_path,
                    mode=self._mode.value,
                    cache=fragment_cache,
                    debug=self._debug,
                    log_failures=self._log_failures,
                )
                basepicture = result.picture
                fragment_state = result.state
            else:
                basepicture = parse_source_bytes(
                    raw_bytes,
                    source_path=code_path,
                    debug=self._debug,
                    log_failures=self._log_failures,
                )
        except PARSE_FAILURES as exc:
            source_line = failure_source_line(raw_bytes, parse_error_fields(exc).line)
            if dependency is None:
                raise ArtifactLoadError(
                    program_name,
                    f"failed to parse {code_path.name}",
                    path=code_path,
                    source_line=source_line,
                ) from exc
            raise DependencyParseError(
                program_name,
                f"failed to parse dependency {dependency!r}",
                dependency=dependency,
                path=code_path,
                source_line=source_line,
            ) from exc
        # Hash the exact bytes that were parsed, after the parse succeeded: the
        # entry then describes that revision, save() refuses to write when the
        # file changed while it was being parsed, and the project exposes the
        # same proof without hashing the source again.
        self._stats.files_stat_ed += 1
        snapshot = source_snapshot(code_path, raw_bytes)
        if snapshot is not None:
            self._stats.bytes_hashed += len(raw_bytes)
        # Store the fragment state before freezing or writing the whole-file
        # AST: incremental assembly can share nodes between the state and the
        # picture, and freezing mutates owned nodes in place.
        self._save_fragment_state(code_path, snapshot, fragment_state)
        if cache is not None and cache.enabled:
            self._freeze_owned(basepicture)
            try:
                cache.save(code_path, self._mode.value, basepicture, snapshot=snapshot)
            except OSError as exc:
                # The cache is an optimisation: a failed write must not turn a
                # successful parse into a load failure.
                self._dbg(f"Cache write failed for {code_path}: {exc}")
        return basepicture, snapshot, False, fragment_state
