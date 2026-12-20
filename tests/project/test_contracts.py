"""Policy-free per-module contract summaries."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser._json_types import JsonValue, validate_json
from sattline_parser.models.walk import unit_declarations
from sattline_parser.module_selectors import ModuleSelector, parse_module_selector
from sattline_parser.outcomes import (
    OutcomeKind,
    OutcomeReason,
    OutcomeStorage,
    ResolutionOutcome,
)
from sattline_parser.project import (
    AccessRole,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
)
from sattline_parser.project import contracts as contracts_module
from sattline_parser.project.contracts import (
    DEFAULT_UNRESOLVED_LIMIT,
    ContractAccessStatus,
    ContractChildInstance,
    ContractDirection,
    ContractFormal,
    ContractOptionError,
    ContractQueryError,
    ContractSubjectKind,
    ContractSummary,
    ContractVariable,
    ModuleContract,
    _alias_paths,
    _bool_text,
    _definition_children,
    _definition_expansion_scope,
    _definition_unresolved_prefixes,
    _DefinitionChildFacet,
    _enclosing_moduletype_node,
    _facet_outcome,
    _find_module_node,
    _instance_contract,
    _instance_contract_summary,
    _instance_subject_for_node,
    _mapping_source_text,
    _MappingFacet,
    _moduletype_target_node,
    _path_has_prefix,
    _require_definition,
    _require_variable,
    _resolve_instance_subject,
    _resolve_unit,
    _runtime_children,
    _UnitInfo,
    _unresolved_rows,
    module_contract,
)
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.index import ProjectIndex
from sattline_parser.project.introspection import ModuleNode, ModuleNodeKind, ModuleTree
from sattline_parser.project.resolution import dependency_entries_from_programs, moduletype_resolver
from sattline_parser.project.storage import (
    StorageExpansion,
    StorageExpansionScope,
    StorageIdentity,
    StorageInventory,
    StorageLocation,
    StorageUnitInput,
    StorageUnresolvedFact,
    StorageUnresolvedReason,
    build_storage_expansion,
)
from sattline_parser.semantics import (
    MappingSourceKind,
    ScopeDeclaration,
    ScopeGraph,
    ScopeMapping,
    ScopePathResolution,
)
from sattline_parser.validation.mapping_storage import FieldPath
from sattline_parser.validation.type_graph import TypeGraph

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
TYPEDEFINITIONS
   ChildType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Param: integer := 3;
      Gain: integer;
      OutOnly: integer;
      Defaulted: integer := DEFAULT;
      UnusedParam: integer;
   LOCALVARIABLES
      LocalCount: integer State := 0;
      Alias: integer := 0;
      GlobalInside: GLOBAL integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK ChildType COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Param = Param + Gain;
      OutOnly = LocalCount;
      LocalCount = Param;
      Alias = LocalCount;
      Abs(Gain);
   ENDDEF (*ChildType*);
LOCALVARIABLES
   Shared: integer State := 0;
   Fixed: integer Const := 5;
   Sink: integer := 0;
   OnlyField: integer := 0;
   GlobalVal: GLOBAL integer := 0;
   Unused: integer := 0;
   Holder: RecA;
   Ghost: NoSuchRecord;
   ExprDefault: integer := DEFAULT;
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : ChildType (
      Param => Shared,
      Gain => Fixed,
      OutOnly => Sink,
      Extra => Sink,
      Gain => Sink);
   Unmapped Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : ChildType (
      Gain => Fixed);
   Literal Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : ChildType (
      Param => 7,
      Gain => Fixed);
   NoSource Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : ChildType (
      Param => Shared,
      Gain => MissingGlobal);
   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType (
      Anything => Sink,
      Anything => Shared);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sink = Abs(Shared + Fixed);
      Sink = OnlyField.MissingField;
ENDDEF (*BasePicture*);
"""

_NESTED_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   InnerType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      IP: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK InnerType COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      IP = Abs(IP);
   ENDDEF (*InnerType*);
TYPEDEFINITIONS
   Outer = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      P: integer := 3;
   LOCALVARIABLES
      OL: integer := 0;
   SUBMODULES
      InnerFrame Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 2 (Frame_Module)
      MODULEPARAMETERS
         FP: integer;
      LOCALVARIABLES
         FL: integer := 0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK InnerFrame COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
         FL = FP;
      ENDDEF (*InnerFrame*) (FP => P);
      InnerInst Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : InnerType ( IP => P );
      Broken Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MissingType;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Outer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OL = P;
   ENDDEF (*Outer*);
LOCALVARIABLES
   Shared: integer State := 0;
   Ghost: NoSuchRecord;
SUBMODULES
   OuterInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Outer ( P => Shared );
   OtherInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : InnerType ( IP => Shared );
   RootFrame Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 3 (Frame_Module)
   MODULEPARAMETERS
      RFP: integer;
   LOCALVARIABLES
      RFL: integer := 0;
   SUBMODULES
      Nested Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 4
      LOCALVARIABLES
         NL: integer := 0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK Nested COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
         NL = 1;
      ENDDEF (*Nested*);
   TYPEDEFINITIONS
      LocalType = MODULEDEFINITION DateCode_ 5
      MODULEPARAMETERS
         LP: integer;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ENDDEF (*LocalType*);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK RootFrame COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      RFL = RFP;
   ENDDEF (*RootFrame*) (RFP => GLOBAL Shared);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shared = Abs(Shared);
ENDDEF (*BasePicture*);
"""

_NESTED_MODULE_TYPE_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Outer = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      P: integer := 3;
   LOCALVARIABLES
      OL: integer := 0;
   TYPEDEFINITIONS
      Nested = MODULEDEFINITION DateCode_ 2
      MODULEPARAMETERS
         NP: integer;
      LOCALVARIABLES
         NV: integer := 0;
         NestedGhost: NoSuchRecord;
      SUBMODULES
         InnerFrame Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 3 (Frame_Module)
         LOCALVARIABLES
            FL: integer := 0;
            FrameGhost: NoSuchRecord;
         ModuleDef
         ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
         ModuleCode
         EQUATIONBLOCK InnerFrame COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
            FL = FL;
         ENDDEF (*InnerFrame*);
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK Nested COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
         NV = NP;
      ENDDEF (*Nested*);
   SUBMODULES
      NestInst Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : Nested ( NP => P );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Outer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OL = P;
   ENDDEF (*Outer*);
LOCALVARIABLES
   Shared: integer State := 0;
   Ghost: NoSuchRecord;
SUBMODULES
   OuterInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Outer ( P => Shared );
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Shared = Abs(Shared);
ENDDEF (*BasePicture*);
"""

_DUPLICATE_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   RecA = RECORD DateCode_ 1
      V: integer;
   ENDDEF (*RecA*);
SUBMODULES
   FrameA Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 2 (Frame_Module)
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*FrameA*);
   FrameA Invocation ( 0.2 , 0.2 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 3 (Frame_Module)
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*FrameA*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_FORBIDDEN_KEYS = {"severity", "rule", "finding", "verdict"}


def _many_unresolved_source(count: int) -> str:
    ghosts = "".join(f"   Ghost{i}: Missing{i} := 0;\n" for i in range(count))
    return _MAIN_SOURCE.replace("SUBMODULES\n", ghosts + "SUBMODULES\n", 1)


def _scoped_source(frames: int = 12) -> str:
    huge = "".join(
        (
            f"   Huge{i} Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : "
            f"MODULEDEFINITION DateCode_ {i + 2} (Frame_Module)\n"
            "   LOCALVARIABLES\n"
            f"      HV{i}: integer := 0;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            f"   ENDDEF (*Huge{i}*);\n"
        )
        for i in range(frames)
    )
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-06-19-12:00:00.000, name: Main"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   Child = MODULEDEFINITION DateCode_ 1\n"
        "   MODULEPARAMETERS\n"
        "      Param: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Param = Param;\n"
        "   ENDDEF (*Child*);\n"
        "LOCALVARIABLES\n"
        "   Shared: integer := 0;\n"
        "SUBMODULES\n"
        "   Single Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 30\n"
        "   LOCALVARIABLES\n"
        "      SingleValue: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Single*);\n"
        f"{huge}"
        "   Small Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : "
        "MODULEDEFINITION DateCode_ 20 (Frame_Module)\n"
        "   LOCALVARIABLES\n"
        "      SV: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Small*);\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( Param => Shared );\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Shared = Shared;\n"
        "ENDDEF (*BasePicture*);\n"
    )


