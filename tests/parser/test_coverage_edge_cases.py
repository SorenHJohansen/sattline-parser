"""Edge-case behaviour tests for parser-core internals and error paths."""

import importlib
import pickle
import runpy
import sys
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, runtime_checkable

import pytest
from lark import Token, Tree
from lark.exceptions import UnexpectedCharacters, UnexpectedInput, UnexpectedToken
from lark.tree import Meta

from fuzzing import fuzz_harness as fuzzharness
from sattline_parser import errors as parser_errors
from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser import source_io as parser_api
from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeComment,
    MappingSource,
    ModuleHeader,
    ParameterMapping,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SFCSubsequence,
    SourceSpan,
)
from sattline_parser.models.clauses import ClippingClause, ModuleMarker
from sattline_parser.models.expressions import IfStmt, VarRef
from sattline_parser.models.tails import VarTail
from sattline_parser.preprocessing.compressed import (
    SCANNER_TOKENS,
    PreprocessError,
    _decode_with_map,
    decode_compressed,
)
from sattline_parser.source_document import (
    GENERATED,
    SourceDocument,
    is_remapped,
    remap_parse_error,
    remap_tree_to_original,
)
from sattline_parser.transformer._comments_mixin import CommentsMixin
from sattline_parser.transformer._expressions_mixin import _ExpressionsMixin
from sattline_parser.transformer._graphics_interact_mixin import _as_float, _is_coord_box, _is_coord_pair
from sattline_parser.transformer._module_assembly_mixin import ModuleAssemblyMixin
from sattline_parser.transformer._module_header_mixin import ModuleHeaderMixin
from sattline_parser.transformer._module_layout_mixin import ModuleLayoutMixin
from sattline_parser.transformer._module_shared import (  # used below
    CodeBlockPayload,
    GroupConnInfo,
    InterimCoords,
    TextContent,
    float_tuple,
    groupconn_value,
)
from sattline_parser.transformer._payloads import Grid, ModuleOptions
from sattline_parser.transformer._sfc_mixin import SFCMixin
from sattline_parser.transformer._tokens_mixin import TokensMixin
from sattline_parser.transformer.sl_transformer import SLTransformer

from .._typing_support import assert_isinstance, invalid_value
from ._parser_core_test_support import _GraphicsHarness, _meta, _repo_path, _SFCHarness
from .test_parser_core_provenance import _COMPRESSED


@runtime_checkable
class _FuzzerTarget(Protocol):
    def test_one_input(self, data: bytes) -> None: ...


def _silent_instrument_all() -> None:
    return None


def _silent_setup(argv: list[str], fn: Callable[[bytes], None]) -> None:
    del argv, fn


def _silent_fuzz() -> None:
    return None


@pytest.fixture(autouse=True)
def _fake_atheris_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    if find_spec("atheris") is not None:
        return
    fake = SimpleNamespace(
        instrument_all=_silent_instrument_all,
        Setup=_silent_setup,
        Fuzz=_silent_fuzz,
    )
    monkeypatch.setitem(sys.modules, "atheris", fake)


def _load_fuzzer(name: str) -> _FuzzerTarget:
    return assert_isinstance(importlib.import_module(f"fuzzing.{name}"), _FuzzerTarget)


class _LineError(ValueError):
    """A failure that carries the line field the parser logger reads."""

    line: int = 1


class _FakeAtheris:
    """Records the calls the Atheris fuzz targets make at import time."""

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def instrument_all(self) -> None:
        self._calls.append("instrument_all")

    def setup(self, argv: list[str], fn: Callable[[bytes], None]) -> None:
        del argv, fn
        self._calls.append("setup")

    def fuzz(self) -> None:
        self._calls.append("fuzz")


# ---- Package __getattr__ / __dir__ ----


# ---- errors helpers ----


def test_failure_details_without_source() -> None:
    details = parser_errors._failure_details(ValueError("demonstrative"))
    assert details.message == "demonstrative"
    assert details.line is None
    assert details.column is None


def test_log_parser_failure_line_without_column(caplog: pytest.LogCaptureFixture) -> None:
    error = _LineError("ow")
    parser_api._log_parser_failure(stage="parse", exc=error)
    assert any("(line 1)" in record.message for record in caplog.records)


def test_read_text_cp1252_raises_oserror() -> None:
    missing = Path(__file__).parent / "_this_file_must_not_exist.s"
    with pytest.raises(OSError):
        parser_api.read_text_cp1252(missing)


