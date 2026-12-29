"""Unit-scoped laziness for the resolved project index families."""

from __future__ import annotations

from collections.abc import Callable
from types import MappingProxyType

import pytest

from sattline_parser import parse_source_text
from sattline_parser.ast import FrameModule, ModuleCode, walk
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    IndexFamily,
    ProjectIndex,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
)
from sattline_parser.project.index import _DeclarationKeyCollector
from sattline_parser.project.resolution import (
    DefinitionNamespace,
    DefinitionSelection,
    SelectionStatus,
)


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


def _lib_source() -> str:
    return _source(
        "Lib",
        typedefs=(
            "   SharedRecord = RECORD DateCode_ 1\n"
            "      Value: integer;\n"
            "      Other: boolean;\n"
            "   ENDDEF (*SharedRecord*);\n"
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
            "   SUBMODULES\n" + _instance("Grand", "GrandType", "G => P") + "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            "      Inside = Abs(P);\n"
            "   ENDDEF (*ChildType*);\n"
        ),
        locals_="   LibValue: integer := 0;\n",
        code="      LibValue = Abs(LibValue);\n",
    )


def _main_source() -> str:
    return _source(
        "Main",
        moduletypes=(
            "   DeadType = MODULEDEFINITION DateCode_ 1\n"
            "   SUBMODULES\n" + _instance("Dead", "MissingType") + "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*DeadType*);\n"
        ),
        locals_=("   Shared: SharedRecord;\n   Data: integer := 0;\n"),
        submodules=(
            _instance("First", "ChildType", "P => Data")
            + "\n"
            + _instance("Second", "ChildType", "P => Data")
            + "\n"
            + _instance("Missing", "NoSuchType")
        ),
        code=("      Data = Shared.Value;\n      Data = Abs(Shared.Value);\n"),
    )


def _unused_source() -> str:
    return _source(
        "Unused",
        typedefs=("   UnusedRecord = RECORD DateCode_ 1\n      Marker: integer;\n   ENDDEF (*UnusedRecord*);\n"),
        locals_="   UnusedValue: integer := 0;\n",
        code="      UnusedValue = Abs(UnusedValue);\n",
    )


def _other_source() -> str:
    return _source(
        "Other",
        typedefs=("   OtherRecord = RECORD DateCode_ 1\n      Count: integer;\n   ENDDEF (*OtherRecord*);\n"),
        moduletypes=(
            "   OtherType = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*OtherType*);\n"
        ),
        locals_="   OtherValue: integer := 0;\n",
        submodules=_instance("OtherInst", "OtherType"),
        code="      OtherValue = Abs(OtherValue);\n",
    )


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(_lib_source(), log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(_main_source(), log_failures=False),
                dependencies=("Lib", "Unused"),
            ),
            "Unused": SattLineProgram(name="Unused", code=parse_source_text(_unused_source(), log_failures=False)),
            "Other": SattLineProgram(name="Other", code=parse_source_text(_other_source(), log_failures=False)),
        }
    )


