"""Focused branch coverage for Wave 2 formatter, transformer, and validation paths."""

from __future__ import annotations

from importlib import import_module

import pytest
from lark import Token, Tree

from sattline_parser.ast import (
    BasePicture,
    ClippingClause,
    DataType,
    Equation,
    FrameModule,
    IdentifierSegment,
    MappingSource,
    ModuleArguments,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Sequence,
    SingleModule,
    Variable,
    VarRef,
    parse_identifier_segments,
)
from sattline_parser.formatting import UnsupportedFormattingError, format_expr, format_source
from sattline_parser.grammar import constants as const
from sattline_parser.models.walk import iter_child_nodes
from sattline_parser.names import fold_identifier
from sattline_parser.transformer._module_assembly_mixin import (
    _declarations_kind,
    _iter_section_entries,
    _section_from_tree,
)
from sattline_parser.transformer._module_shared import (
    InterimCoords,
    LayoutPayload,
    ModuleHeaderLayout,
    QuotedDescription,
)
from sattline_parser.transformer._sfc_mixin import _apply_layout, _tree_layout
from sattline_parser.validation.diagnostics import Diagnostic
from sattline_parser.validation.parameter_mappings import check_parameter_mappings
from sattline_parser.validation.symbols import build_scope, resolve_var_chain
from sattline_parser.validation.transfers import check_parameter_transfers
from sattline_parser.validation.type_graph import TypeGraph

from .._typing_support import invalid_value
from ._parser_core_test_support import _meta, _ModulesHarness, _SFCHarness


def _header(name: str, *, layout: bool = True) -> ModuleHeader:
    return ModuleHeader(
        name=name,
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0) if layout else None,
    )


def _manual_picture(
    *,
    datatype_defs: list[DataType] | None = None,
    moduletype_defs: list[ModuleTypeDef] | None = None,
    moduleparameters: list[Variable] | None = None,
    localvariables: list[Variable] | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    moduledef: ModuleDef | None = None,
    modulecode: ModuleCode | None = None,
    sections: list[ModuleSection] | None = None,
    header: ModuleHeader | None = None,
) -> BasePicture:
    return BasePicture(
        header=header or _header("BasePicture", layout=False),
        datatype_defs=datatype_defs or [],
        moduletype_defs=moduletype_defs or [],
        moduleparameters=moduleparameters or [],
        localvariables=localvariables or [],
        submodules=submodules or [],
        moduledef=moduledef,
        modulecode=modulecode,
        sections=sections or [],
    )


def _datatype(name: str) -> DataType:
    return DataType(name=name, description=None, datecode=None)


def _moduletype(name: str) -> ModuleTypeDef:
    return ModuleTypeDef(name=name)


def _var(name: str, datatype: str) -> Variable:
    return Variable(name=name, datatype=datatype)


def _record(name: str, *fields: Variable) -> DataType:
    return DataType(name=name, description=None, datecode=None, var_list=list(fields))


def _mapping(
    target: str,
    *,
    source: str | None = None,
    literal: int | str | None = None,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE if source else MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(source) if source else None,
        source_literal=literal,
    )


def test_formatter_quotes_identifier_segment_and_varref_derives_name_from_segments() -> None:
    ref = VarRef("", segments=(IdentifierSegment("A.B", True),))
    assert ref.name == "A.B"
    assert format_expr(ref) == "'A.B'"

    named = VarRef(
        "",
        segments=(IdentifierSegment("Rec", False), IdentifierSegment("Field", False)),
    )
    assert named.name == "Rec.Field"
    assert format_expr(named) == "Rec.Field"


def test_identifier_segment_content_folded_and_apostrophe_splitting() -> None:
    quoted = IdentifierSegment("'A.B'", True)
    assert quoted.content == "A.B"
    assert IdentifierSegment("A.B", True).content == "A.B"
    assert IdentifierSegment("'a.b'", True).folded == "'A.B'"
    assert parse_identifier_segments("Pump'A.X") == (
        IdentifierSegment("Pump'A", False),
        IdentifierSegment("X", False),
    )


