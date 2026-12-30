"""Declaration revision facts over synthetic SattLine sources."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest

import sattline_parser
from sattline_parser import api, declaration_revisions, parse_source_text
from sattline_parser import revisions as revisions_module
from sattline_parser.models.ast_model import BasePicture, DataType, ModuleSection, SourceSpan
from sattline_parser.revisions import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionInventory,
    RevisionComparisonStatus,
    RevisionFallbackReason,
    RevisionUnitContext,
    UnitKind,
    compare_declaration_revisions,
    declaration_group_key,
)

_FULL_BODY = (
    "TYPEDEFINITIONS",
    "   OuterRec = RECORD DateCode_ 2",
    "      Field: integer;",
    "   ENDDEF (*outer rec*);",
    "TYPEDEFINITIONS",
    "   OuterType = MODULEDEFINITION DateCode_ 3",
    "   TYPEDEFINITIONS",
    "      InnerRec = RECORD DateCode_ 4",
    "         InnerField: integer;",
    "      ENDDEF (*inner rec*);",
    "   SUBMODULES",
    "      InnerInst Invocation : OuterType (P => 1);",
    "   ENDDEF (*outer type*);",
    "SUBMODULES",
    "   SingleA Invocation : MODULEDEFINITION DateCode_ 5",
    "   TYPEDEFINITIONS",
    "      DeepRec = RECORD DateCode_ 6",
    "         Deep: integer;",
    "      ENDDEF (*deep*);",
    "   ENDDEF (*single*);",
    "   FrameA Invocation : MODULEDEFINITION DateCode_ 7 (Frame_Module)",
    "   ENDDEF (*frame*);",
    "   InstA Invocation : OuterType (P => 1, Q => Source);",
)


def _source(
    body: tuple[str, ...] = (),
    *,
    name: str = "RevisionFacts",
    base_datecode: int | None = 1,
    newline: str = "\n",
    before_base: tuple[str, ...] = (),
) -> str:
    datecode = "" if base_datecode is None else f" DateCode_ {base_datecode}"
    lines = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        f'"Program date: ---, name: {name}"',
        *before_base,
        f"BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION{datecode}",
        *body,
        "ENDDEF (*BasePicture*);",
    ]
    return newline.join(lines) + newline


def _record_body(
    entries: tuple[tuple[str, int | None], ...],
    *,
    trailing_comments: tuple[str, ...] = (),
) -> tuple[str, ...]:
    lines: list[str] = []
    for index, (name, datecode) in enumerate(entries):
        suffix = "" if datecode is None else f" DateCode_ {datecode}"
        comment = trailing_comments[index] if index < len(trailing_comments) else f"(*{name}*)"
        lines.extend(
            [
                "TYPEDEFINITIONS",
                f"   {name} = RECORD{suffix}",
                "      Field: integer;",
                f"   ENDDEF {comment};",
            ]
        )
    return tuple(lines)


def _parse(source: str) -> BasePicture:
    return parse_source_text(source, log_failures=False)


def _record_inventory(
    entries: tuple[tuple[str, int | None], ...],
    *,
    context: RevisionUnitContext | None = None,
) -> DeclarationRevisionInventory:
    source = _source(_record_body(entries))
    return declaration_revisions(_parse(source), source, context=context)


def _by_name(inventory: DeclarationRevisionInventory, name: str) -> list[DeclarationRevision]:
    return [revision for revision in inventory.revisions if revision.name == name]


def _one(inventory: DeclarationRevisionInventory, name: str) -> DeclarationRevision:
    matches = _by_name(inventory, name)
    assert len(matches) == 1
    return matches[0]


def test_all_declaration_kinds_nested_sections_and_context() -> None:
    context = RevisionUnitContext(
        owner_key="Main",
        owner_spelling="Main",
        library_key="Lib",
        library_spelling="lib",
        file_name="Main.s",
        source_key="lib/Main.s",
        unit_kind=UnitKind.PROGRAM,
    )
    source = _source(_FULL_BODY)
    inventory = declaration_revisions(_parse(source), source, context=context)

    assert [revision.kind for revision in inventory.revisions] == [
        DeclarationKind.BASE_PICTURE,
        DeclarationKind.RECORD,
        DeclarationKind.MODULE_TYPE,
        DeclarationKind.RECORD,
        DeclarationKind.MODULE_INSTANCE,
        DeclarationKind.MODULE,
        DeclarationKind.RECORD,
        DeclarationKind.FRAME_MODULE,
        DeclarationKind.MODULE_INSTANCE,
    ]
    assert [revision.name for revision in inventory.revisions] == [
        "BasePicture",
        "OuterRec",
        "OuterType",
        "InnerRec",
        "InnerInst",
        "SingleA",
        "DeepRec",
        "FrameA",
        "InstA",
    ]
    assert inventory.context == context
    assert inventory.complete
    for revision in inventory.revisions:
        assert revision.context == context
        assert revision.owner_key == "MAIN"
        assert revision.owner_spelling == "Main"
        assert revision.library_key == "LIB"
        assert revision.library_spelling == "lib"
        assert revision.file_name == "Main.s"
        assert revision.source_key == "lib/Main.s"
        assert revision.unit_kind is UnitKind.PROGRAM
        assert revision.complete
        assert revision.duplicate is False
        assert revision.datecode_conflict is DatecodeConflictState.NONE
        assert revision.full_range is not None
        assert revision.end_line is not None
        assert revision.end_column is not None
        assert 0 <= revision.full_range.start < revision.full_range.end <= len(source)
        if revision.kind is DeclarationKind.MODULE_INSTANCE:
            assert revision.datecode is None
            assert revision.effective_datecode is None
            assert revision.datecode_presence is DatecodePresence.NOT_APPLICABLE
            assert revision.moduletype_name == "OuterType"
            assert revision.identity.instance_type_key == "OUTERTYPE"
            assert revision.identity.instance_type_spelling == "OuterType"
            assert len(revision.identity_key) == 6
            assert revision.trusted_for_reuse is False
        else:
            assert revision.datecode is not None
            assert revision.effective_datecode == revision.datecode
            assert revision.datecode_presence is DatecodePresence.PRESENT
            assert revision.moduletype_name is None
            assert revision.identity.instance_type_key is None
            assert revision.identity.instance_type_spelling is None
            assert len(revision.identity_key) == 5
            assert revision.trusted_for_reuse is True


def test_declaration_paths_and_inventory_views() -> None:
    source = _source(_FULL_BODY)
    inventory = declaration_revisions(_parse(source), source)
    assert [revision.identity.path_spelling for revision in inventory.revisions] == [
        (),
        ("TypeDef:OuterRec",),
        ("TypeDef:OuterType",),
        ("TypeDef:OuterType", "TypeDef:InnerRec"),
        ("TypeDef:OuterType", "InnerInst"),
        ("SingleA",),
        ("SingleA", "TypeDef:DeepRec"),
        ("FrameA",),
        ("InstA",),
    ]
    assert [revision.identity.path_key for revision in inventory.revisions] == [
        (),
        ("TYPEDEF:OUTERREC",),
        ("TYPEDEF:OUTERTYPE",),
        ("TYPEDEF:OUTERTYPE", "TYPEDEF:INNERREC"),
        ("TYPEDEF:OUTERTYPE", "INNERINST"),
        ("SINGLEA",),
        ("SINGLEA", "TYPEDEF:DEEPREC"),
        ("FRAMEA",),
        ("INSTA",),
    ]
    for revision in inventory.revisions:
        assert revision.identity.qualified_path_key == tuple((segment, 0) for segment in revision.identity.path_key)
    inst = _one(inventory, "InstA")
    assert inst.display_path == "InstA"
    assert inst.module_path == "InstA"
    inner_rec = _one(inventory, "InnerRec")
    assert inner_rec.display_path == "TypeDef:OuterType.TypeDef:InnerRec"
    assert inner_rec.module_path == "TypeDef:OuterType/TypeDef:InnerRec"
    assert inventory.by_identity_key[inner_rec.identity_key] == inner_rec
    assert [item.name for item in inventory.duplicates] == []
    assert [item.name for item in inventory.conflicts] == []


def test_effective_datecodes_reduce_at_threshold_and_preserve_written_values() -> None:
    below = _record_inventory((("Rec", 1_999_999_999),))
    at_threshold = _record_inventory((("Rec", 2_000_000_000),))
    above_a = _record_inventory((("Rec", 2_000_000_007),))
    above_b = _record_inventory((("Rec", 2_000_000_008),))
    plain_seven = _record_inventory((("Rec", 7),))

    below_rec = _one(below, "Rec")
    at_rec = _one(at_threshold, "Rec")
    above_rec = _one(above_a, "Rec")
    assert below_rec.datecode == 1_999_999_999
    assert below_rec.effective_datecode == 1_999_999_999
    assert at_rec.datecode == 2_000_000_000
    assert at_rec.effective_datecode == 0
    assert above_rec.datecode == 2_000_000_007
    assert above_rec.effective_datecode == 7

    equal = compare_declaration_revisions(_one(plain_seven, "Rec"), above_rec)
    assert equal.status is RevisionComparisonStatus.UNCHANGED
    assert equal.reason is None
    assert equal.before is not None and equal.before.datecode == 7
    assert equal.after is not None and equal.after.datecode == 2_000_000_007
    assert equal.unchanged and not equal.changed and not equal.fallback

    changed = compare_declaration_revisions(above_rec, _one(above_b, "Rec"))
    assert changed.status is RevisionComparisonStatus.CHANGED
    assert changed.reason is None
    assert changed.changed

    above_source = _source(_record_body((("Rec", 2_000_000_007),)))
    above_inventory = declaration_revisions(_parse(above_source), above_source)
    threshold_inventory = _record_inventory((("Rec", 2_000_000_007),))
    assert _one(above_inventory, "Rec").identity_key == _one(threshold_inventory, "Rec").identity_key


def test_case_insensitive_identity_preserves_display_spelling() -> None:
    old_source = _source(
        (
            "TYPEDEFINITIONS",
            "   OuterRec = RECORD DateCode_ 1",
            "      Field: integer;",
            "   ENDDEF (*outer*);",
            "SUBMODULES",
            "   Child Invocation : MODULEDEFINITION DateCode_ 1",
            "   ENDDEF (*child*);",
        )
    )
    new_source = _source(
        (
            "TYPEDEFINITIONS",
            "   OUTERREC = RECORD DateCode_ 1",
            "      Field: integer;",
            "   ENDDEF (*outer*);",
            "SUBMODULES",
            "   child Invocation : MODULEDEFINITION DateCode_ 1",
            "   ENDDEF (*child*);",
        )
    )
    old_context = RevisionUnitContext(
        owner_key="Main",
        owner_spelling="Main",
        library_key="Lib",
        library_spelling="Lib",
        file_name="Main.s",
        source_key="Lib/Main.s",
    )
    new_context = RevisionUnitContext(
        owner_key="mAiN",
        owner_spelling="main",
        library_key="lIb",
        library_spelling="lib",
        file_name="Main.s",
        source_key="lib/Main.s",
    )
    old_inventory = declaration_revisions(_parse(old_source), old_source, context=old_context)
    new_inventory = declaration_revisions(_parse(new_source), new_source, context=new_context)

    for old_name, new_name in (("OuterRec", "OUTERREC"), ("Child", "child")):
        old_rev = _one(old_inventory, old_name)
        new_rev = _one(new_inventory, new_name)
        assert old_rev.identity_key == new_rev.identity_key
        assert old_rev.identity == new_rev.identity
        assert old_rev.name == old_name
        assert new_rev.name == new_name
        assert old_rev.display_path != new_rev.display_path
        assert old_rev.owner_spelling == "Main"
        assert new_rev.owner_spelling == "main"
        comparison = compare_declaration_revisions(old_rev, new_rev)
        assert comparison.status is RevisionComparisonStatus.UNCHANGED

    old_child = _one(old_inventory, "Child")
    new_child = _one(new_inventory, "child")
    assert old_child.moduletype_name is None
    assert old_child.identity.path_spelling == ("Child",)
    assert new_child.identity.path_spelling == ("child",)
    assert old_child.identity.path_key == ("CHILD",)

    # Instance identity also folds its module type name while keeping spelling.
    old_inst_source = _source(("SUBMODULES", "   Inst Invocation : TypeA (P => 1);"))
    new_inst_source = _source(("SUBMODULES", "   inst Invocation : typea (P => 1);"))
    old_inst = _one(declaration_revisions(_parse(old_inst_source), old_inst_source), "Inst")
    new_inst = _one(declaration_revisions(_parse(new_inst_source), new_inst_source), "inst")
    assert old_inst.identity_key == new_inst.identity_key
    assert old_inst.moduletype_name == "TypeA"
    assert new_inst.moduletype_name == "typea"
    assert old_inst.identity.instance_type_spelling == "TypeA"
    assert new_inst.identity.instance_type_spelling == "typea"


def test_duplicate_and_conflict_groups_mark_every_member_without_winner() -> None:
    conflict_inventory = _record_inventory((("Rec", 1), ("rec", 2)))
    members = _by_name(conflict_inventory, "Rec") + _by_name(conflict_inventory, "rec")
    assert len(members) == 2
    assert {member.name for member in members} == {"Rec", "rec"}
    for member in members:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.CONFLICT
        assert member.occurrence_count == 2
        assert member.trusted_for_reuse is False
    assert sorted(member.occurrence_index for member in members) == [0, 1]
    assert len(conflict_inventory.conflicts) == 2
    assert len(conflict_inventory.duplicates) == 2
    conflict_comparison = compare_declaration_revisions(members[0], members[0])
    assert conflict_comparison.status is RevisionComparisonStatus.FALLBACK
    assert conflict_comparison.reason is RevisionFallbackReason.CONFLICT
    different_occurrences = compare_declaration_revisions(members[0], members[1])
    assert different_occurrences.reason is RevisionFallbackReason.IDENTITY_MISMATCH

    same_datecode = _record_inventory((("Rec", 1), ("REC", 1)))
    duplicate_members = _by_name(same_datecode, "Rec") + _by_name(same_datecode, "REC")
    assert len(duplicate_members) == 2
    for member in duplicate_members:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.NONE
        assert member.trusted_for_reuse is False
    duplicate_comparison = compare_declaration_revisions(duplicate_members[0], duplicate_members[0])
    assert duplicate_comparison.status is RevisionComparisonStatus.FALLBACK
    assert duplicate_comparison.reason is RevisionFallbackReason.DUPLICATE

    absent_only = _record_inventory((("Rec", None),))
    absent = _one(absent_only, "Rec")
    assert absent.datecode is None
    assert absent.effective_datecode is None
    assert absent.datecode_presence is DatecodePresence.ABSENT
    assert absent.duplicate is False
    assert absent.datecode_conflict is DatecodeConflictState.NONE
    assert absent.complete is True
    assert absent.trusted_for_reuse is False
    assert compare_declaration_revisions(absent, absent).reason is RevisionFallbackReason.ABSENT_DATECODE

    mixed = _record_inventory((("Rec", None), ("rec", 1)))
    mixed_members = _by_name(mixed, "Rec") + _by_name(mixed, "rec")
    assert [member.duplicate for member in mixed_members] == [True, True]
    assert [member.datecode_conflict for member in mixed_members] == [
        DatecodeConflictState.NONE,
        DatecodeConflictState.NONE,
    ]
    assert [member.datecode_presence for member in mixed_members] == [
        DatecodePresence.ABSENT,
        DatecodePresence.PRESENT,
    ]


def test_duplicate_names_in_different_owners_and_libraries_stay_distinct() -> None:
    source = _source(_record_body((("Rec", 3),)))
    owner_a = declaration_revisions(
        _parse(source),
        source,
        context=RevisionUnitContext(owner_key="A", owner_spelling="A", library_key="L", library_spelling="L"),
    )
    owner_b = declaration_revisions(
        _parse(source),
        source,
        context=RevisionUnitContext(owner_key="B", owner_spelling="B", library_key="L", library_spelling="L"),
    )
    library_b = declaration_revisions(
        _parse(source),
        source,
        context=RevisionUnitContext(owner_key="A", owner_spelling="A", library_key="M", library_spelling="M"),
    )
    a = _one(owner_a, "Rec")
    b = _one(owner_b, "Rec")
    other_library = _one(library_b, "Rec")
    for revision in (a, b, other_library):
        assert revision.duplicate is False
        assert revision.trusted_for_reuse is True
    assert a.identity_key != b.identity_key
    assert a.identity_key != other_library.identity_key
    mismatch = compare_declaration_revisions(a, b)
    assert mismatch.status is RevisionComparisonStatus.FALLBACK
    assert mismatch.reason is RevisionFallbackReason.IDENTITY_MISMATCH


def test_module_group_keys_keep_names_with_an_empty_qualified_path() -> None:
    first = declaration_group_key(
        owner_key="Main",
        library_key=None,
        unit_kind=UnitKind.PROGRAM,
        kind=DeclarationKind.MODULE,
        name="First",
    )
    second = declaration_group_key(
        owner_key="Main",
        library_key=None,
        unit_kind=UnitKind.PROGRAM,
        kind=DeclarationKind.MODULE,
        name="Second",
    )
    assert first != second


def test_sibling_module_and_instance_occurrences_follow_scopes() -> None:
    source = _source(
        (
            "TYPEDEFINITIONS",
            "   TypeA = MODULEDEFINITION DateCode_ 1",
            "   ENDDEF (*TypeA*);",
            "TYPEDEFINITIONS",
            "   TypeB = MODULEDEFINITION DateCode_ 2",
            "   ENDDEF (*TypeB*);",
            "SUBMODULES",
            "   Child Invocation : MODULEDEFINITION DateCode_ 3",
            "   ENDDEF (*child one*);",
            "   child Invocation : MODULEDEFINITION DateCode_ 4",
            "   ENDDEF (*child two*);",
            "   Mix Invocation : MODULEDEFINITION DateCode_ 5",
            "   ENDDEF (*mix single*);",
            "   Mix Invocation : MODULEDEFINITION DateCode_ 6 (Frame_Module)",
            "   ENDDEF (*mix frame*);",
            "   Inst Invocation : TypeA (P => 1);",
            "   Inst Invocation : TypeA (P => 2);",
            "   Inst Invocation : TypeB (P => 1);",
        )
    )
    inventory = declaration_revisions(_parse(source), source)
    children = [revision for revision in inventory.revisions if revision.name.lower() == "child"]
    assert len(children) == 2
    assert [child.identity.path_key for child in children] == [("CHILD",), ("CHILD",)]
    assert [child.identity.qualified_path_key for child in children] == [
        (("CHILD", 0),),
        (("CHILD", 1),),
    ]
    assert children[0].identity_key != children[1].identity_key
    for child in children:
        assert child.duplicate is False
        assert child.datecode_conflict is DatecodeConflictState.NONE
        assert child.occurrence_count == 1
        assert child.trusted_for_reuse is True

    mixes = [revision for revision in inventory.revisions if revision.name == "Mix"]
    assert len(mixes) == 2
    assert [mix.kind for mix in mixes] == [
        DeclarationKind.MODULE,
        DeclarationKind.FRAME_MODULE,
    ]
    assert [mix.identity.qualified_path_key for mix in mixes] == [
        (("MIX", 0),),
        (("MIX", 1),),
    ]
    for mix in mixes:
        assert mix.duplicate is False
        assert mix.datecode_conflict is DatecodeConflictState.NONE
        assert mix.trusted_for_reuse is True

    instances = [revision for revision in inventory.revisions if revision.name == "Inst"]
    assert len(instances) == 3
    assert [inst.identity.qualified_path_key for inst in instances] == [
        (("INST", 0),),
        (("INST", 1),),
        (("INST", 2),),
    ]
    type_a = [inst for inst in instances if inst.moduletype_name == "TypeA"]
    type_b = [inst for inst in instances if inst.moduletype_name == "TypeB"]
    assert len(type_a) == 2 and len(type_b) == 1
    for inst in instances:
        assert inst.duplicate is False
        assert inst.occurrence_count == 1
        assert inst.datecode_conflict is DatecodeConflictState.NONE
        assert inst.datecode_presence is DatecodePresence.NOT_APPLICABLE
        assert inst.trusted_for_reuse is False
    assert type_a[0].identity_key != type_a[1].identity_key
    assert type_a[0].identity_key != type_b[0].identity_key


def test_same_named_parents_and_children_have_qualified_identities() -> None:
    def source_for(child_datecodes: tuple[int, ...]) -> str:
        lines = ["SUBMODULES"]
        for index, child_datecode in enumerate(child_datecodes):
            lines.extend(
                [
                    f"   CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ {index + 1}",
                    "   SUBMODULES",
                    f"      L1 Invocation : MODULEDEFINITION DateCode_ {child_datecode} (Frame_Module)",
                    "      ENDDEF (*L1*);",
                    f"   ENDDEF (*parent {index}*);",
                ]
            )
        return _source(tuple(lines))

    def children_of(inventory: DeclarationRevisionInventory) -> list[DeclarationRevision]:
        return [revision for revision in inventory.revisions if revision.name == "L1"]

    source = source_for((11, 12, 13, 14))
    inventory = declaration_revisions(_parse(source), source)
    parents = [revision for revision in inventory.revisions if revision.name == "CHANGELOG1"]
    children = children_of(inventory)
    assert len(parents) == len(children) == 4
    assert [parent.identity.qualified_path_key for parent in parents] == [
        (("CHANGELOG1", index),) for index in range(4)
    ]
    assert [child.identity.qualified_path_key for child in children] == [
        (("CHANGELOG1", index), ("L1", 0)) for index in range(4)
    ]
    assert {parent.identity.path_key for parent in parents} == {("CHANGELOG1",)}
    assert {child.identity.path_key for child in children} == {("CHANGELOG1", "L1")}
    assert len({parent.identity_key for parent in parents}) == 4
    assert len({child.identity_key for child in children}) == 4
    for revision in (*parents, *children):
        assert revision.duplicate is False
        assert revision.datecode_conflict is DatecodeConflictState.NONE
        assert revision.occurrence_count == 1
        assert revision.trusted_for_reuse is True

    same_children = children_of(declaration_revisions(_parse(source), source))
    for before, after in zip(children, same_children, strict=True):
        assert compare_declaration_revisions(before, after).status is RevisionComparisonStatus.UNCHANGED

    changed_source = source_for((11, 99, 13, 14))
    changed_children = children_of(declaration_revisions(_parse(changed_source), changed_source))
    assert [
        compare_declaration_revisions(before, after).status
        for before, after in zip(children, changed_children, strict=True)
    ] == [
        RevisionComparisonStatus.UNCHANGED,
        RevisionComparisonStatus.CHANGED,
        RevisionComparisonStatus.UNCHANGED,
        RevisionComparisonStatus.UNCHANGED,
    ]

    expanded_source = source_for((99, 11, 12, 13, 14))
    expanded_children = children_of(declaration_revisions(_parse(expanded_source), expanded_source))
    shifted = compare_declaration_revisions(children[0], expanded_children[1])
    assert shifted.status is RevisionComparisonStatus.FALLBACK
    assert shifted.reason is RevisionFallbackReason.IDENTITY_MISMATCH


def test_record_duplicates_are_unit_wide_across_nesting() -> None:
    source = _source(
        (
            "TYPEDEFINITIONS",
            "   Shared = RECORD DateCode_ 1",
            "      TopField: integer;",
            "   ENDDEF (*top*);",
            "TYPEDEFINITIONS",
            "   Holder = MODULEDEFINITION DateCode_ 2",
            "   TYPEDEFINITIONS",
            "      shared = RECORD DateCode_ 3",
            "         NestedField: integer;",
            "      ENDDEF (*nested*);",
            "   ENDDEF (*holder*);",
        )
    )
    inventory = declaration_revisions(_parse(source), source)
    shared = [revision for revision in inventory.revisions if revision.name.lower() == "shared"]
    assert len(shared) == 2
    assert shared[0].identity.path_key == ("TYPEDEF:SHARED",)
    assert shared[1].identity.path_key == ("TYPEDEF:HOLDER", "TYPEDEF:SHARED")
    assert shared[0].identity_key != shared[1].identity_key
    for member in shared:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.CONFLICT
        assert member.occurrence_count == 2
        assert member.trusted_for_reuse is False


def test_comment_and_formatting_changes_with_new_datecode_compare_changed() -> None:
    old_body = (
        "TYPEDEFINITIONS",
        "   Rec = RECORD DateCode_ 1",
        "      Field: integer;",
        "   ENDDEF (*old trailing*);",
    )
    new_body = (
        "TYPEDEFINITIONS",
        "   Rec = RECORD DateCode_ 2",
        "      Field: integer;",
        "   ENDDEF (*new trailing comment*);",
    )
    formatted_body = (
        "TYPEDEFINITIONS",
        "   Rec = RECORD DateCode_ 3",
        "      Field:   integer;",
        "   ENDDEF (*new trailing comment*);",
    )
    old_source = _source(old_body)
    new_source = _source(new_body)
    formatted_source = _source(formatted_body)
    old_rec = _one(declaration_revisions(_parse(old_source), old_source), "Rec")
    new_rec = _one(declaration_revisions(_parse(new_source), new_source), "Rec")
    formatted_rec = _one(declaration_revisions(_parse(formatted_source), formatted_source), "Rec")

    assert old_rec.identity_key == new_rec.identity_key == formatted_rec.identity_key
    for revision, source, expected in (
        (old_rec, old_source, "ENDDEF (*old trailing*);"),
        (new_rec, new_source, "ENDDEF (*new trailing comment*);"),
        (formatted_rec, formatted_source, "Field:   integer;"),
    ):
        assert revision.full_range is not None
        span_text = source[revision.full_range.start : revision.full_range.end]
        assert span_text.startswith("Rec = RECORD")
        assert expected in span_text
        assert span_text.endswith(";")
    assert old_rec.end_line == new_rec.end_line
    assert old_rec.end_column != new_rec.end_column
    assert old_rec.full_range != new_rec.full_range
    assert compare_declaration_revisions(old_rec, new_rec).status is RevisionComparisonStatus.CHANGED
    assert compare_declaration_revisions(new_rec, formatted_rec).status is RevisionComparisonStatus.CHANGED

    relocated_source = _source(new_body, before_base=("",))
    relocated_rec = _one(declaration_revisions(_parse(relocated_source), relocated_source), "Rec")
    assert relocated_rec.identity_key == new_rec.identity_key
    assert relocated_rec.full_range is not None and new_rec.full_range is not None
    assert relocated_rec.full_range.start > new_rec.full_range.start
    assert relocated_rec.full_range.end > new_rec.full_range.end
    assert relocated_rec.end_line == (new_rec.end_line or 0) + 1
    assert relocated_rec.end_column == new_rec.end_column
    assert compare_declaration_revisions(new_rec, relocated_rec).status is RevisionComparisonStatus.UNCHANGED


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_crlf_and_lone_cr_end_positions(newline: str) -> None:
    source = _source(_record_body((("Rec", 2),)), newline=newline)
    inventory = declaration_revisions(_parse(source), source)
    rec = _one(inventory, "Rec")
    lines = source.split(newline)
    enddef_line_index = next(index for index, line in enumerate(lines) if line == "   ENDDEF (*Rec*);")
    assert rec.full_range is not None
    assert source[rec.full_range.start : rec.full_range.end].endswith("   ENDDEF (*Rec*);")
    assert rec.end_line == enddef_line_index + 1
    assert rec.end_column == len("   ENDDEF (*Rec*);") + 1
    assert rec.complete is True
    assert rec.trusted_for_reuse is True


def test_incomplete_ranges_force_fallback() -> None:
    source = _source(_record_body((("Rec", 4),)))
    picture = _parse(source)
    well_formed = _one(declaration_revisions(picture, source), "Rec")
    assert well_formed.complete and well_formed.full_range is not None

    invalid_spans: list[SourceSpan | None] = [
        None,
        SourceSpan(start=0, end=len(source) + 5, line=1, column=1),
        SourceSpan(start=-1, end=4, line=1, column=1),
        SourceSpan(start=10, end=5, line=1, column=1),
        SourceSpan(start=10, end=10, line=1, column=1),
        SourceSpan(start=0, end=4, line=0, column=1),
        SourceSpan(start=0, end=4, line=1, column=0),
    ]
    for span in invalid_spans:
        incomplete_picture = dataclasses.replace(picture, full_range=span)
        inventory = declaration_revisions(incomplete_picture, source)
        base = _one(inventory, "BasePicture")
        assert base.full_range == span
        assert base.complete is False
        assert base.range_complete is False
        assert base.end_line is None
        assert base.end_column is None
        assert base.trusted_for_reuse is False
        rec = _one(inventory, "Rec")
        assert rec.complete is True
        comparison = compare_declaration_revisions(base, base)
        assert comparison.status is RevisionComparisonStatus.FALLBACK
        assert comparison.reason is RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE

    section = picture.sections[0]
    record = section.declarations[0]
    assert isinstance(record, DataType)
    broken_record = dataclasses.replace(record, declaration_span=None)
    broken_section = dataclasses.replace(section, declarations=[broken_record])
    broken_picture = dataclasses.replace(picture, sections=[broken_section])
    broken_inventory = declaration_revisions(broken_picture, source)
    broken = _one(broken_inventory, "Rec")
    assert broken.full_range is None
    assert broken.complete is False
    assert broken.trusted_for_reuse is False
    assert compare_declaration_revisions(well_formed, broken).reason is RevisionFallbackReason.INCOMPLETE_SOURCE_RANGE

    minimal_source = _source(("TYPEDEFINITIONS", "   Empty = RECORD DateCode_ 1", "   ENDDEF (*e*);"))
    minimal_picture = _parse(minimal_source)
    section = minimal_picture.sections[0]
    record = section.declarations[0]
    out_of_bounds_record = dataclasses.replace(
        record,
        declaration_span=SourceSpan(start=0, end=len(minimal_source) + 1, line=1, column=1),
    )
    rebuilt = BasePicture(
        header=minimal_picture.header,
        datecode=minimal_picture.datecode,
        full_range=minimal_picture.full_range,
        sections=[
            ModuleSection(
                kind="definitions",
                definitions_kind="record",
                declarations=[out_of_bounds_record],
            )
        ],
    )
    broken_out_of_bounds = _one(declaration_revisions(rebuilt, minimal_source), "Empty")
    assert broken_out_of_bounds.complete is False
    assert broken_out_of_bounds.end_line is None
    assert broken_out_of_bounds.trusted_for_reuse is False


def test_comparison_fallback_reasons_and_not_applicable_instance() -> None:
    instance_source = _source(("SUBMODULES", "   Inst Invocation : TypeA;"))
    instance_a = _one(declaration_revisions(_parse(instance_source), instance_source), "Inst")
    instance_b_source = _source(
        ("SUBMODULES", "   Inst Invocation : TypeA;"),
        base_datecode=2,
    )
    instance_b = _one(declaration_revisions(_parse(instance_b_source), instance_b_source), "Inst")
    assert instance_a.identity_key == instance_b.identity_key
    assert instance_a.datecode_presence is DatecodePresence.NOT_APPLICABLE
    instance_comparison = compare_declaration_revisions(instance_a, instance_b)
    assert instance_comparison.status is RevisionComparisonStatus.FALLBACK
    assert instance_comparison.reason is RevisionFallbackReason.DATECODE_NOT_APPLICABLE

    record_source = _source(_record_body((("Rec", 1),)))
    record_rev = _one(declaration_revisions(_parse(record_source), record_source), "Rec")
    moduletype_source = _source(
        (
            "TYPEDEFINITIONS",
            "   Rec = MODULEDEFINITION DateCode_ 1",
            "   ENDDEF (*rec type*);",
        )
    )
    moduletype_rev = _one(declaration_revisions(_parse(moduletype_source), moduletype_source), "Rec")
    mismatch = compare_declaration_revisions(record_rev, moduletype_rev)
    assert mismatch.status is RevisionComparisonStatus.FALLBACK
    assert mismatch.reason is RevisionFallbackReason.IDENTITY_MISMATCH


def test_occurrence_identity_mapping_and_non_declarations() -> None:
    source = _source(_record_body((("Rec", 1), ("Rec", 2))))
    inventory = declaration_revisions(_parse(source), source)
    duplicates = _by_name(inventory, "Rec")
    assert len(duplicates) == 2
    assert duplicates[0].duplicate is True and duplicates[1].duplicate is True
    assert duplicates[0].identity_key != duplicates[1].identity_key
    assert inventory.by_identity_key[duplicates[0].identity_key] is duplicates[0]
    assert inventory.by_identity_key[duplicates[1].identity_key] is duplicates[1]
    with pytest.raises(TypeError, match="not a declaration node"):
        revisions_module._node_declaration(object())


def test_comparison_with_absent_effective_value_falls_back() -> None:
    source = _source(_record_body((("Rec", 1),)))
    rec = _one(declaration_revisions(_parse(source), source), "Rec")
    missing_effective = dataclasses.replace(rec, effective_datecode=None)
    assert compare_declaration_revisions(rec, missing_effective).reason is RevisionFallbackReason.ABSENT_DATECODE
    assert compare_declaration_revisions(missing_effective, rec).reason is RevisionFallbackReason.ABSENT_DATECODE


def test_container_children_cover_flat_aggregates_and_other_section_kinds() -> None:
    source = _source(_record_body((("Rec", 2),)))
    picture = _parse(source)
    flat_picture = dataclasses.replace(picture, sections=[])
    flat_inventory = declaration_revisions(flat_picture, source)
    assert [revision.name for revision in flat_inventory.revisions] == ["BasePicture", "Rec"]

    parameter_source = _source(("MODULEPARAMETERS", "   Param: integer;"))
    parameter_inventory = declaration_revisions(_parse(parameter_source), parameter_source)
    assert [revision.kind for revision in parameter_inventory.revisions] == [DeclarationKind.BASE_PICTURE]


def _run_import_check(code: str) -> subprocess.CompletedProcess[str]:
    src = Path(__file__).resolve().parents[2] / "src"
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(src)},
    )


def test_public_exports_and_core_import_does_not_load_project() -> None:
    expected = (
        "DeclarationKind",
        "UnitKind",
        "DatecodePresence",
        "DatecodeConflictState",
        "RevisionUnitContext",
        "DeclarationRevisionIdentity",
        "DeclarationRevision",
        "DeclarationRevisionInventory",
        "RevisionComparisonStatus",
        "RevisionFallbackReason",
        "RevisionComparison",
    )
    functions = ("declaration_revisions", "compare_declaration_revisions")
    for name in (*expected, *functions):
        assert name in revisions_module.__all__
        assert name in api.__all__
        assert name in sattline_parser.__all__
    for module in (api, sattline_parser):
        assert module.DeclarationKind is revisions_module.DeclarationKind
        assert module.UnitKind is revisions_module.UnitKind
        assert module.DatecodePresence is revisions_module.DatecodePresence
        assert module.DatecodeConflictState is revisions_module.DatecodeConflictState
        assert module.RevisionUnitContext is revisions_module.RevisionUnitContext
        assert module.DeclarationRevisionIdentity is revisions_module.DeclarationRevisionIdentity
        assert module.DeclarationRevision is revisions_module.DeclarationRevision
        assert module.DeclarationRevisionInventory is revisions_module.DeclarationRevisionInventory
        assert module.RevisionComparisonStatus is revisions_module.RevisionComparisonStatus
        assert module.RevisionFallbackReason is revisions_module.RevisionFallbackReason
        assert module.RevisionComparison is revisions_module.RevisionComparison
        assert module.declaration_revisions is revisions_module.declaration_revisions
        assert module.compare_declaration_revisions is revisions_module.compare_declaration_revisions
    assert declaration_revisions is revisions_module.declaration_revisions
    assert compare_declaration_revisions is revisions_module.compare_declaration_revisions

    completed = _run_import_check(
        "import sys, sattline_parser, sattline_parser.api, sattline_parser.revisions; "
        "first = 'sattline_parser.project' in sys.modules; "
        "values = (sattline_parser.DeclarationKind, sattline_parser.declaration_revisions, "
        "sattline_parser.api.compare_declaration_revisions); "
        "print(first, 'sattline_parser.project' in sys.modules, len(values))"
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False False 3"

    completed_core_only = _run_import_check(
        "import sys, sattline_parser.revisions; "
        "value = sattline_parser.revisions.declaration_revisions; "
        "print('sattline_parser.project' in sys.modules, callable(value))"
    )
    assert completed_core_only.returncode == 0, completed_core_only.stderr
    assert completed_core_only.stdout.strip() == "False True"
