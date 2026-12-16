"""Focused tests for Wave 3 immutable scopes and the scope builder."""

from __future__ import annotations

from collections.abc import Sequence as ABCSequence
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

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
    Sequence,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCStep,
    SFCTransition,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import (
    IdentifierSegment,
    folded_segment_path,
    parse_identifier_segments,
)
from sattline_parser.names import fold_identifier
from sattline_parser.validation.mapping_storage import MappingStorage
from sattline_parser.validation.scope_builder import ScopeBuilder, VisibleDefinitions
from sattline_parser.validation.symbols import (
    Scope,
    ScopeKind,
    ScopeOrigin,
    build_scope,
    is_const_reference,
    resolve_var,
    resolve_var_chain,
)


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name)


def _var(name: str, datatype: str = "Integer") -> Variable:
    return Variable(name=name, datatype=datatype)


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source),
    )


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
    params: ABCSequence[Variable] = (),
    locals_: ABCSequence[Variable] = (),
    submodules: ABCSequence[SingleModule | FrameModule | ModuleTypeInstance] = (),
    modulecode: ModuleCode | None = None,
) -> FrameModule:
    return FrameModule(
        header=_header(name),
        moduleparameters=list(params),
        localvariables=list(locals_),
        submodules=list(submodules),
        modulecode=modulecode,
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
    body: list[SFCBodyItem] = [
        SFCStep(kind="step", name=step_name, code=SFCCodeBlocks()),
        SFCTransition(name=transition_name, condition=None),
    ]
    sequence = Sequence(
        name=sequence_name,
        type="SEQUENCE",
        seqcontrol=seqcontrol,
        seqtimer=seqtimer,
        code=body,
    )
    return ModuleCode(sequences=[sequence])


class _FakeTargetView:
    def __init__(self, moduletypes: ABCSequence[ModuleTypeDef]) -> None:
        self._moduletypes = {fold_identifier(item.name): item for item in moduletypes}

    def lookup_datatype(self, name: str) -> DataType | None:
        return None

    def lookup_moduletype(self, name: str) -> ModuleTypeDef | None:
        return self._moduletypes.get(fold_identifier(name))


def test_scope_kinds_owners_and_module_paths() -> None:
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[_var("Speed")],
        localvariables=[_var("Running", "Boolean")],
    )
    grandchild = _single("Grandchild", locals_=[_var("GrandchildVar")])
    child = _single("Child", locals_=[_var("ChildVar")], submodules=[grandchild])
    frame = _frame("Frame", locals_=[_var("FrameVar")])
    nested = _single("Nested", locals_=[_var("NestedVar")])
    instance = _instance("PumpInst", "Pump")
    frame.submodules.append(nested)
    picture = _picture(locals_=[_var("RootVar")], submodules=[child, frame, instance], moduletypes=[moduletype])
    builder = ScopeBuilder(picture)

    root_scope = builder.build()
    child_scope = builder.scope_for(child)
    grandchild_scope = builder.scope_for(grandchild)
    frame_scope = builder.scope_for(frame)
    nested_scope = builder.scope_for(nested)
    instance_scope = builder.scope_for(instance)
    moduletype_scope = builder.scope_for(moduletype)

    assert root_scope is not None
    assert root_scope.kind is ScopeKind.BASE_PICTURE
    assert root_scope.owner == "Root"
    assert root_scope.module_path == ("Root",)

    assert child_scope is not None
    assert child_scope.kind is ScopeKind.SINGLE_MODULE
    assert child_scope.owner == "Root"
    assert child_scope.module_path == ("Root", "Child")

    assert grandchild_scope is not None
    assert grandchild_scope.kind is ScopeKind.SINGLE_MODULE
    assert grandchild_scope.parent is child_scope
    assert grandchild_scope.module_path == ("Root", "Child", "Grandchild")
    assert grandchild_scope.lookup("GrandchildVar") is not None

    assert frame_scope is not None
    assert frame_scope.kind is ScopeKind.FRAME
    assert frame_scope.owner == "Root"
    assert frame_scope.module_path == ("Root", "Frame")

    assert nested_scope is not None
    assert nested_scope.kind is ScopeKind.SINGLE_MODULE
    assert nested_scope.owner == "Root"
    assert nested_scope.module_path == ("Root", "Frame", "Nested")

    assert instance_scope is not None
    assert instance_scope.kind is ScopeKind.MODULE_TYPE_INSTANCE
    assert instance_scope.owner == "Root"
    assert instance_scope.module_path == ("Root", "PumpInst")

    assert moduletype_scope is not None
    assert moduletype_scope.kind is ScopeKind.MODULE_TYPE
    assert moduletype_scope.owner == "Root"
    assert moduletype_scope.module_path == ("Pump",)

    assert builder.scope_for(None) is None
    assert builder.scope_for(object()) is None


