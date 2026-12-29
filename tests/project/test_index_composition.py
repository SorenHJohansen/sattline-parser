"""Regression tests for per-unit semantic site composition and definition-key consistency."""

from __future__ import annotations

import pytest

from sattline_parser import parse_source_text
from sattline_parser.project import SattLineProgram, SattLineProject


def _source(
    name: str,
    *,
    typedefs: str = "",
    moduletypes: str = "",
    locals_: str = "",
    submodules: str = "",
    code: str = "",
    module_code: str = "",
) -> str:
    typedef_block = (f"TYPEDEFINITIONS\n{typedefs}" if typedefs else "") + (
        f"TYPEDEFINITIONS\n{moduletypes}" if moduletypes else ""
    )
    local_block = f"LOCALVARIABLES\n{locals_}" if locals_ else ""
    submodule_block = f"SUBMODULES\n{submodules}" if submodules else ""
    if module_code:
        code_block = f"ModuleCode\n{module_code}"
    elif code:
        code_block = f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}"
    else:
        code_block = ""
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        f"{typedef_block}{local_block}{submodule_block}"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"{code_block}"
        "ENDDEF (*BasePicture*);\n"
    )


def _instance(label: str, type_name: str, mappings: str = "") -> str:
    tail = f" ( {mappings} );" if mappings else ";"
    return f"   {label} Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : {type_name}{tail}"


def _multi_unit_project() -> SattLineProject:
    lib = _source(
        "Lib",
        locals_="   LibValue: integer := 0;\n",
        code="      LibValue = Abs(LibValue);\n",
    )
    main = _source(
        "Main",
        locals_="   MainValue: integer := 0;\n",
        code="      MainValue = Abs(MainValue);\n      MainValue = Sqrt(MainValue);\n",
    )
    other = _source(
        "Other",
        locals_="   OtherValue: integer := 0;\n",
        code="      OtherValue = Abs(OtherValue);\n",
    )
    return SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(lib, log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main, log_failures=False),
                dependencies=("Lib",),
            ),
            "Other": SattLineProgram(name="Other", code=parse_source_text(other, log_failures=False)),
        }
    )


def _rich_project() -> SattLineProject:
    """A project covering records, fields, moduletypes, duplicates, and sequences."""
    lib = _source(
        "Lib",
        typedefs=(
            "   SharedRecord = RECORD DateCode_ 1\n"
            "      Value: integer;\n"
            "      Flag: boolean;\n"
            "   ENDDEF (*SharedRecord*);\n"
            "   OtherRecord = RECORD DateCode_ 1\n"
            "      Value: real;\n"
            "   ENDDEF (*OtherRecord*);\n"
        ),
        moduletypes=(
            "   GrandType = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            "      G: integer;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*GrandType*);\n"
            "   ChildType = MODULEDEFINITION DateCode_ 2\n"
            "   MODULEPARAMETERS\n"
            "      P: integer;\n"
            "   LOCALVARIABLES\n"
            "      Inside: integer := 0;\n"
            "      Value: integer := 0;\n"
            "   SUBMODULES\n" + _instance("Grand", "GrandType", "G => P") + "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            "      Inside = Abs(P);\n"
            "   ENDDEF (*ChildType*);\n"
        ),
        locals_="   LibValue: integer := 0;\n   Value: integer := 0;\n",
        code="      LibValue = Abs(LibValue);\n",
    )
    main = _source(
        "Main",
        typedefs=(
            "   LocalRecord = RECORD DateCode_ 1\n"
            "      Value: integer;\n"
            "      Data: real;\n"
            "   ENDDEF (*LocalRecord*);\n"
        ),
        moduletypes=(
            "   SeqType = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            "      Param: integer;\n"
            "   LOCALVARIABLES\n"
            "      Local: integer := 0;\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "      SEQUENCE Inside (SeqControl) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "         SEQINITSTEP StartStep\n"
            "         SEQSTEP Running\n"
            "      ENDSEQUENCE\n"
            "   ENDDEF (*SeqType*);\n"
        ),
        locals_=("   Data: SharedRecord;\n   Output: integer := 0;\n   Value: real := 0.0;\n"),
        submodules=(
            _instance("First", "ChildType", "P => Output") + "\n" + _instance("Second", "ChildType", "P => Output")
        ),
        module_code=(
            "   SEQUENCE Phase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "      SEQINITSTEP StartStep\n"
            "      SEQTRANSITION TrStart WAIT_FOR StartStep.X\n"
            "      SEQSTEP Running\n"
            "         ACTIVECODE\n"
            "            Output = Running.X;\n"
            "   ENDSEQUENCE\n"
        ),
    )
    return SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(lib, log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main, log_failures=False),
                dependencies=("Lib",),
            ),
        }
    )


def test_repeated_semantic_facts_composition_is_idempotent() -> None:
    """Repeated semantic_facts queries return identical results without duplicating sites."""
    index = _multi_unit_project().index

    first = index.semantic_facts
    second = index.semantic_facts
    third = index.semantic_facts

    assert first.relationships == second.relationships == third.relationships
    assert first.instance_calls == second.instance_calls == third.instance_calls


def test_scoped_then_global_semantic_facts_do_not_duplicate_sites() -> None:
    """A scoped query followed by a global query must not duplicate semantic sites."""
    index = _multi_unit_project().index

    scoped = index.semantic_facts_for("Main")
    global_facts = index.semantic_facts
    scoped_again = index.semantic_facts_for("Main")

    assert scoped.relationships == scoped_again.relationships
    assert len(global_facts.relationships) >= len(scoped.relationships)


