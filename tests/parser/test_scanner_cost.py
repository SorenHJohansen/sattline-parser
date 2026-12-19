"""Focused tests for scanner deduplication, adaptive compilation, and warmup."""

from __future__ import annotations

from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Protocol, runtime_checkable

import pytest
import regex as _regex
from lark import Token
from lark.common import LexerConf
from lark.exceptions import UnexpectedInput
from lark.lexer import (
    LexerState,
    Pattern,
    PatternRE,
    PatternStr,
    Scanner,
    TerminalDef,
)
from lark.utils import TextSlice

from sattline_parser import source_io
from sattline_parser.grammar import sattline_lexer as lexer_module
from sattline_parser.grammar.sattline_lexer import (
    SattLineLexer,
    _AdaptiveBasicLexer,
    _AdaptiveScanner,
    _CompiledRegex,
    _create_unless_callbacks,
)
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.source_io import build_lark_parser

from .._typing_support import assert_isinstance, invalid_value


@runtime_checkable
class _Frontend(Protocol):
    lexer: SattLineLexer


@runtime_checkable
class _ConfiguredLexer(Protocol):
    terminals: Collection[TerminalDef]
    _scanner: object | None


class _ScannerProtocol(Protocol):
    def match(self, text: TextSlice[str], pos: int) -> tuple[str, str] | None: ...

    def fullmatch(self, text: str) -> str | None: ...


class _AlwaysFailingCombinedScanner(_AdaptiveScanner):
    """Scanner whose combined compilation always hits a group limit."""

    fail_combined = False

    def _compile_pattern(self, pattern: str | bytes) -> _CompiledRegex:
        if self.fail_combined:
            raise AssertionError("too many groups")
        return super()._compile_pattern(pattern)


class _OpaquePattern(Pattern):
    """A pattern type outside the two Lark scanner categories."""

    type = "opaque"

    def to_regexp(self) -> str:
        return "x"

    @property
    def min_width(self) -> int:
        return 1

    @property
    def max_width(self) -> int:
        return 1


def _sorted_terminals(terminals: list[TerminalDef]) -> list[TerminalDef]:
    return sorted(
        terminals,
        key=lambda terminal: (
            -terminal.priority,
            -terminal.pattern.max_width,
            -len(terminal.pattern.value),
            terminal.name,
        ),
    )


def _match_at(scanner: _ScannerProtocol, text: str, pos: int) -> tuple[str, str] | None:
    return scanner.match(TextSlice(text, 0, len(text)), pos)


def _fullmatch(scanner: _ScannerProtocol, text: str) -> str | None:
    return scanner.fullmatch(text)


class _FlakyCombinedScanner(_AdaptiveScanner):
    """Adaptive scanner whose first combined compile simulates a group limit."""

    fail_combined_once = True

    def _compile_pattern(self, pattern: str | bytes) -> _CompiledRegex:
        source = pattern.decode("latin-1") if isinstance(pattern, bytes) else pattern
        if self.fail_combined_once and source.count("(?P<") > 1:
            self.fail_combined_once = False
            raise AssertionError("too many groups")
        return super()._compile_pattern(pattern)


def test_parser_cache_identity_covers_kernel_grammar_interpreter_and_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = source_io._parser_cache_digest(start="start", propagate_positions=True)
    base_header = source_io._lark_cache_header(start="start", propagate_positions=True)
    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "_parser_kernel_fingerprint", lambda: "different-kernel")
        assert source_io._parser_cache_digest(start="start", propagate_positions=True) != base
    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "grammar_fingerprint", lambda: "different-grammar")
        assert source_io._parser_cache_digest(start="start", propagate_positions=True) != base
    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "sys", SimpleNamespace(version_info=(3, 99, 0)))
        assert source_io._parser_cache_digest(start="start", propagate_positions=True) != base
    with monkeypatch.context() as patch_context:
        patch_context.setattr(source_io, "_LARK_CACHE_MAGIC", b"SATTLINE-LARK-CACHE-V2 ")
        assert source_io._lark_cache_header(start="start", propagate_positions=True) != base_header


