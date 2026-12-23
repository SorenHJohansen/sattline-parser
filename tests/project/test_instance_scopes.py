"""Public concrete-instance scope, resolution, and occurrence views."""

from __future__ import annotations

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import ScalarDatatype, Variable
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.walk import unit_declarations
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.project import (
    ConcreteInstanceScope,
    ConcreteInstanceScopes,
    InstanceAssignmentOccurrence,
    InstanceBindingResolution,
    InstanceCallOccurrence,
    InstanceReferenceOccurrence,
    InstanceScopeResolution,
    InstanceVariableResolution,
    ProjectIndex,
    ResolvedParameterBinding,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
    StorageExpansion,
    StorageExpansionScope,
    StorageInstanceKind,
    StorageInventory,
    StorageUnresolvedReason,
    instance_scopes,
    module_contract,
)
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.resolution import dependency_entries_from_programs, moduletype_resolver
from sattline_parser.project.storage import StorageUnitInput, build_storage_expansion
from sattline_parser.semantics import MappingSourceKind, ScopeMapping
from sattline_parser.validation.type_graph import TypeGraph

_MAIN_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Rec = RECORD DateCode_ 1
      Value: integer;
   ENDDEF (*Rec*);
TYPEDEFINITIONS
   Inner = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      IP: integer;
   LOCALVARIABLES
      InnerLocal: integer State := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Inner COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      InnerLocal = IP;
      Abs(IP);
   ENDDEF (*Inner*);
TYPEDEFINITIONS
   Outer = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      P: integer;
   LOCALVARIABLES
      OuterLocal: integer := 0;
   SUBMODULES
      InnerInst Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : Inner ( IP => P );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Outer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OuterLocal = P;
      Abs(P);
   ENDDEF (*Outer*);
TYPEDEFINITIONS
   Writer = MODULEDEFINITION DateCode_ 4
   MODULEPARAMETERS
      Data: AnyType;
      Count: integer;
      GlobalIn: integer;
      MissingIn: integer;
   LOCALVARIABLES
      LocalVal: integer State := 0;
   SUBMODULES
      FrameA Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 5 ( Frame_Module )
      MODULEPARAMETERS
         FrameParam: integer;
      LOCALVARIABLES
         FrameLocal: integer OpSave := 0;
      ModuleDef
      ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
      ModuleCode
      EQUATIONBLOCK FrameA COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
         FrameLocal = FrameParam;
      ENDDEF (*FrameA*) ( FrameParam => Count );
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Writer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      LocalVal = Count;
      Abs(Data);
      Abs(GlobalIn);
      Abs(MissingIn);
      Abs(LocalVal);
   ENDDEF (*Writer*);
LOCALVARIABLES
   A: Rec;
   B: Rec;
   Count: integer := 0;
   GlobalValue: integer State := 0;
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer (
      Data => A,
      Count => Count,
      GlobalIn => GLOBAL GlobalValue,
      MissingIn => MissingVar);
   Second Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer (
      Data => B.Value,
      Count => Count,
      GlobalIn => Count,
      MissingIn => 3);
   OuterInst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Outer ( P => Count );
   Single Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 6
   LOCALVARIABLES
      SingleValue: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK SingleMod COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      SingleValue = 1;
   ENDDEF (*Single*);
   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Count = Abs(Count);
