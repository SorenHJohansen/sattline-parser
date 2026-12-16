"""Parse-error representation, description, and logging for parser-core.

A parse failure is described as a *sentence* about the source, not as a dump of
Lark's internals: ``unexpected 'is'; expected 'Invocation' or a comment`` rather
than ``Unexpected token Token('NAME', 'is') ... Expected one of: INVOCATION``.
Terminal names are rendered through the resolved grammar, so an expectation is
reported in the spelling a source would use (``';'``, ``'ENDDEF'``) or as a
friendly phrase for pattern terminals (``a name``, ``a number``).

:class:`ParseErrorDetails` also carries the structured parts (``found``,
``expected``, ``hint`` and ``source_line``) so a caller can render its own
diagnostic without parsing prose.
"""

from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from lark.exceptions import UnexpectedCharacters, UnexpectedEOF, UnexpectedInput, UnexpectedToken

from sattline_parser._lark_errors import ParseErrorFields, parse_error_fields
from sattline_parser.source_document import is_remapped, split_source_lines

if TYPE_CHECKING:
    from sattline_parser.source_document import SourceDocument

#: Exceptions that mean "this source could not be parsed", as opposed to a
#: defect in the parser itself. Every layer that turns a failed parse into a
#: finding shares this tuple, so one broken file is classified the same way by
#: ``sattline check`` and by the project loader.
#:
#: ``PreprocessError`` and ``UnicodeError`` are ``ValueError`` subclasses, so the
#: tuple is effectively ``(LarkError, ValueError, OSError)``.
#: :class:`SourceTooDeepError` is an ``UnexpectedInput`` subclass and is
#: therefore covered by the first entry. ``RuntimeError`` is deliberately
#: absent: it marks a parser defect (a transformer returning the wrong type),
#: not invalid input, and propagates as a traceback so a defect is never
#: reported as a broken source.
PARSE_FAILURES: tuple[type[Exception], ...] = (
    UnexpectedInput,  # grammar/matcher/transform failures reach the caller as UnexpectedInput
    ValueError,  # preprocess and transformer value errors (PreprocessError included)
    UnicodeError,  # undecodable source outside a comment body
    OSError,  # unreadable file
)

__all__ = [
    "PARSE_FAILURES",
    "ParseErrorDetails",
    "SourceTooDeepError",
    "_log_parser_failure",  # imported by source_io as the internal failure logger
    "describe_parse_error",
    "source_line_at",
]

log = logging.getLogger("sattline_parser")


class SourceTooDeepError(UnexpectedInput):
    """The parsed structure is nested deeper than the parser supports.

    Subclasses :class:`UnexpectedInput` so every layer that already classifies
    invalid input (CLI findings, the project loader, the fuzz harness, and the
    Atheris targets) treats an over-deep source as a parse failure rather than
    a parser crash. When a position is supplied it is in the original source,
    matching every other parse failure the public API exposes.
    """

    line: int
    column: int
    pos_in_stream: int | None

    def __init__(
        self,
        limit: int,
        *,
        line: int | None = None,
        column: int | None = None,
        pos_in_stream: int | None = None,
    ) -> None:
        self.limit = limit
        if line is not None:
            self.line = line
        if column is not None:
            self.column = column
        self.pos_in_stream = pos_in_stream
        super().__init__(f"the parsed structure is nested too deeply to analyze safely (limit {limit} levels)")

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        """Preserve ``limit`` and the position fields across pickling."""
        fields = parse_error_fields(self)
        return (
            _rebuild_source_too_deep,
            (self.limit, fields.line, fields.column, fields.pos_in_stream),
        )


def _rebuild_source_too_deep(
    limit: int,
    line: int | None,
    column: int | None,
    pos_in_stream: int | None,
) -> SourceTooDeepError:
    return SourceTooDeepError(limit, line=line, column=column, pos_in_stream=pos_in_stream)


@dataclass(frozen=True, slots=True)
class ParseErrorDetails:
    """A described parse failure.

    ``message`` is the human/agent-facing text (sentence, optional ``help:``
    hint, then the source line and caret). The remaining fields expose the same
    information structurally for tools.
    """

    message: str
    line: int | None = None
    column: int | None = None
    #: The first line of ``message``: a sentence about the source, with no
    #: ``help:`` line and no source excerpt.
    sentence: str = ""
    #: The text that was not accepted; ``None`` at end of input.
    found: str | None = None
    #: What the grammar expected there, in source spelling where one exists.
    expected: tuple[str, ...] = ()
    #: One actionable sentence when the expectation pattern is recognised.
    hint: str | None = None
    #: The original source line at ``line`` (without the caret), when known.
    source_line: str | None = None


