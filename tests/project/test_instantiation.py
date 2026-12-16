"""Static and concrete module instantiation graphs and parameter bindings."""

from __future__ import annotations

import json

from sattline_parser import parse_source_text
from sattline_parser.models.walk import unit_declarations
from sattline_parser.project import (
    InstantiationNodeKind,
    InstantiationStatus,
    SattLineProgram,
    SattLineProject,
    StorageUnresolvedReason,
    SymbolKind,
    UnresolvedReason,
)
from sattline_parser.project.instantiation import (
    ModuleInstantiationEdge,
    ModuleInstantiationGraph,
    ModuleInstantiationNode,
    _kind_from_storage,
    _scope_static_graph,
    _status_from_storage,
    build_instantiation_graph,
    build_moduletype_instantiation_graph,
)
from sattline_parser.project.resolution import (
    DefinitionNamespace,
    DefinitionResolver,
    dependency_entries_from_programs,
)
from sattline_parser.project.storage import (
    ExpandedModuleInstance,
    StorageExpansion,
    StorageInstanceKind,
    StorageInstanceStatus,
    StorageInventory,
)


def _header(name: str) -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )


def _footer() -> str:
    return "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nENDDEF (*BasePicture*);\n"


def _empty_type(name: str, *, private: bool = False) -> str:
    qualifier = "PRIVATE_ " if private else ""
    return (
        f"   {name} = {qualifier}MODULEDEFINITION DateCode_ 1\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{name}*);\n"
    )


def _lib_source() -> str:
    return (
        _header("Lib")
        + "TYPEDEFINITIONS\n"
        + _empty_type("HiddenType", private=True)
        + "   PublicType = MODULEDEFINITION DateCode_ 2\n"
        + "   SUBMODULES\n"
        + "      Inner Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : HiddenType;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*PublicType*);\n"
        + _footer()
    )


def _main_source() -> str:
    return (
        _header("Main")
        + "SUBMODULES\n"
        + "   Pub Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : PublicType;\n"
        + "   Hid Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : HiddenType;\n"
        + "   Gone Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Nope;\n"
        + _footer()
    )


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(_lib_source(), log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(_main_source(), log_failures=False),
                dependencies=("Lib",),
            ),
        }
    )


def test_static_moduletype_graph_resolves_private_and_missing_edges() -> None:
    project = _project()
    index = project.index
    graph = index.moduletype_instantiation_graph()
    main_root = index.definitions_of("Main", kind=SymbolKind.PROGRAM)[0].key
    lib_root = index.definitions_of("Lib", kind=SymbolKind.PROGRAM)[0].key
    public_key = index.definitions_of("PublicType")[0].key
    hidden_key = index.definitions_of("HiddenType")[0].key

    main_node = graph.node(main_root)
    lib_node = graph.node(lib_root)
    public_node = graph.node(public_key)
    assert main_node is not None and lib_node is not None
    assert {main_node.key, lib_node.key} == {main_root, lib_root}
    assert public_node is not None
    assert public_node.kind is InstantiationNodeKind.MODULE_TYPE
    assert graph.node("missing") is None

    main_edges = {edge.instance_name: edge for edge in graph.edges_from(main_root)}
    assert main_edges["Pub"].target_key == public_key
    assert main_edges["Pub"].status is InstantiationStatus.RESOLVED
    assert main_edges["Pub"].resolved is True
    assert main_edges["Hid"].target_key == hidden_key
    assert main_edges["Hid"].status is InstantiationStatus.RESOLVED
    assert main_edges["Hid"].unresolved_reason is None
    assert main_edges["Gone"].status is InstantiationStatus.UNRESOLVED_MISSING
    assert main_edges["Gone"].unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER

    public_edges = graph.edges_from(public_key)
    assert [edge.target_key for edge in public_edges] == [hidden_key]
    assert public_edges[0].resolved is True
    assert set(graph.edges_to(hidden_key)) == {main_edges["Hid"], public_edges[0]}
    assert [child.key for child in graph.children(public_key)] == [hidden_key]
    assert [fact.name for fact in graph.unresolved] == ["Gone"]
    assert {fact.reason for fact in graph.unresolved} == {UnresolvedReason.NO_SELECTED_OWNER}
    assert len(graph.unresolved_edges()) == 1
    assert [edge.instance_name for edge in iter(graph)] == [edge.instance_name for edge in graph.edges]

    encoded = json.dumps(graph.to_json())
    assert "PublicType" in encoded
    assert "unresolved-missing" in encoded


