"""Policy-free project fact query projections and selectors."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from sattline_parser import parse_source_file, parse_source_text
from sattline_parser._json_types import JsonObject, JsonValue, require_json_list, require_json_object
from sattline_parser.outcomes import OutcomeKind
from sattline_parser.project import (
    FACT_FAMILIES,
    CallKind,
    FactFamily,
    FactQueryError,
    FactQueryResult,
    FactRow,
    ProjectIndex,
    ReferenceOrigin,
    ResolvedCall,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
    StorageExpansion,
    query_facts,
)
from sattline_parser.project import facts as facts_module

from .._typing_support import invalid_value

_MAIN_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   RecA = RECORD DateCode_ 1
      Value: real OpSave;
   ENDDEF (*RecA*);
   RecB = RECORD DateCode_ 2
      BVal: real;
      Count: integer;
   ENDDEF (*RecB*);
TYPEDEFINITIONS
   Reader = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Data: AnyType;
      TagIn: IdentString;
      Number: integer;
   LOCALVARIABLES
      Chan: JChannelType;
      Stamp: Time;
      LocalStatus: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Reader COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      WriteJournalEntry(Chan, TagIn, Stamp, Data, 0, LocalStatus);
      LocalStatus = Abs(Number);
   ENDDEF (*Reader*);
LOCALVARIABLES
   A: RecA;
   B: RecB;
   Other: RecA;
   SpeedRef: real := 50.0;
   Status: integer := 0;
   EventObj: tObject;
   Lonely: tObject;
   EventState: integer := 0;
   Monitored: boolean := False;
   OldMonitored: boolean := False;
   EventText: string := "";
   EventTime: Time;
   Obj: tObject;
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (
      Data => A,
      TagIn => "TAG_A",
      Number => Status);
   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (
      Data => B,
      TagIn => "TAG_B",
      Number => 7);
   NoSource Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Reader (
      Data => MissingVar,
      TagIn => "TAG_C",
      Number => 1);
   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   SpeedRef = Abs(SpeedRef);
   SpeedRef = Abs(SpeedRef + 1.0);
   Mystery(SpeedRef);
   DefineEventCondition(EventObj, "MainEvent", EventState, 1, 10, EventText, 1, 5, 1, EventTime, Monitored, OldMonitored, Status);
   TriggerEvent("MainEvent", 1, 10, EventText, 1, 1, EventTime, 1, True, Status);
   EventConditionChange(EventObj, Status);
   EventConditionChange(Lonely, Status);
   Abs(42);
ENDDEF (*BasePicture*);
"""

