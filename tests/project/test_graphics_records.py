"""Sequential graphics reader, cursor, and named record models."""

from __future__ import annotations

import pytest

from sattline_parser.models.header import HeaderInfo
from sattline_parser.project import (
    GRAPHICS_SELECTOR_EDITOR_LIMIT,
    GraphicsCursor,
    GraphicsCursorError,
    GraphicsParseMode,
    parse_graphics_text,
)
from sattline_parser.project import graphics_parsing as parsing

_HEADER = '" Syntax version 2.23, date: 2026-01-02-03:04:05.000 N "'


def _join(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _history_record(*, short_curve: bool = False) -> tuple[str, ...]:
    curve_tail = (" None 0 ",) if short_curve else tuple(" None 0 " for _ in range(9))
    return (
        " 1",
        " None  True  0.00000E+000 0.00000E+000",
        "  2.00000E+000 1.00000E+000",
        " -1 0 0 None 0 ",
        " 3 1 Var  5.00000E+001 4 VarA  1 1",
        " 1 Var 42 4 ColA  None -1  Var  True  7 EnableA  0",
        " Var  Invalid  8 JournalA  Lit  1979-12-31-00:00:00.000  23 1979-12-31-00:00:00.000  Var  Invalid  5 NodeA ",
        " Var  Invalid  3 Tag  0 None 0 ",
        *curve_tail,
        "           0",
    )


def _bar_record(*, orphan: bool = False) -> tuple[str, ...]:
    lines = [
        " 2",
        " Lit  True  4 True  0.0 0.0",
        "  1.0 1.0            1",
        " -1 0",
        " 1 Var  1.0 2 Hi  Var  0.0 2 Lo ",
        "  0.1 0.2 0.3 1",
        " 1 0 1.0",
        " 0.0 Var 0 4 Col1     0 0",
        " 2 Lit  0.0 3 0.0   0.0",
    ]
    if orphan:
        lines.extend((" 4  1 Var  0.0 2 Hi   1 1", " 1  0.0 None -1  None -1 "))
    lines.extend((" 3 Var  1.0 4 VarA   0.3 0.4 1 0", " 1 Var 0 4 Col2  Var 0 4 Col2 "))
    lines.extend((" 4  1 Var  0.0 2 Hi   1 1", " 1  0.0 None -1  None -1 "))
    lines.extend(("           0",))
    return tuple(lines)


def _selector_record(
    *,
    entries: tuple[tuple[int, str], ...] = ((2, "First"), (1, "Second"), (2, "Duplicate")),
    alignment: int = 2,
    width: str = "0.0",
    default: str = "Fallback",
) -> tuple[str, ...]:
    lines = [
        " 5",
        " Lit  True  4 True  0.0 0.0",
        f"  {width} 0.5",
        " -3",
        " 1",
        "Caption",
        default,
        "1",
        f" {alignment}",
        " Var 0 8 IndexVar ",
        " Var 7 8 OnColour ",
        str(len(entries)),
    ]
    for index, value in entries:
        lines.extend((str(index), value))
    lines.append("           0")
    return tuple(lines)


def _picture_record(
    *,
    entries: tuple[str, ...] = (
        "0 0 first.wmf",
        "1 1 Var  Invalid  7 PathOne",
    ),
    otherwise: str = " 0 second.EMF",
    zoom: str = " None  True",
    keep: str | None = "t",
    count: int | None = None,
    frame_colour: str = "7",
) -> tuple[str, ...]:
    declared = len(entries) if count is None else count
    lines = [
        " 5",
        " None  True  0.1 0.2",
        "  0.3 0.4",
        f" {frame_colour}",
        " 2",
        f" Var 0 8 EntryIdx  None -1     {declared}",
        *entries,
        otherwise,
        zoom,
    ]
    if keep is not None:
        lines.append(keep)
    lines.append("           0")
    return tuple(lines)


def test_cursor_reads_typed_values_and_tracks_offsets() -> None:
    text = "  word -12 3.25e1 t\nnext line"
    cursor = GraphicsCursor(text)

    start = cursor.mark()
    assert cursor.line == 1
    assert cursor.column == 1
    assert cursor.offset == 0
    assert cursor.read_word() == "word"
    assert cursor.read_int() == -12
    assert cursor.read_real() == 32.5
    assert cursor.read_bool() is True
    cursor.consume_line_end()
    assert cursor.line == 2
    assert cursor.offset == start.offset + len("  word -12 3.25e1 t\n")
    payload_cursor = GraphicsCursor(" Var 12 5 hello next")
    assert payload_cursor.read_word() == "Var"
    assert payload_cursor.read_int() == 12
    assert payload_cursor.read_int() == 5
    payload_cursor.skip_spaces()
    assert payload_cursor.read_exact(5) == "hello"
    assert payload_cursor.read_word() == "next"
    assert cursor.read_line() == "next line"
    assert cursor.at_end()


def test_cursor_rejects_bad_reads_and_exact_length_overflow() -> None:
    cursor = GraphicsCursor(" Var 1 99 short")
    assert cursor.read_word() == "Var"
    assert cursor.read_int() == 1
    with pytest.raises(GraphicsCursorError, match="payload length"):
        cursor.read_exact(99)
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor(" word").read_int()
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor(" maybe").read_bool()
    empty = GraphicsCursor("")
    assert empty.at_end()
    with pytest.raises(GraphicsCursorError):
        empty.read_line()
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor(" t").read_exact(-1)


def test_cursor_progress_leaves_a_valid_next_position() -> None:
    cursor = GraphicsCursor(" one two\nthree\n")
    assert cursor.read_word() == "one"
    assert cursor.read_word() == "two"
    cursor.consume_line_end()
    assert cursor.line == 2
    assert cursor.read_line() == "three"
    assert cursor.at_end()


def test_picture_display_record_and_table_are_extracted() -> None:
    text = _join(_HEADER, "", *_picture_record())
    model = parse_graphics_text(text)

    assert model.header is not None
    assert model.header.syntax_version == "2.23"
    assert model.header.timestamp == "2026-01-02-03:04:05.000"
    assert len(model.composite_records) == 1
    composite = model.composite_records[0]
    assert (composite.record_index, composite.family_code, composite.start_line, composite.end_line) == (1, "5", 3, 14)
    picture = model.picture_display_records[0]
    assert (picture.record_index, picture.start_line, picture.end_line) == (1, 3, 14)
    assert picture.enable is not None and picture.enable.kind == "none"
    assert (picture.x, picture.y, picture.width, picture.height) == (0.1, 0.2, 0.3, 0.4)
    assert picture.frame_colour == 7
    assert picture.layer == 7
    assert picture.integer_index_binding is not None
    assert picture.integer_index_binding.target == "EntryIdx"
    assert picture.display_colour_binding is not None
    assert picture.display_colour_binding.stored_value == "-1"
    assert picture.default_picture is not None
    assert picture.default_picture.raw_text == "second.EMF"
    assert picture.default_picture.is_supported_image
    assert picture.otherwise_path == "second.EMF"
    assert picture.zoom_in is True
    assert picture.keep_shape is True and picture.keep_shape_present is True
    assert picture.syntax_version == "2.23"
    assert [entry.index for entry in picture.entries] == [0, 1]
    first, second = picture.entries
    assert first.target.kind == "path" and first.target.supported_image
    assert second.target.kind == "string_binding" and second.target.is_bound
    assert second.target.binding is not None
    assert second.target.binding.stored_value == "Invalid"
    assert second.target.binding.payload == "PathOne"
    assert [(row.kind, row.raw_text, row.index_value) for row in picture.path_rows] == [
        ("literal", "first.wmf", 0),
        ("variable_invalid", "PathOne", 1),
    ]
    assert picture.path_row_lines == (9, 10)
    path_start = text.index("PathOne")
    assert picture.path_rows[1].span.start == path_start
    assert picture.path_rows[1].span.end == path_start + len("PathOne")


def test_picture_target_kinds_paths_modules_and_bindings() -> None:
    entries = (
        "0 0 face.EMF",
        "1 0 face.WmF",
        "2 0 face.png",
        "3 0 +Root+Child",
        "4 0 Unit:0+Root+Child",
        "5 1 Lit  Invalid  6 PathOK",
    )
    model = parse_graphics_text(_join(*_picture_record(entries=entries)))
    picture = model.picture_display_records[0]
    targets = [entry.target for entry in picture.entries]
    assert [(target.kind, target.supported_image, target.extension) for target in targets[:3]] == [
        ("path", True, ".emf"),
        ("path", True, ".wmf"),
        ("path", False, ".png"),
    ]
    assert targets[2].is_unsupported_image
    assert targets[3].is_module_reference and not targets[3].qualified
    assert targets[4].is_module_reference and targets[4].qualified
    assert targets[4].qualifier == "Unit"
    assert targets[5].kind == "string_binding" and targets[5].is_bound
    assert model.messages == ()


def test_picture_count_zero_and_keep_shape_presence() -> None:
    text = _join(
        *_picture_record(entries=(), count=0, otherwise=" 0 picture.wmf", zoom=" Lit  True  5 False", keep=None)
    )
    model = parse_graphics_text(text)
    picture = model.picture_display_records[0]
    assert picture.entries == ()
    assert picture.default_picture is not None
    assert picture.default_picture.raw_text == "picture.wmf"
    assert picture.zoom_in is False
    assert picture.keep_shape is None
    assert picture.keep_shape_present is False
    assert model.messages == ()


def test_picture_count_mismatch_loses_position_and_refuses_later_records() -> None:
    first = _picture_record(entries=("0 0 one.wmf",), count=2)
    second = _selector_record()
    text = _join(*first, *second)
    strict = parse_graphics_text(text)
    assert strict.position_lost is True
    assert strict.raw_tail is None
    assert len(strict.picture_display_records) == 0
    assert len(strict.string_selectors) == 0
    assert strict.errors
    message = strict.errors[0].message.lower()
    assert "count" in message or "unexpected" in message or "expected" in message

    inspection = parse_graphics_text(text, mode=GraphicsParseMode.INSPECTION)
    assert inspection.position_lost is True
    assert inspection.raw_tail is not None and "StringSelector" not in inspection.raw_tail
    assert inspection.raw_records and inspection.raw_records[0].start_line == 1
    assert len(inspection.picture_display_records) == 0


def test_picture_count_one_with_default_and_unsupported_extension() -> None:
    model = parse_graphics_text(_join(*_picture_record(entries=("0 0 logo.bmp",), otherwise=" 0 fallback.emf")))
    picture = model.picture_display_records[0]
    assert len(picture.entries) == 1
    assert picture.entries[0].index == 0
    assert picture.entries[0].target.kind == "path"
    assert not picture.entries[0].target.supported_image
    assert picture.default_picture is not None
    assert picture.default_picture.raw_text == "fallback.emf"


def test_string_selector_fields_duplicates_default_and_alignment() -> None:
    model = parse_graphics_text(_join(*_selector_record()))
    selector = model.string_selectors[0]
    assert selector.enable.kind == "lit" and selector.enable.payload == "True"
    assert (selector.x, selector.y, selector.width, selector.height) == (0.0, 0.0, 0.0, 0.5)
    assert selector.frame_colour == -3
    assert selector.label == "Caption"
    assert selector.default == "Fallback"
    assert selector.alignment == "centre" and selector.alignment_stored == 2
    assert selector.integer_selector.target == "IndexVar"
    assert selector.display_colour_binding.stored_value == "7"
    assert [(entry.index, entry.value) for entry in selector.entries] == [(2, "First"), (1, "Second"), (2, "Duplicate")]
    assert [(duplicate.index, duplicate.positions) for duplicate in selector.duplicates] == [(2, (0, 2))]
    assert selector.duplicate_indexes == (2,)
    assert selector.select(2) == "First"
    assert selector.select(99) == "Fallback"
    assert selector.exceeds_editor_limit is False
    assert GRAPHICS_SELECTOR_EDITOR_LIMIT == 1000
    assert selector.editor_limit == 1000


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(1, "left"), (2, "centre"), (3, "right"), (0, "centre"), (99, "centre")],
)
def test_string_selector_alignment_mapping(stored: int, expected: str) -> None:
    selector = parse_graphics_text(_join(*_selector_record(alignment=stored))).string_selectors[0]
    assert selector.alignment == expected


