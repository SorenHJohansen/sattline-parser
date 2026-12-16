"""Wave 9 graphics binding, navigation, provenance, and position tests."""

from __future__ import annotations

import pytest

from sattline_parser.models.ast_model import (
    GraphicsPayloadPositionMap,
    ScalarDatatype,
    build_graphics_payload_position_map,
)
from sattline_parser.models.expressions import BoolOp, Compare, VarRef
from sattline_parser.models.header import HeaderInfo
from sattline_parser.project import (
    MAX_GRAPHICS_BINDING_TEXT_BYTES,
    GraphicsCursor,
    GraphicsCursorError,
    GraphicsModuleDependency,
    GraphicsModuleDependencyKind,
    GraphicsModuleEnvironment,
    GraphicsModuleNode,
    GraphicsModulePathError,
    GraphicsModulePathStatus,
    GraphicsModulePathStepKind,
    GraphicsPictureDisplayRecord,
    GraphicsPictureTable,
    GraphicsPictureTarget,
    parse_graphics_bindings_text,
    parse_graphics_literal_payload,
    parse_graphics_module_path,
    parse_graphics_text,
)
from sattline_parser.project import graphics_bindings as bindings

from .._typing_support import assert_isinstance


def _join(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _selector_with_bindings(
    integer_binding: str,
    colour_binding: str = " Var 0 3 OnC",
) -> str:
    return _join(
        " 5",
        " Lit  True  4 True  0.0 0.0",
        "  0.0 0.0",
        " -1",
        " 1",
        "Caption",
        "Default",
        "1",
        "1",
        integer_binding,
        colour_binding,
        "0",
        "           0",
    )


def _picture_with_targets(
    targets: tuple[str, ...],
    otherwise: str = " 0 fallback.emf",
    zoom: str = " None  True",
) -> str:
    lines = [
        " 5",
        " None  True  0.1 0.2",
        "  0.3 0.4",
        " 7",
        " 2",
        f" Var 0 8 EntryIdx  None -1     {len(targets)}",
        *targets,
        otherwise,
        zoom,
        "t",
        "           0",
    ]
    return _join(*lines)


# --- payload positions ---------------------------------------------------------


def test_payload_position_map_normalises_crlf_cr_and_single_lines() -> None:
    crlf = build_graphics_payload_position_map("A\r\nB", line=2, column=5, offset=10)
    assert crlf.normalized_text == "A B"
    assert crlf.line_column(1) == (2, 6)
    assert crlf.line_column(2) == (3, 1)
    assert crlf.offset(2) == 13
    assert crlf.span(0, 3).start == 10
    assert crlf.span(0, 3).end == 14
    assert crlf.span(0, 3).line == 2
    assert crlf.span(0, 3).column == 5
    assert crlf.is_multiline is True

    cr = build_graphics_payload_position_map("A\rB", line=1, column=1, offset=0)
    assert cr.normalized_text == "A B"
    assert cr.line_column(2) == (2, 1)

    single = build_graphics_payload_position_map("AB", line=1, column=1, offset=0)
    assert single.is_multiline is False
    assert single.position(len(single.normalized_text)).offset == 2
    assert single.offset(1) == 1

    with pytest.raises(IndexError):
        single.position(-1)
    with pytest.raises(IndexError):
        single.position(3)

    empty = build_graphics_payload_position_map("", line=3, column=4, offset=9)
    assert empty.normalized_text == ""
    assert empty.is_multiline is False
    assert isinstance(empty, GraphicsPayloadPositionMap)


# --- bindings ------------------------------------------------------------------


def test_literal_payload_parsing_uses_expected_datatype() -> None:
    assert parse_graphics_literal_payload("True", ScalarDatatype.BOOLEAN) == (True, "boolean")
    assert parse_graphics_literal_payload("t", "boolean") == (True, "boolean")
    assert parse_graphics_literal_payload("ON", "Boolean") == (True, "boolean")
    assert parse_graphics_literal_payload("False", ScalarDatatype.BOOLEAN) == (False, "boolean")
    assert parse_graphics_literal_payload("f", "boolean") == (False, "boolean")
    assert parse_graphics_literal_payload("Off", "boolean") == (False, "boolean")
    assert parse_graphics_literal_payload("Invalid", "boolean") == (None, "unparsed")
    assert parse_graphics_literal_payload("+4_2", ScalarDatatype.INTEGER) == (42, "integer")
    assert parse_graphics_literal_payload("1.5", "integer") == (None, "unparsed")
    assert parse_graphics_literal_payload(" 1.5e2 ", ScalarDatatype.REAL) == (150.0, "real")
    assert parse_graphics_literal_payload("1.5", "real") == (1.5, "real")
    assert parse_graphics_literal_payload("1_0.5", "real") == (10.5, "real")
    assert parse_graphics_literal_payload("1e1_0", ScalarDatatype.REAL) == (1e10, "real")
    assert parse_graphics_literal_payload("abc", "real") == (None, "unparsed")
    for datatype in ("string", "IdentString", "TagString", "LineString", "MaxString"):
        assert parse_graphics_literal_payload("Hello World", datatype) == ("Hello World", "string")
    assert parse_graphics_literal_payload("10:20:30", "time") == ("10:20:30", "time")
    assert parse_graphics_literal_payload("10m", "duration") == ("10m", "duration")
    assert parse_graphics_literal_payload("", "time") == (None, "unparsed")
    assert parse_graphics_literal_payload("", "duration") == (None, "unparsed")
    assert parse_graphics_literal_payload("4", None) == (None, "unparsed")
    assert parse_graphics_literal_payload("4", "madeup") == (None, "unparsed")


def test_binding_scanner_records_wire_fields_and_native_prefix() -> None:
    long_payload = "x" * 120
    text = f"  Lit  True  120 {long_payload} tail\n"
    parsed, messages = parse_graphics_bindings_text(text, expected_datatype=ScalarDatatype.STRING)
    assert messages == ()
    binding = parsed[0]
    assert binding.kind == "lit"
    assert binding.stored_value == "True"
    assert binding.declared_length == 120
    assert binding.separator == " "
    assert binding.payload == long_payload
    assert binding.payload_bytes == long_payload.encode("cp1252")
    assert binding.effective_text == "x" * MAX_GRAPHICS_BINDING_TEXT_BYTES
    assert binding.expected_datatype == "string"
    assert binding.parsed_value == long_payload
    assert binding.conversion == "string"
    assert binding.raw_text == long_payload
    assert binding.position_map is not None
    assert binding.position_map.normalized_text == long_payload


def test_effective_native_text_handles_cp1252_and_utf8_prefixes() -> None:
    assert bindings.effective_native_text("short") == "short"
    assert bindings.effective_native_text("é" * 101) == "é" * 100
    fallback = bindings.effective_native_text("ā" * 60)
    assert len(fallback) == 50
    assert bindings.encode_payload_bytes("Ā") == b"\xc4\x80"
    assert bindings.datatype_name(None) is None
    assert bindings.datatype_name(ScalarDatatype.INTEGER) == "integer"
    assert bindings.datatype_name("Real") == "Real"


def test_binding_scanner_keeps_quoted_identifiers_byte_identical() -> None:
    assert bindings._normalize_graphics_expression("'not' and \"or\" NOT x") == "'not' AND \"or\" NOT x"
    assert bindings._normalize_graphics_expression("'Café and' and x") == "'Café and' AND x"
    assert bindings._normalize_graphics_expression("'unterminated and x") == "'unterminated and x"
    assert bindings._normalize_graphics_expression("not(and,other)") == "NOT(AND,other)"
    model = parse_graphics_text(" Expr  True  14 'not' and Flag\n")
    value = assert_isinstance(model.bindings[0].value, BoolOp)
    first = assert_isinstance(value.operands[0], VarRef)
    assert first.name == "'not'"
    assert model.messages == ()


def test_binding_scanner_multiline_payload_maps_positions_and_parses_spaces() -> None:
    payload = "Level > 1\nand Flag"
    text = f" Expr  True  {len(payload)} {payload}\n"
    bindings_, messages = parse_graphics_bindings_text(text)
    assert messages == ()
    binding = bindings_[0]
    assert binding.raw_text == "Level > 1 and Flag"
    assert binding.payload == payload
    assert binding.normalized_payload == "Level > 1 and Flag"
    position_map = binding.position_map
    assert position_map is not None
    assert position_map.is_multiline is True
    assert position_map.line_column(9) == (1, 26)
    assert position_map.line_column(10) == (2, 1)
    value = assert_isinstance(binding.value, BoolOp)
    assert isinstance(value, BoolOp)
    flag = assert_isinstance(value.operands[1], VarRef)
    assert flag.span is not None
    assert (flag.span.line, flag.span.column) == (2, 5)
    assert flag.span.start == text.index("Flag")
    assert binding.span is not None
    assert binding.span.start == text.index("Level")
    assert binding.span.line == 1

    literal_payload = "Hello\nWorld"
    literal_text = f" Lit  True  {len(literal_payload)} {literal_payload}\n"
    literal_bindings, _ = parse_graphics_bindings_text(literal_text, expected_datatype=ScalarDatatype.STRING)
    literal = literal_bindings[0]
    assert literal.raw_text == "Hello World"
    assert literal.payload == "Hello\nWorld"
    assert literal.parsed_value == "Hello World"


def test_binding_scanner_line_edge_cases() -> None:
    text = " Lit  True  -1 bad  Lit  True  0  \n Lit  True  0  \n"
    parsed, messages = parse_graphics_bindings_text(text)
    assert messages == ()
    assert parsed == ()
    overflow, overflow_messages = parse_graphics_bindings_text(" Var  True  99 x")
    assert overflow == ()
    assert len(overflow_messages) == 1
    assert overflow_messages[0].severity == "error"
    assert "99" in overflow_messages[0].message
    assert bindings._line_start_offsets("") == (0,)


def test_parse_graphics_binding_match_uses_expected_datatype_and_separator() -> None:
    match = bindings.BINDING_LINE_RE.search("  Lit  False  5   12345 tail")
    assert match is not None
    binding, messages = bindings.parse_graphics_binding_match(
        match.string,
        line=1,
        match=match,
        line_start_offset=0,
        expected_datatype=ScalarDatatype.INTEGER,
    )
    assert messages == ()
    assert binding is not None
    assert binding.separator == "   "
    assert binding.parsed_value == 12345
    assert binding.conversion == "integer"


def test_record_binding_keeps_declared_length_original_and_native_text() -> None:
    long_payload = "z" * 120
    record = _selector_with_bindings(f" Var  Invalid  120  {long_payload}")
    model = parse_graphics_text(record)
    assert model.position_lost is False
    selector = model.string_selectors[0]
    binding = selector.integer_selector
    assert binding.declared_length == 120
    assert binding.payload == long_payload
    assert binding.payload_bytes == long_payload.encode("cp1252")
    assert binding.effective_text == "z" * MAX_GRAPHICS_BINDING_TEXT_BYTES
    assert binding.target == long_payload
    assert binding.original_payload == long_payload
    assert binding.effective_native_text == "z" * MAX_GRAPHICS_BINDING_TEXT_BYTES
    assert binding.binding_target == long_payload
    assert binding.expected_datatype == "integer"
    assert binding.stored_value == "Invalid"
    assert binding.conversion == "target"
    assert binding.separator == "  "


def test_record_literal_binding_parses_expected_datatype_and_preserves_unparsed() -> None:
    record = _selector_with_bindings(
        " Lit  0  2 42 ",
        colour_binding=" Lit  Invalid  3 1.5 ",
    )
    model = parse_graphics_text(record)
    selector = model.string_selectors[0]
    assert selector.integer_selector.parsed_value == 42
    assert selector.integer_selector.conversion == "integer"
    assert selector.integer_selector.payload == "42"
    assert selector.display_colour_binding.parsed_value is None
    assert selector.display_colour_binding.conversion == "unparsed"
    assert selector.display_colour_binding.payload == "1.5"


def test_record_expr_binding_and_enable_boolean_are_parsed() -> None:
    record = _selector_with_bindings(" Expr  0  5 1 > 0 ", colour_binding=" Lit  0  2 7 ")
    model = parse_graphics_text(record)
    selector = model.string_selectors[0]
    assert selector.enable.kind == "lit"
    assert selector.enable.expected_datatype == "boolean"
    assert selector.enable.parsed_value is True
    assert selector.enable.conversion == "boolean"
    assert selector.enable.payload == "True"
    assert selector.integer_selector.kind == "expr"
    assert isinstance(selector.integer_selector.parsed_value, Compare)
    assert selector.integer_selector.conversion == "expression"
    assert selector.display_colour_binding.parsed_value == 7
    assert selector.display_colour_binding.conversion == "integer"


def test_record_multiline_binding_position_map_and_cursor_advance() -> None:
    record = _selector_with_bindings(" Var 0 11 Hello\nWorld")
    model = parse_graphics_text(record)
    assert model.position_lost is False
    selector = model.string_selectors[0]
    binding = selector.integer_selector
    assert binding.payload == "Hello\nWorld"
    assert binding.target == "Hello World"
    assert binding.normalized_payload == "Hello World"
    position_map = binding.position_map
    assert position_map is not None
    assert position_map.is_multiline is True
    assert position_map.line_column(5) == (10, 16)
    assert position_map.line_column(6) == (11, 1)
    assert selector.display_colour_binding.payload == "OnC"
    assert selector.entries == ()


def test_bound_picture_path_row_without_position_map_uses_binding_span() -> None:
    text = _picture_with_targets(("1 1 None True",))
    model = parse_graphics_text(text)
    assert model.position_lost is False
    row = model.picture_display_records[0].path_rows[0]
    assert row.raw_text == " None True"
    assert row.span.start == text.index(" None True")
    assert row.span.end == text.index(" None True") + len(" None True")


def test_bound_picture_path_row_span_uses_original_multiline_positions() -> None:
    payload = "PathOne\r\nPathTwo"
    text = _picture_with_targets((f"1 1 Var Invalid {len(payload)} {payload}",))
    model = parse_graphics_text(text)
    assert model.position_lost is False
    picture = model.picture_display_records[0]
    row = picture.path_rows[0]
    assert row.raw_text == "PathOne PathTwo"
    assert row.span.start == text.index("PathOne")
    assert row.span.end == text.index("PathTwo") + len("PathTwo")
    assert row.span.line == 7
    assert row.span.column == text.splitlines()[6].index("PathOne") + 1


def test_cursor_at_end_distinguishes_middle_and_partial_last_lines() -> None:
    cursor = GraphicsCursor("first\nsecond")
    assert cursor.at_end() is False
    assert cursor.read_line() == "first"
    assert cursor.at_end() is False
    assert cursor.read_rest_of_line() == "second"
    assert cursor.at_end() is True
    assert GraphicsCursor("").at_end() is True


def test_binding_line_scanner_skips_rejected_matches() -> None:
    parsed, messages = bindings.parse_graphics_binding_line("  Expr  True  -1  x", line=1)
    assert parsed == ()
    assert messages == ()
    empty, empty_messages = bindings.parse_graphics_binding_line("  Lit  True  0  ", line=1)
    assert empty == ()
    assert empty_messages == ()


def test_cursor_read_payload_handles_multiline_crlf_errors_and_offsets() -> None:
    cursor = GraphicsCursor("abc\r\ndef")
    assert cursor.read_payload(0) == ""
    assert cursor.read_payload(3) == "abc"
    assert cursor.read_payload(2) == "\r\n"
    assert cursor.read_payload(3) == "def"
    assert cursor.line == 2
    assert cursor.column == 4
    with pytest.raises(GraphicsCursorError, match="invalid payload length"):
        cursor.read_payload(-1)
    with pytest.raises(GraphicsCursorError, match="unexpected end"):
        cursor.read_payload(1)
    partial = GraphicsCursor("abc\r\ndef")
    assert partial.read_payload(4) == "abc\r"
    assert partial.offset == 4
    no_newline = GraphicsCursor("abc")
    with pytest.raises(GraphicsCursorError, match="unexpected end"):
        no_newline.read_payload(4)


@pytest.mark.parametrize(
    "binding_line",
    [
        " Var 0 -1 x",
        " Var 0 3x",
        " Var 0 99 x",
        " Bogus 0 1 x",
    ],
)
def test_malformed_record_bindings_lose_position_with_errors(binding_line: str) -> None:
    model = parse_graphics_text(_selector_with_bindings(binding_line))
    assert model.position_lost is True
    assert model.errors
    assert model.string_selectors == ()


def test_modern_bindings_apply_no_legacy_character_translation() -> None:
    payload = "[\\{}]"
    parsed, messages = parse_graphics_bindings_text(
        f"  Lit  True  {len(payload)} {payload}\n", expected_datatype=ScalarDatatype.STRING
    )
    assert messages == ()
    binding = parsed[0]
    assert binding.payload == payload
    assert binding.parsed_value == payload
    assert binding.conversion == "string"


# --- module navigation grammar -------------------------------------------------


def test_parse_module_path_keeps_every_step_and_qualifier_prefix() -> None:
    path = parse_graphics_module_path("  %LIBS%/Dir/Café: 0+-<>*Child Name ")
    assert path.raw_text == "  %LIBS%/Dir/Café: 0+-<>*Child Name "
    assert path.qualifier_raw == "%LIBS%/Dir/Café"
    assert path.qualifier == "Café"
    assert path.qualifier_path_prefix == "%LIBS%/Dir/"
    assert path.qualifier_key == "CAFÉ"
    assert path.has_qualifier is True
    kinds = [step.kind for step in path.steps]
    assert kinds == [
        GraphicsModulePathStepKind.ROOT,
        GraphicsModulePathStepKind.FIRST_CHILD,
        GraphicsModulePathStepKind.PARENT,
        GraphicsModulePathStepKind.PREVIOUS_SIBLING,
        GraphicsModulePathStepKind.NEXT_SIBLING,
        GraphicsModulePathStepKind.RECURSIVE_DESCENDANT,
        GraphicsModulePathStepKind.NAMED_SIBLING,
    ]
    assert path.steps[-2].name == "Child"
    assert path.steps[-2].folded_name == "CHILD"
    assert path.steps[-1].name == "Name"
    assert path.steps[-1].raw_text == "Name"
    assert path.steps[0].offset == path.raw_text.index("0")

    plain = parse_graphics_module_path("Root+Child")
    assert plain.has_qualifier is False
    assert plain.qualifier is None
    assert plain.steps[0].folded_name == "ROOT"
    assert plain.steps[1].folded_name is None

    libs_plain = parse_graphics_module_path("%LIBS%Unit:0")
    assert libs_plain.qualifier == "Unit"
    assert libs_plain.qualifier_path_prefix == "%LIBS%"

    windows = parse_graphics_module_path(r"C:\Libs\Unit:0")
    assert windows.qualifier == "Unit"
    assert windows.qualifier_path_prefix == "C:\\Libs\\"

    empty = parse_graphics_module_path("")
    assert empty.steps == ()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (":0", "qualifier is empty"),
        ("0+A:B", "unexpected qualifier separator"),
        ("*", "recursive descendant search needs a module name"),
        ("*Ba?d", "invalid module name"),
        ("A+B:C", "unexpected qualifier separator"),
        ("0+?bad", "invalid module name"),
        ("0+0A", "cannot start with a digit"),
    ],
)
def test_parse_module_path_rejects_malformed_strings(text: str, message: str) -> None:
    with pytest.raises(GraphicsModulePathError, match=message):
        parse_graphics_module_path(text)


