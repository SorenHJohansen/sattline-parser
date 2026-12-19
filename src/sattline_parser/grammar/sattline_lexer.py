"""Contextual lexical analysis with structural (* ... *) comment support.

SattLine comments may nest and may occur at virtually any parser state.
A plain :class:`lark.lexer.ContextualLexer` cannot handle them because the
LALR state machine merges "inside a comment" and "awaiting the next entry"
states, so trailing code would lex as comment text.

This module registers :class:`SattLineLexer` through the ``_plugins`` hook as
the ``ContextualLexer``. It tracks a comment-depth counter *per lexer run*:

* depth ``0``: delegate to the normal per-state contextual lexer.
* depth ``> 0``: delegate to a dedicated comment scanner that only recognizes
  ``COMMENT_START`` / ``COMMENT_END`` / ``COMMENT_TEXT`` and is oblivious to
  the parser state. Nested comments increment the depth; ``COMMENT_END``
  decrements it.

The depth is a generator-local variable inside :meth:`SattLineLexer.lex`. The
lexer instance is shared by the cached parser across parses, so the depth must
never be stored on ``self``: concurrent parses would otherwise corrupt each
other's nested-comment state.

To keep the merged LALR states safe, ``COMMENT_TEXT`` is removed from every
per-state accepted-terminal set. ``COMMENT_START`` is accepted in every state,
so a comment opener in a position the grammar does not allow reaches the parser
as ``(*`` and the diagnostic names it. The fallback root lexer keeps both
delimiters, so a rejected ``*)`` is reported as the comment end rather than as
the ``*`` that MULTIPLY matches on its own.

States are deduplicated by their effective accepted terminal set. Lark keys
its contextual lexer cache on every accepted grammar symbol, including
nonterminals it later filters out, so two states with identical terminal sets
previously got separate ``BasicLexer`` objects. Per-state lexer validation is
deferred to the root and comment lexer, which validate the same terminals with
one full-set collision check. Scanner regexes are built from one precompiled
pattern per accepted terminal at first use and promoted to a single combined
pattern after enough matches, so a single parse pays only for the terminals it
touches while a long-lived process still reaches the combined scanner.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Generator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from types import ModuleType
from typing import Protocol, cast

from lark.common import LexerConf
from lark.exceptions import UnexpectedCharacters, UnexpectedToken
from lark.lexer import (
    AbstractBasicLexer,
    BasicLexer,
    CallChain,
    ContextualLexer,
    LexerState,
    PatternRE,
    PatternStr,
    Scanner,
    TerminalDef,
    Token,
    UnlessCallback,
)
from lark.parsers.lalr_parser_state import ParserState
from lark.utils import TextSlice

from sattline_parser.grammar.constants import (
    BOOL_SPELLINGS,
    COMMENT_TERMINALS,
    GRAMMAR_VALUE_DEFAULT,
    TOKEN_COMMENT_END,
    TOKEN_COMMENT_START,
    TOKEN_COMMENT_TEXT,
    TOKEN_DATECODE_PREFIX,
    TOKEN_NAME,
)

__all__ = ["SattLineLexer", "compact_provenance"]

#: Folded spellings the compressor writes raw because they are literal values and
#: not keywords. They stay literals even in a coded source.
_RAW_LITERAL_WORDS = frozenset(spelling.casefold() for spelling in BOOL_SPELLINGS) | {GRAMMAR_VALUE_DEFAULT.casefold()}

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
#: What may follow a raw ``DateCode_`` prefix and still make it the keyword half
#: of the ``DATECODE_PREFIX SL_DATECODE`` pair. The datecode rule starts with a
#: number, and the ignored whitespace between two tokens may sit in between.
_DATECODE_FOLLOW_RE = re.compile(r"[ \t\r\n]*\d")

#: ``predicate(start, end)`` -> True when the normalized span came from a decoded
#: compact code. Set per parse by :func:`compact_provenance`.
_Provenance = Callable[[int, int], bool]
_PROVENANCE: ContextVar[_Provenance | None] = ContextVar("sattline_compact_provenance", default=None)


@contextmanager
def compact_provenance(predicate: _Provenance | None) -> Generator[None]:
    """Mark the parse that follows as coded (compact) or plain.

    The parser and its lexer are cached and shared, so the provenance is a
    context-local value rather than lexer state. In coded mode a raw word is an
    identifier even when it spells a keyword; the lexer therefore only accepts a
    keyword token when the decoder produced it.
    """
    handle = _PROVENANCE.set(predicate)
    try:
        yield
    finally:
        _PROVENANCE.reset(handle)


#: Terminals that must never be lexed by a per-state (code) lexer.
_COMMENT_BODY_TERMINALS = frozenset({TOKEN_COMMENT_END, TOKEN_COMMENT_TEXT})

#: Matches before an adaptive scanner promotes its per-terminal patterns to a
#: single combined pattern. A short parse only pays for terminals it touches;
#: a long-lived parser still reaches the faster combined scanner.
_SCANNER_PROMOTION_THRESHOLD = 256


class _RegexMatch(Protocol):
    """The matched slice and group name a compiled scanner pattern returns."""

    lastgroup: str

    def group(self, group: int = 0) -> str: ...


class _CompiledRegex(Protocol):
    """The compiled-pattern slice of the configured regex module."""

    def match(self, text: str, pos: int, endpos: int) -> _RegexMatch | None: ...

    def fullmatch(self, text: str) -> _RegexMatch | None: ...


class _AdaptiveScanner(Scanner):
    """Scanner that compiles per-terminal patterns first and combines later.

    Lark's ``Scanner`` compiles one combined alternation per configuration on
    first use. Many configurations in one parse share most terminals, yet each
    combined regex string is unique, so the regex module cannot reuse its
    compiled patterns. Matching the same terminal patterns one at a time hits
    the regex module's own pattern cache across configurations and skips the
    combined compilation entirely for short parses.

    The per-terminal patterns stay in Lark's terminal order, so the first mres
    that matches is the same branch the combined alternation selects. After
    ``_SCANNER_PROMOTION_THRESHOLD`` match calls the scanner replaces the list
    with the standard combined form, restoring full-scan throughput for a
    long-lived process. Promotion only replaces the immutable mres list, so
    concurrent parses sharing the cached parser observe either complete form.
    """

    def __init__(
        self,
        terminals: list[TerminalDef],
        g_regex_flags: int,
        re_: ModuleType,
        use_bytes: bool,
    ) -> None:
        self.terminals = terminals
        self.g_regex_flags = g_regex_flags
        self.re_ = re_
        self.use_bytes = use_bytes
        self.allowed_types = {terminal.name for terminal in terminals}
        self._mres: list[_CompiledRegex] = self._individual_mres(terminals)
        self._matches = 0
        self._combined = False

    def _compile_pattern(self, pattern: str | bytes) -> _CompiledRegex:
        compiled: _CompiledRegex = self.re_.compile(pattern, self.g_regex_flags)
        return compiled

    def _individual_mres(self, terminals: list[TerminalDef]) -> list[_CompiledRegex]:
        patterns: list[_CompiledRegex] = []
        for terminal in terminals:
            source = f"(?P<{terminal.name}>{terminal.pattern.to_regexp()})"
            pattern: str | bytes = source.encode("latin-1") if self.use_bytes else source
            patterns.append(self._compile_pattern(pattern))
        return patterns

    def _combined_mres(self, terminals: list[TerminalDef], max_size: int) -> list[_CompiledRegex]:
        patterns: list[_CompiledRegex] = []
        remaining = terminals
        while remaining:
            source = "|".join(
                f"(?P<{terminal.name}>{terminal.pattern.to_regexp()})" for terminal in remaining[:max_size]
            )
            pattern: str | bytes = source.encode("latin-1") if self.use_bytes else source
            try:
                compiled = self._compile_pattern(pattern)
            except AssertionError:
                if max_size <= 1:
                    raise
                return self._combined_mres(remaining, max_size // 2)
            patterns.append(compiled)
            remaining = remaining[max_size:]
        return patterns

    def _record_match(self) -> None:
        if self._combined:
            return
        self._matches += 1
        if self._matches < _SCANNER_PROMOTION_THRESHOLD:
            return
        self._combined = True
        self._mres = self._combined_mres(self.terminals, len(self.terminals))

    def match(self, text: TextSlice[str], pos: int) -> tuple[str, str] | None:
        self._record_match()
        for pattern in self._mres:
            matched = pattern.match(text.text, pos, text.end)
            if matched is not None:
                return matched.group(0), matched.lastgroup
        return None

    def fullmatch(self, text: str) -> str | None:
        self._record_match()
        for pattern in self._mres:
            matched = pattern.fullmatch(text)
            if matched is not None:
                return matched.lastgroup
        return None


def _token_type_predicate(expected: str) -> Callable[[Token], bool]:
    """A callback guard matching a token's terminal type against *expected*."""

    def matches(token: Token) -> bool:
        return token.type == expected

    return matches