ENDDEF (*BasePicture*);
"""

_RECURSIVE_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Loop = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      LP: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Loop COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Abs(LP);
   SUBMODULES
      Self Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : Loop ( LP => LP );
   ENDDEF (*Loop*);
LOCALVARIABLES
   Count: integer := 0;
SUBMODULES
   Outer Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Loop ( LP => Count );
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_UNRESOLVED_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Rec = RECORD DateCode_ 1
      Value: integer;
   ENDDEF (*Rec*);
TYPEDEFINITIONS
   Helper = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Data: AnyType;
      Count: integer;
      Flag: boolean;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Helper COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Abs(Data);
      Abs(Count);
      Abs(Flag);
      Abs(1);
   ENDDEF (*Helper*);
LOCALVARIABLES
   A: Rec;
   Count: integer := 0;
   Flag: boolean := False;
   RecCycle: NoSuchRecord;
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper (
      Data => MissingSource,
      Count => Count,
      Flag => Count);
   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def _project(source: str = _MAIN_SOURCE) -> SattLineProject:
    return SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )


def _main() -> SattLineProject:
    return _project(_MAIN_SOURCE)


def _storage_key(
    resolution: InstanceVariableResolution | InstanceBindingResolution,
) -> tuple[object, ...] | None:
    storage = resolution.storage
    if storage is None:
        return None
    return (
        storage.owner,
        tuple(storage.module_path),
        tuple(storage.segments),
        tuple(storage.field_offset),
    )


def _binding_key(binding: ResolvedParameterBinding) -> tuple[object, ...] | None:
    source_storage = binding.source_storage
    if source_storage is None:
        return None
    return (
        source_storage.owner or None,
        tuple(source_storage.module_path),
        tuple(source_storage.folded_segments),
        tuple(source_storage.field_offset.folded_segments),
    )


def test_concrete_scope_paths_and_metadata() -> None:
    project = _main()
    index = project.index
    scopes = project.instance_scopes("Main")
    assert isinstance(scopes, ConcreteInstanceScopes)
    assert scopes is index.instance_scopes("main")
    assert scopes is instance_scopes(project, unit="MAIN")
    assert scopes.expansion is index.storage_expansion("Main")
    assert scopes.budget_exhausted is False
    assert scopes.unresolved
    assert any(
        fact.path[-1] == "MissingIn" and fact.reason is StorageUnresolvedReason.PARAMETER_UNRESOLVED
        for fact in scopes.unresolved
    )
    assert [scope.instance_path for scope in scopes.scopes] == [
        ("Main",),
        ("Main", "First"),
        ("Main", "First", "FrameA"),
        ("Main", "Second"),
        ("Main", "Second", "FrameA"),
        ("Main", "OuterInst"),
        ("Main", "OuterInst", "InnerInst"),
        ("Main", "Single"),
    ]
    assert {scope.kind for scope in scopes.scopes} == {
        StorageInstanceKind.PROGRAM,
        StorageInstanceKind.MODULE_TYPE,
        StorageInstanceKind.FRAME,
        StorageInstanceKind.MODULE,
    }
    first = scopes.scope_at(("Main", "First"))
    assert isinstance(first, InstanceScopeResolution)
    assert first.kind is OutcomeKind.RESOLVED
    assert first.reason is OutcomeReason.NONE
    assert first.resolved is True
    assert first.owner == "MAIN"
    assert first.library is None
    assert first.path == ("Main", "First")
    assert isinstance(first.scope, ConcreteInstanceScope)
    scope = first.scope
    assert scope.display_path == "Main.First"
    assert scope.owning_unit == "MAIN"
    assert scope.unit == "MAIN"
    assert scope.program == "Main"
    assert scope.source_program == "Main"
    assert scope.source_unit == "MAIN"
    assert scope.module_path == ("Main", "First")
    assert scope.name == "First"
    assert scope.moduletype_name == "Writer"
    assert scope.moduletype_key is not None
    assert scope.moduletype_owner is not None
    assert scope.span is not None
    assert [parameter.name for parameter in scope.parameters] == ["Data", "Count", "GlobalIn", "MissingIn"]
    assert "LOCALVAL" in scope.declarations
    assert [mapping.target_name for mapping in scope.mappings] == ["Data", "Count", "GlobalIn", "MissingIn"]
    assert scopes.scope_at("Main/First").scope is scope
    assert scopes.scope_at("main/first").scope is scope
    empty = scopes.scope_at(())
    assert empty.kind is OutcomeKind.UNRESOLVED
    assert empty.path == ()


def test_concrete_variable_resolution_mappings_and_unresolved() -> None:
    scopes = _main().instance_scopes("Main")
    second = scopes.resolve_variable(("Main", "Second"), "Data")
    first_data = scopes.resolve_variable(("Main", "First"), VarRef("Data", span=None))
    assert first_data.resolved is True
    assert first_data.kind is OutcomeKind.INHERITED
    assert first_data.reason is OutcomeReason.NONE
    assert first_data.declaration is not None
    assert first_data.declaration.name == "Data"
    assert first_data.declaration_key is not None
    assert first_data.declaration_unit == "MAIN"
    assert first_data.declaration_path == ("Main", "First")
    assert first_data.owning_unit == "MAIN"
    assert first_data.module_path == ("Main",)
    assert first_data.display_path == "Main.A"
    assert first_data.reference_display_path == "Main.First.Data"
    assert first_data.field_path == ()
    assert first_data.datatype == "Rec"
    assert first_data.mapping is not None
    assert first_data.mapping.target_name == "Data"
    assert first_data.mapping_text == "A"
    assert first_data.alias_depth == 1
    assert len(first_data.alias_chain) == 1
    assert first_data.literal_value is None
    assert first_data.converted is False
    assert first_data.parameter_binding is not None
    assert first_data.parameter_binding.source_text == "A"
    assert first_data.source_storage == first_data.storage
    assert first_data.storage is not None
    assert first_data.storage.owner == "MAIN"
    assert first_data.storage.library is None

    assert second.kind is OutcomeKind.INHERITED
    assert second.display_path == "Main.B.Value"
    assert second.field_path == ("Value",)
    assert second.datatype == "integer"
    assert second.mapping is not None
    assert second.mapping_text == "B.Value"
    assert second.parameter_binding is not None
    assert second.parameter_binding.source_text == "B.Value"
    assert _storage_key(second) == _binding_key(second.parameter_binding)
    assert scopes.resolve_variable(("Main", "Second"), "Data.Value").outcome.reason is OutcomeReason.UNKNOWN_FIELD
    assert scopes.resolve_variable(("Main", "Second"), "Data.Value").resolved is False


def test_local_unresolved_and_literal_instance_variables() -> None:
    scopes = _main().instance_scopes("Main")
    local = scopes.resolve_variable(("Main", "First"), "LocalVal")
    assert local.kind is OutcomeKind.RESOLVED
    assert local.display_path == "Main.First.LocalVal"
    assert local.field_path == ()
    assert local.mapping is None
    assert local.mapping_text is None
    assert local.declaration is not None
    assert local.declaration_key is not None
    assert local.declaration_unit == "MAIN"
    assert local.parameter_binding is None

    missing = scopes.resolve_variable(("Main", "First"), "MissingIn")
    assert missing.resolved is False
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.storage is None
    assert missing.display_path == "Main.First.MissingIn"
    assert missing.mapping_text == "MissingVar"
    assert missing.parameter_binding is not None
    assert missing.parameter_binding.resolved is False
    assert missing.parameter_binding.unresolved_reason is not None
    literal = scopes.resolve_variable(("Main", "Second"), "MissingIn")
    assert literal.kind is OutcomeKind.INHERITED
    assert literal.literal_value == 3
    assert literal.storage is None
    assert literal.datatype == "integer"
    assert literal.mapping_text == "3"
    assert literal.display_path == "Main.Second.MissingIn"
    assert literal.parameter_binding is not None
    assert literal.parameter_binding.literal_value == 3


def test_nested_and_global_declaration_resolution() -> None:
    scopes = _main().instance_scopes("Main")
    nested = scopes.resolve_variable(("Main", "OuterInst", "InnerInst"), "IP")
    assert nested.display_path == "Main.Count"
    assert nested.datatype == "integer"
    assert nested.mapping_text == "P"
    assert nested.declaration is not None
    assert nested.declaration.name == "IP"
    assert nested.alias_depth == 2
    assert len(nested.alias_chain) == 2
    assert nested.parameter_binding is not None
    assert nested.parameter_binding.position == 1
    assert _storage_key(nested) == _binding_key(nested.parameter_binding)

    global_in = scopes.resolve_variable(("Main", "First"), "GlobalIn")
    assert global_in.display_path == "Main.GlobalValue"
    assert global_in.mapping is not None
    assert global_in.mapping.source_text == "GLOBAL GlobalValue"
    assert global_in.mapping_text == "GLOBAL GlobalValue"
    assert global_in.alias_chain[0].source_kind is not None
    assert global_in.alias_chain[0].source_kind.value == "global"
    assert global_in.declaration_unit == "MAIN"
    assert global_in.parameter_binding is not None
    assert _storage_key(global_in) == _binding_key(global_in.parameter_binding)

    root_global = scopes.resolve_global(("Main",), "GlobalValue")
    assert root_global.kind is OutcomeKind.RESOLVED
    assert root_global.declaration is not None
    assert root_global.declaration_key is not None
    assert root_global.display_path == "Main.GlobalValue"
    assert root_global.module_path == ("Main",)
    assert root_global.field_path == ()
    assert root_global.datatype == "integer"
    assert root_global.mapping is None
    assert root_global.source_name == "GlobalValue"
    assert root_global.parameter_binding is None
    assert root_global.outcome.state is True
    nested_global = scopes.resolve_global(("Main", "OuterInst", "InnerInst"), "GlobalValue")
    assert nested_global.kind is OutcomeKind.RESOLVED
    assert nested_global.display_path == "Main.GlobalValue"
    assert nested_global.declaration_path == ("Main",)
    assert nested_global.reference_display_path == "Main.OuterInst.InnerInst.GlobalValue"


def test_frame_single_and_root_scopes() -> None:
    project = _main()
    scopes = project.instance_scopes("Main")
    frame = scopes.scope_at(("Main", "First", "FrameA")).scope
    assert frame is not None
    assert frame.kind is StorageInstanceKind.FRAME
    assert "FRAMELOCAL" in frame.declarations
    assert [parameter.name for parameter in frame.parameters] == ["FrameParam"]
    frame_local = scopes.resolve_variable(("Main", "First", "FrameA"), "FrameLocal")
    assert frame_local.kind is OutcomeKind.RESOLVED
    assert frame_local.reason is OutcomeReason.NONE
    assert frame_local.display_path == "Main.First.FrameA.FrameLocal"
    assert frame_local.datatype == "integer"
    assert frame_local.declaration is not None
    assert frame_local.declaration.name == "FrameLocal"
    assert frame_local.declaration_key is not None
    assert frame_local.parameter_binding is None
    frame_param_value = scopes.resolve_variable(("Main", "First", "FrameA"), "FrameParam")
    assert frame_param_value.kind is OutcomeKind.INHERITED
    assert frame_param_value.display_path == "Main.Count"
    assert frame_param_value.mapping_text == "Count"
    assert frame_param_value.parameter_binding is not None
    assert frame_param_value.parameter_binding.formal_name == "FrameParam"
    frame_param = scopes.resolve_mapping(("Main", "First", "FrameA"), "FrameParam")
    assert frame_param.kind is OutcomeKind.INHERITED
    assert frame_param.mapping_text == "Count"
    assert frame_param.display_path == "Main.Count"
    assert frame_param.parameter_binding is not None
    assert frame_param.parameter_binding.formal_name == "FrameParam"
    assert frame.parameter_binding("FrameParam") == frame_param.parameter_binding
    assert frame.parameter_binding("FrameParam", occurrence_index=1) is None
    assert frame_local.storage is not None
    assert _storage_key(frame_param_value) == _binding_key(frame_param.parameter_binding)
    assert frame.resolve_variable("FrameLocal").display_path == "Main.First.FrameA.FrameLocal"
    assert frame.resolve_global("GlobalValue").display_path == "Main.GlobalValue"
    assert frame.resolve_mapping("FrameParam").kind is OutcomeKind.INHERITED


def test_single_and_root_scopes() -> None:
    scopes = _main().instance_scopes("Main")
    single = scopes.scope_at(("Main", "Single")).scope
    assert single is not None
    assert single.kind is StorageInstanceKind.MODULE
    single_value = scopes.resolve_variable(("Main", "Single"), "SingleValue")
    assert single_value.kind is OutcomeKind.RESOLVED
    assert single_value.display_path == "Main.Single.SingleValue"
    assert single_value.declaration_key is not None
    root = scopes.scope_at(("Main",)).scope
    assert root is not None
    assert root.kind is StorageInstanceKind.PROGRAM
    assert scopes.resolve_variable(("Main",), "A.Value").display_path == "Main.A.Value"
    assert scopes.resolve_variable(("Main",), "Count").parameter_binding is None
    assert root.resolve_variable("A.Value").field_path == ("Value",)
    assert root.resolve_variable("A.Value").declaration_key is not None
    assert root.parameter_binding("Count") is None
    assert root.parameter_binding("Missing") is None
    assert root.lexical_scope.library is None
    same_root = scopes.scope_at(("Main",)).scope
    assert same_root is not None
    assert root.record_graph is same_root.record_graph


def test_parameter_binding_resolution_and_global_mapping_provenance() -> None:
    scopes = _main().instance_scopes("Main")
    mapping_global = scopes.resolve_mapping(("Main", "First"), "GlobalIn")
    assert isinstance(mapping_global, InstanceBindingResolution)
    assert mapping_global.kind is OutcomeKind.INHERITED
    assert mapping_global.resolved is True
    assert mapping_global.formal_name == "GlobalIn"
    assert mapping_global.formal is not None
    assert mapping_global.formal.name == "GlobalIn"
    assert mapping_global.formal_datatype == "integer"
    assert mapping_global.declaration_key is not None
    assert mapping_global.declaration_unit == "MAIN"
    assert mapping_global.declaration_path == ("Main", "First")
    assert mapping_global.mapping is not None
    assert mapping_global.mapping_text == "GLOBAL GlobalValue"
    assert mapping_global.mapping_display_path == "Main.GlobalValue"
    assert mapping_global.display_path == "Main.GlobalValue"
    assert mapping_global.owning_unit == "MAIN"
    assert mapping_global.source_storage == mapping_global.storage
    assert mapping_global.source_field_path == ()
    assert mapping_global.datatype == "integer"
    assert mapping_global.alias_depth is None
    assert mapping_global.parameter_binding is not None
    assert mapping_global.parameter_binding.source_text == "GLOBAL GlobalValue"

    missing_mapping = scopes.resolve_mapping(("Main", "First"), "MissingIn")
    assert missing_mapping.kind is OutcomeKind.UNRESOLVED
    assert missing_mapping.reason is OutcomeReason.SCOPE_MISSING
    assert missing_mapping.resolved is False
    assert missing_mapping.storage is None
    assert missing_mapping.display_path is None
    assert missing_mapping.mapping_text == "MissingVar"
    assert missing_mapping.parameter_binding is not None
    assert missing_mapping.parameter_binding.resolved is False

    literal_mapping = scopes.resolve_mapping(("Main", "Second"), "MissingIn")
    assert literal_mapping.kind is OutcomeKind.RESOLVED
    assert literal_mapping.storage is None
    assert literal_mapping.display_path is None
    assert literal_mapping.mapping_text == "3"
    assert literal_mapping.literal_value == 3
    assert literal_mapping.field_path == ()
    assert literal_mapping.source_field_path == ()
    assert scopes.resolve_mapping("Main/Second", VarRef("MissingIn")).literal_value == 3
    assert scopes.resolve_mapping(("Main", "Second"), "MissingIn", occurrence_index=3).literal_value == 3
    assert scopes.resolve_mapping(("Main", "Second"), "MissingIn", occurrence_index=1).kind is OutcomeKind.UNRESOLVED
    missing = scopes.resolve_variable(("Main", "First"), "MissingIn")
    assert missing.parameter_binding is not None
    assert missing.parameter_binding.formal_name == "MissingIn"
    assert missing.parameter_binding.position == 4


def test_recursion_budget_and_unknown_instances() -> None:
    recursive = _project(_RECURSIVE_SOURCE)
    scopes = recursive.instance_scopes("Main")
    assert [scope.instance_path for scope in scopes.scopes] == [("Main",), ("Main", "Outer")]
    cycle_path = ("Main", "Outer", "Self")
    cycle = scopes.scope_at(cycle_path)
    assert cycle.resolved is False
    assert cycle.kind is OutcomeKind.UNRESOLVED
    assert cycle.reason is OutcomeReason.MODULE_TYPE_CYCLE
    assert cycle.scope is None
    assert cycle.instance is not None
    assert cycle.instance.unresolved_reason is StorageUnresolvedReason.MODULE_TYPE_CYCLE
    assert cycle.owner == "MAIN"
    assert cycle.library is None
    assert cycle.path == cycle_path
    cycle_var = scopes.resolve_variable(cycle_path, "LP")
    assert cycle_var.kind is OutcomeKind.UNRESOLVED
    assert cycle_var.reason is OutcomeReason.MODULE_TYPE_CYCLE
    assert cycle_var.resolved is False
    assert cycle_var.display_path == "Main.Outer.Self.LP"
    assert cycle_var.reference_path == ("LP",)
    assert cycle_var.field_path == ()
    assert cycle_var.source_name == "LP"
    assert cycle_var.library is None
    cycle_binding = scopes.resolve_mapping(cycle_path, "LP")
    assert cycle_binding.kind is OutcomeKind.UNRESOLVED
    assert cycle_binding.reason is OutcomeReason.MODULE_TYPE_CYCLE
    assert cycle_binding.instance_path == cycle_path
    assert cycle_binding.module_path == cycle_path
    assert cycle_binding.formal_name == "LP"
    assert cycle_binding.resolved is False
    assert cycle_binding.mapping_display_path is None
    assert cycle_binding.owning_unit is None
    assert cycle_binding.library is None
    outer_ip = scopes.resolve_variable(("Main", "Outer"), "LP")
    assert outer_ip.kind is OutcomeKind.INHERITED
    assert outer_ip.display_path == "Main.Count"
    assert outer_ip.alias_depth == 1
    assert any(fact.reason is StorageUnresolvedReason.MODULE_TYPE_CYCLE for fact in scopes.unresolved)


def test_recursive_occurrences_and_budget_limits() -> None:
    recursive = _project(_RECURSIVE_SOURCE)
    scopes = recursive.instance_scopes("Main")
    calls = scopes.occurrences().calls
    assert [call.instance_path for call in calls] == [("Main", "Outer")]
    assert all(call.call.name == "Abs" for call in calls)
    budget = StorageBudget(max_depth=1)
    budgeted = recursive.index.instance_scopes("Main", budget=budget)
    assert budgeted is not scopes
    assert budgeted.expansion.budget == budget
    assert budgeted.budget_exhausted is True
    assert budgeted.unresolved and budgeted.unresolved is not scopes.unresolved
    assert any(fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT for fact in budgeted.unresolved)
    assert budgeted.expansion.calls == ()
    assert budgeted.occurrences().calls == ()
    assert budgeted.occurrences().budget_exhausted is True


def test_unknown_instance_paths_and_global_failures() -> None:
    scopes = _main().instance_scopes("Main")
    missing = scopes.scope_at(("Main", "Missing"))
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.SCOPE_MISSING
    assert missing.scope is None
    assert missing.instance is None
    assert missing.owner is None
    assert missing.library is None
    assert missing.path == ("Main", "Missing")
    unknown_var = scopes.resolve_variable(("Main", "Missing"), "X")
    assert unknown_var.kind is OutcomeKind.UNRESOLVED
    assert unknown_var.reason is OutcomeReason.SCOPE_MISSING
    assert unknown_var.display_path == "Main.Missing.X"
    assert unknown_var.instance_path == ("Main", "Missing")
    assert unknown_var.reference_path == ("X",)
    assert unknown_var.owning_unit is None
    assert scopes.resolve_variable(("Main", "Missing"), VarRef("X", span=None)).span is None
    unknown_global = scopes.resolve_global("Main/Missing", "GlobalValue")
    assert unknown_global.kind is OutcomeKind.UNRESOLVED
    unknown_binding = scopes.resolve_mapping("Main/Missing", "Data")
    assert unknown_binding.kind is OutcomeKind.UNRESOLVED
    assert unknown_binding.formal_name == "Data"
    unresolved_global = scopes.resolve_global(("Main",), "MissingGlobal")
    assert unresolved_global.kind is OutcomeKind.UNRESOLVED
    assert unresolved_global.reason is OutcomeReason.GLOBAL_TOP
    assert unresolved_global.resolved is False
    assert unresolved_global.parameter_binding is None
    unknown_instance = scopes.resolve_variable(("Main", "Nope"), VarRef("X"))
    assert unknown_instance.display_path == "Main.Nope.X"
    assert unknown_instance.span is None


def test_unresolved_source_mapping_field_target_and_module_type() -> None:
    project = _project(_UNRESOLVED_SOURCE)
    scopes = project.instance_scopes("Main")
    occurrences = scopes.occurrences()
    assert scopes.unresolved
    assert any(fact.reason is StorageUnresolvedReason.UNKNOWN_DATATYPE for fact in scopes.unresolved)
    assert len(occurrences.calls) == 4
    assert occurrences.calls[-1].arguments[0] is None
    missing_data = scopes.resolve_variable(("Main", "First"), "Data")
    assert missing_data.resolved is False
    assert missing_data.mapping_text == "MissingSource"
    assert missing_data.parameter_binding is not None
    assert missing_data.parameter_binding.resolved is False
    type_mismatch = scopes.resolve_mapping(("Main", "First"), "Flag")
    assert type_mismatch.kind is OutcomeKind.UNRESOLVED
    assert type_mismatch.reason is OutcomeReason.TYPE_MISMATCH
    assert type_mismatch.display_path == "Main.Count"
    assert type_mismatch.mapping_text == "Count"
    assert type_mismatch.parameter_binding is not None
    assert type_mismatch.parameter_binding.formal_name == "Flag"
    assert type_mismatch.parameter_binding.resolved is False
    count_resolution = scopes.resolve_variable(("Main", "First"), "Count")
    assert count_resolution.kind is OutcomeKind.INHERITED
    assert count_resolution.storage is not None
    assert count_resolution.declaration is not None
    assert count_resolution.declaration.name == "Count"
    assert count_resolution.declaration_key is not None
    assert count_resolution.display_path == "Main.Count"
    assert count_resolution.mapping_text == "Count"
    assert count_resolution.parameter_binding is not None
    broken_call = scopes.scope_at(("Main", "Broken"))
    assert broken_call.kind is OutcomeKind.UNRESOLVED
    assert broken_call.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert broken_call.scope is None
    assert broken_call.instance is not None
    assert broken_call.instance.kind.value == "module_type"
    limited_locations = project.index.instance_scopes("Main", budget=StorageBudget(max_locations=1))
    sparse = limited_locations.resolve_variable(("Main",), "Flag")
    assert sparse.storage is not None
    assert sparse.display_path == "Main.FLAG"
    assert sparse.owning_unit == "MAIN"


def test_occurrences_are_ordered_and_match_expansion_parity() -> None:
    scopes = _main().instance_scopes("Main")
    occurrences = scopes.occurrences()
    assert len(occurrences) == len(occurrences.occurrences)
    assert list(occurrences) == list(occurrences.occurrences)
    assert occurrences.budget_exhausted is False
    expansion = scopes.expansion
    assert [occurrence.call for occurrence in occurrences.calls] == [item.call for item in expansion.calls]
    assert [occurrence.assignment for occurrence in occurrences.assignments] == [
        item.assignment for item in expansion.assignments
    ]
    assert [occurrence.instance_path for occurrence in occurrences.calls] == [
        item.instance_path for item in expansion.calls
    ]
    assert [occurrence.instance_path for occurrence in occurrences.assignments] == [
        item.instance_path for item in expansion.assignments
    ]
    assert all(isinstance(item, InstanceCallOccurrence) for item in occurrences.calls)
    assert all(isinstance(item, InstanceAssignmentOccurrence) for item in occurrences.assignments)
    assert all(isinstance(item, InstanceReferenceOccurrence) for item in occurrences.references)
    first_calls = [item for item in occurrences.calls if item.instance_path == ("Main", "First")]
    assert [item.call.name for item in first_calls] == ["Abs", "Abs", "Abs", "Abs"]
    assert [item.name for item in first_calls] == ["Abs", "Abs", "Abs", "Abs"]
    data_arg = first_calls[0].arguments[0]
    assert data_arg is not None
    assert data_arg.display_path == "Main.A"
    assert data_arg.mapping_text == "A"
    global_arg = first_calls[1].arguments[0]
    assert global_arg is not None
    assert global_arg.display_path == "Main.GlobalValue"
    assert global_arg.mapping_text == "GLOBAL GlobalValue"
    missing_arg = first_calls[2].arguments[0]
    assert missing_arg is not None
    assert missing_arg.resolved is False
    assert missing_arg.mapping_text == "MissingVar"
    local_arg = first_calls[3].arguments[0]
    assert local_arg is not None
    assert local_arg.display_path == "Main.First.LocalVal"
    assert [reference.name for reference in first_calls[0].references] == ["Data"]
    second_calls = [item for item in occurrences.calls if item.instance_path == ("Main", "Second")]
    second_data = second_calls[0].arguments[0]
    assert second_data is not None
    assert second_data.display_path == "Main.B.Value"
    assert second_data.field_path == ("Value",)
    assert second_data.datatype == "integer"
    nested_calls = [item for item in occurrences.calls if item.instance_path == ("Main", "OuterInst", "InnerInst")]
    assert [item.call.name for item in nested_calls] == ["Abs"]
    nested_arg = nested_calls[0].arguments[0]
    assert nested_arg is not None
    assert nested_arg.display_path == "Main.Count"
    assert nested_arg.alias_depth == 2


def test_assignment_frame_and_filtered_occurrences() -> None:
    scopes = _main().instance_scopes("Main")
    occurrences = scopes.occurrences()
    first_assignments = [item for item in occurrences.assignments if item.instance_path == ("Main", "First")]
    assert len(first_assignments) == 1
    assignment = first_assignments[0]
    assert assignment.target.name == "LocalVal"
    assert assignment.target_display_path == "Main.First.LocalVal"
    assert assignment.resolved is True
    assert [reference.name for reference in assignment.references] == ["LocalVal", "Count"]
    frame_occurrences = scopes.occurrences(("Main", "First", "FrameA"))
    assert {item.instance_path for item in frame_occurrences.occurrences} == {("Main", "First", "FrameA")}
    assert len(frame_occurrences.assignments) == 1
    assert frame_occurrences.assignments[0].target.name == "FrameLocal"
    frame_assignment = frame_occurrences.assignments[0]
    assert frame_assignment.resolved is True
    assert frame_assignment.target_display_path == "Main.First.FrameA.FrameLocal"
    frame_local = next(reference for reference in frame_occurrences.references if reference.name == "FrameLocal")
    assert frame_local.resolution.kind is OutcomeKind.RESOLVED
    assert frame_local.resolution.display_path == "Main.First.FrameA.FrameLocal"
    assert frame_local.resolved is True
    frame_reference = next(reference for reference in frame_occurrences.references if reference.name == "FrameParam")
    assert frame_reference.resolution.kind is OutcomeKind.INHERITED
    assert frame_reference.resolution.display_path == "Main.Count"
    assert frame_reference.resolution.mapping_text == "Count"
    assert frame_reference.resolution.parameter_binding is not None
    assert frame_reference.display_path == "Main.Count"
    assert frame_reference.resolved is True
    assert frame_occurrences.calls == ()
    first_subtree = scopes.occurrences("Main/First")
    assert {item.instance_path for item in first_subtree.occurrences} == {
        ("Main", "First"),
        ("Main", "First", "FrameA"),
    }
    assert scopes.occurrences(unit="main") == occurrences
    assert scopes.occurrences() is occurrences
    assert scopes.occurrences("main/first") is first_subtree
    second = scopes.occurrences(("Main", "Second"))
    assert {item.instance_path for item in second.occurrences} == {("Main", "Second"), ("Main", "Second", "FrameA")}
    with pytest.raises(KeyError, match="no loaded program"):
        scopes.occurrences(unit="Missing")


def test_direct_expansion_view_and_non_parser_built_rejection() -> None:
    scopes = _main().instance_scopes("Main")
    direct = instance_scopes(scopes.expansion)
    assert isinstance(direct, ConcreteInstanceScopes)
    assert direct.expansion is scopes.expansion
    assert direct is not scopes
    assert [scope.instance_path for scope in direct.scopes] == [scope.instance_path for scope in scopes.scopes]
    assert [item.call for item in direct.occurrences(unit="MAIN").calls] == [
        item.call for item in scopes.expansion.calls
    ]
    assert direct.occurrences(unit="Main") is direct.occurrences(unit="MAIN")
    assert direct.occurrences(unit="MAIN") is direct.occurrences(unit="MAIN")
    with pytest.raises(KeyError, match="no loaded program"):
        direct.occurrences(unit="Missing")
    with pytest.raises(ValueError, match="unit, budget, and scope cannot be passed"):
        instance_scopes(scopes.expansion, unit="Main")
    project = _main()
    assert instance_scopes(project) is project.instance_scopes()
    assert instance_scopes(project.index) is project.index.instance_scopes()

    manual = StorageExpansion(
        inventory=StorageInventory(instances=(), locations=(), unresolved=()),
        calls=(),
        assignments=(),
    )
    for build in (
        lambda: ConcreteInstanceScopes(manual),
        lambda: ConcreteInstanceScopes.from_expansion(manual),
        lambda: instance_scopes(manual),
    ):
        with pytest.raises(ValueError, match="parser-built StorageExpansion"):
            build()


def test_occurrences_respect_separate_budget_limits() -> None:
    project = _main()
    assignment_budget = project.index.instance_scopes("Main", budget=StorageBudget(max_assignments=1))
    assignment_occurrences = assignment_budget.occurrences()
    assert assignment_budget.budget_exhausted is True
    assert [item.assignment for item in assignment_occurrences.assignments] == [
        item.assignment for item in assignment_budget.expansion.assignments
    ]
    assert len(assignment_occurrences.assignments) == 1
    assert assignment_occurrences.calls
    call_budget = project.index.instance_scopes("Main", budget=StorageBudget(max_calls=1))
    call_occurrences = call_budget.occurrences()
    assert call_budget.budget_exhausted is True
    assert [item.call for item in call_occurrences.calls] == [item.call for item in call_budget.expansion.calls]
    assert len(call_occurrences.calls) == 1
    assert call_occurrences.assignments
    code_budget = project.index.instance_scopes(
        "Main",
        budget=StorageBudget(max_code_blocks=1, max_assignments=1, max_calls=1),
    )
    limited_occurrences = code_budget.occurrences()
    assert code_budget.expansion.budget == StorageBudget(max_code_blocks=1, max_assignments=1, max_calls=1)
    assert code_budget.budget_exhausted is True
    assert [item.call for item in limited_occurrences.calls] == [item.call for item in code_budget.expansion.calls]
    assert [item.assignment for item in limited_occurrences.assignments] == [
        item.assignment for item in code_budget.expansion.assignments
    ]


def test_budget_library_and_external_module_type_resolution() -> None:
    source = _MAIN_SOURCE
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(source, log_failures=False),
        library="UnitLib",
    )
    project = SattLineProject.from_programs({"Main": program})
    scopes = project.instance_scopes("Main")
    data = scopes.resolve_variable(("Main", "First"), "Data")
    assert data.library == "UnitLib"
    assert data.storage is not None
    assert data.storage.library == "UnitLib"
    assert data.outcome.library == "UnitLib"
    value = scopes.resolve_variable(("Main",), "A.Value")
    assert value.library == "UnitLib"
    assert value.storage is not None
    assert value.storage.library == "UnitLib"
    assert value.display_path == "Main.A.Value"
    location = next(item for item in project.index.storage_locations("Main") if item.display_path == "Main.A.Value")
    assert location.library == "UnitLib"

    lib_source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Lib"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   ExtRunner = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Sink: boolean := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   SEQUENCE ExtPhase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP StartStep
      SEQSTEP RunStep
         ACTIVECODE
            Sink = RunStep.X;
   ENDSEQUENCE
   ENDDEF (*ExtRunner*);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    main_source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
SUBMODULES
   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : ExtRunner;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    lib_project = SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(lib_source, log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main_source, log_failures=False),
                dependencies=("Lib",),
            ),
        }
    )
    lib_scopes = lib_project.instance_scopes("Main")
    scope = lib_scopes.scope_at(("Main", "Inst")).scope
    assert scope is not None
    assert scope.source_unit == "LIB"
    assert scope.source_program == "Lib"
    assert scope.owning_unit == "MAIN"
    generated = lib_scopes.resolve_variable(("Main", "Inst"), "RunStep")
    assert generated.resolved is True
    assert generated.declaration is not None
    assert generated.declaration.name == "RunStep"
    assert generated.declaration_unit == "LIB"
    assert generated.declaration_key is None
    sink = lib_scopes.resolve_variable(("Main", "Inst"), "Sink")
    assert sink.declaration_key is not None
    assert sink.owning_unit == "MAIN"


def test_resolution_input_normalization_type_errors_and_read_only_values() -> None:
    project = _main()
    scopes = project.instance_scopes("Main")
    assert scopes.resolve_variable("Main/First", "Count").display_path == "Main.Count"
    assert scopes.resolve_variable("main/first", IdentifierSegment("Count")).display_path == "Main.Count"
    assert scopes.resolve_variable("Main/First", (IdentifierSegment("Count"),)).display_path == "Main.Count"
    assert scopes.resolve_variable("Main/First", (IdentifierSegment(""),)).kind is OutcomeKind.UNRESOLVED
    assert scopes.resolve_variable("Main/First", ("Count",)).display_path == "Main.Count"
    assert scopes.resolve_variable("Main/First", None).kind is OutcomeKind.UNRESOLVED
    assert scopes.resolve_variable("Main/First", "").kind is OutcomeKind.UNRESOLVED
    assert scopes.resolve_variable("Main/First", VarRef("Count")).display_path == "Main.Count"
    with pytest.raises(TypeError, match="unsupported identifier segment"):
        scopes.resolve_variable("Main/First", (3,))
    with pytest.raises(TypeError, match="unsupported identifier value"):
        scopes.resolve_variable("Main/First", 3)
    with pytest.raises(TypeError, match="unsupported formal selector"):
        scopes.resolve_mapping("Main/Missing", ())
    with pytest.raises(TypeError, match="unsupported identifier value"):
        scopes.resolve_mapping("Main/Missing", 3)
    empty_formal = scopes.resolve_mapping(("Main", "First"), "")
    assert empty_formal.kind is OutcomeKind.UNRESOLVED
    assert empty_formal.formal_name == ""
    assert scopes.resolve_mapping(("Main", "First"), ("Count",)).kind is OutcomeKind.INHERITED

    root = scopes.scope_at(("Main",)).scope
    assert root is not None
    declaration = root.declarations["COUNT"]
    assert declaration.datatype is ScalarDatatype.INTEGER
    assert isinstance(declaration.declaration, Variable)
    resolved_declaration = root.resolve_variable("Count").declaration
    assert resolved_declaration is not None
    assert isinstance(resolved_declaration.declaration, Variable)
    assert root.parameters == ()
    assert root.mappings == ()
    first_occurrence = scopes.occurrences().occurrences[0]
    assert isinstance(first_occurrence, InstanceAssignmentOccurrence)


def test_scope_cache_lifetime_and_explicit_budget_do_not_cross_projects() -> None:
    project = _main()
    index = project.index
    first = index.instance_scopes("Main")
    assert index.instance_scopes("MAIN") is first
    assert first is project.instance_scopes("main")
    scoped = StorageExpansionScope(paths=(("Main", "First"),))
    scoped_first = index.instance_scopes("Main", scope=scoped)
    assert index.instance_scopes("Main", scope=scoped) is scoped_first
    assert scoped_first.expansion is index.storage_expansion("Main", scope=scoped)
    budget = StorageBudget(max_calls=1)
    budget_first = index.instance_scopes("Main", budget=budget)
    budget_second = index.instance_scopes("Main", budget=budget)
    assert budget_first is not budget_second
    assert budget_first.expansion is not budget_second.expansion

    other = _main()
    assert other.index.instance_scopes("Main") is not first
    assert other.index.instance_scopes("Main").expansion is not first.expansion
    with pytest.raises(KeyError, match="no loaded program"):
        index.instance_scopes("Missing")


def test_parameter_bindings_match_expansion_and_module_contract_parity() -> None:
    project = _main()
    index = project.index
    scopes = project.instance_scopes("Main")
    checked = 0
    for instance in index.expanded_module_instances("Main"):
        if not instance.parameter_bindings:
            continue
        assert scopes.scope_at(instance.path).resolved is True
        for binding in instance.parameter_bindings:
            resolved = scopes.resolve_mapping(instance.path, binding.formal_name)
            assert resolved.parameter_binding == binding
            assert resolved.literal_value == binding.literal_value
            if binding.resolved:
                assert resolved.resolved is True
                assert _storage_key(resolved) == _binding_key(binding)
                assert resolved.datatype == binding.source_datatype
                assert resolved.mapping_text == binding.source_text
                assert (resolved.alias_depth or 0) == binding.alias_depth
            else:
                assert resolved.resolved is False
                assert (resolved.source_name or resolved.mapping_text) == binding.source_text
            checked += 1
    assert checked >= 8
    for location in index.storage_locations("Main"):
        reference = ".".join(location.variable_path)
        resolved = scopes.resolve_variable(location.module_path, reference)
        if resolved.resolved and resolved.storage is not None:
            assert _storage_key(resolved) == (
                location.storage.owner,
                tuple(location.storage.module_path),
                tuple(location.storage.folded_segments),
                tuple(location.storage.field_offset.folded_segments),
            )
            assert resolved.display_path == location.display_path
            assert resolved.datatype == location.datatype
            assert resolved.owning_unit == location.unit


def test_module_contract_parity_for_root_instance_and_frame() -> None:
    project = _main()
    scopes = project.instance_scopes("Main")
    first_contract = module_contract(project, unit="Main", instance_path="Main/First")
    first_scope = scopes.scope_at(("Main", "First")).scope
    assert first_scope is not None
    assert [formal.name for formal in first_contract.formals] == [
        parameter.name for parameter in first_scope.parameters
    ]
    assert {variable.name for variable in first_contract.variables} == {
        declaration.name for declaration in first_scope.declarations.values() if declaration.name == "LocalVal"
    }
    frame_contract = module_contract(project, unit="Main", instance_path="Main/First/FrameA")
    frame_scope = scopes.scope_at(("Main", "First", "FrameA")).scope
    assert frame_scope is not None
    assert [formal.name for formal in frame_contract.formals] == [
        parameter.name for parameter in frame_scope.parameters
    ]
    assert {variable.name for variable in frame_contract.variables} == {"FrameLocal"}
    root_contract = module_contract(project, unit="Main", instance_path="Main")
    root_scope = scopes.scope_at(("Main",)).scope
    assert root_scope is not None
    assert {variable.name for variable in root_contract.variables} == {
        declaration.name for declaration in root_scope.declarations.values()
    }


def test_sequence_variable_resolution_uses_location_key_fallback() -> None:
    source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Runner = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      Sink: boolean := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   SEQUENCE Phase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP StartStep
      SEQTRANSITION TrStart WAIT_FOR StartStep.X
      SEQSTEP Running
         ACTIVECODE
            Sink = Running.X;
   ENDSEQUENCE
   ENDDEF (*Runner*);
LOCALVARIABLES
   RootSink: boolean := False;
SUBMODULES
   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Runner;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
SEQUENCE RootPhase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
   SEQINITSTEP RootStart
   SEQTRANSITION RootTr WAIT_FOR RootStart.X
   SEQSTEP RootRunning
      ACTIVECODE
         RootSink = RootRunning.X;
ENDSEQUENCE
ENDDEF (*BasePicture*);
"""
    project = _project(source)
    scopes = project.instance_scopes("Main")
    running = scopes.resolve_variable(("Main", "First"), "Running")
    assert running.resolved is True
    assert running.declaration_key is None
    assert running.display_path == "Main.First.RUNNING"
    root_running = scopes.resolve_variable(("Main",), "RootRunning")
    assert root_running.resolved is True
    assert root_running.declaration_key is not None
    assert root_running.declaration_key.startswith("MAIN|")
    assert root_running.display_path == "Main.ROOTRUNNING"
    occurrences = scopes.occurrences()
    assert occurrences.references
    assert any(reference.name == "Running.X" for reference in occurrences.references)