# --- module navigation resolver ------------------------------------------------


def _navigation_tree() -> tuple[GraphicsModuleNode, GraphicsModuleNode]:
    root = GraphicsModuleNode(
        "Root",
        (
            GraphicsModuleNode(
                "A",
                (
                    GraphicsModuleNode("A1"),
                    GraphicsModuleNode(
                        "A2",
                        (GraphicsModuleNode("Deep1", (GraphicsModuleNode("Target"),)),),
                    ),
                ),
            ),
            GraphicsModuleNode(
                "B",
                (
                    GraphicsModuleNode("B1"),
                    GraphicsModuleNode("B2", (GraphicsModuleNode("Target"),)),
                    GraphicsModuleNode("B3"),
                ),
            ),
            GraphicsModuleNode("C"),
        ),
    )
    other = GraphicsModuleNode("OtherRoot", (GraphicsModuleNode("Only"),))
    return root, other


def _environment() -> GraphicsModuleEnvironment:
    root, other = _navigation_tree()
    return GraphicsModuleEnvironment(root=root, units={"Main": root, "Other": other})


def test_resolver_covers_root_parent_first_child_and_wrapped_siblings() -> None:
    env = _environment()
    root = env.resolve("0+")
    assert root.status is GraphicsModulePathStatus.RESOLVED
    assert root.resolved_path == ("Root", "A")
    assert [result.selected_path for result in root.step_results] == [("Root",), ("Root", "A")]

    parent = env.resolve("-", start=("A", "A1"))
    assert parent.resolved_path == ("Root", "A")
    assert parent.resolved_unit is None
    assert parent.is_resolved is True

    next_wrapped = env.resolve(">", start=("A", "A2"))
    assert next_wrapped.resolved_path == ("Root", "A", "A1")
    previous_wrapped = env.resolve("<", start=("A", "A1"))
    assert previous_wrapped.resolved_path == ("Root", "A", "A2")
    next_normal = env.resolve(">", start=("B", "B1"))
    assert next_normal.resolved_path == ("Root", "B", "B2")


