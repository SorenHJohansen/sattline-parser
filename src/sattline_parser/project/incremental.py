"""Incremental source assembly from cached declaration fragments.

This module owns the file-level incremental parse path. It decodes source bytes
with the normal parse pipeline, scans the new layout against the cached layout,
reuses whole unchanged sections and datecode-matched declaration fragments, and
rebuilds changed definitions or submodules sections. Any ambiguity, structural
mismatch, missing cache entry, parse or transform failure, or failed sanity
check falls back to :func:`~sattline_parser.source_io.parse_source_bytes` so
error type, message, position, and diagnostics stay identical to a full parse.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast

from sattline_parser.incremental import fragment as _fragment_module
from sattline_parser.incremental.fragment import (
    DeclarationFragment,
)
from sattline_parser.incremental.rebase import map_ast_spans, rebase_ast
from sattline_parser.incremental.scan import (
    DefinitionsKind,
    ScannedDeclaration,
    ScannedLayout,
    ScannedSection,
    layout_from_parsed,
    scan_layout,
)
from sattline_parser.models import ast_model as m
from sattline_parser.models._reflection import (
    dataclass_field_items,
    is_dataclass_instance,
    is_immutable_leaf,
)
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
)
from sattline_parser.models.datecode import effective_datecode
from sattline_parser.models.walk import MODULE_AGGREGATE_FIELDS, has_module_sections
from sattline_parser.preprocessing import is_coded, preprocess_source
from sattline_parser.revisions import (
    DeclarationKind,
    UnitKind,
    declaration_group_key,
)
from sattline_parser.source_document import SourceDocument
from sattline_parser.source_io import MAX_SOURCE_DEPTH, decode_source_bytes, parse_source_bytes

from .fragment_cache import (
    FragmentASTCache,
    FragmentCacheState,
    FragmentIdentity,
    declaration_identity,
)
from .models import LoadMode

parse_declaration_fragment = _fragment_module.parse_declaration_fragment
_DEFAULT_PARSE_DECLARATION_FRAGMENT = parse_declaration_fragment

__all__ = [
    "FragmentDecision",
    "IncrementalParseResult",
    "build_fragment_state",
    "parse_source_bytes_incremental",
]

type _DeclarationNode = DataType | ModuleTypeDef | SingleModule | FrameModule | ModuleTypeInstance
type _Outcome = Literal["reused", "reparsed"]

_UTF8_BOM = b"\xef\xbb\xbf"
_ATOMIC_TYPES = (bool, int, float, str, bytes)
_DECLARATION_TYPES: Final[dict[DeclarationKind, type[object]]] = {
    DeclarationKind.RECORD: DataType,
    DeclarationKind.MODULE_TYPE: ModuleTypeDef,
    DeclarationKind.MODULE: SingleModule,
    DeclarationKind.FRAME_MODULE: FrameModule,
    DeclarationKind.MODULE_INSTANCE: ModuleTypeInstance,
}


@dataclass(frozen=True, slots=True)
class FragmentDecision:
    """One top-level declaration reuse or reparse decision."""

    identity: FragmentIdentity
    kind: DeclarationKind
    name: str
    outcome: Literal["reused", "reparsed"]
    reason: str | None
    old_effective_datecode: int | None
    new_effective_datecode: int | None
    old_datecode: int | None
    new_datecode: int | None

    @property
    def old_written_datecode(self) -> int | None:
        """The old written datecode (alias for :attr:`old_datecode`)."""
        return self.old_datecode

    @property
    def new_written_datecode(self) -> int | None:
        """The new written datecode (alias for :attr:`new_datecode`)."""
        return self.new_datecode


@dataclass(frozen=True, slots=True)
class IncrementalParseResult:
    """Result of one parse, including reuse instrumentation and new cache state."""

    picture: BasePicture
    used_incremental: bool
    decisions: tuple[FragmentDecision, ...]
    fallback_reason: str | None
    reused_count: int
    reparsed_count: int
    state: FragmentCacheState | None


class _IncrementalFallbackError(Exception):
    """Internal signal to discard partial work and run a full parse."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _mode_key(mode: LoadMode | str) -> str:
    if isinstance(mode, LoadMode):
        return mode.value
    return mode


def _is_coded_bytes(raw_bytes: bytes) -> bool:
    return is_coded(raw_bytes) or (raw_bytes.startswith(_UTF8_BOM) and is_coded(raw_bytes[len(_UTF8_BOM) :]))