def test_scope_origin_default_and_override() -> None:
    child = _single("Child", locals_=[_var("ChildVar")])
    picture = _picture(submodules=[child])

    default_builder = ScopeBuilder(picture)
    default_root = default_builder.build()
    default_child = default_builder.scope_for(child)
    assert default_root.origin is ScopeOrigin.SOURCE
    assert default_child is not None and default_child.origin is ScopeOrigin.SOURCE

    owner_override = "UnitOwner"
    target_builder = ScopeBuilder(picture, owner=owner_override, origin=ScopeOrigin.TARGET_VIEW)
    target_root = target_builder.build()
    target_child = target_builder.scope_for(child)
    assert target_root.owner == owner_override
    assert target_root.origin is ScopeOrigin.TARGET_VIEW
    assert target_child is not None
    assert target_child.owner == "UnitOwner"
    assert target_child.origin is ScopeOrigin.TARGET_VIEW


def test_scope_immutability_and_copied_declarations() -> None:
    declarations = {fold_identifier("Value"): _var("Value")}
    scope = Scope(declarations=declarations)
    original = scope.lookup("Value")

    declarations[fold_identifier("Later")] = _var("Later")
    assert original is not None
    assert scope.lookup("Later") is None

    assert isinstance(scope.declarations, MappingProxyType)
    with pytest.raises(FrozenInstanceError):
        scope.__setattr__("origin", ScopeOrigin.TARGET_VIEW)


def test_lookup_segment_edge_cases() -> None:
    quoted_root = _var("'A.B'", "Integer")
    scope = Scope(declarations={fold_identifier("'A.B'"): quoted_root})

    assert scope.lookup_root("") is None
    assert scope.lookup_root(IdentifierSegment("", False)) is None
    assert scope.lookup_root("'A.B'") is quoted_root
    assert scope.lookup_segments("'A.B'") is quoted_root
    assert scope.lookup_segments(IdentifierSegment("'A.B'", True)) is quoted_root
    assert scope.lookup_segments([]) is None
    assert scope.lookup_segments([IdentifierSegment("", False)]) is None
    assert scope.lookup_segments([IdentifierSegment("", False), IdentifierSegment("'A.B'", True)]) is quoted_root


def test_module_boundary_and_transparent_frame_lookup() -> None:
    frame_local = _frame("Frame", locals_=[_var("FrameLocal")])
    inner = _single("Inner", locals_=[_var("InnerLocal")])
    frame_local.submodules.append(inner)
    child = _single("Child", locals_=[_var("ChildLocal")])
    picture = _picture(
        params=[_var("RootParam")],
        locals_=[_var("RootLocal")],
        submodules=[child, frame_local],
    )
    builder = ScopeBuilder(picture)
    root = builder.build()
    child_scope = builder.scope_for(child)
    frame_scope = builder.scope_for(frame_local)
    inner_scope = builder.scope_for(inner)

    assert child_scope is not None
    assert child_scope.parent is root
    assert child_scope.lookup("ChildLocal") is not None
    assert child_scope.lookup("RootLocal") is None
    assert child_scope.lookup("RootParam") is None

    assert frame_scope is not None
    assert frame_scope.declarations.get(fold_identifier("FrameLocal")) is not None
    assert frame_scope.lookup("FrameLocal") is None
    assert frame_scope.lookup("RootLocal") is not None
    assert frame_scope.lookup("ROOTPARAM") is not None

    assert inner_scope is not None
    assert inner_scope.parent is root
    assert inner_scope.lookup("InnerLocal") is not None
    assert inner_scope.lookup("RootLocal") is None
    assert inner_scope.lookup("FrameLocal") is None

    assert root.declaration_scopes() == (root,)
    assert child_scope.declaration_scopes() == (child_scope, root)


