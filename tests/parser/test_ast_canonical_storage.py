"""Canonical AST storage, slot safety, bounded sharing, and cache behavior."""

from __future__ import annotations

import copy
import dataclasses
import pickle

import pytest

from sattline_parser import parse_source_text, walk
from sattline_parser.ast import (
    BasePicture,
    FrameModule,
    IdentifierSegment,
    IntLiteral,
    LayerInfo,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleSection,
    ModuleTypeDef,
    Sequence,
    SingleModule,
    SourceSpan,
    VarRef,
    VarTail,
)
from sattline_parser.formatting import UnsupportedFormattingError, format_source
from sattline_parser.models.freeze import freeze_ast
from sattline_parser.models.semantics import semantic_fingerprint
from sattline_parser.models.tails import tail_list
from sattline_parser.transformer.sl_transformer import SLTransformer

from .._typing_support import assert_isinstance
from ._parser_core_test_support import _module_header
from .test_ast_characterization import _parsed_source

_SOURCE_WITH_REPEATED_REFERENCES = """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Sharing"
BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Value: integer := 0;
   Other: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Value = Value + Value;
      Other = Value;
ENDDEF (*Sharing*);
"""


def _assert_shared_nodes_without_own_dict(value: object) -> None:
    assert type(value).__dictoffset__ == 0


def test_ast_model_instances_are_slotted_while_literals_keep_metadata_slots() -> None:
    parsed = _parsed_source()
    _assert_shared_nodes_without_own_dict(parsed)
    _assert_shared_nodes_without_own_dict(parsed.header)
    _assert_shared_nodes_without_own_dict(parsed.sections[0])
    _assert_shared_nodes_without_own_dict(parsed.localvariables[0])
    _assert_shared_nodes_without_own_dict(parsed.localvariables[0].declaration_span)
    _assert_shared_nodes_without_own_dict(VarRef("A.B"))
    _assert_shared_nodes_without_own_dict(IdentifierSegment("A", False))

    for cls in (VarRef, BasePicture, ModuleHeader, ModuleCode, ModuleSection, SourceSpan):
        assert isinstance(cls, type)
        assert cls.__dictoffset__ == 0

    integer = IntLiteral(7, SourceSpan(0, 1, 1, 1), False, "7")
    layer = LayerInfo(2, None, False, "2")
    assert isinstance(integer, int)
    assert isinstance(layer, IntLiteral)
    assert integer.span == SourceSpan(0, 1, 1, 1)
    assert layer.written == "2"


def test_frozen_node_lock_is_a_slot_and_slot_safe_before_freezing() -> None:
    picture = _parsed_source()
    picture.header.name = "Renamed"
    assert picture.header.name == "Renamed"
    frozen = freeze_ast(picture)
    assert frozen is picture

    with pytest.raises(dataclasses.FrozenInstanceError):
        picture.header.name = "Again"
    with pytest.raises(dataclasses.FrozenInstanceError):
        del picture.header.name
    with pytest.raises(AttributeError):
        del picture.localvariables


def test_varref_rejects_disagreeing_name_and_segments() -> None:
    agreed = VarRef("Rec.Field", segments=(IdentifierSegment("Rec", False), IdentifierSegment("Field", False)))
    assert agreed.name == "Rec.Field"
    assert agreed != "Rec.Field"
    assert tail_list() == []
    assert agreed.segments == (IdentifierSegment("Rec", False), IdentifierSegment("Field", False))

    with pytest.raises(ValueError, match="disagrees with its segments"):
        VarRef("Rec.Field", segments=(IdentifierSegment("Rec", False),))
    with pytest.raises(ValueError, match="disagrees with its segments"):
        VarRef("Other", segments=(IdentifierSegment("Rec", False),))
    with pytest.raises(ValueError, match="disagrees with its segments"):
        VarRef("X", segments=(IdentifierSegment("", False),))

    derived = VarRef("", segments=(IdentifierSegment("'A.B'", True),))
    assert derived.name == "'A.B'"
    assert derived.segments == (IdentifierSegment("'A.B'", True),)


def test_varref_name_cache_is_private_and_not_serialized_or_dataclass_field() -> None:
    reference = VarRef("A.B")
    assert "name" in [field.name for field in dataclasses.fields(VarRef)]
    assert "_name_cache" not in [field.name for field in dataclasses.fields(VarRef)]
    assert reference.name == "A.B"
    state = reference.__getstate__()
    assert set(state) == {"_segments", "state", "span"}
    restored = pickle.loads(pickle.dumps(reference))
    assert restored == reference
    assert restored.name == "A.B"
    assert copy.deepcopy(reference) == reference