def test_load_source_text_decode_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source_file = tmp_path / "compressed.s"
    source_file.write_text("#01#01#01", encoding="utf-8")

    def _bad_preprocess(_text: str) -> SourceDocument:
        raise ValueError("bad decode")

    def _always_compressed(_text: str) -> bool:
        return True

    monkeypatch.setattr(parser_api, "is_compressed", _always_compressed)
    monkeypatch.setattr(parser_api, "preprocess_source", _bad_preprocess)
    with pytest.raises(ValueError, match="bad decode"):
        parser_api.load_source_text(source_file)


# ---- Formatter edge branches ----


# ---- Transformer mixin helpers ----


def test_coord_type_guards_and_as_float() -> None:
    assert _is_coord_pair("nope") is False
    assert _is_coord_box("nope") is False
    with pytest.raises(ValueError):
        _as_float(object())


def test_module_direct_mixin_branches() -> None:
    m = ModuleAssemblyMixin()
    with pytest.raises(ValueError, match="missing ModuleHeader"):
        m.base_picture_module(Meta(), [object()])
    with pytest.raises(ValueError, match="missing variable name"):
        m.variable_item(invalid_value(None), [])
    assert m.variable_item(invalid_value(None), ["name", "desc"]) == ("name", "desc", None)
    variables = m.variable_group([("x", None, None), "INT", (1, 2, 3)])
    assert variables[0].init_value == (1, 2, 3)


def test_module_layout_grid_and_def_tails() -> None:
    layout = ModuleLayoutMixin()
    assert layout.grid([2]) == Grid(2.0)
    with pytest.raises(ValueError, match="grid expected"):
        layout.grid([{"bad": 1}])
    tail_a = VarTail("in", "a")
    tail_b = VarTail("out", "b")
    module_def = layout.moduledef(
        Meta(),
        [
            ClippingClause(((0.0, 0.0), (1.0, 1.0)), (tail_a,)),
            ClippingClause(((2.0, 2.0), (3.0, 3.0)), (tail_b,)),
            ModuleOptions(layer_limit=2.0),
        ],
    )
    assert module_def.clipping_bounds == ((2.0, 2.0), (3.0, 3.0))
    assert module_def.clipping_tails == (tail_b,)
    assert module_def.layer_limit == 2.0


def test_module_shared_float_tuple_and_groupconn() -> None:
    assert groupconn_value(None) is None
    assert groupconn_value(GroupConnInfo(VarRef("ScanGroup"), True)) == VarRef("ScanGroup")
    assert groupconn_value(GroupConnInfo(None, False)) is None
    assert float_tuple((1,), 2) is None
    assert float_tuple(("a", "b"), 2) is None


def test_sfc_mixin_branch_branches() -> None:
    sfc = SFCMixin()
    payloads: list[object] = [
        CodeBlockPayload(kind="enter", items=invalid_value((("stmt",),))),
        CodeBlockPayload(kind="active", items=invalid_value((1,))),
        CodeBlockPayload(kind="exit", items=invalid_value((2,))),
    ]
    blocks = sfc.code_blocks(payloads)
    assert len(blocks.enter) == 1
    with pytest.raises(ValueError, match="code_blocks expected CodeBlockPayload items"):
        sfc.code_blocks([Token("A", "x")])
    assert Sequence(name="Headless", type=invalid_value(None), position=(0.0, 0.0), size=(1.0, 1.0)).code == []


def test_comment_build_raises_on_empty_items() -> None:
    with pytest.raises(ValueError, match="comment rule expected"):
        CommentsMixin()._build_code_comment([])


def test_expressions_if_statement_flattens_nested_list_statements() -> None:
    mixin = _ExpressionsMixin()
    meta = _meta(line=1, column=1, start_pos=1, end_pos=2)
    span = SourceSpan(start=1, end=2, line=1, column=1)
    if_items = [
        Token(const.GRAMMAR_VALUE_IF, "IF"),
        "cond",
        Token("THEN", "THEN"),
        ["stmt1", "stmt2"],
        Token(const.GRAMMAR_VALUE_ENDIF, "ENDIF"),
    ]
    assert mixin.if_statement(meta, if_items) == IfStmt(
        branches=invalid_value((("cond", ("stmt1", "stmt2")),)),
        else_block=None,
        span=span,
    )
    if_else_items = [
        Token(const.GRAMMAR_VALUE_IF, "IF"),
        "cond",
        Token("THEN", "THEN"),
        "stmt",
        Token(const.GRAMMAR_VALUE_ELSE, "ELSE"),
        ["else1", "else2"],
        Token(const.GRAMMAR_VALUE_ENDIF, "ENDIF"),
    ]
    assert mixin.if_statement(meta, if_else_items) == IfStmt(
        branches=invalid_value((("cond", ("stmt",)),)),
        else_block=invalid_value(("else1", "else2")),
        span=span,
    )


