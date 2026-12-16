"""Tests for ordered definition resolution across project units."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from sattline_parser.models.ast_model import BasePicture, DataType, ModuleHeader, ModuleTypeDef
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    DefinitionSelection,
    DependencyEntry,
    SattLineProgram,
    SelectionStatus,
    datatype_resolver,
    lookup_dependencies_from_programs,
    moduletype_resolver,
    parse_dependency_text,
    resolve_program_key,
)
from sattline_parser.project.resolution import (
    DefinitionNamespace,
    DefinitionResolver,
    dependency_entries_from_pairs,
    dependency_entries_from_programs,
)


def _program(
    name: str,
    *,
    moduletypes: Sequence[ModuleTypeDef] = (),
    datatypes: Sequence[DataType] = (),
    dependencies: tuple[str, ...] = (),
) -> SattLineProgram:
    code = BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        datatype_defs=list(datatypes),
        moduletype_defs=list(moduletypes),
    )
    return SattLineProgram(name=name, code=code, dependencies=dependencies)


def _record(name: str, datecode: int) -> DataType:
    return DataType(name=name, description=None, datecode=datecode)


def test_resolver_selects_current_unit_before_dependencies() -> None:
    own = ModuleTypeDef(name="SharedType")
    external = ModuleTypeDef(name="SharedType")
    main = _program("Main", moduletypes=(own,))
    lib = _program("Lib", moduletypes=(external,))
    resolver = moduletype_resolver({"Main": main, "Lib": lib}, {"Main": ("Lib",), "Lib": ()})

    selection = resolver.select("Main", "sharedtype")

    assert selection.status is SelectionStatus.FOUND
    assert selection.found is True
    assert selection.is_private is False
    assert selection.owner == "Main"
    assert selection.definition is own


def test_resolver_prefers_the_last_listed_unique_dependency() -> None:
    first = ModuleTypeDef(name="SharedType")
    last = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main", dependencies=("First", "Last")),
        "First": _program("First", moduletypes=(first,)),
        "Last": _program("Last", moduletypes=(last,)),
    }
    lookup = lookup_dependencies_from_programs(programs)
    resolver = moduletype_resolver(programs, lookup)

    selection = resolver.select("Main", "SharedType")

    assert lookup["Main"] == ("Last", "First")
    assert selection.owner == "Last"
    assert selection.definition is last


def test_external_selection_returns_the_supplying_dependency_entry() -> None:
    first = ModuleTypeDef(name="SharedType")
    last = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main", dependencies=("First", "Last")),
        "First": _program("First", moduletypes=(first,)),
        "Last": _program("Last", moduletypes=(last,)),
    }
    lookup = lookup_dependencies_from_programs(programs)
    entries = dependency_entries_from_programs(programs)
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)

    selection = resolver.select("Main", "SharedType")
    local_selection = moduletype_resolver(
        {"Main": _program("Main", moduletypes=(ModuleTypeDef(name="OwnType"),))},
        {"Main": ()},
    ).select("Main", "OwnType")

    assert selection.definition is last
    assert selection.dependency is not None
    assert selection.dependency is entries["Main"]["Last"]
    assert selection.dependency.logical_name == "Last"
    assert selection.dependency.line == 2
    assert local_selection.dependency is None


def test_namespace_selection_separates_datatypes_and_moduletypes() -> None:
    shared_type = ModuleTypeDef(name="Shared")
    shared_record = _record("Shared", 1)
    programs = {
        "Main": _program("Main", moduletypes=(shared_type,), datatypes=(shared_record,)),
    }
    type_resolver = moduletype_resolver(programs, {"Main": ()})
    record_resolver = datatype_resolver(programs, {"Main": ()})

    type_selection = type_resolver.select("Main", "Shared", DefinitionNamespace.MODULETYPE)
    record_selection = record_resolver.select("Main", "shared", "datatype")

    assert type_resolver.namespace is DefinitionNamespace.MODULETYPE
    assert record_resolver.namespace is DefinitionNamespace.DATATYPE
    assert type_selection.definition is shared_type
    assert record_selection.definition is shared_record
    assert type_resolver.select("Main", "Shared", "moduletype").definition is shared_type
    with pytest.raises(ValueError, match="cannot select"):
        type_resolver.select("Main", "Shared", DefinitionNamespace.DATATYPE)
    with pytest.raises(ValueError, match="cannot select"):
        record_resolver.select("Main", "Shared", DefinitionNamespace.MODULETYPE)
    with pytest.raises(ValueError, match="unknown definition namespace"):
        type_resolver.select("Main", "Shared", "other")


def test_root_definitions_win_before_requester_local_and_dependencies() -> None:
    root_type = ModuleTypeDef(name="SharedType")
    local_type = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main", moduletypes=(local_type,), dependencies=("Lib",)),
        "Lib": _program("Lib", moduletypes=(ModuleTypeDef(name="SharedType"),)),
    }
    resolver = moduletype_resolver(
        programs,
        {"Main": ("Lib",), "Lib": ()},
        root_definitions=(root_type,),
    )

    selection = resolver.select("Main", "SharedType")
    selected = resolver.selected_definitions("Main")

    assert selection.status is SelectionStatus.FOUND
    assert selection.definition is root_type
    assert selection.owner is None
    assert selection.dependency is None
    assert selected == ((None, root_type),)


def test_private_marker_does_not_hide_the_first_dependency_selection() -> None:
    private_type = ModuleTypeDef(name="SharedType", is_private=True)
    public_type = ModuleTypeDef(name="SharedType")
    last = _program("Last", moduletypes=(private_type,))
    first = _program("First", moduletypes=(public_type,))
    main = _program("Main", dependencies=("First", "Last"))
    programs = {"Main": main, "First": first, "Last": last}
    lookup = lookup_dependencies_from_programs(programs)
    entries = dependency_entries_from_programs(programs)
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)

    selection = resolver.select("Main", "SharedType")

    assert selection.status is SelectionStatus.FOUND
    assert selection.is_private is False
    assert selection.found is True
    assert selection.owner == "Last"
    assert selection.definition is private_type
    assert selection.dependency is entries["Main"]["Last"]


def test_duplicate_dependencies_keep_the_first_position_for_lookup() -> None:
    first = ModuleTypeDef(name="SharedType")
    last = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main", dependencies=("First", "Last", "First")),
        "First": _program("First", moduletypes=(first,)),
        "Last": _program("Last", moduletypes=(last,)),
    }
    lookup = lookup_dependencies_from_programs(programs)
    resolver = moduletype_resolver(programs, lookup)

    assert lookup["Main"] == ("Last", "First")
    assert resolver.select("Main", "SharedType").definition is last


def test_owner_order_is_current_unit_then_unique_dependencies() -> None:
    resolver = moduletype_resolver(
        {"Main": _program("Main")},
        {"Main": ("B", "A", "B", "Main")},
    )

    assert resolver.owner_order("Main") == ("Main", "B", "A")


def test_direct_lookup_does_not_borrow_a_transitive_definition() -> None:
    mid_type = ModuleTypeDef(name="MidType")
    base_type = ModuleTypeDef(name="BaseType")
    programs = {
        "Main": _program("Main", dependencies=("Mid",)),
        "Mid": _program("Mid", moduletypes=(mid_type,), dependencies=("Base",)),
        "Base": _program("Base", moduletypes=(base_type,)),
    }
    lookup = lookup_dependencies_from_programs(programs)
    resolver = moduletype_resolver(programs, lookup)

    assert lookup["Main"] == ("Mid",)
    assert resolver.select("Main", "MidType").owner == "Mid"
    assert resolver.select("Mid", "BaseType").owner == "Base"
    assert resolver.select("Main", "BaseType") == DefinitionSelection(SelectionStatus.MISSING)


def test_resolver_reports_missing_and_resolves_private_marker() -> None:
    secret = ModuleTypeDef(name="SecretType", is_private=True)
    public = ModuleTypeDef(name="PublicType")
    lib = _program("Lib", moduletypes=(secret, public))
    main = _program("Main")
    resolver = moduletype_resolver({"main": main, "lib": lib}, {"main": ("lib",), "lib": ()})

    missing = resolver.select("main", "Nope")
    private = resolver.select("main", "SecretType")
    visible = resolver.select("main", "PublicType")

    assert missing == DefinitionSelection(SelectionStatus.MISSING)
    assert missing.found is False
    assert missing.is_private is False
    assert private.status is SelectionStatus.FOUND
    assert private.found is True
    assert private.is_private is False
    assert private.owner == "lib"
    assert private.definition is secret
    assert visible.status is SelectionStatus.FOUND
    assert visible.owner == "lib"
    assert visible.definition is public


def test_own_unit_can_select_its_private_moduletype() -> None:
    secret = ModuleTypeDef(name="SecretType", is_private=True)
    lib = _program("Lib", moduletypes=(secret,))
    resolver = moduletype_resolver({"lib": lib}, {"lib": ()})

    selection = resolver.select("lib", "SecretType")

    assert selection.status is SelectionStatus.FOUND
    assert selection.found is True
    assert selection.is_private is False
    assert selection.owner == "lib"
    assert selection.definition is secret


def test_datatype_resolver_selects_one_owner_in_lookup_order() -> None:
    own = _record("SharedRecord", 0)
    first = _record("SharedRecord", 1)
    last = _record("SharedRecord", 2)
    local_only = _record("LocalRecord", 3)
    programs = {
        "Main": _program("Main", datatypes=(own, local_only), dependencies=("First", "Last")),
        "First": _program("First", datatypes=(first,)),
        "Last": _program("Last", datatypes=(last,)),
    }
    resolver = datatype_resolver(programs, lookup_dependencies_from_programs(programs))

    own_selection = resolver.select("Main", "SharedRecord")
    external_only = datatype_resolver(
        {
            "Main": _program("Main", dependencies=("First", "Last")),
            "First": programs["First"],
            "Last": programs["Last"],
        },
        {"Main": ("Last", "First"), "First": (), "Last": ()},
    ).select("Main", "SharedRecord")

    assert own_selection.owner == "Main"
    assert own_selection.definition is own
    assert external_only.owner == "Last"
    assert external_only.definition is last
    assert resolver.select("Main", "LocalRecord").owner == "Main"
    assert resolver.select("Last", "LocalRecord") == DefinitionSelection(SelectionStatus.MISSING)


def test_selected_definitions_reports_one_winner_per_visible_name() -> None:
    own_type = ModuleTypeDef(name="OwnType")
    own_shared = ModuleTypeDef(name="SharedType")
    first_only = ModuleTypeDef(name="OnlyA")
    first_dup = ModuleTypeDef(name="Dup")
    last_only = ModuleTypeDef(name="OnlyB")
    last_shared = ModuleTypeDef(name="SharedType")
    last_dup = ModuleTypeDef(name="Dup")
    main = _program("Main", moduletypes=(own_type, own_shared))
    first = _program("First", moduletypes=(first_only, first_dup, ModuleTypeDef(name="SharedType")))
    last = _program("Last", moduletypes=(last_only, last_shared, last_dup))
    resolver = moduletype_resolver({"Main": main, "First": first, "Last": last}, {"Main": ("Last", "First")})

    selected = resolver.selected_definitions("Main")

    assert [(owner, fold_identifier(definition.name)) for owner, definition in selected] == [
        ("Last", "DUP"),
        ("First", "ONLYA"),
        ("Last", "ONLYB"),
        ("Main", "OWNTYPE"),
        ("Main", "SHAREDTYPE"),
    ]
    assert [definition for _, definition in selected] == [last_dup, first_only, last_only, own_type, own_shared]
    assert all(definition is not last_shared for _, definition in selected)


def test_selected_definitions_includes_private_marked_dependency_type() -> None:
    own_secret = ModuleTypeDef(name="OwnSecret", is_private=True)
    secret = ModuleTypeDef(name="SecretType", is_private=True)
    public = ModuleTypeDef(name="PublicType")
    main = _program("Main", moduletypes=(own_secret,))
    lib = _program("Lib", moduletypes=(secret, public))
    resolver = moduletype_resolver({"main": main, "lib": lib}, {"main": ("lib",), "lib": ()})

    selected = resolver.selected_definitions("main")

    assert selected == (("main", own_secret), ("lib", public), ("lib", secret))


def test_lookup_dependencies_resolves_names_in_the_callers_key_space() -> None:
    programs = {
        "plan-main": _program("Main", dependencies=("First", "Last", "First", "Ghost")),
        "plan-first": _program("First"),
        "plan-last": _program("Last", dependencies=("First",)),
    }

    lookup = lookup_dependencies_from_programs(programs)

    assert lookup == {
        "plan-main": ("plan-last", "plan-first"),
        "plan-first": (),
        "plan-last": ("plan-first",),
    }


def test_lookup_dependencies_accepts_a_custom_spelling_resolver() -> None:
    programs = {
        "main": _program("Main", dependencies=("AliasBase",)),
        "base": _program("Base"),
    }

    def resolve_spelling(spelling: str) -> str | None:
        if spelling == "AliasBase":
            return "base"
        return None

    lookup = lookup_dependencies_from_programs(programs, resolve_spelling=resolve_spelling)

    assert lookup == {"main": ("base",), "base": ()}


def test_resolve_program_key_uses_exact_key_then_language_identity() -> None:
    programs = {
        "sharp": _program("Straße"),
        "upper": _program("STRASSE"),
        "main": _program("Main"),
    }

    assert resolve_program_key(programs, "main") == "main"
    assert resolve_program_key(programs, "Main") == "main"
    assert resolve_program_key(programs, "MAIN") == "main"
    assert resolve_program_key(programs, "Straße") == "sharp"
    assert resolve_program_key(programs, "STRAßE") == "sharp"
    assert resolve_program_key(programs, "STRASSE") == "upper"
    assert resolve_program_key(programs, "strasse") == "upper"
    assert resolve_program_key(programs, "Unknown") is None


def test_resolve_program_key_accepts_an_exact_mapping_key_as_written() -> None:
    programs = {"plan-key": _program("Main")}

    assert resolve_program_key(programs, "plan-key") == "plan-key"
    assert resolve_program_key(programs, "Main") == "plan-key"


def _entry(name: str) -> DependencyEntry:
    return parse_dependency_text(f"{name}\n").entries[0]


def test_custom_private_predicate_covers_select_and_selected_definitions() -> None:
    shared = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main"),
        "Lib": _program("Lib", moduletypes=(shared,)),
    }
    lookup = {"Main": ("Lib",), "Lib": ()}

    entries = dependency_entries_from_programs(programs)
    private_resolver = DefinitionResolver(
        programs=programs,
        lookup_dependencies=lookup,
        definitions_of=lambda program: (shared,) if program.name == "Lib" else (),
        name_of=lambda definition: definition.name,
        is_private=lambda _definition: True,
        namespace=DefinitionNamespace.MODULETYPE,
        dependency_entries=entries,
    )
    selected = private_resolver.select("Main", "SharedType")
    assert selected.is_private
    assert selected.definition is shared
    assert private_resolver.selected_definitions("Main") == ()


def test_dependency_for_mapping_handles_missing_requester_and_sequence_entries() -> None:
    shared = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main"),
        "Lib": _program("Lib", moduletypes=(shared,)),
    }
    lookup = {"Main": ("Lib",), "Lib": ()}
    entry_other = _entry("Other")
    entry_lib = _entry("Lib")
    missing_requester = moduletype_resolver(
        programs,
        lookup,
        dependency_entries={"Elsewhere": {"Lib": entry_lib}},
    )
    sequence_match = moduletype_resolver(
        programs,
        lookup,
        dependency_entries={"Main": (("Other", entry_other), ("Lib", entry_lib))},
    )
    sequence_miss = moduletype_resolver(
        programs,
        lookup,
        dependency_entries={"Main": (("Other", entry_other),)},
    )
    empty_sequence = moduletype_resolver(
        programs,
        lookup,
        dependency_entries={"Main": ()},
    )

    assert missing_requester.select("Main", "SharedType").dependency is None
    matched = sequence_match.select("Main", "SharedType")
    assert matched.definition is shared
    assert matched.dependency is entry_lib
    assert sequence_miss.select("Main", "SharedType").dependency is None
    assert empty_sequence.select("Main", "SharedType").dependency is None


def test_dependency_for_triple_sequence_matches_and_skips() -> None:
    shared = ModuleTypeDef(name="SharedType")
    programs = {
        "Main": _program("Main"),
        "Lib": _program("Lib", moduletypes=(shared,)),
    }
    lookup = {"Main": ("Lib",), "Lib": ()}
    entry_other = _entry("Other")
    entry_lib = _entry("Lib")
    matched = moduletype_resolver(
        programs,
        lookup,
        dependency_entries=[("Main", "Lib", entry_lib)],
    )
    missed = moduletype_resolver(
        programs,
        lookup,
        dependency_entries=[
            ("Other", "Lib", entry_other),
            ("Main", "Other", entry_other),
        ],
    )

    assert matched.select("Main", "SharedType").dependency is entry_lib
    assert missed.select("Main", "SharedType").dependency is None


def test_dependency_entries_from_pairs_groups_by_requester_and_owner() -> None:
    entry_a = _entry("LibA")
    entry_b = _entry("LibB")

    grouped = dependency_entries_from_pairs(
        [
            ("Main", "LibA", entry_a),
            ("Main", "LibB", entry_b),
            ("Other", "LibA", entry_a),
        ]
    )

    assert grouped == {
        "Main": {"LibA": entry_a, "LibB": entry_b},
        "Other": {"LibA": entry_a},
    }
    assert dependency_entries_from_pairs([]) == {}


def test_dependency_entries_from_programs_skips_unsafe_entries() -> None:
    programs = {
        "Main": _program("Main", dependencies=("Bad;Name", "Lib")),
        "Lib": _program("Lib"),
    }

    entries = dependency_entries_from_programs(programs)

    assert set(entries["Main"]) == {"Lib"}
    assert entries["Main"]["Lib"].logical_name == "Lib"


def test_lookup_dependencies_skips_unsafe_and_uses_custom_spelling_resolver() -> None:
    programs = {
        "main": _program("Main", dependencies=("Bad;Name", "AliasBase")),
        "base": _program("Base"),
    }

    def resolve_spelling(spelling: str) -> str | None:
        if spelling == "AliasBase":
            return "base"
        return None

    lookup = lookup_dependencies_from_programs(programs, resolve_spelling=resolve_spelling)

    assert lookup == {"main": ("base",), "base": ()}
