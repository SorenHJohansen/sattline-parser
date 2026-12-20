from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from sattline_parser.project import SattLineProgram, SattLineProject, StorageBudget
from sattline_parser.project.contracts import (
    ContractOptionError,
    ContractQueryError,
    definition_contract_projection,
    module_contract,
)
from sattline_parser.project.related import (
    RelatedDimension,
    RelatedEvidence,
    RelatedRequest,
    SourceSpanAnchor,
    find_related,
    normalize_contract,
)
from sattline_parser.source_io import parse_source_file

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