def test_static_moduletype_graph_scopes_to_unit_reachability() -> None:
    project = _project()
    index = project.index
    main_root = index.definitions_of("Main", kind=SymbolKind.PROGRAM)[0].key
    lib_root = index.definitions_of("Lib", kind=SymbolKind.PROGRAM)[0].key
    public_key = index.definitions_of("PublicType")[0].key
    hidden_key = index.definitions_of("HiddenType")[0].key

    scoped = project.moduletype_instantiation_graph("Main")
    assert scoped.roots == (main_root,)
    assert {node.key for node in scoped.nodes} == {main_root, public_key, hidden_key}
    assert scoped.node(lib_root) is None
    assert {edge.instance_name for edge in scoped.edges_from(public_key)} == {"Inner"}
    assert all(edge.target_key is not None for edge in scoped.edges_from(public_key))


def test_static_moduletype_graph_marks_cycles() -> None:
    source = (
        _header("Loopy")
        + "TYPEDEFINITIONS\n"
        + "   Loop = MODULEDEFINITION DateCode_ 1\n"
        + "   SUBMODULES\n"
        + "      Self Invocation ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4 ) : Loop;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*Loop*);\n"
        + _footer()
    )
    project = SattLineProject.from_programs(
        {"Loopy": SattLineProgram(name="Loopy", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.moduletype_instantiation_graph()
    loop_key = index.definitions_of("Loop")[0].key
    loop_edges = list(graph.edges_from(loop_key))
    assert len(loop_edges) == 1
    assert loop_edges[0].cycle is True
    assert loop_edges[0].status is InstantiationStatus.CYCLE
    assert loop_edges[0].unresolved_reason is UnresolvedReason.MODULE_TYPE_CYCLE
    assert loop_edges[0].resolved is True
    assert any(fact.reason is UnresolvedReason.MODULE_TYPE_CYCLE for fact in graph.unresolved)


def _concrete_source() -> str:
    return (
        _header("Main")
        + "TYPEDEFINITIONS\n"
        + "   Child = MODULEDEFINITION DateCode_ 1\n"
        + "   MODULEPARAMETERS\n"
        + "      P: integer;\n"
        + "      Q: integer;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*Child*);\n"
        + "LOCALVARIABLES\n"
        + "   X: integer := 0;\n"
        + "SUBMODULES\n"
        + "   Inst1 Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( P => X, Q => MissingQ );\n"
        + "   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MissingType;\n"
        + _footer()
    )


def test_instantiation_helpers_cover_unresolved_and_kind_branches() -> None:
    assert _status_from_storage(StorageInstanceStatus.PRIVATE_MODULE_TYPE, None) == (
        InstantiationStatus.UNRESOLVED_PRIVATE,
        UnresolvedReason.PRIVATE_DEFINITION,
    )
    assert _status_from_storage(StorageInstanceStatus.MODULE_TYPE_CYCLE, None) == (
        InstantiationStatus.CYCLE,
        UnresolvedReason.MODULE_TYPE_CYCLE,
    )
    assert _status_from_storage(StorageInstanceStatus.UNKNOWN_MODULE_TYPE, None) == (
        InstantiationStatus.UNRESOLVED_MISSING,
        UnresolvedReason.NO_SELECTED_OWNER,
    )
    assert _kind_from_storage(StorageInstanceKind.PROGRAM) is InstantiationNodeKind.PROGRAM
    assert _kind_from_storage(StorageInstanceKind.MODULE) is InstantiationNodeKind.MODULE
    assert _kind_from_storage(StorageInstanceKind.FRAME) is InstantiationNodeKind.FRAME
    assert _kind_from_storage(StorageInstanceKind.MODULE_TYPE) is InstantiationNodeKind.INSTANCE

    node = ModuleInstantiationNode(
        key="root",
        kind=InstantiationNodeKind.PROGRAM,
        name="Root",
        owner="ROOT",
        program="Root",
        definition_key="def",
        module_path=("Root",),
        display_path="Root",
        status=InstantiationStatus.UNRESOLVED_MISSING,
    )
    assert node.resolved is False
    missing_child = ModuleInstantiationEdge(
        source_key="root",
        target_key=None,
        owner="ROOT",
        program="Root",
        instance_name="Missing",
        moduletype_name="Missing",
        status=InstantiationStatus.UNRESOLVED_MISSING,
        resolved=False,
    )
    graph = ModuleInstantiationGraph(
        nodes=(node,),
        edges=(
            missing_child,
            ModuleInstantiationEdge(
                source_key="root",
                target_key="ghost",
                owner="ROOT",
                program="Root",
                instance_name="Ghost",
                moduletype_name="Ghost",
            ),
            ModuleInstantiationEdge(
                source_key="root",
                target_key="root",
                owner="ROOT",
                program="Root",
                instance_name="Self",
                moduletype_name="Root",
            ),
            ModuleInstantiationEdge(
                source_key="root",
                target_key="root",
                owner="ROOT",
                program="Root",
                instance_name="Self2",
                moduletype_name="Root",
            ),
        ),
    )
    assert graph.children("root") == (node,)

    instances = (
        ExpandedModuleInstance(
            unit="ROOT",
            program="Root",
            library=None,
            file=None,
            source="root",
            path=("Root",),
            kind=StorageInstanceKind.FRAME,
            name="Root",
        ),
        ExpandedModuleInstance(
            unit="ROOT",
            program="Root",
            library=None,
            file=None,
            source="root",
            path=("Root", "M"),
            parent_path=("Root",),
            kind=StorageInstanceKind.MODULE,
            name="M",
        ),
    )
    expansion = StorageExpansion(
        inventory=StorageInventory(instances=instances, locations=(), unresolved=()),
        calls=(),
        assignments=(),
    )
    concrete = build_instantiation_graph(expansion)
    assert {item.kind for item in concrete.nodes} == {
        InstantiationNodeKind.FRAME,
        InstantiationNodeKind.MODULE,
    }


def test_static_builder_covers_missing_keys_private_and_nested_modules() -> None:
    nested_source = (
        _header("Nested")
        + "TYPEDEFINITIONS\n"
        + _empty_type("Target")
        + "SUBMODULES\n"
        + "   Outer Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 1\n"
        + "   SUBMODULES\n"
        + "      Inner Invocation ( 0.0 , 0.0 , 0.0 , 0.3 , 0.3 ) : Target;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ENDDEF (*Outer*);\n"
        + _footer()
    )
    program = SattLineProgram(name="Nested", code=parse_source_text(nested_source, log_failures=False))
    project = SattLineProject.from_programs({"Nested": program})
    graph = project.index.moduletype_instantiation_graph()
    assert any(edge.instance_name == "Inner" for edge in graph.edges)

    lib_source = _header("Lib") + "TYPEDEFINITIONS\n" + _empty_type("Target") + _footer()
    lib_program = SattLineProgram(name="Lib", code=parse_source_text(lib_source, log_failures=False))
    main_program = SattLineProgram(
        name="Main",
        code=parse_source_text(
            _header("Main")
            + "SUBMODULES\n"
            + "   Use Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Target;\n"
            + _footer(),
            log_failures=False,
        ),
        dependencies=("Lib",),
    )
    units = [("lib", "LIB", lib_program), ("main", "MAIN", main_program)]
    entries = dependency_entries_from_programs({"lib": lib_program, "main": main_program})
    resolver = DefinitionResolver(
        programs={"lib": lib_program, "main": main_program},
        lookup_dependencies={"main": ("lib",), "lib": ()},
        definitions_of=lambda current: unit_declarations(current.code)[1],
        name_of=lambda definition: definition.name,
        is_private=lambda _definition: True,
        namespace=DefinitionNamespace.MODULETYPE,
        dependency_entries=entries,
    )
    private_graph = build_moduletype_instantiation_graph(
        units,
        resolver=resolver,
        definition_key_for_node={},
        definition_lookup=lambda _key: None,
    )
    assert any(edge.status is InstantiationStatus.UNRESOLVED_PRIVATE for edge in private_graph.edges)
    assert (
        build_moduletype_instantiation_graph(
            units,
            resolver=resolver,
            definition_key_for_node={},
            definition_lookup=lambda _key: None,
            unit_key="missing",
        ).nodes
        == ()
    )

    # Missing definition keys skip module-type nodes while program roots remain.
    index = project.index
    missing_keys = build_moduletype_instantiation_graph(
        [("nested", "NESTED", program)],
        resolver=index._moduletype_resolver,
        definition_key_for_node={id(program.code): "program-key"},
        definition_lookup=lambda key: None,
    )
    assert any(node.key == "program-key" for node in missing_keys.nodes)
    assert _scope_static_graph({}, [], None, set()) == ({}, [])


def test_concrete_instantiation_graph_and_parameter_bindings() -> None:
    project = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(_concrete_source(), log_failures=False))}
    )
    index = project.index
    graph = index.instantiation_graph("Main")
    assert graph == project.module_instantiation_graph("Main")
    root = graph.node("Main")
    assert root is not None
    assert root.kind is InstantiationNodeKind.PROGRAM
    assert root.definition_key == index.definitions_of("Main", kind=SymbolKind.PROGRAM)[0].key

    instance = graph.node("Main.Inst1")
    assert instance is not None
    assert instance.kind is InstantiationNodeKind.INSTANCE
    assert instance.status is InstantiationStatus.RESOLVED
    assert instance.moduletype_name == "Child"
    assert len(instance.parameter_bindings) == 2
    broken = graph.node("Main.Broken")
    assert broken is not None
    assert broken.status is InstantiationStatus.UNRESOLVED_MISSING
    assert broken.unresolved_reason is UnresolvedReason.NO_SELECTED_OWNER

    assert [edge.instance_name for edge in graph.edges_from("Main")] == ["Broken", "Inst1"]
    assert [child.key for child in graph.children("Main")] == ["Main.Broken", "Main.Inst1"]
    broken_edge = next(edge for edge in graph.edges_from("Main") if edge.instance_name == "Broken")
    assert broken_edge.target_key == "Main.Broken"
    assert broken_edge.resolved is False
    assert broken_edge.status is InstantiationStatus.UNRESOLVED_MISSING
    assert broken_edge in graph.unresolved_edges()
    assert {fact.reason for fact in graph.unresolved} >= {
        StorageUnresolvedReason.UNKNOWN_MODULE_TYPE,
        StorageUnresolvedReason.PARAMETER_UNRESOLVED,
    }
    assert graph.roots == ("Main",)
    assert json.dumps(graph.to_json()).startswith("{")

    bindings = index.parameter_bindings("Main")
    assert {binding.formal_name for binding in bindings} == {"P", "Q"}
    by_formal = {binding.formal_name: binding for binding in bindings}
    assert by_formal["P"].resolved is True
    assert by_formal["P"].unresolved_reason is None
    assert by_formal["Q"].resolved is False
    assert by_formal["Q"].unresolved_reason is not None
    assert len(index.parameter_bindings("main", formal="p")) == 1
    unresolved = index.parameter_bindings("Main", unresolved_only=True)
    assert [binding.formal_name for binding in unresolved] == ["Q"]
    assert len(index.parameter_bindings("Main", instance_path=("Main", "Inst1"))) == 2
    assert index.parameter_bindings("Main", instance_path=("Other",)) == ()
    assert project.parameter_bindings("Main", formal="P") == index.parameter_bindings("Main", formal="P")

    assert project.instantiation_graph("Main") == graph
    assert project.semantic_facts_for("Main").instance_calls == index.instance_calls