def test_resolver_named_sibling_order_and_failure_candidates() -> None:
    env = _environment()
    backward = env.resolve("B1", start=("B", "B2"))
    assert backward.resolved_path == ("Root", "B", "B1")
    assert [(candidate.node_path, candidate.selected) for candidate in backward.candidates] == [
        (("Root", "B", "B2"), False),
        (("Root", "B", "B1"), True),
    ]
    forward = env.resolve("B3", start=("B", "B2"))
    assert forward.resolved_path == ("Root", "B", "B3")
    current = env.resolve("B2", start=("B", "B2"))
    assert current.resolved_path == ("Root", "B", "B2")
    assert len(current.candidates) == 1
    missing = env.resolve("Missing", start=("B", "B2"))
    assert missing.status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert missing.resolved_path is None
    assert [candidate.node_path for candidate in missing.candidates] == [
        ("Root", "B", "B2"),
        ("Root", "B", "B1"),
        ("Root", "B", "B3"),
    ]
    assert [candidate.selected for candidate in missing.candidates] == [False, False, False]
    at_root = env.resolve("Root")
    assert at_root.resolved_path == ("Root",)
    at_root_missing = env.resolve("Nope")
    assert at_root_missing.status is GraphicsModulePathStatus.STEP_NOT_FOUND