def test_module_type_definition_starts_its_own_scope() -> None:
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[_var("Speed")],
        localvariables=[_var("Hidden")],
        submodules=[_single("Inner", locals_=[_var("InnerLocal")])],
    )
    picture = _picture(locals_=[_var("RootLocal")], moduletypes=[moduletype])
    builder = ScopeBuilder(picture)
    root = builder.build()
    scope = builder.scope_for(moduletype)
    inner = builder.scope_for(moduletype.submodules[0])

    assert scope is not None
    assert scope.parent is root
    assert scope.declaration_scopes() == (scope, root)
    assert scope.lookup("Speed") is not None
    assert scope.lookup("Hidden") is not None
    assert scope.lookup("RootLocal") is None
    assert root.lookup("Speed") is None

    assert inner is not None
    assert inner.parent is scope
    assert inner.module_path == ("Pump", "Inner")
    assert inner.lookup("InnerLocal") is not None
    assert inner.lookup("Speed") is None


def test_module_type_instance_formals_and_caller_scope() -> None:
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[_var("Speed"), _var("Mode", "Boolean")],
        localvariables=[_var("Hidden")],
    )
    mappings = [_mapping("Speed", "MainVar")]
    instance = _instance("PumpInst", "Pump", mappings=mappings)
    picture = _picture(locals_=[_var("MainVar")], submodules=[instance], moduletypes=[moduletype])
    builder = ScopeBuilder(picture)
    root = builder.build()
    instance_scope = builder.scope_for(instance)

    assert instance_scope is not None
    assert instance_scope.parent is root
    assert instance_scope.caller_scope is root
    assert root.caller_scope is None
    assert instance_scope.lookup("Speed") is not None
    assert instance_scope.lookup("SPEED") is not None
    assert instance_scope.lookup("Mode") is not None
    assert instance_scope.lookup("Hidden") is None
    assert instance_scope.lookup("MainVar") is None
    assert instance_scope.parameters == frozenset({fold_identifier("Speed"), fold_identifier("Mode")})
    assert len(instance_scope.mappings) == 1
    mapping = instance_scope.mappings[0]
    assert isinstance(mapping, MappingStorage)
    assert mapping.target_name == "Speed"


def test_instance_formals_from_visible_definitions_and_target_view() -> None:
    visible_type = ModuleTypeDef(name="VisibleType", moduleparameters=[_var("VisibleParam")])
    visible = VisibleDefinitions(moduletypes=[visible_type])
    picture = _picture(submodules=[_instance("One", "visibletype")])

    visible_builder = ScopeBuilder(picture, visible_definitions=visible)
    visible_root = visible_builder.build()
    visible_instance = visible_builder.scope_for(picture.submodules[0])
    assert visible_instance is not None
    assert visible_instance.lookup("VisibleParam") is not None
    assert visible_instance.caller_scope is visible_root

    target_type = ModuleTypeDef(name="TargetType", moduleparameters=[_var("TargetParam")])
    target_picture = _picture(submodules=[_instance("Two", "targettype")])
    target_builder = ScopeBuilder(target_picture, target_view=_FakeTargetView([target_type]))
    target_root = target_builder.build()
    target_instance = target_builder.scope_for(target_picture.submodules[0])
    assert target_instance is not None
    assert target_instance.lookup("TargetParam") is not None
    assert target_instance.caller_scope is target_root

    fallback_picture = _picture(submodules=[_instance("Three", "targettype")])
    fallback_builder = ScopeBuilder(
        fallback_picture,
        visible_definitions=VisibleDefinitions(),
        target_view=_FakeTargetView([target_type]),
    )
    fallback_root = fallback_builder.build()
    fallback_instance = fallback_builder.scope_for(fallback_picture.submodules[0])
    assert fallback_instance is not None
    assert fallback_instance.lookup("TargetParam") is not None
    assert fallback_instance.caller_scope is fallback_root


def test_visible_definitions_accept_sequence_and_mapping() -> None:
    datatype = DataType(name="Rec", description=None, datecode=None, var_list=[_var("Field")])
    moduletype = ModuleTypeDef(name="Pump", moduleparameters=[_var("Speed")])

    from_sequence = VisibleDefinitions(datatypes=[datatype], moduletypes=[moduletype])
    assert from_sequence.datatypes == (datatype,)
    assert from_sequence.moduletypes == (moduletype,)
    assert from_sequence.lookup_datatype("rec") is datatype
    assert from_sequence.lookup_moduletype("PUMP") is moduletype
    assert from_sequence.lookup_datatype("Other") is None
    assert from_sequence.lookup_moduletype("Other") is None

    from_mapping = VisibleDefinitions(
        datatypes={"Rec": datatype},
        moduletypes={"Pump": moduletype},
    )
    assert from_mapping.datatypes == (datatype,)
    assert from_mapping.moduletypes == (moduletype,)
    assert from_mapping.lookup_datatype("REC") is datatype
    assert from_mapping.lookup_moduletype("pump") is moduletype


