"""Tests for the compact AST cache codec and its signed cache envelope."""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from fractions import Fraction
from pathlib import Path
from typing import TypeGuard

import pytest

from sattline_parser import parse_source_file, parse_source_text
from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.formatting.source import format_source
from sattline_parser.models import ast_model as m
from sattline_parser.models import clauses as c
from sattline_parser.models import expressions as e
from sattline_parser.models import identifiers as ident
from sattline_parser.models import tails as t
from sattline_parser.models.freeze import FrozenMapping, copy_frozen_ast, freeze_ast
from sattline_parser.models.header import HeaderInfo
from sattline_parser.models.semantics import semantic_fingerprint
from sattline_parser.models.walk import iter_literal_leaves, walk
from sattline_parser.project import FILE_AST_CACHE_VERSION, FileASTCache
from sattline_parser.project import ast_cache as ast_cache_module
from sattline_parser.project import ast_codec as codec
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.ast_cache import _CACHE_MAGIC, _HMAC_KEY_NAME
from sattline_parser.project.ast_codec import AstCodecError, decode_payload, encode_payload
from sattline_parser.project.source_proof import source_snapshot

from .._typing_support import assert_isinstance, invalid_value

_AC_PATH = "sattline_parser.project.ast_cache"

_MINIMAL_SOURCE = """"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: MinimalProgram"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   A: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""

_OLD_PICKLE_MAGIC = b"SATTLINE-PARSER-PICKLE-V2\n"


def _payload(value: object, *, version: int = FILE_AST_CACHE_VERSION) -> bytes:
    return encode_payload(version, value)


def _is_object_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _is_object_dict(value: object) -> TypeGuard[dict[object, object]]:
    return isinstance(value, dict)


def _is_frozen_mapping(value: object) -> TypeGuard[FrozenMapping[object, object]]:
    return isinstance(value, FrozenMapping)


def _roundtrip(value: object) -> object:
    return decode_payload(_payload(value), expected_version=FILE_AST_CACHE_VERSION)


def _message(body: bytes) -> bytes:
    out = bytearray(codec.AST_CODEC_MAGIC)
    out.append(codec.AST_CODEC_VERSION)
    codec._write_uvarint(out, FILE_AST_CACHE_VERSION)
    out.extend(body)
    return bytes(out)


def _cache_path(tmp_path: Path) -> Path:
    path = tmp_path / "Prog.s"
    path.write_bytes(_MINIMAL_SOURCE.encode("utf-8"))
    return path


def _picture(path: Path) -> m.BasePicture:
    return parse_source_file(path, log_failures=False)


def _old_envelope(header: bytes, payload: bytes, key: bytes) -> bytes:
    header_signature = hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
    payload_signature = hmac.new(key, header + b"\n" + payload, hashlib.sha256).hexdigest().encode("ascii")
    return (
        _OLD_PICKLE_MAGIC
        + header_signature
        + b"\n"
        + payload_signature
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + payload
    )


def test_round_trips_primitives_containers_and_enums() -> None:
    values: list[object] = [
        None,
        True,
        False,
        0,
        31,
        32,
        -1,
        -(1 << 63),
        (1 << 63) - 1,
        0.0,
        -0.0,
        1.5,
        float("inf"),
        "",
        "hello",
        "é",
        b"",
        b"\x00\xff",
        [],
        (),
        [1, "a", None],
        (1, (2, 3)),
        {},
        {"a": 1, "b": [True]},
        FrozenMapping({"coords": (1.0, 2.0), "body": (), "empty": None}),
        m.ScalarDatatype.INTEGER,
        m.MappingSource.VALUE,
    ]
    for value in values:
        restored = _roundtrip(value)
        assert type(restored) is type(value)
        assert restored == value
        assert isinstance(restored, type(value))


def test_profile_decode_reports_model_and_leaf_classes() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    segment = ident.IdentifierSegment("Rec", False)
    literal = m.IntLiteral(3, span, True, "3")
    layer_info = m.LayerInfo(2, span, False, "2")
    float_literal = m.FloatLiteral(1.5, span, True, "1.5")
    ref = e.VarRef(
        "Rec.Field",
        span=span,
        segments=(segment, ident.IdentifierSegment("Field", False)),
    )
    payload = _payload(
        [
            "hello",
            "world",
            ref,
            literal,
            layer_info,
            float_literal,
            {"a": 1, "b": [True]},
            FrozenMapping({"k": (1.0, 2.0)}),
        ]
    )
    profile = codec.profile_decode_payloads(
        [payload],
        expected_version=FILE_AST_CACHE_VERSION,
        validate=True,
        repeats=2,
    )
    costs = {cost.name: cost for cost in profile.classes}
    assert profile.total_seconds > 0.0
    assert costs["list"].count == 2
    assert costs["tuple"].count == 2
    assert costs["dict"].count == 1
    assert costs["FrozenMapping"].count == 1
    assert costs["VarRef"].count == 1
    assert costs["SourceSpan"].count == 1
    assert costs["IdentifierSegment"].count == 2
    assert costs["IntLiteral"].count == 1
    assert costs["FloatLiteral"].count == 1
    assert costs["LayerInfo"].count == 1
    assert costs["str"].count == 5
    assert all(cost.exclusive_seconds >= 0.0 for cost in profile.classes)


def test_profile_decode_delegates_other_threads_while_profiler_installed() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    segment = ident.IdentifierSegment("Rec", False)
    literal = m.IntLiteral(3, span, True, "3")
    layer_info = m.LayerInfo(2, span, False, "2")
    float_literal = m.FloatLiteral(1.5, span, True, "1.5")
    ref = e.VarRef(
        "Rec.Field",
        span=span,
        segments=(segment, ident.IdentifierSegment("Field", False)),
    )
    payload = _payload(
        [
            "text",
            {"a": [1, 2]},
            FrozenMapping({"k": (1.0, 2.0)}),
            ref,
            literal,
            layer_info,
            float_literal,
            m.ScalarDatatype.INTEGER,
        ]
    )
    collector = codec._DecodeProfileCollector()
    profiler = codec._DecodeProfiler(collector)
    profiler.install()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            restored = pool.submit(
                decode_payload,
                payload,
                expected_version=FILE_AST_CACHE_VERSION,
            ).result()
    finally:
        profiler.restore()
    assert isinstance(restored, list)
    assert collector.counts == {}


def test_profile_decode_validates_repeats_and_restores_decoder_after_errors() -> None:
    payload = _payload("ok")
    with pytest.raises(ValueError, match="repeats"):
        codec.profile_decode_payloads([payload], expected_version=FILE_AST_CACHE_VERSION, repeats=0)
    empty = codec.profile_decode_payloads((), expected_version=FILE_AST_CACHE_VERSION)
    assert empty.total_seconds == 0.0
    assert empty.classes == ()
    with pytest.raises(AstCodecError):
        codec.profile_decode_payloads([b"bad"], expected_version=FILE_AST_CACHE_VERSION)
    assert decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION) == "ok"


def test_round_trips_every_registered_model_class() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    layer = m.IntLiteral(7, span, True, "999999999999")
    layer_info = m.LayerInfo(2, span, False, "2")
    real = m.FloatLiteral(1.5, span, True, "1.5000000000000000000001")
    segment = ident.IdentifierSegment("Rec", False)
    ref = e.VarRef("Rec.Field", span=span, segments=(segment, ident.IdentifierSegment("Field", False)))
    var = m.Variable(
        name="A",
        datatype=m.ScalarDatatype.INTEGER,
        init_value=layer,
        declaration_span=span,
        attribute_order=("const",),
    )
    record = m.DataType(
        name="Rec",
        description="d",
        datecode=1,
        var_list=[var],
        declaration_span=span,
        trailing_comments=[e.CodeComment("(*c*)", span)],
    )
    header = m.ModuleHeader(
        name="H",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        declaration_span=span,
        arguments=c.ModuleArguments(
            layer=1,
            enable=c.EnableClause(True, t.VarTail("in", "E", span), span),
            module_in_view=c.ModuleInViewClause(False, None, span),
            zoom_limits=c.ZoomLimits(0.5, 2.0, span),
            zoomable=True,
            markers=(c.ModuleMarker("SymbolModule", span),),
            assigns=(c.AssignClause("X", layer, None, span),),
            span=span,
        ),
        invoke_coord_tails=[t.VarTail("in", "Pos", span)],
        groupconn=ref,
        groupconn_global=True,
        description_comments=[e.CodeComment("(*h*)", span)],
        coordinate_tails=((), (), (), (), (t.VarTail("out", "Q", span),)),
        coordinate_clippings=(
            (c.NestedClipping((c.NestedClippingValue(1.0, t.VarTail("in", "N", span)),)),),
            (),
            (),
            (),
            (),
        ),
    )
    section = m.ModuleSection(
        kind="localvariables",
        variables=[var],
        span=span,
    )
    container = m.BasePicture(
        header=header,
        name="BasePicture",
        program_name="P",
        header_info=HeaderInfo("s", "o", "p", e.CodeComment("(*hi*)", span)),
        position=(0.0, 0.0, 0.0, 1.0, 1.0),
        origin_file="f.s",
        origin_lib="lib",
        trailing_comments=[e.CodeComment("(*t*)", span)],
        datecode=2,
        is_frame_module=False,
        sections=[section],
        localvariables=[var],
    )
    values: list[object] = [
        span,
        layer,
        layer_info,
        real,
        segment,
        ref,
        var,
        record,
        header,
        section,
        container,
        m.Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[]),
        m.Equation(name="E", code=[], kind="equations"),
        m.ModuleDef(
            clipping=c.ClippingClause(
                bounds=((0.0, 0.0), (1.0, 1.0)),
                tails=(t.VarTail("in", "C", span),),
                span=span,
                corner_tails=((t.VarTail("in", "C", span),), ()),
                corner_clippings=((c.NestedClipping((c.NestedClippingValue(1.0),)),), ()),
            ),
            zoom_limits=(0.5, 2.0),
            layer_limit=2.0,
            grid=0.1,
            zoomable=True,
            graph_objects=[
                m.GraphObject(
                    type="PolygonObject",
                    properties={
                        "coords": (0.0, 0.0),
                        "points": [
                            c.PolygonPoint(
                                1.0,
                                2.0,
                                (t.VarTail("in", "X", span),),
                                (),
                                (c.NestedClipping((c.NestedClippingValue(1.0, None),)),),
                                (),
                                span,
                            )
                        ],
                        "colours": [
                            c.ColourSpec(
                                "outline",
                                c.TailedClause("Width_", layer, t.VarTail("in", "W", span), span),
                                (c.TailedClause("Colour0", 1, None, span),),
                                c.TailedClause("Style", "solid", None, span),
                                span,
                            )
                        ],
                        "alignments": [c.Alignment("left", span)],
                        "width": c.TailedClause("Width_", 1, None, span),
                        "value_fraction": c.TailedClause("ValueFraction", 1, None, span),
                        "format_string": c.TailedClause("Format_String_", "x", None, span),
                        "layer": 1,
                        "enable": True,
                        "enable_tail": t.LitStringTail("LitString", "Name", span),
                    },
                    span=span,
                )
            ],
            interact_objects=[
                m.InteractObject(
                    type="ComBut_",
                    properties={
                        "procedure": c.ProcedureCall("Proc", (t.VarTail("in", "P", span),), span),
                        "assigns": [c.AssignClause("A", layer, None, span)],
                        "enables": [c.EnableClause(True, None, span)],
                        "flags": [c.FlagClause("F", None, span)],
                        "colours": [],
                        "body": [
                            c.Alignment("center", span),
                            c.ScaleSelector("abs", span),
                            c.PickButton("pick", ref, span),
                            e.CodeComment("(*b*)", span),
                        ],
                        "coords": [(0.0, 0.0)],
                        "layers": [1],
                    },
                    span=span,
                )
            ],
            span=span,
        ),
        m.ModuleTypeInstance(
            header=header,
            moduletype_name="Child",
            parametermappings=[
                m.ParameterMapping(
                    target=ref,
                    source_type=m.MappingSource.VARIABLE,
                    is_duration=False,
                    is_source_global=True,
                    source=ref,
                    source_literal=layer,
                    span=span,
                )
            ],
        ),
        m.ModuleCode(
            items=[
                m.Sequence(name="S", type="SEQUENCE", code=[], seq_options=("seqcontrol",)),
                m.Equation(code=[e.Assignment(ref, layer, span)], kind="equations"),
            ],
            sequences=[],
            equationblocks=[],
        ),
        m.SFCStep(
            kind="step",
            name="S",
            code=m.SFCCodeBlocks(
                enter=[e.Assignment(ref, layer, span)],
                active=[e.CodeComment("(*a*)", span)],
                exit=[],
            ),
            fork=m.SFCFork(("T1", "T2"), True),
            span=span,
        ),
        m.SFCTransition(
            name="T",
            condition=e.BoolOp(
                "OR", (e.NotOp(e.Compare(ref, "==", layer, span), span), e.FuncCall("F", (layer,), span)), span
            ),
            fork=None,
            span=span,
        ),
        m.SFCSubsequence(name="Sub", body=[], kind="substep", span=span),
        m.SFCTransitionSub(name="TS", body=[], span=span),
        m.SFCAlternative(branches=[[], []], span=span),
        m.SFCParallel(branches=[[], []], span=span),
        m.FuncCallStmt(e.FuncCall("F", (), span), span),
        m.IfStmt(((e.BoolOp("AND", (True, False), span), (e.Assignment(ref, 1, span),)),), None, span),
        m.TernaryOp(((True, layer),), e.UnaryOp("-", layer, span), span),
        m.BinOp(layer, "+", layer, span),
        m.GraphicsPayloadPosition(1, 2, 3),
        m.GraphicsPayloadPositionMap(
            "ab",
            (m.GraphicsPayloadPosition(0, 1, 1), m.GraphicsPayloadPosition(1, 1, 2)),
            m.GraphicsPayloadPosition(2, 1, 3),
        ),
        m.GraphicsBinding(kind="k", raw_text="r", value={"n": 1}, span=span, payload_bytes=b"x"),
    ]
    for value in values:
        restored = _roundtrip(value)
        assert restored == value
        assert type(restored) is type(value)


def test_repeated_strings_roundtrip_shared_and_reference_table_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restored = _roundtrip(["alpha", "alpha", {"alpha": "alpha"}, "beta"])
    assert restored == ["alpha", "alpha", {"alpha": "alpha"}, "beta"]
    if not _is_object_list(restored):
        raise AssertionError("round-trip root is not a list")
    alpha = restored[0]
    assert isinstance(alpha, str)
    assert restored[1] is alpha
    mapping = restored[2]
    if not _is_object_dict(mapping):
        raise AssertionError("round-trip mapping is not a dict")
    assert mapping["alpha"] is alpha
    assert restored[3] == "beta"
    repeated_payload = encode_payload(FILE_AST_CACHE_VERSION, ["alpha", "alpha"])
    distinct_payload = encode_payload(FILE_AST_CACHE_VERSION, ["alpha", "beta"])
    assert len(repeated_payload) <= len(distinct_payload) - 4

    payload = _payload("alpha")
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 0)
    with pytest.raises(AstCodecError, match="object bound"):
        encode_payload(FILE_AST_CACHE_VERSION, "alpha")
    with pytest.raises(AstCodecError, match="object bound"):
        decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION)


def test_shared_identity_survives_roundtrip() -> None:
    span = m.SourceSpan(0, 1, 1, 1)
    segment = ident.IdentifierSegment("A", False)
    shared_list: list[object] = [span, segment]
    shared_tuple: tuple[object, ...] = (span, segment)
    shared_dict: dict[str, object] = {"k": shared_list}
    shared_mapping = FrozenMapping({"k": shared_tuple})
    shared_literal = m.IntLiteral(9, span, False, "9")
    pair = (
        e.CodeComment("(*a*)", span),
        e.CodeComment("(*b*)", span),
        e.VarRef("A", span=span, segments=(segment,)),
        e.VarRef("A", span=span, segments=(segment,)),
        shared_list,
        shared_list,
        shared_dict,
        shared_dict,
        shared_mapping,
        shared_mapping,
        shared_tuple,
        shared_tuple,
        shared_literal,
        shared_literal,
    )
    restored = _roundtrip(pair)
    assert _is_object_tuple(restored)
    first = assert_isinstance(restored[0], e.CodeComment)
    second = assert_isinstance(restored[1], e.CodeComment)
    assert first.span is second.span
    ref1 = assert_isinstance(restored[2], e.VarRef)
    ref2 = assert_isinstance(restored[3], e.VarRef)
    assert ref1.span is ref2.span
    assert ref1.segments[0] is ref2.segments[0]
    list_candidate = restored[4]
    assert _is_object_list(list_candidate)
    assert restored[5] is list_candidate
    dict_candidate = restored[6]
    assert _is_object_dict(dict_candidate)
    assert restored[7] is dict_candidate
    assert dict_candidate["k"] is list_candidate
    mapping_candidate = restored[8]
    assert _is_frozen_mapping(mapping_candidate)
    assert restored[9] is mapping_candidate
    tuple_candidate = restored[10]
    assert _is_object_tuple(tuple_candidate)
    assert restored[11] is tuple_candidate
    mapped_value = mapping_candidate["k"]
    assert mapped_value == tuple_candidate
    assert _is_object_tuple(mapped_value)
    assert mapped_value[0] is tuple_candidate[0]
    restored_literal = assert_isinstance(restored[12], m.IntLiteral)
    assert restored[13] is restored_literal


def test_codec_roundtrips_declaration_full_ranges() -> None:
    source = (
        '"Syntax version 2.23"\n'
        '"Original file date: ---"\n'
        '"Program date: ---, name: CodecRanges"\n'
        "BasePicture Invocation : MODULEDEFINITION DateCode_ 1\n"
        "SUBMODULES\n"
        "   SingleA Invocation : MODULEDEFINITION DateCode_ 1\n"
        "   ENDDEF (*single*);\n"
        "   FrameA Invocation : MODULEDEFINITION DateCode_ 1 (Frame_Module)\n"
        "   ENDDEF (*frame*);\n"
        "   InstA Invocation : TypeA (P => 1);\n"
        "ENDDEF (*root*);\n"
    )
    picture = parse_source_text(source, log_failures=False)
    single, frame, instance = picture.submodules
    assert picture.full_range is not None
    assert isinstance(single, m.SingleModule)
    assert isinstance(frame, m.FrameModule)
    assert isinstance(instance, m.ModuleTypeInstance)
    assert single.full_range is not None
    assert frame.full_range is not None
    assert instance.full_range is not None

    restored = assert_isinstance(_roundtrip(picture), m.BasePicture)
    assert restored.full_range == picture.full_range
    restored_single, restored_frame, restored_instance = restored.submodules
    assert isinstance(restored_single, m.SingleModule)
    assert isinstance(restored_frame, m.FrameModule)
    assert isinstance(restored_instance, m.ModuleTypeInstance)
    assert restored_single.full_range == single.full_range
    assert restored_frame.full_range == frame.full_range
    assert restored_instance.full_range == instance.full_range

    frozen = assert_isinstance(freeze_ast(parse_source_text(source, log_failures=False)), m.BasePicture)
    restored_frozen = assert_isinstance(_roundtrip(frozen), m.BasePicture)
    assert restored_frozen.full_range == frozen.full_range
    assert [node.full_range for node in restored_frozen.submodules] == [node.full_range for node in frozen.submodules]


def test_canonical_storage_and_frozen_state_survive_roundtrip(tmp_path: Path) -> None:
    code_path = _cache_path(tmp_path)
    picture = _picture(code_path)
    restored = assert_isinstance(_roundtrip(picture), m.BasePicture)
    assert restored == picture
    assert restored._is_frozen() is False
    assert type(restored.sections) is list
    assert type(restored.localvariables) is list
    assert restored.sections == picture.sections
    assert restored.sections[0] is not None
    assert "_aggregate_cache" not in restored.__getstate__()

    frozen = assert_isinstance(freeze_ast(_picture(code_path)), m.BasePicture)
    restored_frozen = assert_isinstance(_roundtrip(frozen), m.BasePicture)
    assert restored_frozen == frozen
    assert restored_frozen._is_frozen() is True
    assert restored_frozen.header._is_frozen() is True
    assert restored_frozen.sections[0]._is_frozen() is True
    assert type(restored_frozen.sections) is tuple
    assert restored_frozen.header.invoke_coord_tails == frozen.header.invoke_coord_tails
    assert restored_frozen.header.invoke_coord_tails is restored_frozen.header.invoke_coord_tails
    assert "_invoke_coord_tails_cache" not in restored_frozen.header.__getstate__()


def test_module_code_and_header_derived_views_survive_roundtrip() -> None:
    sequence = m.Sequence(name="S", type="SEQUENCE", position=(0.0, 0.0), size=(1.0, 1.0), code=[])
    empty = m.ModuleCode()
    from_sequence = m.ModuleCode(items=[sequence])
    from_empty_aggregates = m.ModuleCode(sequences=[], equationblocks=[])
    header_grouped = m.ModuleHeader(
        name="H",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        coordinate_tails=((), (), (), (), (t.VarTail("in", "Pos"),)),
    )
    header_ungrouped = m.ModuleHeader(
        name="U",
        invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
        invoke_coord_tails=[t.VarTail("in", "Loose")],
    )
    for value in (empty, from_sequence, from_empty_aggregates, header_grouped, header_ungrouped):
        restored = _roundtrip(value)
        assert restored == value
        assert type(restored) is type(value)
    restored_code = assert_isinstance(_roundtrip(from_sequence), m.ModuleCode)
    assert restored_code.sequences == [sequence]
    restored_empty = assert_isinstance(_roundtrip(from_empty_aggregates), m.ModuleCode)
    assert restored_empty.sequences == []
    assert restored_empty.equationblocks == []
    restored_grouped = assert_isinstance(_roundtrip(header_grouped), m.ModuleHeader)
    assert restored_grouped.coordinate_tails[4] == (t.VarTail("in", "Pos"),)
    restored_ungrouped = assert_isinstance(_roundtrip(header_ungrouped), m.ModuleHeader)
    assert restored_ungrouped.coordinate_tails == ()
    assert restored_ungrouped.invoke_coord_tails == [t.VarTail("in", "Loose")]


def test_literal_exact_types_and_presentation_metadata_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    span = m.SourceSpan(3, 9, 1, 4)
    integer = m.IntLiteral(7, span, True, "9999999999999999999")
    layer = m.LayerInfo(2, span, False, "2")
    real = m.FloatLiteral(1.25, span, True, "1.2500000000000000000001")
    restored_integer = assert_isinstance(_roundtrip(integer), m.IntLiteral)
    restored_layer = assert_isinstance(_roundtrip(layer), m.LayerInfo)
    restored_real = assert_isinstance(_roundtrip(real), m.FloatLiteral)
    assert type(restored_integer) is m.IntLiteral
    assert type(restored_layer) is m.LayerInfo
    assert type(restored_real) is m.FloatLiteral
    assert restored_integer.clamped is True
    assert restored_integer.written == "9999999999999999999"
    assert restored_integer.span == span
    assert restored_layer.written == "2"
    assert restored_real.clamped is True
    assert restored_real.written == "1.2500000000000000000001"
    assert int(restored_integer) == 7
    assert float(restored_real) == 1.25
    bare = assert_isinstance(_roundtrip(m.IntLiteral(3)), m.IntLiteral)
    assert bare.span is None
    assert bare.written is None
    shared = m.SourceSpan(0, 2, 1, 1)
    shared_payload = (e.CodeComment("(*x*)", shared), m.FloatLiteral(2.5, shared, False, "2.5"))
    restored_pair = _roundtrip(shared_payload)
    assert _is_object_tuple(restored_pair)
    comment = assert_isinstance(restored_pair[0], e.CodeComment)
    literal = assert_isinstance(restored_pair[1], m.FloatLiteral)
    assert comment.span is literal.span
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 1)
    with pytest.raises(AstCodecError, match="object bound"):
        encode_payload(FILE_AST_CACHE_VERSION, m.IntLiteral(4, shared))


def test_corpus_fixture_roundtrips_mutable_and_frozen_with_metadata() -> None:
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "valid" / "UnCompressedFullGrammar.s"
    picture = parse_source_file(fixture, log_failures=False)
    restored = assert_isinstance(_roundtrip(picture), m.BasePicture)
    assert restored == picture
    assert semantic_fingerprint(restored) == semantic_fingerprint(picture)
    assert format_source(restored) == format_source(picture)
    assert [(event.relation, event.field, event.indices) for event in walk(restored)] == [
        (event.relation, event.field, event.indices) for event in walk(picture)
    ]
    assert [(leaf.relation, leaf.field, leaf.indices) for leaf in iter_literal_leaves(restored)] == [
        (leaf.relation, leaf.field, leaf.indices) for leaf in iter_literal_leaves(picture)
    ]

    frozen = assert_isinstance(freeze_ast(parse_source_file(fixture, log_failures=False)), m.BasePicture)
    restored_frozen = assert_isinstance(_roundtrip(frozen), m.BasePicture)
    assert restored_frozen == frozen
    assert restored_frozen._is_frozen()
    assert semantic_fingerprint(restored_frozen) == semantic_fingerprint(frozen)
    assert format_source(restored_frozen) == format_source(frozen)


def test_corpus_all_parseable_fixtures_roundtrip_mutable_and_frozen() -> None:
    corpus = Path(__file__).resolve().parents[1] / "fixtures" / "corpus"
    parsed = 0
    for path in sorted(corpus.glob("*/*.s")):
        try:
            picture = parse_source_file(path, log_failures=False)
        except PARSE_FAILURES:
            continue
        parsed += 1
        restored = assert_isinstance(_roundtrip(picture), m.BasePicture)
        assert restored == picture
        assert semantic_fingerprint(restored) == semantic_fingerprint(picture)
        assert type(restored._sections) is type(picture._sections)
        frozen = assert_isinstance(freeze_ast(parse_source_file(path, log_failures=False)), m.BasePicture)
        restored_frozen = assert_isinstance(_roundtrip(frozen), m.BasePicture)
        assert restored_frozen == frozen
        assert restored_frozen._is_frozen()
        assert semantic_fingerprint(restored_frozen) == semantic_fingerprint(frozen)
    assert parsed >= 150


def test_shared_identity_in_canonical_module_container(tmp_path: Path) -> None:
    picture = _picture(_cache_path(tmp_path))
    restored = assert_isinstance(_roundtrip(picture), m.BasePicture)
    section = restored.sections[0]
    assert section.kind == "localvariables"
    assert restored.localvariables[0] is section.variables[0]
    assert restored.__getstate__()["_aggregate_state"] is None


def test_unsupported_values_and_cycles_fail_to_encode() -> None:
    class _Other(Enum):
        ONE = 1

    cyclic: list[object] = []
    cyclic.append(cyclic)
    cases: list[object] = [
        object(),
        _Other.ONE,
        Fraction(1, 2),
        1 << 70,
        -(1 << 70),
        {1: "non-string key"},
        FrozenMapping({1: "non-string key"}),
        cyclic,
    ]
    for value in cases:
        with pytest.raises(AstCodecError):
            encode_payload(FILE_AST_CACHE_VERSION, value)
    with pytest.raises(AstCodecError):
        encode_payload(True, None)
    with pytest.raises(AstCodecError):
        encode_payload(-1, None)
    with pytest.raises(AstCodecError, match="range"):
        encode_payload(1 << 64, None)


def test_unregistered_enum_member_tag_fails_to_encode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(codec._ENUM_MEMBER_INDEX, m.ScalarDatatype, {})
    with pytest.raises(AstCodecError, match="enum member"):
        encode_payload(FILE_AST_CACHE_VERSION, m.ScalarDatatype.INTEGER)


def test_literal_tags_reject_non_numeric_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeFloat:
        pass

    class _FakeInt:
        pass

    monkeypatch.setitem(codec._LITERAL_TAGS, _FakeFloat, (codec._TAG_FLOAT_LITERAL, True))
    monkeypatch.setitem(codec._LITERAL_TAGS, _FakeInt, (codec._TAG_INT_LITERAL, False))
    with pytest.raises(AstCodecError, match="float literal"):
        encode_payload(FILE_AST_CACHE_VERSION, _FakeFloat())
    with pytest.raises(AstCodecError, match="integer literal"):
        encode_payload(FILE_AST_CACHE_VERSION, _FakeInt())


def test_encode_object_and_byte_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    values: list[object] = [
        [],
        (),
        {},
        FrozenMapping({}),
        m.IntLiteral(1),
        m.SourceSpan(0, 0, 1, 1),
    ]
    for value in values:
        monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 0)
        with pytest.raises(AstCodecError, match="object bound"):
            encode_payload(FILE_AST_CACHE_VERSION, value)
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 1_000_000)
    monkeypatch.setattr(codec, "MAX_AST_PAYLOAD_BYTES", 4)
    with pytest.raises(AstCodecError, match="byte bound"):
        encode_payload(FILE_AST_CACHE_VERSION, "long enough")
    with pytest.raises(AstCodecError, match="byte bound"):
        encode_payload(FILE_AST_CACHE_VERSION, [1])


def test_decode_rejects_malformed_headers_and_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    good = _payload(None)
    with pytest.raises(AstCodecError, match="bytes"):
        decode_payload(invalid_value("bytes"), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="header"):
        decode_payload(b"short", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="header"):
        decode_payload(b"X" * len(good), expected_version=FILE_AST_CACHE_VERSION)
    wrong_codec = bytearray(good)
    wrong_codec[len(codec.AST_CODEC_MAGIC)] = codec.AST_CODEC_VERSION + 1
    with pytest.raises(AstCodecError, match="header"):
        decode_payload(bytes(wrong_codec), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="version mismatch"):
        decode_payload(good, expected_version=FILE_AST_CACHE_VERSION + 1)
    with pytest.raises(AstCodecError, match="version mismatch"):
        decode_payload(_payload(None, version=FILE_AST_CACHE_VERSION + 1), expected_version=FILE_AST_CACHE_VERSION)
    monkeypatch.setattr(codec, "MAX_AST_PAYLOAD_BYTES", 4)
    with pytest.raises(AstCodecError, match="byte bound"):
        decode_payload(good, expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_truncated_sequence_item_after_a_complete_first_item() -> None:
    body = bytes([codec._TAG_LIST, 2, codec._TAG_INT, 0x00])
    with pytest.raises(AstCodecError, match="truncated payload"):
        decode_payload(_message(body), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_truncation_and_varint_faults() -> None:
    variable_tag = codec._CLASS_BY_TYPE[m.Variable].tag
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([variable_tag, 0])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(codec._HEADER_BYTES, expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(codec._HEADER_BYTES + bytes([FILE_AST_CACHE_VERSION]), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(codec._HEADER_BYTES + b"\x80", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(codec._HEADER_BYTES + b"\x80" * 9, expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([codec._TAG_INT_LITERAL, 0x00])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([codec._CLASS_BY_TYPE[m.Variable].tag])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(
            _message(bytes([codec._CLASS_BY_TYPE[ident.IdentifierSegment].tag, 1, 0x61])),
            expected_version=FILE_AST_CACHE_VERSION,
        )
    with pytest.raises(AstCodecError, match="string extends past the payload"):
        decode_payload(_message(bytes([codec._TAG_STR, 5])) + b"ab", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="bytes extend past the payload"):
        decode_payload(_message(bytes([codec._TAG_BYTES, 2])) + b"a", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([codec._TAG_FLOAT])) + b"\x00" * 4, expected_version=FILE_AST_CACHE_VERSION)
    long_varint = codec._HEADER_BYTES + b"\x80" * 9 + b"\x80"
    with pytest.raises(AstCodecError, match="too long"):
        decode_payload(long_varint, expected_version=FILE_AST_CACHE_VERSION)
    overflow = codec._HEADER_BYTES + b"\x80" * 9 + b"\x02"
    with pytest.raises(AstCodecError, match="overflows"):
        decode_payload(overflow, expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="UTF-8"):
        decode_payload(_message(bytes([codec._TAG_STR, 1, 0xFF])), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_unknown_tags_enums_and_references() -> None:
    with pytest.raises(AstCodecError, match="forged"):
        decode_payload(_message(bytes([0xFF])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="enum class"):
        decode_payload(_message(bytes([codec._TAG_ENUM, 9, 0])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="enum member"):
        decode_payload(_message(bytes([codec._TAG_ENUM, 0, 99])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="object table"):
        decode_payload(_message(bytes([codec._TAG_REF, 0])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="forward or cyclic"):
        decode_payload(
            _message(bytes([codec._TAG_LIST, 1, codec._TAG_REF, 0])),
            expected_version=FILE_AST_CACHE_VERSION,
        )


def test_decode_rejects_bounds_and_malformed_containers(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(AstCodecError, match="sequence length"):
        decode_payload(_message(bytes([codec._TAG_LIST, 2])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="sequence length"):
        decode_payload(_message(bytes([codec._TAG_TUPLE, 1])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="mapping length"):
        decode_payload(_message(bytes([codec._TAG_DICT, 1, codec._TAG_NONE])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="mapping length"):
        decode_payload(_message(bytes([codec._TAG_FROZEN_MAPPING, 1])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="mapping key"):
        decode_payload(
            _message(bytes([codec._TAG_DICT, 1, codec._TAG_INT, 0x00, codec._TAG_NONE])),
            expected_version=FILE_AST_CACHE_VERSION,
        )
    with pytest.raises(AstCodecError, match="duplicate"):
        decode_payload(
            _message(
                bytes(
                    [
                        codec._TAG_DICT,
                        2,
                        codec._TAG_STR,
                        1,
                        0x61,
                        codec._TAG_NONE,
                        codec._TAG_STR,
                        1,
                        0x61,
                        codec._TAG_TRUE,
                    ]
                )
            ),
            expected_version=FILE_AST_CACHE_VERSION,
        )
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 0)
    with pytest.raises(AstCodecError, match="object bound"):
        decode_payload(_message(bytes([codec._TAG_LIST, 0])), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_malformed_class_and_literal_shapes(tmp_path: Path) -> None:
    span_tag = codec._CLASS_BY_TYPE[m.SourceSpan].tag
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([span_tag])), expected_version=FILE_AST_CACHE_VERSION)
    variable_tag = codec._CLASS_BY_TYPE[m.Variable].tag
    with pytest.raises(AstCodecError, match="frozen flag"):
        decode_payload(_message(bytes([variable_tag, 2])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="clamped flag"):
        decode_payload(_message(bytes([codec._TAG_INT_LITERAL, 0x00, 2])), expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(_message(bytes([span_tag, 0x00])), expected_version=FILE_AST_CACHE_VERSION)
    class_tag = codec._CLASS_BY_TYPE[ident.IdentifierSegment].tag
    with pytest.raises(AstCodecError, match="IdentifierSegment quoted flag"):
        decode_payload(_message(bytes([class_tag, 1, 0x61, 2])), expected_version=FILE_AST_CACHE_VERSION)
    malformed = m.IntLiteral(1, invalid_value("span"), False, None)
    with pytest.raises(AstCodecError, match="literal span"):
        encode_payload(FILE_AST_CACHE_VERSION, malformed)
    malformed_literal = m.IntLiteral(1, None, False, invalid_value(1))
    with pytest.raises(AstCodecError, match="literal written"):
        encode_payload(FILE_AST_CACHE_VERSION, malformed_literal)
    with pytest.raises(AstCodecError, match="written marker"):
        decode_payload(
            _message(bytes([codec._TAG_INT_LITERAL, 0x00, 0, 2])),
            expected_version=FILE_AST_CACHE_VERSION,
        )
    with pytest.raises(AstCodecError, match="literal span"):
        decode_payload(
            _message(bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0, codec._TAG_STR, 1, 0x78])),
            expected_version=FILE_AST_CACHE_VERSION,
        )
    with pytest.raises(AstCodecError, match="literal span"):
        decode_payload(
            _message(bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0, codec._TAG_LIST, 0])),
            expected_version=FILE_AST_CACHE_VERSION,
        )


def test_trusted_decode_still_rejects_malformed_structure() -> None:
    good = _payload(1)
    with pytest.raises(AstCodecError, match="truncated"):
        decode_payload(good[:-1], expected_version=FILE_AST_CACHE_VERSION, validate=False)
    with pytest.raises(AstCodecError, match="forged"):
        decode_payload(_message(bytes([0xFF])), expected_version=FILE_AST_CACHE_VERSION, validate=False)
    with pytest.raises(AstCodecError, match="object table"):
        decode_payload(_message(bytes([codec._TAG_REF, 0])), expected_version=FILE_AST_CACHE_VERSION, validate=False)
    with pytest.raises(AstCodecError, match="forward or cyclic"):
        decode_payload(
            _message(bytes([codec._TAG_LIST, 1, codec._TAG_REF, 0])),
            expected_version=FILE_AST_CACHE_VERSION,
            validate=False,
        )
    with pytest.raises(AstCodecError, match="sequence length"):
        decode_payload(_message(bytes([codec._TAG_LIST, 2])), expected_version=FILE_AST_CACHE_VERSION, validate=False)
    with pytest.raises(AstCodecError, match="mapping key"):
        decode_payload(
            _message(bytes([codec._TAG_DICT, 1, codec._TAG_INT, 0x00, codec._TAG_NONE])),
            expected_version=FILE_AST_CACHE_VERSION,
            validate=False,
        )


def test_decode_rejects_multibyte_truncation_paths() -> None:
    cases: list[bytes] = [
        codec._HEADER_BYTES + b"\x80" * 4,
        _message(bytes([codec._TAG_STR])),
        _message(bytes([codec._TAG_STR, 0x80])),
        _message(bytes([codec._TAG_STR, 0x80, 0x80])),
        _message(bytes([codec._TAG_LIST])),
        _message(bytes([codec._TAG_LIST, 0x80])),
        _message(bytes([codec._TAG_LIST, 0x80, 0x80])),
        _message(bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0])),
        _message(bytes([codec._TAG_INT_LITERAL, 0x00, 0])),
    ]
    for body in cases:
        with pytest.raises(AstCodecError, match="truncated"):
            decode_payload(body, expected_version=FILE_AST_CACHE_VERSION)


def test_decode_object_bounds_cover_all_reference_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    values: list[object] = [
        m.SourceSpan(0, 1, 1, 1),
        ident.IdentifierSegment("A", False),
        m.Variable(name="A", datatype=m.ScalarDatatype.INTEGER),
        m.IntLiteral(1),
    ]
    payloads = [encode_payload(FILE_AST_CACHE_VERSION, value) for value in values]
    literal_prefix = encode_payload(FILE_AST_CACHE_VERSION, m.IntLiteral(1))
    literal_body = literal_prefix[len(codec._HEADER_BYTES) + 1 : -1]
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 0)
    for payload in payloads:
        with pytest.raises(AstCodecError, match="object bound"):
            decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION)

    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 1)
    span_tag = codec._CLASS_BY_TYPE[m.SourceSpan].tag
    segment_tag = codec._CLASS_BY_TYPE[ident.IdentifierSegment].tag
    plain_tag = codec._CLASS_BY_TYPE[m.GraphicsPayloadPosition].tag
    for span_body in (
        bytes([span_tag, 0, 0, 0, 0]),
        bytes([segment_tag, 0, 0]),
        bytes([plain_tag]),
    ):
        with pytest.raises(AstCodecError, match="object bound"):
            decode_payload(_message(literal_body + span_body), expected_version=FILE_AST_CACHE_VERSION)
    for generic_span in (bytes([codec._TAG_LIST, 0]), bytes([codec._TAG_DICT, 0])):
        with pytest.raises(AstCodecError, match="object bound"):
            decode_payload(_message(literal_body + generic_span), expected_version=FILE_AST_CACHE_VERSION)


def test_literal_span_rejects_class_and_reference_shapes() -> None:
    prefix = bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0])
    segment_tag = codec._CLASS_BY_TYPE[ident.IdentifierSegment].tag
    plain_tag = codec._CLASS_BY_TYPE[m.GraphicsPayloadPosition].tag
    frozen_tag = codec._CLASS_BY_TYPE[m.Variable].tag
    cases: list[tuple[bytes, str]] = [
        (prefix + bytes([0xFF]), "forged"),
        (prefix + bytes([segment_tag, 0x00, 0x00]), "literal span"),
        (prefix + bytes([plain_tag]), "literal span"),
        (prefix + bytes([frozen_tag, 0x00]), "literal span"),
        (prefix + bytes([frozen_tag, 0x02]), "frozen flag"),
        (prefix + bytes([frozen_tag]), "truncated"),
        (
            prefix
            + bytes(
                [
                    codec._TAG_LIST,
                    0x02,
                    codec._TAG_LIST,
                    0x00,
                    codec._TAG_INT_LITERAL,
                    0x00,
                    0,
                    0,
                    codec._TAG_REF,
                    0x01,
                ]
            ),
            "literal span",
        ),
    ]
    for body, message in cases:
        with pytest.raises(AstCodecError, match=message):
            decode_payload(_message(body), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_validation_flag_controls_only_slot_validation() -> None:
    variable = m.Variable(name="A", datatype=m.ScalarDatatype.INTEGER)
    object.__setattr__(variable, "name", 1)
    payload = encode_payload(FILE_AST_CACHE_VERSION, variable)
    trusted = assert_isinstance(
        decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION, validate=False), m.Variable
    )
    assert trusted.name == 1
    with pytest.raises(AstCodecError, match=r"Variable\.name has the wrong type"):
        decode_payload(payload, expected_version=FILE_AST_CACHE_VERSION)


def test_literal_span_rejects_non_span_after_header_validation() -> None:
    prefix = bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0])
    cases: list[tuple[bytes, str]] = [
        (prefix + bytes([codec._TAG_FALSE]), "literal span"),
        (prefix + bytes([codec._TAG_INT_LITERAL]), "truncated"),
        (prefix + bytes([codec._TAG_INT, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_FLOAT]) + b"\x00" * 8, "literal span"),
        (prefix + bytes([codec._TAG_BYTES, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_STR, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_DICT, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_FROZEN_MAPPING, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_ENUM, 0x00, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0, codec._TAG_NONE]), "literal span"),
        (prefix + bytes([codec._TAG_LIST, 0x01, 0xFF]), "literal span"),
        (prefix + bytes([codec._TAG_LIST, 0x02, codec._TAG_NONE]), "sequence length"),
        (prefix + bytes([codec._TAG_DICT, 0x01]), "mapping length"),
    ]
    for body, message in cases:
        with pytest.raises(AstCodecError, match=message):
            decode_payload(_message(body), expected_version=FILE_AST_CACHE_VERSION)


def test_literal_span_reference_headers_validate_bounds_and_multibyte_paths() -> None:
    prefix = bytes([codec._TAG_INT_LITERAL, 0x00, 0, 0])
    cases: list[tuple[bytes, str]] = [
        (prefix + bytes([codec._TAG_REF]), "truncated"),
        (prefix + bytes([codec._TAG_REF, 0x80]), "truncated"),
        (prefix + bytes([codec._TAG_REF, 0x01]), "object table"),
        (prefix + bytes([codec._TAG_REF, 0x80, 0x00]), "literal span"),
        (prefix + bytes([codec._TAG_REF, 0x80, 0x80, 0x00]), "literal span"),
    ]
    for body, message in cases:
        with pytest.raises(AstCodecError, match=message):
            decode_payload(_message(body), expected_version=FILE_AST_CACHE_VERSION)

    with pytest.raises(AstCodecError, match="forward or cyclic"):
        decode_payload(
            _message(
                bytes(
                    [
                        codec._TAG_LIST,
                        1,
                        codec._TAG_INT_LITERAL,
                        0x00,
                        0,
                        0,
                        codec._TAG_REF,
                        0x00,
                    ]
                )
            ),
            expected_version=FILE_AST_CACHE_VERSION,
        )


def test_decode_payload_resolves_multibyte_reference_header() -> None:
    body = bytes([codec._TAG_LIST, 2, codec._TAG_LIST, 0, codec._TAG_REF, 0x81, 0x80, 0x00])
    restored = decode_payload(_message(body), expected_version=FILE_AST_CACHE_VERSION)
    assert _is_object_list(restored)
    assert len(restored) == 2
    assert _is_object_list(restored[0])
    assert restored[1] is restored[0]


def test_literal_span_helper_falls_through_for_already_dispatched_reference_tag() -> None:
    reader = codec._Reader(b"")
    codec._decode_literal_span_other(reader, 0, codec._TAG_REF, [], codec.MAX_AST_OBJECT_COUNT, True)
    assert reader.pos == 0


def test_deep_containers_decode_and_excess_nesting_is_a_codec_error() -> None:
    def nested_lists(depth: int) -> bytes:
        body = bytearray()
        for _ in range(depth):
            body.extend((codec._TAG_LIST, 1))
        body.append(codec._TAG_NONE)
        return _message(bytes(body))

    depth = 200
    value = decode_payload(nested_lists(depth), expected_version=FILE_AST_CACHE_VERSION, validate=False)
    for _ in range(depth):
        assert _is_object_list(value)
        assert len(value) == 1
        value = value[0]
    assert value is None

    with pytest.raises(AstCodecError, match="nested too deeply"):
        decode_payload(nested_lists(2000), expected_version=FILE_AST_CACHE_VERSION, validate=False)


def test_source_span_large_and_negative_fields_roundtrip() -> None:
    span = m.SourceSpan(1 << 20, (1 << 20) + 5, 70000, -12345)
    restored = assert_isinstance(_roundtrip(span), m.SourceSpan)
    assert restored == span


def test_decode_rejects_malformed_varref_and_canonical_shapes(tmp_path: Path) -> None:
    ref = e.VarRef("A")
    object.__setattr__(ref, "_segments", [ident.IdentifierSegment("A", False)])
    with pytest.raises(AstCodecError, match="segments must be a tuple"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, ref), expected_version=FILE_AST_CACHE_VERSION)
    ref = e.VarRef("A")
    object.__setattr__(ref, "_segments", (1,))
    with pytest.raises(AstCodecError, match="segment has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, ref), expected_version=FILE_AST_CACHE_VERSION)
    ref = e.VarRef("A")
    object.__setattr__(ref, "state", 1)
    with pytest.raises(AstCodecError, match="VarRef state"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, ref), expected_version=FILE_AST_CACHE_VERSION)
    ref = e.VarRef("A")
    object.__setattr__(ref, "span", 1)
    with pytest.raises(AstCodecError, match="VarRef span"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, ref), expected_version=FILE_AST_CACHE_VERSION)

    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "_sections", "bad")
    with pytest.raises(AstCodecError, match="module sections must be a sequence"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, picture), expected_version=FILE_AST_CACHE_VERSION)
    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "_sections", [1])
    with pytest.raises(AstCodecError, match="module section has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, picture), expected_version=FILE_AST_CACHE_VERSION)
    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "_aggregate_state", ())
    with pytest.raises(AstCodecError, match="aggregate state"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, picture), expected_version=FILE_AST_CACHE_VERSION)
    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "_aggregate_state", ((), (), (), (), (), None, None))
    assert isinstance(_roundtrip(picture), m.BasePicture)

    code = m.ModuleCode(items=[])
    object.__setattr__(code, "items", 1)
    with pytest.raises(AstCodecError, match="ModuleCode items"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, code), expected_version=FILE_AST_CACHE_VERSION)
    code = m.ModuleCode(items=[])
    object.__setattr__(code, "items", [1])
    with pytest.raises(AstCodecError, match="ModuleCode item"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, code), expected_version=FILE_AST_CACHE_VERSION)
    code = m.ModuleCode(items=[])
    object.__setattr__(code, "_sequences_present", 1)
    with pytest.raises(AstCodecError, match="ModuleCode sequence presence"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, code), expected_version=FILE_AST_CACHE_VERSION)
    code = m.ModuleCode(items=[])
    object.__setattr__(code, "_equationblocks_present", 1)
    with pytest.raises(AstCodecError, match="ModuleCode equation presence"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, code), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_malformed_module_header(tmp_path: Path) -> None:
    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "header", 1)
    with pytest.raises(AstCodecError, match="module header has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, picture), expected_version=FILE_AST_CACHE_VERSION)


def test_decode_rejects_trailing_bytes_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(AstCodecError, match="trailing bytes"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, None) + b"\x00", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="trailing bytes"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, []) + b"\x00", expected_version=FILE_AST_CACHE_VERSION)
    with pytest.raises(AstCodecError, match="trailing bytes"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, [1]) + b"\x00", expected_version=FILE_AST_CACHE_VERSION)
    monkeypatch.setattr(codec, "MAX_AST_OBJECT_COUNT", 0)
    with pytest.raises(AstCodecError, match="object bound"):
        decode_payload(_message(bytes([codec._TAG_DICT, 0])), expected_version=FILE_AST_CACHE_VERSION)


def test_registry_guard_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_many() -> tuple[type[object], ...]:
        return (m.SourceSpan,) * (codec._MAX_CLASS_TAGS + 1)

    monkeypatch.setattr(codec, "_model_class_names", too_many)
    with pytest.raises(AssertionError, match="tag space"):
        codec._build_registry()

    def not_dataclass() -> tuple[type[object], ...]:
        return (Mapping,)

    monkeypatch.setattr(codec, "_model_class_names", not_dataclass)
    with pytest.raises(AssertionError, match="not a dataclass"):
        codec._build_registry()

    with pytest.raises(AssertionError, match="missing slot descriptor"):
        codec._slot_setter(m.SourceSpan, "missing")


def test_decode_empty_containers_and_optional_aggregate_state(tmp_path: Path) -> None:
    assert _roundtrip([]) == []
    assert _roundtrip(()) == ()
    assert _roundtrip({}) == {}
    empty_mapping: FrozenMapping[str, object] = FrozenMapping()
    restored = _roundtrip(empty_mapping)
    assert _is_frozen_mapping(restored)
    assert list(restored.items()) == []

    picture = _picture(_cache_path(tmp_path))
    object.__setattr__(picture, "_aggregate_state", ((), (), (), (), (), None, None))
    restored_picture = assert_isinstance(_roundtrip(picture), m.BasePicture)
    assert restored_picture.sections == picture.sections


def test_cache_envelope_rejects_old_pickle_envelope_and_old_versions(tmp_path: Path) -> None:
    code_path = _cache_path(tmp_path)
    cache = FileASTCache(tmp_path / "cache")
    assert cache.enabled
    ast = _picture(code_path)
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    cache.save(code_path, "draft", ast, snapshot=snapshot)
    key = (cache.cache_dir / _HMAC_KEY_NAME).read_bytes()
    entry_path = cache._path(code_path, "draft")
    header = ast_cache_module._decode_header(entry_path.read_bytes(), key)
    assert header is not None
    entry_path.write_bytes(_old_envelope(b"{}", b"old", key))
    assert cache.load(code_path, "draft") is None
    assert cache.misses == 1

    newer_payload = {"version": FILE_AST_CACHE_VERSION + 1, "meta": header, "ast": ast}
    entry_path.write_bytes(ast_cache_module._encode_entry(newer_payload, key))
    assert cache.load(code_path, "draft") is None
    assert cache.misses == 2


def test_cache_hits_misses_and_malformed_payload(tmp_path: Path) -> None:
    code_path = _cache_path(tmp_path)
    cache = FileASTCache(tmp_path / "cache")
    assert cache.enabled
    ast = _picture(code_path)
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    cache.save(code_path, "draft", ast, snapshot=snapshot)
    assert cache.load(code_path, "draft") == ast
    assert (cache.hits, cache.misses) == (1, 0)
    entry_path = cache._path(code_path, "draft")
    raw = entry_path.read_bytes()
    entry_path.write_bytes(raw[:-1])
    assert cache.load(code_path, "draft") is None
    assert (cache.hits, cache.misses) == (1, 1)
    entry_path.write_bytes(raw[: len(raw) // 2])
    assert cache.load(code_path, "draft") is None
    assert (cache.hits, cache.misses) == (1, 2)
    entry_path.write_bytes(raw)
    assert cache.load(code_path, "draft") == ast
    assert (cache.hits, cache.misses) == (2, 2)
    assert os.access(entry_path, os.R_OK)


def test_cache_rejects_non_picture_root_and_bad_payload_encoding(tmp_path: Path) -> None:
    code_path = _cache_path(tmp_path)
    cache = FileASTCache(tmp_path / "cache")
    assert cache.enabled
    ast = _picture(code_path)
    snapshot = source_snapshot(code_path)
    assert snapshot is not None
    stat_result = code_path.stat()
    meta: dict[str, object] = {
        "path": str(code_path.resolve()),
        "mode": "draft",
        "parser_version": ast_cache_module.__version__,
        "grammar": ast_cache_module.grammar_fingerprint(),
        "runtime": ast_cache_module._runtime_identity(),
        "code": cache._fingerprint,
        "mtime_ns": stat_result.st_mtime_ns,
        "size": stat_result.st_size,
        "sha256": hashlib.sha256(code_path.read_bytes()).hexdigest(),
    }
    directory = assert_isinstance(cache._directory, PrivateDirectory)
    key = cache._directory_key(directory, create=True)
    assert key is not None
    cache.save(code_path, "draft", ast, snapshot=snapshot)
    header = ast_cache_module._entry_header({"meta": meta})
    # A payload whose root is not a BasePicture is a miss.
    body = encode_payload(FILE_AST_CACHE_VERSION, "not-an-ast")
    entry = (
        _CACHE_MAGIC
        + hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + hmac.new(key, header + b"\n" + body, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + body
    )
    cache._path(code_path, "official").write_bytes(entry)
    assert cache.load(code_path, "official") is None
    malformed_body = b"\xff\x00"
    malformed_entry = (
        _CACHE_MAGIC
        + hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + hmac.new(key, header + b"\n" + malformed_body, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + malformed_body
    )
    cache._path(code_path, "malformed").write_bytes(malformed_entry)
    assert cache.load(code_path, "malformed") is None

    with pytest.raises(TypeError):
        ast_cache_module._payload_body(["not", "a", "mapping"])
    with pytest.raises(TypeError):
        ast_cache_module._payload_body({"version": "bad"})
    with pytest.raises(TypeError):
        ast_cache_module._encode_entry(["not", "a", "mapping"], key)
    assert ast_cache_module._payload_body({"version": FILE_AST_CACHE_VERSION}) == encode_payload(
        FILE_AST_CACHE_VERSION, None
    )
    assert ast_cache_module._read_entry(directory, "missing.pickle") is None
    empty_body = encode_payload(FILE_AST_CACHE_VERSION, None)
    entry_path = cache._path(code_path, "empty")
    entry_path.write_bytes(
        _CACHE_MAGIC
        + hmac.new(key, header, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + hmac.new(key, header + b"\n" + empty_body, hashlib.sha256).hexdigest().encode("ascii")
        + b"\n"
        + f"{len(header):08d}".encode("ascii")
        + header
        + empty_body
    )
    assert cache.load(code_path, "empty") is None
    assert ast_cache_module._encode_entry({"version": 1, "meta": {}}, key).startswith(_CACHE_MAGIC)


def test_frozen_tree_and_deepcopy_roundtrip_unchanged(tmp_path: Path) -> None:
    picture = _picture(_cache_path(tmp_path))
    frozen = assert_isinstance(freeze_ast(picture), m.BasePicture)
    copied = assert_isinstance(copy_frozen_ast(frozen), m.BasePicture)
    assert copied == frozen
    restored = assert_isinstance(_roundtrip(copied), m.BasePicture)
    assert restored == frozen
    assert restored._is_frozen()


def test_header_info_roundtrip() -> None:
    info = HeaderInfo(
        "Syntax version 2.23",
        "Original file date: ---",
        "Program date: 2026-04-23-12:00:00.000, name: P",
        e.CodeComment("(*d*)", m.SourceSpan(0, 1, 1, 1)),
    )
    restored = assert_isinstance(_roundtrip(info), HeaderInfo)
    assert restored == info
    assert restored.description is not None


def test_decode_rejects_wrong_field_types_in_ordinary_model_slots() -> None:
    variable = m.Variable(name="A", datatype=m.ScalarDatatype.INTEGER)
    object.__setattr__(variable, "name", 1)
    with pytest.raises(AstCodecError, match=r"Variable\.name has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, variable), expected_version=FILE_AST_CACHE_VERSION)

    record = m.DataType(name="Rec", description=None, datecode=1, var_list=[])
    object.__setattr__(record, "datecode", True)
    with pytest.raises(AstCodecError, match=r"DataType\.datecode has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, record), expected_version=FILE_AST_CACHE_VERSION)

    header = m.ModuleHeader(name="H", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))
    object.__setattr__(header, "invoke_coord", (1.0, 2.0))
    with pytest.raises(AstCodecError, match=r"ModuleHeader\.invoke_coord has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, header), expected_version=FILE_AST_CACHE_VERSION)

    header = m.ModuleHeader(name="H")
    object.__setattr__(header, "_coordinate_tails", [])
    with pytest.raises(AstCodecError, match=r"ModuleHeader\._coordinate_tails has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, header), expected_version=FILE_AST_CACHE_VERSION)

    header = m.ModuleHeader(name="H")
    object.__setattr__(header, "_ungrouped_tails", [None])
    with pytest.raises(AstCodecError, match=r"ModuleHeader\._ungrouped_tails has the wrong type"):
        decode_payload(encode_payload(FILE_AST_CACHE_VERSION, header), expected_version=FILE_AST_CACHE_VERSION)


def test_typed_dict_and_annotation_predicate_branches() -> None:
    validators = dict(codec._SLOT_VALIDATORS[m.GraphObject])
    properties = validators["properties"]
    assert properties({"coords": (1.0, 2.0), "unknown": object()}) is True
    assert properties([]) is False
    assert properties({1: 1}) is False
    assert properties({"coords": 1}) is False

    map_validators = dict(codec._SLOT_VALIDATORS[m.Variable])
    datatype = map_validators["datatype"]
    assert datatype(1) is False

    with pytest.raises(TypeError, match="unsupported AST field annotation"):
        codec._compile_predicate(123, {})