#: ``TERMINAL.10:   definition`` in the resolved grammar.
_TERMINAL_DEF_RE = re.compile(r"^(?P<name>[A-Z][A-Z0-9_]*)(?:\.[0-9]+)?:[ \t]*(?P<definition>.+?)[ \t]*$", re.MULTILINE)
#: ``";"`` — punctuation terminals keep their literal spelling.
_QUOTED_TERMINAL_RE = re.compile(r'^"(?P<text>[^"\\]+)"$')
#: ``/(?i:ENDDEF(?![...]))/``: a single keyword literal after case folding.
#: An alternation terminal such as ``BOOL`` has several spellings and must not
#: collapse to its first alternative.
_CASE_FOLDED_KEYWORD_RE = re.compile(
    r"^/\(\?i:(?P<text>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\(\?!\[[^\]]*\]\)|\(\?:\(\?!\[[^\]]*\]\)\|\(\?=\\d\)\))"
    r"\)/$"
)
#: Friendly names for terminals that are patterns, not literal spellings.
#: Every variant a parser state can expect is listed, including the ``_NOTAIL``
#: twins, so a real failure never names a Lark terminal.
_TERMINAL_DISPLAY = {
    "NAME": "a name",
    "REAL": "a number",
    "REAL_NOTAIL": "a number",
    "SIGNED_INT": "an integer",
    "SIGNED_INT_NOTAIL": "an integer",
    "STRING": "a string",
    "STRING_NOTAIL": "a string",
    "STRING_CRLF": "a string",
    "BOOL": "a boolean",
    "BOOL_NOTAIL": "a boolean",
    "COMMENT_START": "a comment",
    "COMMENT_TEXT": "a comment",
    "STATE_SUFFIX": "a state suffix (':New' or ':Old')",
    "SL_DATECODE": "a date code",
}
#: Lark names anonymous punctuation terminals after the character
#: (``load_grammar._TERMINAL_NAMES``) and those names are what ``expected``
#: carries, so they need a spelling too.
_PUNCTUATION_TERMINALS = {
    "SEMICOLON": ";",
    "COMMA": ",",
    "COLON": ":",
    "DOT": ".",
    "LPAR": "(",
    "RPAR": ")",
    "LSQB": "[",
    "RSQB": "]",
    "EQUAL": "=",
    "PLUS": "+",
    "MINUS": "-",
    "STAR": "*",
    "SLASH": "/",
    "QMARK": "?",
    "AMPERSAND": "&",
}
#: Terminals that are legal between any two tokens; listing them as an
#: expectation is noise rather than an actionable alternative.
_ALWAYS_ALLOWED = frozenset({"COMMENT_START"})
#: How many expectations to spell out before truncating.
_MAX_EXPECTED = 5
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@cache
def _terminal_spellings() -> dict[str, str]:
    """Terminal name -> literal spelling, read from the resolved grammar."""
    from sattline_parser.grammar.resolved import resolved_grammar  # noqa: PLC0415 - grammar loads lazily

    spellings: dict[str, str] = dict(_PUNCTUATION_TERMINALS)
    for match in _TERMINAL_DEF_RE.finditer(resolved_grammar()):
        definition = match.group("definition")
        quoted = _QUOTED_TERMINAL_RE.match(definition)
        keyword = _CASE_FOLDED_KEYWORD_RE.match(definition)
        text = quoted.group("text") if quoted is not None else (keyword.group("text") if keyword else None)
        if text is not None:
            spellings[match.group("name")] = text
    return spellings


def _terminal_label(name: str, spellings: dict[str, str]) -> str:
    spelling = spellings.get(name)
    if spelling is not None:
        return f"'{spelling}'"
    display = _TERMINAL_DISPLAY.get(name)
    if display is not None:
        return display
    # A pattern terminal that is not in the table still must not leak its Lark
    # name into the sentence. The ``_NOTAIL`` twins share their base phrase, and
    # anything else is spelled out as words ("a state suffix").
    base = name.removesuffix("_NOTAIL")
    base_display = _TERMINAL_DISPLAY.get(base)
    if base_display is not None:
        return base_display
    words = base.replace("_", " ").casefold()
    article = "an" if words[:1] in "aeiou" else "a"
    return f"{article} {words}"


