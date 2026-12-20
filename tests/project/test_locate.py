from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import SattLineProgram, SattLineProject
from sattline_parser.project.locate import (
    LocatedEntity,
    LocateEvidence,
    LocateMatch,
    LocateRequest,
    MatchField,
    MatchMode,
    _entity_values,
    _IndexedValue,
    _match_values,
    _values,
    tokenize,
)
from sattline_parser.project.session import ProjectSession
from sattline_parser.source_io import parse_source_text

_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: LocateSample"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   SpeedRef: real := 50.0;

SUBMODULES
   Pump Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : PumpType (
      Speed => SpeedRef);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*LocateSample*);
"""

_FLOW_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: FlowSample"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Flag: boolean := False;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Eq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
   (* alpha beta *)
   IF Flag THEN
      Flag = True;
   ENDIF;
ENDDEF (*FlowSample*);
"""


def _session() -> ProjectSession:
    program = SattLineProgram(name="LocateSample", code=parse_source_text(_SOURCE))
    return ProjectSession(SattLineProject.from_programs({"LocateSample": program}))


def _source_session(tmp_path: Path, source: str = _SOURCE, name: str = "LocateSample") -> ProjectSession:
    path = tmp_path / f"{name}.s"
    path.write_text(source, encoding="cp1252")
    program = SattLineProgram(name=name, code=parse_source_text(source), source_path=path)
    return ProjectSession(SattLineProject.from_programs({name: program}))


def test_locate_orders_definitions_before_references_and_exposes_evidence() -> None:
    result = _session().locate(LocateRequest("speedref"))
    assert result.matches
    first = result.matches[0]
    assert first.entity.is_definition
    assert first.entity.name == "SpeedRef"
    assert first.evidence[0].field.value == "identifier"
    assert first.evidence[0].mode.value == "exact"


def test_locate_can_select_and_limit_without_losing_total() -> None:
    result = _session().locate(LocateRequest("Speed", limit=1, per_unit_limit=1))
    assert len(result.matches) == 1
    assert result.total_before_limit > 1
    assert result.saturated_units == ("LocateSample",)


def test_locate_requires_an_exact_query() -> None:
    assert _session().locate(LocateRequest("missing-name")).matches == ()


def test_tokenize_keeps_cp1252_letters_and_splits_punctuation() -> None:
    assert tokenize("Pump.Type_2; Straße") == ("Pump", "Type_2", "Straße")
    assert tokenize("Pump.") == ("Pump",)
    assert tokenize("...") == ()


def test_locate_request_rejects_empty_queries_and_nonpositive_limits() -> None:
    with pytest.raises(ValueError, match="query must not be empty"):
        LocateRequest("   ")
    with pytest.raises(ValueError, match="limit must be positive"):
        LocateRequest("x", limit=0)
    with pytest.raises(ValueError, match="per_unit_limit must be positive"):
        LocateRequest("x", per_unit_limit=0)


def test_locate_result_json_and_spanless_entity_coordinates() -> None:
    result = _session().locate(LocateRequest("SpeedRef"))
    assert result.to_json()["query"] == "SpeedRef"
    assert result.matches[0].to_json()["entity"] is not None

    spanless = LocatedEntity(
        id="review:Unit:comment:-1:Text",
        unit="Unit",
        kind="comment",
        name="Text",
        module_path=(),
        span=None,
        is_definition=False,
        target_key="Target",
    )
    assert spanless.line is None
    assert spanless.column is None
    match = LocateMatch(
        spanless,
        (LocateEvidence(MatchField.COMMENT, MatchMode.TOKEN, "Text", "Text"),),
    )
    assert match.to_json() == {
        "entity": {
            "id": "review:Unit:comment:-1:Text",
            "unit": "Unit",
            "kind": "comment",
            "name": "Text",
            "module_path": [],
            "definition": False,
            "target_key": "Target",
            "start": None,
            "end": None,
            "line": None,
            "column": None,
        },
        "evidence": [{"field": "comment", "mode": "token", "query": "Text", "value": "Text"}],
    }


def test_entity_values_skip_empty_names_and_path_segments() -> None:
    assert _values(MatchField.IDENTIFIER, "") is None
    empty_comment = LocatedEntity(
        id="comment",
        unit="",
        kind="comment",
        name="",
        module_path=(),
        span=None,
        is_definition=False,
    )
    empty_identifier = LocatedEntity(
        id="identifier",
        unit="",
        kind="identifier",
        name="",
        module_path=("", ""),
        span=None,
        is_definition=False,
    )
    assert _entity_values(empty_comment) == []
    assert _entity_values(empty_identifier) == []


def test_match_values_accepts_path_segment_fallback() -> None:
    value = _IndexedValue(MatchField.PATH, "Pump/Speed", "PUMP/SPEED", ())
    assert _match_values(value, "SPEED", ("SPEED",)) is MatchMode.SEGMENT


def test_locate_indexes_source_rows_and_skips_nameless_statements(tmp_path: Path) -> None:
    session = _source_session(tmp_path, _FLOW_SOURCE, "FlowSample")
    result = session.locate(LocateRequest("beta"))
    assert any(match.entity.kind == "comment" for match in result.matches)
    entity = next(match.entity for match in result.matches if match.entity.kind == "comment")
    assert entity.name.strip() == "alpha beta"
    index = session.entity_index()
    assert all(record.entity.name for record in index.records)


def test_locate_filters_units_comments_literals_and_modules(tmp_path: Path) -> None:
    session = _source_session(tmp_path)
    assert session.locate(LocateRequest("SpeedRef", unit="Other")).matches == ()

    without_comments = session.locate(LocateRequest("LocateSample", include_comments=False))
    assert without_comments.matches
    assert all(match.entity.kind != "comment" for match in without_comments.matches)

    without_literals = session.locate(LocateRequest("50.0", include_literals=False))
    assert all(match.entity.kind != "literal" for match in without_literals.matches)

    filtered = session.locate(LocateRequest("Speed", module="LocateSample.Pump"))
    assert filtered.matches
    assert all("Pump" in match.entity.module_path for match in filtered.matches)
