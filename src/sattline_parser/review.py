"""Source-preserving compact review rows over the parsed AST.

The review dump is a read-only, language-fact view of one source unit. It uses
the ordinary parse and provenance pipeline, then walks the AST in source order
to emit compact rows for modules, equations, sequences, SFC elements,
expressions, statements, literals, and comments. Every span slice is taken
from the exact text whose coordinates the parser used: the marker-compressed
original text for a compressed source, or the decoded text for a coded stream.
It never renders source through the formatter.
Each row is ordered by its original source start offset, line, and column,
with stable tie-breaking for rows that share a start. A module row's slice is
scoped to the declaration it names (``detail["span_scope"]``): header scoped
rows cover the header line, while a module type definition row covers its full
definition and therefore overlaps its nested rows and comment slices. Every
slice remains an exact ``source_text[start:end]`` slice.

Filters select rows without changing the default row schema or source slices:
``module`` accepts a full module path prefix or a module-type name appearing
anywhere in the module path, ``kinds`` and ``outline`` select row kinds,
``start_line``/``end_line`` select rows by one-based start line, and
``include_comments``/``include_literals`` hide those row groups. An unmatched
module selector raises :class:`ReviewFilterError`.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sattline_parser.models import ast_model as m
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.semantics import expression_kind, statement_kind
from sattline_parser.models.walk import WalkEvent, iter_literal_leaves, walk
from sattline_parser.module_selectors import (
    ModuleSelector,
    module_selector_matches_paths,
    parse_module_selector,
    split_module_path_segments,
)
from sattline_parser.preprocessing import is_coded, is_compressed
from sattline_parser.source_io import decode_source_bytes, parse_source_text
from sattline_parser.source_slice import clamped_span_offsets

__all__ = [
    "ReviewDocument",
    "ReviewFilterError",
    "ReviewRow",
    "ReviewText",
    "review_source_file",
    "review_source_picture",
    "review_source_text",
]


class ReviewFilterError(ValueError):
    """A review filter is malformed or its module selector matched no rows."""


_UTF8_BOM = b"\xef\xbb\xbf"
_ROW_KINDS = frozenset(
    {
        "module",
        "module_instance",
        "equation",
        "sequence",
        "step",
        "transition",
        "subsequence",
        "substep",
        "statement",
        "expression",
        "comment",
        "literal",
    }
)
_KIND_ALIASES: Mapping[str, str] = {"instance": "module_instance"}
_OUTLINE_KINDS = frozenset({"module", "equation", "sequence", "step", "transition"})

type _ExpressionNode = VarRef | BoolOp | NotOp | Compare | BinOp | UnaryOp | FuncCall | TernaryOp
type _ModuleNode = m.BasePicture | m.SingleModule | m.FrameModule | m.ModuleTypeDef
type _NamedModule = m.SingleModule | m.FrameModule | m.ModuleTypeDef


def _strip_text_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _encoding_name(text: str, *, coded: bool) -> str:
    """The same three-way on-disk flavor the CLI reports: coded, compressed, plain."""
    if coded:
        return "coded"
    return "compressed" if is_compressed(text) else "plain"


@dataclass(frozen=True, slots=True)
class ReviewText:
    """One decoded review input: its name, text, and on-disk encoding flavor."""

    name: str | None
    text: str
    encoding: str
    coded: bool
    original_length: int | None = None

    @classmethod
    def from_bytes(
        cls,
        raw: bytes,
        *,
        name: str | None = None,
        log_failures: bool = False,
    ) -> ReviewText:
        """Decode raw source bytes exactly like the CLI source reader."""
        coded = is_coded(raw.removeprefix(_UTF8_BOM))
        text = _strip_text_bom(decode_source_bytes(raw, log_failures=log_failures))
        return cls(
            name=name,
            text=text,
            encoding=_encoding_name(text, coded=coded),
            coded=coded,
            original_length=len(raw),
        )


class _FrozenDetail(Mapping[str, object]):
    """Read-only row detail that returns copies so nested values stay private."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, object]) -> None:
        self._data: dict[str, object] = copy.deepcopy(dict(data))

    def __getitem__(self, key: str) -> object:
        return copy.deepcopy(self._data[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"FrozenDetail({self._data!r})"


@dataclass(frozen=True, slots=True)
class ReviewRow:
    """One compact review row with its original-source span and exact slice."""

    kind: str
    module_path: str | None
    name: str | None
    line: int | None
    column: int | None
    start: int | None
    end: int | None
    source: str | None
    written: str | None
    clamped: bool | None
    comments: tuple[str, ...]
    detail: Mapping[str, object] | None

    def __post_init__(self) -> None:
        if self.detail is not None:
            object.__setattr__(self, "detail", _FrozenDetail(self.detail))

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "module_path": self.module_path,
            "name": self.name,
            "line": self.line,
            "column": self.column,
            "start": self.start,
            "end": self.end,
            "source": self.source,
            "written": self.written,
            "clamped": self.clamped,
            "comments": list(self.comments),
            "detail": None if self.detail is None else dict(self.detail),
        }

    def to_text(self) -> str:
        """One compact, single-line text form: path, label, span, and source."""
        module = self.module_path if self.module_path is not None else "-"
        label = f"{self.kind} {self.name}" if self.name is not None else self.kind
        location = f"{self.line}:{self.column}" if self.line is not None and self.column is not None else "-"
        span = f"{self.start}:{self.end}" if self.start is not None and self.end is not None else "-"
        parts = [module, label, location, f"[{span}]"]
        if self.source is not None:
            parts.append(_inline_text(self.source))
        if self.written is not None:
            parts.append(f"written={_inline_text(self.written)}")
        if self.clamped:
            parts.append("clamped")
        return " ".join(parts)


@dataclass(frozen=True, slots=True)
class ReviewDocument:
    """The compact review rows and metadata for one parsed source unit."""

    encoding: str
    program: str | None
    rows: tuple[ReviewRow, ...]
    name: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "file": self.name,
            "encoding": self.encoding,
            "program": self.program,
            "rows": [row.to_json() for row in self.rows],
        }

    def to_text(self) -> str:
        return "\n".join(row.to_text() for row in self.rows)