def test_local_moduletype_wins_over_visible_definitions() -> None:
    local_type = ModuleTypeDef(name="Pump", moduleparameters=[_var("LocalParam")])
    visible_type = ModuleTypeDef(name="Pump", moduleparameters=[_var("VisibleParam")])
    instance = _instance("Inst", "Pump")
    second_instance = _instance("Inst2", "Pump")
    picture = _picture(submodules=[instance, second_instance], moduletypes=[local_type])
    builder = ScopeBuilder(
        picture,
        visible_definitions=VisibleDefinitions(moduletypes=[visible_type]),
    )
    root = builder.build()
    instance_scope = builder.scope_for(instance)
    second_scope = builder.scope_for(second_instance)

    assert instance_scope is not None
    assert instance_scope.lookup("LocalParam") is not None
    assert instance_scope.lookup("VisibleParam") is None
    assert second_scope is not None
    assert second_scope.lookup("LocalParam") is not None
    assert root.lookup("LocalParam") is None


def test_quoted_identifier_segments_and_period_content() -> None:
    box = DataType(name="Box", description=None, datecode=None, var_list=[_var("'x.y'")])
    records = {fold_identifier("Box"): box}
    quoted_root = _var("'A.B'", "Box")
    picture = _picture(locals_=[quoted_root, _var("Rec", "Box"), _var("Unknown", "MissingRec")])
    builder = ScopeBuilder(picture)
    scope = builder.build()

    assert scope.lookup("'A.B'") is quoted_root
    assert scope.lookup("'a.b'") is quoted_root
    assert scope.lookup("'A.B'.Field") is quoted_root
    assert scope.lookup_root(IdentifierSegment("'A.B'", True)) is quoted_root
    assert scope.lookup_segments(parse_identifier_segments("'A.B'.Field")) is quoted_root
    assert scope.lookup("A.B") is None
    assert scope.lookup("'A'") is None

    chain = resolve_var_chain(VarRef("'A.B'.'x.y'"), scope, records)
    assert [variable.name for variable in chain] == ["'A.B'", "'x.y'"]
    assert resolve_var(VarRef("Rec.'x.y'"), scope, records) is box.var_list[0]
    assert resolve_var_chain(VarRef(""), scope, records) == ()
    assert resolve_var_chain(VarRef("Missing"), scope, records) == ()
    assert resolve_var_chain(VarRef("Unknown.Field"), scope, records) == ()
    assert resolve_var_chain(VarRef("Rec.Missing"), scope, records) == ()
    assert folded_segment_path("'A.B'.'x.y'") == (fold_identifier("'A.B'"), fold_identifier("'x.y'"))
    segment = IdentifierSegment("'A.B'", True)
    assert segment.content == "A.B"
    assert IdentifierSegment("Plain", False).content == "Plain"
    assert segment.byte_length == 5
    assert segment.encoded_bytes == b"'A.B'"
    assert parse_identifier_segments("A'B.C") == (
        IdentifierSegment("A'B", False),
        IdentifierSegment("C", False),
    )


def test_scope_helper_branches_and_legacy_build_scope() -> None:
    first = _var("Value", "Integer")
    second = _var("VALUE", "Boolean")
    limit = Variable(name="Limit", datatype="Integer", const=True)
    parent = build_scope(None, [first, second, limit])
    child = build_scope(parent, [_var("Child", "Integer")])

    assert parent.lookup("value") is first
    assert child.lookup("VALUE") is first
    assert child.lookup("Child") is not None
    assert is_const_reference(VarRef("Limit"), child, {}) is True
    assert is_const_reference(VarRef("Value"), child, {}) is False
    assert Scope(declarations={}).lookup_root(".X") is None


def test_duplicate_folded_variable_keys_keep_first_declaration() -> None:
    first = _var("Value", "Integer")
    second = _var("VALUE", "Boolean")
    picture = _picture(params=[first], locals_=[second])
    scope = ScopeBuilder(picture).build()

    assert scope.lookup("value") is first
    assert scope.lookup("VALUE") is first
    assert list(scope.declarations) == [fold_identifier("Value")]
    assert scope.declarations[fold_identifier("Value")] is first


