"""Tests for module-path semantic snapshots and diffs."""

from __future__ import annotations

import hashlib

from sattline_parser import parse_source_text
from sattline_parser.ast import BasePicture, ModuleHeader, SingleModule
from sattline_parser.diff import (
    DiffChange,
    ModuleSemanticDiff,
    module_fingerprints,
    module_snapshots,
    semantic_diff,
)

_HEADER = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Sample"\n'
)

_KINDS_SOURCE = (
    _HEADER
    + "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    + "TYPEDEFINITIONS\n"
    + "   Point = RECORD DateCode_ 1\n"
    + "      X: real := 0.0;\n"
    + "   ENDDEF (*Point*);\n"
    + "TYPEDEFINITIONS\n"
    + "   PartType = MODULEDEFINITION DateCode_ 1\n"
    + "   ModuleDef\n"
    + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "   ENDDEF (*PartType*);\n"
    + "SUBMODULES\n"
    + "   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 1\n"
    + "   ModuleDef\n"
    + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "   ENDDEF (*Child*);\n"
    + "   FrameChild Invocation ( 0.5 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 2 ( Frame_Module )\n"
    + "   ModuleDef\n"
    + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "   ENDDEF (*FrameChild*);\n"
    + "   Part1 Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : PartType;\n"
    + "ModuleDef\n"
    + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "ENDDEF (*BasePicture*);\n"
)


def _unit(*, flag: str = "False", assignment: str = "True", submodules: str = "", extra_comment: str = "") -> str:
    return (
        _HEADER
        + extra_comment
        + "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
        + "LOCALVARIABLES\n"
        + f"   Flag: boolean := {flag};\n"
        + submodules
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + f"      Flag = {assignment};\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def _child(condition: str = "True") -> str:
    return (
        "SUBMODULES\n"
        + "   Child Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : MODULEDEFINITION DateCode_ 1\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "      SEQUENCE Inner COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
        + "         SEQINITSTEP Init\n"
        + f"         SEQTRANSITION Tr WAIT_FOR {condition}\n"
        + "      ENDSEQUENCE\n"
        + "   ENDDEF (*Child*);\n"
    )


def _module_header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name)


def test_module_snapshots_cover_paths_and_kinds() -> None:
    picture = parse_source_text(_KINDS_SOURCE)

    snapshots = module_snapshots(picture)

    assert [(snapshot.path, snapshot.kind, snapshot.name, snapshot.display_path) for snapshot in snapshots] == [
        (("Sample",), "root", "Sample", "Sample"),
        (("Sample", "Child"), "module", "Child", "Sample.Child"),
        (("Sample", "FrameChild"), "frame", "FrameChild", "Sample.FrameChild"),
        (("Sample", "Part1"), "instance", "Part1", "Sample.Part1"),
        (("Sample", "TypeDef:PartType"), "moduletype", "PartType", "Sample.TypeDef:PartType"),
        (("Sample", "TypeDef:Point"), "record", "Point", "Sample.TypeDef:Point"),
    ]
    assert all(snapshot.fingerprint for snapshot in snapshots)
    assert module_fingerprints(picture) == {snapshot.path: snapshot.fingerprint for snapshot in snapshots}


def test_module_snapshots_disambiguate_duplicate_paths_and_repeated_nodes() -> None:
    shared = SingleModule(header=_module_header("Shared"))
    picture = BasePicture(
        header=_module_header("Root"),
        program_name="Root",
        submodules=[
            shared,
            shared,
            SingleModule(header=_module_header("Dup")),
            SingleModule(header=_module_header("Dup")),
            SingleModule(header=_module_header("Dup#2")),
        ],
    )

    snapshots = module_snapshots(picture)

    assert [snapshot.path for snapshot in snapshots] == [
        ("Root",),
        ("Root", "Dup"),
        ("Root", "Dup#2"),
        ("Root", "Dup#3"),
        ("Root", "Shared"),
    ]
    assert snapshots[3].display_path == "Root.Dup#3"


def test_fingerprints_ignore_comments_and_layout_but_detect_body_changes() -> None:
    plain = parse_source_text(_unit())
    commented = parse_source_text(_unit(extra_comment="(* note *)\n").replace("Flag = True;", "Flag  =  True ;"))

    plain_fingerprints = module_fingerprints(plain)
    commented_fingerprints = module_fingerprints(commented)
    changed_fingerprints = module_fingerprints(parse_source_text(_unit(assignment="False")))

    assert plain_fingerprints == commented_fingerprints
    assert plain_fingerprints[("Sample",)] != changed_fingerprints[("Sample",)]