def review_source_text(
    src: str,
    *,
    name: str | None = None,
    coded: bool = False,
    module: str | None = None,
    kinds: str | Sequence[str] | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    outline: bool = False,
    include_comments: bool = True,
    include_literals: bool = True,
    limit: int | None = None,
    log_failures: bool = True,
) -> ReviewDocument:
    """Parse *src* and return its source-preserving review document.

    *coded* marks a decoded byte-coded stream so the document reports the
    ``coded`` flavor, as the CLI does. *module* selects one module path prefix
    or module-type name, *kinds* keeps the named row kinds (singular or plural
    aliases, comma-separated or a sequence), *start_line* and *end_line* bound
    the inclusive one-based start line, *outline* keeps structural rows only,
    *include_comments* and *include_literals* hide those groups, and *limit*
    stops after that many rows. An unmatched module selector or invalid filter
    raises :class:`ReviewFilterError`.
    """
    text = _strip_text_bom(src)
    encoding = _encoding_name(text, coded=coded)
    picture = parse_source_text(text, log_failures=log_failures)
    return _review_picture(
        picture,
        text,
        encoding=encoding,
        name=name,
        module=module,
        kinds=kinds,
        start_line=start_line,
        end_line=end_line,
        outline=outline,
        include_comments=include_comments,
        include_literals=include_literals,
        limit=limit,
    )


def review_source_picture(
    picture: m.BasePicture,
    src: str,
    *,
    name: str | None = None,
    coded: bool = False,
    module: str | None = None,
    kinds: str | Sequence[str] | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    outline: bool = False,
    include_comments: bool = True,
    include_literals: bool = True,
    limit: int | None = None,
) -> ReviewDocument:
    """Return the review document for an already parsed *picture* and its *src* text.

    ``src`` must be the exact decoded source text whose coordinates *picture*
    spans use. The review rows are built without decoding or parsing again, so
    the result matches :func:`review_source_text` on the same text and filters.
    """
    text = _strip_text_bom(src)
    return _review_picture(
        picture,
        text,
        encoding=_encoding_name(text, coded=coded),
        name=name,
        module=module,
        kinds=kinds,
        start_line=start_line,
        end_line=end_line,
        outline=outline,
        include_comments=include_comments,
        include_literals=include_literals,
        limit=limit,
    )