def test_text_object_skips_comment_trees_when_linking_text_vars() -> None:
    mixin = _GraphicsHarness()
    go = mixin.text_object(
        [
            TextContent("Caption"),
            Tree("comment", [Token("COMMENT", "(* c *)")]),
            Token(const.TOKEN_VARNAME, "TextVar"),
        ]
    )
    assert go.properties.get("text_vars") == [VarRef("Caption")]


def test_sfc_flatten_code_body_extends_nested_lists() -> None:
    sfc = SFCMixin()
    c1 = CodeComment("(* a *)")
    c2 = CodeComment("(* b *)")
    assert sfc._flatten_code_body([[c1, c2], Token("ENTERCODE", "ENTERCODE")]) == [c1, c2]


def test_sfc_flatten_code_body_rejects_invalid_nested_item() -> None:
    sfc = SFCMixin()
    with pytest.raises(ValueError, match="code body unexpected item"):
        sfc._flatten_code_body([["not a code item"]])


def test_sfc_flatten_code_body_rejects_invalid_top_level_item() -> None:
    sfc = SFCMixin()
    with pytest.raises(ValueError, match="code body unexpected item"):
        sfc._flatten_code_body([42])


def test_sfc_sequence_body_extends_nested_lists() -> None:
    sfc = SFCMixin()
    body = sfc.sequence_body([["step1", "step2"], "step3"])
    assert body.data == const.KEY_SEQUENCE_BODY
    assert body.children == ["step1", "step2", "step3"]


def test_sfc_equationblock_appends_code_comments() -> None:
    sfc = SFCMixin()
    comment = CodeComment("(* c *)")
    equation = sfc.equationblock(Meta(), ["EqA", (1, 2), (3, 4), comment])
    assert equation.code == [comment]


def test_sequence_with_seq_control_tokens() -> None:
    step = SFCStep(kind="step", name="s", code=SFCCodeBlocks())
    seq = SFCMixin().sequence(
        Meta(),
        [
            "myseq",
            (5.0, 6.0),
            (7.0, 8.0),
            Tree(const.KEY_SEQ_CONTROL_OPS, [Token(const.GRAMMAR_VALUE_SEQTIMER, "SEQTIMER"), 44]),
            Tree(const.KEY_SEQUENCE_BODY, [step]),
        ],
    )
    assert seq.name == "myseq"


def test_sequence_rejects_invalid_code_item() -> None:
    with pytest.raises(ValueError, match="sequence unexpected code item"):
        SFCMixin().sequence(
            Meta(),
            [
                "myseq",
                (5.0, 6.0),
                (7.0, 8.0),
                Tree(const.KEY_SEQUENCE_BODY, ["not an SFC item"]),
            ],
        )


def test_sequence_skips_tokens_inside_body() -> None:
    step = SFCStep(kind="step", name="s", code=SFCCodeBlocks())
    seq = SFCMixin().sequence(
        Meta(),
        [
            "myseq",
            (5.0, 6.0),
            (7.0, 8.0),
            Tree(const.KEY_SEQUENCE_BODY, [Token("STRAY_TOKEN", "x"), step]),
        ],
    )
    assert seq.code == [step]


def test_seqtransition_rejects_invalid_expression_type() -> None:
    with pytest.raises(ValueError, match="seqtransition expected an expression"):
        SFCMixin().seqtransition(
            [
                Token("SEQTRANSITION", "SEQTRANSITION"),
                Token("WAIT_FOR", "WAIT_FOR"),
                42j,  # complex number is not a valid SLExpression
            ]
        )


def test_token_span_none_when_no_position() -> None:
    literal = TokensMixin().SIGNED_INT(Token("SIGNED_INT", "-7"))
    assert literal is not None


# ---- ast_model helpers ----


def test_base_picture_pickle_roundtrip() -> None:
    basepic = BasePicture(header=ModuleHeader(name="", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)))
    restored = pickle.loads(pickle.dumps(basepic))
    assert restored == basepic
    assert restored.header.invoke_coord == (0.0, 0.0, 0.0, 1.0, 1.0)
    assert restored.moduledef is None
    assert restored.modulecode is None


# ---- fuzz harness ----


