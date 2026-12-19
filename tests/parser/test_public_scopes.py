"""Public typed lexical scope, mapping, alias, and GLOBAL API tests."""

from __future__ import annotations

from collections.abc import Sequence as ABCSequence
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    MappingSource,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SFCTransition,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.semantics import (
    FieldAvailability,
    LexicalScope,
    MappingSourceKind,
    RecordGraph,
    ResolutionOutcome,
    ScopeDeclaration,
    ScopeGraph,
    ScopeKind,
    ScopeMapping,
    ScopeOrigin,
    VisibleDefinitions,
    available_fields,
    resolve_global,
    resolve_mapping,
    resolve_moduletype,
    resolve_name,
    resolve_variable,
)
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    FieldPath,
    MappingStorage,
    ResolvedVariableStorage,
    build_mapping_storage,
)
from sattline_parser.validation.public_scope import lexical_scope_from_core
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.symbols import DeclarationLookup, Scope


def _header(name: str = "Root") -> ModuleHeader:
    return ModuleHeader(name=name)


def _var(
    name: str,
    datatype: str = "integer",
    *,
    const: bool = False,
    state: bool = False,
) -> Variable:
    return Variable(name=name, datatype=datatype, const=const, state=state)


def _mapping(
    target: str,
    source: str | None = None,
    *,
    literal: InitValue | None = None,
    is_global: bool = False,
    is_duration: bool = False,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE if source is not None and not is_global else MappingSource.VALUE,
        is_duration=is_duration,
        is_source_global=is_global,
        source=None if source is None else VarRef(source),
        source_literal=literal,
    )


def _record(name: str, *fields: Variable) -> DataType:
    return DataType(name=name, description=None, datecode=None, var_list=list(fields))


def _single(
    name: str,
    *,
    params: ABCSequence[Variable] = (),
    locals_: ABCSequence[Variable] = (),
    submodules: ABCSequence[SingleModule | FrameModule | ModuleTypeInstance] = (),
    modulecode: ModuleCode | None = None,
) -> SingleModule:
    return SingleModule(
        header=_header(name),
        moduleparameters=list(params),
        localvariables=list(locals_),
        submodules=list(submodules),
        modulecode=modulecode,
    )


def _frame(
    name: str,
    *,
    locals_: ABCSequence[Variable] = (),
    submodules: ABCSequence[SingleModule | FrameModule | ModuleTypeInstance] = (),
) -> FrameModule:
    return FrameModule(
        header=_header(name),
        localvariables=list(locals_),
        submodules=list(submodules),
    )


def _instance(
    label: str,
    moduletype_name: str,
    *,
    mappings: ABCSequence[ParameterMapping] = (),
) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_header(label),
        moduletype_name=moduletype_name,
        parametermappings=list(mappings),
    )


def _picture(
    *,
    name: str = "Root",
    params: ABCSequence[Variable] = (),
    locals_: ABCSequence[Variable] = (),
    submodules: ABCSequence[SingleModule | FrameModule | ModuleTypeInstance] = (),
    moduletypes: ABCSequence[ModuleTypeDef] = (),
    modulecode: ModuleCode | None = None,
) -> BasePicture:
    return BasePicture(
        header=_header(name),
        moduleparameters=list(params),
        localvariables=list(locals_),
        submodules=list(submodules),
        moduletype_defs=list(moduletypes),
        modulecode=modulecode,
    )


def _sequence_code(
    *,
    sequence_name: str = "Seq",
    seqcontrol: bool = False,
    seqtimer: bool = False,
    step_name: str = "Step",
    transition_name: str = "Trans",
) -> ModuleCode:
    sequence = Sequence(
        name=sequence_name,
        type="SEQUENCE",
        seqcontrol=seqcontrol,
        seqtimer=seqtimer,
        code=[
            SFCStep(kind="step", name=step_name, code=SFCCodeBlocks()),
            SFCTransition(name=transition_name, condition=None),
        ],
    )
    return ModuleCode(sequences=[sequence])


def _scope(
    declarations: ABCSequence[Variable] = (),
    *,
    owner: str = "Unit",
    module_path: tuple[str, ...] = ("Base",),
    kind: ScopeKind = ScopeKind.BASE_PICTURE,
    mappings: ABCSequence[object] = (),
    parent: Scope | None = None,
    parameters: ABCSequence[str] = (),
) -> Scope:
    return Scope(
        parent=parent,
        owner=owner,
        module_path=module_path,
        kind=kind,
        declarations={fold_identifier(variable.name): variable for variable in declarations},
        mappings=tuple(mappings),
        parameters=parameters,
    )


def _alias_mapping(target: Variable, source: str, *, caller: str = "Caller") -> MappingStorage:
    return build_mapping_storage(
        [_mapping(target.name, source)],
        [target],
        declaring_module="Module",
        caller_module=caller,
    )[0]


class _CyclingScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        return (self, self)


class _NoCapabilityScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        raise AttributeError("unknown module capability")


class _EmptyScopesScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        return ()


def _boundary_scope_graph() -> ScopeGraph:
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[_var("Speed"), _var("Mode", "boolean")],
        localvariables=[_var("Hidden", "boolean")],
    )
    grandchild = _single("Grandchild", locals_=[_var("GrandchildVar")])
    child = _single("Child", locals_=[_var("ChildVar")], submodules=[grandchild])
    frame = _frame("Frame", locals_=[_var("FrameLocal")])
    instance = _instance(
        "PumpInst",
        "Pump",
        mappings=[_mapping("Speed", "RootVar")],
    )
    picture = _picture(
        params=[_var("RootParam")],
        locals_=[_var("RootVar")],
        submodules=[child, frame, instance],
        moduletypes=[moduletype],
        modulecode=_sequence_code(sequence_name="RootSeq", step_name="RootStep"),
    )
    return ScopeGraph.from_basepicture(picture)


