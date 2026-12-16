"""Input resolution and path display for the CLI."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from sattline_parser.api import decode_source_bytes
from sattline_parser.preprocessing import PreprocessError, is_coded, is_compressed

from ._errors import CliError

__all__ = [
    "Source",
    "SourceDecodeError",
    "display_path",
    "encoding_name",
    "read_source",
    "read_source_path",
]

_STDIN = "-"

#: The UTF-8 byte-order mark. ``decode_source_bytes`` removes it before it
#: classifies the stream, so the CLI classifies the same slice: a marked coded
#: file is still ``coded`` even though its first bytes are the mark.
_UTF8_BOM = b"\xef\xbb\xbf"


class SourceDecodeError(CliError):
    """A source's bytes could not be decoded, as a terminal finding or row.

    ``name`` and ``detail`` are kept separate so a JSON finding can put the
    display name in ``file`` and the decoder's sentence in ``message``.
    """

    def __init__(self, *, name: str, detail: str, from_stdin: bool = False) -> None:
        super().__init__(f"{name}: {detail}")
        self.name = name
        self.detail = detail
        self.from_stdin = from_stdin


@dataclass(frozen=True, slots=True)
class Source:
    """One resolved input: its display name, parse text and on-disk flavor."""

    name: str
    text: str
    #: True when the input was a byte-coded (binary-framed) stream.
    coded: bool
    #: Length of the input as stored: bytes on disk and on stdin.
    original_length: int
    #: True when the input came from stdin, so ``--paths absolute`` keeps its
    #: synthetic name instead of inventing a filesystem path.
    from_stdin: bool = False


def encoding_name(text: str, *, coded: bool) -> str:
    """The on-disk flavor of one source: ``coded``, ``compressed``, or ``plain``.

    A byte-coded stream stays ``coded`` even when the text it decodes to is
    still marker-compressed, because the on-disk format is what a caller reads.
    """
    if coded:
        return "coded"
    return "compressed" if is_compressed(text) else "plain"


def read_source(target: str, *, name: str | None) -> Source:
    """Return the resolved :class:`Source` for a path or ``-`` for stdin.

    Files are decoded exactly like ``parse_source_file``: a byte-coded stream is
    decoded first, and plain or marker-compressed text is returned as written so
    provenance spans keep pointing into the original source. Stdin requires
    ``--stdin-name`` because every finding must be attributable to something.
    """
    if target == _STDIN:
        if name is None or not name.strip():
            raise CliError("reading from stdin requires --stdin-name so findings carry a path")
        raw = sys.stdin.buffer.read()
        return _source(raw, name, from_stdin=True)
    return read_source_path(Path(target))


def read_source_path(path: Path) -> Source:
    """Read one file into a :class:`Source`, mapping I/O problems to ``CliError``."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CliError(f"cannot read {path}: {exc.strerror or exc}") from exc
    return _source(raw, str(path), from_stdin=False)


def _source(raw: bytes, name: str, *, from_stdin: bool) -> Source:
    try:
        # The CLI reports a decode failure as its own sentence, so the library
        # must not log the same failure (and its traceback) a second time.
        text = decode_source_bytes(raw, log_failures=False)
    except UnicodeDecodeError as exc:
        raise SourceDecodeError(
            name=name,
            detail=f"not valid Windows-1252 (byte {exc.start}: {exc.reason})",
            from_stdin=from_stdin,
        ) from exc
    except PreprocessError as exc:
        raise SourceDecodeError(
            name=name,
            detail=f"cannot decode: {exc}",
            from_stdin=from_stdin,
        ) from exc
    # A leading mark is not part of the stream the decoder classifies.
    coded = is_coded(raw.removeprefix(_UTF8_BOM))
    return Source(name=name, text=text, coded=coded, original_length=len(raw), from_stdin=from_stdin)


def display_path(name: str, *, absolute: bool, stdin: bool = False) -> str:
    """Render a source name according to ``--paths``.

    A stdin name is synthetic, not a filesystem path, so it stays exactly as
    given even under ``--paths absolute``. A symlink loop cannot be resolved;
    the written name is kept rather than raising from the display helper.
    """
    if not absolute or stdin or name.startswith("<"):
        return name
    try:
        return str(Path(name).resolve(strict=True))
    except FileNotFoundError:
        try:
            return str(Path(name).resolve())
        except (OSError, RuntimeError):
            return name
    except (OSError, RuntimeError):
        return name