def _review_picture(
    picture: m.BasePicture,
    text: str,
    *,
    encoding: str,
    name: str | None,
    module: str | None,
    kinds: str | Sequence[str] | None,
    start_line: int | None,
    end_line: int | None,
    outline: bool,
    include_comments: bool,
    include_literals: bool,
    limit: int | None,
) -> ReviewDocument:
    rows = _build_rows(picture, text)
    rows = _select_rows(
        rows,
        module=module,
        kinds=kinds,
        start_line=start_line,
        end_line=end_line,
        outline=outline,
        include_comments=include_comments,
        include_literals=include_literals,
        limit=limit,
    )
    return ReviewDocument(encoding=encoding, program=picture.program_name, rows=rows, name=name)


def review_source_file(
    path: Path | str,
    *,
    module: str | None = None,
    kinds: str | Sequence[str] | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    outline: bool = False,
    include_comments: bool = True,
    include_literals: bool = True,
    limit: int | None = None,
    log_failures: bool = True,
) -> ReviewDocument:
    """Read one source file through the decoding path and return its review document."""
    source_path = Path(path)
    raw = source_path.read_bytes()
    source = ReviewText.from_bytes(raw, name=str(source_path), log_failures=log_failures)
    document = review_source_text(
        source.text,
        name=source.name,
        coded=source.coded,
        module=module,
        kinds=kinds,
        start_line=start_line,
        end_line=end_line,
        outline=outline,
        include_comments=include_comments,
        include_literals=include_literals,
        limit=limit,
        log_failures=log_failures,
    )
    return ReviewDocument(
        encoding=source.encoding,
        program=document.program,
        rows=document.rows,
        name=source.name,
    )


def _select_rows(
    rows: Sequence[ReviewRow],
    *,
    module: str | None,
    kinds: str | Sequence[str] | None,
    start_line: int | None,
    end_line: int | None,
    outline: bool,
    include_comments: bool,
    include_literals: bool,
    limit: int | None,
) -> tuple[ReviewRow, ...]:
    wanted_kinds = _resolve_kinds(kinds)
    if outline:
        wanted_kinds = _OUTLINE_KINDS if wanted_kinds is None else wanted_kinds & _OUTLINE_KINDS
    _validate_line_range(start_line=start_line, end_line=end_line)
    if limit is not None and limit < 1:
        raise ValueError("limit must be 1 or greater")
    selected = list(rows)
    if module is not None:
        selected = _filter_module(selected, module)
    if wanted_kinds is not None:
        selected = [row for row in selected if _kind_matches(row, wanted_kinds)]
    if start_line is not None or end_line is not None:
        selected = [row for row in selected if _in_line_range(row, start_line=start_line, end_line=end_line)]
    if not include_comments:
        selected = [row for row in selected if row.kind != "comment"]
    if not include_literals:
        selected = [row for row in selected if not _is_literal_row(row)]
    if limit is not None:
        selected = selected[:limit]
    return tuple(selected)


def _resolve_kinds(kinds: str | Sequence[str] | None) -> frozenset[str] | None:
    if kinds is None:
        return None
    values = (kinds,) if isinstance(kinds, str) else kinds
    resolved: set[str] = set()
    for value in values:
        for part in value.split(","):
            token = part.strip().lower().replace("-", "_")
            if not token:
                raise ReviewFilterError("kind filter requires a non-empty kind")
            canonical = _canonical_kind(token)
            if canonical is None:
                allowed = ", ".join(sorted(_ROW_KINDS))
                raise ReviewFilterError(f"unknown review kind {part.strip()!r}; expected one of {allowed}")
            resolved.add(canonical)
    if not resolved:
        raise ReviewFilterError("kind filter requires at least one kind")
    return frozenset(resolved)


def _canonical_kind(token: str) -> str | None:
    candidates = (token, token[:-1]) if token.endswith("s") else (token,)
    for candidate in candidates:
        canonical = _KIND_ALIASES.get(candidate, candidate)
        if canonical in _ROW_KINDS:
            return canonical
    return None


def _kind_matches(row: ReviewRow, wanted: frozenset[str]) -> bool:
    if row.kind in wanted:
        return True
    return "literal" in wanted and _is_literal_row(row)


def _is_literal_row(row: ReviewRow) -> bool:
    detail = row.detail
    return detail is not None and "literal_type" in detail


