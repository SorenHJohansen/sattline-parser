"""Focused regression tests for Wave 3 review findings."""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    FrameModule,
    InitValue,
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
    Variable,
)
from sattline_parser.models.expressions import Assignment, VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.mapping_storage import (
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    MappingStorage,
    build_mapping_storage,
    resolve_source_binding,
)
from sattline_parser.validation.scope_builder import ScopeBuilder
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import format_datatype


def _var(name: str, datatype: str, *, const: bool = False) -> Variable:
    return Variable(name=name, datatype=datatype, const=const)


def _mapping(
    target: str,
    *,
    source: str | None = None,
    literal: InitValue | None = None,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VALUE if literal is not None else MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source) if source is not None else None,
        source_literal=literal,
        span=None,
    )


def _record(name: str, *fields: Variable) -> DataType:
    return DataType(name=name, description=None, datecode=None, var_list=list(fields))


def _literal_alias_storage(
    *,
    target: Variable,
    literal: InitValue | None,
    source_kind: MappingSourceKind = MappingSourceKind.LITERAL,
) -> MappingStorage:
    return MappingStorage(
        target=target,
        target_name=target.name,
        occurrence_index=0,
        source_kind=source_kind,
        source_segments=(),
        source_literal=literal,
        declaring_module="Root",
        caller_module="Root",
        field_offset=FieldPath(),
        selected=True,
        is_duration=False,
        formals_known=True,
    )


def test_alias_literal_uses_formal_conversion() -> None:
    formal = _var("A", "Real")
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("A"): formal},
        mappings=(
            build_mapping_storage(
                [_mapping("A", literal=7)],
                [formal],
                declaring_module="Root",
                caller_module="Root",
            )[0],
        ),
    )
    storage = build_mapping_storage([_mapping("Target", source="A")], [_var("Target", "Real")])[0]

    binding = resolve_source_binding(storage, scope, None, TypeGraph.from_datatypes([]))

    assert binding.status is BindingStatus.RESOLVED
    assert binding.effective_datatype is ScalarDatatype.REAL


def test_alias_literal_type_mismatch_and_unresolved_literal() -> None:
    integer_formal = _var("A", "Integer")
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("A"): integer_formal},
        mappings=(build_mapping_storage([_mapping("A", literal=1.5)], [integer_formal])[0],),
    )
    storage = build_mapping_storage([_mapping("Target", source="A")], [_var("Target", "Integer")])[0]
    binding = resolve_source_binding(storage, scope, None, TypeGraph.from_datatypes([]))
    assert binding.status is BindingStatus.TYPE_MISMATCH

    missing_literal_scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("A"): integer_formal},
        mappings=(_literal_alias_storage(target=integer_formal, literal=None),),
    )
    missing_binding = resolve_source_binding(storage, missing_literal_scope, None, TypeGraph.from_datatypes([]))
    assert missing_binding.status is BindingStatus.UNRESOLVED

    unknown_literal_scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("A"): integer_formal},
        mappings=(
            _literal_alias_storage(
                target=integer_formal,
                literal={"NotTime": "x"},
                source_kind=MappingSourceKind.LITERAL,
            ),
        ),
    )
    unknown_binding = resolve_source_binding(storage, unknown_literal_scope, None, TypeGraph.from_datatypes([]))
    assert unknown_binding.status is BindingStatus.UNRESOLVED


def test_alias_target_field_offset_applies_only_to_its_field() -> None:
    record = _record("Rec", _var("A", "integer"), _var("B", "integer"))
    formal = _var("Rec", "Rec")
    scope = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("Rec"): formal, fold_identifier("Actual"): _var("Actual", "integer")},
        mappings=(
            build_mapping_storage(
                [_mapping("Rec.A", source="Actual")],
                [formal],
                declaring_module="Root",
                caller_module="Root",
            )[0],
        ),
    )
    graph = TypeGraph.from_datatypes([record])
    storage_a = build_mapping_storage([_mapping("Target", source="Rec.A")], [_var("Target", "integer")])[0]
    storage_b = build_mapping_storage([_mapping("Target", source="Rec.B")], [_var("Target", "integer")])[0]

    binding_a = resolve_source_binding(storage_a, scope, None, graph)
    binding_b = resolve_source_binding(storage_b, scope, None, graph)

    assert binding_a.status is BindingStatus.RESOLVED
    assert binding_a.source_storage is not None
    assert binding_a.source_storage.folded_segments[-1] == fold_identifier("Actual")
    assert binding_b.status is BindingStatus.RESOLVED
    assert binding_b.source_storage is not None
    assert binding_b.source_storage.folded_segments[-1] == fold_identifier("B")