def _project(source: str = _MAIN_SOURCE) -> SattLineProject:
    return SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )


def _json_keys(value: JsonValue) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            keys |= _json_keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _json_keys(item)
    return keys


def _contract_keys(value: object) -> set[str]:
    return _json_keys(validate_json(value))


def _formal(contract: ModuleContract, name: str) -> ContractFormal:
    return next(item for item in contract.formals if item.name == name)


def _variable(contract: ModuleContract, name: str) -> ContractVariable:
    return next(item for item in contract.variables if item.name == name)


def _child(contract: ModuleContract, name: str) -> ContractChildInstance:
    return next(item for item in contract.children if item.name == name)


def _assert_root_variables(contract: ModuleContract) -> None:
    shared = _variable(contract, "Shared")
    assert shared.access is ContractAccessStatus.READ
    assert shared.state is True
    assert shared.const is False
    assert shared.modifiers == ("state",)
    assert shared.initializer == 0
    assert shared.has_default is True
    fixed = _variable(contract, "Fixed")
    assert fixed.const is True
    assert fixed.modifiers == ("const",)
    assert fixed.access is ContractAccessStatus.READ
    assert _variable(contract, "Sink").access is ContractAccessStatus.READ_WRITE
    assert _variable(contract, "OnlyField").access is ContractAccessStatus.UNPROVEN
    global_value = _variable(contract, "GlobalVal")
    assert global_value.is_global is True
    assert global_value.modifiers == ("global",)
    assert global_value.access is ContractAccessStatus.NO_EVIDENCE
    assert _variable(contract, "Unused").access is ContractAccessStatus.NO_EVIDENCE
    assert _variable(contract, "Holder").record_shape == "declared"
    assert _variable(contract, "Ghost").record_shape is None
    expr_default = _variable(contract, "ExprDefault")
    assert expr_default.initializer is None
    assert expr_default.has_default is True


def test_root_definition_variables_children_unresolved_and_no_policy_fields() -> None:
    project = _project()
    contract = module_contract(project, unit="Main")
    assert contract.subject_kind is ContractSubjectKind.DEFINITION
    assert contract.subject_name == "Main"
    assert contract.unit == "MAIN"
    assert contract.program == "Main"
    assert contract.module_path == ("Main",)
    assert contract.scope_path == ("Main",)
    assert contract.instance_path is None
    assert contract.module_kind == "base_picture"
    assert contract.definition_key is not None
    assert contract.outcome.kind is OutcomeKind.RESOLVED
    assert contract.formals == ()
    assert contract.mappings == ()
    assert contract.budget_exhausted is False
    _assert_root_variables(contract)

    first = _child(contract, "First")
    assert first.kind == "instance"
    assert first.moduletype_name == "ChildType"
    assert first.outcome.kind is OutcomeKind.RESOLVED
    assert first.bindings == ()
    assert first.calls == ()
    broken = _child(contract, "Broken")
    assert broken.outcome.kind is OutcomeKind.UNRESOLVED
    assert broken.outcome.reason is OutcomeReason.NO_SELECTED_OWNER

    unresolved = {(item.kind, item.path): item for item in contract.unresolved}
    assert ("field", ("Main", "Ghost")) in unresolved
    assert unresolved[("field", ("Main", "Ghost"))].outcome.reason is OutcomeReason.UNKNOWN_DATATYPE
    module_gap = unresolved[("module-instance", ("Main", "Broken"))]
    assert module_gap.outcome.kind is OutcomeKind.UNRESOLVED
    assert module_gap.outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert _contract_keys(contract.to_json()).isdisjoint(_FORBIDDEN_KEYS)
    assert contract.to_json()["subject_kind"] == "definition"
    assert "variable Shared" in contract.to_text()
    assert "budget_exhausted=False" in contract.to_text()


def test_moduletype_definition_formals_directions_defaults_and_unproven_bindings() -> None:
    project = _project()
    contract = module_contract(project, unit="Main", module_path="Main/TypeDef:ChildType")
    assert contract.subject_kind is ContractSubjectKind.DEFINITION
    assert contract.module_path == ("Main", "TypeDef:ChildType")
    assert contract.scope_path == ("ChildType",)
    assert contract.moduletype_name == "ChildType"
    assert contract.moduletype_owner == "MAIN"
    assert contract.mappings == ()
    assert [item.name for item in contract.formals] == [
        "Param",
        "Gain",
        "OutOnly",
        "Defaulted",
        "UnusedParam",
    ]
    param = _formal(contract, "Param")
    assert param.datatype == "integer"
    assert param.direction is ContractDirection.INOUT
    assert param.access is ContractAccessStatus.READ_WRITE
    assert param.initializer == 3
    assert param.has_default is True
    assert param.span is not None
    assert param.owner == "MAIN"
    assert param.definition_key is not None
    assert param.record_shape is None
    assert param.binding.kind is OutcomeKind.UNPROVEN
    assert param.binding.reason is OutcomeReason.PARAMETER_UNRESOLVED
    assert param.binding.detail == "formal is not bound until an instance exists"
    assert _formal(contract, "Gain").direction is ContractDirection.INPUT
    assert _formal(contract, "OutOnly").direction is ContractDirection.OUTPUT
    assert _formal(contract, "OutOnly").access is ContractAccessStatus.WRITE
    assert _formal(contract, "Defaulted").direction is ContractDirection.UNPROVEN
    assert _formal(contract, "Defaulted").has_default is True
    assert _formal(contract, "UnusedParam").access is ContractAccessStatus.NO_EVIDENCE

    assert [item.name for item in contract.variables] == ["LocalCount", "Alias", "GlobalInside"]
    local = _variable(contract, "LocalCount")
    assert local.access is ContractAccessStatus.READ_WRITE
    assert local.state is True
    assert local.modifiers == ("state",)
    assert _variable(contract, "Alias").access is ContractAccessStatus.WRITE
    assert _variable(contract, "GlobalInside").is_global is True

    by_scope_path = module_contract(project, unit="Main", module_path="ChildType")
    assert by_scope_path.module_path == contract.module_path
    assert by_scope_path.to_json() == contract.to_json()


def test_concrete_instance_mappings_and_aliases() -> None:
    project = _project()
    first = module_contract(project, unit="Main", instance_path="Main/First")
    assert first.subject_kind is ContractSubjectKind.INSTANCE
    assert first.subject_name == "First"
    assert first.instance_path == ("Main", "First")
    assert first.module_path == ("Main", "TypeDef:ChildType")
    assert first.scope_path == ("ChildType",)
    assert first.module_kind == "module_type_instance"
    assert first.moduletype_name == "ChildType"
    assert first.definition_key is not None
    assert first.outcome.kind is OutcomeKind.RESOLVED

    param = _formal(first, "Param")
    assert param.binding.kind is OutcomeKind.INHERITED
    assert _formal(first, "Gain").direction is ContractDirection.INPUT
    assert _formal(first, "Gain").binding.kind is OutcomeKind.INHERITED
    assert _formal(first, "OutOnly").direction is ContractDirection.OUTPUT
    for missing in ("Defaulted", "UnusedParam"):
        binding = _formal(first, missing).binding
        assert binding.kind is OutcomeKind.UNRESOLVED
        assert binding.reason is OutcomeReason.SOURCE_MISSING
        assert binding.detail == "formal has no selected parameter mapping"
    assert [item.name for item in first.variables] == ["LocalCount", "Alias", "GlobalInside"]

    assert [item.target_name for item in first.mappings] == [
        "Param",
        "Gain",
        "OutOnly",
        "Extra",
        "Gain",
    ]
    assert [item.selected for item in first.mappings] == [True, True, True, False, False]
    assert [item.extra for item in first.mappings] == [False, False, False, True, False]
    assert [item.formal_name for item in first.mappings] == [
        "Param",
        "Gain",
        "OutOnly",
        None,
        "Gain",
    ]
    extra = first.mappings[3]
    assert extra.outcome.kind is OutcomeKind.UNRESOLVED
    assert extra.outcome.reason is OutcomeReason.MAPPING_INACTIVE
    assert extra.source_storage is None
    duplicate = first.mappings[4]
    assert duplicate.outcome.reason is OutcomeReason.MAPPING_INACTIVE
    selected_param = first.mappings[0]
    assert selected_param.source_kind is MappingSourceKind.VARIABLE
    assert selected_param.source_path == ("Shared",)
    assert selected_param.outcome.kind is OutcomeKind.INHERITED
    assert selected_param.source_storage is not None
    assert selected_param.source_storage.segments == ("SHARED",)
    assert ("Main", "First", "Param") in selected_param.alias_paths