def test_public_scope_graph_declarations_and_readonly_view() -> None:
    graph = _boundary_scope_graph()
    root = graph.root
    assert graph.owner == "Root"
    assert graph.library is None
    assert graph.root is root
    assert isinstance(graph.scopes, MappingProxyType)
    assert graph.scopes[("Root",)] is root
    assert graph.record_graph is not None
    assert repr(graph).startswith("ScopeGraph(owner='Root'")
    assert root.kind is ScopeKind.BASE_PICTURE
    assert root.origin is ScopeOrigin.SOURCE
    assert root.parent is None
    assert root.caller_scope is None
    assert root.is_boundary is False
    assert root.is_frame is False
    assert root.is_formal_scope is False
    assert root.module_path == ("Root",)
    assert isinstance(root.declarations, MappingProxyType)
    assert isinstance(root.generated_sequences, MappingProxyType)
    assert [parameter.name for parameter in root.parameters] == ["RootParam"]
    assert root.parameter_names == frozenset({fold_identifier("RootParam")})
    root_var_decl = root.declarations[fold_identifier("RootVar")]
    assert root_var_decl.name == "RootVar"
    assert root_var_decl.datatype_text == "integer"
    assert root_var_decl.modifiers == ()
    assert root_var_decl.span is None
    root_seq = root.generated_sequences[fold_identifier("RootSeq")]
    assert root_seq.kind.value == "sequence"
    assert root_seq.field_status("Hold") == (FieldAvailability.UNAVAILABLE, "SeqControl")
    assert available_fields(root_seq) == ()
    assert root.declarations[fold_identifier("RootSeq")].generated is True
    assert root.declarations[fold_identifier("RootParam")].parameter is True

    with pytest.raises(FrozenInstanceError):
        root_var_decl.__setattr__("name", "Other")
    with pytest.raises(AttributeError):
        root.__setattr__("owner", "Other")
    with pytest.raises(TypeError, match="obtain LexicalScope"):
        LexicalScope()
    with pytest.raises(TypeError, match="build ScopeGraph"):
        ScopeGraph()


def test_public_scope_graph_boundaries_formals_and_lookup() -> None:
    graph = _boundary_scope_graph()
    root = graph.root
    root_var_decl = root.declarations[fold_identifier("RootVar")]
    child_scope = graph.scope_at(("Root", "Child")).scope
    grandchild_scope = graph.scope_at("root.child.grandchild").scope
    frame_scope = graph.scope_at(("Root", "Frame")).scope
    instance_scope = graph.scope_at(("Root", "PumpInst")).scope
    moduletype_scope = graph.scope_at("Pump").scope
    assert child_scope is not None and grandchild_scope is not None
    assert frame_scope is not None and instance_scope is not None and moduletype_scope is not None
    assert child_scope.kind is ScopeKind.SINGLE_MODULE
    assert child_scope.is_boundary is True
    assert child_scope.parent is root
    assert grandchild_scope.parent is child_scope
    assert grandchild_scope.module_path == ("Root", "Child", "Grandchild")
    assert frame_scope.is_frame is True
    assert frame_scope.kind is ScopeKind.FRAME
    assert fold_identifier("FrameLocal") in frame_scope.declarations
    assert frame_scope.lookup("FrameLocal").reason is OutcomeReason.BOUNDARY_BLOCKED
    assert frame_scope.lookup("RootVar").declaration is root_var_decl
    assert moduletype_scope.kind is ScopeKind.MODULE_TYPE
    assert moduletype_scope.lookup("Hidden").declaration is not None
    assert moduletype_scope.lookup("RootVar").reason is OutcomeReason.BOUNDARY_BLOCKED
    assert root.lookup("NoSuch").reason is OutcomeReason.SCOPE_MISSING
    assert root.lookup("").reason is OutcomeReason.SCOPE_MISSING
    assert root.lookup([IdentifierSegment("", False), IdentifierSegment("RootVar")]).declaration is root_var_decl
    assert child_scope.lookup("RootVar").reason is OutcomeReason.BOUNDARY_BLOCKED
    assert child_scope.lookup("ChildVar").declaration is not None


def test_public_scope_graph_instance_formals_mappings_and_paths() -> None:
    graph = _boundary_scope_graph()
    root = graph.root
    frame_scope = graph.scope_at(("Root", "Frame")).scope
    instance_scope = graph.scope_at(("Root", "PumpInst")).scope
    assert frame_scope is not None
    assert instance_scope is not None
    assert instance_scope.kind is ScopeKind.MODULE_TYPE_INSTANCE
    assert instance_scope.is_formal_scope is True
    assert instance_scope.caller_scope is root
    assert instance_scope.parent is root
    assert [parameter.name for parameter in instance_scope.parameters] == ["Speed", "Mode"]
    assert len(instance_scope.mappings) == 1
    mapping = instance_scope.mappings[0]
    assert isinstance(mapping, ScopeMapping)
    assert mapping.target_name == "Speed"
    assert mapping.target_key == fold_identifier("Speed")
    assert mapping.target_datatype_text == "integer"
    assert mapping.target_declaration is instance_scope.declarations[fold_identifier("Speed")].declaration
    assert mapping.source_kind is MappingSourceKind.VARIABLE
    assert mapping.source_path == ("RootVar",)
    assert mapping.active is True
    assert mapping.selected is True
    assert mapping.declaring_module == "Root.PumpInst"
    assert mapping.caller_module == "Root"
    formal = instance_scope.lookup("speed")
    assert formal.kind is OutcomeKind.RESOLVED
    assert formal.declaration is not None
    assert formal.declaration.parameter is True
    assert formal.scope is instance_scope
    assert formal.outcome.owner == "Root"
    assert formal.outcome.path == ("Root", "PumpInst", "Speed")
    assert formal.outcome.datatype == "integer"
    assert formal.outcome.writable is True
    assert instance_scope.lookup("Hidden").reason is OutcomeReason.SCOPE_MISSING
    assert instance_scope.lookup("RootVar").reason is OutcomeReason.BOUNDARY_BLOCKED
    assert resolve_name(instance_scope, "Mode").declaration is not None
    assert resolve_moduletype(graph, "Pump").local is True
    found_path = graph.scope_at(("Root", "Frame"))
    assert found_path.resolved is True
    assert found_path.scope is frame_scope
    assert found_path.outcome.path == ("Root", "Frame")
    assert graph.scope_at("Root.Frame").scope is frame_scope
    missing_path = graph.scope_at(("Root", "Missing"))
    assert missing_path.resolved is False
    assert missing_path.reason is OutcomeReason.SCOPE_MISSING
    assert graph.scope_at(()).reason is OutcomeReason.SCOPE_MISSING
    assert "PumpInst" in repr(instance_scope)