def test_duplicate_field_targets_are_distinct_selections() -> None:
    formal = _var("Rec", "Rec")
    storages = build_mapping_storage(
        [_mapping("Rec.A", source="Left"), _mapping("Rec.B", source="Right")],
        [formal],
    )

    assert [storage.selected for storage in storages] == [True, True]


def test_frame_scope_keeps_parent_storage_identity() -> None:
    root = Scope(
        owner="Unit",
        module_path=("Root",),
        declarations={fold_identifier("Value"): _var("Value", "integer")},
    )
    frame = Scope(
        parent=root,
        owner="Unit",
        module_path=("Root", "Frame"),
        kind=ScopeKind.FRAME,
    )
    storage = build_mapping_storage([_mapping("Target", source="Value")], [_var("Target", "integer")])[0]

    binding = resolve_source_binding(storage, frame, None, TypeGraph.from_datatypes([]))

    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_storage is not None
    assert binding.source_storage.module_path == ("Root",)


def test_builder_instance_mapping_resolves_through_caller_scope() -> None:
    moduletype = ModuleTypeDef(name="Pump", moduleparameters=[_var("P", "integer")])
    instance = ModuleTypeInstance(
        header=ModuleHeader(name="Inst"),
        moduletype_name="Pump",
        parametermappings=[_mapping("P", source="Actual")],
    )
    picture = BasePicture(
        header=ModuleHeader(name="Root"),
        localvariables=[_var("Actual", "integer")],
        moduletype_defs=[moduletype],
        submodules=[instance],
    )
    builder = ScopeBuilder(picture)
    builder.build()
    instance_scope = builder.scope_for(instance)
    assert instance_scope is not None
    assert len(instance_scope.mappings) == 1
    storage = instance_scope.mappings[0]
    assert isinstance(storage, MappingStorage)
    binding = resolve_source_binding(storage, instance_scope, None, TypeGraph.from_datatypes([]))
    assert binding.status is BindingStatus.RESOLVED
    assert format_datatype(binding.effective_datatype) == "integer"


def _header(name: str = "BasePicture") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def test_frame_sequence_capability_gating_and_local_shadowing() -> None:
    step = SFCStep(kind="step", name="Step", code=SFCCodeBlocks())
    sequence = Sequence(
        name="FrameSeq",
        type="SEQUENCE",
        seqcontrol=False,
        code=[step, SFCTransition(name="Tr", condition=None)],
    )
    frame = FrameModule(
        header=_header("Frame"),
        modulecode=ModuleCode(sequences=[sequence]),
    )
    bp = BasePicture(header=_header(), submodules=[frame])
    bp.modulecode = ModuleCode(
        equationblocks=[
            Equation(name="Main", code=[Assignment(VarRef("Sink"), VarRef("FrameSeq.Hold"))]),
        ]
    )
    bp.localvariables = [_var("Sink", "boolean")]
    base_codes = [diagnostic.code.value for diagnostic in validate_basepicture(bp)]
    assert "SL-V051" in base_codes

    local_record = _record("SeqListAttributes", _var("Reset", "boolean"))
    shadow = BasePicture(header=_header(), submodules=[frame])
    shadow.modulecode = ModuleCode(
        equationblocks=[
            Equation(name="Main", code=[Assignment(VarRef("Sink"), VarRef("FrameSeq.Hold"))]),
        ]
    )
    shadow.datatype_defs = [local_record]
    shadow.localvariables = [_var("Sink", "boolean"), _var("FrameSeq", "SeqListAttributes")]
    shadow_codes = [diagnostic.code.value for diagnostic in validate_basepicture(shadow)]
    assert "SL-V051" not in shadow_codes
