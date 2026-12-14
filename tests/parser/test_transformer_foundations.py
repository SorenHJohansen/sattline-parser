"""Focused tests for the shared transformer typing helpers and transform facade."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from lark import Token, Tree
from lark.tree import Meta

from sattline_parser.api import create_parser
from sattline_parser.grammar import constants as const
from sattline_parser.models.ast_model import BasePicture, ModuleTypeInstance, SourceSpan
from sattline_parser.transformer._module_shared import (
    TransformerTree,
    coord_pair,
    flatten_items,
    float_tuple,
    is_item_list,
    is_object_tuple,
    is_token,
    is_tree,
    meta_span,
    submodule_children,
    tree_children,
)
from sattline_parser.transformer.sl_transformer import SLTransformer

from .._typing_support import assert_isinstance
from ._parser_core_test_support import _meta, _module_header


@runtime_checkable
class _TextParser(Protocol):
    """The parser slice needed to build a typed parse tree."""

    def parse(self, text: str) -> Tree[Token]: ...


_SOURCE = (
    '"Syntax version"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: Facade"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_meta_span_reads_lark_meta_and_rejects_missing_fields() -> None:
    positioned = _meta(line=3, column=5, start_pos=10, end_pos=20)

    assert isinstance(positioned, Meta)
    assert meta_span(positioned) == SourceSpan(start=10, end=20, line=3, column=5)
    assert meta_span(None) is None
    assert meta_span(Meta()) is None
    assert meta_span(_meta(line=3, column=5)) is None


def test_tree_guards_and_children_extraction() -> None:
    token = Token(const.TOKEN_NAME, "Value")
    child: TransformerTree = Tree("child", [1])
    tree: TransformerTree = Tree("root", ["text", token, child, [2]])

    assert is_tree(tree) is True
    assert is_tree("text") is False
    assert is_token(token) is True
    assert is_token("Value") is False
    assert is_item_list([1]) is True
    assert is_item_list((1,)) is False
    assert is_object_tuple((1,)) is True
    assert is_object_tuple([1]) is False

    children = tree_children(tree)
    assert children == ["text", token, child, [2]]
    assert children[1] is token


def test_flatten_items_walks_nested_lists_and_module_body_trees() -> None:
    nested_body: TransformerTree = Tree(const.TREE_TAG_BASE_MODULE_BODY, ["gamma"])
    body: TransformerTree = Tree(const.TREE_TAG_MODULE_BODY, ["beta", nested_body])
    other_tree: TransformerTree = Tree("other", ["kept"])

    assert list(flatten_items([["alpha"], body, other_tree])) == ["alpha", "beta", "gamma", other_tree]


def test_submodule_children_accepts_nested_lists_and_invocations() -> None:
    instance = ModuleTypeInstance(header=_module_header("Child"), moduletype_name="ChildType")

    assert submodule_children([["ignored", instance], instance]) == [instance, instance]


def test_numeric_tuple_helpers_reject_malformed_shapes() -> None:
    assert float_tuple((1, 2, 3), 2) == (1.0, 2.0)
    assert float_tuple((1, 2, 3, 4, 5), 5) == (1.0, 2.0, 3.0, 4.0, 5.0)
    assert float_tuple((1, 2), 5) is None
    assert float_tuple((1, "2"), 2) is None
    assert float_tuple("12", 2) is None
    assert coord_pair((3, 4, 5)) == (3.0, 4.0)
    assert coord_pair((3,)) is None


def test_transform_facade_returns_base_picture() -> None:
    tree = assert_isinstance(create_parser(), _TextParser).parse(_SOURCE)

    picture = SLTransformer().transform(tree)

    assert isinstance(picture, BasePicture)
    assert picture.program_name == "Facade"
