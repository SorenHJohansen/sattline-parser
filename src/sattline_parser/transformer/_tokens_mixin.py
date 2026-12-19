"""Token coercion mixin for SLTransformer.

Handles grammar token-to-value conversion: STRING, NAME, numeric and boolean literals,
keywords, and terminal punctuation.
"""

from __future__ import annotations

from lark import Token

from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import FloatLiteral, IntLiteral, SourceSpan

from ._module_shared import GLOBAL_KEYWORD, GlobalKeyword, TransformSharingMixin

DEFAULT_INIT = object()
#: The ``Duration_Value`` keyword, compared by identity.
#:
#: The keyword and a quoted ``"Duration_Value"`` literal are different
#: constructs that used to be one string, so a literal could be read as the
#: keyword. An identity sentinel keeps them apart: no source text can equal it.
DURATION_VALUE_SENTINEL = object()

_TRUE_BOOL_SPELLINGS = frozenset(spelling.casefold() for spelling in const.BOOL_TRUE_SPELLINGS)
_FALSE_BOOL_SPELLINGS = frozenset(spelling.casefold() for spelling in const.BOOL_FALSE_SPELLINGS)

#: Longest source token text quoted in a transformer rejection message. A
#: rejected token can be arbitrarily long, so a message must not echo it in
#: full.
_MAX_REJECTION_TOKEN_CHARS = 64


def _bounded_token_repr(value: object) -> str:
    """Quote a token value, truncating an oversized spelling."""
    text = str(value)
    if len(text) > _MAX_REJECTION_TOKEN_CHARS:
        text = text[:_MAX_REJECTION_TOKEN_CHARS] + "..."
    return repr(text)


def token_span(tok: Token) -> SourceSpan | None:
    """Return the source span of ``tok``, or ``None`` when it carries no position."""
    # Token.__slots__ always define these (None when unset), so direct
    # attribute access is cheaper than getattr and equally safe.
    line = tok.line
    column = tok.column
    start_pos = tok.start_pos
    end_pos = tok.end_pos
    if (
        isinstance(line, int)
        and isinstance(column, int)
        and line > 0
        and column > 0
        and isinstance(start_pos, int)
        and isinstance(end_pos, int)
    ):
        return SourceSpan(start=start_pos, end=end_pos, line=line, column=column)
    return None