def parse_source_bytes_incremental(
    raw_bytes: bytes,
    *,
    source_path: Path,
    mode: LoadMode | str,
    cache: FragmentASTCache | None,
    log_failures: bool = True,
    debug: Callable[[str], None] | None = None,
) -> IncrementalParseResult:
    """Parse *raw_bytes* reusing fragments from *cache* when provably safe."""
    mode_key = _mode_key(mode)
    if cache is None or not cache.enabled:
        reason = "cache-unavailable" if cache is None else "cache-disabled"
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=None,
            reason=reason,
        )
    if _is_coded_bytes(raw_bytes):
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=None,
            reason="coded-input",
        )
    try:
        decoded = decode_source_bytes(
            raw_bytes,
            debug=None,
            source_path=source_path,
            log_failures=False,
        )
    except Exception:  # noqa: BLE001 - the full parse reproduces decode errors exactly
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=None,
            reason="decode-failed",
        )
    source_text = decoded[1:] if decoded.startswith("\ufeff") else decoded
    try:
        source_document = preprocess_source(source_text)
    except Exception:  # noqa: BLE001 - the full parse reproduces preprocess errors exactly
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=None,
            reason="preprocess-failed",
        )
    if not source_document.is_identity():
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=None,
            reason="compressed-input",
        )
    old_state = cache.load_state(source_path, mode_key)
    if old_state is None:
        old_state = cache.load_state_for_reparse(source_path, mode_key)
    if old_state is None:
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=source_text,
            reason="no-cached-state",
        )
    try:
        return _assemble_incremental(source_text, old_state)
    except _IncrementalFallbackError as exc:
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=source_text,
            reason=exc.reason,
        )
    except Exception as exc:  # noqa: BLE001 - any incremental failure falls back safely
        return _full_parse(
            raw_bytes,
            source_path=source_path,
            cache=cache,
            debug=debug,
            log_failures=log_failures,
            plain_source=source_text,
            reason=f"incremental-error:{type(exc).__name__}",
        )


def _full_parse(
    raw_bytes: bytes,
    *,
    source_path: Path,
    cache: FragmentASTCache | None,
    debug: Callable[[str], None] | None,
    log_failures: bool,
    plain_source: str | None,
    reason: str,
) -> IncrementalParseResult:
    picture = parse_source_bytes(
        raw_bytes,
        debug=debug,
        source_path=source_path,
        log_failures=log_failures,
    )
    state = None
    if plain_source is not None and cache is not None and cache.enabled:
        state = build_fragment_state(picture, plain_source)
    return IncrementalParseResult(
        picture=picture,
        used_incremental=False,
        decisions=(),
        fallback_reason=reason,
        reused_count=0,
        reparsed_count=0,
        state=state,
    )


def build_fragment_state(picture: BasePicture, source_text: str) -> FragmentCacheState | None:
    """Build a reusable fragment cache state from a freshly parsed picture.

    Returns ``None`` when the layout is unsafe, a datecode-bearing declaration
    (including the base picture) lacks a datecode, declarations have duplicate
    or conflicting groups, or the spans cannot be localized safely.
    """
    try:
        layout = layout_from_parsed(picture, source_text)
        if layout.unsafe_reason is not None:
            return None
        if picture.datecode is None:
            return None
        if _layout_reuse_problem(layout, len(source_text)) is not None:
            return None
        document = SourceDocument.identity(source_text)
        sections: list[ModuleSection] = []
        declarations: dict[FragmentIdentity, DeclarationFragment] = {}
        if len(picture.sections) != len(layout.sections):
            return None
        for section, scanned in zip(picture.sections, layout.sections, strict=True):
            section_span = section.span
            if section_span is None or section_span.start != scanned.start or section_span.end != scanned.end:
                return None
            if section_span.line != document.line_col(scanned.start)[0]:
                return None
            if section_span.column != document.line_col(scanned.start)[1]:
                return None
            sections.append(_localize_section(section, scanned, source_text))
            nodes = _section_top_level_nodes(section)
            if len(nodes) != len(scanned.declarations):
                return None
            for node, descriptor in zip(nodes, scanned.declarations, strict=True):
                if _declaration_problem(node, descriptor, document) is not None:
                    return None
                identity = declaration_identity(descriptor)
                if identity in declarations:
                    return None
                declarations[identity] = _localize_declaration(node, descriptor, source_text)
        return FragmentCacheState(
            layout=layout,
            root_shell=_root_shell_from_picture(picture),
            sections=tuple(sections),
            declarations=declarations,
        )
    except Exception:  # noqa: BLE001 - an unbuildable state is simply not reused
        return None