def test_string_selector_zero_count_empty_values_and_editor_limit_fact() -> None:
    zero = parse_graphics_text(_join(*_selector_record(entries=(), default=""))).string_selectors[0]
    assert zero.entries == ()
    assert zero.default == ""
    assert zero.select(0) == ""
    entries = tuple((index, "value") for index in range(GRAPHICS_SELECTOR_EDITOR_LIMIT + 1))
    selector = parse_graphics_text(_join(*_selector_record(entries=entries))).string_selectors[0]
    assert len(selector.entries) == GRAPHICS_SELECTOR_EDITOR_LIMIT + 1
    assert selector.exceeds_editor_limit is True
    assert selector.duplicates == ()
    assert selector.editor_limit == GRAPHICS_SELECTOR_EDITOR_LIMIT


def test_string_selector_count_mismatch_is_a_lost_position() -> None:
    lines = list(_selector_record(entries=((1, "One"),)))
    # Declare two entries but keep only one pair before the terminator.
    lines[11] = "2"
    model = parse_graphics_text(_join(*lines))
    assert model.position_lost is True
    assert model.string_selectors == ()
    assert model.errors


def test_history_graph_curves_keep_bindings_together_and_raw_groups() -> None:
    text = _join(
        " 1",
        " None  True  0.0 0.0",
        "  2.0 1.0",
        " -1 0 0 None 0 ",
        " 3 1 Var  5.00000E+001 4 VarA  1 1",
        " 1 Var 42 4 ColA  None -1  Var  True  7 EnableA  0",
        " Var  Invalid  8 JournalA  Lit  1979-12-31-00:00:00.000  23 1979-12-31-00:00:00.000  Var  Invalid  5 NodeA ",
        " Var  Invalid  3 Tag  0 None 0 ",
        *(" None 0 " for _ in range(9)),
        " 2  0.8 0.1",
        "  0.6 Var  0.0 2 Min  Var  10.0 2 Max ",
        " 1  -3 2",
        " 0 0 100 0 None -3 Lit % 1 % Lit False 5 False 0",
        " Var False 2 G1  Var False 2 G2 ",
        " Var 0 2 M1  Var 1 2 M2 ",
        "           0",
    )
    model = parse_graphics_text(text)
    history = model.history_graphs[0]
    assert history.enable_binding is history.enable
    assert (history.enable.kind, history.x, history.y, history.width, history.height) == ("none", 0.0, 0.0, 2.0, 1.0)
    assert len(history.curves) == 1
    curve = history.curves[0]
    assert curve.ordinal == 1
    assert curve.variable.target == "VarA"
    assert curve.colour_bindings[0].target == "ColA"
    assert curve.journal_name.target == "JournalA"
    assert curve.journal_node.target == "NodeA"
    assert curve.journal_tag.target == "Tag"
    assert len(curve.raw_lines) == 13
    assert len(history.raw_subrecords) == 1
    assert history.raw_subrecords[0].family_code == "2"
    assert history.raw_subrecords[0].raw_lines[0].text.strip().startswith("2")


