"""The ``sattline`` command line: a JSON-first wrapper over the parser library.

The CLI adds no semantics. Every command maps onto a documented library call
(``parse_and_validate``, ``parse_source_text``) and emits one shape of finding,
so an agent needs neither Python glue nor a lookup table:

* ``sattline check`` — decode, parse and validate; findings are sentences with a
  location and an optional ``help:`` line.
* ``sattline parse`` — the structure of one unit (summary, or the AST as JSON).
* ``sattline query`` — one structural question (symbols, references, writers,
  callers, graph/interact objects, sequences).
* ``sattline search``: conservative structural pattern search over a project.
* ``sattline review``: compact source-preserving structural rows with exact
  original source slices.
* ``sattline project`` — load a tree: programs, artifacts and dependency edges.
* ``sattline facts``: query one policy-free project fact family.
* ``sattline contract``: summarize one module definition or concrete instance.
* ``sattline graphics`` — a graphics companion's bindings and scan messages.
* ``sattline decode`` — a compact/coded source as plain text.
* ``sattline diff`` — the findings and structural counts that moved between two
  versions of a unit.
* ``sattline corpus`` — batch triage over a source tree.
* ``sattline rules``: the validation rule registry, with id, name, status, summary.
* ``sattline version`` — tool and JSON schema versions.

Exit codes are the contract: ``0`` clean, ``1`` findings, ``2`` usage/input,
``3`` internal error, ``130`` interrupted. A consumer that closes the output
pipe early (``sattline check ... | head``) stops the report and exits ``2``:
the stream that would carry an explanation is the one that closed. Output is
plain text unless ``--json``, ``--jsonl``, or ``--sarif`` is given, and a
traceback is only printed under ``--debug``. No command edits a
source tree: there is no ``--fix``, no network access and no watch mode. The
``project`` command does write its parser cache unless ``--no-cache`` is given.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import logging
import os
import sys
import traceback
from collections.abc import Callable, Iterable, Sequence
from importlib import import_module
from typing import NoReturn, Protocol, TypeVar, overload, runtime_checkable

from sattline_parser.__version__ import __version__

from ._errors import CliError
from ._exit import ExitCode
from ._metadata import COMMAND_NAMES, COMMAND_SPECS, SubparserRegistry
from ._text import sanitize_text

__all__ = ["build_parser", "main"]


def __getattr__(name: str) -> object:
    """Expose a command module lazily for callers that import it through the CLI."""
    if name not in COMMAND_NAMES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(f"{__package__}.cmds.{name}")
    globals()[name] = module
    return module


_PROGRAM = "sattline"
_DESCRIPTION = "Parse, validate and inspect SattLine sources (JSON-first)."
_LIBRARY_LOGGER = "sattline_parser"
_DEBUG_LOG_FORMAT = "debug: %(message)s"

#: ``EDQUOT`` is absent from some platforms; fall back to the disk-full code.
_DISK_FULL_ERRNO = int(vars(errno).get("EDQUOT", errno.ENOSPC))


@runtime_checkable
class _ReconfigurableStream(Protocol):
    """A text stream that can switch its encoding error handler."""

    errors: str
    reconfigure: Callable[..., None]


class _UsageError(Exception):
    """Raised instead of ``argparse``'s ``SystemExit`` so ``main`` owns the exit code."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


@runtime_checkable
class _CommandModule(Protocol):
    """The registration hook a command module exposes."""

    def register(self, subparsers: SubparserRegistry) -> None: ...


class _SingleParserRegistry:
    """Hand a command module's registration call back to its lazy parser."""

    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self._parser = parser

    def add_parser(self, *_args: object, **_kwargs: object) -> argparse.ArgumentParser:
        return self._parser


_NamespaceT = TypeVar("_NamespaceT")


