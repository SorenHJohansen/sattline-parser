"""Incremental source layout scanning for plain identity SattLine text.

The scanner derives ordered module sections, declaration descriptors, and
compact layout checks from either a freshly parsed AST or a new plain-text
source anchored to a previous layout. It does not parse declarations into AST
nodes and does not add a second grammar: section and keyword recognition uses
the parser's grammar constants and folded identifier comparison, while opaque
strings and comments come from :mod:`sattline_parser.preprocessing.compressed`.

Only layout regions are hashed. Declaration bodies are never hashed
individually: their datecodes remain the revision token, and section content
checks cover an entire section slice for section payload reuse. Any missing,
ambiguous, malformed, or structurally mismatched layout yields a
``ScannedLayout`` whose ``unsafe_reason`` is set so the caller falls back to a
full parse.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from typing import Final, Literal

import regex

from sattline_parser.grammar import constants as const
from sattline_parser.models import ast_model as m
from sattline_parser.names import fold_identifier
from sattline_parser.preprocessing.compressed import closed_comment_spans, scan_opaque_regions
from sattline_parser.revisions import DeclarationKind, next_qualified_path

__all__ = [
    "ScannedDeclaration",
    "ScannedLayout",
    "ScannedSection",
    "layout_content_check",
    "layout_from_parsed",
    "scan_layout",
]

type SectionKind = Literal[
    "definitions",
    "moduleparameters",
    "localvariables",
    "submodules",
    "moduledef",
    "modulecode",
]
type DefinitionsKind = Literal["record", "moduletype"]

_SECTION_KEYWORDS: Final[dict[str, SectionKind]] = {
    fold_identifier(const.GRAMMAR_VALUE_TYPEDEFINITIONS): "definitions",
    fold_identifier(const.GRAMMAR_VALUE_MODULEPARAMETERS): "moduleparameters",
    fold_identifier(const.GRAMMAR_VALUE_LOCALVARIABLES): "localvariables",
    fold_identifier(const.GRAMMAR_VALUE_SUBMODULES): "submodules",
    fold_identifier(const.GRAMMAR_VALUE_MODULEDEF): "moduledef",
    fold_identifier(const.GRAMMAR_VALUE_MODULECODE): "modulecode",
}
_OPAQUE_SECTION_KINDS: Final[frozenset[SectionKind]] = frozenset(
    {"moduleparameters", "localvariables", "moduledef", "modulecode"}
)
_BOOL_FOLDED: Final[frozenset[str]] = frozenset(fold_identifier(spelling) for spelling in const.BOOL_SPELLINGS)
_VARIABLE_MODIFIERS: Final[frozenset[str]] = frozenset(
    fold_identifier(spelling)
    for spelling in (
        const.GRAMMAR_VALUE_CONST_KW,
        const.GRAMMAR_VALUE_STATE_KW,
        const.GRAMMAR_VALUE_OPSAVE_KW,
        const.GRAMMAR_VALUE_SECURE_KW,
    )
)

#: Stable domain prefix mixed into every layout content check.
_LAYOUT_CHECK_DOMAIN: Final = b"sattline-parser:layout-content-check:v1\x00"

#: Identifier and literal patterns derived from the parser grammar constants.
_WS_RE: Final = re.compile(r"[ \t\f\r\n]+")
_NUMBER_RE: Final = re.compile(r"\d(?:_?\d)*")
_NAME_START_RE: Final = regex.compile(f"[{const.GRAMMAR_CHARSET_NAME_START}]")
_NAME_TEXT_RE: Final = regex.compile(f"[{const.GRAMMAR_CHARSET_NAME}]+")
_ALLOWED_SYMBOL_CHARS: Final = frozenset(":;,()=.+-*/<>")
_DATECODE_PREFIX: Final = const.GRAMMAR_VALUE_DATECODE_PREFIX


def layout_content_check(text: str) -> str:
    """Return a deterministic SHA-256 hex check for one layout region slice.

    The input is the exact region text (header prefix, root header, section,
    section head, gap, or footer). The digest hashes the stable
    ``sattline-parser:layout-content-check:v1`` domain prefix, one NUL byte,
    and ``text`` encoded as UTF-8, and returns the full lowercase hex digest.
    It is for layout regions only and is never a per-declaration content hash.
    """
    return sha256(_LAYOUT_CHECK_DOMAIN + text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ScannedDeclaration:
    """One scanned declaration descriptor, including nested declarations."""

    kind: DeclarationKind
    name: str
    path_key: tuple[str, ...]
    qualified_path_key: tuple[tuple[str, int], ...]
    path_spelling: tuple[str, ...]
    start: int
    end: int
    datecode: int | None
    moduletype_name: str | None
    children: tuple[ScannedDeclaration, ...]
    section_index: int


@dataclass(frozen=True, slots=True)
class ScannedSection:
    """One body section with its exact range and layout checks."""

    kind: SectionKind
    definitions_kind: DefinitionsKind | None
    start: int
    end: int
    content_check: str
    head_check: str
    gap_checks: tuple[str, ...]
    declarations: tuple[ScannedDeclaration, ...]


@dataclass(frozen=True, slots=True)
class ScannedLayout:
    """The complete scanned layout of one source unit."""

    root_body_start: int
    header_end: int
    header_prefix_check: str
    root_header_check: str
    sections: tuple[ScannedSection, ...]
    footer_start: int
    footer_check: str
    file_end: int
    unsafe_reason: str | None


@dataclass(frozen=True, slots=True)
class _ParsedSection:
    kind: SectionKind
    definitions_kind: DefinitionsKind | None
    start: int
    end: int
    declarations: tuple[ScannedDeclaration, ...]


class _LayoutError(ValueError):
    """Internal signal that an AST-derived layout cannot be proven safe."""


class _ScanError(ValueError):
    """Internal signal that source text cannot be scanned safely."""


@dataclass(frozen=True, slots=True)
class _Token:
    kind: Literal["word", "name", "string", "string_crlf", "comment", "number", "symbol"]
    value: str
    start: int
    end: int


@dataclass(slots=True)
class _Cursor:
    tokens: list[_Token]
    index: int = 0

    def peek(self, offset: int = 0) -> _Token | None:
        position = self.index + offset
        if position < 0 or position >= len(self.tokens):
            return None
        return self.tokens[position]

    def advance(self) -> _Token:
        token = self.peek()
        if token is None:
            raise _ScanError("unexpected end of source")
        self.index += 1
        return token


def _is_keyword(token: _Token | None, spelling: str) -> bool:
    if token is None or token.kind != "word":
        return False
    return fold_identifier(token.value) == fold_identifier(spelling)


def _is_symbol(token: _Token | None, value: str) -> bool:
    return token is not None and token.kind == "symbol" and token.value == value


def _section_keyword(token: _Token | None) -> SectionKind | None:
    if token is None or token.kind != "word":
        return None
    return _SECTION_KEYWORDS.get(fold_identifier(token.value))


def _is_name_token(token: _Token) -> bool:
    if token.kind == "name":
        return True
    if token.kind != "word":
        return False
    return _section_keyword(token) is None and not _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW)


def _is_closed_string(text: str) -> bool:
    if len(text) < 2 or text[0] != '"':
        return False
    inner = text[1:-1]
    if text[-1] != '"':
        return False
    index = 0
    while index < len(inner):
        if inner[index] != '"':
            index += 1
        elif index + 1 < len(inner) and inner[index + 1] == '"':
            index += 2
        else:
            return False
    return True


def _opaque_token(text: str, kind: str, start: int, end: int) -> _Token:
    chunk = text[start:end]
    if kind == "C":
        return _Token("comment", chunk, start, end)
    if chunk.startswith("'"):
        return _Token("name", chunk, start, end)
    if chunk.startswith('"'):
        if _is_closed_string(chunk):
            return _Token("string", chunk, start, end)
        if end < len(text) and text[end] in "\r\n":
            return _Token("string_crlf", chunk, start, end)
        raise _ScanError(f"unterminated string at offset {start}")
    raise _ScanError(f"ambiguous opaque region at offset {start}")


def _region_overlaps(
    regions: list[tuple[str, int, int]],
    region_index: int,
    start: int,
    end: int,
) -> bool:
    """Whether ``[start, end)`` overlaps a remaining opaque region."""
    for _kind, region_start, region_end in regions[region_index:]:
        if region_start >= end:
            break
        if region_start < end and start < region_end:
            return True
    return False


def _datecode_prefix_end(
    text: str,
    index: int,
    regions: list[tuple[str, int, int]],
    region_index: int,
) -> int | None:
    end = index + len(_DATECODE_PREFIX)
    if end >= len(text):
        return None
    if text[index:end].lower() != _DATECODE_PREFIX.lower() or not text[end].isdigit():
        return None
    if _region_overlaps(regions, region_index, index, end):
        return None
    return end


def _code_token(text: str, index: int, regions: list[tuple[str, int, int]], region_index: int) -> tuple[_Token, int]:
    prefix_end = _datecode_prefix_end(text, index, regions, region_index)
    if prefix_end is not None:
        return _Token("word", text[index:prefix_end], index, prefix_end), prefix_end
    if text.startswith(":=", index):
        return _Token("symbol", ":=", index, index + 2), index + 2
    if text.startswith("=>", index):
        return _Token("symbol", "=>", index, index + 2), index + 2
    character = text[index]
    if character in _ALLOWED_SYMBOL_CHARS:
        return _Token("symbol", character, index, index + 1), index + 1
    number = _NUMBER_RE.match(text, index)
    if number is not None:
        return _Token("number", number.group(0), index, number.end()), number.end()
    name_match = _NAME_TEXT_RE.match(text, index)
    if name_match is not None and _NAME_START_RE.match(text, index) is not None:
        end = name_match.end()
        return _Token("word", text[index:end], index, end), end
    raise _ScanError(f"unrecognized character {character!r} at offset {index}")


def _tokenize(text: str) -> list[_Token]:
    """Tokenize *text* outside opaque strings, comments, and quoted names."""
    regions = scan_opaque_regions(text)
    comment_starts = [(start, end) for kind, start, end in regions if kind == "C"]
    if comment_starts != closed_comment_spans(text):
        raise _ScanError("unclosed comment")

    tokens: list[_Token] = []
    index = 0
    region_index = 0
    length = len(text)
    while index < length:
        if region_index < len(regions):
            region_kind, region_start, region_end = regions[region_index]
            if region_start < index < region_end:
                raise _ScanError(f"opaque region misalignment at offset {index}")
            if index == region_start:
                tokens.append(_opaque_token(text, region_kind, region_start, region_end))
                index = region_end
                region_index += 1
                continue
        whitespace = _WS_RE.match(text, index)
        if whitespace is not None:
            index = whitespace.end()
            continue
        if text.startswith("*)", index):
            raise _ScanError(f"unmatched comment terminator at offset {index}")
        token, index = _code_token(text, index, regions, region_index)
        tokens.append(token)
    return tokens


def _ast_span_bounds(
    span: m.SourceSpan | None,
    *,
    source_length: int,
    start_limit: int,
    end_limit: int,
    label: str,
) -> tuple[int, int]:
    if span is None:
        raise _LayoutError(f"{label} span is missing")
    if span.line < 1 or span.column < 1:
        raise _LayoutError(f"{label} span has an invalid start position")
    if span.start < start_limit or span.end > end_limit or span.start < 0 or span.end > source_length:
        raise _LayoutError(f"{label} span is out of bounds")
    if span.end <= span.start:
        raise _LayoutError(f"{label} span is empty or reversed")
    return span.start, span.end


def _ast_container_children(
    container: m.BasePicture | m.SingleModule | m.FrameModule | m.ModuleTypeDef,
) -> list[m.DataType | m.ModuleTypeDef | m.SingleModule | m.FrameModule | m.ModuleTypeInstance]:
    if container.sections:
        children: list[m.DataType | m.ModuleTypeDef | m.SingleModule | m.FrameModule | m.ModuleTypeInstance] = []
        for section in container.sections:
            if section.kind == "definitions":
                children.extend(section.declarations)
            elif section.kind == "submodules":
                children.extend(section.submodules)
        return children
    if isinstance(container, m.BasePicture):
        return [*container.datatype_defs, *container.moduletype_defs, *container.submodules]
    return list(container.submodules)


@dataclass(frozen=True, slots=True)
class _AstDeclarationInfo:
    kind: DeclarationKind
    name: str
    path_segment: str
    moduletype_name: str | None
    datecode: int | None
    span: m.SourceSpan | None
    container: m.ModuleTypeDef | m.SingleModule | m.FrameModule | None


def _ast_declaration_info(node: object) -> _AstDeclarationInfo:
    if isinstance(node, m.DataType):
        return _AstDeclarationInfo(
            DeclarationKind.RECORD,
            node.name,
            f"TypeDef:{node.name}",
            None,
            node.datecode,
            node.declaration_span,
            None,
        )
    if isinstance(node, m.ModuleTypeDef):
        return _AstDeclarationInfo(
            DeclarationKind.MODULE_TYPE,
            node.name,
            f"TypeDef:{node.name}",
            None,
            node.datecode,
            node.declaration_span,
            node,
        )
    if isinstance(node, m.SingleModule):
        return _AstDeclarationInfo(
            DeclarationKind.MODULE,
            node.header.name,
            node.header.name,
            None,
            node.datecode,
            node.full_range,
            node,
        )
    if isinstance(node, m.FrameModule):
        return _AstDeclarationInfo(
            DeclarationKind.FRAME_MODULE,
            node.header.name,
            node.header.name,
            None,
            node.datecode,
            node.full_range,
            node,
        )
    if isinstance(node, m.ModuleTypeInstance):
        return _AstDeclarationInfo(
            DeclarationKind.MODULE_INSTANCE,
            node.header.name,
            node.header.name,
            node.moduletype_name,
            None,
            node.full_range,
            None,
        )
    raise _LayoutError(f"unsupported declaration node {type(node).__name__}")


def _declaration_from_ast(
    node: object,
    *,
    parent_path_key: tuple[str, ...],
    parent_path_spelling: tuple[str, ...],
    parent_qualified_path_key: tuple[tuple[str, int], ...],
    sibling_occurrences: dict[str, int],
    section_index: int,
    source_length: int,
    container_start: int,
    container_end: int,
) -> ScannedDeclaration:
    info = _ast_declaration_info(node)
    label = f"{info.kind.value} {info.name!r}"
    start, end = _ast_span_bounds(
        info.span,
        source_length=source_length,
        start_limit=container_start,
        end_limit=container_end,
        label=label,
    )
    folded_segment = fold_identifier(info.path_segment)
    path_key = (*parent_path_key, folded_segment)
    path_spelling = (*parent_path_spelling, info.path_segment)
    qualified_path_key = next_qualified_path(parent_qualified_path_key, folded_segment, sibling_occurrences)
    children: list[ScannedDeclaration] = []
    if info.container is not None:
        previous_end = start
        child_occurrences: dict[str, int] = {}
        for child_node in _ast_container_children(info.container):
            child = _declaration_from_ast(
                child_node,
                parent_path_key=path_key,
                parent_path_spelling=path_spelling,
                parent_qualified_path_key=qualified_path_key,
                sibling_occurrences=child_occurrences,
                section_index=section_index,
                source_length=source_length,
                container_start=start,
                container_end=end,
            )
            if child.start < previous_end:
                raise _LayoutError(f"nested declarations of {label} are out of order")
            previous_end = child.end
            children.append(child)
    return ScannedDeclaration(
        kind=info.kind,
        name=info.name,
        path_key=path_key,
        qualified_path_key=qualified_path_key,
        path_spelling=path_spelling,
        start=start,
        end=end,
        datecode=info.datecode,
        moduletype_name=info.moduletype_name,
        children=tuple(children),
        section_index=section_index,
    )


def _section_checks(
    source_text: str,
    *,
    start: int,
    end: int,
    declarations: tuple[ScannedDeclaration, ...],
) -> tuple[str, str, tuple[str, ...]]:
    content = layout_content_check(source_text[start:end])
    if not declarations:
        return content, content, ()
    head = layout_content_check(source_text[start : declarations[0].start])
    gaps: list[str] = []
    for index, declaration in enumerate(declarations):
        gap_end = declarations[index + 1].start if index + 1 < len(declarations) else end
        if declaration.end > gap_end:
            raise _LayoutError("section declarations are out of order")
        gaps.append(layout_content_check(source_text[declaration.end : gap_end]))
    return content, head, tuple(gaps)


def _ast_declarations_in_order(
    nodes: Iterable[object],
    *,
    expected_type: type[object] | None,
    sibling_occurrences: dict[str, int],
    section_index: int,
    source_length: int,
    section_start: int,
    section_end: int,
) -> tuple[ScannedDeclaration, ...]:
    declarations: list[ScannedDeclaration] = []
    previous_end = section_start
    for node in nodes:
        if expected_type is not None and not isinstance(node, expected_type):
            raise _LayoutError(f"definitions section {section_index} has a mismatched declaration kind")
        declaration = _declaration_from_ast(
            node,
            parent_path_key=(),
            parent_path_spelling=(),
            parent_qualified_path_key=(),
            sibling_occurrences=sibling_occurrences,
            section_index=section_index,
            source_length=source_length,
            container_start=section_start,
            container_end=section_end,
        )
        if declaration.start < previous_end:
            raise _LayoutError(f"declarations in section {section_index} are out of order")
        previous_end = declaration.end
        declarations.append(declaration)
    return tuple(declarations)


def _section_ast_declarations(
    section: m.ModuleSection,
    *,
    sibling_occurrences: dict[str, int],
    section_index: int,
    source_length: int,
    section_start: int,
    section_end: int,
) -> tuple[DefinitionsKind | None, tuple[ScannedDeclaration, ...]]:
    if section.kind == "definitions":
        definitions_kind = section.definitions_kind
        if definitions_kind is None:
            raise _LayoutError(f"definitions section {section_index} has no definitions kind")
        expected: type[object] = m.DataType if definitions_kind == "record" else m.ModuleTypeDef
        declarations = _ast_declarations_in_order(
            section.declarations,
            expected_type=expected,
            sibling_occurrences=sibling_occurrences,
            section_index=section_index,
            source_length=source_length,
            section_start=section_start,
            section_end=section_end,
        )
        return definitions_kind, declarations
    if section.kind == "submodules":
        declarations = _ast_declarations_in_order(
            section.submodules,
            expected_type=None,
            sibling_occurrences=sibling_occurrences,
            section_index=section_index,
            source_length=source_length,
            section_start=section_start,
            section_end=section_end,
        )
        return None, declarations
    if section.kind in ("moduleparameters", "localvariables", "moduledef", "modulecode"):
        return None, ()
    raise _LayoutError(f"unknown section kind {section.kind!r}")


def _layout_from_parsed(picture: m.BasePicture, source_text: str) -> ScannedLayout:
    source_length = len(source_text)
    root_start, root_end = _ast_span_bounds(
        picture.full_range,
        source_length=source_length,
        start_limit=0,
        end_limit=source_length,
        label="root declaration",
    )
    if not picture.sections:
        raise _LayoutError("no sections")

    sections: list[ScannedSection] = []
    previous_section_end = root_start
    root_occurrences: dict[str, int] = {}
    for section_index, section in enumerate(picture.sections):
        section_start, section_end = _ast_span_bounds(
            section.span,
            source_length=source_length,
            start_limit=root_start,
            end_limit=root_end,
            label=f"section {section_index} ({section.kind})",
        )
        if section_start < previous_section_end:
            raise _LayoutError(f"section {section_index} is out of order")
        previous_section_end = section_end
        definitions_kind, declarations = _section_ast_declarations(
            section,
            sibling_occurrences=root_occurrences,
            section_index=section_index,
            source_length=source_length,
            section_start=section_start,
            section_end=section_end,
        )
        content, head, gaps = _section_checks(
            source_text,
            start=section_start,
            end=section_end,
            declarations=declarations,
        )
        sections.append(
            ScannedSection(
                kind=section.kind,
                definitions_kind=definitions_kind,
                start=section_start,
                end=section_end,
                content_check=content,
                head_check=head,
                gap_checks=gaps,
                declarations=declarations,
            )
        )

    header_end = sections[0].start
    footer_start = sections[-1].end
    return ScannedLayout(
        root_body_start=root_start,
        header_end=header_end,
        header_prefix_check=layout_content_check(source_text[:root_start]),
        root_header_check=layout_content_check(source_text[root_start:header_end]),
        sections=tuple(sections),
        footer_start=footer_start,
        footer_check=layout_content_check(source_text[footer_start:source_length]),
        file_end=source_length,
        unsafe_reason=None,
    )


def layout_from_parsed(picture: m.BasePicture, source_text: str) -> ScannedLayout:
    """Derive the layout from a freshly parsed AST and its decoded source text.

    Section spans come from ``ModuleSection.span``. Declaration spans use the
    Phase 1 ``full_range`` on ``BasePicture``, ``SingleModule``, ``FrameModule``,
    and ``ModuleTypeInstance`` and ``declaration_span`` on ``DataType`` and
    ``ModuleTypeDef``. Missing, invalid, or out-of-order spans, and a picture
    with no sections, return a layout with ``unsafe_reason`` set instead of
    guessing.
    """
    try:
        return _layout_from_parsed(picture, source_text)
    except _LayoutError as error:
        return _empty_unsafe_layout(len(source_text), str(error))


def _empty_unsafe_layout(file_end: int, reason: str) -> ScannedLayout:
    empty_check = layout_content_check("")
    return ScannedLayout(
        root_body_start=0,
        header_end=0,
        header_prefix_check=empty_check,
        root_header_check=empty_check,
        sections=(),
        footer_start=file_end,
        footer_check=empty_check,
        file_end=file_end,
        unsafe_reason=reason,
    )


def _unsafe_scan_layout(
    source_text: str,
    previous: ScannedLayout,
    reason: str,
) -> ScannedLayout:
    source_length = len(source_text)
    root_start = min(max(previous.root_body_start, 0), source_length)
    header_end = min(max(previous.header_end, root_start), source_length)
    return ScannedLayout(
        root_body_start=root_start,
        header_end=header_end,
        header_prefix_check=layout_content_check(source_text[:root_start]),
        root_header_check=layout_content_check(source_text[root_start:header_end]),
        sections=(),
        footer_start=source_length,
        footer_check=layout_content_check(""),
        file_end=source_length,
        unsafe_reason=reason,
    )


class _Scanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = _tokenize(text)

    def _peek_kind(self, cursor: _Cursor, kind: str) -> bool:
        token = cursor.peek()
        return token is not None and token.kind == kind

    def _expect_symbol(self, cursor: _Cursor, value: str) -> _Token:
        token = cursor.peek()
        if not _is_symbol(token, value):
            offset = token.start if token is not None else len(self.text)
            raise _ScanError(f"expected {value!r} at offset {offset}")
        return cursor.advance()

    def _expect_keyword(self, cursor: _Cursor, spelling: str) -> _Token:
        token = cursor.peek()
        if not _is_keyword(token, spelling):
            offset = token.start if token is not None else len(self.text)
            raise _ScanError(f"expected {spelling!r} at offset {offset}")
        return cursor.advance()

    def _consume_name(self, cursor: _Cursor, context: str) -> _Token:
        token = cursor.peek()
        if token is None:
            raise _ScanError(f"expected {context} at end of source")
        if not _is_name_token(token):
            raise _ScanError(f"expected {context} at offset {token.start}")
        return cursor.advance()

    def _consume_balanced_group(
        self,
        cursor: _Cursor,
        *,
        context: str,
        allow_nested: bool,
    ) -> list[_Token]:
        self._expect_symbol(cursor, "(")
        depth = 1
        inner: list[_Token] = []
        while depth > 0:
            token = cursor.peek()
            if token is None:
                raise _ScanError(f"unclosed parenthesis in {context}")
            token = cursor.advance()
            if token.kind == "symbol" and token.value == "(":
                if not allow_nested:
                    raise _ScanError(f"nested parenthesis in {context}")
                depth += 1
                inner.append(token)
            elif token.kind == "symbol" and token.value == ")":
                depth -= 1
                if depth > 0:
                    inner.append(token)
            elif token.kind == "comment":
                raise _ScanError(f"comment inside {context}")
            elif token.kind == "string_crlf":
                raise _ScanError(f"unterminated string inside {context}")
            else:
                inner.append(token)
        if not inner:
            raise _ScanError(f"empty parenthesis group in {context}")
        return inner

    def _parse_datecode(self, cursor: _Cursor) -> int | None:
        token = cursor.peek()
        if not _is_keyword(token, _DATECODE_PREFIX):
            return None
        cursor.advance()
        digits = cursor.peek()
        if digits is None or digits.kind != "number" or not digits.value.isdigit():
            offset = digits.start if digits is not None else len(self.text)
            raise _ScanError(f"datecode prefix without digits at offset {offset}")
        cursor.advance()
        try:
            return int(digits.value)
        except ValueError as error:
            raise _ScanError(f"invalid datecode at offset {digits.start}") from error

    def _parse_module_header(self, cursor: _Cursor) -> _Token:
        name = self._consume_name(cursor, "module name")
        if self._peek_kind(cursor, "comment"):
            cursor.advance()
        self._expect_keyword(cursor, const.GRAMMAR_VALUE_INVOCATION)
        if self._peek_kind(cursor, "comment"):
            cursor.advance()
        if _is_symbol(cursor.peek(), "("):
            self._consume_balanced_group(cursor, context="module header layout", allow_nested=True)
        self._expect_symbol(cursor, ":")
        return name

    def _validate_options_group(
        self,
        inner: list[_Token],
        *,
        allow_frame: bool,
    ) -> tuple[bool, int]:
        for token in inner:
            if token.kind == "symbol" and token.value in ("(", ")"):
                raise _ScanError(f"nested parenthesis in module options at offset {token.start}")
        saw_frame = False
        elements = 0
        index = 0
        while index < len(inner):
            token = inner[index]
            if _is_keyword(token, const.GRAMMAR_VALUE_FRAME_MODULE):
                if not allow_frame:
                    raise _ScanError(f"unexpected frame option at offset {token.start}")
                saw_frame = True
                index += 1
            elif _is_keyword(token, const.GRAMMAR_VALUE_GROUPCONN):
                index += 1
                if index >= len(inner) or not _is_symbol(inner[index], "="):
                    raise _ScanError("expected '=' after GroupConn in module options")
                index += 1
                if index < len(inner) and _is_keyword(inner[index], const.GRAMMAR_VALUE_GLOBAL_KW):
                    index += 1
                if index >= len(inner) or not _is_name_token(inner[index]):
                    raise _ScanError("expected variable name in module options")
                index += 1
                while index + 1 < len(inner) and _is_symbol(inner[index], "."):
                    if not _is_name_token(inner[index + 1]):
                        raise _ScanError("expected name after '.' in module options")
                    index += 2
                if index + 1 < len(inner) and _is_symbol(inner[index], ":"):
                    state = inner[index + 1]
                    if not (_is_keyword(state, const.GRAMMAR_VALUE_NEW) or _is_keyword(state, const.GRAMMAR_VALUE_OLD)):
                        raise _ScanError("expected New or Old state suffix in module options")
                    index += 2
            else:
                raise _ScanError(f"unexpected token in module options at offset {token.start}")
            elements += 1
            if index < len(inner):
                if _is_symbol(inner[index], ","):
                    index += 1
                    if index >= len(inner):
                        raise _ScanError("trailing comma in module options")
                elif _is_keyword(inner[index], const.GRAMMAR_VALUE_FRAME_MODULE) or _is_keyword(
                    inner[index], const.GRAMMAR_VALUE_GROUPCONN
                ):
                    continue
                else:
                    raise _ScanError(f"unexpected token in module options at offset {inner[index].start}")
        if elements == 0:
            raise _ScanError("empty module options")
        return saw_frame, elements

    def _parse_module_options(
        self,
        cursor: _Cursor,
        *,
        allow_frame: bool,
        max_groups: int | None,
    ) -> bool:
        saw_frame = False
        groups = 0
        while _is_symbol(cursor.peek(), "("):
            group_token = cursor.peek()
            if max_groups is not None and groups >= max_groups:
                offset = group_token.start if group_token is not None else len(self.text)
                raise _ScanError(f"too many module option groups at offset {offset}")
            inner = self._consume_balanced_group(cursor, context="module options", allow_nested=False)
            group_frame, elements = self._validate_options_group(inner, allow_frame=allow_frame)
            if not allow_frame and elements != 1:
                raise _ScanError("module type options accept one group connection")
            saw_frame = saw_frame or group_frame
            groups += 1
        return saw_frame

    def _parse_invocation_tail(self, cursor: _Cursor) -> int:
        if _is_symbol(cursor.peek(), "("):
            self._consume_balanced_group(cursor, context="module parameter mappings", allow_nested=False)
        semicolon = self._expect_symbol(cursor, ";")
        return semicolon.end

    def _parse_init_value(self, cursor: _Cursor) -> None:
        token = cursor.peek()
        if token is None:
            raise _ScanError("expected variable initial value at end of source")
        if token.kind == "comment":
            raise _ScanError(f"unexpected comment in variable initial value at offset {token.start}")
        if _is_keyword(token, const.GRAMMAR_VALUE_DEFAULT):
            cursor.advance()
            return
        if _is_keyword(token, const.GRAMMAR_VALUE_DURATION_VALUE) or _is_keyword(token, const.GRAMMAR_VALUE_TIME_VALUE):
            cursor.advance()
            string_token = cursor.peek()
            if string_token is None or string_token.kind != "string":
                raise _ScanError("expected string after duration or time keyword")
            cursor.advance()
            return
        if token.kind == "string":
            cursor.advance()
            return
        if token.kind == "string_crlf":
            raise _ScanError(f"unterminated string in variable initial value at offset {token.start}")
        if token.kind == "word":
            if fold_identifier(token.value) in _BOOL_FOLDED:
                cursor.advance()
                return
            raise _ScanError(f"invalid variable initial value at offset {token.start}")
        if _is_symbol(token, "+") or _is_symbol(token, "-"):
            cursor.advance()
            token = cursor.peek()
        if token is None or token.kind != "number":
            offset = token.start if token is not None else len(self.text)
            raise _ScanError(f"expected numeric value at offset {offset}")
        cursor.advance()
        if _is_symbol(cursor.peek(), "."):
            cursor.advance()
            fraction = cursor.peek()
            if fraction is None or fraction.kind != "number":
                raise _ScanError("expected fractional digits in variable initial value")
            cursor.advance()
        exponent = cursor.peek()
        if exponent is not None and exponent.kind == "word" and exponent.value[:1] in ("e", "E"):
            exponent_rest = exponent.value[1:]
            if exponent_rest.isdigit():
                cursor.advance()
            elif exponent_rest == "":
                cursor.advance()
                if _is_symbol(cursor.peek(), "+") or _is_symbol(cursor.peek(), "-"):
                    cursor.advance()
                digits = cursor.peek()
                if digits is None or digits.kind != "number":
                    raise _ScanError("expected exponent digits in variable initial value")
                cursor.advance()

    def _parse_variable_item(self, cursor: _Cursor) -> None:
        self._consume_name(cursor, "variable name")
        token = cursor.peek()
        if token is not None and token.kind in ("string", "string_crlf"):
            cursor.advance()

    def _parse_variable_group(self, cursor: _Cursor) -> int:
        self._parse_variable_item(cursor)
        while _is_symbol(cursor.peek(), ","):
            cursor.advance()
            self._parse_variable_item(cursor)
        self._expect_symbol(cursor, ":")
        if _is_keyword(cursor.peek(), const.GRAMMAR_VALUE_GLOBAL_KW):
            cursor.advance()
        self._consume_name(cursor, "variable datatype")
        while True:
            token = cursor.peek()
            if token is None or token.kind != "word" or fold_identifier(token.value) not in _VARIABLE_MODIFIERS:
                break
            cursor.advance()
        if _is_symbol(cursor.peek(), ":="):
            cursor.advance()
            self._parse_init_value(cursor)
        semicolon = self._expect_symbol(cursor, ";")
        return semicolon.end

    def _parse_record_variables(self, cursor: _Cursor) -> None:
        while True:
            token = cursor.peek()
            if token is None:
                raise _ScanError("record is missing ENDDEF")
            if _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW):
                return
            self._parse_variable_group(cursor)

    def _parse_definitions_declaration(
        self,
        cursor: _Cursor,
        *,
        parent_path_key: tuple[str, ...],
        parent_path_spelling: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
        section_index: int,
    ) -> tuple[ScannedDeclaration, DefinitionsKind]:
        name_token = self._consume_name(cursor, "declaration name")
        description_kind: Literal["string", "comment"] | None = None
        token = cursor.peek()
        if token is not None and token.kind == "string_crlf":
            raise _ScanError(f"unterminated record description at offset {token.start}")
        if token is not None and token.kind in ("string", "comment"):
            description_kind = token.kind
            cursor.advance()
        self._expect_symbol(cursor, "=")
        private_marker = False
        if _is_keyword(cursor.peek(), const.GRAMMAR_VALUE_PRIVATE):
            private_marker = True
            cursor.advance()
        header = cursor.peek()
        if header is None:
            raise _ScanError("missing declaration kind at end of source")

        name = name_token.value
        if _is_keyword(header, const.GRAMMAR_VALUE_RECORD_KW):
            if private_marker or description_kind == "comment":
                raise _ScanError(f"invalid record header at offset {name_token.start}")
            cursor.advance()
            path_segment = f"TypeDef:{name}"
            folded_segment = fold_identifier(path_segment)
            path_key = (*parent_path_key, folded_segment)
            path_spelling = (*parent_path_spelling, path_segment)
            qualified_path_key = next_qualified_path(
                parent_qualified_path_key,
                folded_segment,
                sibling_occurrences,
            )
            datecode = self._parse_datecode(cursor)
            self._parse_record_variables(cursor)
            self._expect_keyword(cursor, const.GRAMMAR_VALUE_ENDDEF_KW)
            if self._peek_kind(cursor, "comment"):
                cursor.advance()
            semicolon = self._expect_symbol(cursor, ";")
            return (
                ScannedDeclaration(
                    kind=DeclarationKind.RECORD,
                    name=name,
                    path_key=path_key,
                    qualified_path_key=qualified_path_key,
                    path_spelling=path_spelling,
                    start=name_token.start,
                    end=semicolon.end,
                    datecode=datecode,
                    moduletype_name=None,
                    children=(),
                    section_index=section_index,
                ),
                "record",
            )
        if _is_keyword(header, const.GRAMMAR_VALUE_MODULEDEFINITION):
            if description_kind == "string":
                raise _ScanError(f"invalid module type header at offset {name_token.start}")
            cursor.advance()
            path_segment = f"TypeDef:{name}"
            folded_segment = fold_identifier(path_segment)
            path_key = (*parent_path_key, folded_segment)
            path_spelling = (*parent_path_spelling, path_segment)
            qualified_path_key = next_qualified_path(
                parent_qualified_path_key,
                folded_segment,
                sibling_occurrences,
            )
            datecode = self._parse_datecode(cursor)
            self._parse_module_options(cursor, allow_frame=False, max_groups=1)
            body_sections = self._parse_body(
                cursor,
                parent_path_key=path_key,
                parent_path_spelling=path_spelling,
                parent_qualified_path_key=qualified_path_key,
                top_level=False,
                section_index=section_index,
            )
            self._expect_keyword(cursor, const.GRAMMAR_VALUE_ENDDEF_KW)
            if self._peek_kind(cursor, "comment"):
                cursor.advance()
            semicolon = self._expect_symbol(cursor, ";")
            children = tuple(declaration for section in body_sections for declaration in section.declarations)
            return (
                ScannedDeclaration(
                    kind=DeclarationKind.MODULE_TYPE,
                    name=name,
                    path_key=path_key,
                    qualified_path_key=qualified_path_key,
                    path_spelling=path_spelling,
                    start=name_token.start,
                    end=semicolon.end,
                    datecode=datecode,
                    moduletype_name=None,
                    children=children,
                    section_index=section_index,
                ),
                "moduletype",
            )
        raise _ScanError(f"unexpected declaration kind at offset {header.start}")

    def _parse_submodule_declaration(
        self,
        cursor: _Cursor,
        *,
        parent_path_key: tuple[str, ...],
        parent_path_spelling: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
        section_index: int,
    ) -> ScannedDeclaration:
        name_token = self._parse_module_header(cursor)
        after_colon = cursor.peek()
        if after_colon is None:
            raise _ScanError("missing submodule invocation after ':'")
        name = name_token.value
        folded_segment = fold_identifier(name)
        path_key = (*parent_path_key, folded_segment)
        path_spelling = (*parent_path_spelling, name)
        qualified_path_key = next_qualified_path(parent_qualified_path_key, folded_segment, sibling_occurrences)
        if _is_keyword(after_colon, const.GRAMMAR_VALUE_MODULEDEFINITION):
            cursor.advance()
            datecode = self._parse_datecode(cursor)
            frame_module = self._parse_module_options(cursor, allow_frame=True, max_groups=None)
            body_sections = self._parse_body(
                cursor,
                parent_path_key=path_key,
                parent_path_spelling=path_spelling,
                parent_qualified_path_key=qualified_path_key,
                top_level=False,
                section_index=section_index,
            )
            self._expect_keyword(cursor, const.GRAMMAR_VALUE_ENDDEF_KW)
            if self._peek_kind(cursor, "comment"):
                cursor.advance()
            end = self._parse_invocation_tail(cursor)
            children = tuple(declaration for section in body_sections for declaration in section.declarations)
            return ScannedDeclaration(
                kind=DeclarationKind.FRAME_MODULE if frame_module else DeclarationKind.MODULE,
                name=name,
                path_key=path_key,
                qualified_path_key=qualified_path_key,
                path_spelling=path_spelling,
                start=name_token.start,
                end=end,
                datecode=datecode,
                moduletype_name=None,
                children=children,
                section_index=section_index,
            )
        moduletype_name_token = self._consume_name(cursor, "module type name")
        while self._peek_kind(cursor, "comment"):
            cursor.advance()
        end = self._parse_invocation_tail(cursor)
        return ScannedDeclaration(
            kind=DeclarationKind.MODULE_INSTANCE,
            name=name,
            path_key=path_key,
            qualified_path_key=qualified_path_key,
            path_spelling=path_spelling,
            start=name_token.start,
            end=end,
            datecode=None,
            moduletype_name=moduletype_name_token.value,
            children=(),
            section_index=section_index,
        )

    def _parse_definitions_section(
        self,
        cursor: _Cursor,
        *,
        parent_path_key: tuple[str, ...],
        parent_path_spelling: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
        section_index: int,
    ) -> _ParsedSection:
        keyword = cursor.advance()
        declarations: list[ScannedDeclaration] = []
        definitions_kind: DefinitionsKind | None = None
        while True:
            token = cursor.peek()
            if (
                token is None
                or _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW)
                or _section_keyword(token) is not None
            ):
                break
            if not _is_name_token(token):
                raise _ScanError(f"unexpected token in definitions section at offset {token.start}")
            declaration, kind = self._parse_definitions_declaration(
                cursor,
                parent_path_key=parent_path_key,
                parent_path_spelling=parent_path_spelling,
                parent_qualified_path_key=parent_qualified_path_key,
                sibling_occurrences=sibling_occurrences,
                section_index=section_index,
            )
            if definitions_kind is None:
                definitions_kind = kind
            elif definitions_kind != kind:
                raise _ScanError(f"mixed declaration kinds in definitions section at offset {declaration.start}")
            declarations.append(declaration)
        if not declarations or definitions_kind is None:
            raise _ScanError("definitions section has no declarations")
        return _ParsedSection(
            kind="definitions",
            definitions_kind=definitions_kind,
            start=keyword.start,
            end=declarations[-1].end,
            declarations=tuple(declarations),
        )

    def _parse_submodules_section(
        self,
        cursor: _Cursor,
        *,
        parent_path_key: tuple[str, ...],
        parent_path_spelling: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        sibling_occurrences: dict[str, int],
        section_index: int,
    ) -> _ParsedSection:
        keyword = cursor.advance()
        declarations: list[ScannedDeclaration] = []
        last_end: int | None = None
        while True:
            token = cursor.peek()
            if (
                token is None
                or _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW)
                or _section_keyword(token) is not None
            ):
                break
            if token.kind == "comment":
                last_end = token.end
                cursor.advance()
                continue
            if not _is_name_token(token):
                raise _ScanError(f"unexpected token in submodules section at offset {token.start}")
            declaration = self._parse_submodule_declaration(
                cursor,
                parent_path_key=parent_path_key,
                parent_path_spelling=parent_path_spelling,
                parent_qualified_path_key=parent_qualified_path_key,
                sibling_occurrences=sibling_occurrences,
                section_index=section_index,
            )
            declarations.append(declaration)
            last_end = declaration.end
        if last_end is None:
            raise _ScanError("submodules section has no entries")
        return _ParsedSection(
            kind="submodules",
            definitions_kind=None,
            start=keyword.start,
            end=last_end,
            declarations=tuple(declarations),
        )

    def _parse_variable_section(self, cursor: _Cursor, kind: SectionKind) -> _ParsedSection:
        keyword = cursor.advance()
        groups = 0
        end = keyword.end
        while True:
            token = cursor.peek()
            if (
                token is None
                or _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW)
                or _section_keyword(token) is not None
            ):
                break
            end = self._parse_variable_group(cursor)
            groups += 1
        if groups == 0:
            raise _ScanError(f"{kind} section has no variables")
        return _ParsedSection(
            kind=kind,
            definitions_kind=None,
            start=keyword.start,
            end=end,
            declarations=(),
        )

    def _parse_opaque_section(self, cursor: _Cursor, kind: SectionKind) -> _ParsedSection:
        keyword = cursor.advance()
        tokens: list[_Token] = []
        depth = 0
        end = keyword.end
        while True:
            token = cursor.peek()
            if token is None:
                break
            if _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW) or _section_keyword(token) is not None:
                if depth != 0:
                    raise _ScanError(f"section keyword inside parentheses in {kind} section at offset {token.start}")
                break
            token = cursor.advance()
            if _is_symbol(token, "("):
                depth += 1
            elif _is_symbol(token, ")"):
                if depth == 0:
                    raise _ScanError(f"unmatched ')' in {kind} section at offset {token.start}")
                depth -= 1
            tokens.append(token)
            end = token.end
        if depth != 0:
            raise _ScanError(f"unclosed parenthesis in {kind} section")
        if kind == "moduledef":
            if (
                len(tokens) < 3
                or not _is_keyword(tokens[0], const.GRAMMAR_VALUE_CLIPPINGBOUNDS)
                or not _is_symbol(tokens[1], "=")
                or not _is_symbol(tokens[2], "(")
            ):
                raise _ScanError("moduledef section does not start with ClippingBounds")
        elif kind == "modulecode" and tokens:
            first = tokens[0]
            if not (
                _is_keyword(first, const.GRAMMAR_VALUE_SEQUENCE)
                or _is_keyword(first, const.GRAMMAR_VALUE_OPENSEQUENCE)
                or _is_keyword(first, const.GRAMMAR_VALUE_EQUATIONBLOCK)
                or _is_keyword(first, const.GRAMMAR_VALUE_EQUATIONS)
            ):
                raise _ScanError(f"modulecode section has unexpected leading token at offset {first.start}")
        return _ParsedSection(
            kind=kind,
            definitions_kind=None,
            start=keyword.start,
            end=end,
            declarations=(),
        )

    def _parse_body(
        self,
        cursor: _Cursor,
        *,
        parent_path_key: tuple[str, ...],
        parent_path_spelling: tuple[str, ...],
        parent_qualified_path_key: tuple[tuple[str, int], ...],
        top_level: bool,
        section_index: int | None,
    ) -> list[_ParsedSection]:
        sections: list[_ParsedSection] = []
        sibling_occurrences: dict[str, int] = {}
        while True:
            token = cursor.peek()
            if token is None:
                break
            if _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW):
                break
            kind = _section_keyword(token)
            if kind is None:
                raise _ScanError(f"unexpected token at offset {token.start}")
            if top_level:
                index = len(sections)
            else:
                if section_index is None:
                    raise _ScanError("nested section index is missing")
                index = section_index
            if kind == "definitions":
                section = self._parse_definitions_section(
                    cursor,
                    parent_path_key=parent_path_key,
                    parent_path_spelling=parent_path_spelling,
                    parent_qualified_path_key=parent_qualified_path_key,
                    sibling_occurrences=sibling_occurrences,
                    section_index=index,
                )
            elif kind == "submodules":
                section = self._parse_submodules_section(
                    cursor,
                    parent_path_key=parent_path_key,
                    parent_path_spelling=parent_path_spelling,
                    parent_qualified_path_key=parent_qualified_path_key,
                    sibling_occurrences=sibling_occurrences,
                    section_index=index,
                )
            elif kind in ("moduleparameters", "localvariables"):
                section = self._parse_variable_section(cursor, kind)
            else:
                section = self._parse_opaque_section(cursor, kind)
            sections.append(section)
        return sections

    def _parse_root_terminator(self, cursor: _Cursor) -> None:
        token = cursor.peek()
        if token is None:
            return
        if not _is_keyword(token, const.GRAMMAR_VALUE_ENDDEF_KW):
            raise _ScanError(f"unexpected trailing content at offset {token.start}")
        cursor.advance()
        if self._peek_kind(cursor, "comment"):
            cursor.advance()
        self._expect_symbol(cursor, ";")
        remaining = cursor.peek()
        if remaining is not None:
            raise _ScanError(f"extra content after root ENDDEF at offset {remaining.start}")

    def _build_sections(self, parsed_sections: list[_ParsedSection]) -> tuple[ScannedSection, ...]:
        built: list[ScannedSection] = []
        for section in parsed_sections:
            content, head, gaps = _section_checks(
                self.text,
                start=section.start,
                end=section.end,
                declarations=section.declarations,
            )
            built.append(
                ScannedSection(
                    kind=section.kind,
                    definitions_kind=section.definitions_kind,
                    start=section.start,
                    end=section.end,
                    content_check=content,
                    head_check=head,
                    gap_checks=gaps,
                    declarations=section.declarations,
                )
            )
        return tuple(built)

    def scan(self, previous: ScannedLayout) -> ScannedLayout:
        source_length = len(self.text)
        if previous.root_body_start < 0 or previous.root_body_start > source_length:
            return _unsafe_scan_layout(self.text, previous, "previous root body start is out of bounds")
        if previous.header_end < previous.root_body_start or previous.header_end > source_length:
            return _unsafe_scan_layout(self.text, previous, "previous root header end is out of bounds")
        if layout_content_check(self.text[: previous.root_body_start]) != previous.header_prefix_check:
            return _unsafe_scan_layout(self.text, previous, "header prefix changed")
        if (
            layout_content_check(self.text[previous.root_body_start : previous.header_end])
            != previous.root_header_check
        ):
            return _unsafe_scan_layout(self.text, previous, "root header changed")

        start_index: int | None = None
        for index, token in enumerate(self.tokens):
            if token.start >= previous.header_end:
                start_index = index
                break
        if start_index is None:
            raise _ScanError("missing section at root header end")
        first_token = self.tokens[start_index]
        if first_token.start != previous.header_end:
            raise _ScanError("missing section at root header end")
        if _section_keyword(first_token) is None:
            raise _ScanError(f"root body does not start with a section at offset {first_token.start}")

        cursor = _Cursor(self.tokens, start_index)
        parsed_sections = self._parse_body(
            cursor,
            parent_path_key=(),
            parent_path_spelling=(),
            parent_qualified_path_key=(),
            top_level=True,
            section_index=None,
        )
        footer_start = parsed_sections[-1].end
        self._parse_root_terminator(cursor)

        sections = self._build_sections(parsed_sections)
        layout = ScannedLayout(
            root_body_start=previous.root_body_start,
            header_end=previous.header_end,
            header_prefix_check=layout_content_check(self.text[: previous.root_body_start]),
            root_header_check=layout_content_check(self.text[previous.root_body_start : previous.header_end]),
            sections=sections,
            footer_start=footer_start,
            footer_check=layout_content_check(self.text[footer_start:source_length]),
            file_end=source_length,
            unsafe_reason=None,
        )
        mismatch = _layout_mismatch(previous, layout)
        if mismatch is None:
            return layout
        return ScannedLayout(
            root_body_start=layout.root_body_start,
            header_end=layout.header_end,
            header_prefix_check=layout.header_prefix_check,
            root_header_check=layout.root_header_check,
            sections=layout.sections,
            footer_start=layout.footer_start,
            footer_check=layout.footer_check,
            file_end=layout.file_end,
            unsafe_reason=mismatch,
        )

    def scan_guarded(self, previous: ScannedLayout) -> ScannedLayout:
        if previous.unsafe_reason is not None:
            return _unsafe_scan_layout(self.text, previous, f"previous layout is unsafe: {previous.unsafe_reason}")
        try:
            return self.scan(previous)
        except _ScanError as error:
            return _unsafe_scan_layout(self.text, previous, str(error))
        except RecursionError:
            return _unsafe_scan_layout(self.text, previous, "nesting is too deep to scan")


def _declaration_identity(
    declaration: ScannedDeclaration,
) -> tuple[DeclarationKind, tuple[tuple[str, int], ...], str | None]:
    instance_type = None if declaration.moduletype_name is None else fold_identifier(declaration.moduletype_name)
    return declaration.kind, declaration.qualified_path_key, instance_type


def _layout_mismatch(previous: ScannedLayout, current: ScannedLayout) -> str | None:
    if current.footer_check != previous.footer_check:
        return "footer changed"
    if len(current.sections) != len(previous.sections):
        return "section count changed"
    for index, (current_section, previous_section) in enumerate(zip(current.sections, previous.sections, strict=True)):
        if current_section.kind != previous_section.kind:
            return f"section kind changed at index {index}"
        if current_section.definitions_kind != previous_section.definitions_kind:
            return f"section definitions kind changed at index {index}"
        if current_section.head_check != previous_section.head_check:
            return f"section head changed at index {index}"
        if current_section.gap_checks != previous_section.gap_checks:
            return f"section gaps changed at index {index}"
        if current_section.kind in _OPAQUE_SECTION_KINDS:
            if current_section.content_check != previous_section.content_check:
                return f"opaque section changed at index {index}"
            continue
        if len(current_section.declarations) != len(previous_section.declarations):
            return f"declaration count changed in section {index}"
        for declaration_index, (current_declaration, previous_declaration) in enumerate(
            zip(current_section.declarations, previous_section.declarations, strict=True)
        ):
            if _declaration_identity(current_declaration) != _declaration_identity(previous_declaration):
                return f"declaration identity changed at section {index}, declaration {declaration_index}"
    return None


def scan_layout(source_text: str, previous: ScannedLayout) -> ScannedLayout:
    """Scan *source_text* into a layout anchored to *previous*.

    The header prefix and root header slices must match the previous layout
    checks exactly. Strings and comments are masked with the compressed-source
    scanner, unclosed comments are rejected, and structural layout changes
    (footer, section kinds/order/count, section head/gap regions, opaque
    section content, and declaration kind/identity/order) set ``unsafe_reason``
    while still populating the actual scanned sections and checks. Malformed or
    ambiguous source text never raises; it returns a layout with
    ``unsafe_reason`` set.
    """
    try:
        scanner = _Scanner(source_text)
    except _ScanError as error:
        return _unsafe_scan_layout(source_text, previous, str(error))
    return scanner.scan_guarded(previous)