def test_old_short_history_graph_stops_at_its_own_boundary() -> None:
    model = parse_graphics_text(_join(*_history_record(short_curve=True)))
    history = model.history_graphs[0]
    assert len(history.curves) == 1
    assert len(history.curves[0].raw_lines) < 13
    assert model.messages == ()
    assert model.position_lost is False


def test_bar_graph_preserves_order_attaches_limits_and_reports_orphans() -> None:
    model = parse_graphics_text(_join(*_bar_record()))
    bar = model.bar_graphs[0]
    assert [subrecord.subtype for subrecord in bar.subrecords] == [3, 4]
    assert [bar_item.bar.subtype for bar_item in bar.bars] == [3]
    assert [limit.subtype for limit in bar.bars[0].limits] == [4]
    assert bar.bars[0].limits[0].belongs_to_bar == 0
    assert bar.orphan_subrecords == ()
    assert bar.header_lines and bar.header_lines[0].text.strip() == "-1 0"

    orphan_model = parse_graphics_text(_join(*_bar_record(orphan=True)))
    orphan_bar = orphan_model.bar_graphs[0]
    assert [subrecord.subtype for subrecord in orphan_bar.subrecords] == [4, 3, 4]
    assert len(orphan_bar.orphan_subrecords) == 1
    assert orphan_bar.orphan_subrecords[0].belongs_to_bar is None
    assert len(orphan_bar.bars[0].limits) == 1
    assert orphan_model.errors[0].line == 10
    assert orphan_model.position_lost is False