class _LazyParser(_Parser):
    """A subcommand parser that loads its command module on first use."""

    _loaded: bool = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        command = self.prog.rsplit(" ", 1)[-1]
        module = import_module(f"{__package__}.cmds.{command}")
        if not isinstance(module, _CommandModule):
            raise RuntimeError(f"CLI command module {command!r} has no register function")
        module.register(_SingleParserRegistry(self))
        self._loaded = True

    @overload
    def parse_known_args(
        self,
        args: Iterable[str] | None = None,
        namespace: None = None,
    ) -> tuple[argparse.Namespace, list[str]]: ...

    @overload
    def parse_known_args(self, args: Iterable[str] | None, namespace: _NamespaceT) -> tuple[_NamespaceT, list[str]]: ...

    @overload
    def parse_known_args(self, *, namespace: _NamespaceT) -> tuple[_NamespaceT, list[str]]: ...

    def parse_known_args(
        self,
        args: Iterable[str] | None = None,
        namespace: _NamespaceT | None = None,
    ) -> tuple[argparse.Namespace | _NamespaceT, list[str]]:
        self._ensure_loaded()
        if namespace is None:
            return super().parse_known_args(args)
        return super().parse_known_args(args, namespace)

    def format_help(self) -> str:
        self._ensure_loaded()
        return super().format_help()

    def format_usage(self) -> str:
        self._ensure_loaded()
        return super().format_usage()


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser (also the ``--help`` surface).

    Each subcommand parser loads its command module only when that command is
    selected, so top-level help and ``version`` need no command module.
    """
    parser = _Parser(prog=_PROGRAM, description=_DESCRIPTION)
    parser.add_argument(
        "--version",
        action="version",
        version=f"{_PROGRAM} {__version__}",
        help="print the tool version and exit",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print loader progress, the parser failure log, and a traceback for internal errors",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        required=True,
        parser_class=_LazyParser,
    )
    for spec in COMMAND_SPECS:
        subparsers.add_parser(spec.name, help=spec.help)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    reconfigured = _make_output_encoding_safe()
    try:
        code = _dispatch(argv)
        # A short report fits the buffer, so its EPIPE or ENOSPC can surface only
        # during the interpreter's exit flush. Flush here, where the exit code can
        # still be the documented output-problem code instead of 120.
        try:
            sys.stdout.flush()
        except Exception as exc:
            if _is_output_stream_error(exc):
                _discard_stdout()
                return int(ExitCode.USAGE)
            raise
        return code
    finally:
        _restore_output_encoding(reconfigured)


def _is_output_stream_error(exc: BaseException) -> bool:
    """Whether *exc* means the output stream could not accept the report.

    POSIX reports a closed pipe as ``BrokenPipeError``, Windows as a generic
    ``OSError`` with ``EINVAL``, and a full device as ``ENOSPC``. All three are
    output problems, which the CLI contract reports as exit 2.
    """
    if isinstance(exc, BrokenPipeError):
        return True
    return isinstance(exc, OSError) and exc.errno in {
        errno.EPIPE,
        errno.EINVAL,
        errno.ENOSPC,
        _DISK_FULL_ERRNO,
    }


def _make_output_encoding_safe() -> list[tuple[_ReconfigurableStream, str]]:
    """Stop a character the stream cannot encode from becoming an internal error.

    The library represents an undefined byte inside a comment as U+FFFD, which
    a cp1252 stream cannot encode. ``backslashreplace`` keeps the report intact:
    for JSON a replaced character is written as ``\\ufffd``, which parses back to
    the same character, and for text it stays readable instead of raising.

    The previous error handler of each stream is returned so ``main`` restores
    it for a caller that embeds the CLI.
    """
    changed: list[tuple[_ReconfigurableStream, str]] = []
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, _ReconfigurableStream) or not callable(stream.reconfigure):
            # A caller that embeds the CLI may pass a stream without a codec.
            continue
        original = stream.errors
        with contextlib.suppress(OSError, ValueError):
            stream.reconfigure(errors="backslashreplace")
            changed.append((stream, original))
    return changed


def _restore_output_encoding(changed: Sequence[tuple[_ReconfigurableStream, str]]) -> None:
    """Restore the error handlers changed by :func:`_make_output_encoding_safe`."""
    for stream, errors in changed:
        with contextlib.suppress(OSError, ValueError):
            stream.reconfigure(errors=errors)


def _install_parser_log_handler() -> logging.Handler:
    """Send the library's parser-failure log to stderr, for ``--debug`` only.

    Without a handler the package logger falls back to ``logging.lastResort``,
    which writes the same record (and its traceback) whether or not the caller
    asked for it. The CLI owns logging, so it installs a handler under
    ``--debug`` and removes it afterwards.
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_DEBUG_LOG_FORMAT))
    logging.getLogger(_LIBRARY_LOGGER).addHandler(handler)
    return handler


def _usage_help_target(arguments: Sequence[str]) -> str:
    """The command-specific help hint for a parse failure, when a command is named."""
    for token in arguments:
        if token.startswith("-"):
            continue
        if token in COMMAND_NAMES:
            return f"{_PROGRAM} {token} --help"
        break
    return f"{_PROGRAM} --help"


def _dispatch(argv: Sequence[str] | None) -> int:
    parser = build_parser()
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        args = parser.parse_args(arguments)
    except _UsageError as exc:
        print(f"{_PROGRAM}: {sanitize_text(str(exc))}", file=sys.stderr)
        print(f"try '{_usage_help_target(arguments)}'", file=sys.stderr)
        return int(ExitCode.USAGE)
    handler = _install_parser_log_handler() if args.debug else None
    try:
        return int(args.handler(args))
    except CliError as exc:
        print(f"{_PROGRAM}: {sanitize_text(str(exc))}", file=sys.stderr)
        return int(ExitCode.USAGE)
    except KeyboardInterrupt:
        print(f"{_PROGRAM}: interrupted", file=sys.stderr)
        return int(ExitCode.INTERRUPTED)
    except Exception as exc:  # noqa: BLE001 - the CLI must never leak a traceback by default
        if _is_output_stream_error(exc):
            # The consumer closed the pipe. Point stdout at the null device so
            # the interpreter's exit flush cannot fail a second time and turn a
            # stopped report into exit 120.
            _discard_stdout()
            return int(ExitCode.USAGE)
        if args.debug:
            traceback.print_exc()
        print(
            f"{_PROGRAM}: internal error: {type(exc).__name__}: {sanitize_text(str(exc))}",
            file=sys.stderr,
        )
        return int(ExitCode.INTERNAL)
    finally:
        if handler is not None:
            logging.getLogger(_LIBRARY_LOGGER).removeHandler(handler)


def _discard_stdout() -> None:
    """Point the process stdout at the null device, ignoring a stream without a descriptor.

    This changes file descriptor 1, so it is only done when stdout is the
    interpreter's own ``sys.__stdout__``. An embedded caller's stream is left
    untouched.
    """
    if sys.stdout is not sys.__stdout__:
        return
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        os.dup2(devnull, sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        pass
    finally:
        os.close(devnull)
