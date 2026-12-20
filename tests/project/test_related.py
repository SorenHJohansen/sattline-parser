from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from sattline_parser.models import ast_model as m
from sattline_parser.project import SattLineProgram, SattLineProject, StorageBudget
from sattline_parser.project.contracts import (
    ContractOptionError,
    ContractQueryError,
    definition_contract_projection,
    module_contract,
)
from sattline_parser.project.related import (
    SHAPE_VERSION,
    RelatedDimension,
    RelatedEvidence,
    RelatedRequest,
    SourceSpanAnchor,
    _anchor_contract,
    _module_name,
    _span,
    find_related,
    normalize_contract,
    normalize_shape,
)
from sattline_parser.source_io import parse_source_file, parse_source_text

from .._typing_support import invalid_value
from .test_index import _SOURCE as MODULE_SOURCE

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


def _project_from_source(
    tmp_path: Path,
    source: str,
    name: str = "RelatedSample",
) -> tuple[SattLineProject, Path]:
    path = tmp_path / f"{name}.s"
    path.write_text(source, encoding="cp1252")
    program = SattLineProgram(name=name, code=parse_source_file(path, log_failures=False), source_path=path)
    return SattLineProject.from_programs({name: program}), path


def _project(tmp_path: Path) -> tuple[SattLineProject, Path]:
    return _project_from_source(tmp_path, _SOURCE)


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


def test_contract_dimension_matches_identical_module_types_in_one_unit(tmp_path: Path) -> None:
    block = """   ValveType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Speed: real;
   LOCALVARIABLES
      Running: boolean  := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Running = Speed > 0.0;
   ENDDEF (*ValveType*);

"""
    source = MODULE_SOURCE.replace("\nLOCALVARIABLES\n", "\n" + block + "LOCALVARIABLES\n", 1)
    path = tmp_path / "Contracts.s"
    path.write_text(source, encoding="cp1252")
    program = SattLineProgram(name="Contracts", code=parse_source_file(path, log_failures=False), source_path=path)
    project = SattLineProject.from_programs({"Contracts": program})
    line = source[: source.index("PumpType =")].count("\n") + 1
    result = find_related(
        project,
        RelatedRequest(SourceSpanAnchor("Contracts", line, 4), dimensions=(RelatedDimension.CONTRACT,)),
    )
    assert result.anchor.kind == "ModuleSection"
    assert any(match.entity.kind == "ModuleTypeDef" and match.entity.name == "ValveType" for match in result.matches)