def test_alarm_list_preserves_coordinates_attributes_and_names() -> None:
    text = _join(
        " 4",
        " 0.0 0.0 4.0 2.4",
        " 12 0 7 EventList.Name ",
        "            0",
        " 4",
        " 1.0 2.0 3.0 4.0",
        " -3 -2 7 ",
        "            0",
    )
    model = parse_graphics_text(text)
    first, second = model.alarm_lists
    assert (first.x, first.y, first.width, first.height) == (0.0, 0.0, 4.0, 2.4)
    assert first.graphical_attributes == (12, 0, 7)
    assert first.alarm_list_name == "EventList.Name"
    assert second.alarm_list_name == ""
    assert first.name == "EventList.Name"
    assert model.messages == ()


def test_adjacent_records_of_all_families_keep_cursor_progress() -> None:
    text = _join(
        *_history_record(short_curve=True),
        *_bar_record(),
        " 4",
        " 0 0 1 1",
        " 1 2 3 Alarm ",
        " 0",
        *_selector_record(),
        *_picture_record(),
    )
    model = parse_graphics_text(text)
    assert [record.record_index for record in model.composite_records] == [1, 2, 3, 4, 5]
    assert [record.start_line for record in model.composite_records] == sorted(
        record.start_line for record in model.composite_records
    )
    assert len(model.history_graphs) == 1
    assert len(model.bar_graphs) == 1
    assert len(model.alarm_lists) == 1
    assert len(model.string_selectors) == 1
    assert len(model.picture_display_records) == 1
    assert model.messages == ()
    assert model.position_lost is False