class _PlainTargetView:
    def lookup_datatype(self, name: str) -> None:
        del name
        return None

    def lookup_moduletype(self, name: str) -> None:
        del name
        return None


def test_scope_builder_plain_target_view_reports_missing_moduletype() -> None:
    builder = ScopeBuilder(_picture(name="PlainTarget"), target_view=_PlainTargetView())
    lookup = builder.resolve_moduletype("Missing")
    assert lookup.moduletype is None
    assert lookup.source is None


def test_scope_graph_default_record_graph_includes_visible_datatype_fallback() -> None:
    visible_record = _record("VisibleRec", _var("Field"))
    picture = _picture(name="VisibleScope", locals_=[_var("Data", "VisibleRec")])
    visible = VisibleDefinitions(datatypes=[visible_record])
    graph = ScopeGraph.from_basepicture(picture, visible_definitions=visible)
    assert graph.record_graph.lookup_record("VisibleRec").resolved is True
    result = graph.root.resolve_variable("Data.Field", record_graph=graph.record_graph)
    assert result.kind is OutcomeKind.RESOLVED
    assert result.outcome.datatype == "integer"
    assert result.outcome.path == ("Data", "Field")


def test_visible_definitions_later_entry_wins_and_moduletype_outcomes() -> None:
    local_type = ModuleTypeDef(name="Pump", moduleparameters=[_var("LocalParam")])
    visible_type = ModuleTypeDef(name="Pump", moduleparameters=[_var("VisibleParam")])
    local_instance = _instance("LocalInst", "Pump")
    local_picture = _picture(
        submodules=[local_instance],
        moduletypes=[local_type],
    )
    local_graph = ScopeGraph.from_basepicture(
        local_picture,
        visible_definitions=VisibleDefinitions(moduletypes=[visible_type]),
    )
    local_scope = local_graph.scope_at(("Root", "LocalInst")).scope
    assert local_scope is not None
    assert local_scope.lookup("LocalParam").declaration is not None
    assert local_scope.lookup("VisibleParam").reason is OutcomeReason.SCOPE_MISSING
    local_resolution = local_graph.resolve_moduletype("pump")
    assert local_resolution.kind is OutcomeKind.RESOLVED
    assert local_resolution.local is True
    assert local_resolution.moduletype is local_type

    first = ModuleTypeDef(
        name="SharedType",
        moduleparameters=[_var("FirstParam")],
        origin_file="First.s",
        origin_lib="FirstLib",
    )
    last = ModuleTypeDef(
        name="SharedType",
        moduleparameters=[_var("LastParam")],
        origin_file="Last.s",
        origin_lib="LastLib",
    )
    visible = VisibleDefinitions(moduletypes=[first, last])
    record_first = _record("Rec", _var("First"))
    record_last = _record("Rec", _var("Last"))
    datatype_visible = VisibleDefinitions(datatypes=[record_first, record_last])
    assert visible.lookup_moduletype("sharedtype") is last
    assert datatype_visible.lookup_datatype("rec") is record_last

    dependency_instance = _instance("SharedInst", "SharedType")
    dependency_picture = _picture(submodules=[dependency_instance])
    dependency_graph = ScopeGraph.from_basepicture(
        dependency_picture,
        visible_definitions=visible,
    )
    dependency_scope = dependency_graph.scope_at(("Root", "SharedInst")).scope
    assert dependency_scope is not None
    assert dependency_scope.lookup("LastParam").declaration is not None
    assert dependency_scope.lookup("FirstParam").reason is OutcomeReason.SCOPE_MISSING
    resolved = dependency_graph.resolve_moduletype("sharedtype")
    assert resolved.kind is OutcomeKind.INHERITED
    assert resolved.moduletype is last
    assert resolved.local is False
    assert resolved.outcome.owner == "Last.s"
    assert resolved.outcome.unit == "Last.s"
    assert resolved.outcome.library == "LastLib"
    assert resolved.outcome.inherited_from is not None
    assert resolved.outcome.inherited_from.target == "SharedType"
    assert resolved.outcome.provenance == (resolved.outcome.inherited_from,)

    missing = dependency_graph.resolve_moduletype("MissingType")
    assert missing.kind is OutcomeKind.UNRESOLVED
    assert missing.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert missing.moduletype is None
    assert missing.outcome.target == "MissingType"
    assert missing.outcome.path == ("MissingType",)


