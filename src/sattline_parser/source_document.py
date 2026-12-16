"""Source provenance: mapping normalized/decoded text back to the original source.

The parser pipeline may decode/preprocess compressed SattLine text before the
Lark parser sees it. Lark therefore reports positions in the *normalized* text,
while AST spans and diagnostics must refer to the *original* source.

:class:`SourceDocument` carries the original text, the normalized text, and a
per-character map from normalized offsets back to original offsets. The mapping
distinguishes four situations:

* **Exact mappings** -- characters that exist in the original source map to
  their exact original offset.
* **Generated characters** -- inserted text with no exact source equivalent
  (for example a trailing ``;`` injected by the decoder) maps to the
  first-class :data:`GENERATED` marker (:class:`Generated`, value ``-1``) and
  is *anchored* to the nearest preceding real source offset when a position or
  range is requested. A generated character never claims an exact original
  position of its own.
* **Anchor positions** -- generated characters and end-of-input boundaries map
  through their nearest real source character (the anchor). Generated text
  inside a span is covered by the anchor's original range.
* **Deleted source regions** -- original text removed by the preprocessor has
  no normalized counterpart and therefore no map entries. A range spanning the
  surviving text around a deleted region necessarily includes the deleted
  region in its original-range result; the map never invents a position for
  deleted text itself.

The per-character map is ``tuple[int, ...]``; every entry is either a real
original offset (``>= 0``) or the :data:`GENERATED` sentinel. The sentinel is
a distinct type rather than a bare ``-1`` so code that builds or rewrites maps
can tell "this character was inserted by the preprocessor" apart from an
ordinary offset value, and so a generated character can never be mistaken for
(and never silently becomes) a real source position.

Spans use the half-open model ``[start, end)`` in both coordinate systems, so
an end offset equal to the length of a text is a valid boundary. A normalized
offset at or past the end of the normalized text maps to the original boundary
just after the last real source character, never to the position of the final
character.
"""

from __future__ import annotations

import re
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from weakref import WeakSet

from lark import Token, Tree
from lark.exceptions import UnexpectedCharacters, UnexpectedInput
from lark.tree import Meta

from sattline_parser._lark_errors import parse_error_fields, set_parse_error_context, set_parse_error_position

__all__ = [
    "GENERATED",
    "Generated",
    "SourceDocument",
    "is_remapped",
    "mark_remapped",
    "remap_parse_error",
    "remap_tree_to_original",
    "split_source_lines",
]

#: Parse failures whose positions already refer to the original source.
_REMAPPED: WeakSet[Exception] = WeakSet()


def mark_remapped(exc: Exception) -> None:
    """Record that ``exc`` already carries original-source coordinates."""
    _REMAPPED.add(exc)


def is_remapped(exc: Exception) -> bool:
    """Whether ``exc`` was already remapped into original-source coordinates."""
    return exc in _REMAPPED


class Generated(int):
    """First-class provenance marker for generated (inserted) characters.

    A generated character has no exact original-source offset. In the
    per-character source map it is stored as this distinct type with value
    ``-1``; :class:`SourceDocument` anchors it to the nearest real source
    character when a position or range is requested. Subclassing ``int`` keeps
    the map compatible with offset arithmetic and ``>= 0`` checks while giving
    generated provenance a verifiable, first-class type (``isinstance(entry,
    Generated)``), so a generated character is never conflated with a real
    offset merely because it occupies a position in the normalized text.
    """

    __slots__ = ()

    def __new__(cls) -> Generated:
        return int.__new__(cls, -1)

    def __repr__(self) -> str:
        return "GENERATED"


GENERATED = Generated()

#: One line break: CRLF, LF, or a lone CR. The same rule decides where a line
#: ends for the grammar's string terminals, the compressed scanner, the coded
#: decoder, and ``render_ide_text``, so a source document's line and column
#: must use it too.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")

#: A CR that is not the first half of CRLF, so it ends a line on its own.
_LONE_CR_RE = re.compile(r"\r(?!\n)")