def test_sattline_lexer_deduplicates_states_by_effective_terminals() -> None:
    parser = build_lark_parser()
    frontend = assert_isinstance(parser.parser, _Frontend)
    lexer = frontend.lexer

    assert isinstance(lexer, SattLineLexer)
    state_lexers = [assert_isinstance(basic, _ConfiguredLexer) for basic in lexer.lexers.values()]
    unique = {id(lexer_for_state): lexer_for_state for lexer_for_state in state_lexers}
    effective = {frozenset(terminal.name for terminal in basic.terminals) for basic in unique.values()}

    assert len(lexer.lexers) > len(unique)
    assert len(unique) == len(effective)
    assert len(effective) < len(lexer.lexers)


def test_sattline_lexer_terms_are_last_and_lazy_before_parsing() -> None:
    parser = build_lark_parser()
    frontend = assert_isinstance(parser.parser, _Frontend)
    lexer = frontend.lexer

    root = assert_isinstance(lexer.root_lexer, _ConfiguredLexer)
    comment = assert_isinstance(lexer._comment_lexer, _ConfiguredLexer)
    assert all(terminal.name != "COMMENT_TEXT" for terminal in root.terminals)
    assert {terminal.name for terminal in comment.terminals} == {
        "COMMENT_END",
        "COMMENT_START",
        "COMMENT_TEXT",
    }
    for basic in lexer.lexers.values():
        configured = assert_isinstance(basic, _ConfiguredLexer)
        assert configured._scanner is None


def test_adaptive_scanner_matches_standard_scanner_and_promotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lexer_module, "_SCANNER_PROMOTION_THRESHOLD", 2)
    terminals = _sorted_terminals(
        [
            TerminalDef("WORD", PatternRE(r"[a-z]+")),
            TerminalDef("NUM", PatternRE(r"\d+")),
            TerminalDef("IF", PatternStr("if"), priority=1),
        ]
    )
    kept, callbacks = _create_unless_callbacks(terminals, 0, _regex, False)
    assert callbacks == {}

    adaptive = _AdaptiveScanner(kept, 0, _regex, False)
    standard = Scanner(kept, 0, _regex, False)
    text = "if foo 12"
    positions = (0, 3, 7, 10)
    for position in positions:
        assert _match_at(adaptive, text, position) == _match_at(standard, text, position)
    assert _fullmatch(adaptive, "if") == _fullmatch(standard, "if") == "IF"
    assert _fullmatch(adaptive, "??") == _fullmatch(standard, "??") is None
    assert _match_at(adaptive, "?", 0) is None

    promoted = _AdaptiveScanner(kept, 0, _regex, False)
    assert not promoted._combined
    assert _match_at(promoted, text, 0) == ("if", "IF")
    assert not promoted._combined
    assert _match_at(promoted, text, 3) == ("foo", "WORD")
    assert promoted._combined
    assert _match_at(promoted, text, 7) == ("12", "NUM")
    assert _fullmatch(promoted, "if") == "IF"
    assert _fullmatch(promoted, "?") is None


def test_adaptive_scanner_promotes_from_fullmatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lexer_module, "_SCANNER_PROMOTION_THRESHOLD", 1)
    terminals = [TerminalDef("WORD", PatternRE(r"[a-z]+"))]
    scanner = _AdaptiveScanner(terminals, 0, _regex, False)

    assert _fullmatch(scanner, "abc") == "WORD"
    assert scanner._combined
    assert scanner._matches == 1


def test_adaptive_scanner_builds_byte_patterns() -> None:
    terminals = [TerminalDef("WORD", PatternRE(r"[a-z]+"))]
    scanner = _AdaptiveScanner(terminals, 0, _regex, True)

    assert _fullmatch(scanner, invalid_value(b"abc")) == "WORD"


