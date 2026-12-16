"""Regression tests for R5 and X16 validation fixes."""

from __future__ import annotations

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import MappingSource, ParameterMapping, ScalarDatatype, Variable
from sattline_parser.models.expressions import VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.transfers import check_parameter_transfers
from sattline_parser.validation.type_graph import TypeGraph

_HEADER = """"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: {name}"
"""


def _source(name: str, body: str) -> str:
    return (
        _HEADER.format(name=name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + body
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def _var(name: str, datatype: ScalarDatatype | str, *, const: bool = False, state: bool = False) -> Variable:
    return Variable(name=name, datatype=datatype, const=const, state=state)


def _mapping(target: str, source: str | None = None, *, is_global: bool = False) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE if source is not None and not is_global else MappingSource.VALUE,
        is_duration=False,
        is_source_global=is_global,
        source=VarRef(source) if source is not None else None,
    )


def _scope(declarations: list[Variable], *, parent: Scope | None = None, mappings: tuple[object, ...] = ()) -> Scope:
    return Scope(
        parent=parent,
        owner="Unit",
        module_path=("Base",),
        kind=ScopeKind.BASE_PICTURE if parent is None else ScopeKind.SINGLE_MODULE,
        declarations={fold_identifier(variable.name): variable for variable in declarations},
        mappings=mappings,
    )


def test_r5_builtin_record_field_state_is_unknown_and_old_new_stays_silent() -> None:
    source = _source(
        "BuiltinState",
        "LOCALVARIABLES\n"
        "   Tm: Timer;\n"
        "   Value: integer := 0;\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Value = Tm.High:Old;\n",
    )
    picture = parse_source_text(source, log_failures=False)
    diagnostics = validate_basepicture(picture)
    assert [diagnostic.code for diagnostic in diagnostics if diagnostic.code.value == "SL-V006"] == []

    graph = TypeGraph.from_basepicture(picture)
    field = graph.field("Timer", "High")
    assert field is not None
    assert field.state is None
    assert field.const is None


def test_x16_global_mapping_missing_source_reports_undefined_variable() -> None:
    graph = TypeGraph.from_datatypes(())
    base = _scope([_var("Flag", "boolean")])
    instance = _scope(
        [_var("Flag", "boolean")],
        parent=base,
        mappings=(),
    )
    formals = [_var("Flag", "boolean")]
    errors: list[Diagnostic] = []
    check_parameter_mappings(
        [_mapping("Flag", "Missing", is_global=True)],
        {fold_identifier("Flag"): formals[0]},
        instance,
        graph,
        errors,
    )
    assert [error.code for error in errors] == [DiagnosticCode.UNDEFINED_VARIABLE]


def test_x16_global_mapping_type_mismatch_reports_both_rules() -> None:
    graph = TypeGraph.from_datatypes(())
    base = _scope([_var("Count", "integer")])
    instance = _scope([_var("Flag", "boolean")], parent=base)
    formals = [_var("Flag", "boolean")]
    mappings = [_mapping("Flag", "Count", is_global=True)]
    errors: list[Diagnostic] = []
    check_parameter_mappings(mappings, {fold_identifier("Flag"): formals[0]}, instance, graph, errors)
    check_parameter_transfers(mappings, formals, "Submodule Child", instance, {}, graph, errors)
    assert {error.code for error in errors} == {DiagnosticCode.PARAM_TRANSFER_TYPE_MISMATCH}