def split_source_lines(text: str) -> tuple[str, ...]:
    """Split *text* at CRLF, LF, or a lone CR, dropping the terminators.

    One trailing terminator produces a final empty line, exactly like
    ``text.split("\\n")`` does, so an offset at end of input is a boundary on
    the line after the last terminator.
    """
    return tuple(_LINE_BREAK_RE.split(text))


def _line_starts(text: str) -> tuple[int, ...]:
    starts = [0]
    for match in _LINE_BREAK_RE.finditer(text):
        starts.append(match.end())
    return tuple(starts)


def _build_compact_char_map(char_map: Iterable[object], original_length: int) -> array[int]:
    """Validate *char_map* and store it as a compact signed array.

    A real entry is an original character offset, and a forward walk never
    visits an offset twice or goes back. A map that breaks either rule makes
    ``map_range`` return an inverted or zero-width span, so the constructor
    refuses it instead of letting a diagnostic point at the wrong text. Only
    :data:`GENERATED` (a :class:`Generated` instance) may spell a generated
    entry; a bare ``-1`` is not a magic value.
    """
    compact = array("q")
    previous = -1
    for index, value in enumerate(char_map):
        if isinstance(value, Generated):
            compact.append(-1)
            continue
        if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value >= original_length:
            raise ValueError(
                f"char_map[{index}] = {value!r} is outside original_text (length {original_length}); "
                f"a real entry is an offset into the original source, and generated text uses GENERATED"
            )
        if value <= previous:
            raise ValueError(
                f"char_map must be strictly increasing: char_map[{index}] = {value} does not follow {previous}"
            )
        previous = value
        compact.append(value)
    return compact


def _validate_compact_char_map(compact: array[int], original_length: int) -> None:
    """Reject a compact map that breaks the offset invariants."""
    previous = -1
    for index, value in enumerate(compact):
        if value == -1:
            continue
        if value < 0 or value >= original_length:
            raise ValueError(
                f"char_map[{index}] = {value!r} is outside original_text (length {original_length}); "
                f"a real entry is an offset into the original source, and generated text uses GENERATED"
            )
        if value <= previous:
            raise ValueError(
                f"char_map must be strictly increasing: char_map[{index}] = {value} does not follow {previous}"
            )
        previous = value


def _mapped_position(
    compact: array[int],
    indices: array[int],
    values: array[int],
    norm_offset: int,
) -> int | None:
    if norm_offset < 0:
        return None
    if norm_offset >= len(compact):
        return int(values[-1]) + 1 if len(values) else 0
    value = compact[norm_offset]
    if value >= 0:
        return int(value)
    slot = bisect_left(indices, norm_offset) - 1
    return int(values[slot]) if slot >= 0 else 0


def _mapped_range(
    compact: array[int],
    indices: array[int],
    values: array[int],
    original_length: int,
    norm_start: int,
    norm_end: int,
) -> tuple[int, int]:
    norm_start = max(norm_start, 0)
    norm_end = max(norm_end, 0)
    if norm_start >= norm_end:
        position = _mapped_position(compact, indices, values, norm_start)
        pos = 0 if position is None else position
        return pos, pos
    position = _mapped_position(compact, indices, values, norm_start)
    start = 0 if position is None else position
    slot = bisect_left(indices, norm_end) - 1
    if slot >= 0 and int(indices[slot]) >= norm_start:
        end = int(values[slot]) + 1
    else:
        following = bisect_left(indices, norm_end)
        end = int(values[following]) + 1 if following < len(indices) else original_length
    return start, end