def _validate_line_range(*, start_line: int | None, end_line: int | None) -> None:
    if start_line is not None and start_line < 1:
        raise ReviewFilterError("start line must be 1 or greater")
    if end_line is not None and end_line < 1:
        raise ReviewFilterError("end line must be 1 or greater")
    if start_line is not None and end_line is not None and start_line > end_line:
        raise ReviewFilterError(f"line range start {start_line} exceeds end {end_line}")


def _in_line_range(row: ReviewRow, *, start_line: int | None, end_line: int | None) -> bool:
    if row.line is None:
        return False
    if start_line is not None and row.line < start_line:
        return False
    return not (end_line is not None and row.line > end_line)


def _filter_module(rows: Sequence[ReviewRow], module: str) -> list[ReviewRow]:
    try:
        wanted = parse_module_selector(module)
    except ValueError as exc:
        raise ReviewFilterError("module selector requires a path") from exc
    selected = [row for row in rows if _row_matches_module(row, wanted)]
    if not selected:
        raise ReviewFilterError(f"module selector {module!r} matched no rows")
    return selected


def _row_matches_module(row: ReviewRow, wanted: ModuleSelector) -> bool:
    paths: list[tuple[str, ...]] = []
    if row.module_path is not None:
        paths.append(split_module_path_segments(row.module_path))
    if row.kind == "module_instance":
        detail = row.detail or {}
        moduletype_name = detail.get("moduletype_name")
        if isinstance(moduletype_name, str):
            paths.append((moduletype_name,))
    return module_selector_matches_paths(wanted, paths)