def test_child_instance_effects_mapped_to_callers() -> None:
    project = _project()
    index = project.index
    root_instance = module_contract(project, unit="Main", instance_path="Main")
    assert root_instance.subject_kind is ContractSubjectKind.INSTANCE
    assert root_instance.module_path == ("Main",)
    assert root_instance.instance_path == ("Main",)
    assert root_instance.scope_path == ("Main",)
    child = _child(root_instance, "First")
    assert child.moduletype_name == "ChildType"
    assert child.moduletype_owner == "main"
    assert [binding.formal_name for binding in child.bindings] == ["Param", "Gain", "OutOnly"]
    gain_binding = child.bindings[1]
    assert gain_binding.source_text == "Fixed"
    assert gain_binding.source_storage is not None
    assert gain_binding.source_storage.segments == ("FIXED",)
    assert ("Main", "First", "Gain") in gain_binding.alias_paths
    assert gain_binding.outcome.kind is OutcomeKind.INHERITED
    assert len(child.calls) == 1
    call = child.calls[0]
    assert call.name == "Abs"
    assert call.target == "abs"
    assert call.call_kind == "function"
    assert call.outcome.kind is OutcomeKind.RESOLVED
    assert call.instance_path == ("Main", "First")
    assert call.module_path == ("Main", "First")
    assert len(call.arguments) == 1
    argument = call.arguments[0]
    assert argument.position == 1
    assert argument.kind == "variable"
    assert argument.text == "Gain"
    assert argument.datatype == "integer"
    assert argument.direction == "in"
    assert argument.reference_key == index.definitions_of("Fixed")[0].key
    broken = _child(root_instance, "Broken")
    assert broken.outcome.kind is OutcomeKind.UNRESOLVED
    assert broken.outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    rendered = root_instance.to_text()
    assert "  binding Param Shared" in rendered
    assert "  call Abs target=abs" in rendered
    assert _contract_keys(root_instance.to_json()).isdisjoint(_FORBIDDEN_KEYS)


def test_mapping_resolution_cases_literal_unmapped_unresolved_and_broken() -> None:
    project = _project()
    unmapped = module_contract(project, unit="Main", instance_path="Main/Unmapped")
    assert [item.target_name for item in unmapped.mappings] == ["Gain"]
    unmapped_param = _formal(unmapped, "Param")
    assert unmapped_param.binding.kind is OutcomeKind.UNRESOLVED
    assert unmapped_param.binding.reason is OutcomeReason.SOURCE_MISSING
    assert _formal(unmapped, "Gain").binding.kind is OutcomeKind.INHERITED
    assert _formal(unmapped, "OutOnly").binding.reason is OutcomeReason.SOURCE_MISSING

    literal = module_contract(project, unit="Main", instance_path="Main/Literal")
    literal_mapping = literal.mappings[0]
    assert literal_mapping.target_name == "Param"
    assert literal_mapping.source_kind is MappingSourceKind.LITERAL
    assert literal_mapping.source_literal == 7
    assert literal_mapping.literal_value == 7
    assert literal_mapping.outcome.kind is OutcomeKind.RESOLVED
    assert literal_mapping.source_storage is None
    assert literal_mapping.alias_paths == ()
    assert _formal(literal, "Param").binding.kind is OutcomeKind.RESOLVED

    no_source = module_contract(project, unit="Main", instance_path="Main/NoSource")
    bad_mapping = next(item for item in no_source.mappings if item.target_name == "Gain")
    assert bad_mapping.outcome.kind is OutcomeKind.UNRESOLVED
    assert bad_mapping.outcome.reason is OutcomeReason.SOURCE_UNRESOLVED
    assert bad_mapping.source_storage is None
    assert _formal(no_source, "Gain").binding.kind is OutcomeKind.UNRESOLVED
    unresolved_paths = {(item.kind, item.path) for item in no_source.unresolved}
    assert ("parameter", ("Main", "NoSource", "Gain")) in unresolved_paths
    assert ("variable", ("Main", "NoSource", "Gain")) in unresolved_paths

    broken = module_contract(project, unit="Main", instance_path="Main/Broken")
    assert broken.outcome.kind is OutcomeKind.UNRESOLVED
    assert broken.outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert broken.formals == ()
    assert broken.variables == ()
    assert [(item.target_name, item.selected, item.extra, item.formals_known) for item in broken.mappings] == [
        ("Anything", True, False, False),
        ("Anything", False, False, False),
    ]
    assert broken.mappings[0].outcome.kind is OutcomeKind.UNPROVEN
    assert broken.mappings[0].outcome.reason is OutcomeReason.FORMALS_UNKNOWN
    assert broken.mappings[1].outcome.kind is OutcomeKind.UNRESOLVED
    assert broken.mappings[1].outcome.reason is OutcomeReason.MAPPING_INACTIVE
    assert any(item.kind == "module-instance" for item in broken.unresolved)


def test_formal_filter_errors_project_forms_and_selectors() -> None:
    project = _project()
    index = project.index
    first_filtered = module_contract(project, unit="Main", instance_path="Main/First", formal="param")
    assert [item.name for item in first_filtered.formals] == ["Param"]
    assert [item.target_name for item in first_filtered.mappings] == ["Param"]
    assert "Param" in first_filtered.to_text()

    via_index = module_contract(index, unit="Main")
    assert via_index.to_json() == module_contract(project, unit="Main").to_json()
    via_sequence = module_contract(
        project,
        unit="Main",
        module_path=("Main", "TypeDef:ChildType"),
    )
    assert via_sequence.module_path == ("Main", "TypeDef:ChildType")

    with pytest.raises(ContractQueryError, match="not declared"):
        module_contract(project, unit="Main", instance_path="Main/First", formal="Missing")
    with pytest.raises(ContractQueryError, match="not in the loaded graph"):
        module_contract(project, unit="MissingUnit")
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        module_contract(project, unit="Main", module_path="Main/Missing")
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        module_contract(project, unit="Main", module_path="Main/First")
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        module_contract(project, unit="Main", module_path="Main/TypeDef:RecA")
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        module_contract(project, unit="Main", instance_path="Main/Missing")
    with pytest.raises(ContractOptionError, match="cannot be combined"):
        module_contract(project, unit="Main", module_path="Main", instance_path="Main")
    with pytest.raises(ContractOptionError, match="requires a path"):
        module_contract(project, unit="Main", module_path="")
    with pytest.raises(ContractOptionError, match="requires a path"):
        module_contract(project, unit="Main", instance_path=())
    with pytest.raises(TypeError, match="expected SattLineProject or ProjectIndex"):
        module_contract(invalid_value("not a project"), unit="Main")


def test_budget_exhaustion_is_explicit_and_completed_queries_have_unresolved_rows() -> None:
    project = _project()
    budget = StorageBudget(max_instances=1)
    root_instance = module_contract(project, unit="Main", instance_path="Main", budget=budget)
    assert root_instance.budget_exhausted is True
    assert root_instance.children == ()
    limit = next(item for item in root_instance.unresolved if item.kind == "instances")
    assert limit.outcome.kind is OutcomeKind.UNRESOLVED
    assert limit.outcome.reason is OutcomeReason.BUDGET_LIMIT
    assert limit.detail is not None and "exceeds 1" in limit.detail
    assert root_instance.to_json()["budget_exhausted"] is True

    root_definition = module_contract(project, unit="Main", budget=budget)
    assert root_definition.budget_exhausted is True
    assert any(item.outcome.reason is OutcomeReason.BUDGET_LIMIT for item in root_definition.unresolved)

    child_definition = module_contract(
        project,
        unit="Main",
        module_path="Main/TypeDef:ChildType",
        budget=budget,
    )
    assert child_definition.budget_exhausted is True
    assert any(item.outcome.reason is OutcomeReason.BUDGET_LIMIT for item in child_definition.unresolved)