_SUMMARY_CONTRACT_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Contracts"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Leaf = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      L: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Leaf COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      L = L;
   ENDDEF (*Leaf*);
   TwinA = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      P: integer;
   LOCALVARIABLES
      V: integer := 0;
   SUBMODULES
      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Leaf ( L => V );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK TwinA COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      V = P;
   ENDDEF (*TwinA*);
   TwinB = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      Q: integer;
   LOCALVARIABLES
      W: integer := 0;
   SUBMODULES
      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Leaf ( L => W );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK TwinB COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      W = Q;
   ENDDEF (*TwinB*);
   Sibling = MODULEDEFINITION DateCode_ 4
   MODULEPARAMETERS
      P: integer;
   LOCALVARIABLES
      V: integer := 0;
   SUBMODULES
      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType ( L => V );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Sibling COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      V = P;
   ENDDEF (*Sibling*);
   Extra = MODULEDEFINITION DateCode_ 5
   MODULEPARAMETERS
      P: integer;
      Q: integer;
   LOCALVARIABLES
      V: integer := 0;
   SUBMODULES
      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Leaf ( L => V );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Extra COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      V = P + Q;
   ENDDEF (*Extra*);
   TwinC = MODULEDEFINITION DateCode_ 6
   MODULEPARAMETERS
      R: integer;
   LOCALVARIABLES
      X: integer := 0;
   SUBMODULES
      Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Leaf ( L => X );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK TwinC COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      X = R;
   ENDDEF (*TwinC*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def _summary_contract_project(tmp_path: Path) -> tuple[SattLineProject, Path]:
    path = tmp_path / "Contracts.s"
    path.write_text(_SUMMARY_CONTRACT_SOURCE, encoding="cp1252")
    program = SattLineProgram(name="Contracts", code=parse_source_file(path, log_failures=False), source_path=path)
    return SattLineProject.from_programs({"Contracts": program}), path


def _definition_selector(name: str) -> str:
    return f"Contracts/TypeDef:{name}"


def test_contract_dimension_matches_only_exact_normalized_contracts(tmp_path: Path) -> None:
    project, path = _summary_contract_project(tmp_path)
    line = _SUMMARY_CONTRACT_SOURCE[: _SUMMARY_CONTRACT_SOURCE.index("TwinA =")].count("\n") + 1
    result = find_related(
        project,
        RelatedRequest(SourceSpanAnchor("Contracts", line, 4), dimensions=(RelatedDimension.CONTRACT,)),
    )
    assert result.anchor.kind == "ModuleSection"
    assert [match.entity.name for match in result.matches] == ["TwinB", "TwinC"]
    assert all(match.entity.name != "TwinA" for match in result.matches)

    anchor_contract = module_contract(
        project,
        unit="Contracts",
        module_path=_definition_selector("TwinA"),
        summary=True,
    )
    normalized = normalize_contract(anchor_contract)
    text = json.dumps(normalized, ensure_ascii=True, sort_keys=True, default=repr)
    digest = hashlib.sha256(text.encode()).hexdigest()
    assert all(match.evidence == (RelatedEvidence(RelatedDimension.CONTRACT, digest),) for match in result.matches)
    assert path.exists()

    for name in ("TwinB", "TwinC"):
        candidate = module_contract(
            project,
            unit="Contracts",
            module_path=_definition_selector(name),
            summary=True,
        )
        assert normalize_contract(candidate) == normalized
    for name in ("Leaf", "Sibling", "Extra"):
        candidate = module_contract(
            project,
            unit="Contracts",
            module_path=_definition_selector(name),
            summary=True,
        )
        assert normalize_contract(candidate) != normalized


def test_definition_contract_projection_matches_summary_normalization(tmp_path: Path) -> None:
    project, _path = _summary_contract_project(tmp_path)
    for definition in project.index.definitions:
        if definition.kind.value not in {"moduletype", "program"} or definition.span is None:
            continue
        for budget in (None, StorageBudget(max_instances=1)):
            expected = normalize_contract(
                module_contract(
                    project,
                    unit=definition.program,
                    module_path=definition.module_path,
                    budget=budget,
                    summary=True,
                )
            )
            actual = normalize_contract(
                definition_contract_projection(
                    project,
                    unit=definition.program,
                    module_path=definition.module_path,
                    budget=budget,
                )
            )
            assert actual == expected
        indexed_expected = normalize_contract(
            module_contract(
                project,
                unit=definition.program,
                module_path=definition.module_path,
                summary=True,
            )
        )
        indexed = normalize_contract(
            definition_contract_projection(
                project.index,
                unit=definition.program,
                module_path=definition.module_path,
            )
        )
        assert indexed == indexed_expected

    with pytest.raises(ContractQueryError, match="not in the loaded graph"):
        definition_contract_projection(project, unit="Missing")
    with pytest.raises(ContractOptionError, match="requires a path"):
        definition_contract_projection(project, unit="Contracts", module_path="")


_REPEATED_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: RelatedSample"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   A: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Eq COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
   A = A + 1;
   A = A + 1;
ENDDEF (*RelatedSample*);
"""


def test_related_request_and_normalization_validation() -> None:
    with pytest.raises(ValueError, match="at least one dimension"):
        RelatedRequest(SourceSpanAnchor("RelatedSample", 1), dimensions=())
    with pytest.raises(ValueError, match="limit must be positive"):
        RelatedRequest(SourceSpanAnchor("RelatedSample", 1), limit=0)
    assert normalize_contract(7) == ("contract.v1", 7)
    assert normalize_contract({"subject_name": "X", "unit": "U", "value": 1}) == ("contract.v1", {"value": 1})
    assert normalize_shape({"b": 1, "a": [True, None]}) == (
        SHAPE_VERSION,
        ("map", (("a", ("seq", (("literal", True), ("literal", None)))), ("b", ("number",)))),
    )


def test_related_node_helpers_skip_malformed_names_and_non_dataclasses() -> None:
    malformed = m.ModuleTypeDef(name=invalid_value(1))
    assert _module_name(malformed) is None
    assert _span(0) is None
    assert _span(m.Variable) is None


def test_find_related_validates_units_sources_lines_and_line_only_anchors(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    with pytest.raises(ValueError, match="unknown unit"):
        find_related(
            project,
            RelatedRequest(SourceSpanAnchor("Missing", 17, 6), dimensions=(RelatedDimension.SHAPE,)),
        )
    with pytest.raises(ValueError, match="outside the unit source"):
        find_related(
            project,
            RelatedRequest(SourceSpanAnchor("RelatedSample", 999), dimensions=(RelatedDimension.SHAPE,)),
        )
    with pytest.raises(ValueError, match="outside the unit source"):
        find_related(
            project,
            RelatedRequest(SourceSpanAnchor("RelatedSample", 0), dimensions=(RelatedDimension.SHAPE,)),
        )
    line_only = find_related(
        project,
        RelatedRequest(SourceSpanAnchor("RelatedSample", 17), dimensions=(RelatedDimension.SHAPE,)),
    )
    assert line_only.matches
    assert line_only.anchor.span is not None

    source_pathless = SattLineProgram(name="RelatedSample", code=parse_source_text(_SOURCE))
    without_path = SattLineProject.from_programs({"RelatedSample": source_pathless})
    with pytest.raises(ValueError, match="source-backed unit"):
        find_related(
            without_path,
            RelatedRequest(SourceSpanAnchor("RelatedSample", 17, 6), dimensions=(RelatedDimension.SHAPE,)),
        )


def test_find_related_contract_dimension_without_definition_contract_returns_no_matches(tmp_path: Path) -> None:
    project, _ = _project(tmp_path)
    result = find_related(
        project,
        RelatedRequest(SourceSpanAnchor("RelatedSample", 10, 4), dimensions=(RelatedDimension.CONTRACT,)),
    )
    assert result.matches == ()
    contract_keys = {("RelatedSample", 143): ("digest", "text")}
    assert _anchor_contract(project, contract_keys, "RelatedSample", 143, 143) == (
        "digest",
        ("RelatedSample", 143),
    )


def test_find_related_matches_fingerprint_and_target_and_honors_limit(tmp_path: Path) -> None:
    project, _ = _project_from_source(tmp_path, _REPEATED_SOURCE)
    first_line = _REPEATED_SOURCE[: _REPEATED_SOURCE.index("   A = A + 1;")].count("\n") + 1
    second_line = first_line + 1
    anchor = SourceSpanAnchor("RelatedSample", first_line, 6)
    fingerprint = find_related(
        project,
        RelatedRequest(anchor, dimensions=(RelatedDimension.FINGERPRINT,)),
    )
    assert any(
        match.entity.kind == "Assignment" and match.entity.span is not None and match.entity.span.line == second_line
        for match in fingerprint.matches
    )
    assert all(match.evidence[0].dimension is RelatedDimension.FINGERPRINT for match in fingerprint.matches)

    target = find_related(
        project,
        RelatedRequest(anchor, dimensions=(RelatedDimension.TARGET,)),
    )
    assert target.matches
    assert all(match.evidence[0].dimension is RelatedDimension.TARGET for match in target.matches)
    assert any(match.entity.kind == "VarRef" for match in target.matches)

    limited = find_related(
        project,
        RelatedRequest(anchor, dimensions=(RelatedDimension.SHAPE,), limit=1),
    )
    assert limited.total_before_limit >= len(limited.matches)
    assert len(limited.matches) == 1