def _label_order(label: str) -> tuple[bool, str]:
    # A missing ';' is by far the most common expectation, so it leads the list.
    return (label != "';'", label.casefold())


def _expected_labels(expected: Collection[str]) -> tuple[str, ...]:
    names = [name for name in expected if name not in _ALWAYS_ALLOWED]
    if not names:
        return ()
    spellings = _terminal_spellings()
    labels = sorted({_terminal_label(name, spellings) for name in names if not name.startswith("__")}, key=_label_order)
    return tuple(labels[:_MAX_EXPECTED])


def _join_labels(labels: tuple[str, ...]) -> str:
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + f" or {labels[-1]}"


def _unexpected_found(fields: ParseErrorFields) -> str | None:
    if fields.token is not None:
        if fields.token_type in {"$END", "<EOF>"}:
            return None
        text = str(fields.token)
        if not text:
            return None
        return text[:40]  # nosec B105 - token text, not a credential
    return fields.char


def _unexpected_hint(found: str | None, labels: tuple[str, ...], *, line: int | None) -> str | None:
    if found is None:
        if "';'" in labels:
            return "the unit ends before a required ';'; the last construct is incomplete"
        return "the unit ends unexpectedly; the last construct is incomplete"
    if line is not None and line <= 3 and "a string" in labels:
        return "a unit starts with three quoted header lines (syntax version, original file date, program date)"
    words = [label[1:-1] for label in labels if label.startswith("'") and _WORD_RE.fullmatch(label[1:-1])]
    if _WORD_RE.fullmatch(found) and words:
        closest = difflib.get_close_matches(found, words, n=1, cutoff=0.8)
        if closest:
            return f"did you mean '{closest[0]}'?"
    return None


def _unexpected_description(exc: UnexpectedInput) -> tuple[str, str | None, tuple[str, ...], str | None]:
    """``(sentence, hint, expected labels, found)`` for a parse failure."""
    fields = parse_error_fields(exc)
    found = _unexpected_found(fields)
    labels = _expected_labels(fields.expected)
    if found is None:
        sentence = "unexpected end of file" if isinstance(exc, (UnexpectedEOF, UnexpectedToken)) else "unexpected input"
    elif isinstance(exc, UnexpectedCharacters):
        sentence = f"unexpected character {found!r}"
    else:
        sentence = f"unexpected {found!r}"
    if labels:
        sentence = f"{sentence}; expected {_join_labels(labels)}"
    return sentence, _unexpected_hint(found, labels, line=fields.line), labels, found


def _mapped_error_position(exc: UnexpectedInput, source_document: SourceDocument) -> int | None:
    """Map an UnexpectedInput's ``pos_in_stream`` to an original offset.

    When a ``source_document`` is supplied and the exception has not already
    been remapped (e.g. by ``sattline_parser.source_document.remap_parse_error``),
    the exception's ``pos_in_stream`` (an offset in the normalized text) is
    translated to an offset in the original source.
    """
    if is_remapped(exc):
        return None
    pos = parse_error_fields(exc).pos_in_stream
    if pos is None:
        return None
    return source_document.map_position(pos)


def _context_at(source_text: str, pos: int, span: int = 40) -> str:
    """The source line around *pos*, with a caret under the reported character.

    A line ends at CRLF, LF, or a lone CR, the rule
    :meth:`~sattline_parser.source_document.SourceDocument.line_col` applies, so
    the window and the caret agree with the reported line and excerpt. Lark's
    own ``get_context`` ends a line at LF only, which would widen a lone-CR
    document's window across several physical lines.
    """
    before = source_text[max(pos - span, 0) : pos]
    before = before[max(before.rfind("\n"), before.rfind("\r")) + 1 :]
    tail = source_text[pos : pos + span]
    breaks = [index for index in (tail.find("\n"), tail.find("\r")) if index != -1]
    after = tail[: min(breaks)] if breaks else tail
    return before + after + "\n" + " " * len(before.expandtabs()) + "^\n"


