"""Tests for the validation type graph and type helpers."""

from __future__ import annotations

from sattline_parser.ast import IdentifierSegment, parse_identifier_segments
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FloatLiteral,
    InitValue,
    IntLiteral,
    MappingSource,
    ModuleHeader,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.names import fold_identifier
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import build_scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import (
    assignment_type_matches,
    assignment_types,
    builtin_type_matches,
    expression_is_zero_literal,
    extract_time_literal,
    format_datatype,
    has_time_literal_marker,
    infer_expression_datatype,
    infer_literal_datatype,
    is_anytype_datatype,
    is_boolean_datatype,
    is_numeric_datatype,
    is_string_simple_type,
    is_valid_duration_literal,
    is_valid_time_literal,
    literal_matches_expected_datatype,
    merge_compatible_types,
    merge_numeric_types,
    normalize_builtin_datatype,
    resolve_ref_datatype,
    resolve_ref_state,
    resolve_variable_field_datatype,
    split_dotted_name,
    suggest_datatype_name,
    unresolved_reference_is_a_defect,
)


def _var(name: str, datatype: ScalarDatatype | str, *, state: bool | None = False) -> Variable:
    return Variable(name=name, datatype=datatype, state=state)


def _record(name: str, *fields: Variable) -> DataType:
    return DataType(name=name, description=None, datecode=None, var_list=list(fields))


def _graph() -> TypeGraph:
    inner = _record("Inner", _var("Value", "real"), _var("Flag", "boolean", state=True))
    outer = _record("Outer", _var("Part", "Inner"), _var("Count", "integer"))
    return TypeGraph.from_datatypes([inner, outer])


# --- type graph ---------------------------------------------------------------


def test_type_graph_resolves_records_and_fields() -> None:
    graph = _graph()
    assert graph.has_record("Outer") is True
    assert graph.has_record("Missing") is False
    record = graph.record("outer")
    assert record is not None and record.name == "Outer"
    assert graph.record("Missing") is None
    field = graph.field("Outer", "count")
    assert field is not None and field.datatype == ScalarDatatype.INTEGER
    assert graph.field("Outer", "Missing") is None
    assert graph.field("Missing", "Count") is None
    assert graph.field_type("Outer", "Count") == ScalarDatatype.INTEGER
    assert graph.field_type("Outer", "Missing") is None


def test_type_graph_includes_builtin_records() -> None:
    graph = _graph()
    assert graph.has_record("BooleanSignal") is True
    field = graph.field("BooleanSignal", "Value")
    assert field is not None and field.datatype == ScalarDatatype.BOOLEAN


def test_type_graph_leaf_paths_for_simple_and_record_types() -> None:
    graph = _graph()
    assert list(graph.iter_leaf_field_paths(ScalarDatatype.INTEGER)) == [()]
    assert set(graph.iter_leaf_field_paths("Outer")) == {
        ("Part", "Value"),
        ("Part", "Flag"),
        ("Count",),
    }


def test_type_graph_leaf_paths_for_unknown_empty_and_cyclic_types() -> None:
    graph = TypeGraph.from_datatypes(
        [
            _record("Empty"),
            _record("CycleA", _var("Next", "CycleB")),
            _record("CycleB", _var("Next", "CycleA")),
        ]
    )
    assert list(graph.iter_leaf_field_paths("Unknown")) == [()]
    assert list(graph.iter_leaf_field_paths("Empty")) == [()]
    assert set(graph.iter_leaf_field_paths("CycleA")) == {("Next", "Next")}


def test_type_graph_all_addressable_paths() -> None:
    graph = _graph()
    assert set(graph.iter_all_addressable_paths(_var("Root", "Outer"))) == {
        ("Part", "Value"),
        ("Part", "Flag"),
        ("Count",),
    }


def test_type_graph_field_state_is_preserved() -> None:
    graph = _graph()
    field = graph.field("Inner", "Flag")
    assert field is not None and field.state is True