def _create_unless_callbacks(
    terminals: Collection[TerminalDef],
    g_regex_flags: int,
    regex_module: ModuleType,
    use_bytes: bool,
) -> tuple[list[TerminalDef], dict[str, Callable[[Token], Token]]]:
    """Build Lark's embedded-string callbacks without compiling combined scanners.

    This mirrors ``lark.lexer._create_unless`` over the public pattern classes,
    using the adaptive scanner for each unless matcher.
    """
    ordered = list(terminals)
    regex_terminals: list[tuple[TerminalDef, PatternRE]] = []
    string_terminals: list[tuple[TerminalDef, PatternStr]] = []
    for terminal in ordered:
        pattern = terminal.pattern
        if isinstance(pattern, PatternRE):
            regex_terminals.append((terminal, pattern))
        elif isinstance(pattern, PatternStr):
            string_terminals.append((terminal, pattern))
    embedded: set[TerminalDef] = set()
    callbacks: dict[str, Callable[[Token], Token]] = {}
    for regex_terminal, regex_pattern in regex_terminals:
        unless: list[TerminalDef] = []
        for string_terminal, string_pattern in string_terminals:
            if string_terminal.priority != regex_terminal.priority:
                continue
            spelling = string_pattern.value
            matched = regex_module.match(regex_pattern.to_regexp(), spelling, g_regex_flags)
            if matched is None or str(matched.group(0)) != spelling:
                continue
            unless.append(string_terminal)
            if set(string_pattern.flags) <= set(regex_pattern.flags):
                embedded.add(string_terminal)
        if unless:
            callbacks[regex_terminal.name] = UnlessCallback(
                _AdaptiveScanner(unless, g_regex_flags, regex_module, use_bytes)
            )
    kept = [terminal for terminal in ordered if terminal not in embedded]
    return kept, callbacks