def test_formatter_fallback_body_writes_every_flattened_field_without_sections() -> None:
    moduletype = ModuleTypeDef(
        name="MT",
        moduleparameters=[_var("MTP", "integer")],
        localvariables=[_var("MTL", "integer")],
        submodules=[
            ModuleTypeInstance(header=_header("LeafInst"), moduletype_name="Leaf"),
        ],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(),
    )
    moduletype_without_code = ModuleTypeDef(name="MTNoCode", moduledef=ModuleDef())
    child = SingleModule(
        header=_header("Child"),
        moduleparameters=[_var("P", "integer")],
        localvariables=[_var("L", "integer")],
        submodules=[
            ModuleTypeInstance(header=_header("NestedInst"), moduletype_name="Leaf"),
            SingleModule(header=_header("NestedSingle"), moduledef=ModuleDef()),
        ],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(),
    )
    frame = FrameModule(header=_header("Frame"), moduledef=ModuleDef())
    picture = _manual_picture(
        datatype_defs=[_datatype("Rec")],
        moduletype_defs=[moduletype, moduletype_without_code],
        moduleparameters=[_var("TopP", "integer")],
        localvariables=[_var("TopL", "integer")],
        submodules=[child, frame],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(),
    )

    text = format_source(picture)

    assert "TYPEDEFINITIONS" in text
    assert "Rec = RECORD" in text
    assert "MT = MODULEDEFINITION" in text
    assert "MTNoCode = MODULEDEFINITION" in text
    assert "SUBMODULES" in text
    assert "Child Invocation" in text
    assert "NestedSingle Invocation" in text
    assert "Frame Invocation" in text
    assert "MODULEPARAMETERS" in text
    assert "LOCALVARIABLES" in text
    assert "TopP" in text
    assert "TopL" in text
    assert "ModuleDef" in text
    assert "ModuleCode" in text


def test_formatter_section_without_modulecode_and_without_moduledef_payload() -> None:
    picture = _manual_picture(
        sections=[
            ModuleSection(kind="moduledef"),
            ModuleSection(kind="modulecode"),
        ]
    )

    text = format_source(picture)

    assert "ModuleCode" in text
    assert "ModuleDef\n" not in text


def test_formatter_unknown_module_section_kind_raises() -> None:
    picture = _manual_picture(sections=[ModuleSection(kind=invalid_value("not-a-section"))])

    with pytest.raises(UnsupportedFormattingError, match="module body section kind"):
        format_source(picture)


def test_formatter_manual_bare_duration_and_time_fallbacks() -> None:
    picture = _manual_picture(
        localvariables=[
            Variable(name="D", datatype="duration", init_value=None, init_is_duration=True),
            Variable(name="T", datatype="time", init_value={"Time_Value": None}),
        ]
    )

    text = format_source(picture)

    assert "D: duration := Duration_Value;" in text
    assert "T: time := Time_Value;" in text


def test_formatter_header_without_layout_but_with_arguments_raises() -> None:
    picture = _manual_picture(
        header=ModuleHeader(
            name="Unit",
            invoke_coord=None,
            arguments=ModuleArguments(layer=1),
        )
    )

    with pytest.raises(UnsupportedFormattingError, match="invocation layout"):
        format_source(picture)


def test_formatter_layout_half_pair_raises_for_sequence_and_equation() -> None:
    sequence_picture = _manual_picture(
        modulecode=ModuleCode(
            sequences=[
                Sequence(
                    name="S",
                    type="SEQUENCE",
                    position=(0.0, 0.0),
                    size=None,
                )
            ]
        )
    )
    equation_picture = _manual_picture(
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E",
                    position=None,
                    size=(1.0, 1.0),
                    code=[],
                )
            ]
        )
    )

    with pytest.raises(UnsupportedFormattingError, match="only one of position and size"):
        format_source(sequence_picture)
    with pytest.raises(UnsupportedFormattingError, match="only one of position and size"):
        format_source(equation_picture)


def test_formatter_sequence_flags_fallback_when_seq_options_empty() -> None:
    picture = _manual_picture(
        modulecode=ModuleCode(
            sequences=[
                Sequence(
                    name="S",
                    type="SEQUENCE",
                    seq_options=(),
                    seqcontrol=True,
                    seqtimer=True,
                )
            ]
        )
    )

    text = format_source(picture)

    assert "(SEQCONTROL, SEQTIMER)" in text


def test_walk_emits_sections_fallback_when_aggregate_fields_are_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = _manual_picture(sections=[ModuleSection(kind="modulecode", modulecode=ModuleCode())])
    empty_aggregate_fields: frozenset[str] = frozenset()
    walk_module = import_module("sattline_parser.models.walk")
    monkeypatch.setattr(walk_module, "MODULE_AGGREGATE_FIELDS", empty_aggregate_fields)

    children = list(iter_child_nodes(picture))

    assert any(relation == "sections[0]" for relation, _child in children)


def test_iter_section_entries_descends_nested_item_lists() -> None:
    module_def = ModuleDef()
    module_code = ModuleCode()

    assert list(_iter_section_entries([[module_def, [module_code]]])) == [module_def, module_code]