def _assemble_incremental(source_text: str, old_state: FragmentCacheState) -> IncrementalParseResult:
    old_layout = old_state.layout
    if old_layout.unsafe_reason is not None:
        raise _IncrementalFallbackError(f"layout-unsafe: {old_layout.unsafe_reason}")
    if old_state.root_shell.datecode is None:
        raise _IncrementalFallbackError("reuse-rejected: base picture datecode is missing")
    if list(old_state.root_shell.sections):
        raise _IncrementalFallbackError("reuse-rejected: cached root shell has sections")
    _validate_cached_state_shape(old_state)
    old_problem = _layout_reuse_problem(old_layout, old_layout.file_end)
    if old_problem is not None:
        raise _IncrementalFallbackError(f"reuse-rejected: {old_problem}")
    new_layout = scan_layout(source_text, old_layout)
    if new_layout.unsafe_reason is not None:
        raise _IncrementalFallbackError(f"layout-unsafe: {new_layout.unsafe_reason}")
    new_problem = _layout_reuse_problem(new_layout, len(source_text))
    if new_problem is not None:
        raise _IncrementalFallbackError(f"reuse-rejected: {new_problem}")
    document = SourceDocument.identity(source_text)
    new_sections_global: list[ModuleSection] = []
    new_sections_local: list[ModuleSection] = []
    new_declarations: dict[FragmentIdentity, DeclarationFragment] = {}
    decisions: list[FragmentDecision] = []
    for index, (old_scanned, new_scanned) in enumerate(zip(old_layout.sections, new_layout.sections, strict=True)):
        cached_section = old_state.sections[index]
        if new_scanned.content_check == old_scanned.content_check:
            _reuse_whole_section(
                old_state,
                old_scanned,
                new_scanned,
                cached_section,
                source_text,
                document,
                new_sections_global,
                new_sections_local,
                new_declarations,
                decisions,
            )
        else:
            _rebuild_changed_section(
                old_state,
                old_scanned,
                new_scanned,
                source_text,
                document,
                new_sections_global,
                new_sections_local,
                new_declarations,
                decisions,
            )
    picture = _assemble_picture(old_state, old_layout, new_layout, new_sections_global, source_text, document)
    new_state = FragmentCacheState(
        layout=new_layout,
        root_shell=_root_shell_from_picture(picture),
        sections=tuple(new_sections_local),
        declarations=new_declarations,
    )
    _validate_assembled_picture(picture, new_layout, source_text, document)
    _validate_new_state(new_state, new_layout, new_declarations, source_text)
    reused = sum(1 for decision in decisions if decision.outcome == "reused")
    reparsed = sum(1 for decision in decisions if decision.outcome == "reparsed")
    return IncrementalParseResult(
        picture=picture,
        used_incremental=True,
        decisions=tuple(decisions),
        fallback_reason=None,
        reused_count=reused,
        reparsed_count=reparsed,
        state=new_state,
    )


def _validate_cached_state_shape(state: FragmentCacheState) -> None:
    if len(state.sections) != len(state.layout.sections):
        raise _IncrementalFallbackError("reuse-rejected: cached section count mismatch")
    for cached, scanned in zip(state.sections, state.layout.sections, strict=True):
        if cached.kind != scanned.kind or cached.definitions_kind != scanned.definitions_kind:
            raise _IncrementalFallbackError("reuse-rejected: cached section kind mismatch")


def _reuse_whole_section(
    old_state: FragmentCacheState,
    old_scanned: ScannedSection,
    new_scanned: ScannedSection,
    cached_section: ModuleSection,
    source_text: str,
    document: SourceDocument,
    new_sections_global: list[ModuleSection],
    new_sections_local: list[ModuleSection],
    new_declarations: dict[FragmentIdentity, DeclarationFragment],
    decisions: list[FragmentDecision],
) -> None:
    if len(old_scanned.declarations) != len(new_scanned.declarations):
        raise _IncrementalFallbackError("reuse-rejected: declaration count changed in unchanged section")
    global_section = rebase_ast(cached_section, source_text=source_text, offset=new_scanned.start)
    new_sections_global.append(global_section)
    new_sections_local.append(cached_section)
    for old_decl, new_decl in zip(old_scanned.declarations, new_scanned.declarations, strict=True):
        identity = declaration_identity(new_decl)
        if identity != declaration_identity(old_decl):
            raise _IncrementalFallbackError("reuse-rejected: declaration identity changed in unchanged section")
        cached_fragment = old_state.declarations.get(identity)
        if cached_fragment is None:
            raise _IncrementalFallbackError(f"reuse-rejected: missing cached fragment for {new_decl.name!r}")
        new_declarations[identity] = cached_fragment
        decisions.append(_decision(old_decl, new_decl, identity, "reused", "unchanged-section"))