def test_semantic_diff_reports_changed_root_and_digest_fields() -> None:
    old = parse_source_text(_unit())
    new = parse_source_text(_unit(assignment="False"))

    diff = semantic_diff(old, new)

    assert diff.changed is True
    [entry] = diff.changed_entries
    assert entry.path == ("Sample",)
    assert entry.display_path == "Sample"
    assert entry.kind == "root"
    assert entry.change is DiffChange.CHANGED
    assert entry.old_node is not None
    assert entry.new_node is not None
    old_fingerprint = module_fingerprints(old)[("Sample",)]
    new_fingerprint = module_fingerprints(new)[("Sample",)]
    assert entry.old_fingerprint == old_fingerprint
    assert entry.new_fingerprint == new_fingerprint
    assert len(diff.changes) == 1

    payload = entry.to_json()
    assert payload["path"] == ["Sample"]
    assert payload["display_path"] == "Sample"
    assert payload["kind"] == "root"
    assert payload["change"] == "changed"
    assert payload["old_fingerprint"] == hashlib.sha256(old_fingerprint).hexdigest()
    assert payload["new_fingerprint"] == hashlib.sha256(new_fingerprint).hexdigest()


def test_semantic_diff_unchanged_entries_and_aliases() -> None:
    old = parse_source_text(_unit())
    new = parse_source_text(_unit(extra_comment="(* note *)\n"))

    diff = semantic_diff(old, new)

    assert diff.changed is False
    assert diff.added_entries == ()
    assert diff.removed_entries == ()
    assert diff.changed_entries == ()
    [entry] = diff.unchanged_entries
    assert entry.change is DiffChange.UNCHANGED
    assert diff.added == diff.added_entries
    assert diff.removed == diff.removed_entries
    assert diff.unchanged == diff.unchanged_entries
    payload = diff.to_json()
    assert payload["changed"] is False
    assert payload["added"] == []
    assert payload["removed"] == []
    assert payload["changed_entries"] == []
    assert payload["entries"] == [entry.to_json()]
    assert payload["unchanged"] == [entry.to_json()]


def test_semantic_diff_reports_added_and_removed_modules() -> None:
    without_child = parse_source_text(_unit())
    with_child = parse_source_text(_unit(submodules=_child()))

    added = semantic_diff(without_child, with_child)

    assert added.changed is True
    [added_entry] = added.added_entries
    assert added_entry.path == ("Sample", "Child")
    assert added_entry.display_path == "Sample.Child"
    assert added_entry.kind == "module"
    assert added_entry.change is DiffChange.ADDED
    assert added_entry.old_fingerprint is None
    assert added_entry.old_node is None
    assert added_entry.new_node is not None
    added_json = added_entry.to_json()
    assert added_json["old_fingerprint"] is None
    assert isinstance(added_json["new_fingerprint"], str)
    assert added.added == added.added_entries
    assert [entry.path for entry in added.changed_entries] == [("Sample",)]

    removed = semantic_diff(with_child, without_child)

    assert removed.changed is True
    [removed_entry] = removed.removed_entries
    assert removed_entry.path == ("Sample", "Child")
    assert removed_entry.kind == "module"
    assert removed_entry.change is DiffChange.REMOVED
    assert removed_entry.new_fingerprint is None
    assert removed_entry.new_node is None
    removed_json = removed_entry.to_json()
    assert removed_json["new_fingerprint"] is None
    assert isinstance(removed_json["old_fingerprint"], str)


def test_semantic_diff_nested_module_change_and_module_filters() -> None:
    old = parse_source_text(_unit(submodules=_child("True")))
    new = parse_source_text(_unit(submodules=_child("False")))

    diff = semantic_diff(old, new)

    assert [entry.path for entry in diff.changed_entries] == [("Sample",), ("Sample", "Child")]
    assert diff.unchanged_entries == ()

    child_only = semantic_diff(old, new, modules=[("Child",)])
    assert [entry.path for entry in child_only.changes] == [("Sample", "Child")]

    rooted = semantic_diff(old, new, modules=[("Sample", "Child")])
    assert [entry.path for entry in rooted.changes] == [("Sample", "Child")]

    none_selected = semantic_diff(old, new, modules=[()])
    assert none_selected.changes == ()
    assert isinstance(none_selected, ModuleSemanticDiff)
    assert none_selected.changed is False
