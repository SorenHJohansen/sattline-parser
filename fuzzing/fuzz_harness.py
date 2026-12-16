"""Standalone fuzz harness for SattLine parser.

Provides hard-timeout parsing, crash capture, and corpus-seeded fuzzing for
parser entry points.

Timeouts are enforced with a dedicated worker subprocess that parses one input
at a time. The worker is reused across inputs (no process spawn per input), and
on timeout it is killed and replaced. Python threads cannot be killed safely,
so a real hard timeout requires a separate process.

The worker receives raw bytes and calls ``parse_source_bytes``, so the corpus
and the harness exercise the real byte-decoding path (coded streams,
compressed markers, and Windows-1252) rather than a UTF-8 replacement decode.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import os
import pathlib
import queue
import random
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import IO

from lark.exceptions import UnexpectedInput

from sattline_parser._json_types import JsonObject, require_json_object
from sattline_parser.preprocessing import PreprocessError

_WORKER_HEADER = struct.Struct(">I")

#: Worker entrypoint. Reads length-prefixed raw source bytes, parses each one
#: through the public byte entry point and writes back a length-prefixed JSON
#: result. Run as ``python -c <this>`` so the harness can enforce hard timeouts
#: by killing the process.
_WORKER_SOURCE = r"""
import json
import struct
import sys
import time

from sattline_parser.api import parse_source_bytes
from sattline_parser.models import walk

_HEADER = struct.Struct(">I")