class TokensMixin(TransformSharingMixin):
    """Mixin providing token and terminal coercion methods."""

    def NAME(self, tok: Token) -> str:
        """Grammar NAME terminal -> string."""
        return str(tok)

    def STRING(self, tok: Token) -> str:
        """Grammar STRING terminal -> string (strip quotes, unescape)."""
        s = str(tok)
        # STRING includes quotes; "" inside is an escaped quote
        inner = s[1:-1] if len(s) >= 2 and s[0] == '"' and s[-1] == '"' else s
        return inner.replace('""', '"').rstrip("\n")

    def STRING_CRLF(self, tok: Token) -> str:
        """Grammar STRING_CRLF terminal -> string (strip opening quote, drop trailing CR/LF)."""
        s = str(tok)
        # Token is "content\r\n — no closing quote, so strip leading " and trailing newlines
        inner = s[1:] if s.startswith('"') else s
        return inner.replace('""', '"').rstrip("\r\n")

    def _token_span(self, tok: Token) -> SourceSpan | None:
        return self._shared_token_span(tok)

    def SIGNED_INT(self, tok: Token) -> IntLiteral:
        """Grammar SIGNED_INT terminal -> IntLiteral with source span.

        Clamps to the documented 32-bit signed range [INT_MIN, INT_MAX] and keeps
        the token text in ``written``, so a diagnostic can quote the source
        spelling of a literal whose stored value is clamped.
        """
        raw_text = str(tok)
        overflow = False
        try:
            raw = int(raw_text.replace("_", ""))
        except ValueError:
            # CPython limits int() to 4300 digits by default. A longer literal
            # is lexically valid and must clamp like a shorter out-of-range one.
            overflow = True
            raw = const.INT_MIN if raw_text.lstrip().startswith("-") else const.INT_MAX
        bounded = max(const.INT_MIN, min(const.INT_MAX, raw))
        return IntLiteral(bounded, self._token_span(tok), clamped=overflow or bounded != raw, written=raw_text)

    def SIGNED_INT_NOTAIL(self, tok: Token) -> IntLiteral:
        """Grammar SIGNED_INT_NOTAIL terminal -> IntLiteral (no trailing coordinates)."""
        return self.SIGNED_INT(tok)

    def REAL(self, tok: Token) -> FloatLiteral:
        """Grammar REAL terminal -> FloatLiteral with source span.

        Clamps magnitude to the documented REAL_MAX and keeps the token text in
        ``written`` for the same reason as ``SIGNED_INT``.
        """
        raw_text = str(tok)
        raw = float(raw_text.replace("_", ""))
        clamped = max(-const.REAL_MAX, min(const.REAL_MAX, raw)) if raw != 0.0 else raw
        return FloatLiteral(clamped, self._token_span(tok), clamped=clamped != raw, written=raw_text)

    def REAL_NOTAIL(self, tok: Token) -> FloatLiteral:
        """Grammar REAL_NOTAIL terminal -> FloatLiteral (no trailing coordinates)."""
        return self.REAL(tok)

    def BOOL(self, tok: Token) -> bool:
        """Grammar BOOL terminal -> bool.

        ``On``/``Off`` are equivalent to ``True``/``False``. The spelling is
        matched case-insensitively because the scanner folds keyword case; the
        AST still stores a plain bool.
        """
        s = str(tok).casefold()
        if s in _TRUE_BOOL_SPELLINGS:
            return True
        if s in _FALSE_BOOL_SPELLINGS:
            return False
        raise ValueError(f"BOOL expected one of {const.BOOL_TRUE_SPELLINGS + const.BOOL_FALSE_SPELLINGS}; got: {tok}")

    def BOOL_NOTAIL(self, tok: Token) -> bool:
        """Grammar BOOL_NOTAIL terminal -> bool (no trailing coordinates)."""
        return self.BOOL(tok)

    def STRING_NOTAIL(self, tok: Token) -> str:
        """Grammar STRING_NOTAIL terminal -> string (no trailing coordinates)."""
        return self.STRING(tok)

    # Keywords we care about as flags

    def GLOBAL_KW(self, _tok: object) -> GlobalKeyword:  # "GLOBAL"
        """Grammar GLOBAL_KW keyword -> its own payload, distinct from ``True``."""
        return GLOBAL_KEYWORD

    def CONST_KW(self, _tok: object) -> str:
        """Grammar CONST_KW keyword -> modifier string."""
        return const.GRAMMAR_VALUE_CONST_KW

    def STATE_KW(self, _tok: object) -> str:
        """Grammar STATE_KW keyword -> modifier string."""
        return const.GRAMMAR_VALUE_STATE_KW

    def OPSAVE_KW(self, _tok: object) -> str:
        """Grammar OPSAVE_KW keyword -> modifier string."""
        return const.GRAMMAR_VALUE_OPSAVE_KW

    def SECURE_KW(self, _tok: object) -> str:
        """Grammar SECURE_KW keyword -> modifier string."""
        return const.GRAMMAR_VALUE_SECURE_KW

    # DEFAULT in init

    def DEFAULT(self, _tok: object) -> object:
        """Grammar DEFAULT terminal -> DEFAULT_INIT sentinel."""
        return DEFAULT_INIT

    # ``:=`` and the optional Duration_Value inside opt_var_init

    def ASSIGN_INIT_VALUE(self, _tok: object) -> None:
        """Grammar ASSIGN_INIT_VALUE (:=) punctuation -> None (filtered out)."""
        return None

    def DURATION_VALUE(self, _tok: object) -> object:
        """Grammar DURATION_VALUE terminal -> identity sentinel.

        A sentinel rather than the keyword string: a quoted
        ``"Duration_Value"`` literal is a plain ``str`` and must never be read
        as the keyword.
        """
        return DURATION_VALUE_SENTINEL

    def DATECODE_PREFIX(self, _tok: object) -> None:
        """Grammar DATECODE_PREFIX terminal (``DateCode_``) -> filtered out.

        The attribute is a fixed scanner keyword, not a free ``NAME`` followed
        by an integer, so it must not reach the AST.
        """
        return None

    def sl_datecode(self, items: list[object]) -> int:
        """Grammar sl_datecode rule -> int datecode."""
        for it in items:
            if isinstance(it, Token) and it.type == const.KEY_SL_DATECODE:
                try:
                    return int(it.value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid {const.KEY_SL_DATECODE} value: {_bounded_token_repr(it.value)}") from exc
            if isinstance(it, int):
                return it
        raise ValueError(f"sl_datecode expected int or {const.KEY_SL_DATECODE} Token; got: {items}")
