"""Focused Wave 4 tests for operation tables and structural corrections."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.api import parse_and_validate
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    FrameModule,
    MappingSource,
    ModuleCode,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.datecode import effective_datecode
from sattline_parser.models.expressions import Assignment, VarRef
from sattline_parser.project import LoadMode, SattLineProject
from sattline_parser.project import scope as project_scope_module
from sattline_parser.validation import code as code_module
from sattline_parser.validation import declarations as declarations_module
from sattline_parser.validation import type_rules as type_rules_module
from sattline_parser.validation import validate_basepicture
from sattline_parser.validation.code import ValidationContext
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode
from sattline_parser.validation.mapping_storage import build_mapping_storage, resolve_bindings
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.type_graph import TypeGraph
from sattline_parser.validation.type_rules import (
    TypeOutcome,
    assignment_outcome,
    comparison_operand_outcome,
    comparison_outcome,
    conditional_outcome,
    function_argument_outcome,
    mapped_literal_outcome,
    mapped_variable_outcome,
)
from sattline_parser.validation.typing import (
    is_valid_duration_literal,
    is_valid_time_literal,
    literal_matches_expected_datatype,
)

_HEADER = '"Syntax version 2.23"\n"Original file date: ---"\n"Program date: ---, name: Wave4"\n'
_BASE_HEAD = "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
_BASE_TAIL = "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nENDDEF (*BasePicture*);\n"


def _header(name: str = "BasePicture") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _var(name: str, datatype: ScalarDatatype | str, *, const: bool = False) -> Variable:
    return Variable(name=name, datatype=datatype, const=const)


def _equation(*items: object) -> Equation:
    return Equation(
        name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=[item for item in items if isinstance(item, Assignment)]
    )


def _codes_for(source: str) -> list[str]:
    _bp, diagnostics = parse_and_validate(source)
    return [diagnostic.code.value for diagnostic in diagnostics]


def test_assignment_decision_table() -> None:
    assert assignment_outcome("integer", "integer") is TypeOutcome.ACCEPT
    assert assignment_outcome("integer", "real") is TypeOutcome.REJECT
    assert assignment_outcome("real", "integer") is TypeOutcome.CONVERT
    assert assignment_outcome("real", "real") is TypeOutcome.ACCEPT
    assert assignment_outcome("boolean", "boolean") is TypeOutcome.ACCEPT
    assert assignment_outcome("Record", "Record") is TypeOutcome.REJECT
    assert assignment_outcome("duration", "duration") is TypeOutcome.REJECT
    assert assignment_outcome("time", "time") is TypeOutcome.REJECT


def test_comparison_decision_table_requires_numeric_operands() -> None:
    assert comparison_outcome("integer", "real") is TypeOutcome.ACCEPT
    assert comparison_outcome("real", "integer") is TypeOutcome.ACCEPT
    assert comparison_outcome("boolean", "boolean") is TypeOutcome.REJECT
    assert comparison_operand_outcome("duration") is TypeOutcome.REJECT
    assert comparison_outcome("duration", "integer") is TypeOutcome.REJECT
    assert comparison_outcome("time", "integer") is TypeOutcome.REJECT
    assert comparison_outcome("string", "string") is TypeOutcome.REJECT
    assert comparison_outcome("Record", "Record") is TypeOutcome.REJECT


def test_conditional_decision_table() -> None:
    assert conditional_outcome(("boolean", "boolean")) == (TypeOutcome.ACCEPT, ScalarDatatype.BOOLEAN)
    assert conditional_outcome(("integer", "integer")) == (TypeOutcome.ACCEPT, ScalarDatatype.INTEGER)
    assert conditional_outcome(("integer", "real")) == (TypeOutcome.ACCEPT, ScalarDatatype.REAL)
    assert conditional_outcome(("string", "string"))[0] is TypeOutcome.REJECT
    assert conditional_outcome(("Record", "Record"))[0] is TypeOutcome.REJECT
    assert conditional_outcome(("boolean", "integer"))[0] is TypeOutcome.REJECT


def test_moduletype_global_mapping_climbs_to_defining_unit_base_and_stays_silent_when_unresolved() -> None:
    leaf = ModuleTypeDef(name="Leaf", moduleparameters=[_var("Value", "real")])
    resolved_outer = ModuleTypeDef(
        name="Outer",
        submodules=[
            ModuleTypeInstance(
                header=_header("Child"),
                moduletype_name="Leaf",
                parametermappings=[
                    ParameterMapping(
                        target=VarRef("Value"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=True,
                        source=VarRef("GlobalValue"),
                    )
                ],
            )
        ],
    )
    bp = BasePicture(
        header=_header(),
        localvariables=[_var("GlobalValue", "real")],
        moduletype_defs=[leaf, resolved_outer],
    )
    assert validate_basepicture(bp) == ()

    unresolved_outer = ModuleTypeDef(
        name="Outer",
        submodules=[
            ModuleTypeInstance(
                header=_header("Child"),
                moduletype_name="Leaf",
                parametermappings=[
                    ParameterMapping(
                        target=VarRef("Value"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=True,
                        source=VarRef("CallerGlobal"),
                    )
                ],
            )
        ],
    )
    unresolved_bp = BasePicture(header=_header(), moduletype_defs=[leaf, unresolved_outer])
    assert validate_basepicture(unresolved_bp) == ()


def test_mapping_decision_tables_are_separate() -> None:
    assert mapped_variable_outcome("real", "integer") is TypeOutcome.REJECT
    assert mapped_variable_outcome("integer", "real") is TypeOutcome.REJECT
    assert mapped_variable_outcome("real", "real") is TypeOutcome.ACCEPT
    assert mapped_variable_outcome("string", "identstring") is TypeOutcome.ACCEPT
    assert mapped_variable_outcome("identstring", "string") is TypeOutcome.ACCEPT
    assert mapped_literal_outcome("real", "integer") is TypeOutcome.CONVERT
    assert mapped_literal_outcome("integer", "real") is TypeOutcome.REJECT


def test_conditional_validation_rejects_strings_records_and_mixed_branches() -> None:
    source = (
        _HEADER + _BASE_HEAD + "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Value: integer := 0;\n"
        "   ENDDEF (*Rec*);\n"
        "LOCALVARIABLES\n"
        "   Flag: boolean := False;\n"
        "   Text: identstring;\n"
        "   First: Rec;\n"
        "   Second: Rec;\n"
        "   Sink: integer := 0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main :\n"
        '      Sink = IF Flag THEN "a" ELSE "b" ENDIF;\n'
        "      Sink = IF Flag THEN First ELSE Second ENDIF;\n"
        "      Sink = IF Flag THEN Flag ELSE 1 ENDIF;\n" + _BASE_TAIL
    )
    assert _codes_for(source) == ["SL-V044", "SL-V044", "SL-V044"]


def test_duplicate_record_and_module_type_are_independent_of_datecode_and_namespace() -> None:
    bp = BasePicture(header=_header())
    bp.datatype_defs = [
        DataType(name="Shared", description=None, datecode=None, var_list=[]),
        DataType(name="shared", description=None, datecode=None, var_list=[]),
    ]
    bp.moduletype_defs = [
        ModuleTypeDef(name="Shared", datecode=3),
        ModuleTypeDef(name="SHARED", datecode=4),
    ]
    codes = [diagnostic.code.value for diagnostic in validate_basepicture(bp)]
    assert codes == ["SL-V001", "SL-V002"]


def test_constant_formal_parameter_is_reported() -> None:
    source = _HEADER + _BASE_HEAD + "MODULEPARAMETERS\n   Fixed: integer Const := 0;\n" + _BASE_TAIL
    assert _codes_for(source) == ["SL-V062"]


def test_write_through_effective_alias_to_constant_is_reported() -> None:
    child = SingleModule(
        header=_header("Child"),
        moduleparameters=[_var("Alias", "integer")],
        modulecode=ModuleCode(
            equationblocks=[_equation(Assignment(VarRef("Alias"), 1))],
        ),
    )
    mapping = ParameterMapping(
        target=VarRef("Alias"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef("Fixed"),
    )
    child.parametermappings = [mapping]
    bp = BasePicture(header=_header())
    bp.localvariables = [_var("Fixed", "integer", const=True)]
    bp.submodules = [child]
    diagnostics = [d for d in validate_basepicture(bp) if d.code is DiagnosticCode.WRITE_TO_CONST_VARIABLE]
    assert diagnostics
    assert any("Fixed" in diagnostic.message for diagnostic in diagnostics)


def test_folded_moduletype_key_duplicates_sibling_instance_labels() -> None:
    source = (
        _HEADER + _BASE_HEAD + "TYPEDEFINITIONS\n"
        "   ChildType = MODULEDEFINITION DateCode_ 1\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*ChildType*);\n"
        "SUBMODULES\n"
        "   Shared Invocation (0.1,0.1,0.0,0.3,0.3) : ChildType;\n"
        "   Shared Invocation (0.5,0.1,0.0,0.3,0.3) : childtype;\n" + _BASE_TAIL
    )
    assert "SL-V004" in _codes_for(source)


def test_malformed_local_duplicate_is_removed_instead_of_falling_back_to_dependency() -> None:
    external = DataType(name="Rec", description=None, datecode=1, var_list=[_var("Value", "integer")])
    first = DataType(name="Rec", description=None, datecode=2, var_list=[_var("Value", "boolean")])
    second = DataType(name="Rec", description=None, datecode=3, var_list=[_var("Value", "integer")])
    bp = BasePicture(header=_header())
    bp.datatype_defs = [first, second]
    bp.localvariables = [_var("Holder", "Rec"), _var("Sink", "integer")]
    bp.modulecode = ModuleCode(
        equationblocks=[_equation(Assignment(VarRef("Holder.Value"), 1))],
    )
    codes = [diagnostic.code.value for diagnostic in validate_basepicture(bp, external_datatypes=[external])]
    assert codes == ["SL-V001"]


def test_quoted_identifier_capacity_counts_delimiters_and_encoded_bytes() -> None:
    allowed = "'" + "é" * 18 + "'"
    rejected = "'" + "é" * 19 + "'"
    source = (
        _HEADER + _BASE_HEAD + "LOCALVARIABLES\n"
        f"   {allowed}: integer := 0;\n"
        f"   {rejected}: integer := 0;\n" + _BASE_TAIL
    )
    findings = [code for code in _codes_for(source) if code == "SL-V038"]
    assert len(findings) == 1


def test_duration_and_time_payload_rules() -> None:
    assert is_valid_duration_literal("0") is True
    assert is_valid_duration_literal("3600") is False
    assert is_valid_duration_literal("1h_30m") is True
    assert is_valid_duration_literal("1.5h") is True
    assert is_valid_duration_literal("1.5h30m") is False
    assert is_valid_time_literal("2024-02-29-23:59:59.999") is True
    assert is_valid_time_literal("2026-02-30-00:00:00.000") is False
    assert is_valid_time_literal("2026-01-01-24:00:00.000") is False


def test_temporal_accessor_validation_and_datecode_reduction() -> None:
    source = (
        _HEADER + _BASE_HEAD + "LOCALVARIABLES\n"
        '   Stamp: time := Time_Value "2026-01-01-00:00:00.000";\n'
        '   Elapsed: duration := Duration_Value "1s";\n'
        "   Flag: boolean := False;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main :\n"
        "      Flag = Stamp.Bogus;\n"
        "      Flag = Elapsed.Days.Bogus;\n" + _BASE_TAIL
    )
    assert _codes_for(source) == ["SL-V019", "SL-V019"]
    assert effective_datecode(2_000_000_001) == 1
    assert effective_datecode(1_500_000_000) == 1_500_000_000
    record = DataType(name="Rec", description=None, datecode=2_000_000_001, var_list=[])
    assert record.datecode == 2_000_000_001
    assert record.effective_datecode == 1


def test_assignment_operation_rejects_real_into_integer() -> None:
    source = (
        _HEADER + _BASE_HEAD + "LOCALVARIABLES\n"
        "   Count: integer := 0;\n"
        "   Rate: real := 0.0;\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ModuleCode\n"
        "   EQUATIONBLOCK Main :\n"
        "      Rate = Count;\n"
        "      Count = Rate;\n" + _BASE_TAIL
    )
    assert _codes_for(source) == ["SL-V029"]


def test_private_foreign_moduletype_invocation_is_not_diagnosed(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    lib_source = (
        _HEADER + _BASE_HEAD + "TYPEDEFINITIONS\n"
        "   SecretType = PRIVATE_ MODULEDEFINITION DateCode_ 1\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*SecretType*);\n" + _BASE_TAIL
    )
    main_source = (
        _HEADER + _BASE_HEAD + "SUBMODULES\n   Child Invocation (0.1,0.1,0.0,0.4,0.4) : SecretType;\n" + _BASE_TAIL
    )
    (root / "Lib.s").write_text(lib_source, encoding="utf-8")
    (root / "Main.s").write_text(main_source, encoding="utf-8")
    (root / "Main.l").write_text("Lib\n", encoding="utf-8")
    project = SattLineProject.load([root], mode=LoadMode.DRAFT, targets=("Main",), cache_dir=None)
    assert project.get("Main").diagnostics == ()


def test_effective_datecode_properties_on_every_container() -> None:
    header = _header("Node")
    single = SingleModule(header=header, datecode=2_000_000_011)
    frame = FrameModule(header=header, datecode=2_000_000_012)
    moduletype = ModuleTypeDef(name="NodeType", datecode=2_000_000_013)
    picture = BasePicture(header=header, datecode=2_000_000_014)

    assert single.effective_datecode == 11
    assert frame.effective_datecode == 12
    assert moduletype.effective_datecode == 13
    assert picture.effective_datecode == 14


def test_datecode_conflict_handles_reduced_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    conflict = project_scope_module._datecode_conflict(
        "datatype",
        "Rec",
        2_000_000_002,
        {1: {"unit/Main.s"}},
        source_label="unit/Main.s",
        span=None,
    )
    assert conflict is not None
    assert "effective 2" in conflict.message
    assert (
        project_scope_module._datecode_conflict("datatype", "Rec", None, {}, source_label="unit/Main.s", span=None)
        is None
    )
    assert (
        project_scope_module._datecode_conflict("datatype", "Rec", 1, None, source_label="unit/Main.s", span=None)
        is None
    )
    assert (
        project_scope_module._datecode_conflict(
            "datatype", "Rec", 1, {1: {"unit/Main.s"}}, source_label="unit/Main.s", span=None
        )
        is None
    )

    def no_effective(datecode: int | None) -> int | None:
        del datecode
        return None

    monkeypatch.setattr(project_scope_module, "effective_datecode", no_effective)
    assert (
        project_scope_module._datecode_conflict(
            "datatype", "Rec", 1, {1: {"unit/Main.s"}}, source_label="unit/Main.s", span=None
        )
        is None
    )


def _alias_mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source),
    )


def test_alias_const_helper_covers_empty_nonstorage_and_inactive_entries() -> None:
    alias = _var("Alias", "integer")
    fixed = _var("Fixed", "integer", const=True)
    selected = build_mapping_storage(
        [_alias_mapping("Alias", "Fixed")],
        [alias],
        declaring_module="Child",
        caller_module="Root",
    )[0]
    inactive = build_mapping_storage(
        [_alias_mapping("Missing", "Fixed")],
        [alias],
        declaring_module="Child",
        caller_module="Root",
    )[0]
    scope = Scope(
        parent=None,
        declarations={"Alias": alias, "Fixed": fixed},
        mappings=(object(), inactive, selected),
    )
    context = ValidationContext(
        scope=scope,
        records={},
        type_graph=TypeGraph.from_datatypes([]),
        errors=[],
    )

    assert code_module._alias_const_source_name(VarRef(""), context) is None
    assert code_module._alias_const_source_name(VarRef("Alias"), context) == "Fixed"


def test_resolve_bindings_filters_to_selected_storages() -> None:
    alias = _var("Alias", "integer")
    fixed = _var("Fixed", "integer", const=True)
    selected = build_mapping_storage(
        [_alias_mapping("Alias", "Fixed")],
        [alias],
        declaring_module="Child",
        caller_module="Root",
    )[0]
    inactive = build_mapping_storage(
        [_alias_mapping("Missing", "Fixed")],
        [alias],
        declaring_module="Child",
        caller_module="Root",
    )[0]
    scope = Scope(parent=None, declarations={"Alias": alias, "Fixed": fixed})

    bindings = resolve_bindings(
        (inactive, selected),
        scope,
        records=None,
        type_graph=TypeGraph.from_datatypes([]),
    )

    assert len(bindings) == 1
    assert bindings[0].source_const is True


def test_duplicate_moduletype_selection_and_nested_section_identifiers() -> None:
    errors: list[Diagnostic] = []
    declarations_module.check_duplicate_moduletypes(
        [ModuleTypeDef(name="DupType", datecode=1), ModuleTypeDef(name="duptype", datecode=2)],
        errors,
    )
    assert [diagnostic.code.value for diagnostic in errors] == ["SL-V002"]

    record = DataType(
        name="NestedRec",
        description=None,
        datecode=None,
        var_list=[_var("Field", "integer")],
    )
    nested_type = ModuleTypeDef(name="NestedType", datecode=1)
    nested = SingleModule(
        header=_header("Nested"),
        sections=[
            ModuleSection(kind="localvariables"),
            ModuleSection(
                kind="definitions",
                definitions_kind="record",
                declarations=[record, record, nested_type],
            ),
        ],
    )
    bp = BasePicture(header=_header())
    bp.submodules = [nested]

    assert validate_basepicture(bp) == ()


def test_type_rule_outcome_helpers_cover_unproven_and_reject_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert TypeOutcome.ACCEPT.allowed is True
    assert TypeOutcome.REJECT.allowed is False
    assert type_rules_module._is_anytype(None) is False
    assert assignment_outcome("real", "boolean") is TypeOutcome.REJECT
    assert comparison_operand_outcome(None) is TypeOutcome.UNPROVEN
    assert comparison_operand_outcome("AnyType") is TypeOutcome.UNPROVEN
    assert comparison_outcome("AnyType", "integer") is TypeOutcome.UNPROVEN
    assert mapped_variable_outcome(None, "integer") is TypeOutcome.UNPROVEN
    assert mapped_literal_outcome(None, "integer") is TypeOutcome.UNPROVEN
    assert mapped_literal_outcome("real", "AnyType") is TypeOutcome.UNPROVEN
    assert function_argument_outcome("integer", "real") is TypeOutcome.REJECT

    original_normalize = type_rules_module._normalize

    def fake_normalize(datatype: ScalarDatatype | str | None) -> ScalarDatatype | str | None:
        if isinstance(datatype, str) and datatype == "Ghost":
            return None
        return original_normalize(datatype)

    monkeypatch.setattr(type_rules_module, "_normalize", fake_normalize)
    assert conditional_outcome(("Ghost",)) == (TypeOutcome.UNPROVEN, None)
    assert mapped_variable_outcome("Ghost", "integer") is TypeOutcome.UNPROVEN
    assert mapped_literal_outcome("Ghost", "integer") is TypeOutcome.UNPROVEN


def test_duration_time_and_literal_matching_branches() -> None:
    assert is_valid_duration_literal("1.h") is False
    assert is_valid_duration_literal("1h!") is False

    marker = {"Time_Value": "2026-01-01-00:00:00.000"}
    assert literal_matches_expected_datatype(marker, ScalarDatatype.TIME) is True
    assert literal_matches_expected_datatype(marker, ScalarDatatype.INTEGER) is False
    assert literal_matches_expected_datatype(object(), "integer") is True
    assert literal_matches_expected_datatype(1, None) is True
    assert literal_matches_expected_datatype(1, "AnyType") is True
    assert literal_matches_expected_datatype("text", "identstring") is True