def test_a_duplicated_datatype_name_leaves_its_field_type_unproven() -> None:
    """Two shapes are two readings, so neither field type wins."""
    first = _record("Rec", _var("Value", "integer"))
    second = _record("Rec", _var("Value", "boolean"))
    graph = TypeGraph.from_datatypes([first, second])

    assert graph.has_known_fields("Rec") is False
    assert graph.field("Rec", "Value") is None
    assert graph.field_type("Rec", "Value") is None
    assert graph.record("Rec") is not None


def test_a_declared_empty_record_has_a_known_shape() -> None:
    """A record declared with no fields omits every field; that is not opacity."""
    graph = TypeGraph.from_datatypes([_record("Empty")])

    assert graph.has_known_fields("Empty") is True
    assert graph.field("Empty", "Any") is None


def test_an_empty_builtin_record_spec_stays_unmodelled() -> None:
    graph = TypeGraph.from_datatypes([])

    assert graph.has_known_fields("ComliMessage") is False
    assert graph.has_known_fields("BooleanSignal") is True


def test_a_fallback_datatype_does_not_shadow_the_primary_one() -> None:
    """A dependency definition is replaced by the file's own, not duplicated."""
    external = _record("Rec", _var("Value", "integer"))
    own = _record("Rec", _var("Count", "real"))
    graph = TypeGraph.from_datatypes([own], fallback=[external])

    assert graph.has_known_fields("Rec") is True
    field = graph.field("Rec", "Count")
    assert field is not None and field.datatype == ScalarDatatype.REAL
    assert graph.field("Rec", "Value") is None


def test_a_declared_record_wins_over_the_builtin_spec() -> None:
    """The transcription carries no modifiers, so the declaration is authoritative."""
    local = _record("BooleanSignal", _var("Value", "integer"))
    external = _record("BooleanSignal", _var("Value", "real"))
    graph = TypeGraph.from_datatypes([local], fallback=[external])

    assert graph.has_known_fields("BooleanSignal")
    assert graph.field_type("BooleanSignal", "Value") == ScalarDatatype.INTEGER


def test_two_declared_records_of_one_name_leave_the_shape_unproven() -> None:
    local = _record("BooleanSignal", _var("Value", "integer"))
    graph = TypeGraph.from_datatypes([local, local])

    assert graph.has_known_fields("BooleanSignal") is False
    assert graph.field("BooleanSignal", "Value") is None


def test_a_fallback_datatype_has_a_known_shape_on_its_own() -> None:
    graph = TypeGraph.from_datatypes([], fallback=[_record("Loaded")])

    assert graph.has_known_fields("Loaded") is True


def test_resolve_ref_state_reads_the_leaf_declaration() -> None:
    graph = _graph()
    scope = build_scope(
        None,
        [
            _var("Root", "Outer"),
            _var("Stable", "integer", state=True),
            _var("Plain", "integer"),
            _var("Rate", "real"),
        ],
    )

    assert resolve_ref_state(VarRef("Stable"), scope, graph) is True
    assert resolve_ref_state(VarRef("Plain"), scope, graph) is False
    assert resolve_ref_state(VarRef("Root.Part.Flag"), scope, graph) is True
    assert resolve_ref_state(VarRef("Root.Part.Value"), scope, graph) is False
    assert resolve_ref_state(VarRef("Root.Count"), scope, graph) is False
    assert resolve_ref_state(VarRef("Rate.Field"), scope, graph) is None
    assert resolve_ref_state(VarRef("Root.Missing"), scope, graph) is None
    assert resolve_ref_state(VarRef("Missing"), scope, graph) is None
    assert resolve_ref_state(VarRef(""), scope, graph) is None


def test_assignment_types_leaves_a_duplicated_field_unproven() -> None:
    first = _record("Rec", _var("Value", "integer"))
    second = _record("Rec", _var("Value", "boolean"))
    graph = TypeGraph.from_datatypes([first, second])
    scope = build_scope(None, [_var("Holder", "Rec")])

    target, source = assignment_types(Assignment(VarRef("Holder.Value"), 5), scope, {}, graph)

    assert target is None
    assert source == ScalarDatatype.INTEGER.value


# --- datatype predicates ------------------------------------------------------