class _AdaptiveBasicLexer(BasicLexer):
    """Basic lexer whose scanner defers combined-regex compilation."""

    def _build_scanner(self) -> Scanner:
        terminals, callbacks = _create_unless_callbacks(
            self.terminals,
            self.g_regex_flags,
            self.re,
            self.use_bytes,
        )
        self.callback = callbacks
        for token_type, callback in self.user_callbacks.items():
            existing = self.callback.get(token_type)
            if existing is None:
                self.callback[token_type] = callback
            else:
                self.callback[token_type] = CallChain(
                    existing,
                    callback,
                    _token_type_predicate(token_type),
                )
        return _AdaptiveScanner(terminals, self.g_regex_flags, self.re, self.use_bytes)


class _TextLexerState(Protocol):
    """The text-bearing shape of a ``LexerState`` built from a string grammar."""

    text: TextSlice[str]


def _lexer_source_text(lexer_state: LexerState) -> str:
    """Return the text the lexer is scanning.

    Lark types ``LexerState.text`` as ``TextSlice[Unknown]``; the contextual
    lexer is only ever built from a ``str`` grammar, so the slice is a str one.
    """
    state = cast(_TextLexerState, lexer_state)
    return state.text.text


def _retype_raw_keyword(token: Token, token_type: str, text: str, position: int) -> str:
    """Retype a keyword token that the source spelled raw in a coded file to NAME.

    Coded mode decodes fixed-width ``#NN`` codes as keywords and never
    reclassifies a raw word, so in a decoded document a word token is only a
    keyword when the decoder produced its characters. Raw literal
    spellings (``True``/``False``/``On``/``Off``/``Default``) are values the
    compressor always writes unencoded, so they stay as they are.

    A raw ``DateCode_`` is the one exception among keywords: its grammar rule is
    ``DATECODE_PREFIX SL_DATECODE``, so the prefix is the keyword half of a pair
    whose other half is a number. When a digit follows *position* in *text*, the
    pair is kept and the prefix stays a keyword; otherwise the prefix is an
    ordinary identifier. The question is asked of the text rather than of a
    lexed-ahead token, so the parser stays in charge of the lexer state, and the
    match starts at an offset instead of a copy, so the cost stays independent
    of the remaining text.
    """
    predicate = _PROVENANCE.get()
    if predicate is None or token_type == TOKEN_NAME:
        return token_type
    spelling = str(token)
    if _WORD_RE.match(spelling) is None or spelling.casefold() in _RAW_LITERAL_WORDS:
        return token_type
    start = token.start_pos
    end = token.end_pos
    if not isinstance(start, int) or not isinstance(end, int):
        return token_type
    if predicate(start, end):
        return token_type
    if token_type == TOKEN_DATECODE_PREFIX and _DATECODE_FOLLOW_RE.match(text, position):
        return token_type
    token.type = TOKEN_NAME
    return TOKEN_NAME