def test_section_from_tree_reads_definitions_and_returns_none_for_empty_lists() -> None:
    record = _datatype("Rec")
    moduletype = _moduletype("MT")
    record_section = _section_from_tree(Tree[object](const.TREE_TAG_DATATYPE_LIST, [record]))
    moduletype_section = _section_from_tree(Tree[object](const.TREE_TAG_MODULETYPE_LIST, [moduletype]))

    assert isinstance(record_section, ModuleSection)
    assert record_section.kind == "definitions"
    assert record_section.definitions_kind == "record"
    assert record_section.declarations == [record]
    assert isinstance(moduletype_section, ModuleSection)
    assert moduletype_section.kind == "definitions"
    assert moduletype_section.definitions_kind == "moduletype"
    assert moduletype_section.declarations == [moduletype]
    assert _section_from_tree(Tree(const.TREE_TAG_DATATYPE_LIST, [])) is None
    assert _section_from_tree(Tree(const.TREE_TAG_MODULETYPE_LIST, [])) is None


def test_module_section_skips_tokens_and_rejects_unexpected_shapes() -> None:
    mixin = _ModulesHarness()
    meta = _meta(line=1, column=1)

    with pytest.raises(ValueError, match="module_section unexpected item shape"):
        mixin.module_section(meta, [])
    with pytest.raises(ValueError, match="module_section unexpected item shape"):
        mixin.module_section(meta, [Token("JUNK", "ignored")])
    with pytest.raises(ValueError, match="module_section unexpected item shape"):
        mixin.module_section(meta, ["plain"])
    with pytest.raises(ValueError, match="module_section unexpected item shape"):
        mixin.module_section(meta, [Tree[object]("unknown_section", [])])


def test_sections_from_items_flushes_pending_declarations_before_sections() -> None:
    mixin = _ModulesHarness()
    record = _datatype("Rec")
    moduletype = _moduletype("MT")
    existing = ModuleSection(kind="modulecode", modulecode=ModuleCode())
    local_tree = Tree[object](const.GRAMMAR_VALUE_LOCALVARIABLES, [])

    sections = mixin._sections_from_items(
        [
            record,
            existing,
            moduletype,
            ModuleDef(),
            record,
            ModuleCode(),
            moduletype,
            local_tree,
        ]
    )

    assert [section.kind for section in sections] == [
        "definitions",
        "modulecode",
        "definitions",
        "moduledef",
        "definitions",
        "modulecode",
        "definitions",
        "localvariables",
    ]


def test_aggregate_sections_merges_modulecode_sections_and_ignores_none() -> None:
    sequence = Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0))
    equation = Equation(name="E")
    picture = BasePicture(
        header=_header("Root"),
        sections=[
            ModuleSection(kind="modulecode", modulecode=None),
            ModuleSection(
                kind="modulecode",
                modulecode=ModuleCode(sequences=[sequence], equationblocks=[equation]),
            ),
            ModuleSection(kind=invalid_value("unknown")),
        ],
    )

    assert picture.modulecode is not None
    assert picture.modulecode.sequences == [sequence]
    assert picture.modulecode.equationblocks == [equation]


def test_moduletype_and_datatype_tree_collectors_ignore_unknown_items() -> None:
    mixin = _ModulesHarness()
    moduletype = _moduletype("MT")
    record = _datatype("Rec")

    moduletypes = mixin.moduletype_definitions(["ignored", moduletype])
    records = mixin.datatype_typedefinitions(["ignored", record])

    assert moduletypes.children == [moduletype]
    assert records.children == [record]


def test_module_header_layout_handles_missing_coords_and_invalid_coords() -> None:
    mixin = _ModulesHarness()

    assert mixin.module_header_layout([object()]).coords is None

    no_layout = mixin.module_header(
        _meta(line=2, column=1),
        ["Header", ModuleHeaderLayout(coords=None, arguments=ModuleArguments())],
    )
    assert no_layout.invoke_coord is None

    bad_layout = mixin.module_header(
        _meta(line=3, column=1),
        [
            "Header",
            ModuleHeaderLayout(
                coords=InterimCoords(coords=(1.0, 2.0)),
                arguments=ModuleArguments(),
            ),
        ],
    )
    assert bad_layout.invoke_coord is None