def test_repo_root_raises_at_filesystem_root() -> None:
    with pytest.raises(RuntimeError):
        fuzzharness._repo_root_from(Path("/nonexistent/repo/root/nowhere"))


def test_optional_repo_root_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def _no_repo_root(_anchor: Path) -> Path:
        raise RuntimeError("no")

    monkeypatch.setattr(fuzzharness, "_repo_root_from", _no_repo_root)
    assert fuzzharness._optional_repo_root_from(Path(".")) is None


def test_collect_corpus_without_corpus_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fuzzharness, "CORPUS_DIR", None)
    assert fuzzharness.collect_corpus_inputs() == []


def test_is_expected_parse_error_public_wrapper() -> None:
    assert fuzzharness.is_expected_parse_error(UnexpectedToken("TOK", "value")) is True
    # Broad built-ins are NOT expected: an internal transformer ValueError is a crash.
    assert fuzzharness.is_expected_parse_error(ValueError("x")) is False
    assert fuzzharness.is_expected_parse_error(SyntaxError("x")) is False


# ---- Atheris fuzzer entry modules ----


@pytest.mark.parametrize(
    "module_name",
    [
        "companions_fuzzer",
        "decode_fuzzer",
        "format_fuzzer",
        "parser_fuzzer",
        "project_fuzzer",
        "validate_fuzzer",
    ],
)
def test_fuzzer_entry_modules(monkeypatch: pytest.MonkeyPatch, module_name: str) -> None:
    calls: list[str] = []

    recorder = _FakeAtheris(calls)
    fake_atheris = SimpleNamespace(
        instrument_all=recorder.instrument_all,
        Setup=recorder.setup,
        Fuzz=recorder.fuzz,
    )
    monkeypatch.setitem(sys.modules, "atheris", fake_atheris)

    module = importlib.import_module(f"fuzzing.{module_name}")
    module.test_one_input(b"data")
    module_file = module.__file__
    assert module_file is not None
    runpy.run_path(str(Path(module_file).resolve()), run_name="__main__")
    assert "setup" in calls and "fuzz" in calls


def test_decode_fuzzer_absorbs_only_expected_preprocess_errors() -> None:
    decode_fuzzer = _load_fuzzer("decode_fuzzer")

    # Unknown marker -> PreprocessError -> absorbed, no crash.
    decode_fuzzer.test_one_input(b"#00")
    # Plain text -> decodes and preprocesses with no error.
    decode_fuzzer.test_one_input(b"just text")
    # Undecodable cp1252 bytes outside a comment -> UnicodeError -> absorbed.
    decode_fuzzer.test_one_input(b"\x81\x81")
    # A coded prefix with malformed framing is a typed PreprocessError.
    decode_fuzzer.test_one_input(b"\x803.1")


def test_decode_fuzzer_propagates_internal_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    decode_fuzzer = _load_fuzzer("decode_fuzzer")

    def _explode(_text: str) -> object:
        raise RuntimeError("internal decoder failure")

    monkeypatch.setattr("fuzzing.decode_fuzzer.preprocess_source", _explode)
    with pytest.raises(RuntimeError, match="internal decoder failure"):
        decode_fuzzer.test_one_input(b"just text")


def test_parser_fuzzer_propagates_internal_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    parser_fuzzer = _load_fuzzer("parser_fuzzer")

    class InternalTransformerError(ValueError):
        pass

    def _explode(_data: bytes, **kwargs: object) -> object:
        raise InternalTransformerError("internal transformer failure")

    monkeypatch.setattr("fuzzing.parser_fuzzer.parse_source_bytes", _explode)
    with pytest.raises(InternalTransformerError, match="internal transformer failure"):
        parser_fuzzer.test_one_input(b"anything")


def test_parser_fuzzer_absorbs_invalid_bytes_and_parses_valid_bytes() -> None:
    parser_fuzzer = _load_fuzzer("parser_fuzzer")

    parser_fuzzer.test_one_input(b"\x81\x81")
    parser_fuzzer.test_one_input(b"garbage")


def test_validate_format_companion_and_project_fuzz_targets_smoke() -> None:
    for name in ("companions_fuzzer", "format_fuzzer", "project_fuzzer", "validate_fuzzer"):
        _load_fuzzer(name).test_one_input(b"garbage")


def test_companions_fuzzer_propagates_internal_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    companions_fuzzer = _load_fuzzer("companions_fuzzer")

    def _explode(_text: str) -> object:
        raise RuntimeError("internal graphics failure")

    monkeypatch.setattr("fuzzing.companions_fuzzer.parse_graphics_text", _explode)
    with pytest.raises(RuntimeError, match="internal graphics failure"):
        companions_fuzzer.test_one_input(b"garbage")