def _rebuild_changed_section(
    old_state: FragmentCacheState,
    old_scanned: ScannedSection,
    new_scanned: ScannedSection,
    source_text: str,
    document: SourceDocument,
    new_sections_global: list[ModuleSection],
    new_sections_local: list[ModuleSection],
    new_declarations: dict[FragmentIdentity, DeclarationFragment],
    decisions: list[FragmentDecision],
) -> None:
    if new_scanned.kind not in ("definitions", "submodules"):
        raise _IncrementalFallbackError(f"reuse-rejected: changed opaque section {new_scanned.kind}")
    if len(old_scanned.declarations) != len(new_scanned.declarations):
        raise _IncrementalFallbackError("reuse-rejected: declaration count changed in rebuilt section")
    section_text = source_text[new_scanned.start : new_scanned.end]
    local_children: list[_DeclarationNode] = []
    global_children: list[_DeclarationNode] = []
    for old_decl, new_decl in zip(old_scanned.declarations, new_scanned.declarations, strict=True):
        identity = declaration_identity(new_decl)
        if identity != declaration_identity(old_decl):
            raise _IncrementalFallbackError("reuse-rejected: declaration identity changed in rebuilt section")
        local_node, global_node, outcome, reason = _rebuild_declaration(
            old_state,
            old_decl,
            new_decl,
            identity,
            source_text,
        )
        local_children.append(local_node)
        global_children.append(global_node)
        new_declarations[identity] = local_node
        decisions.append(_decision(old_decl, new_decl, identity, outcome, reason))
    section_span = _span_for(new_scanned.start, new_scanned.end, document)
    global_section = _build_section(new_scanned, global_children, section_span)
    new_sections_global.append(global_section)
    local_children_in_section: list[_DeclarationNode] = []
    local_document = SourceDocument.identity(section_text)
    for local_node, new_decl in zip(local_children, new_scanned.declarations, strict=True):
        local_children_in_section.append(
            rebase_ast(
                local_node,
                source_text=section_text,
                offset=new_decl.start - new_scanned.start,
            )
        )
    local_span = _span_for(0, len(section_text), local_document)
    new_sections_local.append(_build_section(new_scanned, local_children_in_section, local_span))


def _rebuild_declaration(
    old_state: FragmentCacheState,
    old_decl: ScannedDeclaration,
    new_decl: ScannedDeclaration,
    identity: FragmentIdentity,
    source_text: str,
) -> tuple[_DeclarationNode, _DeclarationNode, _Outcome, str]:
    if new_decl.kind is DeclarationKind.MODULE_INSTANCE:
        local_node = _parse_new_fragment(source_text, new_decl)
        global_node = rebase_ast(local_node, source_text=source_text, offset=new_decl.start)
        return local_node, global_node, "reparsed", "module-instance"
    if old_decl.datecode is None or new_decl.datecode is None:
        raise _IncrementalFallbackError(f"reuse-rejected: missing datecode for {new_decl.name!r}")
    old_effective = effective_datecode(old_decl.datecode)
    new_effective = effective_datecode(new_decl.datecode)
    if old_effective == new_effective:
        cached = old_state.declarations.get(identity)
        if cached is None:
            raise _IncrementalFallbackError(f"reuse-rejected: missing cached fragment for {new_decl.name!r}")
        _validate_cached_fragment(cached, old_decl)
        local_node = cached
        global_node = rebase_ast(local_node, source_text=source_text, offset=new_decl.start)
        return local_node, global_node, "reused", "datecode-matched"
    local_node = _parse_new_fragment(source_text, new_decl)
    global_node = rebase_ast(local_node, source_text=source_text, offset=new_decl.start)
    return local_node, global_node, "reparsed", "datecode-changed"


def _parse_new_fragment(source_text: str, declaration: ScannedDeclaration) -> DeclarationFragment:
    fragment_text = source_text[declaration.start : declaration.end]
    parser = parse_declaration_fragment
    if parser is _DEFAULT_PARSE_DECLARATION_FRAGMENT:
        parser = _fragment_module.parse_declaration_fragment
    return parser(fragment_text, declaration.kind)


def _validate_cached_fragment(fragment: DeclarationFragment, descriptor: ScannedDeclaration) -> None:
    expected = _DECLARATION_TYPES.get(descriptor.kind)
    if expected is None or not isinstance(fragment, expected):
        raise _IncrementalFallbackError("reuse-rejected: cached fragment node type mismatch")
    if descriptor.kind is DeclarationKind.MODULE_INSTANCE:
        return
    node_datecode = cast("DataType | ModuleTypeDef | SingleModule | FrameModule", fragment).datecode
    if node_datecode != descriptor.datecode:
        raise _IncrementalFallbackError("reuse-rejected: cached fragment datecode mismatch")


def _build_section(
    scanned: ScannedSection,
    children: Sequence[_DeclarationNode],
    span: SourceSpan,
) -> ModuleSection:
    if scanned.kind == "definitions":
        return ModuleSection(
            kind="definitions",
            definitions_kind=cast(DefinitionsKind, scanned.definitions_kind),
            declarations=cast("list[DataType | ModuleTypeDef]", list(children)),
            span=span,
        )
    if scanned.kind == "submodules":
        return ModuleSection(
            kind="submodules",
            submodules=cast("list[SingleModule | FrameModule | ModuleTypeInstance]", list(children)),
            span=span,
        )
    raise _IncrementalFallbackError(f"reuse-rejected: cannot rebuild opaque section {scanned.kind}")