def _build_rows(picture: m.BasePicture, source_text: str) -> tuple[ReviewRow, ...]:
    rows: list[ReviewRow] = []
    path: list[str] = []
    for event in walk(picture, emit_leave=True):
        node = event.node
        if event.phase == "leave":
            if isinstance(node, (m.SingleModule, m.FrameModule, m.ModuleTypeDef)):
                path.pop()
            continue

        module_path = "/".join(path) if path else None
        if isinstance(node, m.BasePicture):
            rows.append(_module_row(node, module_path=None, source_text=source_text))
        elif isinstance(node, (m.SingleModule, m.FrameModule, m.ModuleTypeDef)):
            path.append(_module_name(node))
            module_path = "/".join(path)
            rows.append(_module_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, m.ModuleTypeInstance):
            rows.append(_module_instance_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, m.Equation):
            rows.append(_equation_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, m.Sequence):
            rows.append(_sequence_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, m.SFCStep):
            rows.append(_step_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, (m.SFCTransition, m.SFCTransitionSub)):
            rows.append(_transition_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, m.SFCSubsequence):
            rows.append(_subsequence_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, (Assignment, FuncCallStmt, IfStmt)):
            rows.append(_statement_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(
            node,
            (VarRef, BoolOp, NotOp, Compare, BinOp, UnaryOp, FuncCall, TernaryOp),
        ):
            rows.append(_expression_row(node, module_path=module_path, source_text=source_text))
        elif isinstance(node, CodeComment):
            rows.append(_comment_row(node, event=event, module_path=module_path, source_text=source_text))

        rows.extend(_literal_rows(node, module_path=module_path, source_text=source_text))
    return tuple(sorted(rows, key=_row_order_key))


def _row_order_key(row: ReviewRow) -> tuple[bool, int, bool, int, bool, int]:
    return (
        row.start is None,
        row.start or 0,
        row.line is None,
        row.line or 0,
        row.column is None,
        row.column or 0,
    )


def _module_name(node: _NamedModule) -> str:
    if isinstance(node, m.ModuleTypeDef):
        return node.name
    return node.header.name


def _module_row(node: _ModuleNode, *, module_path: str | None, source_text: str) -> ReviewRow:
    if isinstance(node, m.BasePicture):
        span = node.header.declaration_span
        detail: dict[str, object] = {
            "module_kind": "root",
            "name": node.name,
            "program_name": node.program_name,
            "datecode": node.datecode,
            "effective_datecode": node.effective_datecode,
            "is_frame_module": node.is_frame_module,
            "section_order": [section.kind for section in node.sections],
            "section_count": len(node.sections),
            "span_scope": "header",
        }
        return _make_row(
            "module",
            module_path=module_path,
            name=node.name,
            span=span,
            source_text=source_text,
            comments=_module_comments(node),
            detail=detail,
        )
    if isinstance(node, (m.SingleModule, m.FrameModule)):
        detail = {
            "module_kind": "frame" if isinstance(node, m.FrameModule) else "module",
            "name": node.header.name,
            "datecode": node.datecode,
            "effective_datecode": node.effective_datecode,
            "section_order": [section.kind for section in node.sections],
            "section_count": len(node.sections),
            "span_scope": "header",
        }
        return _make_row(
            "module",
            module_path=module_path,
            name=node.header.name,
            span=node.header.declaration_span,
            source_text=source_text,
            comments=_module_comments(node),
            detail=detail,
        )
    detail = {
        "module_kind": "moduletype",
        "name": node.name,
        "datecode": node.datecode,
        "effective_datecode": node.effective_datecode,
        "is_private": node.is_private,
        "section_order": [section.kind for section in node.sections],
        "section_count": len(node.sections),
        "span_scope": "definition",
    }
    return _make_row(
        "module",
        module_path=module_path,
        name=node.name,
        span=node.declaration_span,
        source_text=source_text,
        comments=_module_comments(node),
        detail=detail,
    )


def _module_instance_row(node: m.ModuleTypeInstance, *, module_path: str | None, source_text: str) -> ReviewRow:
    detail: dict[str, object] = {
        "module_kind": "instance",
        "name": node.header.name,
        "moduletype_name": node.moduletype_name,
        "mapping_count": len(node.parametermappings),
        "span_scope": "header",
    }
    return _make_row(
        "module_instance",
        module_path=module_path,
        name=node.header.name,
        span=node.header.declaration_span,
        source_text=source_text,
        comments=tuple(comment.text for comment in node.header.description_comments),
        detail=detail,
    )


def _equation_row(node: m.Equation, *, module_path: str | None, source_text: str) -> ReviewRow:
    detail: dict[str, object] = {
        "equation_kind": node.kind,
        "description": node.description,
        "position": _coord(node.position),
        "size": _coord(node.size),
        "layer": _plain_number(node.layer_info),
        "empty": not node.code,
        "statement_count": sum(not isinstance(item, CodeComment) for item in node.code),
        "comment_count": sum(isinstance(item, CodeComment) for item in node.code),
        "item_order": [_code_item_label(item) for item in node.code],
    }
    return _make_row(
        "equation",
        module_path=module_path,
        name=node.name,
        span=node.declaration_span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _sequence_row(node: m.Sequence, *, module_path: str | None, source_text: str) -> ReviewRow:
    detail: dict[str, object] = {
        "sequence_type": node.type,
        "description": node.description,
        "position": _coord(node.position),
        "size": _coord(node.size),
        "layer": _plain_number(node.layer_info),
        "seq_options": list(node.seq_options),
        "seqcontrol": node.seqcontrol,
        "seqtimer": node.seqtimer,
        "empty": not node.code,
        "element_count": sum(not isinstance(item, CodeComment) for item in node.code),
        "comment_count": sum(isinstance(item, CodeComment) for item in node.code),
        "item_order": [_sfc_item_label(item) for item in node.code],
    }
    return _make_row(
        "sequence",
        module_path=module_path,
        name=node.name,
        span=node.declaration_span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _step_row(node: m.SFCStep, *, module_path: str | None, source_text: str) -> ReviewRow:
    detail: dict[str, object] = {
        "step_kind": node.kind,
        "has_fork": node.fork is not None,
        "fork": _fork_detail(node.fork),
        "block_order": ["enter", "active", "exit"],
        "code_blocks": {
            "enter": _block_detail(node.code.enter),
            "active": _block_detail(node.code.active),
            "exit": _block_detail(node.code.exit),
        },
        "span_scope": "element",
    }
    return _make_row(
        "step",
        module_path=module_path,
        name=node.name,
        span=node.span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _transition_row(
    node: m.SFCTransition | m.SFCTransitionSub, *, module_path: str | None, source_text: str
) -> ReviewRow:
    if isinstance(node, m.SFCTransition):
        condition = node.condition
        detail: dict[str, object] = {
            "transition_kind": "transition",
            "has_condition": condition is not None,
            "condition_kind": expression_kind(condition).value if condition is not None else None,
            "has_fork": node.fork is not None,
            "fork": _fork_detail(node.fork),
            "body_count": 0,
            "body_order": [],
            "span_scope": "element",
        }
    else:
        detail = {
            "transition_kind": "subtransition",
            "has_condition": False,
            "condition_kind": None,
            "has_fork": False,
            "fork": None,
            "body_count": len(node.body),
            "body_order": [_sfc_item_label(item) for item in node.body],
            "span_scope": "element",
        }
    return _make_row(
        "transition",
        module_path=module_path,
        name=node.name,
        span=node.span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _subsequence_row(node: m.SFCSubsequence, *, module_path: str | None, source_text: str) -> ReviewRow:
    kind = "subsequence" if node.kind == "sequence" else "substep"
    detail: dict[str, object] = {
        "subsequence_kind": node.kind,
        "body_count": len(node.body),
        "body_order": [_sfc_item_label(item) for item in node.body],
        "span_scope": "element",
    }
    return _make_row(
        kind,
        module_path=module_path,
        name=node.name,
        span=node.span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _statement_row(node: Assignment | FuncCallStmt | IfStmt, *, module_path: str | None, source_text: str) -> ReviewRow:
    if isinstance(node, Assignment):
        name: str | None = node.target.name
        detail: dict[str, object] = {
            "statement_kind": statement_kind(node).value,
            "target": node.target.name,
            "value_kind": expression_kind(node.value).value,
        }
    elif isinstance(node, FuncCallStmt):
        name = node.call.name
        detail = {
            "statement_kind": statement_kind(node).value,
            "call_name": node.call.name,
            "arg_count": len(node.call.args),
        }
    else:
        name = None
        detail = {
            "statement_kind": statement_kind(node).value,
            "branch_count": len(node.branches),
            "has_else": node.else_block is not None,
        }
    return _make_row(
        "statement",
        module_path=module_path,
        name=name,
        span=node.span,
        source_text=source_text,
        comments=_comments_in(node),
        detail=detail,
    )


def _expression_row(node: _ExpressionNode, *, module_path: str | None, source_text: str) -> ReviewRow:
    node_kind = expression_kind(node).value
    if isinstance(node, VarRef):
        name: str | None = node.name
        detail: dict[str, object] = {
            "expression_kind": node_kind,
            "state": node.state,
            "segments": [
                {"spelling": segment.spelling, "quoted": segment.quoted, "content": segment.content}
                for segment in node.segments
            ],
        }
    elif isinstance(node, BoolOp):
        name = node.op
        detail = {
            "expression_kind": node_kind,
            "operator": node.op,
            "operand_count": len(node.operands),
            "operand_kinds": [expression_kind(operand).value for operand in node.operands],
        }
    elif isinstance(node, NotOp):
        name = "NOT"
        detail = {
            "expression_kind": node_kind,
            "operand_kind": expression_kind(node.operand).value,
        }
    elif isinstance(node, Compare | BinOp):
        name = node.op
        detail = {
            "expression_kind": node_kind,
            "operator": node.op,
            "left_kind": expression_kind(node.left).value,
            "right_kind": expression_kind(node.right).value,
        }
    elif isinstance(node, UnaryOp):
        name = node.op
        detail = {
            "expression_kind": node_kind,
            "operator": node.op,
            "operand_kind": expression_kind(node.operand).value,
        }
    elif isinstance(node, FuncCall):
        name = node.name
        detail = {
            "expression_kind": node_kind,
            "arg_count": len(node.args),
            "arg_kinds": [expression_kind(argument).value for argument in node.args],
        }
    else:
        name = "IF"
        detail = {
            "expression_kind": node_kind,
            "branch_count": len(node.branches),
            "branch_kinds": [
                [expression_kind(condition).value, expression_kind(then_value).value]
                for condition, then_value in node.branches
            ],
            "has_else": node.else_expr is not None,
            "else_kind": expression_kind(node.else_expr).value if node.else_expr is not None else None,
        }
    return _make_row(
        "expression",
        module_path=module_path,
        name=name,
        span=node.span,
        source_text=source_text,
        detail=detail,
    )


def _literal_rows(node: object, *, module_path: str | None, source_text: str) -> list[ReviewRow]:
    rows: list[ReviewRow] = []
    for leaf in iter_literal_leaves(node):
        value = leaf.value
        if not isinstance(value, (m.IntLiteral, m.FloatLiteral)):
            continue
        span = value.span
        kind_name = (
            expression_kind(int(value)).value
            if isinstance(value, m.IntLiteral)
            else expression_kind(float(value)).value
        )
        detail: dict[str, object] = {
            "expression_kind": kind_name,
            "literal_type": type(value).__name__,
            "value": int(value) if isinstance(value, m.IntLiteral) else float(value),
            "owner": type(node).__name__,
            "field": leaf.field,
            "relation": leaf.relation,
            "clamped": value.clamped,
        }
        rows.append(
            _make_row(
                "expression",
                module_path=module_path,
                name=value.written if value.written is not None else str(detail["value"]),
                span=span,
                source_text=source_text,
                written=value.written,
                clamped=value.clamped,
                detail=detail,
            )
        )
    return rows


def _comment_row(node: CodeComment, *, event: WalkEvent, module_path: str | None, source_text: str) -> ReviewRow:
    parent = event.parents[-1] if len(event.parents) else None
    detail: dict[str, object] = {
        "role": event.field,
        "parent": type(parent).__name__ if parent is not None else None,
        "content": node.content,
    }
    return _make_row(
        "comment",
        module_path=module_path,
        name=None,
        span=node.span,
        source_text=source_text,
        comments=(node.text,),
        detail=detail,
    )


def _make_row(
    kind: str,
    *,
    module_path: str | None,
    name: str | None,
    span: m.SourceSpan | None,
    source_text: str,
    written: str | None = None,
    clamped: bool | None = None,
    comments: Sequence[str] = (),
    detail: dict[str, object] | None = None,
) -> ReviewRow:
    line: int | None = None
    column: int | None = None
    start: int | None = None
    end: int | None = None
    source: str | None = None
    if span is not None:
        start, end = clamped_span_offsets(source_text, span)
        line = span.line
        column = span.column
        source = source_text[start:end]
    return ReviewRow(
        kind=kind,
        module_path=module_path,
        name=name,
        line=line,
        column=column,
        start=start,
        end=end,
        source=source,
        written=written,
        clamped=clamped,
        comments=tuple(comments),
        detail=detail,
    )


def _module_comments(node: _ModuleNode) -> tuple[str, ...]:
    comments: list[str] = []
    if isinstance(node, m.BasePicture):
        if node.header_info is not None and node.header_info.description is not None:
            comments.append(node.header_info.description.text)
        comments.extend(comment.text for comment in node.header.description_comments)
        comments.extend(comment.text for comment in node.trailing_comments)
    elif isinstance(node, (m.SingleModule, m.FrameModule)):
        comments.extend(comment.text for comment in node.header.description_comments)
        comments.extend(comment.text for comment in node.trailing_comments)
    else:
        comments.extend(comment.text for comment in node.description_comments)
        comments.extend(comment.text for comment in node.trailing_comments)
    return tuple(comments)


def _comments_in(node: object) -> tuple[str, ...]:
    return tuple(event.node.text for event in walk(node) if isinstance(event.node, CodeComment))


def _block_detail(items: Sequence[object]) -> dict[str, object]:
    return {
        "count": len(items),
        "order": [_code_item_label(item) for item in items],
    }


def _code_item_label(item: object) -> str:
    if isinstance(item, CodeComment):
        return "comment"
    if isinstance(item, Assignment):
        return "assignment"
    if isinstance(item, FuncCallStmt):
        return "func_call_stmt"
    return "if_stmt"


def _sfc_item_label(item: object) -> str:
    if isinstance(item, m.SFCStep):
        return "step"
    if isinstance(item, m.SFCTransition):
        return "transition"
    if isinstance(item, m.SFCTransitionSub):
        return "subtransition"
    if isinstance(item, m.SFCAlternative):
        return "alternative"
    if isinstance(item, m.SFCParallel):
        return "parallel"
    if isinstance(item, m.SFCSubsequence):
        return item.kind
    return "comment" if isinstance(item, CodeComment) else type(item).__name__


def _fork_detail(fork: m.SFCFork | None) -> dict[str, object] | None:
    if fork is None:
        return None
    return {"targets": list(fork.targets), "has_break": fork.has_break}


def _coord(value: tuple[float, float] | tuple[float, float, float, float, float] | None) -> list[float] | None:
    if value is None:
        return None
    return [float(item) for item in value]


def _plain_number(value: int | None) -> int | None:
    return int(value) if value is not None else None


def _inline_text(value: str) -> str:
    return value.replace("\r\n", "\\r\\n").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