def test_scope_mapping_source_text_branches() -> None:
    def mapping(
        source_kind: MappingSourceKind,
        source_path: tuple[str, ...],
        source_literal: InitValue | None = None,
    ) -> ScopeMapping:
        return ScopeMapping(
            target_name="Target",
            target_key="TARGET",
            target_declaration=None,
            target_datatype=None,
            occurrence_index=0,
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

    assert mapping(MappingSourceKind.LITERAL, (), None).source_text is None
    assert mapping(MappingSourceKind.LITERAL, (), 3).source_text == "3"
    assert mapping(MappingSourceKind.VARIABLE, (), None).source_text is None
    assert mapping(MappingSourceKind.VARIABLE, ("A", "B")).source_text == "A.B"
    assert mapping(MappingSourceKind.GLOBAL, ("Global",)).source_text == "GLOBAL Global"


def test_frame_occurrences_and_mapping_match_storage_expansion_values() -> None:
    project = _main()
    scopes = project.instance_scopes("Main")
    frame_path = ("Main", "First", "FrameA")
    frame_scope = scopes.scope_at(frame_path).scope
    assert frame_scope is not None
    instance = next(item for item in scopes.expansion.inventory.instances if item.path == frame_path)
    assert frame_scope.parameter_bindings == instance.parameter_bindings
    binding = instance.parameter_bindings[0]
    mapping = scopes.resolve_mapping(frame_path, "FrameParam")
    assert mapping.parameter_binding == binding
    assert mapping.mapping_text == binding.source_text
    assert (mapping.alias_depth or 0) == binding.alias_depth
    assert frame_scope.parameter_binding("FrameParam") == binding
    value = scopes.resolve_variable(frame_path, "FrameParam")
    assert value.parameter_binding == binding
    assert value.mapping_text == binding.source_text
    location = next(
        item for item in project.index.storage_locations("Main") if item.display_path == "Main.First.FrameA.FrameLocal"
    )
    local = scopes.resolve_variable(frame_path, "FrameLocal")
    assert local.storage is not None
    assert local.storage.owner == location.storage.owner
    assert tuple(local.storage.module_path) == tuple(location.storage.module_path)
    assert tuple(local.storage.segments) == tuple(location.storage.folded_segments)
    assert tuple(local.storage.field_offset) == tuple(location.storage.field_offset.folded_segments)
    occurrences = scopes.occurrences(frame_path)
    assert [item.call.name for item in occurrences.calls] == []
    assert [reference.name for reference in occurrences.references] == ["FrameLocal", "FrameParam"]
    assert all(reference.resolved for reference in occurrences.references)
    assert [assignment.resolved for assignment in occurrences.assignments] == [True]


def test_scoped_ancestor_parameter_bindings_are_populated() -> None:
    project = _main()
    scope = StorageExpansionScope(paths=(("Main", "OuterInst", "InnerInst"),))
    scopes = project.index.instance_scopes("Main", scope=scope)
    instances = {instance.path: instance for instance in scopes.expansion.inventory.instances}
    outer_instance = instances[("Main", "OuterInst")]
    inner_instance = instances[("Main", "OuterInst", "InnerInst")]
    assert [binding.formal_name for binding in outer_instance.parameter_bindings] == ["P"]
    assert [binding.formal_name for binding in inner_instance.parameter_bindings] == ["IP"]
    outer_scope = scopes.scope_at(("Main", "OuterInst")).scope
    assert outer_scope is not None
    assert outer_scope.parameter_bindings == outer_instance.parameter_bindings
    outer_mapping = scopes.resolve_mapping(("Main", "OuterInst"), "P")
    assert outer_mapping.kind is OutcomeKind.INHERITED
    assert outer_mapping.mapping_text == "Count"
    assert outer_mapping.display_path == "Main.Count"
    assert outer_mapping.parameter_binding == outer_instance.parameter_bindings[0]
    outer_binding = outer_mapping.parameter_binding
    assert outer_binding is not None
    outer_value = scopes.resolve_variable(("Main", "OuterInst"), "P")
    assert outer_value.parameter_binding == outer_instance.parameter_bindings[0]
    assert outer_value.display_path == "Main.Count"
    assert _storage_key(outer_mapping) == _binding_key(outer_binding)
    root_scope = scopes.scope_at(("Main",)).scope
    assert root_scope is not None
    assert root_scope.parameter_bindings == ()
    assert root_scope.parameter_binding("P") is None


def test_unit_filter_resolution_matches_project_index_and_is_cached() -> None:
    first_program = SattLineProgram(
        name="Main",
        code=parse_source_text(_MAIN_SOURCE, log_failures=False),
    )
    second_program = SattLineProgram(
        name="Main",
        code=parse_source_text(_MAIN_SOURCE, log_failures=False),
    )
    index = ProjectIndex({"a": first_program, "b": second_program})
    scopes = index.instance_scopes()
    assert index.target_view("a").unit == "MAIN"
    assert index.target_view("b").unit == "MAIN\x00b"
    assert index.target_view("Main").unit == "MAIN"
    assert {scope.unit for scope in scopes.scopes} == {"MAIN", "MAIN\x00b"}
    second_scope = next(
        scope for scope in scopes.scopes if scope.unit == "MAIN\x00b" and scope.instance_path == ("Main", "First")
    )
    assert [binding.formal_name for binding in second_scope.parameter_bindings] == [
        "Data",
        "Count",
        "GlobalIn",
        "MissingIn",
    ]
    assert second_scope.parameter_binding("Data") is not None
    via_alias = scopes.occurrences(unit="b")
    assert via_alias.occurrences
    assert {occurrence.owner for occurrence in via_alias.occurrences} == {"MAIN\x00b"}
    assert scopes.occurrences(unit="a").occurrences
    assert {occurrence.owner for occurrence in scopes.occurrences(unit="a").occurrences} == {"MAIN"}
    assert {occurrence.owner for occurrence in scopes.occurrences(unit="Main").occurrences} == {"MAIN"}
    assert scopes.occurrences(unit="b") is via_alias
    assert scopes.occurrences(unit="Main") is scopes.occurrences(unit="MAIN")


def test_standalone_parser_built_expansion_without_definition_hooks() -> None:
    source = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Main"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Count: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name="Main", code=picture)
    programs = {"main": program}
    entries = dependency_entries_from_programs(programs)
    resolver = moduletype_resolver(
        programs,
        {key: tuple(owners) for key, owners in entries.items()},
        dependency_entries=entries,
    )
    records, _moduletypes = unit_declarations(picture)
    unit = StorageUnitInput(
        mapping_key="main",
        unit_key=UnitIdentity.of("Main").key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )
    expansion = build_storage_expansion([unit], moduletype_resolver=resolver)
    scopes = ConcreteInstanceScopes.from_expansion(expansion)
    resolved = scopes.resolve_variable(("Main",), "Count")
    assert resolved.resolved is True
    assert resolved.declaration_key is None
    assert resolved.display_path == "Main.Count"
    root = scopes.scope_at(("Main",)).scope
    assert root is not None
    assert root.parameter_binding("Count") is None


def test_scoped_ancestor_snapshot_without_inventory_instance() -> None:
    project = _main()
    outer_instance = next(
        instance
        for instance in project.index.expanded_module_instances("Main")
        if instance.path == ("Main", "OuterInst")
    )
    assert outer_instance.moduletype_key is not None
    scopes = project.index.instance_scopes(
        "Main",
        scope=StorageExpansionScope(moduletype_key=outer_instance.moduletype_key),
    )
    root = scopes.scope_at(("Main",)).scope
    assert root is not None
    assert root.kind is StorageInstanceKind.PROGRAM
    assert root.parameter_bindings == ()
    assert root.parameter_binding("P") is None
    assert scopes.resolve_mapping(("Main",), "P").kind is OutcomeKind.UNRESOLVED