def test_datatype_predicates_accept_names_and_enum_members() -> None:
    assert is_numeric_datatype("integer") is True
    assert is_numeric_datatype(ScalarDatatype.REAL) is True
    assert is_numeric_datatype("boolean") is False
    assert is_numeric_datatype(None) is False
    assert is_boolean_datatype("boolean") is True
    assert is_boolean_datatype("integer") is False
    assert is_string_simple_type("tagstring") is True
    assert is_string_simple_type("integer") is False
    assert is_string_simple_type("MyRecord") is False


def test_format_datatype() -> None:
    assert format_datatype(None) == "unknown"
    assert format_datatype(ScalarDatatype.INTEGER) == "integer"
    assert format_datatype("MyRecord") == "MyRecord"


def test_normalize_builtin_datatype() -> None:
    assert normalize_builtin_datatype("integer") is ScalarDatatype.INTEGER
    assert normalize_builtin_datatype("MyRecord") == "MyRecord"


def test_split_dotted_name() -> None:
    assert split_dotted_name("A.B.C") == ("A", ("B", "C"))
    assert split_dotted_name("A") == ("A", ())
    assert split_dotted_name("") == ("", ())


def test_split_dotted_name_keeps_quoted_periods_inside_segments() -> None:
    assert split_dotted_name("Rec.'x.y'") == ("Rec", ("'x.y'",))
    assert split_dotted_name("'A.B'.C") == ("'A.B'", ("C",))
    assert split_dotted_name("'A.B'") == ("'A.B'", ())


def test_identifier_segments_preserve_quotes_and_periods() -> None:
    assert parse_identifier_segments("A.B") == (
        IdentifierSegment("A", False),
        IdentifierSegment("B", False),
    )
    assert parse_identifier_segments("'A.B'.C") == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )
    assert VarRef("Rec.'x.y'").segments == (
        IdentifierSegment("Rec", False),
        IdentifierSegment("'x.y'", True),
    )
    assert VarRef("'A.B'.C").segments == (
        IdentifierSegment("'A.B'", True),
        IdentifierSegment("C", False),
    )
    assert IdentifierSegment("'A.B'", True).byte_length == 5


def test_resolve_ref_datatype_with_quoted_period_segments() -> None:
    graph = TypeGraph.from_datatypes([_record("Outer", _var("'x.y'", "integer"), _var("C", "integer"))])
    dotted_scope = build_scope(None, [_var("Rec", "Outer")])
    quoted_root_scope = build_scope(None, [_var("'A.B'", "Outer")])

    assert resolve_ref_datatype(VarRef("Rec.'x.y'"), dotted_scope, graph) == ScalarDatatype.INTEGER
    assert resolve_ref_datatype(VarRef("'A.B'.C"), quoted_root_scope, graph) == ScalarDatatype.INTEGER


def test_resolve_variable_field_datatype() -> None:
    graph = _graph()
    variable = _var("Root", "Outer")
    assert resolve_variable_field_datatype(variable, (), graph) == "Outer"
    assert resolve_variable_field_datatype(variable, ("Count",), graph) == ScalarDatatype.INTEGER
    assert resolve_variable_field_datatype(variable, ("Part", "Value"), graph) == ScalarDatatype.REAL
    assert resolve_variable_field_datatype(variable, ("Missing",), graph) is None
    assert resolve_variable_field_datatype(variable, ("Count", "X"), graph) is None


def test_unresolved_reference_is_a_defect_judges_the_field_path() -> None:
    graph = _graph()
    scope = build_scope(None, [_var("Root", "Outer"), _var("Rate", "real")])

    assert unresolved_reference_is_a_defect(VarRef("Missing"), scope, graph) is True
    # A resolving base with no path is not a defect, even when the caller only
    # asks because its own resolution failed for another reason.
    assert unresolved_reference_is_a_defect(VarRef("Rate"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Root.Missing"), scope, graph) is True
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Value"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Rate.Field"), scope, graph) is True
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Missing.Deep"), scope, graph) is True