def test_nested_modules_frames_and_mappings() -> None:
    project = _project(_NESTED_SOURCE)
    root_frame = module_contract(project, unit="Main", module_path="Main/RootFrame")
    assert root_frame.module_path == ("Main", "RootFrame")
    assert root_frame.scope_path == ("Main", "RootFrame")
    assert root_frame.mappings[0].source_kind is MappingSourceKind.GLOBAL
    assert root_frame.mappings[0].source_text == "GLOBAL Shared"
    assert root_frame.mappings[0].outcome.kind is OutcomeKind.INHERITED
    assert root_frame.mappings[0].source_storage is not None
    assert root_frame.mappings[0].source_storage.segments == ("SHARED",)
    assert [child.name for child in root_frame.children] == ["Nested"]
    assert root_frame.children[0].kind == "module"

    nested = module_contract(project, unit="Main", module_path="Main/RootFrame/Nested")
    assert nested.module_kind == "single_module"
    assert _variable(nested, "NL").access is ContractAccessStatus.WRITE
    nested_instance = module_contract(project, unit="Main", instance_path="Main/RootFrame/Nested")
    assert nested_instance.subject_kind is ContractSubjectKind.INSTANCE
    assert nested_instance.instance_path == ("Main", "RootFrame", "Nested")
    assert _variable(nested_instance, "NL").access is ContractAccessStatus.WRITE

    root_frame_instance = module_contract(project, unit="Main", instance_path="Main/RootFrame")
    assert _formal(root_frame_instance, "RFP").binding.kind is OutcomeKind.INHERITED
    assert root_frame_instance.mappings[0].source_text == "GLOBAL Shared"

    outer_definition = module_contract(project, unit="Main", module_path="Main/TypeDef:Outer")
    assert [child.name for child in outer_definition.children] == [
        "InnerFrame",
        "InnerInst",
        "Broken",
    ]
    assert any(
        item.path == ("Main", "OuterInst", "Broken") and item.outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
        for item in outer_definition.unresolved
    )

    outer_instance = module_contract(project, unit="Main", instance_path="Main/OuterInst")
    assert _formal(outer_instance, "P").binding.kind is OutcomeKind.INHERITED
    inner_frame = _child(outer_instance, "InnerFrame")
    assert inner_frame.bindings[0].formal_name == "FP"
    assert inner_frame.bindings[0].source_storage is not None
    assert inner_frame.bindings[0].source_storage.segments == ("SHARED",)
    assert ("Main", "OuterInst", "InnerFrame", "FP") in inner_frame.bindings[0].alias_paths
    inner_type = _child(outer_instance, "InnerInst")
    assert inner_type.moduletype_name == "InnerType"
    assert inner_type.calls[0].name == "Abs"
    assert _child(outer_instance, "Broken").outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE


def test_nested_moduletype_fallback_filter_and_definition() -> None:
    project = _project(_NESTED_SOURCE)
    outer_filtered = module_contract(
        project,
        unit="Main",
        instance_path="Main/OuterInst",
        formal="P",
    )
    assert [item.name for item in outer_filtered.formals] == ["P"]
    assert [item.target_name for item in outer_filtered.mappings] == ["P"]
    assert all(child.bindings == () for child in outer_filtered.children)

    nested_definition = module_contract(
        project,
        unit="Main",
        module_path="Main/TypeDef:Outer/InnerFrame",
    )
    assert _formal(nested_definition, "FP").direction is ContractDirection.UNPROVEN
    assert nested_definition.mappings[0].source_text == "P"
    assert all(item.path != ("Main", "Ghost") for item in nested_definition.unresolved)

    nested_frame_instance = module_contract(
        project,
        unit="Main",
        instance_path="Main/OuterInst/InnerFrame",
    )
    assert nested_frame_instance.module_path == ("Main", "TypeDef:Outer", "InnerFrame")
    assert nested_frame_instance.mappings[0].source_storage is not None
    assert nested_frame_instance.mappings[0].source_storage.segments == ("SHARED",)

    nested_inner_instance = module_contract(
        project,
        unit="Main",
        instance_path="Main/OuterInst/InnerInst",
    )
    assert nested_inner_instance.module_path == ("Main", "TypeDef:InnerType")
    assert _formal(nested_inner_instance, "IP").direction is ContractDirection.INOUT
    assert _formal(nested_inner_instance, "IP").binding.kind is OutcomeKind.INHERITED

    nested_broken = module_contract(
        project,
        unit="Main",
        instance_path="Main/OuterInst/Broken",
    )
    assert nested_broken.outcome.kind is OutcomeKind.UNRESOLVED
    assert nested_broken.outcome.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert any(item.kind == "module-instance" for item in nested_broken.unresolved)

    local_type = module_contract(
        project,
        unit="Main",
        module_path="Main/RootFrame/TypeDef:LocalType",
    )
    assert _formal(local_type, "LP").direction is ContractDirection.UNPROVEN


def test_definition_inside_nested_module_type_scopes_to_runtime_paths() -> None:
    project = _project(_NESTED_MODULE_TYPE_SOURCE)
    nested = module_contract(
        project,
        unit="Main",
        module_path="Main/TypeDef:Outer/TypeDef:Nested",
        unresolved_all=True,
    )
    assert nested.module_path == ("Main", "TypeDef:Outer", "TypeDef:Nested")
    assert nested.scope_path == ("Nested",)
    assert [item.name for item in nested.formals] == ["NP"]
    assert [item.name for item in nested.variables] == ["NV", "NestedGhost"]
    assert [child.name for child in nested.children] == ["InnerFrame"]
    nested_unresolved = {(item.kind, item.path) for item in nested.unresolved}
    assert ("field", ("Main", "OuterInst", "NestInst", "NestedGhost")) in nested_unresolved
    assert ("field", ("Main", "OuterInst", "NestInst", "InnerFrame", "FrameGhost")) in nested_unresolved
    assert all(item.path != ("Main", "Ghost") for item in nested.unresolved)

    frame = module_contract(
        project,
        unit="Main",
        module_path="Main/TypeDef:Outer/TypeDef:Nested/InnerFrame",
        unresolved_all=True,
    )
    assert frame.scope_path == ("Nested", "InnerFrame")
    assert [item.name for item in frame.variables] == ["FL", "FrameGhost"]
    assert [(item.kind, item.path) for item in frame.unresolved] == [
        ("field", ("Main", "OuterInst", "NestInst", "InnerFrame", "FrameGhost"))
    ]
    assert frame.budget_exhausted is False

    info = _resolve_unit(project.index, "Main")
    frame_node = next(
        node for node in info.tree.nodes if node.kind is ModuleNodeKind.FRAME and node.name == "InnerFrame"
    )
    nested_node = next(
        node for node in info.tree.nodes if node.kind is ModuleNodeKind.MODULE_TYPE and node.name == "Nested"
    )
    assert _definition_expansion_scope(info, frame_node) == StorageExpansionScope(
        moduletype_key=nested_node.definition_key,
        relative_path=("InnerFrame",),
    )


def test_duplicate_sibling_instance_without_scope_is_a_query_error() -> None:
    project = _project(_DUPLICATE_SOURCE)
    assert module_contract(project, unit="Main", instance_path="Main/FrameA").subject_name == "FrameA"
    with pytest.raises(ContractQueryError, match="has no lexical scope"):
        module_contract(project, unit="Main", instance_path="Main/FrameA#2")