def test_unknown_family_and_subtype_refuse_later_records() -> None:
    later = _selector_record()
    for bad in (" 99\n alpha\n 0\n", " 5\n None True 0 0\n 1 1\n 0\n 3\n 0\n"):
        text = _join(bad.rstrip("\n"), *later)
        strict = parse_graphics_text(text)
        assert strict.position_lost is True
        assert strict.string_selectors == ()
        assert strict.errors
        assert strict.raw_tail is None
        inspection = parse_graphics_text(text, mode=GraphicsParseMode.INSPECTION)
        assert inspection.position_lost is True
        assert inspection.string_selectors == ()
        assert inspection.raw_tail is not None
        assert inspection.raw_records


def test_invalid_length_and_missing_terminator_stop_record_positioning() -> None:
    bad_length = _join(" 5", " Var  0  20 HVar  1 1", " 0 0", " 1", " 0")
    model = parse_graphics_text(bad_length)
    assert model.position_lost is True
    assert model.errors
    unterminated = parse_graphics_text(
        _join(
            " 5",
            " None  True  0.0 0.0",
            "  1.0 1.0",
            " 0",
            " 1",
            "Caption",
            "Fallback",
            "1",
            "1",
            " Var 0 5 Index",
            " None 0",
            "1",
            "0",
            "One",
        )
    )
    assert unterminated.position_lost is True
    assert unterminated.composite_records == ()
    assert unterminated.errors[0].line == 1
    assert "Unterminated graphics record" in unterminated.errors[0].message


def test_missing_keep_shape_flag_reports_an_error_and_stops() -> None:
    text = _join(*_picture_record(keep="x"))
    model = parse_graphics_text(text)
    assert model.picture_display_records == ()
    assert model.position_lost is True
    assert model.errors and "KeepPictureShape" in model.errors[0].message


def test_header_timestamp_companion_consistency() -> None:
    model = parse_graphics_text(_join(_HEADER, *_selector_record()))
    source = HeaderInfo(
        syntax_version_line="Syntax version 2.23, date: 2026-01-02-03:04:05.000 N",
        original_file_date_line="Original file date: 2026-01-01-00:00:00.000",
        program_date_line="Program date: 2026-01-02-03:04:05.000, name: Demo",
    )
    consistency = model.header_consistency(source)
    assert consistency.consistent is True
    assert consistency.syntax_consistent is True
    assert consistency.source_timestamp == "2026-01-02-03:04:05.000"

    mismatch = HeaderInfo(
        syntax_version_line="Syntax version 2.22, date: 2025-12-31-00:00:00.000 N",
        original_file_date_line="Original file date: 2025-12-30-00:00:00.000",
        program_date_line="Program date: 2025-12-31-00:00:00.000, name: Demo",
    )
    other = model.header_consistency(mismatch)
    assert other.consistent is False
    assert other.syntax_consistent is False
    assert model.header_consistency(None).consistent is None


def test_binding_warnings_and_structural_errors_share_the_message_list() -> None:
    text = " Expr  True  3 (((\n5\n"
    model = parse_graphics_text(text)

    assert [message.severity for message in model.messages] == ["warning", "error"]
    assert model.warnings[0].message.startswith("Could not parse graphics expression")
    assert model.errors[0].message.startswith("Unterminated graphics record")