def describe_parse_error(
    exc: Exception,
    source_text: str | None = None,
    *,
    source_document: SourceDocument | None = None,
) -> ParseErrorDetails:
    """Describe a parse failure, reporting positions in the *original* source.

    ``source_text`` must be the original (un-preprocessed) source. It may be
    ``None`` when only the exception's own position is available, as when a
    project load error carries a parse failure as its cause: the details then
    keep ``line`` and ``column`` but have no excerpt. When ``source_text`` and
    ``source_document`` are both supplied and the exception position is in
    normalized (decoded) coordinates, the reported line/column are mapped back
    to the original source and the excerpt is taken from the original text.
    """
    fields = parse_error_fields(exc)
    line = fields.line
    column = fields.column
    if isinstance(exc, UnexpectedInput):
        position = fields.pos_in_stream
        mapped: int | None = None
        if source_document is not None:
            mapped = _mapped_error_position(exc, source_document)
        if source_text is None:
            context = ""
        elif mapped is not None and source_document is not None:
            line, column = source_document.line_col(mapped)
            context = _context_at(source_text, mapped).rstrip()
        elif isinstance(position, int):
            # The position is already in ``source_text``'s coordinates: the
            # error was remapped into the original source, or no document was
            # supplied and the text is the parsed text.
            context = _context_at(source_text, position).rstrip()
        else:
            context = exc.get_context(source_text, span=40).rstrip()
        if isinstance(exc, SourceTooDeepError):
            if line is None:
                context = ""
            sentence = f"the parsed structure is nested too deeply to analyze safely (limit {exc.limit} levels)"
            hint = "split the expression into intermediate variables or reduce the nesting"
            expected = ()
            found = None
        else:
            sentence, hint, expected, found = _unexpected_description(exc)
        parts = [sentence]
        if hint is not None:
            parts.append(f"help: {hint}")
        if context:
            parts.append(context)
        return ParseErrorDetails(
            message="\n".join(parts),
            line=line,
            column=column,
            sentence=sentence,
            found=found,
            expected=expected,
            hint=hint,
            source_line=_source_line(source_text, line) if source_text is not None else None,
        )
    return ParseErrorDetails(message=str(exc), line=line, column=column, sentence=str(exc))


def _source_line(source_text: str, line: int | None) -> str | None:
    """The original source line at ``line`` (1-based), when it exists.

    Lines end at CRLF, LF, or a lone CR, the line-break rule the grammar's
    string terminals and the compressed scanner use, and the rule
    :meth:`SourceDocument.line_col` applies to an original-source offset. Using
    one definition keeps a reported line and its excerpt on the same text. A
    form feed, a vertical tab, and the other ``str.splitlines`` separators are
    ordinary content and never start a line.
    """
    if not isinstance(line, int) or line < 1:
        return None
    lines = split_source_lines(source_text)
    if line > len(lines):
        return None
    return lines[line - 1]


def source_line_at(source_text: str, line: int | None) -> str | None:
    """The original source line at ``line`` (1-based), when it exists.

    This is the public spelling of the excerpt lookup every diagnostic uses.
    See :func:`_source_line` for the line-splitting rule.
    """
    return _source_line(source_text, line)


def _failure_details(
    exc: Exception,
    source_text: str | None = None,
    source_document: SourceDocument | None = None,
) -> ParseErrorDetails:
    return describe_parse_error(exc, source_text, source_document=source_document)


def _log_parser_failure(
    *,
    stage: str,
    exc: Exception,
    source_text: str | None = None,
    source_path: Path | None = None,
    source_document: SourceDocument | None = None,
) -> None:
    details = _failure_details(exc, source_text, source_document)
    path_text = str(source_path) if source_path is not None else None
    location_text = ""
    if details.line is not None and details.column is not None:
        location_text = f" (line {details.line}, column {details.column})"
    elif details.line is not None:
        location_text = f" (line {details.line})"
    path_suffix = f" for {path_text}" if path_text is not None else ""
    log.error(
        "Parser %s failure%s%s: %s",
        stage,
        path_suffix,
        location_text,
        details.message,
        extra={
            "parser_stage": stage,
            "parser_path": path_text,
            "parser_line": details.line,
            "parser_column": details.column,
            "parser_context": details.message,
        },
        exc_info=(type(exc), exc, exc.__traceback__),
    )


#: Internal alias for modules that call the failure logger. The leading
#: underscore name stays in ``__all__`` for existing internal importers.
log_parser_failure = _log_parser_failure