def _assemble_picture(
    old_state: FragmentCacheState,
    old_layout: ScannedLayout,
    new_layout: ScannedLayout,
    sections: Sequence[ModuleSection],
    source_text: str,
    document: SourceDocument,
) -> BasePicture:
    footer_delta = new_layout.footer_start - old_layout.footer_start
    old_footer_start = old_layout.footer_start
    source_length = len(source_text)

    def map_span(span: SourceSpan) -> SourceSpan:
        start = span.start
        end = span.end
        if span.start >= old_footer_start:
            start += footer_delta
            end += footer_delta
        elif span.end >= old_footer_start:
            end += footer_delta
        if start < 0 or end < start or end > source_length:
            raise _IncrementalFallbackError("assembly-failed: mapped root span is out of bounds")
        line, column = document.line_col(start)
        return SourceSpan(start=start, end=end, line=line, column=column)

    mapped_shell = map_ast_spans(old_state.root_shell, map_span)
    if list(mapped_shell.sections):
        raise _IncrementalFallbackError("assembly-failed: mapped root shell has sections")
    return BasePicture(
        header=mapped_shell.header,
        name=mapped_shell.name,
        program_name=mapped_shell.program_name,
        header_info=mapped_shell.header_info,
        position=mapped_shell.position,
        origin_file=mapped_shell.origin_file,
        origin_lib=mapped_shell.origin_lib,
        trailing_comments=list(mapped_shell.trailing_comments),
        datecode=mapped_shell.datecode,
        is_frame_module=mapped_shell.is_frame_module,
        sections=list(sections),
        full_range=mapped_shell.full_range,
    )


def _decision(
    old_decl: ScannedDeclaration,
    new_decl: ScannedDeclaration,
    identity: FragmentIdentity,
    outcome: _Outcome,
    reason: str | None,
) -> FragmentDecision:
    return FragmentDecision(
        identity=identity,
        kind=new_decl.kind,
        name=new_decl.name,
        outcome=outcome,
        reason=reason,
        old_effective_datecode=effective_datecode(old_decl.datecode),
        new_effective_datecode=effective_datecode(new_decl.datecode),
        old_datecode=old_decl.datecode,
        new_datecode=new_decl.datecode,
    )


def _layout_reuse_problem(layout: ScannedLayout, source_length: int) -> str | None:
    previous_end = layout.root_body_start
    if layout.root_body_start < 0 or layout.header_end < layout.root_body_start or layout.header_end > source_length:
        return "root header bounds are invalid"
    if layout.footer_start < 0 or layout.footer_start > source_length:
        return "footer bounds are invalid"
    all_declarations: list[ScannedDeclaration] = []
    for index, section in enumerate(layout.sections):
        if section.start < previous_end or section.end <= section.start or section.end > layout.footer_start:
            return f"section {index} span is out of order or bounds"
        previous_end = section.end
        problem = _scanned_tree_problem(section.declarations, section.start, section.end)
        if problem is not None:
            return f"section {index}: {problem}"
        all_declarations.extend(_iter_scanned_declarations(section.declarations))
    if not layout.sections:
        return "no sections"
    for declaration in all_declarations:
        if declaration.kind is not DeclarationKind.MODULE_INSTANCE and declaration.datecode is None:
            return f"missing datecode for {declaration.kind.value} {declaration.name!r}"
        if declaration.kind is DeclarationKind.MODULE_INSTANCE and declaration.datecode is not None:
            return f"module instance {declaration.name!r} unexpectedly has a datecode"
    counts: dict[tuple[object, ...], int] = {}
    top_level_identities: set[FragmentIdentity] = set()
    for section in layout.sections:
        for declaration in section.declarations:
            identity = declaration_identity(declaration)
            if identity in top_level_identities:
                return f"duplicate top-level declaration identity {declaration.name!r}"
            top_level_identities.add(identity)
    for declaration in all_declarations:
        group_key = declaration_group_key(
            owner_key="",
            library_key=None,
            unit_kind=UnitKind.UNKNOWN,
            kind=declaration.kind,
            name=declaration.name,
            qualified_path_key=declaration.qualified_path_key,
            instance_type_key=declaration.moduletype_name,
        )
        counts[group_key] = counts.get(group_key, 0) + 1
    if any(count > 1 for count in counts.values()):
        return "duplicate declaration group"
    return None