def test_cursor_eof_and_line_end_errors_cover_all_reads() -> None:
    empty = GraphicsCursor("")
    assert empty.skip_spaces() == 0
    assert empty.at_line_end() is True
    with pytest.raises(GraphicsCursorError, match="unexpected end"):
        empty.read_rest_of_line()
    with pytest.raises(GraphicsCursorError, match="unexpected end"):
        empty.read_int()
    with pytest.raises(GraphicsCursorError, match="unexpected end"):
        empty.read_exact(0)
    with pytest.raises(GraphicsCursorError, match="unexpected text at end of line"):
        GraphicsCursor("extra").consume_line_end()
    with pytest.raises(GraphicsCursorError, match="expected a word"):
        GraphicsCursor("   ").read_word()
    with pytest.raises(GraphicsCursorError, match="expected a number"):
        GraphicsCursor(" word").read_real()
    with pytest.raises(GraphicsCursorError, match="expected an integer"):
        GraphicsCursor("1.5").read_int()
    with pytest.raises(GraphicsCursorError, match="expected a number"):
        GraphicsCursor("+").read_int()
    assert GraphicsCursor(" false").read_bool() is False
    assert GraphicsCursor(" f").read_bool() is False
    assert GraphicsCursor("1e x").read_real() == 1.0
    cursor = GraphicsCursor(" one two")
    cursor.read_word()
    assert cursor.remaining_text() == " two"


def test_cursor_expect_line_success_and_failures() -> None:
    cursor = GraphicsCursor("0\nnext\n")
    assert cursor.expect_line("0") == "0"
    assert cursor.peek_line() == "next"
    with pytest.raises(GraphicsCursorError, match="expected '0' line"):
        GraphicsCursor("x\n").expect_line("0")
    with pytest.raises(GraphicsCursorError, match="expected '0' line"):
        GraphicsCursor("").expect_line("0")


def test_record_binding_kinds_expr_and_unknown() -> None:
    lines = list(_selector_record(entries=((1, "One"),)))
    lines[1] = " Expr  True  3 1+1  0.0 0.0"
    model = parse_graphics_text(_join(*lines))
    assert model.string_selectors[0].enable.kind == "expr"
    bad = list(_selector_record())
    bad[1] = " Bogus  True  4 True  0.0 0.0"
    failed = parse_graphics_text(_join(*bad))
    assert failed.position_lost
    assert failed.errors and "unknown binding kind" in failed.errors[0].message


def test_binding_invalid_length_separator_and_consume_errors() -> None:
    negative = parse_graphics_text(_join(" 5", " Var 0 -1 X 0 0"))
    assert negative.position_lost and negative.errors
    assert "invalid binding payload length" in negative.errors[0].message
    no_separator = parse_graphics_text(_join(" 5", " Var 0 1X 0 0"))
    assert no_separator.position_lost and no_separator.errors
    assert "missing a separator" in no_separator.errors[0].message
    extra = _join(
        " 5",
        " None True 0 0",
        " 1 1",
        " 0 trailing",
        " 1",
        "Caption",
        "Fallback",
        "1",
        "1",
        " Var 0 5 Index",
        " None 0",
        "0",
        "0",
    )
    extra_model = parse_graphics_text(extra)
    assert extra_model.position_lost and extra_model.errors
    assert "unexpected text at end of line" in extra_model.errors[0].message
    bad_frame = _join(" 5", " None True 0 0", " 1 1", " nope")
    bad_frame_model = parse_graphics_text(bad_frame)
    assert bad_frame_model.position_lost and bad_frame_model.errors
    assert "expected a number" in bad_frame_model.errors[0].message


def test_enable_coordinates_and_wh_errors() -> None:
    bad_xy = parse_graphics_text(_join(" 5", " None True bad 0", " 1 1"))
    assert bad_xy.position_lost and bad_xy.errors and "expected a number" in bad_xy.errors[0].message
    bad_wh = parse_graphics_text(_join(" 5", " None True 0 0", " bad 1"))
    assert bad_wh.position_lost and bad_wh.errors and "expected a number" in bad_wh.errors[0].message
    trailing = parse_graphics_text(_join(" 5", " None True 0 0", " 1 1 trailing"))
    assert trailing.position_lost and trailing.errors
    assert "unexpected text after coordinates" in trailing.errors[0].message


def test_header_without_version_and_peek_word_at_eof() -> None:
    header = parsing._parse_header_line('" plain header "', line=1, column=1)
    assert header.syntax_version is None
    assert header.timestamp is None
    assert parsing._peek_word(GraphicsCursor("")) is None
    assert parsing._peek_word(GraphicsCursor("  ")) is None
    assert parsing._peek_word(GraphicsCursor(" word")) == "word"