def test_only_real_temporal_component_accessors_are_not_defects() -> None:
    """A temporal value exposes only its real component accessors at any depth."""
    inner = _record("Inner", _var("Stamp", ScalarDatatype.TIME), _var("Elapsed", ScalarDatatype.DURATION))
    outer = _record("Outer", _var("Part", "Inner"))
    graph = TypeGraph.from_datatypes([inner, outer])
    scope = build_scope(None, [_var("Root", "Outer")])

    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Stamp.Time"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Stamp.Date"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Elapsed.Days"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Elapsed.Milliseconds"), scope, graph) is False
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Stamp.Bogus"), scope, graph) is True
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Elapsed.Bogus"), scope, graph) is True
    assert unresolved_reference_is_a_defect(VarRef("Root.Part.Elapsed.Days.Bogus"), scope, graph) is True


def test_resolve_ref_datatype() -> None:
    graph = _graph()
    scope = build_scope(None, [_var("Root", "Outer")])
    assert resolve_ref_datatype(VarRef("Root.Count"), scope, graph) == ScalarDatatype.INTEGER
    assert resolve_ref_datatype(VarRef("Root.Missing"), scope, graph) is None
    assert resolve_ref_datatype(VarRef("Missing"), scope, graph) is None
    assert resolve_ref_datatype(VarRef(""), scope, graph) is None


# --- literals -----------------------------------------------------------------


def test_is_valid_duration_literal() -> None:
    assert is_valid_duration_literal("0") is True
    assert is_valid_duration_literal("-0.0") is True
    assert is_valid_duration_literal("5") is False
    assert is_valid_duration_literal("-2.5") is False
    assert is_valid_duration_literal("1h30m") is True
    assert is_valid_duration_literal("1h_30m") is True
    assert is_valid_duration_literal("1.5h") is True
    assert is_valid_duration_literal("1.5h30m") is False
    assert is_valid_duration_literal("1h_30m_500ms") is True
    assert is_valid_duration_literal("1h__30m") is False
    assert is_valid_duration_literal("1h_") is False
    assert is_valid_duration_literal("30m1h") is False
    assert is_valid_duration_literal("1m500ms2s") is False
    assert is_valid_duration_literal("250ms") is True
    assert is_valid_duration_literal("") is False
    assert is_valid_duration_literal("-") is False
    assert is_valid_duration_literal("abc") is False
    assert is_valid_duration_literal(5) is False


def test_time_literal_helpers() -> None:
    literal = {"Time_Value": "2026-01-01-00:00:00.000"}
    assert has_time_literal_marker(literal) is True
    assert has_time_literal_marker("x") is False
    assert extract_time_literal(literal) == "2026-01-01-00:00:00.000"
    assert extract_time_literal("x") is None
    assert extract_time_literal({"Time_Value": 5}) is None
    assert is_valid_time_literal("2026-01-01-00:00:00.000") is True
    assert is_valid_time_literal("2024-02-29-23:59:59.999") is True
    assert is_valid_time_literal("2025-02-29-00:00:00.000") is False
    assert is_valid_time_literal("2026-02-30-00:00:00.000") is False
    assert is_valid_time_literal("2026-01-01-24:00:00.000") is False
    assert is_valid_time_literal("2026-01-01-00:60:00.000") is False
    assert is_valid_time_literal("2026-01-01-00:00:60.000") is False
    assert is_valid_time_literal("2026-01-01") is False
    assert is_valid_time_literal(5) is False


def test_infer_literal_datatype() -> None:
    assert infer_literal_datatype(True) is ScalarDatatype.BOOLEAN
    assert infer_literal_datatype(IntLiteral(3)) is ScalarDatatype.INTEGER
    assert infer_literal_datatype(FloatLiteral(3.5)) is ScalarDatatype.REAL
    assert infer_literal_datatype("1h", is_duration=True) is ScalarDatatype.DURATION
    assert infer_literal_datatype("text") is ScalarDatatype.STRING
    assert infer_literal_datatype({"Time_Value": "2026-01-01-00:00:00.000"}) == "Time_Value"
    assert infer_literal_datatype(object()) is None


def test_literal_matches_expected_datatype() -> None:
    assert literal_matches_expected_datatype(True, ScalarDatatype.BOOLEAN) is True
    assert literal_matches_expected_datatype("1h", ScalarDatatype.DURATION, is_duration=True) is True
    assert literal_matches_expected_datatype("1h", ScalarDatatype.DURATION) is True
    assert literal_matches_expected_datatype("2026-01-01-00:00:00.000", ScalarDatatype.TIME) is True
    assert literal_matches_expected_datatype({"Time_Value": "bad"}, ScalarDatatype.TIME) is False
    assert literal_matches_expected_datatype(1, ScalarDatatype.STRING) is False


