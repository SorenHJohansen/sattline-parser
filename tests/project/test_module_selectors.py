"""Canonical module selectors shared by project queries and facts."""

from __future__ import annotations

import pytest

from sattline_parser import parse_source_text
from sattline_parser.project import SattLineProgram, SattLineProject
from sattline_parser.project.module_selectors import (
    canonical_module_segment,
    classify_module_selector,
    collect_known_module_paths,
    declared_moduletype_names,
    instance_moduletype_names,
    instance_selector_paths,
    module_selector_matches_paths,
    parse_module_selector,
    split_module_path_segments,
)

from .test_facts import _MAIN_SOURCE, _project


def test_parse_and_match_module_selectors_cover_paths_and_type_names() -> None:
    selector = parse_module_selector("Main/TypeDef:Reader")
    assert selector.display == "Main/TypeDef:Reader"
    assert selector.parts == ("MAIN", "READER")
    assert canonical_module_segment("TypeDef:Reader") == "READER"
    assert canonical_module_segment("Reader") == "READER"
    assert split_module_path_segments("Main/TypeDef:Reader") == ("Main", "TypeDef:Reader")
    assert split_module_path_segments("Main.Child") == ("Main", "Child")

    assert selector.matches_path(("Main", "TypeDef:Reader", "Child"))
    assert not selector.matches_path(("Main", "First"))
    assert not selector.matches_path(("Main",))
    single = parse_module_selector("Reader")
    assert single.matches_path(("Main", "TypeDef:Reader", "Child"))
    assert single.matches_path(("Main", "Reader"))
    assert not single.matches_path(("Main", "Other"))
    assert not single.matches_path(())
    assert module_selector_matches_paths(single, [("Main", "Other"), ("Main", "Reader")])
    assert not module_selector_matches_paths(selector, [("Main", "Other")])

    sequence = parse_module_selector(("Main", "", "First"))
    assert sequence.display == "Main..First"
    assert sequence.parts == ("MAIN", "FIRST")
    with pytest.raises(ValueError, match="module selector requires a path"):
        parse_module_selector("")
    with pytest.raises(ValueError, match="module selector requires a path"):
        parse_module_selector(())


def test_classify_known_paths_and_selector_classes() -> None:
    project = _project()
    paths = collect_known_module_paths(project.index, project.index.programs_by_unit())
    assert ("Main", "TypeDef:Reader") in paths
    assert ("MAIN",) in paths

    exact = parse_module_selector("Reader")
    assert classify_module_selector(exact, paths) == "exact"
    assert classify_module_selector(parse_module_selector("Main/TypeDef:Reader"), paths) == "exact"
    assert classify_module_selector(parse_module_selector("Main/Reader"), paths) == "exact"
    assert classify_module_selector(parse_module_selector("main/typedef:reader"), paths) == "exact"
    assert classify_module_selector(parse_module_selector("Missing"), paths) == "unknown"
    assert classify_module_selector(parse_module_selector("Main/Missing"), paths) == "unknown"
    assert classify_module_selector(parse_module_selector("Missing/First"), paths) == "unknown"

    relaxed = parse_module_selector("Main/First/Reader")
    assert classify_module_selector(relaxed, paths) == "relaxed"
    assert classify_module_selector(exact, ((),)) == "unknown"


def test_collect_known_paths_handles_library_and_no_library_programs() -> None:
    project = SattLineProject.from_programs(
        {
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(_MAIN_SOURCE, log_failures=False),
                library="UnitLib",
            )
        }
    )
    units = project.index.programs_by_unit()
    paths = collect_known_module_paths(project.index, units)
    assert ("Main", "TypeDef:Reader") in paths
    assert ("MAIN",) in paths
    assert ("Main",) in paths
    assert ("UnitLib",) in paths

    plain = _project()
    plain_paths = collect_known_module_paths(plain.index, plain.index.programs_by_unit())
    assert plain_paths
    assert ("Main",) in plain_paths
    assert ("Other",) in plain_paths


def test_instance_moduletype_names_tracks_ancestors_and_empty_input() -> None:
    assert instance_moduletype_names(()) == {}
    names = instance_moduletype_names(
        [
            (("Main", "Tank"), "AntiFoamTank"),
            (("Main", "Tank", "Pump"), "PumpType"),
            (("Main", "Tank", "Pump", "Valve"), None),
            (("Main", "Tank", "Pump", "Valve", "Leaf"), "PumpType"),
        ]
    )
    assert names[("Main", "Tank")] == ("AntiFoamTank",)
    assert names[("Main", "Tank", "Pump")] == ("PumpType", "AntiFoamTank")
    assert names[("Main", "Tank", "Pump", "Valve")] == ("PumpType", "AntiFoamTank")
    assert names[("Main", "Tank", "Pump", "Valve", "Leaf")] == ("PumpType", "AntiFoamTank")


def test_declared_moduletype_names_reads_ast_without_indexing() -> None:
    project = _project()
    names = declared_moduletype_names(project.index.programs_by_unit().values())
    assert ("Reader",) in names
    assert declared_moduletype_names(()) == ()


def test_instance_selector_paths_handles_missing_program_and_owner() -> None:
    assert instance_selector_paths(("Main",), ("Reader",), program=None, moduletype_owner=None) == (
        ("Main",),
        ("Reader",),
    )
    assert instance_selector_paths(
        ("Main",),
        ("Reader",),
        program="Main",
        moduletype_owner="LIB",
    ) == (("Main",), ("Reader",), ("LIB", "TypeDef:Reader"))
