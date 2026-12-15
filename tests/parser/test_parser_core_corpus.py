"""Fixture-corpus regression tests.

Each fixture documents one real SattLine feature or edge case (see the header
comment inside the .s file for the language question it pins down). These
tests assert the AST semantics the fixture is meant to preserve, so a fixture
is not just "parses without throwing".
"""

import pytest
from lark.exceptions import UnexpectedInput

from sattline_parser import parse_source_text as parser_core_parse_source_text
from sattline_parser.api import parse_source_file
from sattline_parser.models.ast_model import BasePicture, CodeComment, InteractObject, SFCStep, SFCTransition
from sattline_parser.models.clauses import AssignClause, EnableClause
from sattline_parser.models.expressions import Compare, VarRef
from sattline_parser.models.properties import InteractBodyEntry
from sattline_parser.models.tails import VarTail

from ._parser_core_test_support import _repo_path


def _load_fixture(name: str, subdir: str = "valid") -> BasePicture:
    path = _repo_path("tests", "fixtures", "corpus", subdir, name)
    return parser_core_parse_source_text(path.read_text(encoding="utf-8"))


def _rejects_fixture(subdir: str, name: str) -> None:
    path = _repo_path("tests", "fixtures", "corpus", subdir, name)
    with pytest.raises(UnexpectedInput):
        parser_core_parse_source_text(path.read_text(encoding="utf-8"))


def test_fixture_sfc_unnamed_elements_preserves_none_names() -> None:
    bp = _load_fixture("SFCUnnamedElements.s")
    assert bp.modulecode is not None
    assert bp.modulecode.sequences is not None
    sequence = bp.modulecode.sequences[0]

    init_step = next(node for node in sequence.code if isinstance(node, SFCStep) and node.kind == "init")
    assert init_step.name is None
    assert len(init_step.code.enter) == 1

    transitions = [node for node in sequence.code if isinstance(node, SFCTransition)]
    assert len(transitions) == 2
    assert all(t.name is None for t in transitions)

    step = next(node for node in sequence.code if isinstance(node, SFCStep) and node.kind == "step")
    assert step.name is None
    assert len(step.code.enter) == 1
    assert len(step.code.exit) == 1


def test_fixture_module_def_with_code() -> None:
    bp = _load_fixture("ModuleDefWithCode.s")
    assert bp.moduledef is not None
    assert bp.modulecode is not None
    assert bp.moduledef.clipping_bounds == ((-1.0, -1.0), (1.0, 1.0))
    assert [eq.name for eq in (bp.modulecode.equationblocks or [])] == ["Lower"]


def test_every_valid_fixture_has_a_module_definition() -> None:
    valid = _repo_path("tests", "fixtures", "corpus", "valid")
    for path in sorted(valid.glob("*.s")):
        bp = parse_source_file(path)
        assert bp.moduledef is not None, path.name


def test_fixture_repeated_module_sections_are_preserved_in_order() -> None:
    bp = _load_fixture("RepeatedModuleDefBlocks.s", "edge_cases")
    assert [section.kind for section in bp.sections] == [
        "localvariables",
        "moduledef",
        "modulecode",
        "moduledef",
        "modulecode",
    ]
    assert bp.moduledef is not None
    assert bp.modulecode is not None


def test_fixture_module_code_without_module_def_is_accepted() -> None:
    bp = _load_fixture("ModuleCodeWithoutModuleDef.s", "edge_cases")
    assert bp.moduledef is None
    assert bp.modulecode is not None
    assert [section.kind for section in bp.sections] == ["localvariables", "modulecode"]


def test_fixture_graph_object_enable_tails_keep_tail_content() -> None:
    bp = _load_fixture("GraphObjectEnableTails.s")
    assert bp.moduledef is not None
    text = bp.moduledef.graph_objects[0]
    assert text.type == "TextObject"
    tails = text.properties.get("tails", [])
    assert len(tails) == 6
    assert all(isinstance(tail, Compare) for tail in tails)
    colours = text.properties.get("colours", [])
    colour_repr = repr(colours)
    assert "Colour0" in colour_repr and "Colour1" in colour_repr and "ColourStyle" in colour_repr


def test_fixture_graph_object_shapes_keep_their_types() -> None:
    bp = _load_fixture("GraphObjectShapes.s")
    assert bp.moduledef is not None
    assert [go.type for go in bp.moduledef.graph_objects] == [
        "LineObject",
        "OvalObject",
        "PolygonObject",
        "SegmentObject",
    ]


def _interact_entries(interactor: InteractObject) -> list[InteractBodyEntry]:
    body = interactor.properties.get("body", [])
    assert body is not None
    return list(body)


def test_fixture_interact_enable_tails_keep_assignments_and_enables() -> None:
    bp = _load_fixture("InteractEnableTails.s")
    assert bp.moduledef is not None
    interactors = {io.type: io for io in bp.moduledef.interact_objects}
    assert set(interactors) == {"TextBox_", "ComBut_"}

    # TextBox_: `Variable = 0 : (InputValue > 0)` -- the assignment directive
    # keeps an expression tail.
    text_entries = _interact_entries(interactors["TextBox_"])
    text_assign = next(e for e in text_entries if isinstance(e, AssignClause))
    assert text_assign.name == "Variable"
    text_tail = text_assign.tail
    assert isinstance(text_tail, Compare)
    assert isinstance(text_tail.left, VarRef)
    assert text_tail.left == VarRef(name="InputValue", state=None, span=text_tail.left.span)

    # ComBut_: `Variable = False : InVar_ "EnableFlag"` keeps the quoted symbol
    # as its tail, and `Enable_ = True : InVar_ "ToggleBit"` keeps it too.
    button_entries = _interact_entries(interactors["ComBut_"])
    button_assign = next(e for e in button_entries if isinstance(e, AssignClause))
    assert button_assign.name == "Variable"
    assert button_assign.tail == VarTail("in", "EnableFlag")
    enable = next(e for e in button_entries if isinstance(e, EnableClause))
    assert enable.enabled is True
    assert enable.tail == VarTail("in", "ToggleBit")


def test_fixture_deeply_nested_comments_roundtrip_as_single_comment() -> None:
    path = _repo_path("tests", "fixtures", "corpus", "edge_cases", "DeeplyNestedComments.s")
    bp = parser_core_parse_source_text(path.read_text(encoding="utf-8"))
    assert bp.modulecode is not None
    assert bp.modulecode.equationblocks is not None
    equation = bp.modulecode.equationblocks[0]
    comment_items = [x for x in equation.code if isinstance(x, CodeComment)]
    assert [c.text for c in comment_items] == [
        "(* level1 (* level2 (* level3 (* level4 (* level5 *) level4 *) level3 *) level2 *) level1 *)"
    ]


def test_invalid_fixtures_are_rejected() -> None:
    _rejects_fixture("invalid", "DottedMappingFieldMismatch.s")
    _rejects_fixture("invalid", "GraphObjectsDoubleLayer.s")
    _rejects_fixture("invalid", "UnterminatedComment.s")
    _rejects_fixture("invalid", "CoordInVarTail.s")
    _rejects_fixture("invalid", "PropertyInVarBareName.s")