def _iter_scanned_declarations(declarations: Sequence[ScannedDeclaration]) -> Iterator[ScannedDeclaration]:
    stack = list(reversed(declarations))
    while stack:
        declaration = stack.pop()
        yield declaration
        stack.extend(reversed(declaration.children))


def _scanned_tree_problem(
    declarations: Sequence[ScannedDeclaration],
    start_limit: int,
    end_limit: int,
) -> str | None:
    previous_end = start_limit
    for declaration in declarations:
        if declaration.start < previous_end or declaration.end > end_limit:
            return f"declaration {declaration.name!r} is out of order or bounds"
        previous_end = declaration.end
        nested_problem = _scanned_children_problem(declaration)
        if nested_problem is not None:
            return nested_problem
    return None


def _scanned_children_problem(declaration: ScannedDeclaration) -> str | None:
    previous_end = declaration.start
    for child in declaration.children:
        if child.start < previous_end or child.end > declaration.end or child.end <= child.start:
            return f"nested declaration {child.name!r} is out of order or bounds"
        previous_end = child.end
        nested_problem = _scanned_children_problem(child)
        if nested_problem is not None:
            return nested_problem
    return None


def _root_shell_from_picture(picture: BasePicture) -> BasePicture:
    return BasePicture(
        header=picture.header,
        name=picture.name,
        program_name=picture.program_name,
        header_info=picture.header_info,
        position=picture.position,
        origin_file=picture.origin_file,
        origin_lib=picture.origin_lib,
        trailing_comments=list(picture.trailing_comments),
        datecode=picture.datecode,
        is_frame_module=picture.is_frame_module,
        sections=[],
        full_range=picture.full_range,
    )


def _localize_section(section: ModuleSection, scanned: ScannedSection, source_text: str) -> ModuleSection:
    local_text = source_text[scanned.start : scanned.end]
    local = rebase_ast(section, source_text=local_text, offset=-scanned.start)
    local_span = local.span
    if local_span != SourceSpan(start=0, end=len(local_text), line=1, column=1):
        raise ValueError("localized section span does not match its section slice")
    return local


def _localize_declaration(
    node: _DeclarationNode,
    descriptor: ScannedDeclaration,
    source_text: str,
) -> DeclarationFragment:
    local_text = source_text[descriptor.start : descriptor.end]
    local = rebase_ast(node, source_text=local_text, offset=-descriptor.start)
    local_span = _declaration_node_span(local)
    expected = SourceSpan(start=0, end=len(local_text), line=1, column=1)
    if local_span != expected:
        raise ValueError("localized declaration span does not match its declaration slice")
    return local


def _section_top_level_nodes(section: ModuleSection) -> list[_DeclarationNode]:
    if section.kind == "definitions":
        return cast("list[_DeclarationNode]", list(section.declarations))
    if section.kind == "submodules":
        return cast("list[_DeclarationNode]", list(section.submodules))
    return []


def _declaration_child_nodes(node: object) -> list[_DeclarationNode]:
    if isinstance(node, (SingleModule, FrameModule, ModuleTypeDef)):
        if node.sections:
            children: list[_DeclarationNode] = []
            for section in node.sections:
                if section.kind == "definitions":
                    children.extend(cast("list[_DeclarationNode]", list(section.declarations)))
                elif section.kind == "submodules":
                    children.extend(cast("list[_DeclarationNode]", list(section.submodules)))
            return children
        return cast("list[_DeclarationNode]", list(node.submodules))
    return []


def _declaration_problem(
    node: object,
    descriptor: ScannedDeclaration,
    document: SourceDocument,
) -> str | None:
    expected = _DECLARATION_TYPES.get(descriptor.kind)
    if expected is None or not isinstance(node, expected):
        return f"node type does not match declaration kind {descriptor.kind.value}"
    declaration_node = cast(_DeclarationNode, node)
    if isinstance(declaration_node, ModuleTypeInstance):
        if declaration_node.moduletype_name != descriptor.moduletype_name:
            return "module instance type does not match scanner descriptor"
    elif isinstance(declaration_node, (DataType, ModuleTypeDef)):
        if declaration_node.datecode != descriptor.datecode:
            return "declaration datecode does not match scanner descriptor"
    elif declaration_node.datecode != descriptor.datecode:
        return "declaration datecode does not match scanner descriptor"
    name = (
        declaration_node.name
        if isinstance(declaration_node, (DataType, ModuleTypeDef))
        else declaration_node.header.name
    )
    if name != descriptor.name:
        return "declaration name does not match scanner descriptor"
    span = _declaration_node_span(declaration_node)
    if span is None or span.start != descriptor.start or span.end != descriptor.end:
        return "declaration span does not match scanner descriptor"
    line, column = document.line_col(descriptor.start)
    if span.line != line or span.column != column:
        return "declaration span line or column does not match source"
    children = _declaration_child_nodes(declaration_node)
    if len(children) != len(descriptor.children):
        return "nested declaration count does not match scanner descriptor"
    for child, child_descriptor in zip(children, descriptor.children, strict=True):
        child_problem = _declaration_problem(child, child_descriptor, document)
        if child_problem is not None:
            return child_problem
    return None