def test_resolver_recursive_descendant_is_depth_first_first_match() -> None:
    env = _environment()
    found = env.resolve("*Target")
    assert found.resolved_path == ("Root", "A", "A2", "Deep1", "Target")
    assert [(candidate.node_path[-1], candidate.selected) for candidate in found.candidates] == [
        ("A", False),
        ("A1", False),
        ("A2", False),
        ("Deep1", False),
        ("Target", True),
    ]
    missing = env.resolve("*Absent")
    assert missing.status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert missing.candidates
    assert all(not candidate.selected for candidate in missing.candidates)
    leaf = env.resolve("*Anything", start=("C",))
    assert leaf.status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert leaf.candidates == ()


def test_resolver_qualifier_strips_prefixes_and_folds_unit_names() -> None:
    env = _environment()
    qualified = env.resolve("other:0+Only")
    assert qualified.status is GraphicsModulePathStatus.RESOLVED
    assert qualified.resolved_unit == "Other"
    assert qualified.resolved_path == ("OtherRoot", "Only")
    prefix = env.resolve("%LIBS%/Folder/MAIN:0+B")
    assert prefix.resolved_unit == "Main"
    assert prefix.resolved_path == ("Root", "B")
    unknown = env.resolve("Missing:0")
    assert unknown.status is GraphicsModulePathStatus.UNIT_NOT_FOUND
    assert unknown.resolved_unit is None
    assert unknown.step_results == ()