class SourceDocument:
    """Original text, normalized text, and the mapping between the two.

    :attr:`char_map` maps each character offset of ``normalized_text`` to the
    corresponding offset in ``original_text``, or :data:`GENERATED` when the
    character was produced by the preprocessor (inserted/generated text). It is
    ``None`` when no map was materialized, which is what an identity document
    carries. A document whose normalized text differs from its original text
    must supply a map; omitting one would silently claim the two texts have the
    same offsets. A map is validated at construction: every real entry must be
    an offset inside ``original_text``, and the real entries must strictly
    increase, because that is the order a forward decoding walk produces. A
    map that breaks either rule would make a span inverted or zero-width, so it
    raises ``ValueError`` instead.
    """

    __slots__ = (
        "_anchor_index",
        "_char_map_cache",
        "_compact_map",
        "_line_starts",
        "normalized_text",
        "original_text",
    )

    def __init__(
        self,
        original_text: str,
        normalized_text: str,
        char_map: tuple[int, ...] | None = None,
    ) -> None:
        if char_map is not None and len(char_map) != len(normalized_text):
            raise ValueError("char_map length must match normalized_text length")
        if char_map is None and normalized_text != original_text:
            raise ValueError("char_map is required when normalized_text differs from original_text")
        compact = _build_compact_char_map(char_map, len(original_text)) if char_map is not None else None
        self._init_fields(original_text, normalized_text, compact)

    def _init_fields(self, original_text: str, normalized_text: str, compact: array[int] | None) -> None:
        self.original_text = original_text
        self.normalized_text = normalized_text
        self._compact_map = compact
        self._char_map_cache: tuple[int, ...] | None = None
        # The anchor index is only needed by a document with a map, and only
        # when a position is mapped, so it is built on first use. Identity
        # documents never build it at all.
        self._anchor_index: tuple[array[int], array[int]] | None = None
        # The line index is only needed when a position is rendered, so it is
        # built on first use. Most parses never ask for a line and column.
        self._line_starts: tuple[int, ...] | None = None

    @classmethod
    def from_compact(cls, original_text: str, normalized_text: str, compact: array[int]) -> SourceDocument:
        """Build a document from a compact map the decoder already validated by construction."""
        if len(compact) != len(normalized_text):
            raise ValueError("char_map length must match normalized_text length")
        _validate_compact_char_map(compact, len(original_text))
        document = cls.__new__(cls)
        document._init_fields(original_text, normalized_text, compact)
        return document

    @property
    def _char_map(self) -> tuple[int, ...] | None:
        """Compatibility read of the public map (the internal store is compact)."""
        return self.char_map

    @property
    def char_map(self) -> tuple[int, ...] | None:
        """Read-only per-character map, or ``None`` for an identity document.

        Each entry is a real original offset (``>= 0``) or :data:`GENERATED`.
        The map is never mutated after construction, so the property caches and
        hands out one tuple instead of rebuilding it per access.
        """
        compact = self._compact_map
        if compact is None:
            return None
        cached = self._char_map_cache
        if cached is None:
            cached = tuple(GENERATED if value < 0 else int(value) for value in compact)
            self._char_map_cache = cached
        return cached

    @classmethod
    def identity(cls, text: str) -> SourceDocument:
        """A source document where normalized text equals the original text.

        The per-character map is the identity function, so it is never
        materialized: for identity documents ``normalized == original`` and
        positions map to themselves, so :meth:`map_position` / :meth:`map_range`
        short-circuit without allocating a ``tuple(range(len(text)))``. This
        avoids a multi-hundred-megabyte disposable tuple for large plain-text
        sources (which are never remapped, since :func:`remap_tree_to_original`
        is a no-op for identity documents).
        """
        return cls(text, text, None)

    def is_identity(self) -> bool:
        """True when no per-character map exists (nothing was decoded)."""
        return self._compact_map is None

    def _line_index(self) -> tuple[int, ...]:
        """The cached offset of every line start in the original text."""
        starts = self._line_starts
        if starts is None:
            starts = _line_starts(self.original_text)
            self._line_starts = starts
        return starts

    def _anchor_pairs(self) -> tuple[array[int], array[int]]:
        """Cached ``(normalized indices, original offsets)`` of the real characters.

        Both arrays ascend: the map is built by a single forward walk over the
        original text, so a real entry never follows a smaller one. A bisect
        over the indices therefore finds the nearest real character for any
        generated offset in logarithmic time, instead of walking a generated run
        once per requested position (which is quadratic on marker-dense
        compressed source).
        """
        anchors = self._anchor_index
        if anchors is None:
            indices = array("q")
            values = array("q")
            compact = self._compact_map
            if compact is not None:
                for index, value in enumerate(compact):
                    if value >= 0:
                        indices.append(index)
                        values.append(value)
            anchors = (indices, values)
            self._anchor_index = anchors
        return anchors

    def map_position(self, norm_offset: int) -> int | None:
        """Map a normalized offset to an original offset.

        Returns the exact original offset when the character exists in the
        original source. For generated characters, returns the nearest
        preceding original offset (its anchor). An offset at or past the end of
        the normalized text is the end-of-input boundary: it maps to the
        original boundary just after the last real source character (a valid
        half-open ``end`` offset), so EOF is a boundary, never the position of
        the final character. Returns ``None`` only for a negative input offset.
        """
        if norm_offset < 0:
            return None
        compact = self._compact_map
        if compact is None:
            return min(norm_offset, len(self.original_text))
        indices, values = self._anchor_pairs()
        return _mapped_position(compact, indices, values, norm_offset)

    def map_range(self, norm_start: int, norm_end: int) -> tuple[int, int]:
        """Map a normalized half-open range to the tightest original range.

        The result is the smallest contiguous original range whose real
        characters cover the real characters of the normalized range. Text that
        the preprocessor deleted has no normalized counterpart, so a range that
        spans the surviving text around it includes the deleted region in the
        result. Generated characters inside the range are anchored to the
        nearest real original position, so the returned range always points
        into the original source without inventing positions.

        An empty range (``norm_start >= norm_end``) maps to a zero-width range
        at the mapped boundary position. A range ending at the end of the
        normalized text maps to the corresponding original end boundary.
        Negative offsets clamp to the start of the normalized text.
        """
        norm_start = max(norm_start, 0)
        norm_end = max(norm_end, 0)
        compact = self._compact_map
        if compact is None:
            if norm_start >= norm_end:
                boundary = min(norm_start, len(self.original_text))
                return boundary, boundary
            limit = len(self.original_text)
            start = min(norm_start, limit)
            end = min(max(norm_end, start), limit)
            return start, end
        indices, values = self._anchor_pairs()
        return _mapped_range(compact, indices, values, len(self.original_text), norm_start, norm_end)

    def line_col(self, orig_offset: int) -> tuple[int, int]:
        """Return the one-based (line, column) for an original offset."""
        if orig_offset < 0:
            orig_offset = 0
        if orig_offset > len(self.original_text):
            orig_offset = len(self.original_text)
        line_starts = self._line_index()
        index = bisect_right(line_starts, orig_offset) - 1
        return index + 1, orig_offset - line_starts[index] + 1

    def is_decoded_range(self, norm_start: int, norm_end: int) -> bool:
        """True when every normalized character in ``[norm_start, norm_end)`` was decoded.

        The keyword expander emits its output as :data:`GENERATED` characters, so
        a span made only of them came from a compact ``#NN`` code. A raw word in
        the compact file maps to exact offsets and therefore reports ``False``.
        Identity documents have no map and always report ``False``.
        """
        compact = self._compact_map
        if compact is None:
            return False
        if norm_start < 0 or norm_end <= norm_start or norm_end > len(compact):
            return False
        indices, _values = self._anchor_pairs()
        slot = bisect_left(indices, norm_end) - 1
        return slot < 0 or int(indices[slot]) < norm_start

    def remap_span(self, target: Token | Meta) -> bool:
        """Rewrite one token or meta span into original coordinates."""
        compact = self._compact_map
        anchors = self._anchor_pairs() if compact is not None else None
        return self._remap_span_bounds(target, compact, anchors, self._line_index())

    def _remap_span_bounds(
        self,
        target: Token | Meta,
        compact: array[int] | None,
        anchors: tuple[array[int], array[int]] | None,
        line_starts: tuple[int, ...],
    ) -> bool:
        bounds = _span_bounds(target)
        if bounds is None:
            return False
        start_pos, end_pos = bounds
        # A negative start or an end whose last character is before offset zero
        # is unusable; a position past the end is clamped to the end boundary.
        if start_pos < 0 or end_pos - 1 < 0:
            return False
        original_length = len(self.original_text)
        if compact is None:
            if start_pos >= end_pos:
                boundary = min(start_pos, original_length)
                mapped_start = mapped_end = boundary
            else:
                mapped_start = min(start_pos, original_length)
                mapped_end = min(max(end_pos, mapped_start), original_length)
        else:
            resolved_anchors = anchors if anchors is not None else self._anchor_pairs()
            indices, values = resolved_anchors
            mapped_start, mapped_end = _mapped_range(compact, indices, values, original_length, start_pos, end_pos)
        target.start_pos = mapped_start
        target.end_pos = mapped_end
        start_line = bisect_right(line_starts, mapped_start) - 1
        target.line = start_line + 1
        target.column = mapped_start - line_starts[start_line] + 1
        end_line = bisect_right(line_starts, mapped_end) - 1
        target.end_line = end_line + 1
        target.end_column = mapped_end - line_starts[end_line] + 1
        return True

    def remap_tree(self, tree: Tree[Token]) -> None:
        """Rewrite every span below *tree* with an explicit stack."""
        compact = self._compact_map
        anchors = self._anchor_pairs() if compact is not None else None
        line_starts = self._line_index()
        stack: list[Token | Tree[Token]] = [tree]
        while stack:
            current = stack.pop()
            if isinstance(current, Tree):
                self._remap_span_bounds(current.meta, compact, anchors, line_starts)
                stack.extend(reversed(current.children))
            else:
                self._remap_span_bounds(current, compact, anchors, line_starts)