def test_module_code_derived_views_preserve_none_and_empty_distinctions() -> None:
    sequence = Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    empty = ModuleCode()
    assert empty.sequences is None
    assert empty.equationblocks is None

    from_sequence = ModuleCode(items=[sequence])
    assert from_sequence.sequences == [sequence]
    assert from_sequence.equationblocks is None
    assert from_sequence.body is from_sequence.items

    from_empty_aggregates = ModuleCode(sequences=[], equationblocks=[])
    assert from_empty_aggregates.items is None
    assert from_empty_aggregates.sequences == []
    assert from_empty_aggregates.equationblocks == []
    assert from_empty_aggregates.body is None

    frozen = freeze_ast(ModuleCode(items=[sequence]))
    assert isinstance(frozen, ModuleCode)
    assert isinstance(frozen.sequences, tuple)
    assert frozen.sequences is frozen.sequences
    assert "_sequences_cache" not in frozen.__getstate__()


def test_module_header_grouped_tails_are_canonical_and_flat_view_is_derived() -> None:
    parsed = _parsed_source()
    header = parsed.header
    assert header.invoke_coord_tails == [VarTail("in", "PosX")]
    assert header.coordinate_tails[0] == (VarTail("in", "PosX"),)
    header_fields = [field.name for field in dataclasses.fields(ModuleHeader)]
    assert "_invoke_coord_tails_cache" not in header_fields
    assert "invoke_coord_tails" in header_fields
    assert header.__getstate__()["_coordinate_tails"] == header.coordinate_tails
    assert "_ungrouped_tails" in header.__getstate__()

    asserted = ModuleHeader(
        name="Header",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        invoke_coord_tails=[VarTail("in", "Loose")],
        coordinate_tails=((), (), (), (), (VarTail("in", "Other"),)),
    )
    assert asserted.invoke_coord_tails == [VarTail("in", "Loose")]
    assert asserted.coordinate_tails[4] == (VarTail("in", "Other"),)

    frozen = assert_isinstance(freeze_ast(_parsed_source()), BasePicture).header
    assert isinstance(frozen.invoke_coord_tails, tuple)
    assert frozen.invoke_coord_tails is frozen.invoke_coord_tails
    assert "_invoke_coord_tails_cache" not in frozen.__getstate__()
    restored = pickle.loads(pickle.dumps(frozen))
    assert restored == frozen
    assert restored.invoke_coord_tails == frozen.invoke_coord_tails

    ungrouped = ModuleHeader(
        name="Header",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        invoke_coord_tails=[VarTail("in", "Loose")],
    )
    assert ungrouped.coordinate_tails == ()
    assert ungrouped.invoke_coord_tails == [VarTail("in", "Loose")]
    frozen_ungrouped = freeze_ast(ungrouped)
    assert isinstance(frozen_ungrouped, ModuleHeader)
    assert frozen_ungrouped.invoke_coord_tails == (VarTail("in", "Loose"),)

    picture = _parsed_source(
        """"Syntax version 2.23"
"Original file date: ---"
"Program date: ---, name: Ungrouped"
BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    )
    picture.header.invoke_coord_tails = [VarTail("in", "Loose")]
    picture.header.coordinate_tails = ((), (), (), (), ())
    with pytest.raises(UnsupportedFormattingError, match="coordinate tails"):
        format_source(assert_isinstance(freeze_ast(picture), BasePicture))


def test_module_container_sections_are_canonical_and_aggregate_views_derive() -> None:
    parsed = _parsed_source()
    field_names = [field.name for field in dataclasses.fields(BasePicture)]
    assert field_names == [
        "header",
        "name",
        "program_name",
        "header_info",
        "position",
        "datatype_defs",
        "moduletype_defs",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "origin_file",
        "origin_lib",
        "trailing_comments",
        "datecode",
        "is_frame_module",
        "sections",
        "full_range",
    ]
    assert "_sections" not in field_names
    assert parsed.sections == parsed.__getstate__()["_sections"]
    assert parsed.__getstate__()["_aggregate_state"] is None

    mutable_view = parsed.localvariables
    assert mutable_view is not parsed.localvariables
    section = next(section for section in parsed.sections if section.kind == "localvariables")
    original_count = len(parsed.localvariables)
    section.variables.append(dataclasses.replace(parsed.localvariables[0]))
    assert len(parsed.localvariables) == original_count + 1
    assert parsed.localvariables[-1] == parsed.localvariables[0]

    frozen = freeze_ast(_parsed_source())
    assert isinstance(frozen, BasePicture)
    assert isinstance(frozen.localvariables, tuple)
    assert frozen.localvariables is frozen.localvariables
    assert "_aggregate_cache" not in frozen.__getstate__()
    assert frozen == freeze_ast(_parsed_source())
    assert semantic_fingerprint(frozen) == semantic_fingerprint(_parsed_source())
    restored = pickle.loads(pickle.dumps(frozen))
    assert restored == frozen
    assert copy.deepcopy(frozen) == frozen


def test_module_container_aggregate_only_construction_stays_explicit() -> None:
    manual = BasePicture(header=_module_header("Manual"))
    assert manual.sections == []
    assert manual.localvariables is manual.localvariables
    manual.localvariables = [dataclasses.replace(_parsed_source().localvariables[0])]
    assert manual.localvariables[0].name == "A"
    manual.moduleparameters = [dataclasses.replace(manual.localvariables[0], name="P")]
    manual.moduleparameters.append(dataclasses.replace(manual.moduleparameters[0], name="Q"))
    assert [variable.name for variable in manual.moduleparameters] == ["P", "Q"]
    assert manual.sections == []

    replaced = dataclasses.replace(_parsed_source(), localvariables=[])
    assert replaced.localvariables == []
    assert replaced.sections == _parsed_source().sections
    assert replaced.sections[0] == _parsed_source().sections[0]


def test_canonical_properties_reject_deletion_and_sections_setter_switches_mode() -> None:
    manual = BasePicture(header=_module_header("Manual"))
    for name in (
        "sections",
        "datatype_defs",
        "moduletype_defs",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
    ):
        with pytest.raises(AttributeError):
            delattr(manual, name)

    section = ModuleSection(kind="localvariables", variables=[])
    manual.sections = [section]
    assert manual.sections == [section]
    assert manual.localvariables == []

    code = ModuleCode()
    for name in ("sequences", "equationblocks"):
        with pytest.raises(AttributeError):
            delattr(code, name)

    header = ModuleHeader(name="Header")
    for name in ("invoke_coord_tails", "coordinate_tails"):
        with pytest.raises(AttributeError):
            delattr(header, name)


def test_every_module_container_handles_explicit_aggregate_overrides_with_sections() -> None:
    section = ModuleSection(kind="localvariables", variables=[])
    variable = dataclasses.replace(_parsed_source().localvariables[0])
    matching_sections = [
        SingleModule(header=_module_header("S"), localvariables=[], sections=[section]),
        FrameModule(header=_module_header("F"), localvariables=[], sections=[section]),
        ModuleTypeDef(name="T", localvariables=[], sections=[section]),
        BasePicture(header=_module_header("B"), localvariables=[], sections=[section]),
    ]
    for node in matching_sections:
        assert node.localvariables == []
        assert node.sections == [section]

    overridden_sections = [
        SingleModule(header=_module_header("S"), localvariables=[variable], sections=[section]),
        FrameModule(header=_module_header("F"), localvariables=[variable], sections=[section]),
        ModuleTypeDef(name="T", localvariables=[variable], sections=[section]),
        BasePicture(header=_module_header("B"), localvariables=[variable], sections=[section]),
    ]
    for node in overridden_sections:
        assert node.localvariables == [variable]
        assert node.sections == [section]


def test_a_reused_transformer_resets_its_sharing_window_between_transforms() -> None:

    transformer = SLTransformer()
    first = parse_source_text(_SOURCE_WITH_REPEATED_REFERENCES, transformer=transformer, log_failures=False)
    second = parse_source_text(_SOURCE_WITH_REPEATED_REFERENCES, transformer=transformer, log_failures=False)
    first_span = next(
        event.node.span
        for event in walk(first)
        if isinstance(event.node, ModuleSection) and event.node.moduledef is not None
    )
    second_span = next(
        event.node.span
        for event in walk(second)
        if isinstance(event.node, ModuleSection) and event.node.moduledef is not None
    )
    assert first_span is not None
    assert first_span == second_span
    assert first_span is not second_span


def test_parser_shares_immutable_spans_and_segments_within_one_parse_only() -> None:
    first = parse_source_text(_SOURCE_WITH_REPEATED_REFERENCES, log_failures=False)
    second = parse_source_text(_SOURCE_WITH_REPEATED_REFERENCES, log_failures=False)

    module_section = next(
        event.node
        for event in walk(first)
        if isinstance(event.node, ModuleSection) and event.node.moduledef is not None
    )
    assert isinstance(module_section, ModuleSection)
    module_def = module_section.moduledef
    assert isinstance(module_def, ModuleDef)
    assert module_section.span is module_def.span
    assert module_section.span is not None
    second_module_section = next(
        event.node
        for event in walk(second)
        if isinstance(event.node, ModuleSection) and event.node.moduledef is not None
    )
    assert isinstance(second_module_section, ModuleSection)
    assert module_section.span is not second_module_section.span

    refs = [event.node for event in walk(first) if isinstance(event.node, VarRef)]
    return_segments = [segment for ref in refs for segment in ref.segments if segment.spelling == "Value"]
    assert len(return_segments) >= 2
    assert len({id(segment) for segment in return_segments}) == 1
    second_segments = [
        segment
        for event in walk(second)
        if isinstance(event.node, VarRef)
        for segment in event.node.segments
        if segment.spelling == "Value"
    ]
    assert second_segments
    assert second_segments[0] is not return_segments[0]

    first_span = module_section.span
    second_span = second_module_section.span
    assert first_span == second_span
    assert first_span is not second_span
