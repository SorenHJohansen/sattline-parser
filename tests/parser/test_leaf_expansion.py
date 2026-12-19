"""Tests for reusable owner-aware leaf expansion and safe caching."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from sattline_parser.models.ast_model import DataType, ScalarDatatype, SourceSpan, Variable
from sattline_parser.models.identifiers import parse_identifier_segments
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.semantics import (
    LEAF_EXPANSION_CACHE_LIMIT,
    LeafExpansionIssue,
    LeafIssueKind,
    LeafOrder,
    LeafPath,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    expand_leaf_paths,
)
from sattline_parser.validation.leaf_expansion import LeafExpansionOptions, expand_leaf_paths_for_key
from sattline_parser.validation.mapping_storage import BindingReason, _walk_type_fields
from sattline_parser.validation.type_graph import TypeGraph, canonical_record_graph_core, record_graph_from_core


def _var(
    name: str,
    datatype: ScalarDatatype | str,
    *,
    state: bool | None = False,
    const: bool | None = False,
    opsave: bool | None = False,
    global_var: bool | None = False,
    attribute_order: tuple[str, ...] = (),
) -> Variable:
    return Variable(
        name=name,
        datatype=datatype,
        state=state,
        const=const,
        opsave=opsave,
        global_var=global_var,
        attribute_order=attribute_order,
    )


def _record(
    name: str,
    *fields: Variable,
    origin_file: str | None = None,
    origin_lib: str | None = None,
    span: SourceSpan | None = None,
) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=list(fields),
        origin_file=origin_file,
        origin_lib=origin_lib,
        declaration_span=span,
    )


def test_mapping_walker_and_public_leaf_expansion_share_shape_classification() -> None:
    inner = _record("Inner", _var("Value", "integer"))
    outer = _record("Outer", _var("Child", "Inner"))
    duplicate_a = _record("Dup", _var("A", "integer"))
    duplicate_b = _record("Dup", _var("B", "real"))
    loop = _record("Loop", _var("Next", "Loop"))
    core = TypeGraph.from_datatypes([inner, outer, duplicate_a, duplicate_b, loop])
    graph = record_graph_from_core(core)

    walked, failure = _walk_type_fields(
        "Outer", False, False, "Outer", parse_identifier_segments("Child.Value"), None, core
    )
    assert failure is None and walked is not None
    assert walked.datatype is ScalarDatatype.INTEGER
    assert expand_leaf_paths(graph, "Outer").paths == (("Child", "Value"),)

    _, unknown_field = _walk_type_fields(
        "Outer", False, False, "Outer", parse_identifier_segments("Missing"), None, core
    )
    assert unknown_field is BindingReason.FIELD_UNKNOWN
    assert graph.lookup_field("Outer", "Missing").reason is OutcomeReason.UNKNOWN_FIELD

    walked_fieldless, fieldless_failure = _walk_type_fields("ArrayObject", False, False, "ArrayData", (), None, core)
    assert fieldless_failure is None and walked_fieldless is not None
    assert walked_fieldless.datatype == "ArrayObject"
    array_resolution = graph.lookup_record("ArrayObject")
    assert array_resolution.record is not None
    assert array_resolution.record.shape.fieldless
    assert graph.lookup_field("ArrayObject", "Any").reason is OutcomeReason.UNKNOWN_FIELD

    _, fieldless_field = _walk_type_fields(
        "ArrayObject", False, False, "ArrayData", parse_identifier_segments("Any"), None, core
    )
    assert fieldless_field is BindingReason.FIELD_UNKNOWN

    _, opaque_failure = _walk_type_fields("tObject", False, False, "Ref", parse_identifier_segments("Any"), None, core)
    assert opaque_failure is BindingReason.FIELD_UNRESOLVED
    assert graph.lookup_field("tObject", "Any").reason is OutcomeReason.UNPROVEN_SHAPE
    assert [issue.kind for issue in expand_leaf_paths(graph, "tObject").issues] == [LeafIssueKind.OPAQUE_TYPE]

    _, ambiguous_failure = _walk_type_fields("Dup", False, False, "Data", parse_identifier_segments("A"), None, core)
    assert ambiguous_failure is BindingReason.FIELD_UNRESOLVED
    assert graph.lookup_record("Dup").kind is OutcomeKind.AMBIGUOUS
    assert [issue.kind for issue in expand_leaf_paths(graph, "Dup").issues] == [LeafIssueKind.AMBIGUOUS_RECORD]

    _, unknown_failure = _walk_type_fields(
        "MissingType", False, False, "Data", parse_identifier_segments("Any"), None, core
    )
    assert unknown_failure is BindingReason.FIELD_UNRESOLVED
    assert [issue.kind for issue in expand_leaf_paths(graph, "MissingType").issues] == [LeafIssueKind.UNKNOWN_RECORD]

    cyclic_walk, cyclic_failure = _walk_type_fields(
        "Loop", False, False, "Loop", parse_identifier_segments("Next"), None, core
    )
    assert cyclic_failure is None and cyclic_walk is not None
    assert cyclic_walk.datatype == "Loop"
    assert [issue.kind for issue in expand_leaf_paths(graph, "Loop").issues] == [LeafIssueKind.CYCLE]


def test_source_order_expansion_preserves_modifiers_and_declarations() -> None:
    value = _var("Value", "integer", state=True, opsave=True, attribute_order=("state", "opsave"))
    flag = _var("Flag", "boolean", const=True)
    leaf = _record("Leaf", value, flag)
    count = _var("Count", "real")
    graph = RecordGraph.from_datatypes([leaf, _record("Outer", _var("Child", "Leaf"), count)])

    expansion = expand_leaf_paths(graph, "Outer")
    assert expansion.has_issues is False
    assert expansion.issues == ()
    assert expansion.paths == (("Child", "Value"), ("Child", "Flag"), ("Count",))
    assert [leaf.datatype for leaf in expansion.leaves] == [
        ScalarDatatype.INTEGER,
        ScalarDatatype.BOOLEAN,
        ScalarDatatype.REAL,
    ]
    assert expansion.leaves[0].datatype_text == "integer"
    assert expansion.leaves[0].modifiers == ("state", "opsave")
    assert expansion.leaves[0].const is False
    assert expansion.leaves[0].state is True
    assert expansion.leaves[0].declaration is value
    assert expansion.leaves[0].terminal is False
    assert expansion.leaves[0].owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert expansion.leaves[1].modifiers == ("const",)
    assert expansion.leaves[1].const is True
    assert expansion.leaves[2].modifiers == ()
    assert expansion.leaves[2].declaration is count


def test_legacy_order_and_terminal_paths_match_the_legacy_helper() -> None:
    leaf = _record("Leaf", _var("Value", "integer"), _var("Flag", "boolean"))
    graph = RecordGraph.from_datatypes([leaf, _record("Outer", _var("Child", "Leaf"), _var("Count", "real"))])
    core = canonical_record_graph_core(graph)

    legacy = expand_leaf_paths(graph, "Outer", order=LeafOrder.LEGACY)
    assert legacy.paths == (("Count",), ("Child", "Value"), ("Child", "Flag"))
    assert list(core.iter_leaf_field_paths("Outer")) == list(legacy.paths)
    assert list(core.iter_leaf_field_paths("integer")) == [()]

    empty_graph = RecordGraph.from_datatypes(
        [
            _record("Empty"),
            _record("CycleA", _var("Next", "CycleB")),
            _record("CycleB", _var("Next", "CycleA")),
        ]
    )
    empty_core = canonical_record_graph_core(empty_graph)
    assert list(empty_core.iter_leaf_field_paths("Empty")) == [()]
    assert list(empty_core.iter_leaf_field_paths("Unknown")) == [()]
    assert list(empty_core.iter_leaf_field_paths("ArrayObject")) == [()]
    assert list(empty_core.iter_leaf_field_paths("tObject")) == [()]
    assert list(empty_core.iter_leaf_field_paths("ComliMessage")) == [()]
    assert list(empty_core.iter_leaf_field_paths("CycleA")) == [("Next", "Next")]
    assert list(empty_core.iter_all_addressable_paths(_var("Root", "CycleA"))) == [("Next", "Next")]


def test_all_issue_kinds_report_owner_path_and_cause() -> None:
    duplicate_a = _record("Dup", _var("X", "integer"))
    duplicate_b = _record("Dup", _var("Y", "integer"))
    loop = _record("Loop", _var("Next", "Loop"))
    root = _record(
        "Root",
        _var("Unknown", "MissingRec"),
        _var("Opaque", "tObject"),
        _var("Untrans", "ComliMessage"),
        _var("Ambiguous", "Dup"),
        _var("Cycle", "Loop"),
    )
    graph = RecordGraph.from_datatypes([root, loop, duplicate_a, duplicate_b])

    expansion = expand_leaf_paths(graph, "Root")
    assert expansion.leaves == ()
    assert [issue.kind for issue in expansion.issues] == [
        LeafIssueKind.UNKNOWN_RECORD,
        LeafIssueKind.OPAQUE_TYPE,
        LeafIssueKind.UNPROVEN_SHAPE,
        LeafIssueKind.AMBIGUOUS_RECORD,
        LeafIssueKind.CYCLE,
    ]
    unknown, opaque, unproven, ambiguous, cycle = expansion.issues
    assert unknown.path == ("Unknown",)
    assert unknown.record == "MissingRec"
    assert unknown.cause is OutcomeReason.UNKNOWN_DATATYPE
    assert unknown.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert opaque.path == ("Opaque",)
    assert opaque.record == "tObject"
    assert opaque.cause is OutcomeReason.UNPROVEN_SHAPE
    assert opaque.owner == RecordOwner(kind=RecordOwnerKind.BUILTIN)
    assert unproven.path == ("Untrans",)
    assert unproven.record == "ComliMessage"
    assert unproven.cause is OutcomeReason.UNMODELED_RECORD
    assert ambiguous.path == ("Ambiguous",)
    assert ambiguous.record == "Dup"
    assert ambiguous.cause is OutcomeReason.AMBIGUOUS_CANDIDATES
    assert ambiguous.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert len(ambiguous.candidates) == 2
    assert cycle.path == ("Cycle", "Next")
    assert cycle.record == "Loop"
    assert cycle.cause is OutcomeReason.RECORD_CYCLE
    assert cycle.detail == "record cycle through 'Loop'"
    assert all(issue.detail for issue in expansion.issues)

    unknown_field = expand_leaf_paths(graph, "Root", field_path=("MissingField",))
    assert len(unknown_field.issues) == 1
    issue = unknown_field.issues[0]
    assert issue.kind is LeafIssueKind.UNKNOWN_FIELD
    assert issue.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)
    assert issue.path == ("MissingField",)
    assert issue.field == "MissingField"
    assert issue.record == "Root"
    assert issue.cause is OutcomeReason.UNKNOWN_FIELD
    assert issue.detail is not None and "unknown field" in issue.detail

    nested_missing = expand_leaf_paths(graph, "Root", field_path=("Cycle", "Missing"))
    assert [item.kind for item in nested_missing.issues] == [LeafIssueKind.UNKNOWN_FIELD]
    assert nested_missing.issues[0].path == ("Cycle", "Missing")
    assert nested_missing.issues[0].record == "Loop"


def test_issue_order_is_deterministic_for_source_and_legacy_traversal() -> None:
    mid = _record("Mid", _var("Bad", "MissingMid"))
    root = _record("Root", _var("First", "Mid"), _var("Second", "MissingSecond"))
    graph = RecordGraph.from_datatypes([mid, root])

    seen: list[tuple[LeafIssueKind, tuple[str, ...]]] = []

    def record(issue: LeafExpansionIssue) -> None:
        seen.append((issue.kind, issue.path))

    source = expand_leaf_paths(graph, "Root", on_issue=record)
    assert seen == [
        (LeafIssueKind.UNKNOWN_RECORD, ("First", "Bad")),
        (LeafIssueKind.UNKNOWN_RECORD, ("Second",)),
    ]
    assert [(issue.kind, issue.path) for issue in source.issues] == seen

    legacy_seen: list[tuple[LeafIssueKind, tuple[str, ...]]] = []

    def record_legacy(issue: LeafExpansionIssue) -> None:
        legacy_seen.append((issue.kind, issue.path))

    legacy = expand_leaf_paths(graph, "Root", order=LeafOrder.LEGACY, on_issue=record_legacy)
    assert legacy_seen == [
        (LeafIssueKind.UNKNOWN_RECORD, ("Second",)),
        (LeafIssueKind.UNKNOWN_RECORD, ("First", "Bad")),
    ]
    assert legacy.paths == ()


def test_cached_callbacks_replay_the_same_issues() -> None:
    root = _record("Root", _var("First", "MissingOne"), _var("Second", "MissingTwo"))
    graph = RecordGraph.from_datatypes([root])
    first: list[LeafExpansionIssue] = []
    second: list[LeafExpansionIssue] = []

    one = expand_leaf_paths(graph, "Root", on_issue=first.append)
    two = expand_leaf_paths(graph, "Root", on_issue=second.append)
    assert one is two
    assert first == second == list(one.issues)
    assert len(canonical_record_graph_core(graph)._leaf_cache) == 1


def test_cache_key_includes_owner_root_and_options_and_replays_per_key() -> None:
    local = _record("LocalRec", _var("A", "integer"), origin_file="LibA.s", origin_lib="LibA")
    dependency = _record("LocalRec", _var("B", "real"), origin_file="LibB.s", origin_lib="LibB")
    graph = RecordGraph.from_datatypes([local], fallback=[dependency])
    owner_a = RecordOwner(unit="LibA.s", library="LibA")
    owner_b = RecordOwner(unit="LibB.s", library="LibB", kind=RecordOwnerKind.DEPENDENCY)

    result_a = expand_leaf_paths(graph, "LocalRec", owner=owner_a)
    result_b = expand_leaf_paths(graph, "LocalRec", owner=owner_b)
    assert result_a.paths == (("A",),)
    assert result_b.paths == (("B",),)
    assert result_a is not result_b
    assert len(canonical_record_graph_core(graph)._leaf_cache) == 2

    source_order = expand_leaf_paths(graph, "RootOrder", order=LeafOrder.SOURCE)
    legacy_order = expand_leaf_paths(graph, "RootOrder", order=LeafOrder.LEGACY)
    assert source_order is not legacy_order
    with_depth = expand_leaf_paths(graph, "LocalRec", owner=owner_a, max_depth=1)
    with_field_path = expand_leaf_paths(graph, "LocalRec", owner=owner_a, field_path=("A",))
    assert with_depth is not result_a
    assert with_field_path is not result_a
    assert len(canonical_record_graph_core(graph)._leaf_cache) == 6


def test_replaced_graph_and_context_graph_do_not_reuse_cache_entries() -> None:
    graph_a = RecordGraph.from_datatypes([_record("Rec", _var("A", "integer"))])
    graph_b = RecordGraph.from_datatypes([_record("Rec", _var("B", "boolean"))])
    assert expand_leaf_paths(graph_a, "Rec").paths == (("A",),)
    assert canonical_record_graph_core(graph_b)._leaf_cache == {}
    assert expand_leaf_paths(graph_b, "Rec").paths == (("B",),)

    core = canonical_record_graph_core(graph_a)
    expanded = expand_leaf_paths_for_key(core, "Rec", owner_key=None)
    assert expanded.paths == (("A",),)
    context = core.with_context_owners((("unit", "caller", None),))
    assert context.graph_token is not core.graph_token
    assert context.leaf_cache_get("missing") is None
    context_expansion = expand_leaf_paths_for_key(context, "Rec", owner_key=None)
    assert context_expansion.paths == (("A",),)
    assert context is not core


def test_leaf_cache_is_bounded_and_touches_recent_entries() -> None:
    graph = RecordGraph.from_datatypes([_record("Rec", _var("A", "integer"))])
    core = canonical_record_graph_core(graph)
    for index in range(LEAF_EXPANSION_CACHE_LIMIT + 1):
        expand_leaf_paths(graph, f"Missing{index}")
    assert len(core._leaf_cache) == LEAF_EXPANSION_CACHE_LIMIT
    expand_leaf_paths(graph, "Missing1")
    expand_leaf_paths(graph, "Missing2")
    assert len(core._leaf_cache) == LEAF_EXPANSION_CACHE_LIMIT
    assert expand_leaf_paths(graph, "Rec").paths == (("A",),)


def test_field_path_expansion_resolves_prefix_and_subtree() -> None:
    value = _var("Value", "integer", state=True, opsave=True, attribute_order=("state", "opsave"))
    child_field = _var("Child", "Child", const=True, state=True)
    child = _record("Child", value, _var("Flag", "boolean"))
    root = _record("Root", child_field, _var("Count", "real"))
    graph = RecordGraph.from_datatypes([child, root])

    subtree = expand_leaf_paths(graph, "root", field_path=("child",))
    assert subtree.paths == (("Child", "Value"), ("Child", "Flag"))
    assert subtree.leaves[0].modifiers == ("const", "state", "opsave")
    assert subtree.leaves[0].const is True
    assert subtree.leaves[0].state is True
    assert subtree.leaves[1].modifiers == ("const", "state")
    assert subtree.leaves[1].state is False

    scalar = expand_leaf_paths(graph, "Root", field_path=("child", "value"))
    assert scalar.paths == (("Child", "Value"),)
    assert scalar.leaves[0].declaration is value
    assert scalar.leaves[0].datatype is ScalarDatatype.INTEGER
    assert scalar.issues == ()


def test_field_path_reports_scalar_unknown_opaque_unproven_ambiguous_and_cycle() -> None:
    duplicate_a = _record("Dup", _var("X", "integer"))
    duplicate_b = _record("Dup", _var("Y", "integer"))
    loop = _record("Loop", _var("Next", "Loop"))
    root = _record("Root", _var("Child", "Loop"))
    graph = RecordGraph.from_datatypes([root, loop, duplicate_a, duplicate_b])

    scalar = expand_leaf_paths(graph, ScalarDatatype.INTEGER, field_path=("Field",))
    assert len(scalar.issues) == 1
    scalar_issue = scalar.issues[0]
    assert scalar_issue.kind is LeafIssueKind.UNKNOWN_FIELD
    assert scalar_issue.path == ("Field",)
    assert scalar_issue.field == "Field"
    assert scalar_issue.owner == RecordOwner(kind=RecordOwnerKind.LOCAL)

    unknown = expand_leaf_paths(graph, "NoSuch", field_path=("Field",))
    assert [issue.kind for issue in unknown.issues] == [LeafIssueKind.UNKNOWN_RECORD]
    assert unknown.issues[0].path == ()
    assert unknown.issues[0].record == "NoSuch"

    opaque = expand_leaf_paths(graph, "tObject", field_path=("Field",))
    assert [issue.kind for issue in opaque.issues] == [LeafIssueKind.OPAQUE_TYPE]
    assert opaque.issues[0].path == ()
    assert opaque.issues[0].record == "tObject"

    untranscribed = expand_leaf_paths(graph, "ByteRecord", field_path=("Field",))
    assert [issue.kind for issue in untranscribed.issues] == [LeafIssueKind.UNPROVEN_SHAPE]
    assert untranscribed.issues[0].record == "ByteRecord"

    ambiguous = expand_leaf_paths(graph, "Dup", field_path=("X",))
    assert [issue.kind for issue in ambiguous.issues] == [LeafIssueKind.AMBIGUOUS_RECORD]
    assert len(ambiguous.issues[0].candidates) == 2

    cycle = expand_leaf_paths(graph, "Loop", field_path=("Next", "Next"))
    assert [issue.kind for issue in cycle.issues] == [LeafIssueKind.CYCLE]
    assert cycle.issues[0].path == ("Next",)


def test_max_depth_reports_budget_issue_and_rejects_negative_depth() -> None:
    child = _record("Child", _var("Value", "integer"))
    root = _record("Root", _var("Child", "Child"))
    graph = RecordGraph.from_datatypes([child, root])

    limited = expand_leaf_paths(graph, "Root", max_depth=0)
    assert limited.leaves == ()
    assert [issue.kind for issue in limited.issues] == [LeafIssueKind.UNPROVEN_SHAPE]
    assert limited.issues[0].cause is OutcomeReason.BUDGET_LIMIT
    assert limited.issues[0].path == ("Child",)

    prefix_limited = expand_leaf_paths(graph, "Root", field_path=("Child", "Value"), max_depth=0)
    assert [issue.kind for issue in prefix_limited.issues] == [LeafIssueKind.UNPROVEN_SHAPE]
    assert prefix_limited.issues[0].cause is OutcomeReason.BUDGET_LIMIT
    assert prefix_limited.issues[0].path == ("Child",)

    with pytest.raises(ValueError, match="non-negative"):
        LeafExpansionOptions(max_depth=-1)


def test_internal_terminal_leaf_branches_and_root_scalar_variants() -> None:
    child = _record("Child", _var("Value", "integer"))
    root = _record("Root", _var("Child", "Child"))
    empty = _record("Empty")
    unknown_graph = RecordGraph.from_datatypes([child, root, empty])
    core = canonical_record_graph_core(unknown_graph)

    scalar = expand_leaf_paths(unknown_graph, ScalarDatatype.INTEGER)
    assert scalar.paths == ((),)
    assert scalar.leaves[0].datatype is ScalarDatatype.INTEGER
    scalar_name = expand_leaf_paths(unknown_graph, "integer")
    assert scalar_name.paths == ((),)
    assert scalar_name.leaves[0].terminal is False

    terminal = expand_leaf_paths_for_key(
        core,
        "Root",
        owner_key=None,
        options=LeafExpansionOptions(max_depth=0, emit_terminal_paths=True),
    )
    assert terminal.leaves[0].path == ("Child",)
    assert terminal.leaves[0].terminal is True

    unknown = expand_leaf_paths_for_key(
        core,
        "Missing",
        owner_key=None,
        options=LeafExpansionOptions(emit_terminal_paths=True),
    )
    assert unknown.leaves[0].path == ()
    assert unknown.leaves[0].terminal is True

    opaque = expand_leaf_paths_for_key(
        core,
        "tObject",
        owner_key=None,
        options=LeafExpansionOptions(emit_terminal_paths=True),
    )
    assert opaque.leaves[0].terminal is True

    empty_expansion = expand_leaf_paths_for_key(
        core,
        "Empty",
        owner_key=None,
        options=LeafExpansionOptions(emit_terminal_paths=True),
    )
    assert empty_expansion.leaves[0].path == ()
    assert empty_expansion.leaves[0].terminal is True

    loop = _record("Loop", _var("Next", "Loop"))
    cycle_graph = canonical_record_graph_core(RecordGraph.from_datatypes([loop]))
    cycle = expand_leaf_paths_for_key(
        cycle_graph,
        "Loop",
        owner_key=None,
        options=LeafExpansionOptions(emit_terminal_paths=True),
    )
    assert cycle.leaves[0].path == ("Next",)
    assert cycle.leaves[0].terminal is True


def test_leaf_helpers_cover_scalar_record_and_option_branches() -> None:
    tree = _record("Tree", _var("Value", "integer"))
    graph = RecordGraph.from_datatypes([tree])
    expansion = expand_leaf_paths(graph, "Tree")
    assert expansion.leaves[0].datatype_text == "integer"
    literal = _var("Text", "string")

    string_leaf = LeafPath(path=("Text",), datatype="TextRecord")
    assert string_leaf.datatype_text == "TextRecord"
    assert LeafPath(path=(), datatype=ScalarDatatype.STRING).datatype_text == "string"
    assert literal.state is False

    def record_issue(issue: LeafExpansionIssue) -> None:
        del issue

    callback: Callable[[LeafExpansionIssue], None] = record_issue
    assert expand_leaf_paths(graph, "Tree", on_issue=callback).paths == (("Value",),)


def test_owner_and_root_variants_produce_distinct_cache_entries() -> None:
    inner_a = _record("Inner", _var("A", "integer"), origin_file="A.s", origin_lib="A")
    inner_b = _record("Inner", _var("B", "real"), origin_file="B.s", origin_lib="B")
    graph = RecordGraph.from_datatypes([inner_a], fallback=[inner_b])
    owner_a = RecordOwner(unit="A.s", library="A")
    owner_b = RecordOwner(unit="B.s", library="B", kind=RecordOwnerKind.DEPENDENCY)
    a = expand_leaf_paths(graph, "Inner", owner=owner_a)
    b = expand_leaf_paths(graph, "Inner", owner=owner_b)
    assert a.paths == (("A",),)
    assert b.paths == (("B",),)
    assert a is not b
    assert expand_leaf_paths(graph, "Inner", unit="A.s", library="A") is a
    assert canonical_record_graph_core(graph)._leaf_cache