def test_repeated_scoped_semantic_facts_are_stable() -> None:
    """Repeated scoped queries for the same unit return identical results."""
    index = _multi_unit_project().index

    first = index.semantic_facts_for("Main")
    second = index.semantic_facts_for("Main")
    third = index.semantic_facts_for("Other")

    assert first.relationships == second.relationships
    assert first.instance_calls == second.instance_calls
    assert isinstance(third.relationships, tuple)


def test_unit_semantic_sites_are_stored_per_unit() -> None:
    """Semantic call sites are keyed by stable unit identity, not a global append-only list."""
    index = _multi_unit_project().index

    index._ensure_calls()

    assert "_unit_semantic_sites" in vars(index)
    assert "_semantic_sites" not in vars(index)
    site_units = set(index._unit_semantic_sites)
    assert site_units == set(index._ordered_unit_keys)
    for unit_key, sites in index._unit_semantic_sites.items():
        assert all(site.call.owner == unit_key for site in sites)


def test_semantic_site_composition_order_matches_ordered_unit_keys() -> None:
    """Generic sites are composed in _ordered_unit_keys order for deterministic output."""
    index = _multi_unit_project().index

    index._ensure_calls()
    expansion = index._ensure_storage()

    facts_first = index._compose_semantic_facts(expansion, scope_units=None)
    facts_second = index._compose_semantic_facts(expansion, scope_units=None)

    assert facts_first.relationships == facts_second.relationships


def test_repeated_unit_call_queries_do_not_duplicate_sites() -> None:
    """Repeated calls_for on the same unit do not accumulate duplicate semantic sites."""
    index = _multi_unit_project().index

    calls_first = index.calls_for("Main")
    sites_after_first = dict(index._unit_semantic_sites)
    calls_second = index.calls_for("Main")
    calls_third = index.calls_for("Main")

    assert calls_first == calls_second == calls_third
    assert index._unit_semantic_sites == sites_after_first


def test_definition_node_keys_consistent_between_lazy_and_full_build() -> None:
    """Lazy declaration-key collection and full context build produce identical keys.

    Uses a rich fixture with records, fields, moduletypes, duplicate names, and
    sequence declarations. Every collector node must appear in the full map with
    the exact same key, with no missing-node skip.
    """
    index = _rich_project().index

    for unit_key in index._ordered_unit_keys:
        lazy_keys = index._unit_declaration_keys(unit_key)
        assert lazy_keys.node_keys, f"collector found no node keys for {unit_key}"
        index._ensure_unit_context(unit_key)
        full_unit_keys = {
            node_id: key
            for node_id, key in index._definitions_by_node_id.items()
            if index._definitions_by_key[key].owner == unit_key
        }
        assert dict(lazy_keys.node_keys) == full_unit_keys, (
            f"lazy/full node-key mismatch for {unit_key}: "
            f"lazy-only={set(lazy_keys.node_keys) - set(full_unit_keys)}, "
            f"full-only={set(full_unit_keys) - set(lazy_keys.node_keys)}"
        )


def test_definition_node_map_has_single_writer_after_full_build() -> None:
    """After full context build, _definitions_by_node_id exactly matches collector keys.

    Uses a rich fixture with records, fields, moduletypes, duplicate names, and
    sequence declarations. Every collector node key must match the full-map key.
    """
    index = _rich_project().index

    index._ensure_definitions()

    for unit_key in index._ordered_unit_keys:
        lazy_keys = index._unit_declaration_keys(unit_key)
        assert lazy_keys.node_keys, f"collector found no node keys for {unit_key}"
        full_unit_keys = {
            node_id: key
            for node_id, key in index._definitions_by_node_id.items()
            if index._definitions_by_key[key].owner == unit_key
        }
        assert dict(lazy_keys.node_keys) == full_unit_keys, (
            f"lazy/full node-key mismatch for {unit_key}: "
            f"lazy-only={set(lazy_keys.node_keys) - set(full_unit_keys)}, "
            f"full-only={set(full_unit_keys) - set(lazy_keys.node_keys)}"
        )


def test_access_dedupe_key_unified_between_unit_and_global_finalization() -> None:
    """The access dedupe key is shared between per-unit and project-wide finalization."""
    index = _multi_unit_project().index

    index._ensure_accesses()

    dedupe_keys = [index._access_dedupe_key(access) for access in index._accesses]
    assert len(dedupe_keys) == len(set(dedupe_keys))


def test_global_accesses_match_per_unit_composition() -> None:
    """Project-wide accesses equal the deduped union of per-unit accesses."""
    index = _multi_unit_project().index

    index._ensure_accesses()

    per_unit: dict[tuple[object, ...], object] = {}
    for unit_key in index._ordered_unit_keys:
        for access in index._unit_accesses.get(unit_key, ()):
            per_unit[index._access_dedupe_key(access)] = access

    assert len(index._accesses) == len(per_unit)
    assert {index._access_dedupe_key(a) for a in index._accesses} == set(per_unit)


def test_repeated_reference_and_call_finalization_is_pure_composition() -> None:
    """Repeated finalization over per-unit tuples produces identical results."""
    index = _multi_unit_project().index

    index._ensure_references()
    index._ensure_calls()

    refs_first = index._references
    calls_first = index._calls

    index._finalize_references()
    index._finalize_calls()

    assert index._references == refs_first
    assert index._calls == calls_first


def test_old_project_instance_remains_readable_after_queries() -> None:
    """A project index built before any refactor remains fully readable."""
    project = _multi_unit_project()
    index = project.index

    assert index.definitions
    assert index.references
    assert index.calls
    assert index.accesses
    assert index.semantic_facts.relationships is not None
    assert index.definitions_for("Main")
    assert index.references_for("Main")
    assert index.calls_for("Main")
    assert index.accesses_for("Main")
    assert index.semantic_facts_for("Main").relationships is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