def _record_project() -> SattLineProject:
    records = _source(
        "Records",
        typedefs=("   SharedRecord = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*SharedRecord*);\n"),
    )
    main = _source(
        "Main",
        locals_=("   Data: SharedRecord;\n   Output: integer := 0;\n"),
        code="      Output = Data.Value;\n",
    )
    other = _source("Other", locals_="   OtherValue: integer := 0;\n")
    return SattLineProject.from_programs(
        {
            "Records": SattLineProgram(name="Records", code=parse_source_text(records, log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(main, log_failures=False),
                dependencies=("Records",),
            ),
            "Other": SattLineProgram(name="Other", code=parse_source_text(other, log_failures=False)),
        }
    )


def test_programs_by_unit_is_a_lightweight_catalog() -> None:
    project = _project()
    index = project.index

    assert index._contexts == {}
    assert index._definitions_built is False
    catalog = index.programs_by_unit()

    assert list(catalog) == sorted(catalog)
    assert set(catalog) == {"LIB", "MAIN", "OTHER", "UNUSED"}
    assert catalog["MAIN"] is project.get("Main")
    assert catalog["LIB"] is project.get("Lib")
    assert index._contexts == {}
    assert index._definitions_built is False
    assert index._references_built is False
    assert isinstance(catalog, MappingProxyType)


def test_unit_scoped_queries_build_only_needed_units() -> None:
    actions: tuple[tuple[str, Callable[[ProjectIndex], Callable[[], object]], set[str]], ...] = (
        ("definitions_for", lambda index: lambda: index.definitions_for("Main"), {"MAIN"}),
        ("references_for", lambda index: lambda: index.references_for("Main"), {"MAIN", "LIB"}),
        ("calls_for", lambda index: lambda: index.calls_for("Main"), {"MAIN", "LIB"}),
        ("accesses_for", lambda index: lambda: index.accesses_for("Main"), {"MAIN", "LIB"}),
        ("module_tree", lambda index: lambda: index.module_tree("Main"), {"MAIN", "LIB"}),
        ("type_graph", lambda index: lambda: index.type_graph("Main"), {"MAIN"}),
        ("scope_graph", lambda index: lambda: index.scope_graph("Main"), {"MAIN"}),
        ("storage_inventory_for", lambda index: lambda: index.storage_inventory_for("Main"), set[str]()),
    )
    for _name, prepare, allowed in actions:
        index = _project().index
        prepare(index)()
        assert set(index._contexts) == allowed
        assert index._definitions_built is False
        assert index._references_built is False
        assert index._calls_built is False
        assert index._module_trees_built is False
        assert index._accesses_built is False
        assert index._full_storage_expansion is None


def test_unit_scoped_results_match_all_unit_projections() -> None:
    scoped = _project().index
    full = _project().index

    definitions = scoped.definitions_for("Main")
    references = scoped.references_for("Main")
    calls = scoped.calls_for("Main")
    accesses = scoped.accesses_for("Main")
    tree = scoped.module_tree("Main")
    inventory = scoped.storage_inventory_for("Main")
    graph = scoped.type_graph("Main")
    scope = scoped.scope_graph("Main")

    full_definitions = full.definitions
    full_references = full.references
    full_calls = full.calls
    full_accesses = full.accesses
    full_tree = full.module_trees()["MAIN"]
    full_inventory = full.storage_inventory
    full_graph = full.type_graph("Main")
    full_scope = full.scope_graph("Main")

    assert definitions == tuple(definition for definition in full_definitions if definition.owner == "MAIN")
    assert references == tuple(reference for reference in full_references if reference.owner == "MAIN")
    assert calls == tuple(call for call in full_calls if call.owner == "MAIN")
    assert accesses == tuple(access for access in full_accesses if access.owner == "MAIN")
    assert tree == full_tree
    assert inventory.instances == tuple(item for item in full_inventory.instances if item.unit == "MAIN")
    assert inventory.locations == tuple(item for item in full_inventory.locations if item.unit == "MAIN")
    assert inventory.unresolved == tuple(item for item in full_inventory.unresolved if item.unit == "MAIN")
    assert graph.owners == full_graph.owners
    scoped_lookup = graph.lookup_record("SharedRecord", unit="Main")
    full_lookup = full_graph.lookup_record("SharedRecord", unit="Main")
    assert scoped_lookup.record is not None
    assert full_lookup.record is not None
    assert scoped_lookup.record.field_names == full_lookup.record.field_names
    assert scope.owner == full_scope.owner
    assert scope.library == full_scope.library
    assert scope.record_graph.owners == full_scope.record_graph.owners
    assert scope.scope_at(("Main",)).scope is not None
    assert scope.resolve_moduletype("ChildType") == full_scope.resolve_moduletype("ChildType")
    assert inventory.locations
    assert any(location.definition_key is not None for location in inventory.locations)
    assert any(
        call.argument_facts and call.argument_facts[0].reference_key is not None
        for call in calls
        if call.program == "Main"
    )
    assert any(reference.text == "Shared.Value" and reference.target_key for reference in references)
    assert any(node.target_key for node in tree if node.kind.value == "instance")


@pytest.mark.parametrize(
    ("family", "expected_contexts"),
    [
        (IndexFamily.DEFINITIONS, {"MAIN"}),
        (IndexFamily.REFERENCES, {"MAIN", "LIB"}),
        (IndexFamily.CALLS, {"MAIN", "LIB"}),
        (IndexFamily.MODULE_TREES, {"MAIN", "LIB"}),
        (IndexFamily.ACCESSES, {"MAIN", "LIB"}),
        (IndexFamily.STORAGE, set[str]()),
        (IndexFamily.SEMANTIC_FACTS, {"MAIN", "LIB", "UNUSED"}),
        (IndexFamily.INSTANTIATION, set[str]()),
        (IndexFamily.PARAMETER_BINDINGS, set[str]()),
    ],
)
def test_ensure_family_scopes_to_one_unit(family: IndexFamily, expected_contexts: set[str]) -> None:
    index = _project().index

    index.ensure_family(family, unit="Main")

    assert set(index._contexts) == expected_contexts
    assert "OTHER" not in index._contexts
    assert index._definitions_built is False
    assert index._references_built is False
    assert index._calls_built is False
    assert index._module_trees_built is False
    assert index._accesses_built is False
    assert index._full_storage_expansion is None
    assert index._semantic_facts_built is False


def test_scoped_families_merge_into_identical_all_unit_aggregates() -> None:
    scoped = _project().index
    full = _project().index

    assert scoped.definitions_for("Main")
    assert scoped.references_for("Main")
    assert scoped.calls_for("Main")
    assert scoped.accesses_for("Main")
    assert scoped.module_tree("Main")
    assert scoped.storage_inventory_for("Main")
    assert scoped.semantic_facts_for("Main")
    expansion = scoped.storage_expansion("Main")
    assert scoped.instance_calls_for_expansion(expansion)
    assert scoped.moduletype_instantiation_graph("Main")
    assert scoped.instantiation_graph("Main")
    assert scoped.parameter_bindings("Main")
    assert scoped._definitions_built is False

    assert scoped.definitions == full.definitions
    assert scoped.references == full.references
    assert scoped.calls == full.calls
    assert scoped.accesses == full.accesses
    assert scoped.module_trees() == full.module_trees()
    assert scoped.storage_inventory == full.storage_inventory
    assert scoped.semantic_facts.journal == full.semantic_facts.journal
    assert scoped.semantic_facts.event == full.semantic_facts.event
    assert scoped.semantic_facts.relationships == full.semantic_facts.relationships
    assert scoped.semantic_facts.instance_calls == full.semantic_facts.instance_calls
    assert scoped.instance_calls_for_expansion(expansion) == full.instance_calls_for_expansion(
        full.storage_expansion("Main")
    )
    assert scoped.moduletype_instantiation_graph() == full.moduletype_instantiation_graph()
    assert scoped.instantiation_graph() == full.instantiation_graph()
    assert scoped.parameter_bindings() == full.parameter_bindings()


def test_storage_scoped_builds_lazy_record_owner_and_matches_full_inventory() -> None:
    scoped_project = _record_project()
    scoped_index = scoped_project.index
    inventory = scoped_index.storage_inventory_for("Main")

    assert set(scoped_index._contexts) == set()
    assert scoped_index._definitions_built is False
    assert scoped_index._full_storage_expansion is None
    locations = [location for location in inventory.locations if location.display_path == "Main.Data.Value"]
    assert len(locations) == 1
    assert locations[0].definition_key is not None

    full_index = _record_project().index
    full_inventory = full_index.storage_inventory
    assert inventory.locations == tuple(item for item in full_inventory.locations if item.unit == "MAIN")
    assert inventory.instances == tuple(item for item in full_inventory.instances if item.unit == "MAIN")
    assert inventory.unresolved == tuple(item for item in full_inventory.unresolved if item.unit == "MAIN")
    scoped_location = scoped_index.storage_locations("Main")[0]
    full_location = next(
        item for item in full_index.storage_locations("Main") if item.display_path == scoped_location.display_path
    )
    assert scoped_location.definition_key == full_location.definition_key

    budgeted = scoped_index.storage_expansion("Main", budget=StorageBudget(max_instances=1))
    assert budgeted.inventory.instances
    with pytest.raises(ValueError, match="unknown storage expansion target"):
        scoped_index._build_storage_expansion(targets=("Missing",), budget=None)


def test_storage_expansion_avoids_unit_contexts_and_matches_full_facts() -> None:
    lazy = _project().index
    lazy_inventory = lazy.storage_inventory
    assert lazy_inventory.instances
    assert lazy_inventory.locations
    assert set(lazy._contexts) == set()
    assert lazy._definitions_built is False
    assert lazy._full_storage_expansion is not None

    full = _project().index
    full._ensure_definitions()
    assert lazy_inventory == full.storage_inventory
    for location in lazy_inventory.locations:
        if location.definition_key is not None:
            assert location.definition_key in full._definitions_by_key


def test_lazy_declaration_keys_match_full_context_keys_and_sequences() -> None:
    seq_source = _source(
        "SeqUnit",
        locals_="   Sink: boolean := False;\n",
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
        module_code=(
            "   SEQUENCE Phase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "      SEQINITSTEP StartStep\n"
            "      SEQTRANSITION TrStart WAIT_FOR StartStep.X\n"
            "      SEQSTEP Running\n"
            "         ACTIVECODE\n"
            "            Sink = Running.X;\n"
            "   ENDSEQUENCE\n"
        ),
    )
    project = SattLineProject.from_programs(
        {"SeqUnit": SattLineProgram(name="SeqUnit", code=parse_source_text(seq_source, log_failures=False))}
    )
    programs = project.index._programs
    lazy = ProjectIndex(programs)
    keys = lazy._unit_declaration_keys("SEQUNIT")
    assert set(lazy._contexts) == set()
    assert lazy._definitions_built is False

    full = ProjectIndex(programs)
    full._ensure_definitions()
    expected_nodes = {
        node_id: key
        for node_id, key in full._definitions_by_node_id.items()
        if full._definitions_by_key[key].owner == "SEQUNIT"
    }
    expected_locations = {
        (module_path, name): key
        for (unit, module_path, name), key in full._definitions_by_location.items()
        if unit == "SEQUNIT"
    }
    assert dict(keys.node_keys) == expected_nodes
    assert dict(keys.location_keys) == expected_locations
    assert any(name == fold_identifier("Phase") for _module_path, name in keys.location_keys)
    assert any(name == fold_identifier("StartStep") for _module_path, name in keys.location_keys)
    assert any(key.startswith("SEQUNIT|moduletype|") for key in expected_nodes.values())


def test_moduletype_reachability_uses_submodule_fields_and_caches() -> None:
    index = _project().index
    reachable = index._moduletype_reachable_unit_keys("MAIN")
    assert reachable == {"MAIN", "LIB"}
    assert set(index._contexts) == set()
    reachable.add("MUTATED")
    assert index._moduletype_reachable_unit_keys("MAIN") == {"MAIN", "LIB"}


def test_lazy_definition_node_keys_and_cached_unit_paths_cover_edge_branches() -> None:
    project = _record_project()
    index = project.index
    records_program = project.get("Records")
    datatypes, _moduletypes = unit_declarations(records_program.code)
    field = datatypes[0].var_list[0]

    mapping = index._definition_node_keys
    assert len(mapping) == 0
    assert list(mapping) == []
    with pytest.raises(KeyError):
        _ = mapping[id(field)]
    assert mapping.get(-1) is None

    graph = index.type_graph("Main")
    assert graph.lookup_field_path("SharedRecord", ["Value"], unit="Main")
    assert id(field) in index._declaration_owner_by_node_id
    lazy_key = mapping[id(field)]
    assert lazy_key
    assert id(field) not in index._definitions_by_node_id
    owner_mapping = index._declaration_owner_by_node_id[id(field)]
    owner_unit = index._unit_by_mapping[owner_mapping]
    collector_keys = index._unit_declaration_keys(owner_unit)
    assert lazy_key == collector_keys.node_keys[id(field)]
    assert lazy_key.startswith(f"{owner_unit}|")
    index._declaration_owner_by_node_id[424242] = "MISSING"
    with pytest.raises(KeyError):
        _ = mapping[424242]
    index._declaration_owner_by_node_id[424243] = "records"
    with pytest.raises(KeyError):
        _ = mapping[424243]
    index._declaration_owner_by_node_id[424244] = "main"
    with pytest.raises(KeyError):
        _ = mapping[424244]
    index._declaration_owner_by_node_id.pop(424242)
    index._declaration_owner_by_node_id.pop(424243)
    index._declaration_owner_by_node_id.pop(424244)

    assert index.definitions_for("Main")
    assert index.definitions_for("Main")
    index._unit_definitions.pop("MAIN")
    assert index.definitions_for("Main")

    assert index.references_for("Main") == index.references_for("Main")
    assert index.calls_for("Main") == index.calls_for("Main")
    assert index.accesses_for("Main") == index.accesses_for("Main")
    assert index.module_tree("Main") is index.module_tree("Main")
    assert index._storage_definition_key("MISSING", (), "X") is None


def test_moduletype_reachability_handles_missing_fake_and_repeated_selections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe_source = _source(
        "Probe",
        moduletypes=(
            "   OrphanType = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*OrphanType*);\n"
        ),
        locals_="   Value: integer := 0;\n",
        submodules=(
            _instance("Ghost", "GhostType")
            + "\n"
            + _instance("Orphan", "OrphanType")
            + "\n"
            + _instance("OrphanAgain", "OrphanType")
            + "\n"
            + _instance("Missing", "NoSuchType")
        ),
    )
    probe_program = SattLineProgram(name="Probe", code=parse_source_text(probe_source, log_failures=False))
    index = SattLineProject.from_programs({"Probe": probe_program}).index
    _records, moduletypes = unit_declarations(probe_program.code)
    orphan_definition = moduletypes[0]
    real_select = index._moduletype_resolver.select

    def fake_select(
        requester: str,
        name: str,
        namespace: DefinitionNamespace | str | None = None,
    ) -> DefinitionSelection[object]:
        folded = name.casefold()
        if folded == "nosuchtype":
            return DefinitionSelection(SelectionStatus.MISSING)
        if folded == "ghosttype":
            return DefinitionSelection(SelectionStatus.FOUND)
        if folded == "orphantype":
            return DefinitionSelection(SelectionStatus.FOUND, definition=orphan_definition, owner="unknown-owner")
        return real_select(requester, name, namespace)

    monkeypatch.setattr(index._moduletype_resolver, "select", fake_select)
    assert index._moduletype_reachable_unit_keys("PROBE") == {"PROBE"}


def test_declaration_key_collector_handles_duplicates_and_fallback_parents() -> None:
    source = _source(
        "Collect",
        typedefs=("   Rec = RECORD DateCode_ 1\n      F: integer;\n   ENDDEF (*Rec*);\n"),
        moduletypes=(
            "   TypeA = MODULEDEFINITION DateCode_ 1\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*TypeA*);\n"
        ),
        submodules=(
            "   FrameA Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 2 (Frame_Module)\n"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ENDDEF (*FrameA*);\n"
        ),
        module_code=(
            "   SEQUENCE Phase (SeqControl) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "      SEQINITSTEP StartStep\n"
            "   ENDSEQUENCE\n"
        ),
    )
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name="Collect", code=picture)
    collector = _DeclarationKeyCollector("COLLECT", program)
    datatypes, moduletypes = unit_declarations(picture)
    record = datatypes[0]
    moduletype = moduletypes[0]
    frame = next(node for node in picture.submodules if isinstance(node, FrameModule))
    modulecode = next(event.node for event in walk(picture) if isinstance(event.node, ModuleCode))
    other = parse_source_text(_source("Other"), log_failures=False)

    collector._visit_module(frame, ())
    collector._visit_module(frame, ())
    collector._visit_moduletype(moduletype, ())
    collector._visit_moduletype(moduletype, ())
    collector._visit_datatype(record, ())
    collector._visit_datatype(record, ())
    variable = record.var_list[0]
    variable_event = next(event for event in walk(picture) if event.node is variable)
    collector._visit_variable(variable, variable_event, ())
    collector._visit_variable(variable, variable_event, ())
    collector._visit_modulecode(modulecode, (other,))
    collector._visit_modulecode(modulecode, (other,))
    assert collector._node_keys[id(record)]
    assert collector._location_keys
