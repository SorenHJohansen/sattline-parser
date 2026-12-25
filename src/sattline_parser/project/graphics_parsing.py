"""Graphics companion parsing and companion-path resolution.

A companion file (``.g`` / ``.y``) is scanned for binding lines and parsed
sequentially with :class:`GraphicsCursor` for named records. Records consume
the cursor in file order; a malformed record stops record positioning and
structural problems surface as ``GraphicsMessage`` values, never exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sattline_parser.models.ast_model import (
    GraphicsBinding,
    GraphicsPayloadPositionMap,
    ScalarDatatype,
    SourceSpan,
    build_graphics_payload_position_map,
)

from ._lines import split_lines_keepends, strip_line_ending
from .formats import (
    ALL_GRAPHICS_EXTENSIONS,
    CompanionIndex,
    CompanionReadError,
    companion_extensions_for_code,
    decode_companion_bytes,
    find_companion_beside,
    read_bounded_companion_file,
)
from .graphics_bindings import (
    _coerce_graphics_literal,
    datatype_name,
    effective_native_text,
    encode_payload_bytes,
    parse_graphics_bindings_text,
    parse_graphics_expression_payload,
    parse_graphics_literal_payload,
)
from .graphics_cursor import (
    MAX_GRAPHICS_NUMBER_TOKEN_LENGTH,
    CursorMark,
    GraphicsCursor,
    GraphicsCursorError,
    GraphicsParseMode,
)
from .graphics_paths import (
    GraphicsModuleDependency,
    GraphicsModulePathError,
    parse_graphics_module_path,
)
from .identity import resolved_is_within
from .models import (
    GRAPHICS_SELECTOR_EDITOR_LIMIT,
    GraphicsAlarmListRecord,
    GraphicsBar,
    GraphicsBarGraphRecord,
    GraphicsBarSubrecord,
    GraphicsCompositeRecord,
    GraphicsFieldBinding,
    GraphicsHeader,
    GraphicsHistoryCurve,
    GraphicsHistoryGraphRecord,
    GraphicsMessage,
    GraphicsModel,
    GraphicsPathRow,
    GraphicsPictureDisplayRecord,
    GraphicsPictureEntry,
    GraphicsPictureTable,
    GraphicsPictureTarget,
    GraphicsRawLine,
    GraphicsRawRecord,
    GraphicsSelectorDuplicate,
    GraphicsSelectorEntry,
    GraphicsStringSelectorRecord,
    LoadMode,
)
from .source_proof import SourceSnapshot

_RECORD_FAMILY_CODE = "5"
_PICTURE_DISPLAY_SUBTYPE = "2"
_RECORD_TERMINATOR = "0"
_COMPOSITE_RECORD_FAMILIES = frozenset({"1", "2", "4", "5"})
_KEEP_SHAPE_VALUES = frozenset({"t", "f"})
_BINDING_KINDS = frozenset({"none", "var", "lit", "expr"})
_HISTORY_GROUP_SIZES: dict[int, int] = {1: 5, 2: 6, 3: 13, 4: 2, 5: 1, 6: 1, 7: 2}
_PICTURE_IMAGE_EXTENSIONS = frozenset({".emf", ".wmf"})

#: A graphics companion is a small serialized blob, not a data store. A larger
#: file is refused before it is read, so a pathological companion cannot become
#: a memory vector.
MAX_GRAPHICS_COMPANION_BYTES = 4 << 20


class GraphicsParseError(ValueError):
    """A graphics companion file cannot be read as a companion.

    Content problems inside a readable companion stay ``GraphicsMessage``
    values. This error is for a file-level refusal, such as one larger than
    :data:`MAX_GRAPHICS_COMPANION_BYTES`, which the loader reports as a load
    failure rather than a partially scanned model.
    """


class _RecordPositionError(ValueError):
    """Internal record-positioning failure with a source position."""

    def __init__(self, message: str, *, line: int, column: int) -> None:
        self.message = message
        self.line = line
        self.column = column
        super().__init__(message)


def resolve_graphics_companion_path(
    code_path: Path | str,
    *,
    mode: LoadMode,
    index: CompanionIndex | None = None,
) -> Path | None:
    """Resolve the graphics companion file for ``code_path``.

    The companion always sits in the same directory as the code file (a
    ``with_suffix`` substitution, never a root-ordered lookup). ``.x`` code
    resolves only to ``.y`` and ``.s`` code only to ``.g``; a ``.g`` / ``.y``
    input resolves to itself. The stem is compared with the language name table,
    so a companion copied from a case-insensitive filesystem still pairs while
    ``Straße`` never pairs with ``STRASSE``. *index* is the per-load directory
    index that keeps companion resolution to one scan per directory.
    """
    body_path = Path(code_path)
    if body_path.suffix.lower() in ALL_GRAPHICS_EXTENSIONS:
        return body_path
    return find_companion_beside(body_path, companion_extensions_for_code(body_path.suffix, mode), index=index)


def _raw_line(line: int, offset: int, text: str, column: int = 1) -> GraphicsRawLine:
    return GraphicsRawLine(line=line, column=column, offset=offset, text=text)


def _raw_lines_between(
    text: str,
    *,
    start_offset: int,
    end_offset: int,
    start_line: int,
) -> tuple[GraphicsRawLine, ...]:
    result: list[GraphicsRawLine] = []
    offset = start_offset
    line_number = start_line
    for raw in split_lines_keepends(text[start_offset:end_offset]):
        content = strip_line_ending(raw)
        result.append(_raw_line(line_number, offset, content))
        offset += len(raw)
        line_number += 1
    return tuple(result)


def _failure(message: str, cursor: GraphicsCursor) -> _RecordPositionError:
    return _RecordPositionError(message, line=cursor.line, column=cursor.column)


def _read_raw_line(cursor: GraphicsCursor, *, context: str) -> tuple[GraphicsRawLine, str]:
    line_number = cursor.line
    offset = cursor.offset
    if cursor.peek_line() is None:
        raise _RecordPositionError(f"{context}: unexpected end of graphics companion", line=line_number, column=1)
    text = cursor.read_line()
    return _raw_line(line_number, offset, text), text


def _binding_kind(written_kind: str, folded: str, cursor: GraphicsCursor) -> Literal["none", "var", "lit", "expr"]:
    if folded == "none":
        return "none"
    if folded == "var":
        return "var"
    if folded == "lit":
        return "lit"
    if folded == "expr":
        return "expr"
    raise _failure(f"unknown binding kind {written_kind!r}", cursor)


@dataclass(slots=True)
class _BindingCollector:
    """Collect authoritative bindings and expression messages as the cursor reads."""

    bindings: list[GraphicsBinding]
    messages: list[GraphicsMessage]

    def add(self, field: GraphicsFieldBinding) -> None:
        binding = _graphics_binding_from_field(field)
        if binding is not None:
            self.bindings.append(binding)


def _graphics_binding_from_field(field: GraphicsFieldBinding) -> GraphicsBinding | None:
    """Project one cursor-read field binding onto the public binding model.

    ``None`` bindings and empty payloads are wire fields, not discovered
    binding values; keep them out of ``GraphicsModel.bindings`` just as the
    standalone scanner did. The payload span, for both top-level and record
    bindings, points at the payload rather than the whole wire binding.
    """
    if field.kind == "none":
        return None
    normalized = field.normalized_payload
    display_payload = (normalized if normalized is not None else (field.payload or "")).rstrip()
    if not display_payload:
        return None
    span = field.position_map.span(0, len(display_payload)) if field.position_map is not None else field.span
    if field.kind == "var":
        value: object = {"var_name": display_payload, "span": span}
        parsed_value: object = value
    else:
        value = field.parsed_value
        parsed_value = field.parsed_value
    return GraphicsBinding(
        kind=field.kind,
        raw_text=display_payload,
        value=value,
        span=span,
        stored_value=field.stored_value,
        declared_length=field.declared_length,
        separator=field.separator,
        payload=field.payload,
        payload_bytes=field.payload_bytes,
        effective_text=field.effective_text,
        expected_datatype=field.expected_datatype,
        parsed_value=parsed_value,
        conversion=field.conversion,
        normalized_payload=field.normalized_payload,
        position_map=field.position_map,
    )


def _parse_binding_value(
    *,
    kind: Literal["none", "var", "lit", "expr"],
    display_payload: str,
    expected_datatype: ScalarDatatype | str | None,
    payload_mark: CursorMark,
    position_map: GraphicsPayloadPositionMap,
    collector: _BindingCollector | None,
) -> tuple[object | None, str]:
    if kind == "lit":
        if expected_datatype is None:
            return _coerce_graphics_literal(display_payload), "inferred"
        return parse_graphics_literal_payload(display_payload, expected_datatype)
    if kind == "var":
        return None, "target"
    expression = parse_graphics_expression_payload(
        display_payload,
        line=payload_mark.line,
        column=payload_mark.column,
        start=payload_mark.offset,
        position_map=position_map,
    )
    if collector is not None:
        collector.messages.extend(expression.messages)
    return expression.value, expression.conversion


def _read_binding(
    cursor: GraphicsCursor,
    *,
    expected_datatype: ScalarDatatype | str | None = None,
    collector: _BindingCollector | None = None,
) -> GraphicsFieldBinding:
    start = cursor.mark()
    written_kind = cursor.read_word()
    kind = _binding_kind(written_kind, written_kind.casefold(), cursor)
    stored_value = cursor.read_word()
    declared_length: int | None = None
    separator: str | None = None
    payload: str | None = None
    payload_bytes: bytes | None = None
    effective_text: str | None = None
    normalized_payload: str | None = None
    position_map: GraphicsPayloadPositionMap | None = None
    parsed_value: object | None = None
    conversion = "none"
    if kind != "none":
        declared_length = cursor.read_int()
        if declared_length < 0:
            raise _failure(f"invalid binding payload length {declared_length}", cursor)
        separator_start = cursor.offset
        if cursor.skip_spaces() == 0:
            raise _failure("binding payload length is missing a separator", cursor)
        separator = cursor.text[separator_start : cursor.offset]
        payload_mark = cursor.mark()
        try:
            payload = cursor.read_payload(declared_length)
        except GraphicsCursorError as exc:
            raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc
        payload_bytes = encode_payload_bytes(payload)
        effective_text = effective_native_text(payload)
        position_map = build_graphics_payload_position_map(
            payload,
            line=payload_mark.line,
            column=payload_mark.column,
            offset=payload_mark.offset,
        )
        normalized_payload = position_map.normalized_text
        parsed_value, conversion = _parse_binding_value(
            kind=kind,
            display_payload=normalized_payload.rstrip(),
            expected_datatype=expected_datatype,
            payload_mark=payload_mark,
            position_map=position_map,
            collector=collector,
        )
    end = cursor.mark()
    raw_text = cursor.text[start.offset : end.offset]
    binding = GraphicsFieldBinding(
        kind=kind,
        written_kind=written_kind,
        stored_value=stored_value,
        declared_length=declared_length,
        payload=payload,
        raw_text=raw_text,
        line=start.line,
        column=start.column,
        span=cursor.span_from(start, end),
        separator=separator,
        payload_bytes=payload_bytes,
        effective_text=effective_text,
        expected_datatype=datatype_name(expected_datatype),
        parsed_value=parsed_value,
        conversion=conversion,
        normalized_payload=normalized_payload,
        position_map=position_map,
    )
    if collector is not None:
        collector.add(binding)
    return binding


def _consume_line(cursor: GraphicsCursor) -> None:
    try:
        cursor.consume_line_end()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc


def _read_int_on_line(cursor: GraphicsCursor) -> int:
    try:
        value = cursor.read_int()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc
    _consume_line(cursor)
    return value


def _read_enable_and_xy(
    cursor: GraphicsCursor,
    *,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsFieldBinding, float, float]:
    enable = _read_binding(cursor, expected_datatype=ScalarDatatype.BOOLEAN, collector=collector)
    try:
        x = cursor.read_real()
        y = cursor.read_real()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc
    _consume_line(cursor)
    return enable, x, y


def _read_wh(cursor: GraphicsCursor, *, allow_trailing: bool = False) -> tuple[float, float, str]:
    try:
        width = cursor.read_real()
        height = cursor.read_real()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc
    rest = cursor.read_rest_of_line().strip()
    _consume_line(cursor)
    if rest and not allow_trailing:
        raise _failure("unexpected text after coordinates", cursor)
    return width, height, rest


def _parse_header_line(raw_text: str, *, line: int, column: int) -> GraphicsHeader:
    inner = raw_text.strip().strip('"').strip()
    project = inner.casefold()
    syntax_version: str | None = None
    timestamp: str | None = None
    marker = "syntax version"
    position = project.find(marker)
    if position >= 0:
        tail = inner[position + len(marker) :].strip()
        version_part, _, rest = tail.partition(",")
        version = version_part.strip()
        syntax_version = version or None
        date_position = rest.casefold().find("date:")
        if date_position >= 0:
            date_text = rest[date_position + len("date:") :].strip()
            timestamp = date_text.split(None, 1)[0] if date_text else None
    return GraphicsHeader(
        raw_text=raw_text,
        syntax_version=syntax_version,
        timestamp=timestamp,
        line=line,
        column=column,
    )


def _read_int_token(cursor: GraphicsCursor) -> int:
    try:
        return cursor.read_int()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc


def _read_real_token(cursor: GraphicsCursor) -> float:
    try:
        return cursor.read_real()
    except GraphicsCursorError as exc:
        raise _RecordPositionError(exc.message, line=exc.line, column=exc.column) from exc


def _peek_word(cursor: GraphicsCursor) -> str | None:
    rest_position = cursor.column - 1
    line = cursor.peek_line()
    if line is None:
        return None
    rest = line[rest_position:].lstrip(" \t")
    if not rest:
        return None
    return rest.split(None, 1)[0]


def _unterminated(start_line: int) -> _RecordPositionError:
    return _RecordPositionError(
        "Unterminated graphics record; expected trailing '0' line",
        line=start_line,
        column=1,
    )


def _read_curve_bindings_line(
    cursor: GraphicsCursor,
    raw_lines: list[GraphicsRawLine],
    *,
    missing_message: str,
    leading_int: bool,
    collector: _BindingCollector | None = None,
) -> list[GraphicsFieldBinding]:
    line_no = cursor.line
    line_offset = cursor.offset
    line_text = cursor.peek_line()
    if line_text is None or line_text.strip() == _RECORD_TERMINATOR:
        raise _failure(missing_message, cursor)
    raw_lines.append(_raw_line(line_no, line_offset, line_text))
    if leading_int:
        _read_int_token(cursor)
    bindings: list[GraphicsFieldBinding] = []
    while True:
        word = _peek_word(cursor)
        if word is None or word.casefold() not in _BINDING_KINDS:
            break
        bindings.append(_read_binding(cursor, collector=collector))
    cursor.read_rest_of_line()
    _consume_line(cursor)
    return bindings


def _is_history_group_size(token: str) -> bool:
    if not token.isdigit() or len(token) > MAX_GRAPHICS_NUMBER_TOKEN_LENGTH:
        return False
    try:
        return int(token) in _HISTORY_GROUP_SIZES
    except (ValueError, OverflowError):
        return False


def _parse_history_curve(
    cursor: GraphicsCursor,
    *,
    start_line: int,
    collector: _BindingCollector | None = None,
) -> GraphicsHistoryCurve:
    raw_lines: list[GraphicsRawLine] = []
    line_text = cursor.peek_line()
    if line_text is None:
        raise _failure("unexpected end of HistoryGraph curve", cursor)
    raw_lines.append(_raw_line(start_line, cursor.line_offset, line_text))
    ordinal = _read_int_token(cursor)
    variable = _read_binding(cursor, collector=collector)
    cursor.read_rest_of_line()
    _consume_line(cursor)
    colour_bindings = _read_curve_bindings_line(
        cursor,
        raw_lines,
        missing_message="HistoryGraph curve is missing its colour bindings",
        leading_int=True,
        collector=collector,
    )
    journal_bindings = _read_curve_bindings_line(
        cursor,
        raw_lines,
        missing_message="HistoryGraph curve is missing journal bindings",
        leading_int=False,
        collector=collector,
    )
    if len(journal_bindings) < 3:
        raise _failure("HistoryGraph curve has an incomplete journal binding group", cursor)
    line3_no = cursor.line
    line3_offset = cursor.offset
    line3_text = cursor.peek_line()
    if line3_text is None or line3_text.strip() == _RECORD_TERMINATOR:
        raise _failure("HistoryGraph curve is missing its journal tag", cursor)
    raw_lines.append(_raw_line(line3_no, line3_offset, line3_text))
    journal_tag = _read_binding(cursor, collector=collector)
    cursor.read_rest_of_line()
    _consume_line(cursor)
    while True:
        next_text = cursor.peek_line()
        if next_text is None:
            raise _unterminated(start_line)
        stripped = next_text.strip()
        if stripped == _RECORD_TERMINATOR:
            break
        first_word = stripped.split(None, 1)[0] if stripped else ""
        if _is_history_group_size(first_word):
            break
        raw_line, _text = _read_raw_line(cursor, context="HistoryGraph curve")
        raw_lines.append(raw_line)
    return GraphicsHistoryCurve(
        start_line=start_line,
        end_line=cursor.line - 1,
        ordinal=ordinal,
        variable=variable,
        journal_node=journal_bindings[2],
        journal_name=journal_bindings[0],
        journal_tag=journal_tag,
        colour_bindings=tuple(colour_bindings),
        raw_lines=tuple(raw_lines),
    )


def _parse_history_graph(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    start_offset: int,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsHistoryGraphRecord, int]:
    enable, x, y = _read_enable_and_xy(cursor, collector=collector)
    width, height, _rest = _read_wh(cursor)
    header_line, _header_text = _read_raw_line(cursor, context="HistoryGraph header")
    curves: list[GraphicsHistoryCurve] = []
    raw_subrecords: list[GraphicsRawRecord] = []
    while True:
        line_text = cursor.peek_line()
        if line_text is None:
            raise _RecordPositionError(
                "Unterminated graphics record; expected trailing '0' line",
                line=start_line,
                column=1,
            )
        if line_text.strip() == _RECORD_TERMINATOR:
            end_line = cursor.line
            cursor.read_line()
            break
        group_line = cursor.line
        group_offset = cursor.offset
        subtype = _read_int_token(cursor)
        if subtype not in _HISTORY_GROUP_SIZES:
            raise _failure(f"unknown HistoryGraph subrecord subtype {subtype}", cursor)
        if subtype == 3:
            curves.append(_parse_history_curve(cursor, start_line=group_line, collector=collector))
            continue
        size = _HISTORY_GROUP_SIZES[subtype]
        raw_lines: list[GraphicsRawLine] = []
        current_text = cursor.peek_line() or ""
        raw_lines.append(_raw_line(group_line, group_offset, current_text))
        cursor.read_rest_of_line()
        _consume_line(cursor)
        for _ in range(size - 1):
            raw_line, text = _read_raw_line(cursor, context="HistoryGraph subrecord")
            if text.strip() == _RECORD_TERMINATOR:
                raise _failure("HistoryGraph subrecord is truncated before its boundary", cursor)
            raw_lines.append(raw_line)
        raw_subrecords.append(
            GraphicsRawRecord(
                record_index=None,
                family_code=str(subtype),
                start_line=group_line,
                end_line=group_line + size - 1,
                raw_lines=tuple(raw_lines),
            )
        )
    record = GraphicsHistoryGraphRecord(
        record_index=record_index,
        start_line=start_line,
        end_line=end_line,
        enable=enable,
        x=x,
        y=y,
        width=width,
        height=height,
        graph_header=header_line,
        curves=tuple(curves),
        raw_subrecords=tuple(raw_subrecords),
    )
    del start_offset
    return record, end_line


def _read_bar_header(cursor: GraphicsCursor, *, start_line: int) -> tuple[list[GraphicsRawLine], int | None]:
    header_lines: list[GraphicsRawLine] = []
    while True:
        line_text = cursor.peek_line()
        if line_text is None:
            raise _unterminated(start_line)
        stripped = line_text.strip()
        if stripped == _RECORD_TERMINATOR:
            end_line = cursor.line
            cursor.read_line()
            return header_lines, end_line
        first_word = stripped.split(None, 1)[0] if stripped else ""
        if first_word in {"3", "4"}:
            return header_lines, None
        header_line, _text = _read_raw_line(cursor, context="BarGraph header")
        header_lines.append(header_line)


def _read_bar_subrecords(
    cursor: GraphicsCursor, *, start_line: int
) -> tuple[list[tuple[int, int, int, tuple[GraphicsRawLine, ...]]], int]:
    descriptors: list[tuple[int, int, int, tuple[GraphicsRawLine, ...]]] = []
    while True:
        line_text = cursor.peek_line()
        if line_text is None:
            raise _unterminated(start_line)
        if line_text.strip() == _RECORD_TERMINATOR:
            end_line = cursor.line
            cursor.read_line()
            return descriptors, end_line
        sub_start = cursor.line
        sub_offset = cursor.offset
        subtype = _read_int_token(cursor)
        if subtype not in {3, 4}:
            raise _failure(f"unknown BarGraph subrecord subtype {subtype}", cursor)
        raw_lines = [_raw_line(sub_start, sub_offset, line_text)]
        cursor.read_rest_of_line()
        _consume_line(cursor)
        next_line = cursor.peek_line()
        if next_line is not None:
            next_first = next_line.strip().split(None, 1)[0] if next_line.strip() else ""
            if next_first == "1":
                raw_line, _text = _read_raw_line(cursor, context="BarGraph subrecord")
                raw_lines.append(raw_line)
        descriptors.append((subtype, sub_start, cursor.line - 1, tuple(raw_lines)))


def _assemble_bar_graph(
    descriptors: list[tuple[int, int, int, tuple[GraphicsRawLine, ...]]],
    messages: list[GraphicsMessage],
) -> tuple[tuple[GraphicsBarSubrecord, ...], tuple[GraphicsBar, ...]]:
    built: list[GraphicsBarSubrecord] = []
    bars: list[GraphicsBar] = []
    current_bar: int | None = None
    for subtype, sub_start, sub_end, raw_lines in descriptors:
        belongs = current_bar if subtype == 4 else None
        if subtype == 4 and belongs is None:
            messages.append(
                GraphicsMessage(
                    severity="error",
                    message="BarGraph subtype 4 limit has no preceding subtype 3 bar",
                    line=sub_start,
                    column=1,
                )
            )
        subrecord = GraphicsBarSubrecord(
            subtype=subtype,
            start_line=sub_start,
            end_line=sub_end,
            raw_lines=raw_lines,
            belongs_to_bar=belongs,
        )
        built.append(subrecord)
        if subtype == 3:
            current_bar = len(bars)
            bars.append(GraphicsBar(bar=subrecord, limits=()))
        elif belongs is not None:
            bar = bars[belongs]
            bars[belongs] = GraphicsBar(bar=bar.bar, limits=(*bar.limits, subrecord))
    return tuple(built), tuple(bars)


def _parse_bar_graph(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    messages: list[GraphicsMessage],
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsBarGraphRecord, int]:
    enable, x, y = _read_enable_and_xy(cursor, collector=collector)
    width, height, _rest = _read_wh(cursor, allow_trailing=True)
    header_lines, header_end_line = _read_bar_header(cursor, start_line=start_line)
    if header_end_line is not None:
        end_line = header_end_line
        descriptors: list[tuple[int, int, int, tuple[GraphicsRawLine, ...]]] = []
    else:
        descriptors, end_line = _read_bar_subrecords(cursor, start_line=start_line)
    subrecords, bars = _assemble_bar_graph(descriptors, messages)
    record = GraphicsBarGraphRecord(
        record_index=record_index,
        start_line=start_line,
        end_line=end_line,
        enable=enable,
        x=x,
        y=y,
        width=width,
        height=height,
        header_lines=tuple(header_lines),
        subrecords=subrecords,
        bars=bars,
        orphan_subrecords=tuple(
            subrecord for subrecord in subrecords if subrecord.subtype == 4 and subrecord.belongs_to_bar is None
        ),
    )
    return record, end_line


def _parse_alarm_list(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
) -> tuple[GraphicsAlarmListRecord, int]:
    x = _read_real_token(cursor)
    y = _read_real_token(cursor)
    width = _read_real_token(cursor)
    height = _read_real_token(cursor)
    _consume_line(cursor)
    attributes = (_read_int_token(cursor), _read_int_token(cursor), _read_int_token(cursor))
    name = cursor.read_rest_of_line().strip()
    _consume_line(cursor)
    line_text = cursor.peek_line()
    if line_text is None:
        raise _RecordPositionError(
            "Unterminated graphics record; expected trailing '0' line",
            line=start_line,
            column=1,
        )
    if line_text.strip() != _RECORD_TERMINATOR:
        raise _failure("AlarmList record is missing its end marker", cursor)
    end_line = cursor.line
    cursor.read_line()
    return (
        GraphicsAlarmListRecord(
            record_index=record_index,
            start_line=start_line,
            end_line=end_line,
            x=x,
            y=y,
            width=width,
            height=height,
            graphical_attributes=attributes,
            alarm_list_name=name,
        ),
        end_line,
    )


def _selector_alignment(stored: int) -> Literal["left", "centre", "right"]:
    if stored == 1:
        return "left"
    if stored == 2:
        return "centre"
    if stored == 3:
        return "right"
    return "centre"


def _parse_string_selector(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    start_offset: int,
    enable: GraphicsFieldBinding,
    x: float,
    y: float,
    width: float,
    height: float,
    frame_colour: int,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsStringSelectorRecord, int]:
    label = cursor.read_line()
    default = cursor.read_line()
    label_aux = _read_int_on_line(cursor)
    alignment_stored = _read_int_on_line(cursor)
    integer_selector = _read_binding(cursor, expected_datatype=ScalarDatatype.INTEGER, collector=collector)
    _consume_line(cursor)
    display_colour_binding = _read_binding(cursor, expected_datatype=ScalarDatatype.INTEGER, collector=collector)
    _consume_line(cursor)
    count = _read_int_on_line(cursor)
    if count < 0:
        raise _RecordPositionError("StringSelector declared count is negative", line=cursor.line, column=1)
    entries: list[GraphicsSelectorEntry] = []
    for _ in range(count):
        if cursor.peek_line() is None:
            raise _RecordPositionError(
                "Unterminated graphics record; expected trailing '0' line",
                line=start_line,
                column=1,
            )
        index_line = cursor.line
        index = _read_int_on_line(cursor)
        if cursor.peek_line() is None:
            raise _RecordPositionError(
                "Unterminated graphics record; expected trailing '0' line",
                line=start_line,
                column=1,
            )
        value_line = cursor.line
        value = cursor.read_line()
        entries.append(GraphicsSelectorEntry(index=index, value=value, line=index_line, value_line=value_line))
    line_text = cursor.peek_line()
    if line_text is None:
        raise _RecordPositionError(
            "Unterminated graphics record; expected trailing '0' line",
            line=start_line,
            column=1,
        )
    if line_text.strip() != _RECORD_TERMINATOR:
        raise _failure("StringSelector declared count does not match the record boundary", cursor)
    end_line = cursor.line
    cursor.read_line()
    positions: dict[int, list[int]] = {}
    for position, entry in enumerate(entries):
        positions.setdefault(entry.index, []).append(position)
    duplicates = tuple(
        GraphicsSelectorDuplicate(index=index, positions=tuple(positions_list))
        for index, positions_list in positions.items()
        if len(positions_list) > 1
    )
    record = GraphicsStringSelectorRecord(
        record_index=record_index,
        start_line=start_line,
        end_line=end_line,
        enable=enable,
        x=x,
        y=y,
        width=width,
        height=height,
        frame_colour=frame_colour,
        label=label,
        default=default,
        label_aux=label_aux,
        alignment=_selector_alignment(alignment_stored),
        alignment_stored=alignment_stored,
        integer_selector=integer_selector,
        display_colour_binding=display_colour_binding,
        entries=tuple(entries),
        duplicates=duplicates,
        raw_lines=_raw_lines_between(
            cursor.text,
            start_offset=start_offset,
            end_offset=cursor.offset,
            start_line=start_line,
        ),
    )
    return record, end_line


def _parse_bool_text(text: str) -> bool | None:
    lowered = text.strip().casefold()
    if lowered in {"true", "t"}:
        return True
    if lowered in {"false", "f"}:
        return False
    return None


def _binding_bool(binding: GraphicsFieldBinding, cursor: GraphicsCursor) -> bool:
    if isinstance(binding.parsed_value, bool):
        return binding.parsed_value
    candidates: list[str] = []
    if binding.kind == "lit" and binding.payload:
        candidates.append(binding.payload)
    candidates.append(binding.stored_value)
    if binding.payload:
        candidates.append(binding.payload)
    for candidate in candidates:
        value = _parse_bool_text(candidate)
        if value is not None:
            return value
    raise _failure(f"expected a boolean binding at line {binding.line}", cursor)


def _picture_literal_target(flag: int, raw_text: str) -> GraphicsPictureTarget:
    text = raw_text.strip()
    if not text:
        return GraphicsPictureTarget(
            representation="literal",
            representation_flag=flag,
            raw_text="",
            kind="empty",
        )
    lowered = text.casefold()
    normalized = text.replace("\\", "/")
    last_segment = normalized.rsplit("/", 1)[-1]
    extension: str | None = None
    if "." in last_segment and not last_segment.endswith("."):
        extension = "." + last_segment.rsplit(".", 1)[1].casefold()
    has_navigation = any(character in text for character in "+*")
    qualified = ":" in text and not lowered.startswith("scr:")
    looks_like_path = (
        lowered.endswith(tuple(_PICTURE_IMAGE_EXTENSIONS))
        or lowered.startswith("scr:")
        or "/" in text
        or "\\" in text
        or (extension is not None and not qualified and not has_navigation and 2 <= len(extension) <= 6)
    )
    if looks_like_path:
        supported = lowered.endswith(tuple(_PICTURE_IMAGE_EXTENSIONS))
        return GraphicsPictureTarget(
            representation="literal",
            representation_flag=flag,
            raw_text=text,
            kind="path",
            extension=extension,
            supported_image=supported,
        )
    navigation = None
    dependency = None
    qualified = False
    qualifier: str | None = None
    try:
        navigation = parse_graphics_module_path(text)
    except GraphicsModulePathError:
        if ":" in text:
            qualified = True
            qualifier = text.partition(":")[0] or None
    else:
        qualified = navigation.has_qualifier
        qualifier = navigation.qualifier
        dependency = GraphicsModuleDependency(path=navigation)
    return GraphicsPictureTarget(
        representation="literal",
        representation_flag=flag,
        raw_text=text,
        kind="module_reference",
        qualified=qualified,
        qualifier=qualifier,
        extension=extension,
        navigation=navigation,
        module_dependency=dependency,
    )


def _read_picture_entry(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsPictureEntry, GraphicsPathRow]:
    if cursor.peek_line() is None:
        raise _unterminated(start_line)
    entry_line_no = cursor.line
    entry_line_text = cursor.peek_line() or ""
    entry_line_offset = cursor.line_offset
    index = _read_int_token(cursor)
    flag = _read_int_token(cursor)
    if flag != 0:
        binding_start = cursor.mark()
        binding = _read_binding(cursor, expected_datatype=ScalarDatatype.STRING, collector=collector)
        _consume_line(cursor)
        target = GraphicsPictureTarget(
            representation="bound",
            representation_flag=flag,
            raw_text=binding.target if binding.target is not None else binding.raw_text,
            kind="string_binding",
            binding=binding,
        )
        payload_text = target.raw_text
        position_map = binding.position_map
        if position_map is not None:
            row_span = position_map.span(0, len(payload_text))
        else:
            payload_column = entry_line_text.find(payload_text, max(0, binding_start.column - 1)) + 1
            payload_offset = binding.span.end - len(payload_text)
            row_span = SourceSpan(
                start=payload_offset,
                end=payload_offset + len(payload_text),
                line=entry_line_no,
                column=payload_column,
            )
    else:
        rest_start = cursor.column - 1
        raw_target = cursor.read_rest_of_line().strip()
        _consume_line(cursor)
        target = _picture_literal_target(flag, raw_target)
        payload_text = target.raw_text
        found = entry_line_text.find(payload_text, rest_start) if payload_text else -1
        payload_column = found + 1 if found >= 0 else rest_start + 1
        payload_offset = entry_line_offset + (found if found >= 0 else rest_start)
        row_span = SourceSpan(
            start=payload_offset,
            end=payload_offset + len(payload_text),
            line=entry_line_no,
            column=payload_column,
        )
    entry = GraphicsPictureEntry(index=index, target=target, line=entry_line_no)
    binding = target.binding
    if binding is not None and binding.kind == "var":
        row_kind: Literal["variable", "variable_invalid", "literal"] = (
            "variable_invalid" if binding.stored_value.casefold() == "invalid" else "variable"
        )
    else:
        row_kind = "literal"
    row = GraphicsPathRow(
        record_index=record_index,
        index_token=str(index),
        index_value=index,
        kind=row_kind,
        raw_text=payload_text,
        span=row_span,
    )
    return entry, row


def _read_picture_entries(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    count: int,
    start_line: int,
    collector: _BindingCollector | None = None,
) -> tuple[list[GraphicsPictureEntry], list[GraphicsPathRow], list[int]]:
    entries: list[GraphicsPictureEntry] = []
    path_rows: list[GraphicsPathRow] = []
    path_row_lines: list[int] = []
    for _ in range(count):
        entry, row = _read_picture_entry(
            cursor,
            record_index=record_index,
            start_line=start_line,
            collector=collector,
        )
        entries.append(entry)
        path_rows.append(row)
        path_row_lines.append(entry.line)
    return entries, path_rows, path_row_lines


def _read_picture_otherwise(
    cursor: GraphicsCursor,
    *,
    start_line: int,
    collector: _BindingCollector | None = None,
) -> GraphicsPictureTarget:
    if cursor.peek_line() is None:
        raise _unterminated(start_line)
    flag = _read_int_token(cursor)
    if flag != 0:
        binding = _read_binding(cursor, expected_datatype=ScalarDatatype.STRING, collector=collector)
        _consume_line(cursor)
        return GraphicsPictureTarget(
            representation="bound",
            representation_flag=flag,
            raw_text=binding.target if binding.target is not None else binding.raw_text,
            kind="string_binding",
            binding=binding,
        )
    raw_target = cursor.read_rest_of_line().strip()
    _consume_line(cursor)
    return _picture_literal_target(flag, raw_target)


def _read_picture_keep_shape(cursor: GraphicsCursor, *, start_line: int) -> tuple[bool | None, bool, int]:
    if cursor.peek_line() is None:
        raise _unterminated(start_line)
    keep_text = cursor.peek_line() or ""
    keep_line_no = cursor.line
    keep_shape: bool | None = None
    keep_shape_present = False
    if keep_text.strip().casefold() in _KEEP_SHAPE_VALUES:
        keep_shape_present = True
        keep_shape = keep_text.strip().casefold() == "t"
        cursor.read_line()
        if cursor.peek_line() is None:
            raise _unterminated(start_line)
        if (cursor.peek_line() or "").strip() != _RECORD_TERMINATOR:
            raise _unterminated(start_line)
    elif keep_text.strip() != _RECORD_TERMINATOR:
        raise _RecordPositionError(
            "PictureDisplay record is missing the trailing KeepPictureShape flag",
            line=keep_line_no,
            column=1,
        )
    end_line = cursor.line
    cursor.read_line()
    return keep_shape, keep_shape_present, end_line


def _parse_picture_display(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    start_offset: int,
    enable: GraphicsFieldBinding,
    x: float,
    y: float,
    width: float,
    height: float,
    frame_colour: int,
    syntax_version: str | None,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsPictureDisplayRecord, int]:
    integer_index_binding = _read_binding(cursor, expected_datatype=ScalarDatatype.INTEGER, collector=collector)
    display_colour_binding = _read_binding(cursor, expected_datatype=ScalarDatatype.INTEGER, collector=collector)
    count = _read_int_token(cursor)
    _consume_line(cursor)
    if count < 0:
        raise _RecordPositionError("PictureDisplay declared picture count is negative", line=cursor.line, column=1)
    entries, path_rows, path_row_lines = _read_picture_entries(
        cursor,
        record_index=record_index,
        count=count,
        start_line=start_line,
        collector=collector,
    )
    default_picture = _read_picture_otherwise(cursor, start_line=start_line, collector=collector)
    if cursor.peek_line() is None:
        raise _unterminated(start_line)
    zoom_binding = _read_binding(cursor, expected_datatype=ScalarDatatype.BOOLEAN, collector=collector)
    _consume_line(cursor)
    zoom_in = _binding_bool(zoom_binding, cursor)
    keep_shape, keep_shape_present, end_line = _read_picture_keep_shape(cursor, start_line=start_line)
    record = GraphicsPictureDisplayRecord(
        record_index=record_index,
        start_line=start_line,
        end_line=end_line,
        path_rows=tuple(path_rows),
        path_row_lines=tuple(path_row_lines),
        enable=enable,
        x=x,
        y=y,
        width=width,
        height=height,
        frame_colour=frame_colour,
        integer_index_binding=integer_index_binding,
        display_colour_binding=display_colour_binding,
        picture_table=GraphicsPictureTable(entries=tuple(entries), default_picture=default_picture),
        otherwise_path=default_picture.raw_text,
        zoom_in=zoom_in,
        zoom_binding=zoom_binding,
        keep_shape=keep_shape,
        keep_shape_present=keep_shape_present,
        syntax_version=syntax_version,
        raw_lines=_raw_lines_between(
            cursor.text,
            start_offset=start_offset,
            end_offset=cursor.offset,
            start_line=start_line,
        ),
    )
    return record, end_line


def _parse_family_five(
    cursor: GraphicsCursor,
    *,
    record_index: int,
    start_line: int,
    start_offset: int,
    syntax_version: str | None,
    collector: _BindingCollector | None = None,
) -> tuple[GraphicsStringSelectorRecord | GraphicsPictureDisplayRecord, int]:
    enable, x, y = _read_enable_and_xy(cursor, collector=collector)
    width, height, _rest = _read_wh(cursor)
    frame_colour = _read_int_on_line(cursor)
    subtype = _read_int_on_line(cursor)
    if subtype == 1:
        return _parse_string_selector(
            cursor,
            record_index=record_index,
            start_line=start_line,
            start_offset=start_offset,
            enable=enable,
            x=x,
            y=y,
            width=width,
            height=height,
            frame_colour=frame_colour,
            collector=collector,
        )
    if subtype == 2:
        return _parse_picture_display(
            cursor,
            record_index=record_index,
            start_line=start_line,
            start_offset=start_offset,
            enable=enable,
            x=x,
            y=y,
            width=width,
            height=height,
            frame_colour=frame_colour,
            syntax_version=syntax_version,
            collector=collector,
        )
    raise _failure(f"unknown family 5 subtype {subtype}", cursor)


def _raw_record_from_tail(
    text: str,
    *,
    start_offset: int,
    start_line: int,
) -> GraphicsRawRecord:
    raw_lines = _raw_lines_between(
        text,
        start_offset=start_offset,
        end_offset=len(text),
        start_line=start_line,
    )
    end_line = raw_lines[-1].line if raw_lines else start_line
    return GraphicsRawRecord(
        record_index=None,
        family_code=None,
        start_line=start_line,
        end_line=end_line,
        raw_lines=raw_lines,
    )


@dataclass(slots=True)
class _ParsedRecords:
    bindings: list[GraphicsBinding]
    history_graphs: list[GraphicsHistoryGraphRecord]
    bar_graphs: list[GraphicsBarGraphRecord]
    alarm_lists: list[GraphicsAlarmListRecord]
    string_selectors: list[GraphicsStringSelectorRecord]
    picture_displays: list[GraphicsPictureDisplayRecord]
    composite_records: list[GraphicsCompositeRecord]
    raw_records: list[GraphicsRawRecord]
    messages: list[GraphicsMessage]
    header: GraphicsHeader | None
    position_lost: bool
    raw_tail: str | None


def _parse_family_five_record(
    cursor: GraphicsCursor,
    parsed: _ParsedRecords,
    *,
    record_index: int,
    start_line: int,
    start_offset: int,
    collector: _BindingCollector | None = None,
) -> int:
    syntax_version = None if parsed.header is None else parsed.header.syntax_version
    family_five, end_line = _parse_family_five(
        cursor,
        record_index=record_index,
        start_line=start_line,
        start_offset=start_offset,
        syntax_version=syntax_version,
        collector=collector,
    )
    if isinstance(family_five, GraphicsStringSelectorRecord):
        parsed.string_selectors.append(family_five)
    else:
        parsed.picture_displays.append(family_five)
    return end_line


def _parse_record_family(
    cursor: GraphicsCursor,
    parsed: _ParsedRecords,
    *,
    family: str,
    record_index: int,
    start_line: int,
    start_offset: int,
    collector: _BindingCollector | None = None,
) -> int:
    if family == "1":
        history, end_line = _parse_history_graph(
            cursor,
            record_index=record_index,
            start_line=start_line,
            start_offset=start_offset,
            collector=collector,
        )
        parsed.history_graphs.append(history)
        return end_line
    if family == "2":
        bar_graph, end_line = _parse_bar_graph(
            cursor,
            record_index=record_index,
            start_line=start_line,
            messages=parsed.messages,
            collector=collector,
        )
        parsed.bar_graphs.append(bar_graph)
        return end_line
    if family == "4":
        alarm, end_line = _parse_alarm_list(cursor, record_index=record_index, start_line=start_line)
        parsed.alarm_lists.append(alarm)
        return end_line
    return _parse_family_five_record(
        cursor,
        parsed,
        record_index=record_index,
        start_line=start_line,
        start_offset=start_offset,
        collector=collector,
    )


def _record_position_failure(
    parsed: _ParsedRecords,
    *,
    text: str,
    exc: _RecordPositionError | GraphicsCursorError,
    mode: GraphicsParseMode,
    failure_offset: int,
    start_line: int,
) -> None:
    parsed.messages.append(
        GraphicsMessage(
            severity="error",
            message=exc.message,
            line=exc.line,
            column=exc.column,
        )
    )
    parsed.position_lost = True
    if mode == GraphicsParseMode.INSPECTION:
        parsed.raw_tail = text[failure_offset:]
        parsed.raw_records.append(_raw_record_from_tail(text, start_offset=failure_offset, start_line=start_line))


def _read_composite_record(
    cursor: GraphicsCursor,
    parsed: _ParsedRecords,
    collector: _BindingCollector,
    *,
    text: str,
    family: str,
    record_index: int,
    mode: GraphicsParseMode,
) -> tuple[int, bool]:
    start_line = cursor.line
    start_offset = cursor.offset
    cursor.read_line()
    next_record_index = record_index + 1
    try:
        end_line = _parse_record_family(
            cursor,
            parsed,
            family=family,
            record_index=next_record_index,
            start_line=start_line,
            start_offset=start_offset,
            collector=collector,
        )
    except (_RecordPositionError, GraphicsCursorError) as exc:
        failure: _RecordPositionError | GraphicsCursorError = (
            _unterminated(start_line) if "unexpected end" in exc.message else exc
        )
        _record_position_failure(
            parsed,
            text=text,
            exc=failure,
            mode=mode,
            failure_offset=start_offset,
            start_line=start_line,
        )
        return record_index, False
    parsed.composite_records.append(
        GraphicsCompositeRecord(
            record_index=next_record_index,
            family_code=family,
            start_line=start_line,
            end_line=end_line,
        )
    )
    return next_record_index, True


def _read_top_level_binding_line(cursor: GraphicsCursor, collector: _BindingCollector) -> None:
    """Read one top-level line of ``Var`` / ``Expr`` / ``Lit`` / ``None`` values."""
    while True:
        word = _peek_word(cursor)
        if word is None or word.casefold() not in _BINDING_KINDS:
            break
        _read_binding(cursor, collector=collector)
    cursor.read_rest_of_line()
    _consume_line(cursor)


def _scan_graphics_records(
    text: str,
    *,
    mode: GraphicsParseMode = GraphicsParseMode.STRICT,
) -> _ParsedRecords:
    cursor = GraphicsCursor(text)
    parsed = _ParsedRecords(
        bindings=[],
        history_graphs=[],
        bar_graphs=[],
        alarm_lists=[],
        string_selectors=[],
        picture_displays=[],
        composite_records=[],
        raw_records=[],
        messages=[],
        header=None,
        position_lost=False,
        raw_tail=None,
    )
    collector = _BindingCollector(bindings=parsed.bindings, messages=parsed.messages)
    record_index = 0
    header_candidate = True
    while True:
        line_text = cursor.peek_line()
        if line_text is None:
            break
        stripped = line_text.strip()
        if stripped == "":
            cursor.read_line()
            continue
        if header_candidate and "syntax version" in stripped.casefold():
            header_candidate = False
            header_line = cursor.line
            raw_text = cursor.read_line()
            parsed.header = _parse_header_line(
                raw_text, line=header_line, column=len(line_text) - len(line_text.lstrip()) + 1
            )
            continue
        header_candidate = False
        if stripped in _COMPOSITE_RECORD_FAMILIES:
            record_index, continued = _read_composite_record(
                cursor,
                parsed,
                collector,
                text=text,
                family=stripped,
                record_index=record_index,
                mode=mode,
            )
            if not continued:
                return parsed
            continue
        if stripped.lstrip("+-").isdigit():
            start_offset = cursor.offset
            start_line = cursor.line
            column = len(line_text) - len(line_text.lstrip()) + 1
            parsed.messages.append(
                GraphicsMessage(
                    severity="error",
                    message=f"Unknown graphics record family {stripped!r}",
                    line=start_line,
                    column=column,
                )
            )
            parsed.position_lost = True
            if mode == GraphicsParseMode.INSPECTION:
                parsed.raw_tail = text[start_offset:]
                parsed.raw_records.append(_raw_record_from_tail(text, start_offset=start_offset, start_line=start_line))
            return parsed
        first_word = stripped.split(None, 1)[0]
        if first_word.casefold() in _BINDING_KINDS:
            start_line = cursor.line
            start_offset = cursor.offset
            try:
                _read_top_level_binding_line(cursor, collector)
            except (_RecordPositionError, GraphicsCursorError) as exc:
                _record_position_failure(
                    parsed,
                    text=text,
                    exc=exc,
                    mode=mode,
                    failure_offset=start_offset,
                    start_line=start_line,
                )
                return parsed
            continue
        cursor.read_line()
    return parsed


def parse_graphics_text(text: str, *, mode: GraphicsParseMode = GraphicsParseMode.STRICT) -> GraphicsModel:
    """Scan ``.g`` / ``.y`` companion text into a ``GraphicsModel``.

    Bindings are collected sequentially by :class:`GraphicsCursor` from valid
    top-level binding lines and record fields. The independent regex scanner
    runs only to expose explicitly uncertain ``inspection_bindings``; its
    matches never enter ``bindings`` or the authoritative message list.
    Malformed content and expression failures are reported as
    ``GraphicsMessage`` values rather than raised.
    """
    inspection_bindings, _ = parse_graphics_bindings_text(text)
    parsed = _scan_graphics_records(text, mode=mode)
    module_dependencies = tuple(
        dependency for record in parsed.picture_displays for dependency in record.module_dependencies
    )
    return GraphicsModel(
        messages=tuple(parsed.messages),
        bindings=tuple(parsed.bindings),
        inspection_bindings=inspection_bindings,
        module_dependencies=module_dependencies,
        composite_records=tuple(parsed.composite_records),
        picture_display_records=tuple(parsed.picture_displays),
        history_graphs=tuple(parsed.history_graphs),
        bar_graphs=tuple(parsed.bar_graphs),
        alarm_lists=tuple(parsed.alarm_lists),
        string_selectors=tuple(parsed.string_selectors),
        raw_records=tuple(parsed.raw_records),
        header=parsed.header,
        mode=mode.value,
        position_lost=parsed.position_lost,
        raw_tail=parsed.raw_tail,
    )


def parse_graphics_file_with_snapshot(
    file_path: Path | str,
    *,
    mode: GraphicsParseMode = GraphicsParseMode.STRICT,
) -> tuple[GraphicsModel, SourceSnapshot]:
    """Read and parse one graphics companion, returning its exact source proof."""
    path = Path(file_path)
    if not resolved_is_within(path, path.parent):
        raise GraphicsParseError("companion path escapes its directory")
    try:
        raw, snapshot = read_bounded_companion_file(path, limit=MAX_GRAPHICS_COMPANION_BYTES)
    except CompanionReadError as exc:
        raise GraphicsParseError(str(exc)) from exc
    return parse_graphics_text(decode_companion_bytes(raw), mode=mode), snapshot


def parse_graphics_file(
    file_path: Path | str,
    *,
    mode: GraphicsParseMode = GraphicsParseMode.STRICT,
) -> GraphicsModel:
    """Read and parse a ``.g`` / ``.y`` companion file.

    ``OSError`` and ``UnicodeError`` propagate to the caller (the loader maps
    them onto load errors); unreadable binding content becomes a
    ``GraphicsMessage``. The file is opened once, checked through its
    descriptor, and read with a hard byte bound; a non-regular file or a
    companion larger than :data:`MAX_GRAPHICS_COMPANION_BYTES` raises
    :class:`GraphicsParseError`, which the loader also maps onto a load error.
    """
    model, _snapshot = parse_graphics_file_with_snapshot(file_path, mode=mode)
    return model


__all__ = [
    "GRAPHICS_SELECTOR_EDITOR_LIMIT",
    "MAX_GRAPHICS_COMPANION_BYTES",
    "GraphicsParseError",
    "GraphicsParseMode",
    "parse_graphics_file",
    "parse_graphics_text",
    "resolve_graphics_companion_path",
]