def test_resolver_failure_modes_and_dependency_fact() -> None:
    env = _environment()
    assert env.resolve("+", start=("Missing",)).status is GraphicsModulePathStatus.START_NOT_FOUND
    assert env.resolve("+", start=("A", "A1")).status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert env.resolve("+", start=("A", "A2")).resolved_path == ("Root", "A", "A2", "Deep1")
    assert env.resolve("+", start=("C",)).status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert env.resolve("-", start=()).status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert env.resolve(">", start=()).status is GraphicsModulePathStatus.STEP_NOT_FOUND
    assert env.resolve("<", start=()).status is GraphicsModulePathStatus.STEP_NOT_FOUND

    resolution = env.resolve("Main:0+B")
    dependency = resolution.dependency
    assert isinstance(dependency, GraphicsModuleDependency)
    assert dependency.kind is GraphicsModuleDependencyKind.MODULE_NAVIGATION
    assert dependency.is_executable_invocation is False
    assert dependency.status is GraphicsModulePathStatus.RESOLVED
    assert dependency.resolved_path == ("Root", "B")
    assert dependency.resolved_unit == "Main"
    assert dependency.raw_text == "Main:0+B"
    assert dependency.qualifier == "Main"
    assert len(dependency.steps) == 3
    assert resolution.candidates

    failed_dependency = GraphicsModuleDependency(
        path=parse_graphics_module_path("Main:0+Missing"),
        status=GraphicsModulePathStatus.STEP_NOT_FOUND,
    )
    assert failed_dependency.resolved_path is None
    assert failed_dependency.is_executable_invocation is False

    default_env = GraphicsModuleEnvironment(root=GraphicsModuleNode("Solo"))
    assert default_env.units == {}
    assert default_env.resolve("0").resolved_path == ("Solo",)