_OTHER_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Other"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Value: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   Value = Abs(Value);
ENDDEF (*BasePicture*);
"""

_COMMON_KEYS = {
    "family",
    "kind",
    "owner",
    "program",
    "library",
    "source",
    "file",
    "span",
    "line",
    "column",
    "outcome",
}


def _program(name: str, source: str) -> SattLineProgram:
    return SattLineProgram(name=name, code=parse_source_text(source, log_failures=False))


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {
            "Main": _program("Main", _MAIN_SOURCE),
            "Other": _program("Other", _OTHER_SOURCE),
        }
    )


def _semantic_project() -> SattLineProject:
    fixture = Path(__file__).parents[1] / "fixtures" / "semantic" / "journal_event_facts.s"
    return SattLineProject.from_programs(
        {
            "SemanticFactsProbe": SattLineProgram(
                name="SemanticFactsProbe",
                code=parse_source_file(fixture),
            )
        }
    )


def _kinds(result: FactQueryResult) -> set[str]:
    return {row.kind for row in result}


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def _text(value: object) -> str:
    assert isinstance(value, str)
    return value


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _json_rows(result: FactQueryResult) -> list[JsonObject]:
    return [_obj(row.to_json()) for row in result.rows]


def _outcome(row: JsonObject) -> JsonObject:
    return _obj(row["outcome"])


def _argument(row: JsonObject, index: int) -> JsonObject:
    return _obj(_list(row["argument_facts"])[index])


def _arguments(row: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in _list(row["argument_facts"])]


def _row_with(rows: Sequence[JsonObject], **expected: object) -> JsonObject:
    for row in rows:
        if all(row.get(key) == value for key, value in expected.items()):
            return row
    raise AssertionError(f"no row matched {expected!r}")


def test_families_export_and_every_row_has_common_fields() -> None:
    assert FACT_FAMILIES == (
        "storage-inventory",
        "semantic-facts",
        "journal-facts",
        "event-facts",
        "call-arguments",
        "parameter-bindings",
    )
    assert {family.value for family in FactFamily} == set(FACT_FAMILIES)
    project = _project()
    for family in FACT_FAMILIES:
        result = query_facts(project, family)
        assert isinstance(result, FactQueryResult)
        assert result.family is FactFamily(family)
        assert result.count == len(result.rows)
        assert len(result) == result.count
        assert tuple(result) == result.rows
        assert result.budget_exhausted is False
        for row in result.rows:
            assert isinstance(row, FactRow)
            payload = _obj(row.to_json())
            assert set(payload) >= _COMMON_KEYS
            assert payload["family"] == family
            assert "severity" not in payload
            assert "rule" not in payload
            assert "finding" not in payload
            if payload["owner"] is not None:
                assert payload["owner"] in {"MAIN", "OTHER"}
                assert payload["program"] in {"Main", "Other"}
                assert payload["library"] is None
                assert payload["source"] == payload["program"]
                assert payload["file"] == payload["program"]
            outcome = payload["outcome"]
            assert outcome is None or isinstance(outcome, dict)
            if isinstance(outcome, dict):
                assert "severity" not in outcome
                assert "rule" not in outcome
                assert "finding" not in outcome
    serialized = query_facts(project, "storage-inventory").to_json()
    assert serialized["family"] == "storage-inventory"
    assert serialized["count"] == len(query_facts(project, "storage-inventory").rows)


def test_index_input_and_unit_scope_resolve_aliases() -> None:
    project = _project()
    index = project.index
    assert isinstance(index, ProjectIndex)
    project_rows = query_facts(project, "storage-inventory").rows
    index_rows = query_facts(index, "storage-inventory").rows
    assert project_rows == index_rows
    scoped = query_facts(project, "storage-inventory", unit="Main")
    assert scoped.rows
    assert {row.owner for row in scoped.rows} == {"MAIN"}
    index_scoped = query_facts(index, "storage-inventory", unit="main")
    assert index_scoped == scoped
    index_by_owner = query_facts(index, "storage-inventory", unit="MAIN")
    assert index_by_owner == scoped
    other = query_facts(project, "storage-inventory", unit="Other")
    assert {row.program for row in other.rows} == {"Other"}
    assert query_facts(project, "storage-inventory", unit="Main").rows != other.rows


def test_storage_inventory_covers_instances_locations_unresolved_aliases_and_modifiers() -> None:
    project = _project()
    result = query_facts(project, "storage-inventory")
    rows = _json_rows(result)
    assert _kinds(result) == {"instances", "locations", "unresolved"}

    first = _row_with(rows, kind="instances", display_path="Main.First")
    assert first["instance_kind"] == "module_type"
    assert first["moduletype_name"] == "Reader"
    assert "status" not in first
    assert "unresolved_reason" not in first
    assert first["path"] == ["Main", "First"]
    assert _outcome(first)["kind"] == "resolved"
    assert first["parameter_bindings"]

    broken = _row_with(rows, kind="instances", display_path="Main.Broken")
    assert broken["instance_kind"] == "module_type"
    assert "status" not in broken
    assert "unresolved_reason" not in broken
    assert _outcome(broken)["kind"] == "unresolved"
    assert _outcome(broken)["reason"] == "unknown_module_type"

    location = _row_with(rows, kind="locations", display_path="Main.A.Value")
    assert location["datatype"] == "real"
    assert location["modifiers"] == ["opsave"]
    assert location["opsave"] is True
    assert location["alias_paths"] == [["Main", "First", "Data", "Value"]]
    assert location["aliases"] == ["Main.First.Data.Value"]
    assert _list(location["all_paths"])[0] == ["Main", "A", "Value"]
    assert _obj(location["storage"])["owner"] == "MAIN"
    assert location["qualified_path"] == ["Main", "A", "Value"]
    assert _outcome(location)["kind"] == "resolved"
    assert _obj(_outcome(location)["source_storage"])["owner"] == "MAIN"
    assert _obj(_list(_outcome(location)["alias_chain"])[0])["target"] == "Main.First.Data.Value"
    assert isinstance(location["line"], int)

    unresolved = _row_with(rows, kind="unresolved", display_path="Main.Broken")
    assert unresolved["gap_kind"] == "module-instance"
    assert "fact_kind" not in unresolved
    assert "unresolved_kind" not in unresolved
    assert "reason" not in unresolved
    assert unresolved["budget_limit"] is False
    assert _outcome(unresolved)["kind"] == "unresolved"
    assert _outcome(unresolved)["reason"] == "unknown_module_type"

    unproven = _row_with(rows, kind="unresolved", display_path="Main.Obj")
    assert "reason" not in unproven
    assert _outcome(unproven)["kind"] == "unproven"
    assert _outcome(unproven)["reason"] == "unmodeled_record"


def test_storage_inventory_budget_limit_facts() -> None:
    project = _project()
    limited = query_facts(
        project,
        "storage-inventory",
        unit="Main",
        budget=StorageBudget(max_instances=1),
    )
    assert limited.budget_exhausted is True
    limit_rows = [row for row in limited.rows if row.to_json().get("budget_limit") is True]
    assert limit_rows
    payload = _obj(limit_rows[0].to_json())
    assert payload["kind"] == "unresolved"
    assert payload["gap_kind"] == "instances"
    assert "reason" not in payload
    assert _outcome(payload)["kind"] == "unresolved"
    assert _outcome(payload)["reason"] == "budget_limit"

    location_limited = query_facts(project, "storage-inventory", budget=StorageBudget(max_locations=1))
    assert location_limited.budget_exhausted is True
    location_limit = [row for row in location_limited.rows if row.to_json().get("gap_kind") == "locations"]
    assert location_limit
    assert location_limit[0].outcome is not None
    assert location_limit[0].outcome.reason.value == "budget_limit"


def test_storage_inventory_selectors_and_empty_filters() -> None:
    project = _project()
    by_name = query_facts(project, "storage-inventory", name="value")
    assert by_name.rows
    assert all(row.to_json()["name"] == "Value" for row in by_name.rows)

    by_module = query_facts(project, "storage-inventory", module="Main/First")
    assert by_module.rows
    assert all(
        "First" in _list(_obj(row.to_json())["path"]) or row.to_json()["kind"] == "locations" for row in by_module.rows
    )

    by_instance = query_facts(project, "storage-inventory", instance="Main/First")
    assert by_instance.rows
    assert any(row.to_json().get("kind") == "locations" for row in by_instance.rows)
    assert query_facts(project, "storage-inventory", instance=("Main", "First")).rows == by_instance.rows

    unresolved = query_facts(project, "storage-inventory", unresolved_only=True)
    assert unresolved.rows
    assert all(row.outcome is not None and row.outcome.kind is not OutcomeKind.RESOLVED for row in unresolved.rows)
    limited = query_facts(project, "storage-inventory", limit=2)
    assert len(limited.rows) == 2
    assert query_facts(project, "storage-inventory", name="NoSuchName").rows == ()
    with pytest.raises(FactQueryError, match="not in the loaded graph"):
        query_facts(project, "storage-inventory", module="Main/NoSuchModule")


def test_parameter_bindings_formal_unresolved_only_and_shared_outcomes() -> None:
    project = _project()
    result = query_facts(project, "parameter-bindings")
    rows = _json_rows(result)
    assert _kinds(result) == {"bindings"}
    assert len(rows) == 9
    data = _row_with(rows, instance_path=["Main", "First"], formal_name="Data")
    assert data["display_path"] == "Main.First"
    assert data["program"] == "Main"
    assert data["owner"] == "MAIN"
    assert data["source"] == "Main"
    assert data["file"] == "Main"
    assert data["formal_datatype"] == "AnyType"
    assert data["source_kind"] == "variable"
    assert data["source_text"] == "A"
    assert data["source_datatype"] == "RecA"
    assert "status" not in data
    assert "reason" not in data
    assert "unresolved_reason" not in data
    assert "resolved" not in data
    assert _obj(data["source_storage"])["owner"] == "MAIN"
    assert _outcome(data)["kind"] == "inherited"
    assert _obj(_outcome(data)["inherited_from"])["owner"] == "MAIN"

    literal = _row_with(rows, instance_path=["Main", "First"], formal_name="TagIn")
    assert literal["literal_value"] == "TAG_A"
    assert _outcome(literal)["kind"] == "resolved"

    unresolved = _row_with(rows, instance_path=["Main", "NoSource"], formal_name="Data")
    assert "status" not in unresolved
    assert "reason" not in unresolved
    assert "unresolved_reason" not in unresolved
    assert "resolved" not in unresolved
    assert _outcome(unresolved)["kind"] == "unresolved"
    assert _outcome(unresolved)["reason"] == "source_unresolved"

    by_formal = query_facts(project, "parameter-bindings", formal="data")
    assert [row.to_json()["instance_path"] for row in by_formal.rows] == [
        ["Main", "First"],
        ["Main", "Second"],
        ["Main", "NoSource"],
    ]
    by_name = query_facts(project, "parameter-bindings", name="TagIn")
    assert len(by_name.rows) == 3
    by_module = query_facts(project, "parameter-bindings", module="Main/Second")
    assert by_module.rows
    assert all(row.to_json()["instance_path"] == ["Main", "Second"] for row in by_module.rows)
    by_instance = query_facts(project, "parameter-bindings", instance="Main/NoSource")
    assert {row.to_json()["formal_name"] for row in by_instance.rows} == {"Data", "TagIn", "Number"}
    unresolved_only = query_facts(project, "parameter-bindings", unresolved_only=True)
    assert [row.to_json()["formal_name"] for row in unresolved_only.rows] == ["Data"]
    assert query_facts(project, "parameter-bindings", formal="Data", unresolved_only=True).count == 1
    assert query_facts(project, "parameter-bindings", limit=1).count == 1
    assert query_facts(project, "parameter-bindings", formal="Data", name="TagIn").rows == ()
    assert query_facts(project, "parameter-bindings", formal="TagIn", name="Nope").rows == ()


def test_call_arguments_include_instance_calls_and_argument_facts() -> None:
    project = _project()
    result = query_facts(project, "call-arguments")
    rows = _json_rows(result)
    assert _kinds(result) == {"calls", "instance_calls"}

    generic_abs = [
        row for row in rows if row["kind"] == "calls" and row["name"] == "Abs" and row["instance_path"] == []
    ]
    assert len(generic_abs) >= 3
    expression_call = next(row for row in generic_abs if _argument(row, 0)["kind"] == "expression")
    assert expression_call["target"] == "abs"
    assert expression_call["call_kind"] == "function"
    assert _argument(expression_call, 0)["datatype"] == "real"
    assert _argument(expression_call, 0)["span"] is not None
    assert _argument(expression_call, 0)["line"] is not None
    assert _argument(expression_call, 0)["column"] is not None
    assert _obj(expression_call["signature"])["name"] == "abs"
    assert _outcome(expression_call)["kind"] == "resolved"

    unknown = _row_with(rows, kind="calls", name="Mystery")
    assert unknown["target"] is None
    assert unknown["call_kind"] == "unknown"
    assert unknown["signature"] is None
    assert "unresolved_reason" not in unknown
    assert _outcome(unknown)["kind"] == "unresolved"
    assert _outcome(unknown)["reason"] == "unknown_rule"

    first_abs = _row_with(rows, kind="instance_calls", instance_path=["Main", "First"], name="Abs")
    assert first_abs["instance_display_path"] == "Main.First"
    assert _argument(first_abs, 0)["kind"] == "variable"
    assert _argument(first_abs, 0)["datatype"] == "integer"
    second_abs = _row_with(rows, kind="instance_calls", instance_path=["Main", "Second"], name="Abs")
    assert _argument(second_abs, 0)["literal"] == 7
    journal_call = _row_with(
        rows,
        kind="instance_calls",
        instance_path=["Main", "First"],
        name="WriteJournalEntry",
    )
    assert [_obj(argument)["kind"] for argument in _arguments(journal_call)][:3] == [
        "variable",
        "variable",
        "variable",
    ]
    assert _argument(journal_call, 1)["literal"] == "TAG_A"
    assert _argument(journal_call, 3)["datatype"] == "RecA"
    assert _argument(journal_call, 4)["literal"] == 0

    by_name = query_facts(project, "call-arguments", name="abs")
    assert by_name.rows
    assert all(row.to_json()["name"] == "Abs" for row in by_name.rows)
    by_instance = query_facts(project, "call-arguments", instance="Main/First")
    assert by_instance.rows
    assert all(_list(_obj(row.to_json())["instance_path"])[:2] == ["Main", "First"] for row in by_instance.rows)
    by_module = query_facts(project, "call-arguments", module="Main/Second")
    assert by_module.rows
    limited = query_facts(project, "call-arguments", limit=1)
    assert len(limited.rows) == 1
    unresolved_only = query_facts(project, "call-arguments", unresolved_only=True)
    assert unresolved_only.rows
    assert all(row.outcome is not None and row.outcome.kind is OutcomeKind.UNRESOLVED for row in unresolved_only.rows)
    assert query_facts(project, "call-arguments", name="NoSuchCall").rows == ()


def test_semantic_facts_relationships_and_filters() -> None:
    project = _project()
    result = query_facts(project, "semantic-facts")
    rows = _json_rows(result)
    assert _kinds(result) == {"relationships"}
    domains = {_text(row["domain"]) for row in rows}
    assert {"journal", "event"} <= domains
    kinds = {_text(row["relationship_kind"]) for row in rows}
    assert {"read", "write", "registration", "constraint"} <= kinds
    write = next(row for row in rows if row["relationship_kind"] == "write")
    assert _obj(write["call"])["name"]
    assert isinstance(write["instance_path"], list)
    assert write["storage"] is not None or write["target_key"] is not None
    assert _outcome(write)["kind"] in {"resolved", "unresolved"}
    assert any(row["instance_path"] == [] for row in rows)
    by_name = query_facts(project, "semantic-facts", name="WriteJournalEntry")
    assert by_name.rows
    assert all(row.to_json()["name"] == "WriteJournalEntry" for row in by_name.rows)
    by_module = query_facts(project, "semantic-facts", module="Main")
    assert by_module.rows
    by_instance = query_facts(project, "semantic-facts", instance="Main/First")
    assert by_instance.rows
    ambiguous = query_facts(project, "semantic-facts", name="NoSuchCall")
    assert ambiguous.rows == ()
    if project.index.semantic_facts.relationships:
        assert query_facts(project.index, "semantic-facts").count == result.count


def test_journal_facts_project_every_group_with_shared_outcomes() -> None:
    project = _semantic_project()
    result = query_facts(project, "journal-facts")
    rows = _json_rows(result)
    assert _kinds(result) == {
        "layouts",
        "layout_comparisons",
        "tags",
        "tag_indices",
        "filtered_reads",
        "channel_effects",
        "actions",
        "effects",
    }
    layout = _row_with(rows, kind="layouts")
    assert _obj(layout["layout"])["record_name"] is not None
    assert layout["role"] in {"write-entry", "read-destination", "filtered-destination"}
    assert _obj(layout["call"])["name"]
    assert layout["owner"] == "SEMANTICFACTSPROBE"
    assert layout["program"] == "SemanticFactsProbe"
    assert layout["source"] == "SemanticFactsProbe"
    assert layout["line"] is not None

    comparison = next(
        row for row in rows if row["kind"] == "layout_comparisons" and _outcome(row)["kind"] == "unresolved"
    )
    assert _outcome(comparison)["reason"] in {"layout_mismatch", "layout_count_mismatch", "layout_type_mismatch"}
    compatible = next(
        row for row in rows if row["kind"] == "layout_comparisons" and _outcome(row)["kind"] == "resolved"
    )
    assert _outcome(compatible)["reason"] == "none"

    action = next(
        row
        for row in rows
        if row["kind"] == "actions" and _outcome(row)["reason"] == "journal_dictionary_tag_write_rejected"
    )
    assert action["action"] == "dictionary-write"
    assert _outcome(action)["kind"] == "unresolved"
    supported_action = next(
        row
        for row in rows
        if row["kind"] == "actions" and row["action"] == "dictionary-read" and _outcome(row)["kind"] == "resolved"
    )
    assert _outcome(supported_action)["reason"] == "journal_dictionary_tag_supported"
    ordinary_action = next(row for row in rows if row["kind"] == "actions" and row["action"] == "write")
    assert _outcome(ordinary_action)["kind"] == "resolved"

    tag_index = _row_with(rows, kind="tag_indices")
    assert tag_index["state"] in {"initial-negative-one", "zero", "positive", "below-negative-one", "unknown"}
    assert _outcome(tag_index)["kind"] in {"resolved", "unproven"}
    effect = _row_with(rows, kind="effects")
    assert effect["effect_kind"] in {"read", "write", "update", "status-write", "channel-status-write"}
    assert _outcome(effect)["kind"] in {"resolved", "unresolved"}
    assert _obj(_row_with(rows, kind="tags")["tag"])["key"]
    assert _row_with(rows, kind="filtered_reads")["destination_field_offset"] == {"folded_segments": []}
    assert _row_with(rows, kind="channel_effects")["channel_status_written"] is True

    by_name = query_facts(project, "journal-facts", name="WriteJournalEntry")
    assert by_name.rows
    assert all(row.to_json()["name"] == "WriteJournalEntry" for row in by_name.rows)
    by_module = query_facts(project, "journal-facts", module="SemanticFactsProbe")
    assert by_module.count == result.count
    assert query_facts(project, "journal-facts", instance="SemanticFactsProbe/Worker").rows == ()
    assert query_facts(project, "journal-facts", unresolved_only=True).rows
    assert all(
        row.outcome is not None and row.outcome.kind is not OutcomeKind.RESOLVED
        for row in query_facts(project, "journal-facts", unresolved_only=True).rows
    )
    assert query_facts(project, "journal-facts", name="NoSuchCall").rows == ()
    assert query_facts(project, "journal-facts", limit=2).count == 2
    scoped = query_facts(project, "journal-facts", unit="SemanticFactsProbe")
    assert scoped.count == result.count


def test_event_facts_project_every_group_including_no_location_facts() -> None:
    project = _semantic_project()
    result = query_facts(project, "event-facts")
    rows = _json_rows(result)
    assert _kinds(result) == {
        "names",
        "registrations",
        "definitions",
        "constraints",
        "triggers",
        "object_calls",
        "failures",
        "pending_time_filter_status",
        "time_filter_status_effects",
        "interactor_properties",
        "queue_layout",
        "queue_outputs",
    }

    pending = _row_with(rows, kind="pending_time_filter_status")
    assert pending["status_code"] == 700
    assert pending["meaning"] == "pending-time-filter"
    assert pending["owner"] is None
    assert pending["program"] is None
    assert pending["source"] is None
    assert pending["file"] is None
    assert pending["span"] is None
    assert pending["line"] is None and pending["column"] is None
    assert pending["outcome"] is None

    layout = _row_with(rows, kind="queue_layout")
    assert layout["function_name"] == "GetFirstEventMgrQue"
    assert layout["owner"] is None
    assert layout["source"] is None
    assert layout["line"] is None
    assert layout["components"]
    assert layout["outcome"] is None

    queue_output = _row_with(rows, kind="queue_outputs")
    assert _obj(queue_output["call"])["name"] == "GetFirstEventMgrQue"
    assert queue_output["owner"] == "SEMANTICFACTSPROBE"
    assert queue_output["line"] is not None
    assert _outcome(queue_output)["kind"] == "resolved"
    interactor = _row_with(rows, kind="interactor_properties", presence="complete")
    assert interactor["owner"] == "SEMANTICFACTSPROBE"
    assert interactor["source"] == "SemanticFactsProbe"
    assert interactor["properties"]
    time_effect = _row_with(rows, kind="time_filter_status_effects")
    assert _obj(time_effect["status"])["status_code"] == 700
    assert _outcome(time_effect)["kind"] == "resolved"


def test_event_facts_shared_outcomes_and_filters() -> None:
    project = _semantic_project()
    rows = _json_rows(query_facts(project, "event-facts"))
    clamped = next(
        row for row in rows if row["kind"] == "constraints" and _outcome(row)["reason"] == "event_value_clamped"
    )
    assert clamped["constraint_kind"] in {"class", "severity"}
    assert clamped["constraint_outcome"] == "clamped"
    assert _outcome(clamped)["kind"] == "resolved"
    invalid = next(row for row in rows if row["kind"] == "constraints" and _outcome(row)["kind"] == "unresolved")
    assert invalid["constraint_kind"] in {"time-filter", "event-type"}
    assert invalid["constraint_outcome"] == "invalid"
    assert _outcome(invalid)["reason"] == "event_value_invalid"
    coerced = next(
        row for row in rows if row["kind"] == "constraints" and _outcome(row)["reason"] == "event_value_coerced"
    )
    assert coerced["constraint_kind"] == "initial-state"
    assert coerced["constraint_outcome"] == "coerced"

    trigger_resolved = next(row for row in rows if row["kind"] == "triggers" and _outcome(row)["kind"] == "resolved")
    assert _outcome(trigger_resolved)["reason"] in {"event_missing_create", "event_missing_no_error"}
    trigger_failed = next(row for row in rows if row["kind"] == "triggers" and _outcome(row)["kind"] == "unresolved")
    assert _outcome(trigger_failed)["reason"] in {
        "event_invalid_trigger_action",
        "event_invalid_event_type",
        "event_dynamic_event_type_not_allowed",
    }

    failure = _row_with(rows, kind="failures")
    assert failure["failure_kind"] in {
        "invalid-condition-name",
        "condition-name-too-long",
        "invalid-time-filter",
        "invalid-event-type",
        "invalid-trigger-action",
        "dynamic-event-type-not-allowed",
        "duplicate-registered-name",
    }
    assert _outcome(failure)["kind"] == "unresolved"
    duplicate = next(row for row in rows if row["kind"] == "registrations" and row["duplicate"] is True)
    assert _outcome(duplicate)["kind"] == "unresolved"
    assert _outcome(duplicate)["reason"] == "event_duplicate_registered_name"
    regular_registration = next(row for row in rows if row["kind"] == "registrations" and row["duplicate"] is False)
    assert _outcome(regular_registration)["kind"] == "resolved"

    definition = _row_with(rows, kind="definitions")
    assert definition["variables"]
    assert _outcome(definition)["kind"] == "resolved"
    object_call = _row_with(rows, kind="object_calls")
    assert object_call["definition_call"] is not None
    assert _outcome(object_call)["kind"] == "resolved"
    assert object_call["accesses"]
    condition_name = _row_with(rows, kind="names")
    assert _obj(condition_name["call"])["name"] in {"DefineEventCondition", "TriggerEvent"}

    assert query_facts(project, "event-facts", name="TriggerEvent").rows
    assert query_facts(project, "event-facts", name="GetFirstEventMgrQue").rows
    unresolved = query_facts(project, "event-facts", unresolved_only=True)
    assert unresolved.rows
    assert all(row.outcome is not None and row.outcome.kind is not OutcomeKind.RESOLVED for row in unresolved.rows)
    assert query_facts(project, "event-facts", name="NoSuchEvent").rows == ()
    assert query_facts(project, "event-facts", limit=2).count == 2
    scoped = query_facts(project, "event-facts", unit="SemanticFactsProbe")
    assert scoped.rows
    assert all(row.owner == "SEMANTICFACTSPROBE" for row in scoped.rows)
    assert query_facts(project, "event-facts", module="SemanticFactsProbe").rows
    assert query_facts(project, "event-facts", instance="SemanticFactsProbe/Worker").rows == ()


def test_event_failure_rows_keep_ownership_and_name_filter() -> None:
    project = _semantic_project()
    rows = _json_rows(query_facts(project, "event-facts"))
    failure = _row_with(rows, kind="failures")
    assert failure["owner"] == "SEMANTICFACTSPROBE"
    assert failure["program"] == "SemanticFactsProbe"
    assert failure["source"] == "SemanticFactsProbe"
    assert failure["file"] == "SemanticFactsProbe"
    assert isinstance(failure["line"], int)
    assert isinstance(failure["name"], str)
    assert failure["name"]
    assert any(row.kind == "failures" for row in query_facts(project, "event-facts", name=failure["name"]).rows)


def test_unlinked_event_object_call_and_no_location_event_rows_in_main_project() -> None:
    project = _project()
    rows = _json_rows(query_facts(project, "event-facts"))
    unlinked = [row for row in rows if row["kind"] == "object_calls" and row["definition_call"] is None]
    assert unlinked
    assert _outcome(unlinked[0])["kind"] == "unresolved"
    assert _outcome(unlinked[0])["reason"] == "no_selected_owner"
    scoped = query_facts(project, "event-facts", unit="Main")
    assert all(row.owner == "MAIN" for row in scoped.rows)
    assert not any(row.kind in {"pending_time_filter_status", "queue_layout"} for row in scoped.rows)
    assert not any(row["program"] == "Other" for row in rows)


def test_filters_return_empty_success_and_invalid_selectors_raise() -> None:
    project = _project()
    index = project.index
    for family in FACT_FAMILIES:
        assert query_facts(project, family, name="NoSuchNameAtAll").rows == ()
        with pytest.raises(FactQueryError, match="not in the loaded graph"):
            query_facts(project, family, module="Main/NoSuchModule")
    with pytest.raises(FactQueryError, match="not in the loaded graph"):
        query_facts(project, "semantic-facts", module="Main/NoSuchModule")
    with pytest.raises(FactQueryError, match="unknown fact family"):
        query_facts(project, "nope")
    with pytest.raises(FactQueryError, match="program 'Missing' is not in the loaded graph"):
        query_facts(project, "storage-inventory", unit="Missing")
    with pytest.raises(FactQueryError, match="program 'Missing' is not in the loaded graph"):
        query_facts(index, "storage-inventory", unit="Missing")
    for family in FACT_FAMILIES:
        with pytest.raises(FactQueryError, match="instance 'Main/Missing' is not in the loaded project"):
            query_facts(project, family, instance="Main/Missing")
    with pytest.raises(FactQueryError, match="formal 'NoFormal' is not bound"):
        query_facts(project, "parameter-bindings", formal="NoFormal")
    with pytest.raises(FactQueryError, match="formal selector applies only"):
        query_facts(project, "storage-inventory", formal="Data")
    with pytest.raises(FactQueryError, match="limit must be 1 or greater"):
        query_facts(project, "storage-inventory", limit=0)
    with pytest.raises(FactQueryError, match="module selector requires a path"):
        query_facts(project, "storage-inventory", module="")
    with pytest.raises(FactQueryError, match="instance selector requires a path"):
        query_facts(project, "storage-inventory", instance=())
    with pytest.raises(TypeError, match="expected SattLineProject or ProjectIndex"):
        query_facts(invalid_value(object()), "storage-inventory")


def test_fact_rows_serialize_to_text_and_result_mapping() -> None:
    project = _project()
    storage = query_facts(project, "storage-inventory")
    location = next(
        row for row in storage.rows if row.kind == "locations" and row.to_json()["display_path"] == "Main.A.Value"
    )
    text = location.to_text()
    assert "storage-inventory" in text
    assert "locations" in text
    assert "Main.A.Value" in text
    assert "aliases=Main.First.Data.Value" in text
    assert "outcome=resolved/none" in text
    assert "modifiers=opsave" in text
    assert storage.to_json()["family"] == "storage-inventory"
    binding = query_facts(project, "parameter-bindings", formal="Data").rows[0]
    assert "bindings" in binding.to_text()
    assert "formal_name=Data" in binding.to_text()
    assert "outcome=inherited/none" in binding.to_text()
    no_location = next(
        row for row in query_facts(_semantic_project(), "event-facts").rows if row.kind == "queue_layout"
    )
    assert "event-facts" in no_location.to_text()
    assert no_location.to_json()["owner"] is None

    bare = FactRow(FactFamily.STORAGE_INVENTORY, "sample")
    assert bare.to_json()["source"] is None
    assert "-" in bare.to_text()
    line_only = FactRow(FactFamily.STORAGE_INVENTORY, "sample", source="Main.s", line=4)
    assert "Main.s:4" in line_only.to_text()

    def bare_call(*, line: int, column: int) -> ResolvedCall:
        return ResolvedCall(
            owner="MAIN",
            program="Main",
            source="Main",
            file="Main",
            library=None,
            name="Abs",
            target="abs",
            signature=None,
            call_kind=CallKind.FUNCTION,
            line=line,
            column=column,
            length=3,
            module_path=("Main",),
            span=None,
            argument_facts=(),
            unresolved_reason=None,
            origin=ReferenceOrigin.SOURCE,
        )

    assert facts_module._call_common(bare_call(line=0, column=0)).line is None
    fallback = facts_module._call_common(bare_call(line=5, column=6))
    assert fallback.line == 5
    assert fallback.column == 6
    assert facts_module._json_mapping(5) == {}
    assert facts_module._str_mapping({1: "ignored"}) == {}
    assert facts_module._str_mapping({"name": "kept"}) == {"name": "kept"}
    assert facts_module._catalog_for_owner((), "MISSING") is None
    assert facts_module._catalog_for_program((), None) is None
    assert facts_module._catalog_for_program((), "Missing") is None
    assert facts_module._catalog_for_program(facts_module._unit_catalog(project.index), "Missing") is None
    assert facts_module._journal_outcome("unknown", object()) is None
    assert facts_module._event_outcome("unknown", object()) is None
    budgeted = query_facts(project, "semantic-facts", budget=StorageBudget(max_instances=1))
    assert budgeted.family is FactFamily.SEMANTIC_FACTS
    assert budgeted.budget_exhausted is True
    budgeted_bindings = query_facts(project, "parameter-bindings", budget=StorageBudget(max_instances=1))
    assert budgeted_bindings.budget_exhausted is True


def test_unknown_unit_with_project_lookup_outside_catalog_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()
    alien = _program("Alien", _OTHER_SOURCE)

    def foreign_get(_self: SattLineProject, _name: str) -> SattLineProgram:
        return alien

    monkeypatch.setattr(SattLineProject, "get", foreign_get)
    with pytest.raises(FactQueryError, match="program 'Main' is not in the loaded graph"):
        query_facts(project, "storage-inventory", unit="Main")


def test_unit_catalog_uses_programs_without_building_definitions() -> None:
    project = _project()
    index = project.index
    catalog = facts_module._unit_catalog(index)
    assert {record.owner for record in catalog} == {"MAIN", "OTHER"}
    assert index._contexts == {}
    assert index._definitions_built is False
    assert index._references_built is False

    scoped = query_facts(index, "storage-inventory", unit="Main")
    assert scoped.rows
    assert index._definitions_built is False
    assert "OTHER" not in index._contexts


def test_storage_inventory_limit_does_not_build_unit_contexts_before_row_projection() -> None:
    index = _project().index
    limited = query_facts(index, "storage-inventory", limit=2)
    assert limited.count == 2
    assert limited.limit_truncated is True
    assert index._definitions_built is False
    assert index._contexts == {}


def test_module_selectors_match_module_type_names_and_explain_path_shape() -> None:
    project = _project()
    for selector in ("Reader", "Main/TypeDef:Reader", "Main/Reader", "Main/First", "First"):
        rows = query_facts(project, "parameter-bindings", module=selector).rows
        assert rows, selector
        assert all(row.to_json()["moduletype_name"] == "Reader" for row in rows), selector

    storage_rows = query_facts(project, "storage-inventory", module="Reader").rows
    assert storage_rows
    assert any(row.kind == "instances" and row.to_json()["moduletype_name"] == "Reader" for row in storage_rows)

    with pytest.raises(FactQueryError, match="not in the loaded graph"):
        query_facts(project, "parameter-bindings", module="Main/First/Reader")
    with pytest.raises(FactQueryError, match="known module or module type") as excinfo:
        query_facts(project, "call-arguments", module="Main/TypeDef:RecA")
    assert "matching module or instance path" in str(excinfo.value)
    assert query_facts(project, "call-arguments", module="Main/TypeDef:RecA", name="NoSuchCall").rows == ()
    with pytest.raises(FactQueryError, match="not in the loaded graph"):
        query_facts(project, "call-arguments", unit="Main", module="UnknownModule")


def test_limit_is_applied_during_row_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project()
    index = project.index
    full_storage = query_facts(index, "storage-inventory")
    assert full_storage.count > 3

    storage_seen = 0
    original_storage = facts_module._storage_rows

    def counting_storage(
        seen_index: ProjectIndex,
        expansion: StorageExpansion,
        seen_catalog: Sequence[facts_module._UnitRecord],
    ) -> Iterator[FactRow]:
        nonlocal storage_seen
        for row in original_storage(seen_index, expansion, seen_catalog):
            storage_seen += 1
            yield row

    monkeypatch.setattr(facts_module, "_storage_rows", counting_storage)
    limited_storage = query_facts(index, "storage-inventory", limit=2)
    assert limited_storage.count == 2
    assert limited_storage.limit_truncated is True
    assert storage_seen == 3
    monkeypatch.setattr(facts_module, "_storage_rows", original_storage)

    full_bindings = query_facts(index, "parameter-bindings")
    assert full_bindings.count > 2
    binding_seen = 0
    original_bindings = facts_module._binding_rows

    def counting_bindings(
        expansion: StorageExpansion,
        seen_catalog: Sequence[facts_module._UnitRecord],
        moduletype_names: dict[tuple[str, ...], tuple[str, ...]],
    ) -> Iterator[FactRow]:
        nonlocal binding_seen
        for row in original_bindings(expansion, seen_catalog, moduletype_names):
            binding_seen += 1
            yield row

    monkeypatch.setattr(facts_module, "_binding_rows", counting_bindings)
    limited_bindings = query_facts(index, "parameter-bindings", limit=1)
    assert limited_bindings.count == 1
    assert limited_bindings.limit_truncated is True
    assert binding_seen == 2
    monkeypatch.setattr(facts_module, "_binding_rows", original_bindings)

    full_calls = query_facts(index, "call-arguments")
    assert full_calls.count > 2
    call_seen = 0
    original_calls = facts_module._call_argument_rows

    def counting_calls(
        seen_index: ProjectIndex,
        facts: facts_module.SemanticFacts,
        unit_key: str | None,
    ) -> Iterator[FactRow]:
        nonlocal call_seen
        for row in original_calls(seen_index, facts, unit_key):
            call_seen += 1
            yield row

    monkeypatch.setattr(facts_module, "_call_argument_rows", counting_calls)
    limited_calls = query_facts(index, "call-arguments", limit=1)
    assert limited_calls.count == 1
    assert limited_calls.limit_truncated is True
    assert call_seen == 2


def test_result_distinguishes_filter_empty_budget_and_limit_truncation() -> None:
    project = _project()
    full = query_facts(project, "storage-inventory")
    assert full.limit is None
    assert full.limit_truncated is False
    assert full.truncated is False
    assert full.filter_matched is True
    assert full.empty_reason is None
    assert full.expansion_required is True

    limited = query_facts(project, "storage-inventory", limit=2)
    assert limited.limit == 2
    assert limited.limit_truncated is True
    assert limited.truncated is True
    assert limited.filter_matched is True
    assert limited.empty_reason is None
    metadata = limited.metadata_fields()
    assert metadata["limit"] == 2
    assert metadata["limit_truncated"] is True
    assert metadata["truncated"] is True
    assert metadata["filter_matched"] is True
    assert metadata["empty_reason"] is None
    assert metadata["expansion_required"] is True

    exact = query_facts(project, "storage-inventory", limit=full.count)
    assert exact.limit_truncated is False
    assert exact.truncated is False

    filtered = query_facts(project, "storage-inventory", name="NoSuchName")
    assert filtered.filter_matched is False
    assert filtered.empty_reason == "filter"
    assert filtered.truncated is False
    assert filtered.limit_truncated is False

    budgeted = query_facts(project, "storage-inventory", budget=StorageBudget(max_instances=1))
    assert budgeted.budget_exhausted is True
    assert budgeted.truncated is True
    assert budgeted.filter_matched is True
    assert budgeted.empty_reason is None

    empty_budget = FactQueryResult(FactFamily.STORAGE_INVENTORY, (), budget_exhausted=True)
    assert empty_budget.filter_matched is False
    assert empty_budget.empty_reason == "budget"
    assert empty_budget.truncated is True
    assert empty_budget.metadata_fields()["empty_reason"] == "budget"


def test_result_summary_counts_by_kind_and_outcome() -> None:
    full = query_facts(_project(), "storage-inventory")
    summary = full.summary()
    assert summary == {
        "family": "storage-inventory",
        "total": full.count,
        "by_kind": full.kind_counts(),
        "by_outcome": full.outcome_counts(),
    }
    assert sum(full.kind_counts().values()) == full.count
    assert sum(full.outcome_counts().values()) == full.count


def test_projection_fields_and_summary_on_rows() -> None:
    project = _project()
    result = query_facts(project, "storage-inventory", name="Value")
    row = next(to_row for to_row in result.rows if to_row.kind == "locations")
    payload = _obj(row.to_json())
    projected = _obj(row.to_json(fields=("name", "datatype")))
    assert set(projected) == (set(_COMMON_KEYS) | {"name", "datatype"})
    assert set(payload) >= set(projected)
    assert "storage" in payload
    assert "storage" not in projected
    text = row.to_text(fields=("name", "datatype"))
    assert "name=Value" in text
    assert "datatype=real" in text
    assert "aliases=" not in text
    assert "filter" not in row.to_text()

    assert FactQueryResult(FactFamily.STORAGE_INVENTORY, (row,)).summary() == {
        "family": "storage-inventory",
        "total": 1,
        "by_kind": {"locations": 1},
        "by_outcome": {"resolved": 1},
    }


def test_rows_without_match_names_or_moduletype_owner_still_filter() -> None:
    row = FactRow(FactFamily.STORAGE_INVENTORY, "instances", fields={"moduletype_name": ""})
    assert facts_module._row_module_paths(row) == ()
    bare = FactRow(FactFamily.STORAGE_INVENTORY, "sample", program="Main", match_names=("",))
    assert facts_module._row_module_paths(bare) == ()
    inferred = FactRow(
        FactFamily.STORAGE_INVENTORY,
        "instances",
        program="Main",
        fields={"moduletype_name": "Reader", "moduletype_owner": None},
    )
    paths = facts_module._row_module_paths(inferred)
    assert ("Main", "TypeDef:Reader") in paths
    ownerless = FactRow(
        FactFamily.STORAGE_INVENTORY,
        "instances",
        fields={"moduletype_name": "Reader", "moduletype_owner": None},
    )
    assert facts_module._row_module_paths(ownerless) == (("Reader",),)