def test_history_curve_missing_bindings_tag_and_incomplete_journal() -> None:
    base = [
        " 1",
        " None True 0 0",
        " 1 1",
        " -1 0 0 None 0",
        " 3 1 Var 0 4 VarA 1 1",
    ]
    missing_colour = parse_graphics_text(_join(*base, " 0"))
    assert missing_colour.position_lost and missing_colour.errors
    assert "missing its colour bindings" in missing_colour.errors[0].message
    with pytest.raises(Exception, match="unexpected end of HistoryGraph curve"):
        parsing._parse_history_curve(GraphicsCursor(""), start_line=1)
    bad_journal = parse_graphics_text(
        _join(
            *base,
            " 1 Var 42 4 ColA None -1 Var True 3 Ena 0",
            " Var Invalid 4 Name",
            "           0",
        )
    )
    assert bad_journal.position_lost and bad_journal.errors
    assert "incomplete journal binding group" in bad_journal.errors[0].message
    missing_tag = parse_graphics_text(
        _join(
            *base,
            " 1 Var 42 4 ColA None -1 Var True 3 Ena 0",
            " Var Invalid 4 Name Lit 1979-12-31-00:00:00.000 23 1979-12-31-00:00:00.000 Var Invalid 4 Node",
            "           0",
        )
    )
    assert missing_tag.position_lost and missing_tag.errors
    assert "missing its journal tag" in missing_tag.errors[0].message
    truncated_curve = parse_graphics_text(
        _join(
            *base,
            " 1 Var 42 4 ColA None -1 Var True 3 Ena 0",
            " Var Invalid 4 Name Lit 1979-12-31-00:00:00.000 23 1979-12-31-00:00:00.000 Var Invalid 4 Node",
            " Var Invalid 3 Tag 0",
        )
    )
    assert truncated_curve.position_lost and truncated_curve.errors
    assert "Unterminated graphics record" in truncated_curve.errors[0].message


def test_history_graph_missing_terminator_header_and_unknown_group() -> None:
    truncated = parse_graphics_text(_join(" 1", " None True 0 0", " 1 1", " -1 0 0 None 0"))
    assert truncated.position_lost and truncated.errors
    assert "Unterminated graphics record" in truncated.errors[0].message
    no_header = parse_graphics_text(_join(" 1", " None True 0 0", " 1 1"))
    assert no_header.position_lost and no_header.errors
    unknown_group = parse_graphics_text(_join(" 1", " None True 0 0", " 1 1", " -1 0 0 None 0", " 9 x", " 0"))
    assert unknown_group.position_lost and unknown_group.errors
    assert "unknown HistoryGraph subrecord subtype" in unknown_group.errors[0].message
    truncated_group = parse_graphics_text(_join(" 1", " None True 0 0", " 1 1", " -1 0 0 None 0", " 2 x", " 0"))
    assert truncated_group.position_lost and truncated_group.errors
    assert "truncated before its boundary" in truncated_group.errors[0].message


def test_bar_graph_header_only_truncated_and_invalid_subrecords() -> None:
    header_only = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1", " 0"))
    assert len(header_only.bar_graphs) == 1
    assert header_only.bar_graphs[0].subrecords == ()
    header_eof = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1"))
    assert header_eof.position_lost and header_eof.errors
    subrecord_eof = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1", " -1 0", " 3 x"))
    assert subrecord_eof.position_lost and subrecord_eof.errors
    unknown_subtype = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1", " -1 0", " 3 x", " 5 x", " 0"))
    assert unknown_subtype.position_lost and unknown_subtype.errors
    assert "unknown BarGraph subrecord subtype" in unknown_subtype.errors[0].message
    no_continuation = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1", " -1 0", " 3 x"))
    assert no_continuation.position_lost and no_continuation.errors
    not_colour_continuation = parse_graphics_text(_join(" 2", " None True 0 0", " 1 1", " -1 0", " 3 x", " 0"))
    assert len(not_colour_continuation.bar_graphs) == 1
    assert len(not_colour_continuation.bar_graphs[0].subrecords) == 1


def test_alarm_list_missing_and_wrong_end_marker() -> None:
    missing = parse_graphics_text(_join(" 4", " 0 0 1 1", " 1 2 3 Alarm"))
    assert missing.position_lost and missing.errors
    assert "Unterminated graphics record" in missing.errors[0].message
    bad_coordinate = parse_graphics_text(_join(" 4", " x 0 1 1", " 1 2 3 Alarm", " 0"))
    assert bad_coordinate.position_lost and bad_coordinate.errors
    wrong_marker = parse_graphics_text(_join(" 4", " 0 0 1 1", " 1 2 3 Alarm", " x"))
    assert wrong_marker.position_lost and wrong_marker.errors
    assert "missing its end marker" in wrong_marker.errors[0].message