# --- picture targets and module dependency facts -------------------------------


def test_picture_zoom_boolean_fallback_and_unparsed_literal_error() -> None:
    stored_false = parse_graphics_text(_picture_with_targets((), zoom=" None  False"))
    assert stored_false.position_lost is False
    picture = stored_false.picture_display_records[0]
    assert picture.zoom_in is False

    unparsed_payload_falls_back = parse_graphics_text(_picture_with_targets((), zoom=" Lit  True  7 Invalid"))
    assert unparsed_payload_falls_back.position_lost is False
    assert unparsed_payload_falls_back.picture_display_records[0].zoom_in is True

    invalid_literal = parse_graphics_text(_picture_with_targets((), zoom=" Lit  Invalid  7 Invalid"))
    assert invalid_literal.position_lost is True
    assert invalid_literal.picture_display_records == ()
    assert invalid_literal.errors
    assert "expected a boolean binding" in invalid_literal.errors[0].message


def test_picture_targets_parse_navigation_and_expose_module_dependencies() -> None:
    entries = (
        "0 0 +Root+Child",
        "1 0 Lib:0+Root",
        "2 0 face.png",
        "3 0 bad?name",
        "4 0 0+A:B",
        "5 1 Var  Invalid  7 PathOne",
    )
    model = parse_graphics_text(_picture_with_targets(entries))
    assert model.position_lost is False
    picture = model.picture_display_records[0]
    assert picture.enable is not None
    assert picture.enable.kind == "none"
    assert picture.enable.target is None
    assert picture.enable.original_payload is None
    assert picture.enable.effective_native_text is None
    assert picture.enable.binding_target is None
    targets = [entry.target for entry in picture.entries]
    assert targets[0].kind == "module_reference"
    assert targets[0].navigation is not None
    assert targets[0].qualified is False
    assert targets[0].module_dependency is not None
    assert targets[1].qualified is True
    assert targets[1].qualifier == "Lib"
    assert targets[1].navigation is not None
    assert targets[1].navigation.steps[0].kind is GraphicsModulePathStepKind.ROOT
    assert targets[2].kind == "path"
    assert targets[2].navigation is None
    assert targets[3].kind == "module_reference"
    assert targets[3].navigation is None
    assert targets[3].module_dependency is None
    assert targets[4].qualified is True
    assert targets[4].navigation is None
    assert targets[5].kind == "string_binding"
    assert targets[5].navigation is None
    assert picture.default_picture is not None
    assert picture.default_picture.kind == "path"
    dependencies = picture.module_dependencies
    assert [dependency.raw_text for dependency in dependencies] == ["+Root+Child", "Lib:0+Root"]
    assert [dependency.raw_text for dependency in model.module_dependencies] == ["+Root+Child", "Lib:0+Root"]