def test_adaptive_scanner_falls_back_to_smaller_combined_mres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lexer_module, "_SCANNER_PROMOTION_THRESHOLD", 1)
    terminals = _sorted_terminals(
        [
            TerminalDef("WORD", PatternRE(r"[a-z]+")),
            TerminalDef("NUM", PatternRE(r"\d+")),
        ]
    )
    scanner = _FlakyCombinedScanner(terminals, 0, _regex, False)

    assert _match_at(scanner, "abc", 0) == ("abc", "WORD")
    assert scanner._combined
    assert len(scanner._mres) == len(terminals)
    assert _match_at(scanner, "12", 0) == ("12", "NUM")


def test_adaptive_scanner_raises_when_even_single_pattern_hits_group_limit() -> None:
    terminals = _sorted_terminals(
        [
            TerminalDef("WORD", PatternRE(r"[a-z]+")),
            TerminalDef("NUM", PatternRE(r"\d+")),
        ]
    )
    scanner = _AlwaysFailingCombinedScanner(terminals, 0, _regex, False)
    scanner.fail_combined = True

    with pytest.raises(AssertionError, match="too many groups"):
        scanner._combined_mres(terminals, len(terminals))


def test_create_unless_callbacks_handles_embeddings_and_skips_other_patterns() -> None:
    opaque = TerminalDef("OPAQUE", _OpaquePattern("x"))
    case_insensitive = TerminalDef("CI", PatternStr("abc", flags=("i",)))
    keyword = TerminalDef("KW", PatternStr("if"))
    punctuation = TerminalDef("DOT", PatternStr("."))
    low_priority = TerminalDef("LOW", PatternStr("low"), priority=-1)
    word = TerminalDef("WORD", PatternRE(r"[a-z]+"))
    number = TerminalDef("NUM", PatternRE(r"\d+"))
    nonmatching = TerminalDef("LITERAL", PatternStr("123"))

    kept, callbacks = _create_unless_callbacks(
        [opaque, case_insensitive, keyword, punctuation, low_priority, word, number, nonmatching],
        0,
        _regex,
        False,
    )

    kept_names = [terminal.name for terminal in kept]
    assert "OPAQUE" in kept_names
    assert "KW" not in kept_names
    assert "CI" in kept_names
    assert "LOW" in kept_names
    assert "LITERAL" not in kept_names
    assert set(callbacks) == {"WORD", "NUM"}
    callback = callbacks["WORD"]
    matched = Token("WORD", "if")
    assert callback(matched) is matched
    assert matched.type == "KW"
    unmatched = Token("WORD", "ifx")
    assert callback(unmatched) is unmatched
    assert unmatched.type == "WORD"
    literal = Token("NUM", "123")
    assert callbacks["NUM"](literal) is literal
    assert literal.type == "LITERAL"


def test_create_unless_callbacks_skips_nonmatching_and_priority_differences() -> None:
    low_string = TerminalDef("LOW", PatternStr("low"), priority=-1)
    word = TerminalDef("WORD", PatternRE(r"[a-z]+"))
    mismatch = TerminalDef("MISMATCH", PatternStr("abcX"))
    punctuation = TerminalDef("PUNCT", PatternStr("!!!"))

    kept, callbacks = _create_unless_callbacks([low_string, word, mismatch, punctuation], 0, _regex, False)

    assert [terminal.name for terminal in kept] == ["LOW", "WORD", "MISMATCH", "PUNCT"]
    assert callbacks == {}


def test_adaptive_basic_lexer_chains_user_callbacks_in_both_branches() -> None:
    def _upper(token: Token) -> Token:
        return Token("UPPER", str(token))

    def _mark(token: Token) -> Token:
        return Token("MARK", str(token))

    terminals = _sorted_terminals(
        [
            TerminalDef("WORD", PatternRE(r"[a-z]+")),
            TerminalDef("KW", PatternStr("if")),
            TerminalDef("NUM", PatternRE(r"\d+")),
        ]
    )
    conf = LexerConf(
        terminals,
        _regex,
        ignore=(),
        callbacks={"WORD": _upper, "NUM": _mark},
        skip_validation=True,
    )
    lexer = _AdaptiveBasicLexer(conf)
    scanner = lexer.scanner

    assert isinstance(scanner, _AdaptiveScanner)
    word_state = LexerState(TextSlice("foo", 0, 3))
    word = lexer.next_token(word_state)
    assert (word.type, str(word)) == ("UPPER", "foo")
    keyword_state = LexerState(TextSlice("if", 0, 2))
    keyword = lexer.next_token(keyword_state)
    assert (keyword.type, str(keyword)) == ("KW", "if")
    num_state = LexerState(TextSlice("12", 0, 2))
    number = lexer.next_token(num_state)
    assert (number.type, str(number)) == ("MARK", "12")