def test_scope_missing_guards_raise_query_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project()
    nested = _project(_NESTED_SOURCE)
    original = ScopeGraph.scope_at

    def patch_missing(target: tuple[str, ...]) -> None:
        def scope_at(self: ScopeGraph, path: tuple[str, ...] | str) -> ScopePathResolution:
            segments = (path,) if isinstance(path, str) else tuple(path)
            if segments == target:
                outcome = ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.SCOPE_MISSING)
                return ScopePathResolution(outcome=outcome)
            return original(self, path)

        monkeypatch.setattr(ScopeGraph, "scope_at", scope_at)

    patch_missing(("ChildType",))
    with pytest.raises(ContractQueryError, match="has no lexical scope"):
        module_contract(project, unit="Main", module_path="Main/TypeDef:ChildType")

    patch_missing(("ChildType",))
    with pytest.raises(ContractQueryError, match="module type 'ChildType' has no lexical scope"):
        module_contract(project, unit="Main", instance_path="Main/First")

    patch_missing(("Outer", "InnerFrame"))
    with pytest.raises(ContractQueryError, match="has no lexical scope"):
        module_contract(nested, unit="Main", instance_path="Main/OuterInst/InnerFrame")

    patch_missing(("InnerType",))
    with pytest.raises(ContractQueryError, match="module type 'InnerType' has no lexical scope"):
        module_contract(nested, unit="Main", instance_path="Main/OuterInst/InnerInst")


def test_private_contract_helpers_cover_empty_sources_and_duplicate_aliases() -> None:
    def mapping_scope(
        *,
        source_kind: MappingSourceKind = MappingSourceKind.VARIABLE,
        source_path: tuple[str, ...] = ("A",),
        source_literal: int | None = None,
    ) -> ScopeMapping:
        return ScopeMapping(
            target_name="Target",
            target_key="MAIN:Target",
            target_declaration=None,
            target_datatype=None,
            occurrence_index=1,
            source_kind=source_kind,
            source_path=source_path,
            source_literal=source_literal,
            declaring_module="Main",
            caller_module="Main",
            field_offset=(),
            selected=True,
            is_duration=False,
            formals_known=True,
        )

    assert _mapping_source_text(mapping_scope(source_kind=MappingSourceKind.LITERAL, source_literal=7)) == "7"
    assert _mapping_source_text(mapping_scope(source_kind=MappingSourceKind.LITERAL, source_literal=None)) is None
    assert _mapping_source_text(mapping_scope(source_path=())) is None
    assert _mapping_source_text(mapping_scope(source_kind=MappingSourceKind.GLOBAL)) == "GLOBAL A"
    assert _mapping_source_text(mapping_scope()) == "A"

    def location(
        module_path: tuple[str, ...],
        segments: tuple[str, ...],
        aliases: tuple[tuple[str, ...], ...],
    ) -> StorageLocation:
        storage = StorageIdentity(
            owner="MAIN",
            module_path=module_path,
            folded_segments=segments,
            field_offset=FieldPath(),
        )
        return StorageLocation(
            unit="MAIN",
            program="Main",
            library=None,
            storage=storage,
            qualified_path=(*module_path, *segments),
            module_path=module_path,
            variable_path=segments,
            field_path=(),
            datatype="integer",
            modifiers=(),
            const=False,
            state=None,
            definition_key=None,
            alias_paths=aliases,
        )

    source = OutcomeStorage(owner="MAIN", module_path=("Main",), segments=("A",))
    locations = (
        location(("Other",), ("A",), (("Other", "Alias"),)),
        location(("Main",), ("B",), (("Main", "Wrong"),)),
        location(("Main",), ("A", "F"), (("Main", "Alias1"), ("Main", "Alias1"), ("Main", "Alias2"))),
    )
    assert _alias_paths(source, locations) == (("Main", "Alias1"), ("Main", "Alias2"))
    assert _alias_paths(None, locations) == ()
    assert _bool_text(None) == "unknown"
    with pytest.raises(ContractQueryError, match="missing from the project index"):
        _require_definition(_project().index, None)
    with pytest.raises(ContractQueryError, match="missing from the project index"):
        _require_definition(_project().index, "absent-key")
    declaration = ScopeDeclaration(
        name="Missing",
        datatype="integer",
        state=None,
        const=None,
        modifiers=(),
        parameter=True,
        generated=False,
    )
    with pytest.raises(ContractQueryError, match="no source variable"):
        _require_variable(declaration)
    facet = _MappingFacet(
        mapping=mapping_scope(),
        kind=OutcomeKind.RESOLVED,
        reason=OutcomeReason.NONE,
        outcome=None,
        source_text=None,
        literal_value=None,
    )
    with pytest.raises(RuntimeError, match="mapping detail requires a full outcome"):
        _facet_outcome(facet)


def test_definition_children_reject_resolved_child_without_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project()
    info = _resolve_unit(project.index, "Main")
    child = ModuleNode(
        kind=ModuleNodeKind.INSTANCE,
        name="Orphan",
        path=("Main", "Orphan"),
        owner="MAIN",
        origin="Main.s",
        target_key="child-key",
    )

    def facets(index: ProjectIndex, unit_info: _UnitInfo, node: ModuleNode) -> tuple[_DefinitionChildFacet, ...]:
        del index, unit_info, node
        return (
            _DefinitionChildFacet(
                child=child,
                kind=OutcomeKind.RESOLVED,
                reason=OutcomeReason.NONE,
                moduletype_name="ChildType",
                moduletype_owner=None,
            ),
        )

    monkeypatch.setattr(contracts_module, "_definition_child_facets", facets)
    with pytest.raises(RuntimeError, match="resolved module-type child has no owner"):
        _definition_children(project.index, info, info.tree.root)


def test_summary_formal_filter_skips_mappings_for_other_formals() -> None:
    source = _NESTED_SOURCE.replace(
        "      MODULEPARAMETERS\n         FP: integer;\n      LOCALVARIABLES",
        "      MODULEPARAMETERS\n         FP: integer;\n         FP2: integer;\n      LOCALVARIABLES",
    ).replace(
        "      ENDDEF (*InnerFrame*) (FP => P);",
        "      ENDDEF (*InnerFrame*) (FP => P, FP2 => P);",
    )
    project = _project(source)
    contract = module_contract(
        project, unit="Main", module_path="Main/TypeDef:Outer/InnerFrame", formal="FP", summary=True
    )
    assert contract.formals == ()
    assert any(
        item.kind == OutcomeKind.UNPROVEN.value and item.reason == OutcomeReason.PARAMETER_UNRESOLVED.value
        for item in contract.summary.outcomes
    )


def test_contract_module_source_is_lightweight_and_reuses_public_surfaces() -> None:
    project = _project()
    index = project.index
    contract = module_contract(project, unit="Main", instance_path="Main/First")
    assert "Param" in contract.to_text()
    assert isinstance(contract.to_text(), str)
    assert index.definitions_for("Main")
    assert index.references_for("Main")
    assert any(access.role is AccessRole.MAPPING_TARGET for access in index.accesses_for("Main"))
    assert Path(__file__).exists()


def test_definition_and_instance_scopes_isolate_budget_and_unresolved_rows() -> None:
    project = _project(_scoped_source())
    index = project.index
    budget = StorageBudget(max_instances=1)

    full = index.storage_expansion("Main", budget=budget)
    assert full.budget_exhausted is True
    pruned = index.storage_expansion("Main", scope=StorageExpansionScope(paths=(("Other",),)))
    assert pruned.inventory.instances == ()
    assert pruned.budget_exhausted is False

    small_definition = module_contract(project, unit="Main", module_path="Main/Small", budget=budget)
    assert small_definition.budget_exhausted is False
    assert small_definition.unresolved == ()
    assert "summary unresolved reason" not in small_definition.to_text()

    small_instance = module_contract(project, unit="Main", instance_path="Main/Small", budget=budget)
    assert small_instance.budget_exhausted is False
    assert small_instance.unresolved == ()

    single_definition = module_contract(project, unit="Main", module_path="Main/Single", budget=budget)
    assert single_definition.budget_exhausted is False
    assert single_definition.module_kind == "single_module"
    single_instance = module_contract(project, unit="Main", instance_path="Main/Single", budget=budget)
    assert single_instance.budget_exhausted is False
    assert _variable(single_instance, "SingleValue").initializer == 0

    first = module_contract(project, unit="Main", instance_path="Main/First", budget=budget)
    assert first.budget_exhausted is False
    assert first.to_json()["budget_exhausted"] is False

    child_type_definition = module_contract(project, unit="Main", module_path="Child", budget=budget)
    assert child_type_definition.budget_exhausted is False
    assert child_type_definition.moduletype_name == "Child"

    root_definition = module_contract(project, unit="Main", budget=budget)
    assert root_definition.budget_exhausted is True
    assert any(item.outcome.reason is OutcomeReason.BUDGET_LIMIT for item in root_definition.unresolved)
    root_instance = module_contract(project, unit="Main", instance_path="Main", budget=budget)
    assert root_instance.budget_exhausted is True
    assert root_instance.children == ()

    depth_contract = module_contract(project, unit="Main", budget=StorageBudget(max_depth=1))
    assert depth_contract.budget_exhausted is True
    assert any(item.kind == "depth" for item in depth_contract.unresolved)


