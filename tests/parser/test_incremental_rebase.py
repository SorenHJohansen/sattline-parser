"""Focused coverage for immutable span rebasing internals and aggregate-only containers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from sattline_parser.incremental.rebase import (
    _coerce_annotation_value,
    _resolve,
    _resolve_span,
    map_ast_spans,
    rebase_ast,
)
from sattline_parser.models import ast_model as m
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.models.properties import GraphProperties

_TEXT = "abcdefghij"
_MAPPED_SPAN = m.SourceSpan(2, 3, 1, 3)


def _span() -> m.SourceSpan:
    return m.SourceSpan(0, 1, 1, 1)


def _variables(name: str) -> list[m.Variable]:
    return [m.Variable(name, "integer", declaration_span=_span())]


def _module_def() -> m.ModuleDef:
    return m.ModuleDef(span=_span())


def _module_code() -> m.ModuleCode:
    return m.ModuleCode(
        items=[
            m.Sequence("Seq", "sequence", declaration_span=_span()),
            m.Equation(declaration_span=_span()),
        ]
    )


def _instance() -> m.ModuleTypeInstance:
    header = m.ModuleHeader("Inst", declaration_span=_span())
    return m.ModuleTypeInstance(header=header, moduletype_name="Type", full_range=_span())


def _single() -> m.SingleModule:
    header = m.ModuleHeader("Single", declaration_span=_span())
    return m.SingleModule(
        header=header,
        moduleparameters=_variables("SP"),
        localvariables=_variables("SL"),
        submodules=[_instance()],
        moduledef=_module_def(),
        modulecode=_module_code(),
        full_range=_span(),
    )


def _frame() -> m.FrameModule:
    header = m.ModuleHeader("Frame", declaration_span=_span())
    return m.FrameModule(
        header=header,
        moduleparameters=_variables("FP"),
        localvariables=_variables("FL"),
        submodules=[_instance()],
        moduledef=_module_def(),
        modulecode=_module_code(),
        full_range=_span(),
    )


def _type() -> m.ModuleTypeDef:
    return m.ModuleTypeDef(
        "AggType",
        moduleparameters=_variables("TP"),
        localvariables=_variables("TL"),
        submodules=[_instance()],
        moduledef=_module_def(),
        modulecode=_module_code(),
        declaration_span=_span(),
    )


def test_rebase_rejects_spans_outside_source_text() -> None:
    with pytest.raises(ValueError, match=r"rebased span \[0, 10\) is outside source_text of length 3"):
        rebase_ast(m.SourceSpan(0, 10, 1, 1), source_text="abc")
    with pytest.raises(ValueError, match="outside source_text"):
        rebase_ast(m.SourceSpan(0, 1, 1, 1), source_text="abc", offset=-1)
    with pytest.raises(ValueError, match="outside source_text"):
        rebase_ast(m.SourceSpan(2, 1, 1, 1), source_text="abc")


def test_companion_values_are_not_cloned() -> None:
    binding = m.GraphicsBinding(kind="k", raw_text="raw", span=_span())
    point = m.GraphicsPayloadPosition(0, 1, 1)
    position_map = m.build_graphics_payload_position_map("ab", line=1, column=1, offset=0)
    assert rebase_ast(binding, source_text="abc") is binding
    assert rebase_ast(point, source_text="abc") is point
    assert rebase_ast(position_map, source_text="abc") is position_map


def test_resolve_invariants_raise() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    with pytest.raises(RuntimeError, match="was not cloned before its parent"):
        _resolve(span, {})
    memo: dict[int, object] = {id(span): "not-a-span"}
    with pytest.raises(TypeError, match="expected SourceSpan while cloning"):
        _resolve_span(span, memo)


def test_set_and_frozenset_containers_rebase() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    frozen_set = frozenset({span, "tag"})
    rebased_frozenset = rebase_ast(frozen_set, source_text="abc")
    assert isinstance(rebased_frozenset, frozenset)
    assert "tag" in rebased_frozenset
    frozen_spans = [item for item in rebased_frozenset if isinstance(item, m.SourceSpan)]
    assert len(frozen_spans) == 1
    assert frozen_spans[0] is not span

    mutable_set: set[object] = {span, "tag"}
    rebased_set = rebase_ast(mutable_set, source_text="abc")
    assert isinstance(rebased_set, set)
    assert "tag" in rebased_set
    mutable_spans = [item for item in rebased_set if isinstance(item, m.SourceSpan)]
    assert len(mutable_spans) == 1
    assert mutable_spans[0] is not span


def test_coercion_branches_for_list_tuple_and_typed_dict() -> None:
    mapping: dict[object, object] = {"a": 1}
    assert _coerce_annotation_value(mapping, list[int]) is mapping
    assert _coerce_annotation_value(mapping, tuple[int, ...]) is mapping
    assert _coerce_annotation_value([1, 2], tuple[()]) == (1, 2)
    values: list[object] = [1]
    assert _coerce_annotation_value(values, GraphProperties) is values


def test_aggregate_only_base_picture_rebases_payload() -> None:
    record = m.DataType("Rec", None, 1, declaration_span=_span())
    module_type = m.ModuleTypeDef("Type", declaration_span=_span())
    picture = m.BasePicture(
        m.ModuleHeader("Base", declaration_span=_span()),
        datatype_defs=[record],
        moduletype_defs=[module_type, _type()],
        moduleparameters=_variables("BP"),
        localvariables=_variables("BL"),
        submodules=[_single(), _frame()],
        moduledef=_module_def(),
        modulecode=_module_code(),
        full_range=_span(),
    )
    rebased = rebase_ast(picture, source_text=_TEXT, offset=2)
    assert rebased.sections == []
    assert rebased.full_range == _MAPPED_SPAN
    assert [item.name for item in rebased.datatype_defs] == ["Rec"]
    assert rebased.datatype_defs[0].declaration_span == _MAPPED_SPAN
    assert [item.name for item in rebased.moduletype_defs] == ["Type", "AggType"]
    assert rebased.moduletype_defs[0].declaration_span == _MAPPED_SPAN
    assert [item.name for item in rebased.moduleparameters] == ["BP"]
    assert rebased.moduleparameters[0].declaration_span == _MAPPED_SPAN
    assert [item.name for item in rebased.localvariables] == ["BL"]
    assert [item.header.name for item in rebased.submodules] == ["Single", "Frame"]
    assert rebased.submodules[0].full_range == _MAPPED_SPAN
    assert rebased.moduledef is not None
    assert rebased.moduledef.span == _MAPPED_SPAN
    assert rebased.modulecode is not None
    assert rebased.modulecode.items is not None
    assert [type(item).__name__ for item in rebased.modulecode.items] == ["Sequence", "Equation"]

    mapped = map_ast_spans(picture, lambda span: span)
    assert mapped is not picture
    assert [item.name for item in mapped.datatype_defs] == ["Rec"]
    assert mapped.datatype_defs[0].declaration_span == _span()
    assert mapped.modulecode is not None
    assert mapped.modulecode.items is not None
    assert len(mapped.modulecode.items) == 2


@pytest.mark.parametrize(
    ("factory", "parameter_name", "local_name"),
    [
        (_single, "SP", "SL"),
        (_frame, "FP", "FL"),
        (_type, "TP", "TL"),
    ],
)
def test_aggregate_only_module_containers_rebase_payload(
    factory: Callable[[], m.SingleModule | m.FrameModule | m.ModuleTypeDef],
    parameter_name: str,
    local_name: str,
) -> None:
    container = factory()
    rebased = rebase_ast(container, source_text=_TEXT, offset=2)
    assert rebased is not container
    assert rebased.sections == []
    assert [item.name for item in rebased.moduleparameters] == [parameter_name]
    assert rebased.moduleparameters[0].declaration_span == _MAPPED_SPAN
    assert [item.name for item in rebased.localvariables] == [local_name]
    assert [item.header.name for item in rebased.submodules] == ["Inst"]
    assert rebased.submodules[0].header.declaration_span == _MAPPED_SPAN
    assert rebased.moduledef is not None
    assert rebased.moduledef.span == _MAPPED_SPAN
    assert rebased.modulecode is not None
    assert rebased.modulecode.items is not None
    assert [type(item).__name__ for item in rebased.modulecode.items] == ["Sequence", "Equation"]
    assert container.sections == []
    assert container.moduleparameters[0].declaration_span == _span()


def test_frozen_aggregate_only_container_keeps_payload() -> None:
    single = _single()
    frozen = freeze_ast(single)
    assert isinstance(frozen, m.SingleModule)
    rebased = rebase_ast(frozen, source_text=_TEXT, offset=2)
    assert isinstance(rebased, m.SingleModule)
    assert isinstance(rebased.sections, list)
    assert isinstance(rebased.moduleparameters, list)
    assert [item.name for item in rebased.moduleparameters] == ["SP"]
    assert isinstance(rebased.submodules, list)
    assert rebased.submodules[0].header.name == "Inst"
    assert rebased.submodules[0].full_range == _MAPPED_SPAN