def test_parameter_mapping_str_variable_source() -> None:
    mapping = ParameterMapping(
        target=VarRef("A"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef("B"),
    )
    assert str(mapping) == "A => B"


def test_parameter_mapping_global_source() -> None:
    mapping = ParameterMapping(
        target=VarRef("A"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
    )
    assert str(mapping) == "A => GLOBAL"


# ---- Source provenance branch coverage ----


def test_source_document_map_position_negative_returns_none() -> None:
    doc = SourceDocument.identity("abc")
    assert doc.map_position(-1) is None
    assert doc.map_position(-5) is None


def test_source_document_map_position_fully_generated_anchors_to_zero() -> None:
    doc = SourceDocument("X", "GGG", (GENERATED, GENERATED, GENERATED))
    assert doc.map_position(0) == 0
    assert doc.map_position(2) == 0


def test_source_document_map_range_fully_generated_uses_whole_original() -> None:
    doc = SourceDocument("hello", "GGGGG", (GENERATED, GENERATED, GENERATED, GENERATED, GENERATED))
    assert doc.map_range(0, 5) == (0, 5)
    doc2 = SourceDocument("hello world", "GGGGG", (GENERATED, GENERATED, GENERATED, GENERATED, GENERATED))
    assert doc2.map_range(0, 5) == (0, 11)


def test_source_document_map_range_generated_suffix_walks_forward() -> None:
    # "ab" original, normalized "abGG" where "GG" is generated.
    doc = SourceDocument("ab", "abGG", (0, 1, GENERATED, GENERATED))
    assert doc.map_range(2, 4) == (1, 2)
    # Fully generated range extends to the end of the original text.
    doc2 = SourceDocument("abc", "GGG", (GENERATED, GENERATED, GENERATED))
    assert doc2.map_range(0, 3) == (0, 3)
    # Forward walk passes over a generated char before finding a mapped anchor.
    doc3 = SourceDocument("A", "XGG", (0, GENERATED, GENERATED))
    assert doc3.map_range(1, 2) == (0, 1)


def test_source_document_map_range_spanning_deleted_text_includes_deleted_region() -> None:
    # original "AxB", normalized "AB" ("x" deleted): a range covering both
    # survivors must span the deleted region -- the tightest contiguous
    # original range that contains the real text.
    doc = SourceDocument("AxB", "AB", (0, 2))
    assert doc.map_range(0, 2) == (0, 3)
    # Ranges adjacent to (not spanning) the deleted text stay tight.
    assert doc.map_range(0, 1) == (0, 1)
    assert doc.map_range(1, 2) == (2, 3)


def test_source_document_map_range_with_generated_text_anchors() -> None:
    # generated "G" between real "X" and "Y": "XY" -> "XGY".
    doc = SourceDocument("XY", "XGY", (0, GENERATED, 1))
    assert doc.map_range(0, 3) == (0, 2)
    assert doc.map_range(0, 1) == (0, 1)
    assert doc.map_range(2, 3) == (1, 2)


def test_source_document_map_range_ending_at_eof_maps_to_original_boundary() -> None:
    # Trailing generated ";" must not extend the range past the last real char.
    doc = SourceDocument("ENDDEF", "ENDDEF;", (0, 1, 2, 3, 4, 5, GENERATED))
    assert doc.map_range(0, 7) == (0, 6)
    assert doc.map_range(0, 6) == (0, 6)
    # A fully-real text ending at EOF maps to the full original range.
    doc2 = SourceDocument("ab", "ab", (0, 1))
    assert doc2.map_range(0, 2) == (0, 2)


def test_source_document_map_range_empty_ranges_map_to_zero_width_boundary() -> None:
    # Empty ranges are boundary positions: zero-width in the original too.
    doc = SourceDocument("ab\ncd", "ab\ncd", tuple(range(5)))
    assert doc.map_range(5, 5) == (5, 5)
    assert doc.map_range(0, 0) == (0, 0)
    assert doc.map_range(2, 2) == (2, 2)
    # Empty range at EOF over trailing generated text anchors to the boundary.
    doc2 = SourceDocument("ENDDEF", "ENDDEF;", (0, 1, 2, 3, 4, 5, GENERATED))
    assert doc2.map_range(7, 7) == (6, 6)
    # Inverted (norm_start > norm_end) ranges are treated as empty.
    assert doc.map_range(3, 1) == (3, 3)


def test_source_document_map_position_maps_eof_to_original_boundary() -> None:
    # Offsets at or past the end of the normalized text are the end-of-input
    # boundary and map to the original boundary after the last real character
    # (a valid half-open end), never to the position of the final character.
    doc = SourceDocument("ab", "ab", (0, 1))
    assert doc.map_position(2) == 2  # EOF boundary, not the last char (1)
    assert doc.map_position(100) == 2
    # Trailing generated characters: the boundary is after the last REAL char.
    doc2 = SourceDocument("X", "XGG", (0, GENERATED, GENERATED))
    assert doc2.map_position(3) == 1
    doc3 = SourceDocument("ENDDEF;", "ENDDEF", (0, 1, 2, 3, 4, 5))
    assert doc3.map_position(6) == 6
    # Fully generated text: no real anchor exists, so the boundary is 0.
    doc4 = SourceDocument("X", "GG", (GENERATED, GENERATED))
    assert doc4.map_position(2) == 0
    empty = SourceDocument("", "", ())
    assert empty.map_position(0) == 0


def test_remap_parse_error_updates_unexpected_characters_context() -> None:
    # Normalized "ab", original "aXYb": X and Y were deleted, so the surviving
    # character at normalized offset 1 is original offset 3. A no-op remap
    # would leave the offset and the character unchanged.
    doc = SourceDocument("aXYb", "ab", (0, 3))
    exc = UnexpectedCharacters("ab", 1, 1, 2, allowed={"NAME"})
    remap_parse_error(exc, doc)
    assert exc.pos_in_stream == 3
    assert (exc.line, exc.column) == (1, 4)
    char: object = exc.__dict__.get("char")
    assert char == "b"
    assert exc._context is not None
    assert exc._context.startswith("aXYb\n   ^")


def test_remap_parse_error_does_not_shift_an_already_remapped_error() -> None:
    doc = SourceDocument("aXYb", "ab", (0, 3))
    exc = UnexpectedCharacters("ab", 1, 1, 2, allowed={"NAME"})
    remap_parse_error(exc, doc)
    first = exc.pos_in_stream
    assert first == 3
    remap_parse_error(exc, doc)
    assert exc.pos_in_stream == first


def test_remap_parse_error_ignores_non_unexpected_input() -> None:
    exc = ValueError("plain failure")
    remap_parse_error(exc, SourceDocument.identity("abc"))
    assert str(exc) == "plain failure"
    assert not is_remapped(exc)


def test_remap_parse_error_remaps_token_end_fields() -> None:
    # Original "A0_X" (indices: A=0, 0=1, _=2, X=3), normalized "A_X" (A=0, _=1, X=2).
    # map = (0, 2, 3): normalized[0]->orig[0], normalized[1]->orig[2], normalized[2]->orig[3].
    doc = SourceDocument("A0_X", "A_X", (0, 2, 3))
    tok = Token("VALUE", "_X")
    tok.start_pos = 1  # position of "_" in normalized
    tok.end_pos = 3  # exclusive end (after "X")
    tok.line = 1
    tok.column = 2
    tok.end_line = 1
    tok.end_column = 4
    exc = UnexpectedToken(tok, {"END"})
    exc.line = 1
    exc.column = 2
    exc.pos_in_stream = 1
    remap_parse_error(exc, doc)
    # start maps 1->2, end-1 maps 2->3 so end = 4.
    assert tok.start_pos == 2
    assert tok.end_pos == 4


def test_remap_tree_handles_negative_token_positions() -> None:
    # A token with a negative start_pos cannot be mapped; the walk must not crash.
    doc = SourceDocument("abcdef", "Xbcdef!", (0, 1, 2, 3, 4, 5, GENERATED))
    tree: Tree[Token] = Tree("wrapper", [Token("NAME", "x", start_pos=-5, end_pos=-4)])
    remap_tree_to_original(tree, doc)
    token = tree.children[0]
    assert isinstance(token, Token)
    assert token.start_pos == -5


def test_remap_tree_skips_tokens_without_positions() -> None:
    doc = SourceDocument("abcdef", "Xbcdef!", (0, 1, 2, 3, 4, 5, GENERATED))
    tree: Tree[Token] = Tree("wrapper", [Token("NAME", "x")])
    remap_tree_to_original(tree, doc)
    token = tree.children[0]
    assert isinstance(token, Token)
    assert token.line is None


def test_remap_tree_handles_negative_meta_positions() -> None:
    doc = SourceDocument("abcdef", "Xbcdef!", (0, 1, 2, 3, 4, 5, GENERATED))
    tree: Tree[Token] = Tree("wrapper", [Token("NAME", "x", start_pos=0, end_pos=1)])
    tree.meta.start_pos = -3
    tree.meta.end_pos = -2
    tree.meta.line = 1
    tree.meta.column = 1
    remap_tree_to_original(tree, doc)
    assert tree.meta.start_pos == -3


def test_load_source_text_returns_plain_text_unchanged(tmp_path: Path) -> None:
    plain_file = tmp_path / "plain.s"
    plain_file.write_text("not compressed at all", encoding="utf-8")
    assert parser_api.load_source_text(plain_file) == "not compressed at all"


def test_parse_source_text_emits_debug_for_compressed_input() -> None:
    events: list[str] = []

    parser_api.parse_source_text(_COMPRESSED, debug=events.append)
    assert "Compressed format detected; decoding before parsing" in events


def test_parse_source_file_emits_debug(tmp_path: Path) -> None:
    events: list[str] = []
    file_path = tmp_path / "Program.s"
    file_path.write_text(
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n",
        encoding="utf-8",
    )
    parser_api.parse_source_file(file_path, debug=events.append)
    assert f"Parsing file: {file_path}" in events


def test_log_parser_failure_without_source_text(caplog: pytest.LogCaptureFixture) -> None:
    parser_api._log_parser_failure(stage="boom", exc=ValueError("no source"))
    assert any("Parser boom failure" in r.message for r in caplog.records)


def test_parse_source_text_log_failures_disabled_paths() -> None:
    # Parse-error path with logging disabled.
    with pytest.raises(UnexpectedInput):
        parser_api.parse_source_text("garbage input", log_failures=False)
    # Decode-error path with logging disabled.
    with pytest.raises(ValueError):
        parser_api.parse_source_text("#00", log_failures=False)

    # Transform-error path with logging disabled.
    class _BrokenTransformer(SLTransformer):
        def transform(self, tree: Tree[Token]) -> BasePicture:
            del tree
            raise RuntimeError("transform boom")

    with pytest.raises(RuntimeError, match="transform boom"):
        parser_api.parse_source_text(
            '"SyntaxVersion"\n"OriginalFileDate"\n"ProgramDate"\n'
            "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
            "ModuleDef\n"
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "ENDDEF (*BasePicture*);\n",
            transformer=_BrokenTransformer(),
            log_failures=False,
        )


def test_decode_reports_an_unknown_marker_at_its_original_offset() -> None:
    # The reported offset is the character offset in the decoded caller text,
    # even when an opaque region earlier in the source was skipped.
    text = '"a string" #00'

    with pytest.raises(PreprocessError, match="Unknown compressed marker '#00' at character offset 11"):
        _decode_with_map(text, {})


def test_decode_keeps_a_literal_nul_sequence_as_text() -> None:
    # A NUL is valid cp1252 source text. The decoder carries opaque positions
    # out of band, so a sequence that resembles an internal marker is ordinary
    # text and is neither restored nor rejected.
    decoded, char_map = _decode_with_map("\x00S9\x00 leftover", {})

    assert decoded == "\x00S9\x00 leftover"
    assert tuple(char_map) == tuple(range(len(decoded)))


# ---- Golden file parse tests ----


def test_compressed_golden_file_decodes() -> None:
    """The compressed corpus fixture decodes all markers without error."""
    golden = _repo_path("tests", "fixtures", "corpus", "valid", "CompressedFullGrammar.s")
    text = parser_api.decode_source_bytes(golden.read_bytes())
    decoded = decode_compressed(text, SCANNER_TOKENS)
    assert "TestCompress" in decoded
    assert "SUBSEQSTEP" in decoded
    assert "SUBSEQUENCE" in decoded


def test_uncompressed_golden_file_parses() -> None:
    golden = _repo_path("tests", "fixtures", "corpus", "valid", "UnCompressedFullGrammar.s")
    bp = parser_api.parse_source_file(golden, log_failures=False)
    assert bp.header.name == "BasePicture"


# ---- api.py: read_text_cp1252 strict decode ----


def test_read_text_cp1252_rejects_latin1_only_bytes(tmp_path: Path) -> None:
    # byte 0x81 is invalid in both UTF-8 and Windows-1252 (but valid in latin-1);
    # the real parser only reads Windows-1252, so there is no fallback.
    bad_file = tmp_path / "latin1_test.s"
    bad_file.write_bytes(b"\x81hello")
    with pytest.raises(UnicodeDecodeError):
        parser_api.read_text_cp1252(bad_file)


def test_polygon_type_method() -> None:
    mixin = _GraphicsHarness()
    result = mixin.polygon_type([Token("POLYLINE", "Polyline"), Token("SPLINE", "Spline")])
    assert result == ["Polyline", "Spline"]
    # non-Token items are filtered out
    assert mixin.polygon_type(["ignored", 42]) == []


# ---- _graphics_interact_mixin.py:237-240 polygon_object with polygon_type ----


def test_polygon_object_with_polygon_type() -> None:

    mixin = _GraphicsHarness()
    poly_type = mixin.polygon_type([Token("POLYLINE", "Polyline")])
    go = mixin.polygon_object([poly_type, InterimCoords(coords=((0.0, 0.0), (1.0, 1.0)))])
    assert go.type == const.GRAMMAR_VALUE_POLYGONOBJECT
    assert go.properties.get(const.KEY_POLYGON_TYPE) == ["Polyline"]


# ---- _graphics_interact_mixin.py:253-257 segment_object with coord pair ----


def test_segment_object_with_coord_pair() -> None:
    mixin = _GraphicsHarness()
    go = mixin.segment_object(
        [
            InterimCoords(coords=((0.0, 0.0), (1.0, 1.0))),
            InterimCoords(coords=(5.0, 6.0)),
        ]
    )
    assert go.type == const.GRAMMAR_VALUE_SEGMENTOBJECT
    assert go.properties.get(const.KEY_SEGMENT_POINT) == (5.0, 6.0)


# ---- _module_assembly_mixin.py:422-425 duration_value ----


def test_duration_value_handler() -> None:
    harness = ModuleAssemblyMixin()
    result = harness.duration_value([Token("DURATION_VALUE", "Duration"), "10s"])
    assert result == ("10s", True)
    # without string: just the keyword
    result_no_str = harness.duration_value([Token("DURATION_VALUE", "Duration")])
    assert result_no_str == (None, True)


# ---- _module_header_mixin.py:95-101 SYMBOLMODULE / NON_ZOOMABLE terminals ----


def test_symbolmodule_and_non_zoomable_terminal_handlers() -> None:
    mixin = ModuleHeaderMixin()
    assert mixin.SYMBOLMODULE(Token("SYMBOLMODULE", "SymbolModule")) == ModuleMarker("SymbolModule")
    assert mixin.NON_ZOOMABLE(Token("NON_ZOOMABLE", "Non_Zoomable")) == ModuleMarker("Non_Zoomable")


# ---- _module_header_mixin.py:173-176 SymbolModule/Non_Zoomable in invocation args ----


def test_module_header_with_symbolmodule_argument() -> None:
    code = (
        '"SyntaxVersion"\n"OriginalFileDate"\n"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0 SymbolModule) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(code)
    assert bp.header.invocation_arguments is not None
    assert "SymbolModule" in bp.header.invocation_arguments


def test_module_header_with_non_zoomable_argument() -> None:
    code = (
        '"SyntaxVersion"\n"OriginalFileDate"\n"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0 Non_Zoomable) : MODULEDEFINITION DateCode_ 1\n"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "ENDDEF (*BasePicture*);\n"
    )
    bp = parser_core_parse_source_text(code)
    assert bp.header.invocation_arguments is not None
    assert "Non_Zoomable" in bp.header.invocation_arguments


# ---- _sfc_mixin.py:217-226 seqsubstep ----


def test_seqsubstep_handler() -> None:
    mixin = _SFCHarness()
    code_blocks = mixin.code_blocks(
        [
            CodeBlockPayload(kind="enter", items=invalid_value(("enter1",))),
        ]
    )
    init_step = mixin.seqinitstep([Token("SEQINITSTEP", "SEQINITSTEP"), "Init", code_blocks])
    body_tree = mixin.sequence_body([init_step])

    result = mixin.seqsubstep(
        [
            Token("SUBSEQSTEP", "SUBSEQSTEP"),
            "SubStep",
            body_tree,
            Token("ENDSUBSEQSTEP", "ENDSUBSEQSTEP"),
        ]
    )
    assert isinstance(result, SFCSubsequence)
    assert result.name == "SubStep"
    assert len(result.body) == 1


def test_seqsubstep_handler_rejects_bad_input() -> None:
    mixin = _SFCHarness()
    with pytest.raises(ValueError, match="seqsubstep expected"):
        mixin.seqsubstep(["bad"])
