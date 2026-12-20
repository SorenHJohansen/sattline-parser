from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import SattLineProgram, SattLineProject
from sattline_parser.project.related import RelatedDimension, RelatedRequest, SourceSpanAnchor, find_related
from sattline_parser.source_io import parse_source_file

_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: RelatedSample"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   A: integer := 0;
   B: integer := 1;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   A = A + 1;
   B = B + 1;
ENDDEF (*RelatedSample*);
"""


def _project(tmp_path: Path) -> tuple[SattLineProject, Path]:
    path = tmp_path / "RelatedSample.s"
    path.write_text(_SOURCE, encoding="cp1252")
    program = SattLineProgram(name="RelatedSample", code=parse_source_file(path, log_failures=False), source_path=path)
    return SattLineProject.from_programs({"RelatedSample": program}), path


def test_shape_matches_equal_assignments(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    result = find_related(
        project,
        RelatedRequest(SourceSpanAnchor("RelatedSample", 17, 6), dimensions=(RelatedDimension.SHAPE,)),
    )
    assert result.matches
    assert result.anchor.kind == "Assignment"
    assert any(match.entity.span is not None and match.entity.span.line == 18 for match in result.matches)
    assert all(item.evidence[0].dimension is RelatedDimension.SHAPE for item in result.matches)


def test_anchor_outside_syntax_is_rejected(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="no parsed entity"):
        find_related(project, RelatedRequest(SourceSpanAnchor("RelatedSample", 2, 1)))