def test_selectors_and_formal_validated_before_storage_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _project()
    calls: list[str] = []

    def fail(*args: object, **kwargs: object) -> object:
        calls.append("expanded")
        raise AssertionError("storage expansion must not run")

    monkeypatch.setattr(ProjectIndex, "storage_expansion", fail)
    cases: tuple[tuple[Callable[[], ModuleContract], str], ...] = (
        (
            lambda: module_contract(project, unit="Main", module_path="Main/TypeDef:ChildType", formal="Missing"),
            "not declared",
        ),
        (
            lambda: module_contract(project, unit="Main", instance_path="Main/First", formal="Missing"),
            "not declared",
        ),
        (
            lambda: module_contract(project, unit="Main", instance_path="Main/Broken", formal="Param"),
            "not declared",
        ),
        (lambda: module_contract(project, unit="Main", module_path="Main/Missing"), "not in the loaded project"),
        (lambda: module_contract(project, unit="Main", instance_path="Main/Missing"), "not in the loaded project"),
        (lambda: module_contract(project, unit="Main", instance_path="Wrong/First"), "not in the loaded project"),
        (lambda: module_contract(project, unit="Main", module_path=""), "requires a path"),
    )
    for call, message in cases:
        with pytest.raises((ContractQueryError, ContractOptionError), match=message):
            call()
    assert calls == []


def test_module_type_name_selectors_and_unmatched_errors() -> None:
    project = _project()
    for selector in ("ChildType", "TypeDef:ChildType", "Main/ChildType", "Main/TypeDef:ChildType"):
        contract = module_contract(project, unit="Main", module_path=selector)
        assert contract.module_path == ("Main", "TypeDef:ChildType")
        assert contract.moduletype_name == "ChildType"
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        module_contract(project, unit="Main", module_path="MissingType")


def test_summary_outcomes_and_moduletype_nested_selectors() -> None:
    project = _project(_NESTED_SOURCE)
    instance = module_contract(project, unit="Main", instance_path="Main/OuterInst")
    counts = {(item.kind, item.reason): item.count for item in instance.summary.outcomes}
    assert counts[("resolved", "none")] >= 1
    assert any(item.count > 0 for item in instance.summary.outcomes)
    nested_definition = module_contract(project, unit="Main", module_path="Main/TypeDef:Outer/InnerFrame")
    assert nested_definition.subject_kind is ContractSubjectKind.DEFINITION
    assert nested_definition.module_path == ("Main", "TypeDef:Outer", "InnerFrame")


def test_unresolved_summary_limits_and_full_detail() -> None:
    project = _project(_many_unresolved_source(120))
    contract = module_contract(project, unit="Main")
    assert contract.unresolved_total > 100
    assert len(contract.unresolved) == DEFAULT_UNRESOLVED_LIMIT
    assert contract.unresolved_truncated is True
    groups = {group.reason: group.count for group in contract.unresolved_summary}
    assert groups["unknown_datatype"] >= 120
    assert sum(groups.values()) == contract.unresolved_total
    assert contract.summary.unresolved_total == contract.unresolved_total
    assert contract.summary.unresolved_shown == len(contract.unresolved)
    assert contract.summary.unresolved_truncated is True
    assert contract.summary.budget_exhausted is False
    assert contract.summary.unresolved_by_reason == contract.unresolved_summary
    assert any(
        item.kind == "unresolved" and item.reason == "unknown_datatype" and item.count >= 120
        for item in contract.summary.outcomes
    )
    all_rows = module_contract(project, unit="Main", unresolved_all=True)
    assert len(all_rows.unresolved) == all_rows.unresolved_total
    assert all_rows.unresolved_truncated is False
    assert all_rows.summary.unresolved_shown == all_rows.unresolved_total
    assert len(str(contract.to_json())) < len(str(all_rows.to_json()))
    assert "unresolved shown 10 of" in contract.to_text()

    limited = module_contract(project, unit="Main", unresolved_limit=5)
    assert len(limited.unresolved) == 5
    assert limited.unresolved_total == contract.unresolved_total
    assert limited.unresolved_summary == contract.unresolved_summary
    assert limited.summary.unresolved_shown == 5
    assert limited.summary.unresolved_truncated is True

    only_summary_rows = module_contract(project, unit="Main", unresolved_limit=0)
    assert only_summary_rows.unresolved == ()
    assert only_summary_rows.summary.unresolved_shown == 0
    assert only_summary_rows.to_text().count("unresolved shown 0 of") == 1


def test_unresolved_summary_mode_and_option_errors() -> None:
    project = _project(_many_unresolved_source(120))
    contract = module_contract(project, unit="Main")
    summary_only = module_contract(project, unit="Main", summary=True)
    assert summary_only.formals == ()
    assert summary_only.variables == ()
    assert summary_only.mappings == ()
    assert summary_only.children == ()
    assert summary_only.unresolved == ()
    assert summary_only.unresolved_summary == contract.unresolved_summary
    assert summary_only.summary.outcomes == contract.summary.outcomes
    assert summary_only.summary.unresolved_shown == 0
    assert len(str(summary_only.to_json())) < 10_000

    summary_shown = module_contract(project, unit="Main", summary=True, show_unresolved=True)
    assert summary_shown.formals == ()
    assert len(summary_shown.unresolved) == DEFAULT_UNRESOLVED_LIMIT
    assert summary_shown.summary.unresolved_shown == DEFAULT_UNRESOLVED_LIMIT

    summary_all = module_contract(project, unit="Main", summary=True, unresolved_all=True)
    assert len(summary_all.unresolved) == summary_all.unresolved_total
    assert summary_all.unresolved_truncated is False

    with pytest.raises(ContractOptionError, match="0 or greater"):
        module_contract(project, unit="Main", unresolved_limit=-1)
    with pytest.raises(ContractOptionError, match="cannot be combined"):
        module_contract(project, unit="Main", unresolved_all=True, unresolved_limit=1)
    with pytest.raises(ContractOptionError, match="must be 'reason'"):
        module_contract(project, unit="Main", unresolved_group_by="kind")


_SUMMARY_OPTION_CASES: tuple[dict[str, object], ...] = (
    {},
    {"show_unresolved": True},
    {"unresolved_all": True},
    {"unresolved_limit": 0},
    {"unresolved_limit": 2},
)


def _summary_projection(full: ModuleContract, *, keep_unresolved: bool) -> ModuleContract:
    shown = full.unresolved if keep_unresolved else ()
    truncated = len(shown) < full.unresolved_total
    summary_value = ContractSummary(
        outcomes=full.summary.outcomes,
        unresolved_by_reason=full.unresolved_summary,
        unresolved_total=full.unresolved_total,
        unresolved_shown=len(shown),
        unresolved_truncated=truncated,
        budget_exhausted=full.budget_exhausted,
    )
    return replace(
        full,
        formals=(),
        variables=(),
        mappings=(),
        children=(),
        unresolved=shown,
        unresolved_summary=full.unresolved_summary,
        unresolved_total=full.unresolved_total,
        unresolved_truncated=truncated,
        summary=summary_value,
    )