def test_picture_module_dependencies_include_if_otherwise_path_is_a_module() -> None:
    model = parse_graphics_text(_picture_with_targets(("0 0 +Root",), otherwise=" 0 Lib:0+Fallback"))
    assert model.picture_display_records
    assert [dependency.raw_text for dependency in model.module_dependencies] == [
        "+Root",
        "Lib:0+Fallback",
    ]
    empty_table = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=1,
        end_line=1,
        path_rows=(),
        picture_table=GraphicsPictureTable(
            entries=(),
            default_picture=GraphicsPictureTarget(
                representation="literal",
                representation_flag=0,
                raw_text="",
                kind="empty",
            ),
        ),
    )
    assert empty_table.module_dependencies == ()
    manual = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=1,
        end_line=1,
        path_rows=(),
        picture_table=None,
    )
    assert manual.default_picture is None
    assert manual.module_dependencies == ()


# --- syntax-version provenance ------------------------------------------------


def test_syntax_version_provenance_and_timestamp_mismatch() -> None:
    header = '" Syntax version 2.23, date: 2026-01-02-03:04:05.000 N "'
    model = parse_graphics_text(_join(header, *_selector_with_bindings(" Var 0 3 OnC").splitlines()))
    assert model.header is not None
    assert model.syntax_version == "2.23"
    assert parse_graphics_text(_selector_with_bindings(" Var 0 3 OnC")).syntax_version is None

    matching = HeaderInfo(
        syntax_version_line="Syntax version 2.23, date: 2026-01-02-03:04:05.000 N",
        original_file_date_line="Original file date: 2026-01-01-00:00:00.000",
        program_date_line="Program date: 2026-01-02-03:04:05.000, name: Demo",
    )
    assert model.header_consistency(matching).consistent is True
    assert model.header_consistency(matching).syntax_consistent is True
    mismatched = HeaderInfo(
        syntax_version_line="Syntax version 2.22, date: 2025-12-31-00:00:00.000 N",
        original_file_date_line="Original file date: 2025-12-30-00:00:00.000",
        program_date_line="Program date: 2025-12-31-00:00:00.000, name: Demo",
    )
    consistency = model.header_consistency(mismatched)
    assert consistency.consistent is False
    assert consistency.syntax_consistent is False