def _declaration_node_span(node: _DeclarationNode) -> SourceSpan | None:
    if isinstance(node, (DataType, ModuleTypeDef)):
        return node.declaration_span
    return node.full_range


def _span_for(start: int, end: int, document: SourceDocument) -> SourceSpan:
    line, column = document.line_col(start)
    return SourceSpan(start=start, end=end, line=line, column=column)


def _validate_assembled_picture(
    picture: BasePicture,
    layout: ScannedLayout,
    source_text: str,
    document: SourceDocument,
) -> None:
    if len(picture.sections) != len(layout.sections):
        raise _IncrementalFallbackError("sanity-failed: picture section count mismatch")
    full_range = picture.full_range
    if full_range is None or full_range.start != layout.root_body_start:
        raise _IncrementalFallbackError("sanity-failed: root full range start mismatch")
    if full_range.end < layout.footer_start or full_range.end > len(source_text):
        raise _IncrementalFallbackError("sanity-failed: root full range end is out of bounds")
    _check_span_bounds_and_columns(picture, 0, layout.file_end, document, label="picture")
    previous_end = layout.root_body_start
    for index, (section, scanned) in enumerate(zip(picture.sections, layout.sections, strict=True)):
        if section.kind != scanned.kind or section.definitions_kind != scanned.definitions_kind:
            raise _IncrementalFallbackError(f"sanity-failed: section {index} kind mismatch")
        span = section.span
        if span is None or span.start != scanned.start or span.end != scanned.end:
            raise _IncrementalFallbackError(f"sanity-failed: section {index} span mismatch")
        if span.start < previous_end or span.end > layout.footer_start:
            raise _IncrementalFallbackError(f"sanity-failed: section {index} out of order or bounds")
        previous_end = span.end
        _check_span_bounds_and_columns(section, scanned.start, scanned.end, document, label=f"section {index}")
        nodes = _section_top_level_nodes(section)
        if len(nodes) != len(scanned.declarations):
            raise _IncrementalFallbackError(f"sanity-failed: section {index} declaration count mismatch")
        for node, descriptor in zip(nodes, scanned.declarations, strict=True):
            problem = _declaration_problem(node, descriptor, document)
            if problem is not None:
                raise _IncrementalFallbackError(f"sanity-failed: {problem}")
            _check_span_bounds_and_columns(
                node,
                descriptor.start,
                descriptor.end,
                document,
                label=f"declaration {descriptor.name!r}",
            )
    too_deep = _first_too_deep(picture, MAX_SOURCE_DEPTH)
    if too_deep is not None:
        raise _IncrementalFallbackError("sanity-failed: depth limit exceeded")
    _validate_container_aggregates(picture)


def _check_span_bounds_and_columns(
    node: object,
    lower: int,
    upper: int,
    document: SourceDocument,
    *,
    label: str,
) -> None:
    def check(span: SourceSpan) -> SourceSpan:
        if span.start < lower or span.end > upper or span.end < span.start:
            raise _IncrementalFallbackError(f"sanity-failed: {label} span is out of bounds or order")
        if span.end > len(document.original_text):
            raise _IncrementalFallbackError(f"sanity-failed: {label} span exceeds source")
        line, column = document.line_col(span.start)
        if span.line != line or span.column != column:
            raise _IncrementalFallbackError(f"sanity-failed: {label} span line or column mismatch")
        return span

    map_ast_spans(node, check)