def test_literal_matches_duration_and_time_by_datatype_name() -> None:
    assert literal_matches_expected_datatype("2h", "duration") is True
    assert literal_matches_expected_datatype("2026-01-01-00:00:00.000", "time") is True
    assert literal_matches_expected_datatype("2h", "MyRecord") is False


# --- compatibility ------------------------------------------------------------


def test_builtin_type_matches() -> None:
    assert builtin_type_matches("integer", "integer", direction="in") is True
    assert builtin_type_matches("integer", "real", direction="in") is True
    assert builtin_type_matches("integer", "real", direction="out") is False
    assert builtin_type_matches("identstring", "tagstring", direction="in") is True
    assert builtin_type_matches("MyRecord", "MyRecord", direction="in") is True
    assert builtin_type_matches("MyRecord", "Other", direction="in") is False
    assert builtin_type_matches("integer", "anytype", direction="in") is True
    assert builtin_type_matches("MyRecord", ScalarDatatype.INTEGER, direction="in") is False
    assert builtin_type_matches("textfile", "tObject", direction="in") is True
    assert builtin_type_matches("MyRecord", "tObject", direction="in") is True
    # a scalar is not an object handle, so it stays a mismatch
    assert builtin_type_matches("integer", "tObject", direction="in") is False
    assert builtin_type_matches("real", "tObject", direction="in") is False
    assert builtin_type_matches("integer", "AsyncOperation", direction="inout") is True
    assert builtin_type_matches("real", "AsyncOperation", direction="inout") is False


def test_builtin_type_matches_exempts_an_anytype_actual() -> None:
    """``AnyType`` proves nothing about the value, so every parameter accepts it."""
    assert builtin_type_matches("AnyType", ScalarDatatype.INTEGER, direction="in") is True
    assert builtin_type_matches("anytype", "MyRecord", direction="in") is True
    assert builtin_type_matches("AnyType", "tObject", direction="in") is True
    assert builtin_type_matches("AnyType", ScalarDatatype.STRING, direction="out") is True


def test_assignment_type_matches() -> None:
    assert assignment_type_matches(None, "integer") is True
    assert assignment_type_matches("integer", None) is True
    assert assignment_type_matches("anytype", "integer") is True
    assert assignment_type_matches("integer", "anytype") is True
    assert assignment_type_matches("integer", "integer") is True
    assert assignment_type_matches("real", "integer") is False
    assert assignment_type_matches("integer", "real") is True
    assert assignment_type_matches("real", "real") is True
    assert assignment_type_matches("boolean", "boolean") is True
    assert assignment_type_matches("Time_Value", "time") is False
    assert assignment_type_matches("Time_Value", "duration") is False
    assert assignment_type_matches("Time_Value", "integer") is False
    assert assignment_type_matches("MyRecord", "MyRecord") is False
    assert assignment_type_matches("MyRecord", "Other") is False
    assert assignment_type_matches("MyRecord", ScalarDatatype.INTEGER) is False
    assert assignment_type_matches("duration", "duration") is False
    assert assignment_type_matches("time", "time") is False
    assert assignment_type_matches("boolean", "integer") is False


def test_merge_numeric_and_compatible_types() -> None:
    assert merge_numeric_types(("integer", "real")) is ScalarDatatype.REAL
    assert merge_numeric_types(("integer", "integer")) is ScalarDatatype.INTEGER
    assert merge_numeric_types(("integer", "boolean")) is None
    assert merge_numeric_types(()) is None
    assert merge_compatible_types(()) is None
    assert merge_compatible_types(("integer", "integer")) == ScalarDatatype.INTEGER
    assert merge_compatible_types(("integer", "real")) is ScalarDatatype.REAL
    assert merge_compatible_types(("boolean", "boolean")) is ScalarDatatype.BOOLEAN
    assert merge_compatible_types(("identstring", "tagstring")) is None
    assert merge_compatible_types(("integer", "boolean")) is None