def _read_exact(stream, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _write(payload):
    sys.stdout.buffer.write(_HEADER.pack(len(payload)) + payload)
    sys.stdout.buffer.flush()


def main():
    stdin = sys.stdin.buffer
    while True:
        header = _read_exact(stdin, _HEADER.size)
        if not header:
            return
        if len(header) != _HEADER.size:
            return
        (length,) = _HEADER.unpack(header)
        data = _read_exact(stdin, length)
        if len(data) != length:
            return
        start = time.perf_counter()
        try:
            picture = parse_source_bytes(data, log_failures=False)
            result = {
                "ok": True,
                "summary": {
                    "root_name": picture.name,
                    "node_count": sum(1 for _ in walk(picture)),
                },
            }
        except Exception as exc:  # Serialised for the parent
            result = {
                "ok": False,
                "error_class": f"{type(exc).__module__}.{type(exc).__name__}",
                "error_message": str(exc)[:2000],
            }
        result["duration_ms"] = (time.perf_counter() - start) * 1000
        _write(json.dumps(result).encode("utf-8"))


if __name__ == "__main__":
    main()
"""


def _repo_root_from(anchor: pathlib.Path) -> pathlib.Path:
    current = anchor.resolve()
    if current.is_file():
        current = current.parent
    while True:
        if (current / "pyproject.toml").is_file() and (current / "tests").is_dir():
            return current
        if current.parent == current:
            raise RuntimeError(f"Could not locate repository root from {anchor}")
        current = current.parent


def _optional_repo_root_from(anchor: pathlib.Path) -> pathlib.Path | None:
    try:
        return _repo_root_from(anchor)
    except RuntimeError:
        return None


REPO_ROOT = _optional_repo_root_from(pathlib.Path(__file__))
CORPUS_DIR = None if REPO_ROOT is None else REPO_ROOT / "tests" / "fixtures" / "corpus"
SEMANTIC_DIR = None if REPO_ROOT is None else REPO_ROOT / "tests" / "fixtures" / "semantic"
DEFAULT_TIMEOUT_SECONDS = 10
_READ_POLL_SECONDS = 0.05


@dataclass(frozen=True, slots=True)
class FuzzSummary:
    """A small, JSON-safe description of a successful parse.

    The harness runs the parser in a subprocess, so it cannot hand back the
    ``BasePicture`` itself. The summary is what the worker reports instead: the
    root name and the node count of the transformed AST.
    """

    root_name: str
    node_count: int


class FuzzResult:
    __slots__ = ("duration_ms", "error", "input_desc", "result", "success")

    def __init__(
        self,
        input_desc: str,
        *,
        success: bool,
        result: FuzzSummary | None = None,
        error: Exception | None = None,
        duration_ms: float = 0.0,
    ) -> None:
        self.input_desc = input_desc
        self.success = success
        self.result = result
        self.error = error
        self.duration_ms = duration_ms


class FuzzTimeoutError(Exception):
    """Raised when a worker exceeds its parse budget.

    Named rather than shadowing the builtin ``TimeoutError``: callers may
    reasonably want ``except TimeoutError`` for socket or queue timeouts while
    handling fuzz results separately.
    """


class FuzzProtocolError(Exception):
    """Raised when the worker stream does not follow the length-prefixed protocol."""


class WorkerError(Exception):
    """Raised when the worker process fails to spawn, dies, or stops responding."""


def _protocol_failure(message: str) -> JsonObject:
    return {
        "ok": False,
        "error_class": f"{__name__}.FuzzProtocolError",
        "error_message": message,
    }


def _worker_failure(message: str) -> JsonObject:
    return {
        "ok": False,
        "error_class": f"{__name__}.WorkerError",
        "error_message": message,
    }


def _read_exact(stream: IO[bytes], size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _drain_worker_results(stream: IO[bytes], results_queue: queue.Queue[JsonObject]) -> None:
    """Read length-prefixed results from the worker *stream* until EOF/error.

    A truncated header or payload, or a payload that is not a JSON object,
    becomes a protocol-failure result instead of silently dropping the reply
    and surfacing as a timeout later.
    """
    try:
        while True:
            header = _read_exact(stream, _WORKER_HEADER.size)
            if not header:
                return
            if len(header) != _WORKER_HEADER.size:
                results_queue.put(_protocol_failure("worker reply ended inside its length header"))
                return
            (length,) = _WORKER_HEADER.unpack(header)
            payload = _read_exact(stream, length)
            if len(payload) != length:
                results_queue.put(
                    _protocol_failure(f"worker reply declared {length} bytes but delivered {len(payload)}")
                )
                return
            try:
                decoded: object = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                results_queue.put(_protocol_failure("worker reply was not valid JSON"))
                return
            try:
                results_queue.put(require_json_object(decoded))
            except ValueError:
                results_queue.put(_protocol_failure("worker reply JSON was not an object"))
                return
    except (OSError, ValueError, EOFError):
        return


class _FuzzWorker:
    """A reusable worker subprocess that parses one input at a time.

    Reading happens on a daemon thread so the caller can enforce a hard timeout
    via ``queue.get(timeout=...)``; a timed-out worker is killed and replaced.
    """

    def __init__(self, worker_source: str | None = None, *, spawn_timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        # Read from the module attribute at call time so tests can monkeypatch it.
        self._worker_source = _WORKER_SOURCE if worker_source is None else worker_source
        self._proc: subprocess.Popen[bytes] | None = None
        self._results: queue.Queue[JsonObject] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._reader_done = threading.Event()
        self._lock = threading.Lock()
        self._spawn(spawn_timeout)

    def _spawn(self, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        self._reader_done.clear()
        if sys.platform == "win32":
            # Windows subprocess creation is not safe from a helper thread while
            # another thread owns the inherited handle table; spawn synchronously
            # and enforce the parse deadline on the worker's response instead.
            self._proc = subprocess.Popen(
                [sys.executable, "-c", self._worker_source],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=dict(os.environ),
            )
            self._reader = threading.Thread(target=self._read_loop, args=(self._proc,), daemon=True)
            self._reader.start()
            return
        procs: list[subprocess.Popen[bytes]] = []
        errors: list[BaseException] = []
        cancelled = threading.Event()

        def _start() -> None:
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-c", self._worker_source],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=dict(os.environ),
                )
            except (OSError, ValueError) as exc:  # reported to the caller thread
                errors.append(exc)
                return
            if cancelled.is_set():
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5)
                return
            procs.append(proc)

        starter = threading.Thread(target=_start, daemon=True)
        starter.start()
        starter.join(timeout=max(timeout, 0.0))
        if starter.is_alive():
            cancelled.set()
            raise FuzzTimeoutError(f"worker startup timed out after {timeout}s")
        if errors:
            raise errors[0]
        proc = procs[0]
        self._proc = proc
        self._reader = threading.Thread(target=self._read_loop, args=(proc,), daemon=True)
        self._reader.start()

    def _read_loop(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.stdout is None:  # defensive guard
                return
            _drain_worker_results(proc.stdout, self._results)
        finally:
            self._reader_done.set()

    @staticmethod
    def _timeout_payload(timeout: float) -> JsonObject:
        return {
            "ok": False,
            "error_class": f"{__name__}.FuzzTimeoutError",
            "error_message": f"Parse timed out after {timeout}s",
            "duration_ms": timeout * 1000,
        }

    def _restart_for_timeout(self, timeout: float) -> None:
        with contextlib.suppress(FuzzTimeoutError):
            self._restart(timeout)

    def _read_response(
        self,
        proc: subprocess.Popen[bytes],
        deadline: float,
        timeout: float,
    ) -> JsonObject:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._restart_for_timeout(timeout)
                return self._timeout_payload(timeout)
            try:
                return self._results.get(timeout=min(remaining, _READ_POLL_SECONDS))
            except queue.Empty:
                if proc.poll() is None or not self._reader_done.is_set():
                    continue
                try:
                    return self._results.get_nowait()
                except queue.Empty:
                    try:
                        self._restart(timeout)
                    except FuzzTimeoutError:
                        return self._timeout_payload(timeout)
                    return _worker_failure("worker process died before responding")

    def parse(self, source: bytes | str, timeout: float) -> JsonObject:
        """Parse *source* in the worker, enforcing a hard *timeout*."""
        timeout_payload = self._timeout_payload(timeout)
        deadline = time.monotonic() + timeout
        proc = self._proc
        if proc is None or proc.stdin is None:
            try:
                self._restart(timeout)
            except FuzzTimeoutError:
                return timeout_payload
            proc = self._proc
        if proc is None or proc.stdin is None:  # spawn always succeeds or raises
            return _worker_failure("worker failed to spawn")
        data = source.encode("cp1252", errors="replace") if isinstance(source, str) else source
        message = _WORKER_HEADER.pack(len(data)) + data
        write_error: list[BaseException | None] = [None]
        stdin = proc.stdin

        def _write() -> None:
            try:
                stdin.write(message)
                stdin.flush()
            except (OSError, ValueError) as exc:  # reported to the caller thread
                write_error[0] = exc

        writer = threading.Thread(target=_write, daemon=True)
        writer.start()
        writer.join(timeout=max(deadline - time.monotonic(), 0.0))
        if writer.is_alive():
            self._restart_for_timeout(timeout)
            return timeout_payload
        if write_error[0] is not None:
            try:
                self._restart(timeout)
            except FuzzTimeoutError:
                return timeout_payload
            return _worker_failure("worker process died")
        return self._read_response(proc, deadline, timeout)

    def _restart(self, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> None:
        with self._lock:
            self._close()
            self._drain_results()
            self._spawn(timeout)

    def _drain_results(self) -> None:
        while True:
            try:
                self._results.get_nowait()
            except queue.Empty:
                return

    def _close(self) -> None:
        proc = self._proc
        self._proc = None
        reader = self._reader
        self._reader = None
        if proc is not None:
            with contextlib.suppress(OSError):  # defensive cleanup
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):  # SIGKILL always reaps
                proc.wait(timeout=5)
            if proc.stdin is not None:
                with contextlib.suppress(OSError, AttributeError):
                    proc.stdin.close()
        if reader is not None and reader.is_alive():
            # Killing the child closed the write end of stdout, so the reader
            # reaches EOF without a timeout race.
            reader.join()
        if proc is not None and proc.stdout is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdout.close()
        self._reader_done.set()

    def close(self) -> None:
        with self._lock:
            self._close()


_default_worker_lock = threading.Lock()
_default_worker_handle: _FuzzWorker | None = None
_default_worker_source_key: str | None = None


def _default_worker(timeout: float = DEFAULT_TIMEOUT_SECONDS) -> _FuzzWorker:
    global _default_worker_handle, _default_worker_source_key
    with _default_worker_lock:
        worker = _default_worker_handle
        if worker is None or _default_worker_source_key != _WORKER_SOURCE:
            if worker is not None:
                worker.close()
            worker = _FuzzWorker(spawn_timeout=timeout)
            _default_worker_handle = worker
            _default_worker_source_key = _WORKER_SOURCE
        return worker


def close_default_worker() -> None:
    """Close the shared worker used by :func:`fuzz_parse_text`."""
    global _default_worker_handle, _default_worker_source_key
    with _default_worker_lock:
        worker = _default_worker_handle
        _default_worker_handle = None
        _default_worker_source_key = None
    if worker is not None:
        worker.close()


atexit.register(close_default_worker)


def _reconstruct_error(error_class: str, message: str) -> Exception:
    """Recreate an exception from its ``module.Class`` path and message.

    Real exception constructors (e.g. Lark's ``UnexpectedToken``) have
    non-trivial signatures, so a shim subclass whose ``__init__`` only calls
    ``Exception.__init__`` is used. ``isinstance`` checks against the original
    class therefore still pass while the message is preserved.
    """
    if not error_class or "." not in error_class:
        return RuntimeError(message or error_class or "fuzz failure")
    module_name, _, class_name = error_class.rpartition(".")
    try:
        module = __import__(module_name, fromlist=[class_name])
        cls = getattr(module, class_name)

        def _message_only_init(self: Exception, msg: str) -> None:
            Exception.__init__(self, msg)

        if isinstance(cls, type) and issubclass(cls, Exception):
            shim: type[Exception] = type(
                f"Reconstructed{class_name}",
                (cls,),
                {"__init__": _message_only_init, "__str__": Exception.__str__},
            )
            return shim(message)
    except (ImportError, AttributeError, TypeError):
        pass
    return RuntimeError(message or error_class)


def _as_float(value: object) -> float:
    if isinstance(value, int | float):
        return float(value)
    return 0.0


def _as_summary(value: object) -> FuzzSummary | None:
    """Build a :class:`FuzzSummary` from a worker payload, or ``None``."""
    try:
        payload = require_json_object(value)
    except ValueError:
        return None
    root_name = payload.get("root_name")
    node_count = payload.get("node_count")
    if not isinstance(root_name, str) or not isinstance(node_count, int):
        return None
    return FuzzSummary(root_name=root_name, node_count=node_count)


def _result_from_raw(raw: JsonObject, input_desc: str) -> FuzzResult:
    if not bool(raw.get("ok")):
        error = _reconstruct_error(str(raw.get("error_class") or ""), str(raw.get("error_message") or ""))
        return FuzzResult(
            input_desc=input_desc,
            success=False,
            result=None,
            error=error,
            duration_ms=_as_float(raw.get("duration_ms", 0.0)),
        )
    return FuzzResult(
        input_desc=input_desc,
        success=True,
        result=_as_summary(raw.get("summary")),
        error=None,
        duration_ms=_as_float(raw.get("duration_ms", 0.0)),
    )


def _run_with_timeout(
    source: bytes | str,
    timeout: float,
) -> tuple[FuzzSummary | None, Exception | None, float]:
    start = time.perf_counter()
    try:
        worker = _default_worker(timeout)
    except FuzzTimeoutError as exc:
        return None, exc, timeout * 1000
    raw = worker.parse(source, timeout)
    error: Exception | None = None
    result: FuzzSummary | None = None
    if not bool(raw.get("ok")):
        error = _reconstruct_error(str(raw.get("error_class") or ""), str(raw.get("error_message") or ""))
    else:
        result = _as_summary(raw.get("summary"))
    duration = _as_float(raw.get("duration_ms", (time.perf_counter() - start) * 1000))
    return result, error, duration


def fuzz_parse_bytes(
    data: bytes,
    input_desc: str | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> FuzzResult:
    """Parse raw SattLine bytes through the public byte entry point."""
    if input_desc is None:
        input_desc = f"bytes({len(data)})"
    result, error, duration_ms = _run_with_timeout(data, timeout)
    return FuzzResult(
        input_desc=input_desc,
        success=error is None,
        result=result,
        error=error,
        duration_ms=duration_ms,
    )


def fuzz_parse_text(
    source: str,
    input_desc: str | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> FuzzResult:
    if input_desc is None:
        input_desc = f"text({len(source)} chars)"
    result, error, duration_ms = _run_with_timeout(source, timeout)
    return FuzzResult(
        input_desc=input_desc,
        success=error is None,
        result=result,
        error=error,
        duration_ms=duration_ms,
    )


def collect_corpus_inputs(
    corpus_dir: pathlib.Path | None = None,
    *,
    include_valid: bool = True,
    include_invalid: bool = True,
    include_edge_cases: bool = True,
    include_retired: bool = True,
    include_semantic: bool = True,
    max_files: int | None = None,
) -> list[tuple[str, bytes]]:
    """Return ``(path, raw_bytes)`` for every selected corpus fixture.

    Files are read as bytes so the fuzz worker parses them through
    ``parse_source_bytes``; an unreadable fixture raises instead of being
    silently skipped.
    """
    if corpus_dir is None:
        default_corpus = CORPUS_DIR
        if default_corpus is None:
            return []
        corpus_dir = default_corpus
    subdirs: list[pathlib.Path] = []
    if include_valid:
        subdirs.append(corpus_dir / "valid")
    if include_invalid:
        subdirs.append(corpus_dir / "invalid")
    if include_edge_cases:
        subdirs.append(corpus_dir / "edge_cases")
    if include_retired:
        subdirs.append(corpus_dir / "retired")
    if include_semantic:
        local_semantic = corpus_dir / "semantic"
        default_corpus = CORPUS_DIR
        if local_semantic.exists():
            subdirs.append(local_semantic)
        elif (
            default_corpus is not None
            and corpus_dir.resolve() == default_corpus.resolve()
            and SEMANTIC_DIR is not None
            and SEMANTIC_DIR.exists()
        ):
            subdirs.append(SEMANTIC_DIR)

    inputs: list[tuple[str, bytes]] = []
    for subdir in subdirs:
        if not subdir.exists():
            continue
        for file_path in sorted(subdir.glob("*.s")):
            inputs.append((str(file_path), file_path.read_bytes()))
    if max_files is not None:
        inputs = inputs[:max_files]
    return inputs


def fixture_category(file_path: str | pathlib.Path, corpus_dir: pathlib.Path | None = None) -> str:
    """Return the fixture category (``valid``, ``invalid``, ... ) for *file_path*."""
    path = pathlib.Path(file_path).resolve()
    if corpus_dir is None:
        default_corpus = CORPUS_DIR
        if default_corpus is None:
            return "unknown"
        base = default_corpus.resolve()
    else:
        base = corpus_dir.resolve()
    semantic = SEMANTIC_DIR.resolve() if SEMANTIC_DIR is not None else None
    if semantic is not None and path.is_relative_to(semantic):
        return "semantic"
    try:
        relative = path.relative_to(base)
    except ValueError:
        return "unknown"
    return relative.parts[0] if relative.parts else "unknown"


def run_corpus_regression(
    corpus_dir: pathlib.Path | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_files: int | None = None,
) -> list[FuzzResult]:
    inputs = collect_corpus_inputs(corpus_dir, max_files=max_files)
    results: list[FuzzResult] = []
    worker = _FuzzWorker()
    try:
        for file_path, content in inputs:
            category = fixture_category(file_path, corpus_dir)
            raw = worker.parse(content, timeout)
            results.append(_result_from_raw(raw, f"corpus:{category}/{pathlib.Path(file_path).name}"))
    finally:
        worker.close()
    return results


def generate_random_text(
    length: int = 100,
    *,
    seed: int | None = None,
) -> str:
    rng = random.Random(seed) if seed is not None else random  # nosec B311
    tokens = [
        "PROGRAM",
        "ENDPROGRAM",
        "ModuleTypeDef",
        "SubModule",
        "EndModuletype",
        "SingleModule",
        "EndModule",
        "EQUATION:",
        "ENDEQUATION",
        "SEQUENCE:",
        "ENDSEQUENCE",
        "Step",
        "Transition",
        "VAR",
        "END_VAR",
        ":=",
        ";",
        ",",
        "(",
        ")",
        ".",
        "TRUE",
        "FALSE",
        "AND",
        "OR",
        "NOT",
        "IF",
        "THEN",
        "ELSE",
        "END_IF",
        "123",
        "3.14",
        "'hello'",
        '"world"',
        "x",
        "y",
        "z",
        "Result",
        "State",
        "\n",
        " ",
        "\t",
    ]
    result: list[str] = []
    current_length = 0
    while current_length < length:
        remaining_length = length - current_length
        fitting_tokens = [token for token in tokens if len(token) <= remaining_length]
        # Single-character tokens are always in the table, so remaining_length
        # of at least one guarantees a fit.
        # Fuzz harness intentionally uses non-cryptographic randomness.
        token = rng.choice(fitting_tokens)  # nosec B311
        result.append(token)
        current_length += len(token)
    return "".join(result)


_STRUCTURED_HEADER = (
    '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-04-23-12:00:00.000, name: FuzzUnit"\n'
)
_STRUCTURED_TYPES = ("integer", "real", "boolean", "string", "duration", "time")
_STRUCTURED_EXPRESSIONS = (
    "A",
    "B",
    "A + B",
    "A - 1",
    "A > B",
    "True",
    "False",
    '"text"',
    "A AND B",
    "IF A > B THEN A ELSE B ENDIF",
)


def generate_structured_program(seed: int | None = None) -> str:
    """Generate a grammar-aware source skeleton with random declarations and statements."""
    rng = random.Random(seed) if seed is not None else random  # nosec B311
    variables: list[str] = []
    declarations: list[str] = []
    for index in range(rng.randint(1, 5)):
        name = f"Var{index}"
        datatype = rng.choice(_STRUCTURED_TYPES)
        variables.append(name)
        declarations.append(f"   {name}: {datatype};")
    statements = [f"{rng.choice(variables)} = {rng.choice(_STRUCTURED_EXPRESSIONS)};" for _ in range(rng.randint(0, 4))]
    if rng.random() < 0.4:
        statements.append("IF True THEN\n      A = 1;\n   ENDIF;")
    statements = [statement.replace("A", variables[0]).replace("B", variables[-1]) for statement in statements]
    return (
        _STRUCTURED_HEADER
        + "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "LOCALVARIABLES\n"
        + "\n".join(declarations)
        + "\nModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "".join(f"      {statement}\n" for statement in statements)
        + "ENDDEF (*BasePicture*);\n"
    )


def run_random_fuzz(
    rounds: int = 100,
    *,
    text_length: int = 100,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    seed: int | None = None,
) -> list[FuzzResult]:
    """Parse *rounds* random inputs and return one result per round.

    Passing *seed* makes the whole run reproducible: each round uses
    ``seed + i`` and the result description carries that per-round seed, so a
    failing case can be replayed with ``generate_random_text(text_length,
    seed=<seed from input_desc>)`` or ``generate_structured_program(seed)``.
    Even rounds use a grammar-aware structured skeleton; odd rounds use token
    soup.
    """
    results: list[FuzzResult] = []
    worker = _FuzzWorker()
    try:
        for i in range(rounds):
            round_seed = None if seed is None else seed + i
            if i % 2 == 0:
                source = generate_structured_program(seed=round_seed)
            else:
                source = generate_random_text(text_length, seed=round_seed)
            raw = worker.parse(source, timeout)
            desc = f"random:seed={round_seed}" if round_seed is not None else f"random:{i}"
            results.append(_result_from_raw(raw, desc))
    finally:
        worker.close()
    return results


def assert_no_crashes(results: list[FuzzResult]) -> None:
    crashes = [r for r in results if r.error and not _is_expected_parse_error(r.error)]
    if crashes:
        messages = "\n".join(f"  - {r.input_desc}: {type(r.error).__name__}: {r.error}" for r in crashes[:5])
        raise AssertionError(f"{len(crashes)} crash(es) detected:\n{messages}")


def assert_no_timeouts(results: list[FuzzResult]) -> None:
    timeouts = [r for r in results if isinstance(r.error, FuzzTimeoutError)]
    if timeouts:
        messages = "\n".join(f"  - {r.input_desc}: {r.duration_ms:.1f}ms" for r in timeouts[:5])
        raise AssertionError(f"{len(timeouts)} timeout(s) detected:\n{messages}")


def _is_expected_parse_error(error: Exception) -> bool:
    """True only for *expected* invalid-input errors.

    Broad built-in exceptions such as ``ValueError``/``SyntaxError`` are NOT
    considered expected: an internal transformer or parser bug raising one must
    be treated as a fuzz failure.
    """
    return isinstance(error, UnexpectedInput | PreprocessError | UnicodeDecodeError)


def is_expected_parse_error(error: Exception) -> bool:
    return _is_expected_parse_error(error)