class SattLineLexer(ContextualLexer):
    """ContextualLexer that models structural (* ... *) comments."""

    BasicLexer = _AdaptiveBasicLexer

    def __init__(
        self,
        conf: LexerConf,
        states: dict[int, Collection[str]],
        always_accept: Collection[str] = (),
    ) -> None:
        accepted_always = {*always_accept, TOKEN_COMMENT_START}
        ignored = set(conf.ignore)
        terminals_by_name = conf.terminals_by_name
        # Normalise each state to the terminals that actually shape its lexer.
        # Lark's cache key includes nonterminals and post-filter terminals, so
        # states differing only there used to duplicate a BasicLexer and its
        # scanner. Comments are handled by the dedicated comment lexer, ignore
        # and always-accept terminals are added below for every state.
        normalised_states = {
            state: [
                name
                for name in accepts
                if name in terminals_by_name
                and name not in _COMMENT_BODY_TERMINALS
                and name not in ignored
                and name not in accepted_always
            ]
            for state, accepts in states.items()
        }
        lexers_by_terminals: dict[frozenset[str], AbstractBasicLexer] = {}
        self.lexers: dict[int, AbstractBasicLexer] = {}
        for state, accepts in normalised_states.items():
            key = frozenset(accepts)
            lexer = lexers_by_terminals.get(key)
            if lexer is None:
                lexer_conf = copy(conf)
                effective = key | ignored | accepted_always
                lexer_conf.terminals = [terminals_by_name[name] for name in effective if name in terminals_by_name]
                # The root and comment lexers validate every terminal once,
                # including the full-set collision check. Per-state lexers only
                # need their sorted terminal lists until first use.
                lexer_conf.skip_validation = True
                lexer = self.BasicLexer(lexer_conf)
                lexers_by_terminals[key] = lexer
            self.lexers[state] = lexer

        # The fallback root lexer keeps both delimiters so a rejected ``*)`` is
        # reported as the comment end it spells rather than as the ``*`` that
        # MULTIPLY matches on its own. Comment text stays out: text without an
        # opener is not a token in code context.
        self._root_conf = copy(conf)
        self._root_conf.terminals = [term for term in conf.terminals if term.name != TOKEN_COMMENT_TEXT]
        self.root_lexer: AbstractBasicLexer = self.BasicLexer(self._root_conf)

        comment_conf = copy(conf)
        comment_conf.terminals = [terminals_by_name[name] for name in sorted(COMMENT_TERMINALS)]
        # WS must stay inside COMMENT_TEXT so a whole comment body lexes as a
        # single text run instead of being split by the ignore rule.
        comment_conf.ignore = ()
        self._comment_lexer: AbstractBasicLexer = self.BasicLexer(comment_conf)

    def lex(self, lexer_state: LexerState, parser_state: ParserState[int]) -> Iterator[Token]:
        # Per-run depth: this generator runs once per parse, and the lexer
        # instance is shared by the cached parser, so instance state would leak
        # between concurrent parses.
        comment_depth = 0
        # Compact provenance is fixed for the whole run (``compact_provenance``
        # wraps the parse), so the presence flag is read once here to skip the
        # keyword retype entirely for a plain source. The retype helper reads
        # the predicate again for each candidate token, because the predicate is
        # context-local and a nested parse may have replaced it.
        retype = _PROVENANCE.get() is not None
        # The lexer's text slice is fixed for the whole run; only the line
        # counter advances, so the text is read once and the datecode lookahead
        # starts at the current offset instead of copying the remainder.
        source_text = _lexer_source_text(lexer_state) if retype else ""
        try:
            while True:
                if comment_depth > 0:
                    token = self._comment_lexer.next_token(lexer_state, parser_state)
                else:
                    token = self.lexers[parser_state.position].next_token(lexer_state, parser_state)
                token_type = token.type
                if retype and comment_depth == 0:
                    token_type = _retype_raw_keyword(token, token_type, source_text, lexer_state.line_ctr.char_pos)
                if token_type == TOKEN_COMMENT_START:
                    comment_depth += 1
                elif token_type == TOKEN_COMMENT_END:
                    comment_depth -= 1
                yield token
        except EOFError:
            pass
        except UnexpectedCharacters as exc:
            # In the contextual lexer, UnexpectedCharacters can mean the
            # terminal is defined but not accepted in the current context.
            # Fall back to the global lexer to produce a nicer error.
            try:
                last_token = lexer_state.last_token
                token = self.root_lexer.next_token(lexer_state, parser_state)
                raise UnexpectedToken(
                    token,
                    exc.allowed,
                    state=parser_state,
                    token_history=[last_token],
                    terminals_by_name=self.root_lexer.terminals_by_name,
                ) from exc
            except UnexpectedCharacters:
                raise exc from None
