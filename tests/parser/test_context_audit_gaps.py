"""Synthetic regression tests for confirmed context audit gaps."""

from __future__ import annotations

import pytest

from sattline_parser.api import parse_source_text
from sattline_parser.formatting import format_source
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    DataType,
    Equation,
    MappingSource,
    ModuleCode,
    ModuleHeader,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.project.models import LoadValidation, SattLineProgram
from sattline_parser.project.scope import ProjectValidator
from sattline_parser.validation import mapping_storage as mapping_storage_module
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.mapping_storage import (
    BindingReason,
    BindingStatus,
    FieldPath,
    build_mapping_storage,
    resolve_source_binding,
)
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import FieldDef, TypeGraph
from sattline_parser.validation.typing import resolve_ref_state, resolve_variable_field_datatype

_HEADER = (
    '"Syntax version 2.23, date: 2026-12-15-12:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-12-15-12:00:00.000, name: GapAudit"\n'
)


def _header() -> ModuleHeader:
    return ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _var(name: str, datatype: str, *, order: tuple[str, ...] = ()) -> Variable:
    return Variable(name=name, datatype=datatype, attribute_order=order)


def test_confirmed_modifier_combinations() -> None:
    accepted = BasePicture(
        header=_header(),
        localvariables=[
            _var("OnlyConst", "integer", order=("const",)),
            _var("StateSecure", "boolean", order=("state", "secure")),
            _var("StateOpsave", "integer", order=("state", "opsave")),
        ],
    )
    assert validate_basepicture(accepted) == ()

    invalid_orders = [
        ("const", "state"),
        ("state", "state"),
        ("secure", "state"),
        ("opsave", "secure"),
        ("const", "secure"),
    ]
    for order in invalid_orders:
        bp = BasePicture(header=_header(), localvariables=[_var("Bad", "integer", order=order)])
        codes = [d.code.value for d in validate_basepicture(bp)]
        assert "SL-V031" in codes, (order, codes)


def test_frame_module_and_groupconn_share_one_option_group() -> None:
    source = (
        _HEADER
        + "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1 "
        + "(Frame_Module, GroupConn = RootGroup)\n"
        + 'LOCALVARIABLES\n   RootGroup: string := "";\n'
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )
    picture = parse_source_text(source, log_failures=False)
    assert picture.is_frame_module is True
    assert picture.header.groupconn is not None
    assert picture.header.groupconn.name == "RootGroup"
    assert picture.header.groupconn_global is False

    formatted = format_source(picture)
    reparsed = parse_source_text(formatted, log_failures=False)
    assert reparsed == picture

    whitespace_source = source.replace("(Frame_Module, GroupConn = RootGroup)", "(Frame_Module GroupConn = RootGroup)")
    whitespace_picture = parse_source_text(whitespace_source, log_failures=False)
    assert whitespace_picture.is_frame_module is True
    assert whitespace_picture.header.groupconn is not None
    assert whitespace_picture.header.groupconn.name == "RootGroup"


def test_nested_record_field_resolves_in_defining_unit() -> None:
    inner_lib = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[_var("Value", "integer")],
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    outer_lib = DataType(
        name="Outer",
        description=None,
        datecode=None,
        var_list=[_var("Child", "Inner")],
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    local_inner = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[_var("Status", "boolean")],
    )
    bp = BasePicture(
        header=_header(),
        datatype_defs=[local_inner],
        localvariables=[_var("OuterVar", "Outer"), _var("Sink", "integer")],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    code=[Assignment(VarRef("Sink"), VarRef("OuterVar.Child.Value"))],
                )
            ]
        ),
    )
    diagnostics = validate_basepicture(bp, external_datatypes=[outer_lib, inner_lib])
    assert [d.code.value for d in diagnostics] == []

    bad_bp = BasePicture(
        header=_header(),
        datatype_defs=[local_inner],
        localvariables=[_var("OuterVar", "Outer"), _var("Sink", "integer")],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    code=[Assignment(VarRef("Sink"), VarRef("OuterVar.Child.Status"))],
                )
            ]
        ),
    )
    bad_codes = [d.code.value for d in validate_basepicture(bad_bp, external_datatypes=[outer_lib, inner_lib])]
    assert "SL-V019" in bad_codes


class _CustomFieldGraph:
    def __init__(self, fields: dict[tuple[str, str], FieldDef]) -> None:
        self._fields = fields

    def field(self, record_type: str, field_name: str) -> FieldDef | None:
        return self._fields.get((fold_identifier(record_type), fold_identifier(field_name)))


def _field_graph(*entries: tuple[str, str, FieldDef]) -> _CustomFieldGraph:
    return _CustomFieldGraph(
        {(fold_identifier(record), fold_identifier(name)): field for record, name, field in entries}
    )


def _source_mapping(source: str) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef("Target"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source),
    )


def _mapping_scope(root_type: str = "Rec") -> Scope:
    return Scope(parent=None, declarations={"Root": Variable(name="Root", datatype=root_type)})


def test_visible_definitions_skips_missing_registry_owner() -> None:
    source = (
        _HEADER
        + "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nENDDEF (*BasePicture*);\n"
    )
    program = SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry={"main": program},
        resolved_dependencies={"main": ("missing",)},
        target_plan_keys={"main"},
        lookup_dependencies={"main": ("missing",)},
    )

    assert validator._visible_definitions("main") == ((), ())