def test_string_selector_negative_count_entry_eof_and_boundary_mismatch() -> None:
    negative = parse_graphics_text(
        _join(" 5", " None True 0 0", " 0 0", " 0", " 1", "L", "D", "1", "1", " Var 0 1 I", " None 0", "-1")
    )
    assert negative.position_lost and negative.errors
    assert "declared count is negative" in negative.errors[0].message
    eof_entry = parse_graphics_text(
        _join(" 5", " None True 0 0", " 0 0", " 0", " 1", "L", "D", "1", "1", " Var 0 1 I", " None 0", "1")
    )
    assert eof_entry.position_lost and eof_entry.errors
    assert "Unterminated graphics record" in eof_entry.errors[0].message
    boundary = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 1",
            "L",
            "D",
            "1",
            "1",
            " Var 0 1 I",
            " None 0",
            "1",
            "0",
            "One",
            "junk",
        )
    )
    assert boundary.position_lost and boundary.errors
    assert "declared count does not match" in boundary.errors[0].message


def test_picture_zoom_bool_branches_and_empty_otherwise() -> None:
    invalid_bool = parse_graphics_text(_join(*_picture_record(zoom=" None Maybe")))
    assert invalid_bool.position_lost and invalid_bool.errors
    assert "expected a boolean binding" in invalid_bool.errors[0].message
    var_bool = parse_graphics_text(_join(*_picture_record(zoom=" Var 1 4 True")))
    assert var_bool.picture_display_records[0].zoom_in is True
    empty_otherwise = parse_graphics_text(_join(*_picture_record(entries=(), count=0, otherwise=" 0")))
    picture = empty_otherwise.picture_display_records[0]
    assert picture.default_picture is not None
    assert picture.default_picture.kind == "empty"
    assert picture.default_picture.raw_text == ""


def test_picture_bound_otherwise_and_entry_errors() -> None:
    bound_otherwise = parse_graphics_text(
        _join(*_picture_record(entries=(), count=0, otherwise=" 1 Var Invalid 7 PathOne"))
    )
    picture = bound_otherwise.picture_display_records[0]
    assert picture.default_picture is not None
    assert picture.default_picture.kind == "string_binding"
    assert picture.default_picture.is_bound
    assert picture.otherwise_path == "PathOne"
    entry_eof = parse_graphics_text(_join(" 5", " None True 0 0", " 0 0", " 0", " 2", " Var 0 1 I None 0 1"))
    assert entry_eof.position_lost and entry_eof.errors
    otherwise_eof = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 2",
            " Var 0 1 I None 0 0",
        )
    )
    assert otherwise_eof.position_lost and otherwise_eof.errors
    assert "Unterminated graphics record" in otherwise_eof.errors[0].message


def test_picture_keep_shape_truncation_and_missing_zoom() -> None:
    keep_eof = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 2",
            " Var 0 1 I None 0 0",
            " 0 fallback.wmf",
            " None True",
        )
    )
    assert keep_eof.position_lost and keep_eof.errors
    after_keep_eof = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 2",
            " Var 0 1 I None 0 0",
            " 0 fallback.wmf",
            " None True",
            "t",
        )
    )
    assert after_keep_eof.position_lost and after_keep_eof.errors
    after_keep_bad = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 2",
            " Var 0 1 I None 0 0",
            " 0 fallback.wmf",
            " None True",
            "t",
            "junk",
        )
    )
    assert after_keep_bad.position_lost and after_keep_bad.errors
    zoom_eof = parse_graphics_text(
        _join(
            " 5",
            " None True 0 0",
            " 0 0",
            " 0",
            " 2",
            " Var 0 1 I None 0 0",
            " 0 fallback.wmf",
        )
    )
    assert zoom_eof.position_lost and zoom_eof.errors
    assert "Unterminated graphics record" in zoom_eof.errors[0].message


def test_picture_negative_count() -> None:
    negative = parse_graphics_text(_join(" 5", " None True 0 0", " 0 0", " 0", " 2", " Var 0 1 I None 0 -1"))
    assert negative.position_lost and negative.errors
    assert "declared picture count is negative" in negative.errors[0].message