def _span_bounds(target: Token | Meta) -> tuple[int, int] | None:
    """The integer ``(start_pos, end_pos)`` of a token or meta, or ``None``."""
    if isinstance(target, Token):
        start_pos: object = target.start_pos
        end_pos: object = target.end_pos
    else:
        try:
            start_pos = target.start_pos
            end_pos = target.end_pos
        except AttributeError:
            return None
    if not isinstance(start_pos, int) or not isinstance(end_pos, int):
        return None
    return start_pos, end_pos


def remap_tree_to_original(tree: Tree[Token], doc: SourceDocument) -> None:
    """Rewrite every position in *tree* from normalized to original coordinates.

    ``tree`` is mutated in place so that ``meta`` and ``Token`` positions refer
    to the original source. An identity document whose text has no lone CR needs
    no rewrite: offsets and LF-based lines already match. A CR-only identity
    document still does, because the language treats a lone CR as a line break
    while the Lark position index counts LF, so its token lines would otherwise
    all stay on line 1.
    """
    if doc.is_identity() and ("\r" not in doc.original_text or _LONE_CR_RE.search(doc.original_text) is None):
        return
    doc.remap_tree(tree)


def remap_parse_error(exc: Exception, doc: SourceDocument) -> None:
    """Rewrite an UnexpectedInput's position fields to original coordinates.

    Mutates ``line``, ``column``, ``pos_in_stream`` (and the offending token's
    position when present) so downstream diagnostics, logging, and callers
    reading the exception attributes all see original-source locations.
    """
    if not isinstance(exc, UnexpectedInput):
        return
    if is_remapped(exc):
        # Already in original coordinates; remapping again would shift twice.
        return
    fields = parse_error_fields(exc)
    remapped = False
    pos = fields.pos_in_stream
    mapped: int | None = None
    if pos is not None:
        mapped = doc.map_position(pos)
        if mapped is not None:
            line, column = doc.line_col(mapped)
            set_parse_error_position(exc, line=line, column=column, pos_in_stream=mapped)
            remapped = True
    if isinstance(exc, UnexpectedCharacters) and mapped is not None and 0 <= mapped < len(doc.original_text):
        set_parse_error_context(
            exc,
            char=doc.original_text[mapped],
            context=exc.get_context(doc.original_text),
        )
    token = fields.token
    if isinstance(token, Token) and doc.remap_span(token):
        remapped = True
    if remapped:
        # Only claim original coordinates when something was actually rewritten;
        # diagnostics fall back to translating the normalized offset otherwise.
        mark_remapped(exc)
