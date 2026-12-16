"""Wave 3 mapping storage, effective aliases, and GLOBAL resolution tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

import sattline_parser.validation.mapping_storage as mapping_storage_module
import sattline_parser.validation.parameter_mappings as parameter_mappings_module
from sattline_parser.models._ast_model_support import InitValue
from sattline_parser.models.ast_model import (
    DataType,
    MappingSource,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.names import fold_identifier
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    EffectiveBinding,
    FieldPath,
    GlobalResolution,
    MappingSourceKind,
    MappingStorage,
    StorageIdentity,
    build_mapping_storage,
    resolve_global,
    resolve_source_binding,
)
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.transfers import check_parameter_transfers
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.typing import FieldGraph, FieldSpec


def _var(
    name: str,
    datatype: ScalarDatatype | str,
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
    source_state: str | None = None,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE if source is not None and not is_global else MappingSource.VALUE,
        is_duration=is_duration,
        is_source_global=is_global,
        source=VarRef(source, state=source_state) if source is not None else None,
        source_literal=literal,
    )


def _scope(
    declarations: list[Variable] | None = None,
    *,
    owner: str = "Unit",
    module_path: tuple[str, ...] = ("Base",),
    kind: ScopeKind = ScopeKind.BASE_PICTURE,
    mappings: tuple[object, ...] = (),
    parent: Scope | None = None,
    parameters: tuple[str, ...] = (),
) -> Scope:
    table = {fold_identifier(variable.name): variable for variable in declarations or []}
    return Scope(
        parent=parent,
        owner=owner,
        module_path=module_path,
        kind=kind,
        declarations=table,
        mappings=mappings,
        parameters=parameters,
    )


def _graph(*datatypes: DataType) -> TypeGraph:
    return TypeGraph.from_datatypes(datatypes)


def _records(*datatypes: DataType) -> dict[str, DataType]:
    return {fold_identifier(datatype.name): datatype for datatype in datatypes}


class _CyclingScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        return (self, self)


class _NoCapabilityScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        raise AttributeError("unknown module capability")


class _EmptyScopesScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        return ()


class _MissingFieldGraph:
    def field(self, record_type: str, field_name: str) -> FieldSpec | None:
        return None


def _alias_storage(
    target: str,
    source_kind: MappingSourceKind,
    *,
    source_segments: tuple[IdentifierSegment, ...] = (),
    literal: InitValue | None = None,
    selected: bool = True,
    target_name: str | None = None,
) -> MappingStorage:
    return MappingStorage(
        target=_var(target, "integer"),
        target_name=target_name or target,
        occurrence_index=0,
        source_kind=source_kind,
        source_segments=source_segments,
        source_literal=literal,
        declaring_module="AliasModule",
        caller_module="CallerModule",
        field_offset=FieldPath(),
        selected=selected,
    )


def test_storage_keeps_fields_occurrence_and_selected_flag() -> None:
    formals = [_var("Flag", "boolean"), _var("Rec", "Rec")]
    mappings = [
        _mapping("Flag", "Count"),
        _mapping("flag", "Other"),
        _mapping("Removed", "Missing"),
        _mapping("Rec.Field", "Count"),
    ]

    storages = build_mapping_storage(
        mappings,
        formals,
        declaring_module="DefiningModule",
        caller_module="CallingModule",
    )

    assert len(storages) == 4
    first = storages[0]
    assert first.target is formals[0]
    assert first.target_name == "Flag"
    assert first.occurrence_index == 0
    assert first.source_kind is MappingSourceKind.VARIABLE
    assert tuple(segment.spelling for segment in first.source_segments) == ("Count",)
    assert first.source_literal is None
    assert first.declaring_module == "DefiningModule"
    assert first.caller_module == "CallingModule"
    assert first.field_offset == FieldPath()
    assert first.selected is True

    duplicate = storages[1]
    assert duplicate.occurrence_index == 1
    assert duplicate.selected is False

    stale = storages[2]
    assert stale.target is None
    assert stale.occurrence_index == 2
    assert stale.selected is False

    field_target = storages[3]
    assert field_target.target is formals[1]
    assert field_target.field_offset == FieldPath(("FIELD",))
    assert field_target.selected is True


def test_first_occurrence_selected_later_duplicate_inert_and_source_not_resolved() -> None:
    formals = [_var("Flag", "integer")]
    mappings = [_mapping("Flag", "Count"), _mapping("flag", "Missing")]
    scope = _scope([_var("Count", "integer")])
    storages = build_mapping_storage(mappings, formals)
    graph = _graph()

    first_binding = resolve_source_binding(storages[0], scope, None, graph)
    later_binding = resolve_source_binding(storages[1], scope, None, graph)

    assert first_binding.status is BindingStatus.RESOLVED
    assert first_binding.source_name == "Count"
    assert later_binding.status is BindingStatus.STALE
    assert later_binding.reason is BindingReason.DUPLICATE_TARGET
    assert later_binding.source_storage is None
    assert later_binding.source_name is None

    errors: list[Diagnostic] = []
    expected = {fold_identifier("Flag"): formals[0]}
    check_parameter_mappings(mappings, expected, scope, graph, errors)
    assert [diagnostic.code.value for diagnostic in errors] == ["SL-V049"]


def test_stale_target_is_inert_and_source_is_not_resolved() -> None:
    formals = [_var("Flag", "integer")]
    mappings = [_mapping("Removed", "Missing")]
    scope = _scope([])
    graph = _graph()
    storage = build_mapping_storage(mappings, formals)[0]

    assert storage.selected is False
    assert storage.target is None
    binding = resolve_source_binding(storage, scope, None, graph)
    assert binding.status is BindingStatus.STALE
    assert binding.reason is BindingReason.UNKNOWN_TARGET
    assert binding.source_storage is None

    errors: list[Diagnostic] = []
    expected = {fold_identifier("Flag"): formals[0]}
    check_parameter_mappings(mappings, expected, scope, graph, errors)
    assert errors == []


def test_quoted_segments_preserve_periods_and_target_quotes() -> None:
    record = DataType(
        name="QuotedRec",
        description=None,
        datecode=None,
        var_list=[_var("'x.y'", "integer")],
    )
    formals = [_var("P", "integer"), _var("'Settings.Flag'", "boolean")]
    mappings = [
        _mapping("P", "Root.'x.y'"),
        _mapping("'Settings.Flag'", "Root.'x.y'"),
    ]
    scope = _scope([_var("Root", "QuotedRec")])
    records = _records(record)
    graph = _graph(record)
    storages = build_mapping_storage(mappings, formals)

    source_segments = storages[0].source_segments
    assert tuple(segment.spelling for segment in source_segments) == ("Root", "'x.y'")
    assert source_segments[1].quoted is True
    assert source_segments[1].content == "x.y"
    assert storages[1].target is formals[1]
    assert storages[1].field_offset == FieldPath()

    binding = resolve_source_binding(storages[0], scope, records, graph)
    assert binding.status is BindingStatus.RESOLVED
    assert binding.field_offset == FieldPath((fold_identifier("'x.y'"),))
    assert binding.source_storage is not None
    assert binding.source_storage.folded_segments == (
        fold_identifier("Root"),
        fold_identifier("'x.y'"),
    )
    assert binding.source_datatype is ScalarDatatype.INTEGER


def test_alias_chain_reaches_final_source_storage_and_accumulates_field_offsets() -> None:
    inner = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    outer = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Sub", "Inner")],
    )
    records = _records(inner, outer)
    graph = _graph(inner, outer)

    base_scope = _scope(
        [_var("Actual", "Rec")],
        owner="RootUnit",
        module_path=("Base",),
    )
    middle_scope = _scope(
        [_var("ParamA", "Rec")],
        owner="MiddleUnit",
        module_path=("Base", "Middle"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base_scope,
        mappings=(_mapping("ParamA", "Actual"),),
    )
    outer_scope = _scope(
        [_var("ParamB", "Rec")],
        owner="OuterUnit",
        module_path=("Base", "Middle", "Outer"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=middle_scope,
        mappings=(_mapping("ParamB", "ParamA.Sub"),),
    )
    formals = [_var("F", "integer")]
    storage = build_mapping_storage(
        [_mapping("F", "ParamB.Leaf")],
        formals,
        declaring_module="ChildType",
        caller_module="OuterUnit",
    )[0]

    binding = resolve_source_binding(storage, outer_scope, records, graph)

    assert binding.status is BindingStatus.RESOLVED
    assert binding.formal_datatype is ScalarDatatype.INTEGER
    assert binding.source_datatype is ScalarDatatype.INTEGER
    assert binding.source_storage is not None
    assert binding.source_storage.owner == "RootUnit"
    assert binding.source_storage.module_path == ("Base",)
    assert binding.source_storage.folded_segments == (
        fold_identifier("Actual"),
        "SUB",
        "LEAF",
    )
    assert binding.field_offset == FieldPath(("SUB", "LEAF"))
    assert binding.source_storage.field_offset == FieldPath(("SUB", "LEAF"))
    assert len(binding.alias_chain) == 2
    assert binding.alias_chain[0].target_name == "ParamB"
    assert binding.alias_chain[1].target_name == "ParamA"
    assert binding.source_name == "Leaf"


def test_shared_actual_identity_is_equal_for_same_storage_and_differs_for_fields() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("X", "integer"), _var("Y", "integer")],
    )
    records = _records(record)
    graph = _graph(record)
    scope = _scope([_var("Actual", "Rec"), _var("Plain", "integer")])
    formals = [_var("A", "integer"), _var("B", "integer")]

    same_storages = build_mapping_storage(
        [_mapping("A", "Plain"), _mapping("B", "plain")],
        formals,
    )
    first = resolve_source_binding(same_storages[0], scope, records, graph)
    second = resolve_source_binding(same_storages[1], scope, records, graph)
    assert first.actual_identity is not None
    assert first.actual_identity == second.actual_identity
    assert hash(first.actual_identity) == hash(second.actual_identity)

    field_storages = build_mapping_storage(
        [_mapping("A", "Actual.X"), _mapping("B", "Actual.Y")],
        formals,
    )
    field_x = resolve_source_binding(field_storages[0], scope, records, graph)
    field_y = resolve_source_binding(field_storages[1], scope, records, graph)
    assert field_x.field_offset == FieldPath(("X",))
    assert field_y.field_offset == FieldPath(("Y",))
    assert field_x.actual_identity != field_y.actual_identity
    assert len({first.actual_identity, second.actual_identity, field_x.actual_identity, field_y.actual_identity}) == 3


def test_literal_conversion_integer_to_real_and_real_to_integer_rejection() -> None:
    scope = _scope([])
    graph = _graph()
    formals = [_var("RealTarget", "real"), _var("IntTarget", "integer")]

    converted_storage = build_mapping_storage(
        [_mapping("RealTarget", literal=7)],
        formals,
    )[0]
    converted = resolve_source_binding(converted_storage, scope, None, graph)
    assert converted.status is BindingStatus.LITERAL_CONVERSION
    assert converted.converted is True
    assert converted.source_datatype is ScalarDatatype.REAL
    assert converted.resolved_source_datatype is ScalarDatatype.INTEGER
    assert converted.literal_value == 7
    assert converted.source_storage is None

    bad_storage = build_mapping_storage(
        [_mapping("IntTarget", literal=7.5)],
        formals,
    )[0]
    rejected = resolve_source_binding(bad_storage, scope, None, graph)
    assert rejected.status is BindingStatus.TYPE_MISMATCH
    assert rejected.reason is BindingReason.LITERAL_TYPE_MISMATCH
    assert rejected.source_datatype is ScalarDatatype.REAL

    errors: list[Diagnostic] = []
    expected = {fold_identifier("IntTarget"): formals[1]}
    check_parameter_mappings([_mapping("IntTarget", literal=7.5)], expected, scope, graph, errors)
    assert [error.code for error in errors] == [DiagnosticCode.PARAMETER_MAPPING_TYPE_MISMATCH]

    ok_errors: list[Diagnostic] = []
    expected_real = {fold_identifier("RealTarget"): formals[0]}
    check_parameter_mappings([_mapping("RealTarget", literal=7)], expected_real, scope, graph, ok_errors)
    assert ok_errors == []


def test_string_source_to_identstring_formal_keeps_effective_string() -> None:
    scope = _scope([_var("Name", "string")])
    graph = _graph()
    formals = [_var("Ident", "identstring")]
    storage = build_mapping_storage([_mapping("Ident", "Name")], formals)[0]

    binding = resolve_source_binding(storage, scope, None, graph)

    assert binding.status is BindingStatus.RESOLVED
    assert binding.formal_datatype is ScalarDatatype.IDENTSTRING
    assert binding.source_datatype is ScalarDatatype.STRING
    assert binding.effective_datatype is ScalarDatatype.STRING

    errors: list[Diagnostic] = []
    expected = {fold_identifier("Ident"): formals[0]}
    check_parameter_mappings([_mapping("Ident", "Name")], expected, scope, graph, errors)
    assert errors == []
    transfer_errors: list[Diagnostic] = []
    check_parameter_transfers(
        [_mapping("Ident", "Name")],
        formals,
        "Submodule Child",
        scope,
        {},
        graph,
        transfer_errors,
    )
    assert transfer_errors == []


def test_identstring_source_to_string_formal_is_compatible() -> None:
    scope = _scope([_var("Name", "identstring")])
    graph = _graph()
    formals = [_var("Label", "string")]
    storage = build_mapping_storage([_mapping("Label", "Name")], formals)[0]

    binding = resolve_source_binding(storage, scope, None, graph)

    assert binding.status is BindingStatus.RESOLVED
    assert binding.formal_datatype is ScalarDatatype.STRING
    assert binding.source_datatype is ScalarDatatype.IDENTSTRING
    assert binding.effective_datatype is ScalarDatatype.IDENTSTRING

    transfer_errors: list[Diagnostic] = []
    check_parameter_transfers(
        [_mapping("Label", "Name")],
        formals,
        "Submodule Child",
        scope,
        {},
        graph,
        transfer_errors,
    )
    assert transfer_errors == []


def test_typed_variable_mismatch_both_directions_rejects_shared_storage() -> None:
    scope = _scope([_var("Counter", "integer"), _var("Gain", "real")])
    graph = _graph()
    formals = [_var("RealTarget", "real"), _var("IntTarget", "integer")]

    real_formal_storage = build_mapping_storage(
        [_mapping("RealTarget", "Counter")],
        formals,
    )[0]
    real_binding = resolve_source_binding(real_formal_storage, scope, None, graph)
    assert real_binding.status is BindingStatus.TYPE_MISMATCH
    assert real_binding.reason is BindingReason.TYPE_MISMATCH

    int_formal_storage = build_mapping_storage(
        [_mapping("IntTarget", "Gain")],
        formals,
    )[0]
    int_binding = resolve_source_binding(int_formal_storage, scope, None, graph)
    assert int_binding.status is BindingStatus.TYPE_MISMATCH
    assert int_binding.reason is BindingReason.TYPE_MISMATCH

    errors: list[Diagnostic] = []
    check_parameter_transfers(
        [_mapping("RealTarget", "Counter")],
        formals,
        "Submodule Child",
        scope,
        {},
        graph,
        errors,
    )
    check_parameter_transfers(
        [_mapping("IntTarget", "Gain")],
        formals,
        "Submodule Child",
        scope,
        {},
        graph,
        errors,
    )
    assert [error.code for error in errors] == [
        DiagnosticCode.PARAM_TRANSFER_TYPE_MISMATCH,
        DiagnosticCode.PARAM_TRANSFER_TYPE_MISMATCH,
    ]


def test_const_and_state_propagate_through_alias_and_const_write_is_rejected() -> None:
    graph = _graph()
    base_scope = _scope(
        [_var("Fixed", "integer", const=True), _var("StateValue", "integer", state=True)],
        owner="RootUnit",
    )
    caller_scope = _scope(
        [_var("AliasConst", "integer"), _var("AliasState", "integer")],
        owner="CallerUnit",
        module_path=("Base", "Caller"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base_scope,
        mappings=(
            _mapping("AliasConst", "Fixed"),
            _mapping("AliasState", "StateValue"),
        ),
    )
    formals = [_var("ConstTarget", "integer"), _var("StateTarget", "integer")]
    mappings = [
        _mapping("ConstTarget", "AliasConst"),
        _mapping("StateTarget", "AliasState", source_state="old"),
    ]
    storages = build_mapping_storage(mappings, formals)

    const_binding = resolve_source_binding(storages[0], caller_scope, None, graph)
    assert const_binding.status is BindingStatus.RESOLVED
    assert const_binding.source_const is True
    assert const_binding.writable is False
    assert const_binding.alias_chain[0].target_name == "AliasConst"

    state_binding = resolve_source_binding(storages[1], caller_scope, None, graph)
    assert state_binding.status is BindingStatus.RESOLVED
    assert state_binding.source_const is False
    assert state_binding.source_state is True
    assert state_binding.writable is True

    errors: list[Diagnostic] = []
    expected = {
        fold_identifier("ConstTarget"): formals[0],
        fold_identifier("StateTarget"): formals[1],
    }
    check_parameter_mappings(mappings, expected, caller_scope, graph, errors)
    assert errors == []

    plain_scope = _scope([_var("Plain", "integer")])
    plain_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("StateTarget", "Plain", source_state="old")],
        {fold_identifier("StateTarget"): formals[1]},
        plain_scope,
        graph,
        plain_errors,
    )
    assert [error.code for error in plain_errors] == [DiagnosticCode.OLD_NEW_ON_NON_STATE_VARIABLE]


def test_parameter_is_never_const_as_source_storage() -> None:
    scope = _scope(
        [_var("Param", "integer", const=True)],
        owner="Instance",
        module_path=("Base", "Instance"),
        kind=ScopeKind.MODULE_TYPE_INSTANCE,
        parameters=("Param",),
    )
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "Param")], formals)[0]

    binding = resolve_source_binding(storage, scope, None, _graph())

    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_const is False
    assert binding.writable is True


def test_global_climbs_declaration_scopes_and_selects_first_match() -> None:
    base = _scope(
        [_var("Shared", "integer"), _var("Bottom", "integer")],
        owner="RootUnit",
        module_path=("Base",),
    )
    module = _scope(
        [_var("Shared", "real"), _var("Local", "integer")],
        owner="ModuleUnit",
        module_path=("Base", "Module"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
    )
    inner = _scope(
        [],
        owner="InnerUnit",
        module_path=("Base", "Module", "Inner"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=module,
    )
    graph = _graph()

    first = resolve_global(inner, "Shared", None, graph)
    assert first.status is BindingStatus.RESOLVED
    assert first.source_storage is not None
    assert first.source_storage.owner == "ModuleUnit"
    assert first.source_storage.module_path == ("Base", "Module")
    assert first.source_datatype is ScalarDatatype.REAL

    local = resolve_global(inner, "Local", None, graph)
    assert local.status is BindingStatus.RESOLVED
    assert local.source_storage is not None
    assert local.source_storage.owner == "ModuleUnit"

    bottom = resolve_global(inner, "Bottom", None, graph)
    assert bottom.status is BindingStatus.RESOLVED
    assert bottom.source_storage is not None
    assert bottom.source_storage.owner == "RootUnit"
    assert bottom.source_storage.module_path == ("Base",)


def test_global_found_root_stops_climb_even_when_field_is_unknown() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Good", "integer")],
    )
    base = _scope(
        [_var("Dup", "Rec")],
        owner="RootUnit",
        module_path=("Base",),
    )
    module = _scope(
        [_var("Dup", "integer")],
        owner="ModuleUnit",
        module_path=("Base", "Module"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
    )
    inner = _scope(
        [],
        owner="InnerUnit",
        module_path=("Base", "Module", "Inner"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=module,
    )
    records = _records(record)
    graph = _graph(record)

    result = resolve_global(inner, "Dup.Good", records, graph)

    assert result.status is BindingStatus.UNRESOLVED
    assert result.reason is BindingReason.FIELD_UNKNOWN
    assert result.source_storage is None
    assert result.root_variable is not None
    assert result.root_variable.name == "Dup"
    assert result.root_datatype is ScalarDatatype.INTEGER


def test_global_does_not_follow_aliases() -> None:
    base = _scope([_var("Actual", "integer")], owner="RootUnit")
    module = _scope(
        [_var("Param", "integer")],
        owner="ModuleUnit",
        module_path=("Base", "Module"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
        mappings=(_mapping("Param", "Actual"),),
    )
    inner = _scope(
        [],
        owner="InnerUnit",
        module_path=("Base", "Module", "Inner"),
        kind=ScopeKind.SINGLE_MODULE,
        parent=module,
    )

    result = resolve_global(inner, "Param", None, _graph())

    assert result.status is BindingStatus.RESOLVED
    assert result.alias_chain == ()
    assert result.source_storage is not None
    assert result.source_storage.owner == "ModuleUnit"
    assert result.source_storage.module_path == ("Base", "Module")
    assert result.source_storage.folded_segments == (fold_identifier("Param"),)


def test_global_top_failure_cycle_and_unknown_capability_are_explicit() -> None:
    base = _scope([_var("Known", "integer")], owner="RootUnit")
    graph = _graph()

    top_failure = resolve_global(base, "Missing", None, graph)
    assert top_failure.status is BindingStatus.UNRESOLVED
    assert top_failure.reason is BindingReason.GLOBAL_TOP
    assert top_failure.source_storage is None

    cycling = _CyclingScope(
        parent=None,
        owner="CycleUnit",
        module_path=("Base",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={fold_identifier("Known"): _var("Known", "integer")},
    )
    cycle = resolve_global(cycling, "Known", None, graph)
    assert cycle.status is BindingStatus.UNRESOLVED
    assert cycle.reason is BindingReason.GLOBAL_CYCLE
    assert cycle.source_storage is None

    parent_cycle = _scope([_var("Known", "integer")], owner="ParentCycleUnit")
    object.__setattr__(parent_cycle, "parent", parent_cycle)
    cyclic_parent = resolve_global(parent_cycle, "Known", None, graph)
    assert cyclic_parent.status is BindingStatus.UNRESOLVED
    assert cyclic_parent.reason is BindingReason.GLOBAL_CYCLE
    assert cyclic_parent.source_storage is None

    no_capability = _NoCapabilityScope(
        parent=None,
        owner="NoCapabilityUnit",
        module_path=("Base",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={},
    )
    unknown = resolve_global(no_capability, "Known", None, graph)
    assert unknown.status is BindingStatus.UNRESOLVED
    assert unknown.reason is BindingReason.GLOBAL_NO_CAPABILITY
    assert unknown.source_storage is None


def test_alias_cycle_returns_explicit_unresolved_binding() -> None:
    scope = _scope(
        [_var("A", "integer")],
        owner="CycleUnit",
        kind=ScopeKind.SINGLE_MODULE,
        mappings=(_mapping("A", "A"),),
    )
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "A")], formals)[0]

    binding = resolve_source_binding(storage, scope, None, _graph())

    assert binding.status is BindingStatus.UNRESOLVED
    assert binding.reason is BindingReason.ALIAS_CYCLE
    assert binding.source_storage is None


def test_mapping_storage_and_resolution_have_no_global_cache() -> None:
    formals = [_var("Target", "real")]
    mappings = [_mapping("Target", "Value")]
    first_build = build_mapping_storage(mappings, formals)
    second_build = build_mapping_storage(mappings, formals)
    assert first_build == second_build
    assert first_build is not second_build
    assert first_build[0] is not second_build[0]

    integer_scope = _scope([_var("Value", "integer")])
    real_scope = _scope([_var("Value", "real")])
    graph = _graph()
    integer_binding = resolve_source_binding(first_build[0], integer_scope, None, graph)
    real_binding = resolve_source_binding(first_build[0], real_scope, None, graph)
    assert integer_binding.status is BindingStatus.TYPE_MISMATCH
    assert real_binding.status is BindingStatus.RESOLVED
    assert integer_binding.formal_datatype is ScalarDatatype.REAL
    assert real_binding.source_datatype is ScalarDatatype.REAL


def test_identity_properties_path_length_and_non_string_owner() -> None:
    path = FieldPath(("A", "B"))
    assert len(path) == 2

    scope = _scope([_var("Value", "integer")])
    identity = StorageIdentity("Unit", ("Base",), ("VALUE",), FieldPath())
    assert identity.actual_identity is identity

    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "Value")], formals)[0]
    binding = resolve_source_binding(storage, scope, None, _graph())
    assert binding.resolved is True
    assert binding.target is formals[0]

    stale_storage = build_mapping_storage([_mapping("Missing", "Value")], formals)[0]
    stale_binding = resolve_source_binding(stale_storage, scope, None, _graph())
    assert stale_binding.resolved is False

    global_result = resolve_global(scope, "Value", None, _graph())
    assert global_result.actual_identity is global_result.source_storage

    built = build_mapping_storage(
        [_mapping("Target", "Value")],
        formals,
        declaring_module=123,
        caller_module=456,
    )[0]
    assert built.declaring_module == "123"
    assert built.caller_module == "456"

    object.__setattr__(scope, "owner", 789)
    non_string = resolve_source_binding(storage, scope, None, _graph())
    assert non_string.source_storage is not None
    assert non_string.source_storage.owner == "789"


def test_alias_lookup_covers_storage_entries_and_fallback() -> None:
    graph = _graph()
    formal_a = _var("A", "integer")
    duplicate = build_mapping_storage([_mapping("A", "B"), _mapping("a", "C")], [formal_a])[1]
    selected = build_mapping_storage([_mapping("A", "B")], [formal_a])[0]
    unrelated = build_mapping_storage(
        [_mapping("Unrelated", "B")],
        [_var("Unrelated", "integer")],
    )[0]
    targetless = build_mapping_storage([_mapping("A", "B")], None)[0]
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "A")], formals)[0]

    scope = _scope(
        [_var("A", "integer"), _var("B", "integer")],
        mappings=(duplicate, object(), unrelated, selected),
    )
    binding = resolve_source_binding(storage, scope, None, graph)
    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_name == "B"

    targetless_scope = _scope(
        [_var("A", "integer"), _var("B", "integer")],
        mappings=(targetless,),
    )
    targetless_binding = resolve_source_binding(storage, targetless_scope, None, graph)
    assert targetless_binding.status is BindingStatus.RESOLVED
    assert targetless_binding.source_name == "B"

    raw_scope = _scope(
        [_var("A", "integer"), _var("B", "integer")],
        mappings=(_mapping("Other", "B"), _mapping("A", "B")),
    )
    raw_binding = resolve_source_binding(storage, raw_scope, None, graph)
    assert raw_binding.status is BindingStatus.RESOLVED
    assert raw_binding.source_name == "B"

    mismatched_scope = Scope(
        parent=None,
        owner="Unit",
        module_path=("Base",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={"A": _var("Other", "integer"), "B": _var("B", "integer")},
        mappings=(_mapping("A", "B"),),
    )
    mismatched_binding = resolve_source_binding(storage, mismatched_scope, None, graph)
    assert mismatched_binding.status is BindingStatus.RESOLVED
    assert mismatched_binding.source_name == "Other"


def test_alias_source_scope_instance_and_parameter_detection() -> None:
    graph = _graph()
    outer = _scope([_var("Actual", "integer")], owner="OuterUnit")
    instance = _scope(
        [_var("A", "integer")],
        owner="Instance",
        kind=ScopeKind.MODULE_TYPE_INSTANCE,
        parent=outer,
        mappings=(_mapping("A", "Actual"),),
    )
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "A")], formals)[0]

    binding = resolve_source_binding(storage, instance, None, graph)
    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_storage is not None
    assert binding.source_storage.owner == "OuterUnit"

    parameter_scope = _scope([_var("Param", "integer", const=True)], parameters=("Param",))
    parameter_storage = build_mapping_storage([_mapping("Target", "Param")], formals)[0]
    parameter_binding = resolve_source_binding(parameter_storage, parameter_scope, None, graph)
    assert parameter_binding.status is BindingStatus.RESOLVED
    assert parameter_binding.source_const is False

    ast_storage = build_mapping_storage([_mapping("Target", "Param")], formals)[0]
    ast_binding = resolve_source_binding(ast_storage, parameter_scope, None, graph)
    assert ast_binding.status is BindingStatus.RESOLVED
    assert ast_binding.source_const is False


def test_graph_coercion_field_const_and_walk_failures() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer", const=True)],
    )
    other_record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Other", "integer")],
    )
    scope = _scope([_var("Root", "Rec")])
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "Root.Leaf")], formals)[0]

    with_records = resolve_source_binding(storage, scope, _records(record), None)
    assert with_records.status is BindingStatus.RESOLVED
    assert with_records.source_const is True

    missing_record = resolve_source_binding(storage, scope, {}, _graph(record))
    assert missing_record.status is BindingStatus.RESOLVED
    assert missing_record.source_const is True

    mismatched_field = resolve_source_binding(storage, scope, _records(other_record), _graph(record))
    assert mismatched_field.status is BindingStatus.RESOLVED
    assert mismatched_field.source_const is True

    direct_scope = _scope([_var("Value", "integer")])
    direct_storage = build_mapping_storage([_mapping("Target", "Value")], formals)[0]
    direct = resolve_source_binding(direct_storage, direct_scope, None, None)
    assert direct.status is BindingStatus.RESOLVED

    no_graph = resolve_source_binding(storage, scope, None, None)
    assert no_graph.status is BindingStatus.UNRESOLVED
    assert no_graph.reason is BindingReason.FIELD_UNRESOLVED

    missing_storage = build_mapping_storage([_mapping("Target", "Root.Missing")], formals)[0]
    custom_graph = resolve_source_binding(missing_storage, scope, None, _MissingFieldGraph())
    assert custom_graph.status is BindingStatus.UNRESOLVED
    assert custom_graph.reason is BindingReason.FIELD_UNRESOLVED


def test_variable_type_equality_strings_mixed_and_anytype() -> None:
    graph = _graph()
    formals = [_var("Target", "Rec"), _var("Numeric", "integer")]
    scope = _scope([_var("RecordValue", "Rec"), _var("AnyValue", "AnyType")])

    equal_names = resolve_source_binding(
        build_mapping_storage([_mapping("Target", "RecordValue")], formals)[0],
        scope,
        None,
        graph,
    )
    assert equal_names.status is BindingStatus.RESOLVED

    mixed = resolve_source_binding(
        build_mapping_storage([_mapping("Numeric", "RecordValue")], formals)[0],
        scope,
        None,
        graph,
    )
    assert mixed.status is BindingStatus.TYPE_MISMATCH

    any_value = resolve_source_binding(
        build_mapping_storage([_mapping("Numeric", "AnyValue")], formals)[0],
        scope,
        None,
        graph,
    )
    assert any_value.status is BindingStatus.RESOLVED


def test_literal_compatibility_paths_unknown_anytype_strings_time_and_bool() -> None:
    graph = _graph()
    scope = _scope([])

    def resolve_literal(formal_type: str, literal: InitValue) -> EffectiveBinding:
        formal = _var("Target", formal_type)
        storage = build_mapping_storage([_mapping("Target", literal=literal)], [formal])[0]
        return resolve_source_binding(storage, scope, None, graph)

    unknown = resolve_literal("integer", {"X": "Y"})
    assert unknown.status is BindingStatus.UNRESOLVED
    assert unknown.reason is BindingReason.UNKNOWN_DATATYPE

    any_type = resolve_literal("AnyType", 5)
    assert any_type.status is BindingStatus.RESOLVED

    ident = resolve_literal("identstring", "text")
    assert ident.status is BindingStatus.RESOLVED
    assert ident.source_datatype is ScalarDatatype.STRING

    tag = resolve_literal("tagstring", "text")
    assert tag.status is BindingStatus.LITERAL_CONVERSION
    assert tag.source_datatype is ScalarDatatype.TAGSTRING

    time_value = resolve_literal("time", {"Time_Value": "2026-01-01-00:00:00.000"})
    assert time_value.status is BindingStatus.LITERAL_CONVERSION
    assert time_value.source_datatype is ScalarDatatype.TIME

    mismatch = resolve_literal("integer", True)
    assert mismatch.status is BindingStatus.TYPE_MISMATCH
    assert mismatch.reason is BindingReason.LITERAL_TYPE_MISMATCH


def test_dotted_mapping_targets_and_target_field_resolution() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    records = _records(record)
    graph = _graph(record)
    flag = _var("Flag", "integer")
    rec = _var("Rec", "Rec")
    formals = [flag, rec]
    expected = {fold_identifier("Flag"): flag, fold_identifier("Rec"): rec}
    scope = _scope([_var("Count", "integer")])

    scalar_storage = build_mapping_storage([_mapping("Flag.X", "Count")], formals)[0]
    scalar_binding = resolve_source_binding(scalar_storage, scope, records, graph)
    assert scalar_binding.status is BindingStatus.UNPROVEN
    assert scalar_binding.reason is BindingReason.TARGET_FIELD_UNKNOWN
    scalar_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Flag.X", "Count")],
        expected,
        scope,
        graph,
        scalar_errors,
        records=records,
    )
    assert [error.code for error in scalar_errors] == [DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN]

    valid_storage = build_mapping_storage([_mapping("Rec.Leaf", "Count")], formals)[0]
    valid_binding = resolve_source_binding(valid_storage, scope, records, graph)
    assert valid_binding.status is BindingStatus.RESOLVED
    valid_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Rec.Leaf", "Count")],
        expected,
        scope,
        graph,
        valid_errors,
        records=records,
    )
    assert valid_errors == []

    missing_storage = build_mapping_storage([_mapping("Rec.Missing", "Count")], formals)[0]
    missing_binding = resolve_source_binding(missing_storage, scope, records, graph)
    assert missing_binding.status is BindingStatus.UNPROVEN
    assert missing_binding.reason is BindingReason.TARGET_FIELD_UNKNOWN
    missing_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Rec.Missing", "Count")],
        expected,
        scope,
        graph,
        missing_errors,
        records=records,
    )
    assert [error.code for error in missing_errors] == [DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN]

    no_graph = resolve_source_binding(valid_storage, scope, None, None)
    assert no_graph.status is BindingStatus.UNPROVEN

    message = _var("Message", "ComliMessage")
    message_errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Message.X", "Count")],
        {fold_identifier("Message"): message},
        scope,
        graph,
        message_errors,
        records=records,
    )
    assert message_errors == []


def test_alias_literal_and_missing_literal_sources() -> None:
    graph = _graph()
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "A")], formals)[0]

    alias_literal = _alias_storage("A", MappingSourceKind.LITERAL, literal=5)
    scope = _scope([_var("A", "integer")], mappings=(alias_literal,))
    binding = resolve_source_binding(storage, scope, None, graph)
    assert binding.status is BindingStatus.RESOLVED
    assert binding.literal_value == 5
    assert binding.source_storage is None

    alias_missing = _alias_storage("A", MappingSourceKind.LITERAL, literal=None)
    missing_scope = _scope([_var("A", "integer")], mappings=(alias_missing,))
    missing = resolve_source_binding(storage, missing_scope, None, graph)
    assert missing.status is BindingStatus.UNRESOLVED
    assert missing.reason is BindingReason.SOURCE_MISSING

    alias_unknown = _alias_storage("A", MappingSourceKind.LITERAL, literal={"X": "Y"})
    unknown_scope = _scope([_var("A", "integer")], mappings=(alias_unknown,))
    unknown = resolve_source_binding(storage, unknown_scope, None, graph)
    assert unknown.status is BindingStatus.UNRESOLVED
    assert unknown.reason is BindingReason.UNKNOWN_DATATYPE

    field_storage = build_mapping_storage([_mapping("Target", "A.Leaf")], formals)[0]
    field_binding = resolve_source_binding(field_storage, scope, None, graph)
    assert field_binding.status is BindingStatus.UNRESOLVED
    assert field_binding.reason is BindingReason.FIELD_UNKNOWN


def test_alias_global_unresolved_and_resolved_paths() -> None:
    inner = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    records = _records(inner)
    graph = _graph(inner)
    base = _scope(
        [_var("GlobalVal", "integer"), _var("GlobalRec", "Inner")],
        owner="RootUnit",
    )
    formals = [_var("Target", "integer")]
    no_fields = build_mapping_storage([_mapping("Target", "A")], formals)[0]
    with_field = build_mapping_storage([_mapping("Target", "A.Leaf")], formals)[0]
    with_missing = build_mapping_storage([_mapping("Target", "A.Missing")], formals)[0]

    def middle(item: ParameterMapping) -> Scope:
        return _scope(
            [_var("A", "integer")],
            owner="ModuleUnit",
            module_path=("Base", "Module"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=base,
            mappings=(item,),
        )

    unresolved_scope = middle(_mapping("A", "Missing", is_global=True))
    unresolved = resolve_source_binding(no_fields, unresolved_scope, None, graph)
    assert unresolved.status is BindingStatus.UNRESOLVED
    assert unresolved.reason is BindingReason.GLOBAL_TOP

    empty_scope = middle(_mapping("A", None, is_global=True))
    empty = resolve_source_binding(no_fields, empty_scope, None, graph)
    assert empty.status is BindingStatus.UNRESOLVED
    assert empty.reason is BindingReason.SOURCE_MISSING

    value_scope = middle(_mapping("A", "GlobalVal", is_global=True))
    value = resolve_source_binding(no_fields, value_scope, None, graph)
    assert value.status is BindingStatus.RESOLVED
    assert value.source_storage is not None
    assert value.source_storage.owner == "RootUnit"

    record_scope = middle(_mapping("A", "GlobalRec", is_global=True))
    record = resolve_source_binding(with_field, record_scope, records, graph)
    assert record.status is BindingStatus.RESOLVED
    assert record.field_offset == FieldPath(("LEAF",))

    missing = resolve_source_binding(with_missing, record_scope, records, graph)
    assert missing.status is BindingStatus.UNRESOLVED
    assert missing.reason is BindingReason.FIELD_UNKNOWN


def test_alias_variable_chain_field_failures() -> None:
    inner = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    records = _records(inner)
    graph = _graph(inner)
    base = _scope([_var("Actual", "Inner")], owner="RootUnit")
    formals = [_var("Target", "integer")]

    literal_scope = _scope(
        [_var("A", "integer"), _var("B", "integer")],
        mappings=(
            _mapping("A", "B"),
            _alias_storage("B", MappingSourceKind.LITERAL, literal=5),
        ),
    )
    field_storage = build_mapping_storage([_mapping("Target", "A.Leaf")], formals)[0]
    literal_field = resolve_source_binding(field_storage, literal_scope, None, _graph())
    assert literal_field.status is BindingStatus.UNRESOLVED
    assert literal_field.reason is BindingReason.FIELD_UNKNOWN

    middle = _scope(
        [_var("A", "Inner")],
        owner="MiddleUnit",
        kind=ScopeKind.SINGLE_MODULE,
        parent=base,
        mappings=(_mapping("A", "Actual"),),
    )
    missing_storage = build_mapping_storage([_mapping("Target", "A.Missing")], formals)[0]
    missing = resolve_source_binding(missing_storage, middle, records, graph)
    assert missing.status is BindingStatus.UNRESOLVED
    assert missing.reason is BindingReason.FIELD_UNKNOWN


def test_literal_and_variable_unproven_target_paths() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    records = _records(record)
    graph = _graph(record)
    scope = _scope([_var("Value", "integer")])
    formals = [_var("Target", "integer")]

    missing_literal = _alias_storage("Target", MappingSourceKind.LITERAL, literal=None)
    missing_literal_binding = resolve_source_binding(missing_literal, scope, None, graph)
    assert missing_literal_binding.status is BindingStatus.UNRESOLVED
    assert missing_literal_binding.reason is BindingReason.SOURCE_MISSING

    literal_no_formal = build_mapping_storage([_mapping("Target", literal=5)], None)[0]
    literal_no_formal_binding = resolve_source_binding(literal_no_formal, scope, None, graph)
    assert literal_no_formal_binding.status is BindingStatus.UNPROVEN
    assert literal_no_formal_binding.reason is BindingReason.FORMALS_UNKNOWN

    literal_missing_field = build_mapping_storage(
        [_mapping("Rec.Missing", literal=5)],
        [_var("Rec", "Rec")],
    )[0]
    literal_missing_field_binding = resolve_source_binding(literal_missing_field, scope, records, graph)
    assert literal_missing_field_binding.status is BindingStatus.UNPROVEN
    assert literal_missing_field_binding.reason is BindingReason.TARGET_FIELD_UNKNOWN

    variable_no_formal = build_mapping_storage([_mapping("Target", "Value")], None)[0]
    variable_no_formal_binding = resolve_source_binding(variable_no_formal, scope, None, graph)
    assert variable_no_formal_binding.status is BindingStatus.UNPROVEN
    assert variable_no_formal_binding.reason is BindingReason.FORMALS_UNKNOWN

    broken = _var("Broken", "integer")
    object.__setattr__(broken, "datatype", None)
    broken_scope = _scope([broken])
    broken_storage = build_mapping_storage([_mapping("Target", "Broken")], formals)[0]
    broken_binding = resolve_source_binding(broken_storage, broken_scope, None, graph)
    assert broken_binding.status is BindingStatus.UNPROVEN
    assert broken_binding.reason is BindingReason.UNKNOWN_DATATYPE


def test_global_binding_resolution_and_source_forms() -> None:
    base = _scope([_var("Known", "integer")], owner="RootUnit")
    graph = _graph()
    formals = [_var("Target", "integer")]

    storage = build_mapping_storage([_mapping("Target", "Known", is_global=True)], formals)[0]
    binding = resolve_source_binding(storage, base, None, graph)
    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_storage is not None
    assert binding.source_storage.owner == "RootUnit"

    no_formal = build_mapping_storage([_mapping("Target", "Known", is_global=True)], None)[0]
    no_formal_binding = resolve_source_binding(no_formal, base, None, graph)
    assert no_formal_binding.status is BindingStatus.RESOLVED
    assert no_formal_binding.formal is None

    missing_source = resolve_global(base, None, None, graph)
    assert missing_source.status is BindingStatus.UNRESOLVED
    assert missing_source.reason is BindingReason.SOURCE_MISSING

    varref_source = resolve_global(base, VarRef("Known"), None, graph)
    assert varref_source.status is BindingStatus.RESOLVED

    tuple_source = resolve_global(base, (IdentifierSegment("Known"),), None, graph)
    assert tuple_source.status is BindingStatus.RESOLVED

    empty = _EmptyScopesScope(
        parent=None,
        owner="EmptyUnit",
        module_path=("Base",),
        kind=ScopeKind.BASE_PICTURE,
        declarations={fold_identifier("Known"): _var("Known", "integer")},
    )
    empty_result = resolve_global(empty, "Known", None, graph)
    assert empty_result.status is BindingStatus.UNRESOLVED
    assert empty_result.reason is BindingReason.GLOBAL_NO_CAPABILITY

    frame = _scope(
        [_var("Known", "real")],
        owner="FrameUnit",
        module_path=("Base", "Frame"),
        kind=ScopeKind.FRAME,
        parent=base,
    )
    frame_result = resolve_global(frame, "Known", None, graph)
    assert frame_result.status is BindingStatus.RESOLVED
    assert frame_result.source_storage is not None
    assert frame_result.source_storage.owner == "RootUnit"
    assert frame_result.source_datatype is ScalarDatatype.INTEGER


def test_transfer_skip_paths_and_dotted_targets() -> None:
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[_var("Leaf", "integer")],
    )
    records = _records(record)
    graph = _graph(record)
    scope = _scope([_var("Value", "integer")])
    formals = [_var("Flag", "integer"), _var("Rec", "Rec")]
    mappings = [
        _mapping("Absent", "Value"),
        _mapping("Flag", literal=5),
        _mapping("Rec.Leaf", "Value"),
        _mapping("Rec.Missing", "Value"),
    ]
    errors: list[Diagnostic] = []
    check_parameter_transfers(mappings, formals, "Submodule Child", scope, records, graph, errors)
    assert errors == []

    missing_errors: list[Diagnostic] = []
    check_parameter_transfers(
        [_mapping("Rec.Missing", "Value")],
        [formals[1]],
        "Submodule Child",
        scope,
        records,
        graph,
        missing_errors,
    )
    assert missing_errors == []


def test_build_storage_duplicate_branches_with_unknown_and_stale_targets() -> None:
    unknown_duplicates = build_mapping_storage(
        [_mapping("Gain", "Value"), _mapping("gain", "Value")],
        None,
    )
    assert unknown_duplicates[0].selected is True
    assert unknown_duplicates[1].selected is False

    stale_duplicates = build_mapping_storage(
        [_mapping("Removed", "Value"), _mapping("Removed", "Value")],
        [_var("Flag", "integer")],
    )
    assert stale_duplicates[0].selected is False
    assert stale_duplicates[1].selected is False


def test_literal_string_simple_fallback_branch_with_patched_matcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never_matches(
        literal: object,
        expected: ScalarDatatype | str | None,
        *,
        is_duration: bool = False,
    ) -> bool:
        return False

    monkeypatch.setattr(mapping_storage_module, "literal_matches_expected_datatype", never_matches)
    formal = _var("Target", "tagstring")
    storage = build_mapping_storage([_mapping("Target", literal="text")], [formal])[0]
    binding = resolve_source_binding(storage, _scope([]), None, _graph())
    assert binding.status is BindingStatus.TYPE_MISMATCH
    assert binding.reason is BindingReason.LITERAL_TYPE_MISMATCH


def test_global_alias_missing_source_datatype_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing_datatype_global(
        scope: Scope,
        source: tuple[IdentifierSegment, ...] | VarRef | str | None,
        records: Mapping[str, DataType] | None = None,
        type_graph: FieldGraph | None = None,
    ) -> GlobalResolution:
        return GlobalResolution(
            status=BindingStatus.RESOLVED,
            reason=BindingReason.NONE,
            source_segments=(IdentifierSegment("GlobalValue"),),
            source_storage=None,
            source_datatype=None,
            source_const=False,
            source_state=None,
            writable=False,
            field_offset=FieldPath(),
            root_variable=None,
            root_datatype=None,
        )

    monkeypatch.setattr(mapping_storage_module, "resolve_global", missing_datatype_global)
    alias_global = _alias_storage(
        "A",
        MappingSourceKind.GLOBAL,
        source_segments=(IdentifierSegment("GlobalValue"),),
    )
    scope = _scope([_var("A", "integer")], mappings=(alias_global,))
    formals = [_var("Target", "integer")]
    storage = build_mapping_storage([_mapping("Target", "A.Leaf")], formals)[0]
    binding = resolve_source_binding(storage, scope, None, _graph())
    assert binding.status is BindingStatus.UNRESOLVED
    assert binding.reason is BindingReason.UNKNOWN_DATATYPE


def test_parameter_mappings_defensive_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = _graph()
    scope = _scope([])
    target = _var("Target", "integer")

    custom = MappingStorage(
        target=None,
        target_name="Target",
        occurrence_index=0,
        source_kind=MappingSourceKind.VARIABLE,
        source_segments=(),
        source_literal=None,
        declaring_module="",
        caller_module="",
        field_offset=FieldPath(),
        selected=True,
        formals_known=True,
    )

    custom_binding = resolve_source_binding(custom, scope, None, graph)

    def fake_resolved(
        mappings: Sequence[ParameterMapping],
        formals: Sequence[Variable] | None,
        *args: object,
        **kwargs: object,
    ) -> tuple[tuple[MappingStorage, object], ...]:
        return ((custom, custom_binding),)

    monkeypatch.setattr(parameter_mappings_module, "resolve_mapping_bindings", fake_resolved)
    errors: list[Diagnostic] = []
    check_parameter_mappings([_mapping("Target")], {fold_identifier("Target"): target}, scope, graph, errors)
    assert errors == []
    monkeypatch.undo()

    targetless = build_mapping_storage([_mapping("Target", "Value")], None)[0]
    targetless_errors: list[Diagnostic] = []
    assert (
        parameter_mappings_module._check_target_field(targetless, _mapping("Target"), graph, targetless_errors) is None
    )
    assert targetless_errors == []

    mismatch_storage = build_mapping_storage([_mapping("Target", literal=7.5)], [target])[0]
    mismatch_binding = resolve_source_binding(mismatch_storage, scope, None, graph)
    literal_errors: list[Diagnostic] = []
    parameter_mappings_module._check_literal_target(
        _mapping("Target", source="Ignored"),
        mismatch_binding,
        ScalarDatatype.INTEGER,
        literal_errors,
    )
    assert literal_errors == []

    invalid_mapping = _mapping("Target", literal="bad", is_duration=True)
    invalid_storage = build_mapping_storage([invalid_mapping], [target])[0]
    invalid_binding = resolve_source_binding(invalid_storage, scope, None, graph)
    fallback_errors: list[Diagnostic] = []
    parameter_mappings_module._check_literal_target(
        _mapping("Target", literal="bad"),
        invalid_binding,
        ScalarDatatype.DURATION,
        fallback_errors,
    )
    assert [error.code for error in fallback_errors] == [DiagnosticCode.PARAMETER_MAPPING_TYPE_MISMATCH]

    unknown_mapping = _mapping("Target", literal={"X": "Y"})
    unknown_storage = build_mapping_storage([unknown_mapping], [target])[0]
    unknown_binding = resolve_source_binding(unknown_storage, scope, None, graph)
    message = parameter_mappings_module._literal_mismatch_message(
        unknown_mapping, unknown_binding, ScalarDatatype.INTEGER
    )
    assert "unknown" in message