def test_expression_is_zero_literal() -> None:
    assert expression_is_zero_literal(0) is True
    assert expression_is_zero_literal(0.0) is True
    assert expression_is_zero_literal(1) is False
    assert expression_is_zero_literal(UnaryOp("-", 0)) is True
    assert expression_is_zero_literal(UnaryOp("-", 1)) is False
    assert expression_is_zero_literal("0") is False


# --- expression inference -----------------------------------------------------


def test_infer_expression_datatype_primitives_and_refs() -> None:
    graph = _graph()
    scope = build_scope(None, [_var("Root", "Outer"), _var("Flag", "boolean")])
    assert infer_expression_datatype(True, scope, graph) is ScalarDatatype.BOOLEAN
    assert infer_expression_datatype(IntLiteral(1), scope, graph) is ScalarDatatype.INTEGER
    assert infer_expression_datatype(FloatLiteral(1.5), scope, graph) is ScalarDatatype.REAL
    assert infer_expression_datatype("text", scope, graph) is ScalarDatatype.STRING
    assert infer_expression_datatype(VarRef("Flag"), scope, graph) is ScalarDatatype.BOOLEAN
    # On/Off are boolean literals, so a VarRef with that spelling is undefined.
    assert infer_expression_datatype(VarRef("On"), scope, graph) is None
    assert infer_expression_datatype(VarRef("Missing"), scope, graph) is None


def test_infer_expression_datatype_operators() -> None:
    graph = _graph()
    scope = build_scope(None, [_var("Count", "integer"), _var("Rate", "real")])
    assert (
        infer_expression_datatype(Compare(VarRef("Count"), "==", VarRef("Count")), scope, graph)
        is ScalarDatatype.BOOLEAN
    )
    assert infer_expression_datatype(BoolOp("AND", (True, False)), scope, graph) is ScalarDatatype.BOOLEAN
    assert infer_expression_datatype(NotOp(True), scope, graph) is ScalarDatatype.BOOLEAN
    assert infer_expression_datatype(BinOp(VarRef("Count"), "+", VarRef("Rate")), scope, graph) is ScalarDatatype.REAL
    assert infer_expression_datatype(UnaryOp("-", VarRef("Count")), scope, graph) is ScalarDatatype.INTEGER
    ternary = TernaryOp(branches=((True, VarRef("Count")),), else_expr=VarRef("Rate"))
    assert infer_expression_datatype(ternary, scope, graph) is ScalarDatatype.REAL
    empty_ternary = TernaryOp(branches=(), else_expr=None)
    assert infer_expression_datatype(empty_ternary, scope, graph) is None


def test_infer_expression_datatype_builtin_calls() -> None:
    graph = _graph()
    scope = build_scope(None, [])
    assert infer_expression_datatype(FuncCall("StringLength", (VarRef("X"),)), scope, graph) is ScalarDatatype.INTEGER
    assert infer_expression_datatype(FuncCall("Abs", (IntLiteral(1),)), scope, graph) is ScalarDatatype.INTEGER
    assert infer_expression_datatype(FuncCall("Abs", (FloatLiteral(1.5),)), scope, graph) is ScalarDatatype.REAL
    assert infer_expression_datatype(FuncCall("Abs", (True,)), scope, graph) is None
    assert infer_expression_datatype(FuncCall("ResetPrivilegeFlag", ()), scope, graph) is None
    assert infer_expression_datatype(FuncCall("UserProc", ()), scope, graph) is None
    assert infer_expression_datatype(object(), scope, graph) is None


def test_is_anytype_datatype() -> None:
    assert is_anytype_datatype("anytype") is True
    assert is_anytype_datatype("AnyType") is True
    assert is_anytype_datatype("integer") is False
    assert is_anytype_datatype(None) is False


def test_suggest_datatype_name() -> None:
    assert suggest_datatype_name("intege", ["integer", "real"]) == "integer"
    assert suggest_datatype_name("SensorType", ["integer", "real"]) is None
    assert suggest_datatype_name("timer", ["time"]) is None
    assert suggest_datatype_name("intege", []) is None


