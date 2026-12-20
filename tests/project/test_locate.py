from __future__ import annotations

from sattline_parser.project import SattLineProgram, SattLineProject
from sattline_parser.project.locate import LocateRequest, tokenize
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


def _session() -> ProjectSession:
    program = SattLineProgram(name="LocateSample", code=parse_source_text(_SOURCE))
    return ProjectSession(SattLineProject.from_programs({"LocateSample": program}))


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
