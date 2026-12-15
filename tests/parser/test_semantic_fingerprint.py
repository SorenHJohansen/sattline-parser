"""Tests for the semantic fingerprint, field roles, and node kinds."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from sattline_parser import parse_source_file, parse_source_text
from sattline_parser.ast import (
    SEMANTIC_FINGERPRINT_VERSION,
    Assignment,
    BasePicture,
    BinOp,
    BoolOp,
    ClippingClause,
    CodeComment,
    Compare,
    ExpressionKind,
    FieldRole,
    FloatLiteral,
    FrozenMapping,
    FuncCall,
    FuncCallStmt,
    GraphicsBinding,
    HeaderInfo,
    IfStmt,
    IntLiteral,
    MappingSource,
    ModuleHeader,
    NotOp,
    ScalarDatatype,
    Sequence,
    SLExpression,
    SourceSpan,
    StatementKind,
    TernaryOp,
    UnaryOp,
    Variable,
    VarRef,
    expression_kind,
    field_role,
    semantic_fingerprint,
    statement_kind,
)
from sattline_parser.formatting import format_source
from sattline_parser.models import (
    ast_model,
    clauses,
    expressions,
    freeze,
    header,
    identifiers,
    interactor_properties,
    properties,
    tails,
    walk,
)
from sattline_parser.models.semantics import _FIELD_ROLES

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

_CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "corpus"

_MODEL_MODULES = (
    ast_model,
    clauses,
    expressions,
    freeze,
    header,
    identifiers,
    interactor_properties,
    properties,
    tails,
    walk,
)


def _model_dataclasses() -> list[type[DataclassInstance]]:
    found: set[type[DataclassInstance]] = set()
    for module in _MODEL_MODULES:
        module_vars: dict[str, object] = vars(module)
        for value in module_vars.values():
            if (
                isinstance(value, type)
                and dataclasses.is_dataclass(value)
                and value.__module__.startswith("sattline_parser.models")
                and not value.__name__.startswith("_")
            ):
                found.add(value)
    return sorted(found, key=lambda cls: (cls.__module__, cls.__name__))


def test_field_role_registry_covers_every_model_dataclass_field() -> None:
    classes = _model_dataclasses()
    assert classes
    for cls in classes:
        fields = dataclasses.fields(cls)
        registered = _FIELD_ROLES[cls]
        assert list(registered) == [field.name for field in fields], cls.__name__
        for field in fields:
            assert field_role(cls, field.name) in FieldRole


def test_presentation_fields_are_classified_as_presentation() -> None:
    presentation = [
        (SourceSpan, "start"),
        (BasePicture, "name"),
        (BasePicture, "program_name"),
        (BasePicture, "header_info"),
        (BasePicture, "position"),
        (BasePicture, "origin_file"),
        (BasePicture, "origin_lib"),
        (BasePicture, "trailing_comments"),
        (HeaderInfo, "syntax_version_line"),
        (HeaderInfo, "original_file_date_line"),
        (HeaderInfo, "program_date_line"),
        (HeaderInfo, "description"),
        (CodeComment, "text"),
        (Variable, "description"),
        (Variable, "declaration_span"),
        (Sequence, "description"),
        (Sequence, "position"),
        (Sequence, "size"),
        (ModuleHeader, "invoke_coord"),
        (ModuleHeader, "description_comments"),
        (ClippingClause, "bounds"),
        (GraphicsBinding, "raw_text"),
    ]
    for cls, name in presentation:
        assert field_role(cls, name) is FieldRole.PRESENTATION, (cls.__name__, name)


def test_semantic_fields_are_classified_as_semantic() -> None:
    semantic = [
        (BasePicture, "sections"),
        (BasePicture, "datecode"),
        (Variable, "name"),
        (Variable, "datatype"),
        (Variable, "const"),
        (Variable, "state"),
        (Variable, "init_value"),
        (Variable, "attribute_order"),
        (ModuleHeader, "arguments"),
        (ModuleHeader, "invoke_coord_tails"),
        (ast_model.ParameterMapping, "source_type"),
        (ast_model.ModuleSection, "kind"),
        (VarRef, "name"),
        (VarRef, "state"),
        (Assignment, "target"),
        (Assignment, "value"),
    ]
    for cls, name in semantic:
        assert field_role(cls, name) is FieldRole.SEMANTIC, (cls.__name__, name)


def test_field_role_accepts_an_instance_and_rejects_bad_input() -> None:
    instance = Variable(name="Count", datatype="integer")

    assert field_role(instance, "name") is FieldRole.SEMANTIC
    assert field_role(instance, "description") is FieldRole.PRESENTATION

    with pytest.raises(AttributeError, match="has no dataclass field 'missing'"):
        field_role(Variable, "missing")
    with pytest.raises(TypeError, match="expected a dataclass type or instance"):
        field_role(object(), "name")
    with pytest.raises(TypeError, match="expected a dataclass type or instance, got int"):
        field_role(int, "name")

    @dataclass
    class _Unclassified:
        value: int

    with pytest.raises(ValueError, match="not in the field-role registry"):
        field_role(_Unclassified, "value")


def test_fingerprint_rejects_an_unregistered_model_dataclass() -> None:
    @dataclass(frozen=True)
    class _ModelLike:
        value: int

    _ModelLike.__module__ = "sattline_parser.models.synthetic"
    with pytest.raises(ValueError, match="model dataclass _ModelLike is not in the field-role registry"):
        semantic_fingerprint(_ModelLike(1))


def test_field_role_reports_missing_and_stale_registry_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    @dataclass
    class _MissingField:
        kept: int
        dropped: int

    @dataclass
    class _StaleField:
        value: int

    monkeypatch.setitem(_FIELD_ROLES, _MissingField, {"kept": FieldRole.SEMANTIC})
    monkeypatch.setitem(
        _FIELD_ROLES,
        _StaleField,
        {"value": FieldRole.SEMANTIC, "ghost": FieldRole.SEMANTIC},
    )

    with pytest.raises(ValueError, match="unclassified fields: dropped"):
        field_role(_MissingField, "kept")
    with pytest.raises(ValueError, match="stale registry entries: ghost"):
        field_role(_StaleField, "value")


def test_fingerprint_separates_booleans_and_integers() -> None:
    assert semantic_fingerprint(True) != semantic_fingerprint(1)
    assert semantic_fingerprint(False) != semantic_fingerprint(0)
    assert semantic_fingerprint(True) != semantic_fingerprint(False)
    assert semantic_fingerprint(True) == semantic_fingerprint(True)


def test_fingerprint_retains_integer_real_and_literal_spelling() -> None:
    span = SourceSpan(1, 2, 3, 4)

    assert semantic_fingerprint(1) != semantic_fingerprint(1.0)
    assert semantic_fingerprint(IntLiteral(7, span, True, "007")) == semantic_fingerprint(7)
    assert semantic_fingerprint(FloatLiteral(1.5, span, True, "1.500")) == semantic_fingerprint(1.5)
    assert semantic_fingerprint(IntLiteral(1)) != semantic_fingerprint(FloatLiteral(1.0))


def test_fingerprint_retains_enum_type_and_value() -> None:
    class _OtherInteger(StrEnum):
        INTEGER = "integer"

    assert semantic_fingerprint(ScalarDatatype.INTEGER) != semantic_fingerprint("integer")
    assert semantic_fingerprint(ScalarDatatype.INTEGER) != semantic_fingerprint(ScalarDatatype.REAL)
    assert semantic_fingerprint(MappingSource.VALUE) != semantic_fingerprint("value")
    assert semantic_fingerprint(ScalarDatatype.INTEGER) != semantic_fingerprint(_OtherInteger.INTEGER)


def test_fingerprint_retains_sequence_order_and_canonicalizes_sets_and_mappings() -> None:
    first = VarRef("A")
    second = VarRef("B")

    assert semantic_fingerprint([first, second]) != semantic_fingerprint([second, first])
    assert semantic_fingerprint([first, second]) == semantic_fingerprint((first, second))
    assert semantic_fingerprint({1, 2, 3}) == semantic_fingerprint({3, 2, 1})
    assert semantic_fingerprint({1: "a", 2: "b"}) == semantic_fingerprint({2: "b", 1: "a"})
    assert semantic_fingerprint({True: "x"}) != semantic_fingerprint({1: "x"})
    assert semantic_fingerprint({1, 2}) != semantic_fingerprint({True, 2})
    assert semantic_fingerprint(FrozenMapping({"a": 1})) == semantic_fingerprint({"a": 1})


def test_fingerprint_retains_dataclass_class_and_field_identity() -> None:
    @dataclass(frozen=True)
    class _Left:
        value: object

    @dataclass(frozen=True)
    class _Right:
        value: object

    @dataclass(frozen=True)
    class _Alpha:
        first: int

    @dataclass(frozen=True)
    class _Beta:
        second: int

    assert semantic_fingerprint(_Left(1)) != semantic_fingerprint(_Right(1))
    assert semantic_fingerprint(_Alpha(1)) != semantic_fingerprint(_Beta(1))
    assert semantic_fingerprint(_Alpha(1)) == semantic_fingerprint(_Alpha(1))


def test_fingerprint_ignores_comment_nodes_in_sequences() -> None:
    assignment = Assignment(VarRef("X"), 1)

    assert semantic_fingerprint([assignment, CodeComment("(* note *)")]) == semantic_fingerprint([assignment])
    assert semantic_fingerprint(CodeComment("(* one *)")) == semantic_fingerprint(CodeComment("(* two *)"))


def test_fingerprint_has_a_versioned_header() -> None:
    fingerprint = semantic_fingerprint(VarRef("X"))

    assert fingerprint.startswith(b"SATTSEM\x00" + SEMANTIC_FINGERPRINT_VERSION.to_bytes(4, "big"))
    assert semantic_fingerprint(VarRef("X")) == fingerprint


def test_fingerprint_rejects_unknown_objects() -> None:
    with pytest.raises(TypeError, match="cannot encode semantic value of type object"):
        semantic_fingerprint(object())
    with pytest.raises(TypeError, match="cannot encode semantic value of type"):
        semantic_fingerprint([Path("some-file.txt")])


def test_fingerprint_handles_a_deep_expression_without_recursion() -> None:
    expression: SLExpression = VarRef("A")
    for _ in range(5000):
        expression = BinOp(expression, "+", VarRef("A"))

    fingerprint = semantic_fingerprint(expression)
    assert fingerprint == semantic_fingerprint(expression)


def test_fingerprint_normalizes_presentation_fields() -> None:
    span = SourceSpan(10, 20, 2, 3)
    first = Variable(
        name="Count",
        datatype=ScalarDatatype.INTEGER,
        init_value=IntLiteral(1000, span, False, "1_000"),
        description="first description",
        declaration_span=span,
    )
    second = Variable(
        name="Count",
        datatype=ScalarDatatype.INTEGER,
        init_value=IntLiteral(1000, None, True, "1000"),
        description="different description",
        declaration_span=None,
    )
    assert semantic_fingerprint(first) == semantic_fingerprint(second)

    first_picture = parse_source_text(_BASE_SOURCE, log_failures=False)
    normalized = parse_source_text(_PRESENTATION_VARIANT, log_failures=False)
    assert semantic_fingerprint(first_picture) == semantic_fingerprint(normalized)


def test_fingerprint_reports_real_logic_differences() -> None:
    assert semantic_fingerprint(Variable(name="Count", datatype="integer")) != semantic_fingerprint(
        Variable(name="Count", datatype="real")
    )
    assert semantic_fingerprint(Variable(name="Count", datatype="integer")) != semantic_fingerprint(
        Variable(name="Count", datatype="integer", const=True)
    )
    assert semantic_fingerprint(Variable(name="Count", datatype="integer")) != semantic_fingerprint(
        Variable(name="Other", datatype="integer")
    )
    assert semantic_fingerprint(VarRef("Count")) != semantic_fingerprint(VarRef("Count", state="new"))
    assert semantic_fingerprint(Assignment(VarRef("Count"), 1)) != semantic_fingerprint(Assignment(VarRef("Count"), 2))
    assert semantic_fingerprint(BinOp(VarRef("A"), "+", 1)) != semantic_fingerprint(BinOp(VarRef("A"), "-", 1))
    assert semantic_fingerprint(
        Variable(name="Mode", datatype="integer", state=True, opsave=True, attribute_order=("state", "opsave"))
    ) != semantic_fingerprint(
        Variable(name="Mode", datatype="integer", state=True, opsave=True, attribute_order=("opsave", "state"))
    )

    base = parse_source_text(_BASE_SOURCE, log_failures=False)
    changed_value = parse_source_text(
        _BASE_SOURCE.replace("Count = Count + 1", "Count = Count + 2"), log_failures=False
    )
    assert semantic_fingerprint(base) != semantic_fingerprint(changed_value)


def test_corpus_presentation_and_logic_differences() -> None:
    path = _CORPUS / "valid" / "VariableModifiers.s"
    text = path.read_text(encoding="utf-8")
    picture = parse_source_file(path)

    presentation = text.replace(
        '"Program date: 2026-04-23-12:00:00.000, name: VariableModifiers"',
        '"Program date: 2030-01-02-03:04:05.000, name: OtherName"',
    )
    presentation = presentation.replace("MaxLimit: integer Const  := 100;", "MaxLimit: integer Const  := 1_00;")
    presentation = presentation.replace(
        "      IF OperatorSetpoint > MaxLimit THEN",
        "      (* extra comment *)\n      IF OperatorSetpoint > MaxLimit THEN",
    )
    presentation_picture = parse_source_text(presentation, log_failures=False)
    assert semantic_fingerprint(presentation_picture) == semantic_fingerprint(picture)

    logic = text.replace("MaxLimit: integer Const  := 100;", "MaxLimit: integer Const  := 101;")
    logic_picture = parse_source_text(logic, log_failures=False)
    assert semantic_fingerprint(logic_picture) != semantic_fingerprint(picture)


@pytest.mark.parametrize(
    "path",
    sorted([*_CORPUS.glob("valid/*.s"), *_CORPUS.glob("edge_cases/*.s")]),
    ids=lambda path: path.name,
)
def test_corpus_formatting_normalizes_semantic_fingerprint(path: Path) -> None:
    picture = parse_source_file(path)
    formatted = format_source(picture)
    reparsed = parse_source_text(formatted, log_failures=False)

    assert semantic_fingerprint(reparsed) == semantic_fingerprint(picture)


def test_expression_kind_covers_every_expression_alternative() -> None:
    assert expression_kind(True) is ExpressionKind.BOOLEAN
    assert expression_kind(1) is ExpressionKind.INTEGER
    assert expression_kind(IntLiteral(1)) is ExpressionKind.INTEGER
    assert expression_kind(1.5) is ExpressionKind.REAL
    assert expression_kind(FloatLiteral(1.5)) is ExpressionKind.REAL
    assert expression_kind("text") is ExpressionKind.STRING
    assert expression_kind(VarRef("A")) is ExpressionKind.VAR_REF
    assert expression_kind(BoolOp("OR", (VarRef("A"), VarRef("B")))) is ExpressionKind.BOOL_OP
    assert expression_kind(NotOp(VarRef("A"))) is ExpressionKind.NOT_OP
    assert expression_kind(Compare(VarRef("A"), "<", 1)) is ExpressionKind.COMPARE
    assert expression_kind(BinOp(VarRef("A"), "+", 1)) is ExpressionKind.BIN_OP
    assert expression_kind(UnaryOp("-", VarRef("A"))) is ExpressionKind.UNARY_OP
    assert expression_kind(FuncCall("Abs", (VarRef("A"),))) is ExpressionKind.FUNC_CALL
    assert expression_kind(TernaryOp(((VarRef("A"), 1),), 2)) is ExpressionKind.TERNARY_OP
    assert len(ExpressionKind) == 12


def test_statement_kind_covers_every_statement_alternative() -> None:
    assert statement_kind(Assignment(VarRef("A"), 1)) is StatementKind.ASSIGNMENT
    assert statement_kind(FuncCallStmt(FuncCall("Proc", ()))) is StatementKind.FUNC_CALL_STMT
    assert statement_kind(IfStmt(branches=(), else_block=None)) is StatementKind.IF_STMT
    assert len(StatementKind) == 3


def test_kind_queries_reject_non_expressions_and_non_statements() -> None:
    with pytest.raises(TypeError, match="is not an expression"):
        expression_kind(None)
    with pytest.raises(TypeError, match="is not an expression"):
        expression_kind(ScalarDatatype.INTEGER)
    with pytest.raises(TypeError, match="is not an expression"):
        expression_kind(Assignment(VarRef("A"), 1))
    with pytest.raises(TypeError, match="is not a statement"):
        statement_kind(CodeComment("(* note *)"))
    with pytest.raises(TypeError, match="is not a statement"):
        statement_kind(VarRef("A"))


_BASE_SOURCE = """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Demo"
BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Count: integer := 1_000;
   Flag: boolean := True;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Count = Count + 1;
ENDDEF (*BasePicture*);
"""

_PRESENTATION_VARIANT = """"Syntax version 9.99"
"Original file date: 2000-01-01"
"Program date: 2030-01-02-03:04:05.000, name: Renamed"
(* file change comment *)
BasePicture Invocation ( 2.0 , 3.0 , 4.0 , 5.0 , 6.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Count: INTEGER := 1000;
   Flag: BOOLEAN := On;
ModuleDef
ClippingBounds = ( -9.0 , -9.0 ) ( 9.0 , 9.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 7.0, 8.0 OBJSIZE 9.0, 10.0 :
      (* comment inside code *)
      Count = Count + 1;
ENDDEF (*BasePicture*);
"""