def test_suggest_datatype_name_returns_none_when_two_candidates_tie() -> None:
    """A tie has no single answer, so no suggestion is offered.

    The winner would otherwise be whichever candidate the caller passed first,
    which is iteration order rather than evidence.
    """
    assert suggest_datatype_name("ab", ["abc", "abd"]) is None
    assert suggest_datatype_name("magstring", ["maxstring", "tagstring"]) is None
    assert suggest_datatype_name("integ", ["integer", "real"]) == "integer"


def test_suggest_datatype_name_keeps_the_closest_of_three_candidates() -> None:
    """A later, farther candidate neither replaces the best nor makes a tie."""
    assert suggest_datatype_name("ab", ["abc", "abcd", "abce"]) == "abc"


def test_suggest_datatype_name_counts_one_candidate_spelled_twice() -> None:
    """Two spellings of the same folded candidate are not a tie."""
    assert suggest_datatype_name("ab", ["abc", "ABC"]) == "abc"


# --- parameter mappings -------------------------------------------------------


def _mapping(
    target: str,
    *,
    source: str | None = None,
    literal: InitValue | None = None,
    is_duration: bool = False,
    is_global: bool = False,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VALUE,
        is_duration=is_duration,
        is_source_global=is_global,
        source=VarRef(source) if source else None,
        source_literal=literal,
    )


def _codes(errors: list[Diagnostic]) -> list[str]:
    return [error.code.value for error in errors]


def test_parameter_mapping_repeated_target_reports_duplicate_structure() -> None:
    """A repeated target keeps its own duplicate-structure finding."""
    graph = _graph()
    expected = {fold_identifier("Flag"): _var("Flag", "boolean")}
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("Flag"), _mapping("flag")], expected, build_scope(None, []), graph, errors)
    assert _codes(errors) == ["SL-V049"]


def test_parameter_mapping_quoted_target_is_one_formal_identifier() -> None:
    graph = _graph()
    expected = {fold_identifier("'Flag.Sub'"): _var("'Flag.Sub'", "boolean")}
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("'Flag.Sub'")], expected, build_scope(None, []), graph, errors)
    assert errors == []


def test_parameter_mapping_quoted_target_checks_a_literal_match() -> None:
    graph = _graph()
    expected = {fold_identifier("'Flag.Sub'"): _var("'Flag.Sub'", "boolean")}
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("'Flag.Sub'", literal=3)], expected, build_scope(None, []), graph, errors)
    assert _codes(errors) == ["SL-V050"]


def test_parameter_mapping_quoted_source_period_resolves_as_one_field() -> None:
    graph = TypeGraph.from_datatypes([_record("QuotedRec", _var("'x.y'", "integer"))])
    expected = {fold_identifier("P"): _var("P", "integer")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("P", source="Root.'x.y'")],
        expected,
        build_scope(None, [_var("Root", "QuotedRec")]),
        graph,
        errors,
    )
    assert errors == []


def test_parameter_mapping_unknown_target_is_silent_when_formals_are_known() -> None:
    """A formal deleted from the definition leaves the mapping behind; it is inert."""
    graph = _graph()
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Missing")], {fold_identifier("Flag"): _var("Flag", "boolean")}, build_scope(None, []), graph, errors
    )
    assert errors == []


def test_parameter_mapping_stale_target_silences_its_source() -> None:
    """The source of an inert clause is not checked either."""
    graph = _graph()
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Removed", source="NoSuchVariable")],
        {fold_identifier("Flag"): _var("Flag", "boolean")},
        build_scope(None, []),
        graph,
        errors,
    )
    assert errors == []


def test_parameter_mapping_unresolved_source_is_reported() -> None:
    graph = _graph()
    expected = {fold_identifier("Flag"): _var("Flag", "boolean")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Flag", source="NoSuchVariable")],
        expected,
        build_scope(None, []),
        graph,
        errors,
    )
    assert _codes(errors) == ["SL-V019"]