def _assert_summary_projects_full(
    project: SattLineProject,
    *,
    unit: str,
    module_path: str | tuple[str, ...] | None = None,
    instance_path: str | tuple[str, ...] | None = None,
    formal: str | None = None,
    budget: StorageBudget | None = None,
) -> None:
    for options in _SUMMARY_OPTION_CASES:
        show_unresolved = bool(options.get("show_unresolved", False))
        unresolved_all = bool(options.get("unresolved_all", False))
        unresolved_limit = options.get("unresolved_limit")
        if unresolved_limit is not None and not isinstance(unresolved_limit, int):
            raise AssertionError("unresolved_limit test option must be an int")
        keep_unresolved = show_unresolved or unresolved_all or unresolved_limit is not None
        full = module_contract(
            project,
            unit=unit,
            module_path=module_path,
            instance_path=instance_path,
            formal=formal,
            budget=budget,
            summary=False,
            show_unresolved=show_unresolved,
            unresolved_all=unresolved_all,
            unresolved_limit=unresolved_limit,
        )
        expected = _summary_projection(full, keep_unresolved=keep_unresolved)
        summary = module_contract(
            project,
            unit=unit,
            module_path=module_path,
            instance_path=instance_path,
            formal=formal,
            budget=budget,
            summary=True,
            show_unresolved=show_unresolved,
            unresolved_all=unresolved_all,
            unresolved_limit=unresolved_limit,
        )
        assert summary == expected
        assert summary.to_json() == expected.to_json()


def test_summary_contract_is_exact_projection_across_subjects() -> None:
    projects = (
        _project(),
        _project(_NESTED_SOURCE),
        _project(_NESTED_MODULE_TYPE_SOURCE),
        _project(_many_unresolved_source(12)),
        _project(_scoped_source(4)),
    )
    checked = 0
    for project in projects:
        for definition in project.index.definitions:
            if definition.kind.value not in {"moduletype", "program"} or definition.span is None:
                continue
            _assert_summary_projects_full(
                project,
                unit=definition.program,
                module_path=definition.module_path,
            )
            checked += 1
        for instance in project.index.storage_expansion().inventory.instances:
            if not instance.path:
                continue
            _assert_summary_projects_full(
                project,
                unit=instance.program,
                instance_path=instance.path,
            )
            checked += 1
    assert checked > 0


def _test_selector_option(value: object, label: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise AssertionError(f"{label} test option must be a string selector")


def test_summary_contract_formal_filters_and_budgets_match_full_projection() -> None:
    main = _project()
    nested = _project(_NESTED_SOURCE)
    nested_types = _project(_NESTED_MODULE_TYPE_SOURCE)
    small_budget = StorageBudget(max_instances=1)
    cases: tuple[tuple[SattLineProject, dict[str, object]], ...] = (
        (main, {"unit": "Main"}),
        (main, {"unit": "Main", "budget": small_budget}),
        (main, {"unit": "Main", "budget": StorageBudget(max_depth=1)}),
        (main, {"unit": "Main", "module_path": "Main/TypeDef:ChildType", "formal": "Param"}),
        (main, {"unit": "Main", "module_path": "ChildType", "formal": "Gain", "budget": small_budget}),
        (main, {"unit": "Main", "instance_path": "Main/First", "formal": "Param"}),
        (nested, {"unit": "Main", "instance_path": "Main/OuterInst"}),
        (nested, {"unit": "Main", "instance_path": "Main/OuterInst", "formal": "P"}),
        (nested, {"unit": "Main", "module_path": "Main/TypeDef:Outer/InnerFrame", "formal": "FP"}),
        (nested, {"unit": "Main", "instance_path": "Main/OuterInst", "budget": small_budget}),
        (nested_types, {"unit": "Main", "module_path": "Main/TypeDef:Outer/TypeDef:Nested", "formal": "NP"}),
        (nested_types, {"unit": "Main", "module_path": "Main/TypeDef:Outer/TypeDef:Nested", "budget": small_budget}),
    )
    for project, options in cases:
        unit = options["unit"]
        module_path = _test_selector_option(options.get("module_path"), "module_path")
        instance_path = _test_selector_option(options.get("instance_path"), "instance_path")
        formal = options.get("formal")
        budget = options.get("budget")
        if not isinstance(unit, str):
            raise AssertionError("unit test option must be a str")
        if formal is not None and not isinstance(formal, str):
            raise AssertionError("formal test option must be a str")
        if budget is not None and not isinstance(budget, StorageBudget):
            raise AssertionError("budget test option must be a StorageBudget")
        _assert_summary_projects_full(
            project,
            unit=unit,
            module_path=module_path,
            instance_path=instance_path,
            formal=formal,
            budget=budget,
        )


def test_summary_path_skips_discarded_detail_builders(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(_NESTED_SOURCE)

    def fail(*args: object, **kwargs: object) -> object:
        raise AssertionError("summary path built discarded detail")

    for name in (
        "_alias_paths",
        "_child_binding",
        "_contract_call",
        "_definition_children",
        "_instance_children",
        "_mapping_rows",
        "_variables",
    ):
        monkeypatch.setattr(contracts_module, name, fail)
    root = module_contract(project, unit="Main", summary=True)
    assert root.formals == ()
    assert root.variables == ()
    assert root.mappings == ()
    assert root.children == ()
    instance = module_contract(project, unit="Main", instance_path="Main/OuterInst", summary=True)
    assert instance.formals == ()
    assert instance.variables == ()
    assert instance.mappings == ()
    assert instance.children == ()
    shown = module_contract(project, unit="Main", summary=True, show_unresolved=True)
    assert shown.formals == ()
    assert shown.unresolved
    assert shown.summary.unresolved_shown == len(shown.unresolved)


def test_contract_selector_helper_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project()
    inner = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="InnerType",
        path=("Main", "TypeDef:Outer", "TypeDef:InnerType"),
        owner="MAIN",
        origin="Main.s",
    )
    root = ModuleNode(
        kind=ModuleNodeKind.ROOT,
        name="Main",
        path=("Main",),
        owner="MAIN",
        origin="Main.s",
    )
    tree = ModuleTree(root=root, nodes=(root, inner))
    assert _find_module_node(tree, parse_module_selector("InnerType")) is inner
    assert _find_module_node(tree, parse_module_selector("Missing")) is None

    dup_nodes = (
        ModuleNode(kind=ModuleNodeKind.MODULE, name="FrameA", path=("Main", "FrameA"), owner="MAIN", origin="Main.s"),
        ModuleNode(kind=ModuleNodeKind.MODULE, name="FrameA", path=("Main", "FrameA"), owner="MAIN", origin="Main.s"),
        ModuleNode(
            kind=ModuleNodeKind.MODULE, name="FrameA#2", path=("Main", "FrameA#2"), owner="MAIN", origin="Main.s"
        ),
    )
    container = ModuleNode(
        kind=ModuleNodeKind.ROOT,
        name="Main",
        path=("Main",),
        owner="MAIN",
        origin="Main.s",
        children=dup_nodes,
    )
    labels = [label for label, _child in _runtime_children(container)]
    assert labels == ["FRAMEA", "FRAMEA#3", "FRAMEA#2"]

    index = project.index
    assert _runtime_children(root) == ()
    unit_info = _resolve_unit(index, "Main")
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        _resolve_instance_subject(index, unit_info, ModuleSelector(display="", parts=()))
    subject = _resolve_instance_subject(index, unit_info, parse_module_selector("Main/Broken"))
    assert subject.scope_owner is None

    synthetic_moduletype = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="NoKey",
        path=("Main", "TypeDef:NoKey"),
        owner="MAIN",
        origin="Main.s",
    )
    assert _definition_expansion_scope(unit_info, synthetic_moduletype) == StorageExpansionScope(
        paths=(("Main", "TypeDef:NoKey"),)
    )
    synthetic_frame = ModuleNode(
        kind=ModuleNodeKind.FRAME,
        name="Inner",
        path=("Main", "TypeDef:Missing", "Inner"),
        owner="MAIN",
        origin="Main.s",
    )
    assert _definition_expansion_scope(unit_info, synthetic_frame) == StorageExpansionScope(
        paths=(("Main", "TypeDef:Missing", "Inner"),)
    )
    assert _path_has_prefix(("Main",), ("Main", "First")) is False

    empty_expansion = StorageExpansion(
        inventory=StorageInventory(instances=(), locations=(), unresolved=()),
        calls=(),
        assignments=(),
    )
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        _instance_contract(index, unit_info, empty_expansion, parse_module_selector("Main/First"))
    with pytest.raises(ContractQueryError, match="not in the loaded project"):
        _instance_contract_summary(
            index,
            unit_info,
            empty_expansion,
            parse_module_selector("Main/First"),
            formal=None,
            unresolved_limit=None,
            unresolved_all=False,
            show_unresolved=False,
        )

    odd_node = ModuleNode(
        kind=ModuleNodeKind.RECORD,
        name="Rec",
        path=("Main", "TypeDef:Rec"),
        owner="MAIN",
        origin="Main.s",
    )
    assert _instance_subject_for_node(index, odd_node).scope_owner is None
    absent_target = ModuleNode(
        kind=ModuleNodeKind.INSTANCE,
        name="Broken",
        path=("Main", "Broken"),
        owner="MAIN",
        origin="Main.s",
        target_key="missing-key",
    )
    assert _moduletype_target_node(index, absent_target) is None

    first_node = next(
        node for node in unit_info.tree.nodes if node.name == "First" and node.kind is ModuleNodeKind.INSTANCE
    )
    assert first_node.target_key is not None
    monkeypatch_target = ModuleNode(
        kind=ModuleNodeKind.INSTANCE,
        name="Orphan",
        path=("Main", "Orphan"),
        owner="MAIN",
        origin="Main.s",
        target_key=first_node.target_key,
    )
    synthetic_root = ModuleNode(
        kind=ModuleNodeKind.ROOT,
        name="Main",
        path=("Main",),
        owner="MAIN",
        origin="Main.s",
        children=(),
    )
    empty_tree = ModuleTree(root=synthetic_root, nodes=(synthetic_root,))

    def empty_module_tree(_unit: str) -> ModuleTree:
        return empty_tree

    monkeypatch.setattr(index, "module_tree", empty_module_tree)
    assert _moduletype_target_node(index, monkeypatch_target) is None

    skipped_fact = StorageUnresolvedFact(
        unit="MAIN",
        program="Main",
        path=("Other",),
        kind="field",
        reason=StorageUnresolvedReason.UNKNOWN_DATATYPE,
        detail=None,
    )
    skipped_expansion = StorageExpansion(
        inventory=StorageInventory(instances=(), locations=(), unresolved=(skipped_fact,)),
        calls=(),
        assignments=(),
    )
    assert _unresolved_rows(skipped_expansion, (("Main", "First"),)) == ()
    assert _definition_unresolved_prefixes(unit_info, skipped_expansion, synthetic_frame) == (synthetic_frame.path,)
    assert _definition_unresolved_prefixes(unit_info, skipped_expansion, synthetic_moduletype) == (
        synthetic_moduletype.path,
    )