def test_mapping_field_walk_uses_custom_field_graph() -> None:
    storage = build_mapping_storage(
        [_source_mapping("Root.Value")],
        [Variable(name="Target", datatype="integer")],
    )[0]
    graph = _field_graph(
        ("Rec", "Value", FieldDef(name="Value", datatype=ScalarDatatype.INTEGER, state=False, const=True))
    )

    binding = resolve_source_binding(storage, _mapping_scope(), records=None, type_graph=graph)

    assert binding.status is BindingStatus.RESOLVED
    assert binding.source_datatype is ScalarDatatype.INTEGER
    assert binding.source_const is True

    missing = resolve_source_binding(storage, _mapping_scope(), records=None, type_graph=_field_graph())
    assert missing.status is BindingStatus.UNRESOLVED
    assert missing.reason is BindingReason.FIELD_UNRESOLVED


def test_mapping_custom_graph_missing_field_reports_known_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def known_fields(graph: object, datatype: object) -> bool:
        del graph, datatype
        return True

    monkeypatch.setattr(mapping_storage_module, "_graph_has_known_fields", known_fields)
    storage = build_mapping_storage(
        [_source_mapping("Root.Missing")],
        [Variable(name="Target", datatype="integer")],
    )[0]

    binding = resolve_source_binding(storage, _mapping_scope(), records=None, type_graph=_field_graph())

    assert binding.status is BindingStatus.UNRESOLVED
    assert binding.reason is BindingReason.FIELD_UNKNOWN


def test_graph_has_known_fields_handles_type_graph_and_custom_graph() -> None:
    record = DataType(
        name="Rec", description=None, datecode=None, var_list=[Variable(name="Value", datatype="integer")]
    )
    graph = TypeGraph.from_datatypes([record])

    assert mapping_storage_module._graph_has_known_fields(graph, "Rec") is True
    assert mapping_storage_module._graph_has_known_fields(_field_graph(), "Rec") is False


def test_target_field_datatype_custom_graph_paths() -> None:
    formal = Variable(name="RecParam", datatype="Rec")
    scalar = Variable(name="ScalarParam", datatype="integer")
    graph = _field_graph(("Rec", "Value", FieldDef(name="Value", datatype=ScalarDatatype.INTEGER)))

    assert mapping_storage_module._target_field_datatype(formal, FieldPath(), graph) == "Rec"
    assert mapping_storage_module._target_field_datatype(scalar, FieldPath(("FIELD",)), graph) is None
    assert mapping_storage_module._target_field_datatype(formal, FieldPath(("MISSING",)), graph) is None
    assert mapping_storage_module._target_field_datatype(formal, FieldPath(("VALUE",)), graph) is (
        ScalarDatatype.INTEGER
    )


def test_type_graph_owner_context_fallback_paths() -> None:
    local_record = DataType(
        name="LocalRec",
        description=None,
        datecode=None,
        var_list=[Variable(name="Value", datatype="integer")],
    )
    external_record = DataType(
        name="ExternalRec",
        description=None,
        datecode=None,
        var_list=[Variable(name="Value", datatype="integer")],
        origin_file="Lib.s",
        origin_lib="Lib",
    )
    graph = TypeGraph.from_datatypes([local_record], fallback=[external_record])

    assert FieldDef(name="Value", datatype=ScalarDatatype.INTEGER).datatype_text == "integer"
    assert FieldDef(name="Ref", datatype="LocalRec").datatype_text == "LocalRec"

    builtin = graph.record_in_context("BooleanSignal", ("builtin", None, None))
    assert builtin is not None
    assert builtin.name == "BooleanSignal"

    builtin_fallback = graph.record_in_context("BooleanSignal", ("external", "Other.s", "Other"))
    assert builtin_fallback is not None
    assert builtin_fallback.name == "BooleanSignal"

    assert graph.record_in_context("ExternalRec", ("external", "Other.s", "Other")) is not None
    assert graph.record_in_context("LocalRec", ("external", "Other.s", "Other")) is None
    assert graph.record_in_context("Unknown", ("external", "Other.s", "Other")) is None
    assert graph.resolve_field_path("LocalRec", ()) == ()


def test_declared_external_record_wins_over_builtin_in_foreign_owner_context() -> None:
    """The builtin transcription is a fallback, not an override for a loaded record."""
    external_record = DataType(
        name="ColoursType",
        description=None,
        datecode=None,
        var_list=[Variable(name="CustomColour", datatype="integer")],
        origin_file="Colours.s",
        origin_lib="Lib",
    )
    graph = TypeGraph.from_datatypes([], fallback=[external_record])

    resolved = graph.record_in_context("ColoursType", ("external", "Other.s", "Other"))

    assert resolved is not None
    assert resolved.owner == ("external", "Colours.s", "Lib")
    assert "CUSTOMCOLOUR" in resolved.fields_by_key


def test_custom_field_graph_typing_helpers() -> None:
    graph = _field_graph(("Rec", "Value", FieldDef(name="Value", datatype=ScalarDatatype.INTEGER, state=True)))
    root = Variable(name="Root", datatype="Rec")
    scalar = Variable(name="Scalar", datatype="integer")

    assert resolve_variable_field_datatype(root, (), graph) == "Rec"
    assert resolve_variable_field_datatype(root, ("Value",), graph) is ScalarDatatype.INTEGER
    assert resolve_variable_field_datatype(root, ("Missing",), graph) is None
    assert resolve_variable_field_datatype(scalar, ("Value",), graph) is None

    scope = Scope(parent=None, declarations={"Root": root, "Scalar": scalar})
    assert resolve_ref_state(VarRef("Root.Value"), scope, graph) is True
    assert resolve_ref_state(VarRef("Root.Missing"), scope, graph) is None
    assert resolve_ref_state(VarRef("Scalar.Value"), scope, graph) is None