def _alias_cores() -> tuple[RecordGraph, Scope, Scope]:
    inner = _record("Inner", _var("Leaf", const=True, state=True))
    outer = _record("Rec", _var("Sub", "Inner"))
    graph = RecordGraph.from_datatypes([inner, outer])
    base = _scope(
        [_var("Actual", "Rec", state=True)],
        owner="RootUnit",
        module_path=("Base",),
    )
    middle = _scope(
        [_var("ParamA", "Rec")],
        owner="MiddleUnit",
        module_path=("Base", "Middle"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
        mappings=(_alias_mapping(_var("ParamA", "Rec"), "Actual"),),
        parameters=("ParamA",),
    )
    top = _scope(
        [_var("ParamB", "Rec")],
        owner="OuterUnit",
        module_path=("Base", "Middle", "Outer"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=middle,
        mappings=(_alias_mapping(_var("ParamB", "Rec"), "ParamA.Sub"),),
        parameters=("ParamB",),
    )
    return graph, top, middle


def test_public_variable_alias_chain_field_prefix_const_and_state() -> None:
    graph, top, _middle = _alias_cores()
    top_scope = lexical_scope_from_core(top)
    result = top_scope.resolve_variable("ParamB.Leaf", record_graph=graph)
    assert result.kind is OutcomeKind.INHERITED
    assert result.resolved is True
    assert result.outcome.target == "Leaf"
    assert result.outcome.owner == "RootUnit"
    assert result.outcome.library is None
    assert result.outcome.path == ("ParamB", "Leaf")
    assert result.outcome.datatype == "integer"
    assert result.datatype == "integer"
    assert result.const is True
    assert result.state is True
    assert result.writable is False
    assert result.alias_depth == 2
    assert [link.target for link in result.alias_chain] == ["ParamB", "ParamA"]
    assert result.storage is not None
    assert result.storage.owner == "RootUnit"
    assert result.storage.module_path == ("Base",)
    assert result.storage.segments == (
        fold_identifier("Actual"),
        fold_identifier("Sub"),
        fold_identifier("Leaf"),
    )
    assert result.storage.field_offset == (fold_identifier("Sub"), fold_identifier("Leaf"))
    assert result.field_offset == (fold_identifier("Sub"), fold_identifier("Leaf"))
    assert result.source_name == "Leaf"
    assert result.declaration is not None and result.declaration.name == "ParamB"
    assert result.mapping is not None and result.mapping.target_name == "ParamB"
    assert resolve_variable(top_scope, VarRef(name="ParamB.Leaf"), record_graph=graph).resolved is True


def test_public_variable_alias_failures_and_literal_conversion() -> None:
    graph, top, middle = _alias_cores()
    top_scope = lexical_scope_from_core(top)
    aggregate = lexical_scope_from_core(middle)
    actual = aggregate.resolve_variable("ParamA.Sub", record_graph=graph)
    assert actual.kind is OutcomeKind.INHERITED
    assert actual.reason is OutcomeReason.NONE
    assert actual.mapping is not None
    assert actual.storage is not None
    assert actual.storage.segments == (fold_identifier("Actual"), fold_identifier("Sub"))
    missing_field = top_scope.resolve_variable("ParamB.Missing", record_graph=graph)
    assert missing_field.kind is OutcomeKind.UNRESOLVED
    assert missing_field.reason is OutcomeReason.UNKNOWN_FIELD
    assert missing_field.alias_depth == 2
    assert missing_field.owner == "OuterUnit"
    unproven_field = top_scope.resolve_variable("ParamB.Leaf")
    assert unproven_field.kind is OutcomeKind.UNRESOLVED
    assert unproven_field.reason is OutcomeReason.FIELD_UNPROVEN
    missing_name = top_scope.resolve_variable("Missing")
    assert missing_name.reason is OutcomeReason.SCOPE_MISSING
    assert missing_name.declaration is None
    assert top_scope.resolve_variable("").reason is OutcomeReason.SOURCE_MISSING
    assert top_scope.resolve_variable((IdentifierSegment("", False),)).reason is OutcomeReason.SOURCE_MISSING
    child = _scope(
        [],
        owner="ChildUnit",
        module_path=("Base", "Middle", "Child"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=top,
    )
    blocked = lexical_scope_from_core(child).resolve_variable("ParamB")
    assert blocked.reason is OutcomeReason.BOUNDARY_BLOCKED
    assert blocked.outcome.detail is not None
    literal_scope = lexical_scope_from_core(
        _scope(
            [_var("LiteralAlias", "integer")],
            mappings=(
                MappingStorage(
                    target=_var("LiteralAlias", "integer"),
                    target_name="LiteralAlias",
                    occurrence_index=0,
                    source_kind=MappingSourceKind.LITERAL,
                    source_segments=(),
                    source_literal=5,
                    declaring_module="Module",
                    caller_module="Caller",
                    field_offset=FieldPath(),
                    selected=True,
                ),
            ),
        )
    )
    literal = literal_scope.resolve_variable("LiteralAlias")
    assert literal.kind is OutcomeKind.INHERITED
    assert literal.literal_value == 5
    assert literal.converted is False


def _mapping_scope_scene() -> tuple[ScopeGraph, LexicalScope]:
    record = _record("Rec", _var("Leaf"))
    root = _scope(
        [
            _var("Actual", const=True),
            _var("StateValue", state=True),
            _var("RealValue", "real"),
            _var("RootRec", "Rec"),
            _var("Shared", state=True),
        ],
        owner="Root",
    )
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[
            _var("Speed"),
            _var("Recalc", "real"),
            _var("Glob"),
            _var("Unmapped"),
            _var("RecParam", "Rec"),
            _var("IntParam"),
            _var("DurationParam", "Duration"),
            _var("MismatchParam"),
            _var("LiteralMismatch"),
        ],
    )
    instance = _instance(
        "Inst",
        "Pump",
        mappings=[
            _mapping("Speed", "Actual"),
            _mapping("Speed", "StateValue"),
            _mapping("Recalc", literal=7),
            _mapping("Glob", "Shared", is_global=True),
            _mapping("RecParam.Leaf", "Actual"),
            _mapping("RecParam.Missing", "Actual"),
            _mapping("IntParam", "RealValue"),
            _mapping("DurationParam", literal="bad", is_duration=True),
            _mapping("MismatchParam", literal={"X": "Y"}),
            _mapping("LiteralMismatch", literal=7.5),
            _mapping("Gone", "Actual"),
        ],
    )
    picture = _picture(
        locals_=[],
        submodules=[instance],
        moduletypes=[moduletype],
    )
    # The root declarations live in a built picture; attach them directly.
    picture.localvariables = list(root.declarations.values())
    graph = ScopeGraph.from_basepicture(picture, record_graph=RecordGraph.from_datatypes([record]))
    scope = graph.scope_at(("Root", "Inst")).scope
    assert scope is not None
    return graph, scope


def test_public_mapping_resolution_covers_bindings() -> None:
    graph, scope = _mapping_scope_scene()
    assert scope.kind is ScopeKind.MODULE_TYPE_INSTANCE
    variable_binding = resolve_mapping(scope, "Speed", record_graph=graph.record_graph)
    assert variable_binding.kind is OutcomeKind.INHERITED
    assert variable_binding.resolved is True
    assert variable_binding.const is True
    assert variable_binding.writable is False
    assert variable_binding.datatype == "integer"
    assert variable_binding.formal is not None and variable_binding.formal.parameter is True
    assert variable_binding.mapping is not None
    assert variable_binding.source_name == "Actual"
    assert variable_binding.storage is not None
    assert variable_binding.storage.owner == "Root"
    assert variable_binding.storage.segments == (fold_identifier("Actual"),)
    literal_conversion = resolve_mapping(scope, "Recalc")
    assert literal_conversion.kind is OutcomeKind.RESOLVED
    assert literal_conversion.reason is OutcomeReason.LITERAL_CONVERSION
    assert literal_conversion.converted is True
    assert literal_conversion.literal_value == 7
    assert literal_conversion.datatype == "real"
    global_binding = resolve_mapping(scope, "Glob")
    assert global_binding.kind is OutcomeKind.INHERITED
    assert global_binding.state is True
    assert global_binding.storage is not None
    assert global_binding.storage.segments == (fold_identifier("Shared"),)
    dotted = resolve_mapping(scope, "RecParam.Leaf")
    assert dotted.kind is OutcomeKind.INHERITED
    assert dotted.field_offset == (fold_identifier("Leaf"),)


def test_public_mapping_resolution_covers_failures_and_missing_formals() -> None:
    graph, scope = _mapping_scope_scene()
    del graph
    target_unknown = resolve_mapping(scope, "RecParam.Missing")
    assert target_unknown.kind is OutcomeKind.UNPROVEN
    assert target_unknown.reason is OutcomeReason.TARGET_FIELD_UNKNOWN
    type_mismatch = resolve_mapping(scope, "IntParam")
    assert type_mismatch.kind is OutcomeKind.UNRESOLVED
    assert type_mismatch.reason is OutcomeReason.TYPE_MISMATCH
    assert resolve_mapping(scope, "DurationParam").reason is OutcomeReason.LITERAL_INVALID
    assert resolve_mapping(scope, "MismatchParam").reason is OutcomeReason.UNKNOWN_DATATYPE
    assert resolve_mapping(scope, "LiteralMismatch").reason is OutcomeReason.LITERAL_TYPE_MISMATCH
    absent = resolve_mapping(scope, "Unmapped")
    assert absent.kind is OutcomeKind.UNRESOLVED
    assert absent.reason is OutcomeReason.SOURCE_MISSING
    assert absent.mapping is None
    assert absent.formal is not None
    assert resolve_mapping(scope, "NoSuch").reason is OutcomeReason.UNKNOWN_TARGET
    assert resolve_mapping(scope, "").reason is OutcomeReason.SOURCE_MISSING
    duplicate = resolve_mapping(scope, "Speed", occurrence_index=1)
    assert duplicate.kind is OutcomeKind.UNRESOLVED
    assert duplicate.reason is OutcomeReason.MAPPING_INACTIVE
    assert duplicate.mapping is not None and duplicate.mapping.active is False
    assert duplicate.outcome.detail == "duplicate_target"
    stale = resolve_mapping(scope, "Gone")
    assert stale.reason is OutcomeReason.MAPPING_INACTIVE
    assert stale.outcome.detail == "unknown_target"
    missing_module_type = _instance("MissingInst", "NotDefined", mappings=[_mapping("P", "Actual")])
    missing_picture = _picture(
        locals_=[_var("Actual")],
        submodules=[missing_module_type],
        moduletypes=[],
    )
    missing_scope = ScopeGraph.from_basepicture(missing_picture).scope_at(("Root", "MissingInst")).scope
    assert missing_scope is not None
    formals_unknown = resolve_mapping(missing_scope, "P")
    assert formals_unknown.kind is OutcomeKind.UNPROVEN
    assert formals_unknown.reason is OutcomeReason.FORMALS_UNKNOWN
    assert missing_scope.lookup("P").reason is OutcomeReason.SCOPE_MISSING


def test_public_mapping_alias_broken_cycle_scope_failures_and_sources() -> None:
    target = _var("Target")
    base = _scope([_var("Real")], owner="Base")
    boundary_parent = _scope(
        [_var("Target")],
        owner="Parent",
        module_path=("Base", "Parent"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
        mappings=(_alias_mapping(target, "Real"),),
    )
    blocked_scope = lexical_scope_from_core(
        _scope(
            [_var("Target")],
            owner="Child",
            module_path=("Base", "Parent", "Child"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=boundary_parent,
            mappings=[_mapping("Target", "Real")],
            parameters=("Target",),
        )
    )
    blocked = blocked_scope.resolve_mapping("Target")
    assert blocked.kind is OutcomeKind.UNRESOLVED
    assert blocked.reason is OutcomeReason.BOUNDARY_BLOCKED

    caller_missing = _scope(
        [_var("A")],
        owner="Caller",
        mappings=(_alias_mapping(_var("A"), "Missing"),),
    )
    broken_caller = lexical_scope_from_core(
        _scope(
            [_var("Target")],
            owner="Child",
            module_path=("Base", "Child"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=caller_missing,
            mappings=[_mapping("Target", "A")],
            parameters=("Target",),
        )
    )
    broken = broken_caller.resolve_mapping("Target")
    assert broken.reason is OutcomeReason.ALIAS_BROKEN
    assert broken.alias_depth == 1

    caller_cycle = _scope(
        [_var("A")],
        owner="Caller",
        mappings=(_alias_mapping(_var("A"), "A"),),
    )
    cyclic_scope = lexical_scope_from_core(
        _scope(
            [_var("Target")],
            owner="Child",
            module_path=("Base", "Child"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=caller_cycle,
            mappings=[_mapping("Target", "A")],
            parameters=("Target",),
        )
    )
    cycle = cyclic_scope.resolve_mapping("Target")
    assert cycle.reason is OutcomeReason.ALIAS_CYCLE

    caller = _scope([_var("Actual")], owner="Caller")
    child = lexical_scope_from_core(
        _scope(
            [
                _var("Target"),
                _var("SourceMissing"),
                _var("GlobalMissing"),
                _var("EmptyLiteral"),
            ],
            owner="Child",
            module_path=("Base", "Child"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=caller,
            mappings=[
                _mapping("Target", "NoSuch"),
                _mapping("SourceMissing", None),
                _mapping("GlobalMissing", None, is_global=True),
                _mapping("EmptyLiteral", literal=None),
            ],
            parameters=("Target", "SourceMissing", "GlobalMissing", "EmptyLiteral"),
        )
    )
    missing_source = child.resolve_mapping("Target")
    assert missing_source.reason is OutcomeReason.SCOPE_MISSING
    assert child.resolve_mapping("SourceMissing").reason is OutcomeReason.SOURCE_MISSING
    assert child.resolve_mapping("GlobalMissing").reason is OutcomeReason.SOURCE_MISSING
    assert child.resolve_mapping("EmptyLiteral").reason is OutcomeReason.SOURCE_MISSING


def test_public_mapping_raw_parameter_entries_and_alias_literal() -> None:
    target = _var("Alias")
    raw_mapping = _mapping("Alias", "Actual")
    scope = lexical_scope_from_core(
        _scope(
            [target, _var("Actual")],
            owner="Unit",
            mappings=(raw_mapping,),
            parameters=("Alias",),
        )
    )
    assert len(scope.mappings) == 1
    assert scope.mappings[0].target_name == "Alias"
    resolved = scope.resolve_variable("Alias")
    assert resolved.kind is OutcomeKind.INHERITED
    assert resolved.storage is not None
    assert resolved.storage.segments == (fold_identifier("Actual"),)


def _global_scope_scene() -> tuple[LexicalScope, LexicalScope]:
    root = _scope(
        [
            _var("Shared", const=True, state=True),
            _var("RootOnly"),
            _var("Dup", "integer"),
        ],
        owner="RootUnit",
        module_path=("Base",),
    )
    frame = _scope(
        [_var("FrameOnly", "real"), _var("Shared", "real")],
        owner="FrameUnit",
        module_path=("Base", "Frame"),
        kind=ScopeKind.FRAME,
        parent=root,
    )
    module = _scope(
        [_var("ModuleOnly"), _var("Dup", "integer"), _var("Param", const=True)],
        owner="ModuleUnit",
        module_path=("Base", "Frame", "Module"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=frame,
        mappings=(_alias_mapping(_var("Param"), "Actual"),),
        parameters=("Param",),
    )
    inner = _scope(
        [],
        owner="InnerUnit",
        module_path=("Base", "Frame", "Module", "Inner"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=module,
    )
    return lexical_scope_from_core(inner), lexical_scope_from_core(root)


def test_public_global_resolution_climbs_frames_and_stops_at_first_match() -> None:
    inner_scope, root_scope = _global_scope_scene()
    shared = inner_scope.resolve_global("Shared")
    assert shared.kind is OutcomeKind.RESOLVED
    assert shared.resolved is True
    assert shared.declaration is not None and shared.declaration.name == "Shared"
    assert shared.scope is not None and shared.scope.module_path == ("Base",)
    assert shared.datatype == "integer"
    assert shared.const is True
    assert shared.state is True
    assert shared.writable is False
    assert shared.alias_chain == ()
    assert shared.alias_depth is None
    assert shared.storage is not None
    assert shared.storage.owner == "RootUnit"
    assert shared.storage.segments == (fold_identifier("Shared"),)
    root_only = inner_scope.resolve_global("RootOnly")
    assert root_only.scope is not None and root_only.scope.module_path == ("Base",)
    module_only = inner_scope.resolve_global("ModuleOnly")
    assert module_only.scope is not None and module_only.scope.module_path == ("Base", "Frame", "Module")
    assert inner_scope.resolve_global("FrameOnly").reason is OutcomeReason.GLOBAL_TOP
    assert inner_scope.resolve_global("Missing").reason is OutcomeReason.GLOBAL_TOP
    assert inner_scope.resolve_global("").reason is OutcomeReason.SOURCE_MISSING
    assert inner_scope.resolve_global(None).reason is OutcomeReason.SOURCE_MISSING
    stopped = inner_scope.resolve_global("Dup.Missing")
    assert stopped.kind is OutcomeKind.UNRESOLVED
    assert stopped.reason is OutcomeReason.UNKNOWN_FIELD
    assert stopped.declaration is not None and stopped.declaration.name == "Dup"
    assert stopped.scope is not None and stopped.scope.module_path == ("Base", "Frame", "Module")
    assert stopped.root_datatype is ScalarDatatype.INTEGER
    assert stopped.outcome.detail is not None
    parameter = inner_scope.resolve_global("Param")
    assert parameter.kind is OutcomeKind.RESOLVED
    assert parameter.const is False
    assert parameter.writable is True
    assert parameter.alias_chain == ()
    assert parameter.storage is not None
    assert parameter.storage.owner == "ModuleUnit"
    assert parameter.storage.segments == (fold_identifier("Param"),)
    assert resolve_global(root_scope, "RootOnly").resolved is True
    assert root_scope.resolve_global(VarRef("Shared")).resolved is True


def test_public_global_resolution_reports_cycle_and_missing_capability() -> None:
    cycling_scope = lexical_scope_from_core(
        _CyclingScope(
            parent=None,
            owner="CycleUnit",
            module_path=("Base",),
            kind=ScopeKind.BASE_PICTURE,
            declarations={fold_identifier("Known"): _var("Known")},
        )
    )
    assert cycling_scope.resolve_global("Known").reason is OutcomeReason.GLOBAL_CYCLE
    parent_cycle = _scope([_var("Known")], owner="ParentCycle")
    object.__setattr__(parent_cycle, "parent", parent_cycle)
    assert lexical_scope_from_core(parent_cycle).resolve_global("Known").reason is OutcomeReason.GLOBAL_CYCLE
    no_capability = lexical_scope_from_core(
        _NoCapabilityScope(
            parent=None,
            owner="NoCapability",
            module_path=("Base",),
            kind=ScopeKind.BASE_PICTURE,
            declarations={fold_identifier("Known"): _var("Known")},
        )
    )
    assert no_capability.resolve_global("Known").reason is OutcomeReason.GLOBAL_NO_CAPABILITY
    empty_scopes = lexical_scope_from_core(
        _EmptyScopesScope(
            parent=None,
            owner="EmptyScopes",
            module_path=("Base",),
            kind=ScopeKind.BASE_PICTURE,
            declarations={fold_identifier("Known"): _var("Known")},
        )
    )
    assert empty_scopes.resolve_global("Known").reason is OutcomeReason.GLOBAL_NO_CAPABILITY


def test_public_variable_failure_without_a_root_declaration_falls_back_to_scope() -> None:
    scope = lexical_scope_from_core(_scope([_var("Value")], owner="Fallback"))
    result = ResolvedVariableStorage(
        status=BindingStatus.UNRESOLVED,
        reason=BindingReason.FIELD_UNKNOWN,
        identity=None,
        datatype=None,
        const=False,
        state=None,
        writable=False,
        alias_chain=(),
        field_offset=FieldPath(),
        source_name=None,
    )
    outcome = scope._refine_variable_failure(
        ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.UNKNOWN_FIELD),
        result=result,
        root_details=DeclarationLookup(),
        segments=(IdentifierSegment("Value", False),),
        span=None,
    )
    assert outcome.owner == "Fallback"
    assert outcome.scope == "base_picture"


def test_public_input_normalization_and_unknown_types() -> None:
    scope = lexical_scope_from_core(_scope([_var("Value")]))
    with pytest.raises(TypeError, match="unsupported identifier value"):
        scope.lookup(object())
    with pytest.raises(TypeError, match="unsupported identifier value"):
        scope.resolve_variable(object())
    with pytest.raises(TypeError, match="unsupported identifier segment"):
        scope.resolve_variable([object()])
    result = scope.resolve_variable((IdentifierSegment("Value", False),))
    assert result.kind is OutcomeKind.RESOLVED
    assert scope.resolve_variable(["Value"]).resolved is True
    assert scope.resolve_variable(IdentifierSegment("", False)).reason is OutcomeReason.SOURCE_MISSING
    assert scope.lookup(IdentifierSegment("Value", False)).resolved is True
    assert scope.lookup([IdentifierSegment("Value", False)]).resolved is True
    assert scope.lookup([]).reason is OutcomeReason.SCOPE_MISSING
    assert scope.lookup(".").reason is OutcomeReason.SCOPE_MISSING
    ignored_mapping = lexical_scope_from_core(_scope([_var("Value")], mappings=(object(),)))
    assert ignored_mapping.mappings == ()
    boundary = _scope(
        [],
        owner="Boundary",
        module_path=("Boundary",),
        kind=ScopeKind.SINGLE_MODULE,
    )
    hidden_frame = _scope(
        [_var("FrameOnly")],
        owner="Boundary",
        module_path=("Boundary", "Frame"),
        kind=ScopeKind.FRAME,
        parent=boundary,
    )
    hidden_lookup = lexical_scope_from_core(hidden_frame).lookup("FrameOnly")
    assert hidden_lookup.reason is OutcomeReason.BOUNDARY_BLOCKED
    outcome = ResolutionOutcome(kind=OutcomeKind.RESOLVED)
    assert (
        ScopeDeclaration(
            name="X",
            datatype="integer",
            state=False,
            const=False,
            modifiers=(),
            parameter=False,
            generated=False,
        ).datatype_text
        == "integer"
    )
    assert isinstance(outcome, ResolutionOutcome)


def _facade_scopes() -> tuple[LexicalScope, LexicalScope]:
    root = _scope([_var("CallerVar"), _var("StateValue", state=True)], owner="Root")
    instance = _scope(
        [],
        owner="Root",
        module_path=("Base", "Inst"),
        kind=ScopeKind.MODULE_TYPE_INSTANCE,
        parent=root,
    )
    return lexical_scope_from_core(root), lexical_scope_from_core(instance)


def test_public_resolution_facade_instance_boundary_and_blocked_lookup() -> None:
    root_scope_public, instance_scope = _facade_scopes()
    blocked_variable = instance_scope.resolve_variable("CallerVar")
    assert blocked_variable.resolved is False
    assert blocked_variable.kind is OutcomeKind.UNRESOLVED
    assert blocked_variable.reason is OutcomeReason.BOUNDARY_BLOCKED
    assert blocked_variable.declaration is None
    assert blocked_variable.library is None
    assert blocked_variable.path == ("CallerVar",)
    assert instance_scope.resolve_variable("Missing").reason is OutcomeReason.SCOPE_MISSING
    blocked = instance_scope.lookup("CallerVar")
    assert blocked.blocked is True
    assert blocked.kind is OutcomeKind.UNRESOLVED
    assert blocked.reason is OutcomeReason.BOUNDARY_BLOCKED
    assert blocked.owner == "Root"
    assert blocked.library is None
    assert blocked.path == ("Base", "Inst", "CallerVar")
    declaration = root_scope_public.lookup("CallerVar")
    assert declaration.resolved is True
    assert declaration.owner == "Root"
    assert declaration.path == ("Base", "CallerVar")


def test_public_resolution_facade_detached_scope_and_moduletype_paths() -> None:
    graph = ScopeGraph.from_basepicture(_picture(name="Graph", locals_=[_var("GraphVar")]))
    custom_parent = _scope([_var("ParentVar")], owner="Custom", module_path=("Custom",))
    custom_child = _scope(
        [],
        owner="Custom",
        module_path=("Custom", "Child"),
        kind=ScopeKind.FRAME,
        parent=custom_parent,
    )
    detached = lexical_scope_from_core(custom_child, graph=graph)
    detached_lookup = detached.lookup("ParentVar")
    assert detached_lookup.resolved is True
    assert detached_lookup.library is None
    assert detached_lookup.owner == "Custom"
    assert detached_lookup.path == ("Custom", "ParentVar")
    path_found = graph.scope_at(("Graph",))
    assert path_found.kind is OutcomeKind.RESOLVED
    assert path_found.reason is OutcomeReason.NONE
    assert path_found.owner == "Graph"
    assert path_found.library is None
    assert path_found.path == ("Graph",)
    path_missing = graph.scope_at(("Graph", "Missing"))
    assert path_missing.kind is OutcomeKind.UNRESOLVED
    assert path_missing.owner == "Graph"
    assert path_missing.library is None
    assert path_missing.path == ("Graph", "Missing")
    local_type = ModuleTypeDef(name="LocalType")
    module_graph = ScopeGraph.from_basepicture(
        _picture(name="ModuleRoot", moduletypes=[local_type]),
    )
    module_type = module_graph.resolve_moduletype("LocalType")
    assert module_type.resolved is True
    assert module_type.owner == "ModuleRoot"
    assert module_type.library is None
    assert module_type.path == ("LocalType",)
    module_missing = module_graph.resolve_moduletype("MissingType")
    assert module_missing.owner == "ModuleRoot"
    assert module_missing.library is None
    assert module_missing.path == ("MissingType",)


def test_public_resolution_facade_mapping_and_global_failure_properties() -> None:
    root_scope_public, _instance = _facade_scopes()
    target = _var("Alias")
    binding = build_mapping_storage(
        [_mapping("Alias", "MissingVar")],
        [target],
        declaring_module="Root",
        caller_module="Caller",
    )[0]
    caller = _scope(
        [target],
        owner="Root",
        module_path=("Root",),
        kind=ScopeKind.SINGLE_MODULE,
        mappings=(binding,),
        parameters=("Alias",),
    )
    caller_scope = lexical_scope_from_core(caller)
    binding_result = caller_scope.resolve_mapping("Alias")
    assert binding_result.kind is OutcomeKind.UNRESOLVED
    assert binding_result.reason is OutcomeReason.SCOPE_MISSING
    assert binding_result.alias_chain == ()
    assert binding_result.alias_depth is None
    assert binding_result.owner == "Root"
    assert binding_result.library is None
    assert binding_result.path == ("Alias",)
    assert caller_scope.resolve_variable("Alias").reason is OutcomeReason.ALIAS_BROKEN
    global_result = root_scope_public.resolve_global("Missing")
    assert global_result.kind is OutcomeKind.UNRESOLVED
    assert global_result.reason is OutcomeReason.GLOBAL_TOP
    assert global_result.owner == "Root"
    assert global_result.library is None
    assert global_result.path == ("Missing",)
    assert global_result.alias_chain == ()
    assert global_result.alias_depth is None
    assert global_result.writable is False
    state_result = root_scope_public.resolve_global("StateValue")
    assert state_result.state is True
    assert state_result.kind is OutcomeKind.RESOLVED
    assert state_result.reason is OutcomeReason.NONE
    assert state_result.declaration is not None
    assert state_result.scope is not None
    assert state_result.storage is not None
    assert state_result.datatype == "integer"
    assert state_result.owner == "Root"
    assert state_result.library is None
    assert state_result.alias_chain == ()
    assert state_result.path == ("StateValue",)
    assert root_scope_public.lookup("StateValue").declaration is not None


def test_public_resolution_facade_unknown_formals_and_record_mapping() -> None:
    mapping_storage = build_mapping_storage(
        [_mapping("P", "Missing")],
        None,
        declaring_module="Root",
        caller_module="Root",
    )[0]
    unknown_formals_scope = lexical_scope_from_core(
        _scope(
            [],
            owner="Root",
            kind=ScopeKind.SINGLE_MODULE,
            mappings=(mapping_storage,),
            parameters=(),
        )
    )
    assert unknown_formals_scope.mappings[0].target_datatype_text is None
    rec_target = _var("RecParam", "Rec")
    record_mapping = build_mapping_storage(
        [_mapping("RecParam", "Value")],
        [rec_target],
        declaring_module="Root",
        caller_module="Root",
    )[0]
    assert _scope_mapping_text(record_mapping) == "Rec"


def _scope_mapping_text(storage: MappingStorage) -> str | None:
    scope = lexical_scope_from_core(
        _scope(
            [_var("RecParam", "Rec")],
            owner="Root",
            kind=ScopeKind.SINGLE_MODULE,
            mappings=(storage,),
            parameters=("RecParam",),
        )
    )
    return scope.mappings[0].target_datatype_text