def test_module_selector_helpers_cover_frames_and_nested_enclosing_types() -> None:
    root = ModuleNode(
        kind=ModuleNodeKind.ROOT,
        name="Main",
        path=("Main",),
        owner="MAIN",
        origin="Main.s",
    )
    frame = ModuleNode(
        kind=ModuleNodeKind.FRAME,
        name="FrameOnly",
        path=("Main", "Outer", "FrameOnly"),
        owner="MAIN",
        origin="Main.s",
    )
    frame_tree = ModuleTree(root=root, nodes=(root, frame))
    assert _find_module_node(frame_tree, parse_module_selector("FrameOnly")) is frame
    outer_type = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="Outer",
        path=("Main", "TypeDef:Outer"),
        owner="MAIN",
        origin="Main.s",
        definition_key="outer-key",
    )
    nested_type = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="Nested",
        path=("Main", "TypeDef:Outer", "TypeDef:Nested"),
        owner="MAIN",
        origin="Main.s",
        definition_key="nested-key",
    )
    sibling_type = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="Sibling",
        path=("Main", "TypeDef:Sibling"),
        owner="MAIN",
        origin="Main.s",
        definition_key="sibling-key",
    )
    nested_frame = ModuleNode(
        kind=ModuleNodeKind.FRAME,
        name="InnerFrame",
        path=("Main", "TypeDef:Outer", "TypeDef:Nested", "InnerFrame"),
        owner="MAIN",
        origin="Main.s",
    )
    nested_info = _UnitInfo(
        unit_key="MAIN",
        program="Main",
        library=None,
        source="main.s",
        file="Main.s",
        tree=ModuleTree(root=root, nodes=(root, outer_type, nested_type, nested_type, sibling_type, nested_frame)),
    )
    enclosing = _enclosing_moduletype_node(nested_info, nested_frame)
    assert enclosing == (nested_type, ("InnerFrame",))


def test_formal_prevalidation_handles_missing_lexical_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project()
    original = ScopeGraph.scope_at

    def missing(target: tuple[str, ...]) -> None:
        def patched(self: ScopeGraph, path: tuple[str, ...] | str) -> ScopePathResolution:
            segments = (path,) if isinstance(path, str) else tuple(path)
            if segments == target:
                outcome = ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.SCOPE_MISSING)
                return ScopePathResolution(outcome=outcome)
            return original(self, path)

        monkeypatch.setattr(ScopeGraph, "scope_at", patched)

    missing(("ChildType",))
    with pytest.raises(ContractQueryError, match="has no lexical scope"):
        module_contract(project, unit="Main", module_path="Main/TypeDef:ChildType", formal="Param")
    with pytest.raises(ContractQueryError, match="not declared"):
        module_contract(project, unit="Main", instance_path="Main/First", formal="Param")


def test_subject_depth_is_relative_and_support_budget_is_ignored() -> None:
    source = _MAIN_SOURCE.replace(
        "   RecA = RECORD DateCode_ 1\n      Value: real OpSave;\n   ENDDEF (*RecA*);",
        "   Leaf = RECORD DateCode_ 1\n      F: integer;\n   ENDDEF (*Leaf*);\n"
        "   Mid = RECORD DateCode_ 2\n      Inner: Leaf;\n   ENDDEF (*Mid*);",
    )
    source = source.replace("   Holder: RecA;", "   Deep: Mid;").replace("   Ghost: NoSuchRecord;\n", "")
    project = _project(source)
    budget = StorageBudget(max_depth=1)
    contract = module_contract(project, unit="Main", instance_path="Main/First", budget=budget)
    assert contract.budget_exhausted is False
    assert contract.unresolved == ()
    root_contract = module_contract(project, unit="Main", budget=budget)
    assert root_contract.budget_exhausted is True
    assert any(item.kind == "depth" for item in root_contract.unresolved)


def test_scoped_storage_expansion_without_definition_key_map() -> None:
    project = _project()
    program = project.get("Main")
    records, _moduletypes = unit_declarations(program.code)
    unit = StorageUnitInput(
        mapping_key="main",
        unit_key=UnitIdentity.of("Main").key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )
    programs = {"main": program}
    entries = dependency_entries_from_programs(programs)
    resolver = moduletype_resolver(
        programs,
        {key: tuple(owners) for key, owners in entries.items()},
        dependency_entries=entries,
    )
    expansion = build_storage_expansion(
        [unit],
        moduletype_resolver=resolver,
        definition_key_for_location=None,
        definition_key_for_node=None,
        targets=("main",),
        scope=StorageExpansionScope(paths=(("Main", "First"),)),
    )
    assert any(instance.path == ("Main", "First") for instance in expansion.inventory.instances)
    assert expansion.inventory.unresolved == ()


def test_recursive_moduletype_is_skipped_in_unrelated_discovery_scope() -> None:
    source = (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-06-19-12:00:00.000, name: Main"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "TYPEDEFINITIONS\n"
        "   Loop = MODULEDEFINITION DateCode_ 1\n"
        "   SUBMODULES\n"
        "      Inner Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Loop*);\n"
        "   Target = MODULEDEFINITION DateCode_ 2\n"
        "   LOCALVARIABLES\n"
        "      TV: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Target*);\n"
        "LOCALVARIABLES\n"
        "   RootVar: integer := 0;\n"
        "SUBMODULES\n"
        "   A Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop;\n"
        "   T Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Target;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    project = _project(source)
    target_contract = module_contract(project, unit="Main", module_path="Target")
    assert target_contract.moduletype_name == "Target"
    assert target_contract.budget_exhausted is False
    assert target_contract.unresolved == ()
    loop_contract = module_contract(project, unit="Main", module_path="Loop")
    assert any(item.outcome.reason is OutcomeReason.MODULE_TYPE_CYCLE for item in loop_contract.unresolved)