def test_sattline_lexer_normalizes_unknown_and_always_accepted_terminals() -> None:
    terminals = _sorted_terminals(
        [
            TerminalDef("NAME", PatternRE(r"[a-z]+")),
            TerminalDef("NUM", PatternRE(r"\d+")),
            TerminalDef("WS", PatternRE(r"\s+")),
            TerminalDef("COMMENT_START", PatternStr("(*")),
            TerminalDef("COMMENT_END", PatternStr("*)")),
            TerminalDef("COMMENT_TEXT", PatternRE(r"[^*()]+")),
        ]
    )
    conf = LexerConf(terminals, _regex, ignore=("WS",), skip_validation=True)
    states: dict[int, Collection[str]] = {
        0: ["NAME", "nonterminal", "WS", "COMMENT_START", "COMMENT_END", "COMMENT_TEXT"],
        1: ["NAME"],
        2: ["NAME", "NUM"],
    }

    lexer = SattLineLexer(conf, states)

    assert lexer.lexers[0] is lexer.lexers[1] is not lexer.lexers[2]
    first = assert_isinstance(lexer.lexers[0], _ConfiguredLexer)
    second = assert_isinstance(lexer.lexers[2], _ConfiguredLexer)
    assert {terminal.name for terminal in first.terminals} == {
        "COMMENT_START",
        "NAME",
        "WS",
    }
    assert {terminal.name for terminal in second.terminals} == {
        "COMMENT_START",
        "NAME",
        "NUM",
        "WS",
    }


def test_warm_default_parser_only_requires_the_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[int] = []

    class _Basic:
        @property
        def scanner(self) -> object:
            raise AssertionError("warmup must not build scanners eagerly")

    class _Lexer:
        def __init__(self) -> None:
            self.lexers: dict[int, _Basic] = {0: _Basic()}
            self.root_lexer = _Basic()
            self._comment_lexer = _Basic()

    def _default() -> SimpleNamespace:
        requested.append(1)
        return SimpleNamespace(parser=SimpleNamespace(lexer=_Lexer()))

    def _forbidden(_parser: object) -> None:
        raise AssertionError("scanner warming belongs to first use")

    monkeypatch.setattr(source_io, "_default_parser", _default)
    monkeypatch.setattr(source_io, "_warm_lark_lexers", _forbidden)

    source_io.warm_default_parser()

    assert requested == [1]


def test_sattline_lexer_still_preserves_comments_and_context_errors() -> None:
    parser = build_lark_parser()
    source = (
        '"Syntax version 2.23, date: 2026-10-26-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-04-23-12:00:00.000, name: Main"\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (* outer (* inner *) still comment *);\n"
    )
    picture = source_io.parse_source_text(source, parser=parser, log_failures=False)
    assert picture.program_name == "Main"

    with pytest.raises(UnexpectedInput) as failure:
        source_io.parse_source_text("(* never closed", parser=parser, log_failures=False)
    assert "Unexpected" in str(failure.value)


def test_shared_parser_scanner_promotion_is_thread_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lexer_module, "_SCANNER_PROMOTION_THRESHOLD", 8)
    parser = build_lark_parser()
    source = (
        '"Syntax version 2.23, date: 2026-10-26-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-04-23-12:00:00.000, name: Shared"\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "LOCALVARIABLES\n"
        "   Value: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )

    def _parse(_index: int) -> BasePicture:
        return source_io.parse_source_text(source, parser=parser, log_failures=False)

    with ThreadPoolExecutor(max_workers=4) as pool:
        pictures = list(pool.map(_parse, range(4)))

    assert all(picture == pictures[0] for picture in pictures)
    assert pictures[0].program_name == "Shared"