def _validate_new_state(
    state: FragmentCacheState,
    layout: ScannedLayout,
    declarations: Mapping[FragmentIdentity, DeclarationFragment],
    source_text: str,
) -> None:
    if len(state.sections) != len(layout.sections):
        raise _IncrementalFallbackError("sanity-failed: cache state section count mismatch")
    expected_identities: set[FragmentIdentity] = set()
    for section, scanned in zip(state.sections, layout.sections, strict=True):
        if section.kind != scanned.kind or section.definitions_kind != scanned.definitions_kind:
            raise _IncrementalFallbackError("sanity-failed: cache state section kind mismatch")
        local_length = scanned.end - scanned.start
        if section.span != SourceSpan(start=0, end=local_length, line=1, column=1):
            raise _IncrementalFallbackError("sanity-failed: cache state section span is not local")
        for descriptor in scanned.declarations:
            expected_identities.add(declaration_identity(descriptor))
    if set(declarations) != expected_identities:
        raise _IncrementalFallbackError("sanity-failed: cache state declaration map mismatch")
    for section in layout.sections:
        for descriptor in section.declarations:
            identity = declaration_identity(descriptor)
            node = declarations[identity]
            expected_type = _DECLARATION_TYPES.get(descriptor.kind)
            if expected_type is None or not isinstance(node, expected_type):
                raise _IncrementalFallbackError("sanity-failed: cached declaration node type mismatch")
            if identity[0] is not DeclarationKind.MODULE_INSTANCE:
                node_datecode = cast("DataType | ModuleTypeDef | SingleModule | FrameModule", node).datecode
                if node_datecode != descriptor.datecode:
                    raise _IncrementalFallbackError("sanity-failed: cached declaration datecode mismatch")
            span = _declaration_node_span(node)
            expected_span = SourceSpan(
                start=0,
                end=descriptor.end - descriptor.start,
                line=1,
                column=1,
            )
            if span != expected_span:
                raise _IncrementalFallbackError("sanity-failed: cached declaration span is not local")
            _check_span_bounds_and_columns(
                node,
                0,
                descriptor.end - descriptor.start,
                SourceDocument.identity(source_text[descriptor.start : descriptor.end]),
                label=f"cached declaration {descriptor.name!r}",
            )
    if list(state.root_shell.sections):
        raise _IncrementalFallbackError("sanity-failed: new root shell has sections")


def _validate_container_aggregates(picture: BasePicture) -> None:
    stack: list[BasePicture | SingleModule | FrameModule | ModuleTypeDef] = [picture]
    while stack:
        container = stack.pop()
        datatypes: list[DataType] = []
        moduletypes: list[ModuleTypeDef] = []
        moduleparameters: list[m.Variable] = []
        localvariables: list[m.Variable] = []
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = []
        moduledef: m.ModuleDef | None = None
        for section in container.sections:
            if section.kind == "definitions":
                for declaration in section.declarations:
                    if isinstance(declaration, DataType):
                        datatypes.append(declaration)
                    else:
                        moduletypes.append(declaration)
            elif section.kind == "moduleparameters":
                moduleparameters.extend(section.variables)
            elif section.kind == "localvariables":
                localvariables.extend(section.variables)
            elif section.kind == "submodules":
                submodules.extend(section.submodules)
                for submodule in section.submodules:
                    if isinstance(submodule, (SingleModule, FrameModule)):
                        stack.append(submodule)
            elif section.kind == "moduledef" and moduledef is None and section.moduledef is not None:
                moduledef = section.moduledef
        if isinstance(container, BasePicture):
            if list(container.datatype_defs) != datatypes:
                raise _IncrementalFallbackError("sanity-failed: datatype aggregate mismatch")
            if list(container.moduletype_defs) != moduletypes:
                raise _IncrementalFallbackError("sanity-failed: module type aggregate mismatch")
        if list(container.moduleparameters) != moduleparameters:
            raise _IncrementalFallbackError("sanity-failed: module parameter aggregate mismatch")
        if list(container.localvariables) != localvariables:
            raise _IncrementalFallbackError("sanity-failed: local variable aggregate mismatch")
        if list(container.submodules) != submodules:
            raise _IncrementalFallbackError("sanity-failed: submodule aggregate mismatch")
        if container.moduledef != moduledef:
            raise _IncrementalFallbackError("sanity-failed: module definition aggregate mismatch")
        has_modulecode = any(
            section.kind == "modulecode" and section.modulecode is not None for section in container.sections
        )
        if (container.modulecode is not None) != has_modulecode:
            raise _IncrementalFallbackError("sanity-failed: module code aggregate mismatch")
        for declaration in moduletypes:
            stack.append(declaration)


def _first_too_deep(root: object, limit: int) -> object | None:
    stack: list[tuple[object, int]] = [(root, 1)]
    seen: dict[int, int] = {}
    while stack:
        current, depth = stack.pop()
        if depth > limit:
            return current
        identity = id(current)
        if seen.get(identity, 0) >= depth:
            continue
        seen[identity] = depth
        children: list[object]
        if is_dataclass_instance(current):
            use_sections = has_module_sections(current)
            children = []
            for name, child in dataclass_field_items(current):
                if use_sections and name in MODULE_AGGREGATE_FIELDS:
                    continue
                if _needs_depth_check(child):
                    children.append(child)
        elif isinstance(current, Mapping):
            children = list(cast(Mapping[object, object], current).values())
        elif isinstance(current, (list, tuple, set, frozenset)):
            children = list(cast(Sequence[object], current))
        else:
            continue
        for child in reversed(children):
            if child is not None and not isinstance(child, _ATOMIC_TYPES):
                stack.append((child, depth + 1))
    return None


def _needs_depth_check(value: object) -> bool:
    return value is not None and not isinstance(value, _ATOMIC_TYPES) and not is_immutable_leaf(value)