def test_generated_sequence_variables_in_owning_module_scope() -> None:
    picture = _picture(modulecode=_sequence_code(sequence_name="MainSeq", step_name="StepOne"))
    scope = ScopeBuilder(picture).build()

    sequence = scope.lookup("MainSeq")
    step = scope.lookup("StepOne")
    transition = scope.lookup("Trans")
    assert sequence is not None
    assert step is not None
    assert transition is not None
    assert sequence.datatype_text == "SeqListAttributes"
    assert step.datatype_text == "StepStatus"
    assert transition.datatype_text == "TransitionStatus"
    assert scope.lookup("STEPONE") is step


def test_generated_sequence_collision_does_not_duplicate_name() -> None:
    existing = _var("Seq", "Integer")
    picture = _picture(
        locals_=[existing],
        modulecode=_sequence_code(sequence_name="Seq", step_name="StepOne"),
    )
    scope = ScopeBuilder(picture).build()

    assert scope.lookup("Seq") is existing
    assert set(scope.declarations) == {
        fold_identifier("Seq"),
        fold_identifier("StepOne"),
        fold_identifier("Trans"),
    }
    assert scope.lookup("StepOne") is not None


def test_frame_sequence_belongs_to_nearest_non_frame_scope() -> None:
    inner = _single("Inner", modulecode=_sequence_code(sequence_name="InnerSeq", step_name="InnerStep"))
    frame = _frame(
        "Frame",
        locals_=[_var("FrameLocal")],
        submodules=[inner],
        modulecode=_sequence_code(
            sequence_name="FrameSeq",
            step_name="FrameStep",
            transition_name="FrameTrans",
        ),
    )
    picture = _picture(submodules=[frame])
    builder = ScopeBuilder(picture)
    root = builder.build()
    frame_scope = builder.scope_for(frame)
    inner_scope = builder.scope_for(inner)

    assert root.lookup("FrameSeq") is not None
    assert root.lookup("FrameStep") is not None
    assert root.lookup("FrameTrans") is not None
    assert root.lookup("InnerSeq") is None
    assert root.lookup("InnerStep") is None

    assert frame_scope is not None
    assert fold_identifier("FrameSeq") not in frame_scope.declarations
    assert fold_identifier("FrameStep") not in frame_scope.declarations
    assert fold_identifier("FrameLocal") in frame_scope.declarations
    assert frame_scope.lookup("FrameSeq") is root.lookup("FrameSeq")

    assert inner_scope is not None
    assert inner_scope.lookup("InnerSeq") is not None
    assert inner_scope.lookup("InnerStep") is not None
    assert inner_scope.lookup("FrameSeq") is None


def test_build_index_and_instance_local_caching() -> None:
    child = _single("Child", locals_=[_var("ChildVar")])
    instance = _instance("Inst", "Missing")
    picture = _picture(submodules=[child, instance])
    builder = ScopeBuilder(picture)

    root = builder.build()
    assert builder.build() is root
    index = builder.build_index()
    assert set(index) == {("Root",), ("Root", "Child"), ("Root", "Inst")}
    assert index[("Root",)] is root
    assert index[("Root", "Child")] is builder.scope_for(child)
    assert isinstance(index, MappingProxyType)
    assert builder.build_index() is index


class _MissingRootScopeBuilder(ScopeBuilder):
    def _build_tree(self) -> None:
        pass


def test_build_rejects_a_builder_without_a_root_scope() -> None:
    with pytest.raises(RuntimeError, match="did not create a root scope"):
        _MissingRootScopeBuilder(_picture()).build()


def test_two_builders_do_not_share_a_cache() -> None:
    instance = _instance("Inst", "Pump")
    picture = _picture(submodules=[instance])
    type_a = ModuleTypeDef(name="Pump", moduleparameters=[_var("ParamA")])
    type_b = ModuleTypeDef(name="Pump", moduleparameters=[_var("ParamB")])

    builder_a = ScopeBuilder(picture, visible_definitions=VisibleDefinitions(moduletypes=[type_a]))
    builder_b = ScopeBuilder(picture, visible_definitions=VisibleDefinitions(moduletypes=[type_b]))
    root_a = builder_a.build()
    root_b = builder_b.build()
    scope_a = builder_a.scope_for(instance)
    scope_b = builder_b.scope_for(instance)

    assert root_a is not root_b
    assert scope_a is not None and scope_b is not None
    assert scope_a is not scope_b
    assert scope_a.caller_scope is root_a
    assert scope_b.caller_scope is root_b
    assert scope_a.lookup("ParamA") is not None
    assert scope_a.lookup("ParamB") is None
    assert scope_b.lookup("ParamB") is not None
    assert scope_b.lookup("ParamA") is None