def test_sfc_tree_layout_handles_non_coord_children_and_wrong_counts() -> None:
    valid = Tree("layout", [object(), (0.0, 0.0), "skip", (1.0, 2.0)])
    assert _tree_layout(valid) == ((0.0, 0.0), (1.0, 2.0))
    assert _tree_layout(Tree("layout", [object()])) is None
    assert _tree_layout(Tree("layout", [(0.0, 0.0), (1.0, 1.0), (2.0, 2.0)])) is None


def test_sfc_apply_layout_handles_tree_layout_valid_and_invalid() -> None:
    valid = Tree("layout", [(0.0, 0.0), (1.0, 1.0)])
    assert _apply_layout(None, None, valid) == ((0.0, 0.0), (1.0, 1.0))
    assert _apply_layout((2.0, 2.0), (3.0, 3.0), Tree("layout", [object()])) == (
        (2.0, 2.0),
        (3.0, 3.0),
    )
    assert _apply_layout(None, None, object()) is None
    assert _apply_layout(None, None, LayoutPayload((0.0, 0.0), (1.0, 1.0))) == (
        (0.0, 0.0),
        (1.0, 1.0),
    )


def test_sfc_quoted_description_skips_tokens_and_rejects_invalid() -> None:
    mixin = _SFCHarness()

    assert mixin.quoted_description([object(), "text"]) == QuotedDescription("text")
    assert mixin.quoted_description([Token("STRING", '"ignored"'), "text"]) == QuotedDescription("text")
    with pytest.raises(ValueError, match="quoted_description expected a STRING"):
        mixin.quoted_description([Token("STRING", '"ignored"')])


def test_sfc_layout_skips_non_coords_and_requires_a_pair() -> None:
    mixin = _SFCHarness()

    assert mixin.layout([object(), (0.0, 0.0), (1.0, 1.0), (2.0, 2.0)]) == LayoutPayload(
        position=(0.0, 0.0), size=(1.0, 1.0)
    )
    with pytest.raises(ValueError, match="layout expected codeblock_coord and objsizedef"):
        mixin.layout([object(), (0.0, 0.0)])


def test_parameter_mapping_dotted_target_paths_on_scalar_record_and_opaque() -> None:
    graph = TypeGraph.from_datatypes([_record("Outer", _var("Count", "integer"))])
    expected = {
        fold_identifier("ScalarP"): _var("ScalarP", "integer"),
        fold_identifier("RecordP"): _var("RecordP", "Outer"),
        fold_identifier("OpaqueP"): _var("OpaqueP", "ExternalRecord"),
    }
    errors: list[Diagnostic] = []

    check_parameter_mappings(
        [
            _mapping("ScalarP.Field"),
            _mapping("RecordP.Missing"),
            _mapping("OpaqueP.Missing"),
        ],
        expected,
        build_scope(None, []),
        graph,
        errors,
    )

    assert [error.code.value for error in errors] == ["SL-V048", "SL-V048"]
    assert "non-record" in errors[0].message
    assert "resolved definition" in errors[1].message


def test_resolve_var_chain_returns_empty_without_segments() -> None:
    scope = build_scope(None, [_var("X", "integer")])
    empty_segment = VarRef("", segments=(IdentifierSegment("", False),))

    assert resolve_var_chain(VarRef(""), scope, {}) == ()
    assert resolve_var_chain(empty_segment, scope, {}) == ()


def test_parameter_transfer_skips_unresolved_target_field() -> None:
    graph = TypeGraph.from_datatypes([_record("Outer", _var("Count", "integer"))])
    errors: list[Diagnostic] = []

    check_parameter_transfers(
        [
            _mapping("Rec.Missing", source="Source"),
            _mapping("Scalar.Field", source="Source"),
        ],
        [_var("Rec", "Outer"), _var("Scalar", "integer")],
        "Submodule Child",
        build_scope(None, [_var("Source", "integer")]),
        {},
        graph,
        errors,
    )

    assert errors == []


def test_formatter_converts_integer_coordinate_value() -> None:
    clipping = ClippingClause(bounds=((0, 0), (1, 1)))
    text = format_source(
        _manual_picture(sections=[ModuleSection(kind="moduledef", moduledef=ModuleDef(clipping=clipping))])
    )

    assert "ClippingBounds = ( 0.0 , 0.0 ) ( 1.0 , 1.0 )" in text


def test_typedefinitions_section_skips_non_tree_and_unknown_tree_items() -> None:
    assert _declarations_kind([]) is None
    mixin = _ModulesHarness()
    section = mixin.typedefinitions_section(
        _meta(line=1, column=1),
        [object(), Tree[object]("unknown_typedefinitions", [])],
    )

    assert section.kind == "definitions"
    assert section.definitions_kind is None
    assert section.declarations == []