def test_parameter_mapping_repeated_target_keeps_the_first_entry() -> None:
    """A later entry with the same target is inert but still reports duplicate structure."""
    graph = _graph()
    expected = {fold_identifier("Flag"): _var("Flag", "boolean")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Flag"), _mapping("Flag", source="NoSuchVariable")],
        expected,
        build_scope(None, []),
        graph,
        errors,
    )
    assert _codes(errors) == ["SL-V049"]


def test_parameter_mapping_sfc_accessor_source_resolves_in_module_scope() -> None:
    """A generated sequence variable resolves its record field in the owning module."""
    graph = _graph()
    expected = {fold_identifier("StateReset"): _var("StateReset", "boolean")}
    errors: list[Diagnostic] = []
    scope = build_scope(None, [_var("StateSequence", "SeqListAttributes")])
    check_parameter_mappings(
        [_mapping("StateReset", source="StateSequence.Reset")],
        expected,
        scope,
        graph,
        errors,
    )
    assert errors == []


def test_parameter_mapping_sfc_accessor_is_kind_restricted() -> None:
    """``.X`` belongs to a step, so a sequence root does not expose it."""
    graph = _graph()
    expected = {fold_identifier("StateReset"): _var("StateReset", "boolean")}
    errors: list[Diagnostic] = []
    scope = build_scope(None, [_var("StateSequence", "SeqListAttributes")])
    check_parameter_mappings(
        [_mapping("StateReset", source="StateSequence.X")],
        expected,
        scope,
        graph,
        errors,
    )
    assert _codes(errors) == ["SL-V019"]


def test_parameter_mapping_unknown_target_is_silent_when_formals_are_unknown() -> None:
    graph = _graph()
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("Flag")], None, build_scope(None, []), graph, errors)
    assert errors == []


def test_parameter_mapping_source_field_of_an_unmodelled_record_is_silent() -> None:
    """A declared record with no field table has an unknown shape, not an empty one."""
    graph = _graph()
    expected = {fold_identifier("Target"): _var("Target", "ComliMessage")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Target", source="Mess.Field")],
        expected,
        build_scope(None, [_var("Mess", "ComliMessage")]),
        graph,
        errors,
    )
    assert errors == []


def test_parameter_mapping_literal_matches_and_mismatches() -> None:
    graph = _graph()
    expected = {fold_identifier("Count"): _var("Count", "integer")}
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("Count", literal=3)], expected, build_scope(None, []), graph, errors)
    assert errors == []
    check_parameter_mappings([_mapping("Count", literal="text")], expected, build_scope(None, []), graph, errors)
    assert _codes(errors) == ["SL-V050"]


def test_parameter_mapping_invalid_duration_and_time_literals() -> None:
    graph = _graph()
    expected = {fold_identifier("Dur"): _var("Dur", "duration"), fold_identifier("Stamp"): _var("Stamp", "time")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Dur", literal="not-a-duration", is_duration=True)], expected, build_scope(None, []), graph, errors
    )
    check_parameter_mappings(
        [_mapping("Stamp", literal={"Time_Value": "bad"})], expected, build_scope(None, []), graph, errors
    )
    assert _codes(errors) == ["SL-V050", "SL-V050"]


def test_parameter_mapping_global_and_variable_sources_are_skipped() -> None:
    graph = _graph()
    expected = {fold_identifier("Count"): _var("Count", "integer")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Count", source="Rate", is_global=True)], expected, build_scope(None, []), graph, errors
    )
    check_parameter_mappings(
        [_mapping("Count", source="Rate")], expected, build_scope(None, [_var("Rate", "real")]), graph, errors
    )
    assert errors == []


def test_parameter_mapping_duration_literal_uses_is_duration() -> None:
    graph = _graph()
    expected = {fold_identifier("Dur"): _var("Dur", "duration")}
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Dur", literal="1h", is_duration=True)], expected, build_scope(None, []), graph, errors
    )
    assert errors == []


def test_type_graph_from_basepicture() -> None:
    bp = BasePicture(header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)))
    bp.datatype_defs = [_record("Rec", _var("Count", "integer"))]
    graph = TypeGraph.from_basepicture(bp)
    assert graph.has_record("Rec") is True


def test_suggest_datatype_name_exact_match_returns_none() -> None:
    assert suggest_datatype_name("integer", ["integer"]) is None
