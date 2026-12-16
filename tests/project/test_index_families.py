"""Lazy index families, scoped accessors, and storage family caching."""

from __future__ import annotations

from sattline_parser import parse_source_text
from sattline_parser.project import (
    AccessRole,
    IndexFamily,
    ProjectIndex,
    SattLineProgram,
    SattLineProject,
    StorageBudget,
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


def _footer(code: str = "") -> str:
    module_code = f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}" if code else ""
    return f"ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n{module_code}ENDDEF (*BasePicture*);\n"


def _source(name: str, *, locals_: str = "", submodules: str = "", code: str = "") -> str:
    return (
        _header(name)
        + "TYPEDEFINITIONS\n"
        + "   Child = MODULEDEFINITION DateCode_ 1\n"
        + "   MODULEPARAMETERS\n"
        + "      P: integer;\n"
        + "   ModuleDef\n"
        + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "   ModuleCode\n"
        + "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + "      P = Abs(P);\n"
        + "   ENDDEF (*Child*);\n"
        + (f"LOCALVARIABLES\n{locals_}" if locals_ else "")
        + (f"SUBMODULES\n{submodules}" if submodules else "")
        + _footer(code)
    )


def _project() -> SattLineProject:
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(
            _source(
                "Main",
                locals_="   X: integer := 0;\n",
                submodules="   Inst Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( P => X );\n",
                code="      X = Abs(X);\n",
            ),
            log_failures=False,
        ),
    )
    return SattLineProject.from_programs({"Main": program})


def test_construction_and_definitions_are_lightweight() -> None:
    project = _project()
    index = project.index
    assert isinstance(index, ProjectIndex)
    assert index._definitions_built is False
    assert index._references_built is False
    assert index._calls_built is False
    assert index._full_storage_expansion is None
    assert index._storage_expansion_cache == {}
    assert index._semantic_facts_built is False
    assert index._semantic_facts.instance_calls == ()

    assert index.definitions
    assert index._definitions_built is True
    assert index._full_storage_expansion is None
    assert index._storage_expansion_cache == {}
    assert index._semantic_facts_built is False


def test_ensure_family_and_scoped_queries() -> None:
    index = _project().index
    index.ensure_family(IndexFamily.DEFINITIONS)
    assert index._definitions_built is True
    index.ensure_family("module-trees")
    assert index.module_tree("Main").root.name == "Main"
    trees = index.module_trees()
    assert set(trees) == {"MAIN"}
    assert trees["MAIN"] is index.module_tree("Main")

    definitions = index.definitions_for("Main")
    assert definitions == index.definitions_for("MAIN")
    assert {definition.owner for definition in definitions} == {"MAIN"}
    assert index.references_for("main")
    assert all(reference.owner == "MAIN" for reference in index.references_for("Main"))
    assert index.calls_for("Main")
    assert all(call.owner == "MAIN" for call in index.calls_for("Main"))
    assert index.definitions_for() == index.definitions
    assert index.references_for() == index.references
    assert index.calls_for() == index.calls
    for method in (index.definitions_for, index.references_for, index.calls_for, index.accesses_for):
        try:
            method("Missing")
        except KeyError:
            pass
        else:
            raise AssertionError("unknown unit did not raise KeyError")
    try:
        index.ensure_family("missing-family")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown family did not raise ValueError")


def test_storage_and_semantic_families_are_lazy_and_scoped() -> None:
    index = _project().index
    index.ensure_family(IndexFamily.DEFINITIONS)
    assert index._full_storage_expansion is None
    assert index._storage_expansion_cache == {}

    inventory = index.storage_inventory_for("Main")
    assert index._full_storage_expansion is None
    assert set(index._storage_expansion_cache) == {"MAIN"}
    assert inventory is index.storage_inventory_for("main")
    assert all(instance.unit == "MAIN" for instance in inventory.instances)
    assert index._semantic_facts_built is False

    expansion = index.storage_expansion("MAIN")
    assert expansion.calls
    assert expansion.inventory is inventory
    assert expansion.budget == StorageBudget.default()
    index.ensure_family("storage", unit="Main")
    assert index._full_storage_expansion is None

    scoped_facts = index.semantic_facts_for("Main")
    assert scoped_facts.instance_calls
    assert index._semantic_facts_by_unit["MAIN"] is scoped_facts
    assert index.semantic_facts_for("main") is scoped_facts
    assert index._semantic_facts_built is False

    full = index.semantic_facts
    assert index._semantic_facts_built is True
    assert index._full_storage_expansion is not None
    assert full.instance_calls == scoped_facts.instance_calls
    assert index.journal_facts is full.journal
    assert index.event_facts is full.event
    assert index.semantic_call_relationships == full.relationships

    custom = index.semantic_facts_for("Main", budget=StorageBudget(max_instances=1))
    assert custom.instance_calls == ()


def test_ensure_family_covers_every_family_and_scoped_semantic_branches() -> None:
    index = _project().index
    index.ensure_family("DEFINITIONS")
    index.ensure_family(IndexFamily.REFERENCES)
    index.ensure_family(IndexFamily.CALLS)
    index.ensure_family(IndexFamily.MODULE_TREES)
    index.ensure_family(IndexFamily.ACCESSES)
    index.ensure_family(IndexFamily.STORAGE)
    index.ensure_family(IndexFamily.STORAGE, unit="Main")
    index.ensure_family(IndexFamily.SEMANTIC_FACTS)
    index.ensure_family(IndexFamily.SEMANTIC_FACTS, unit="Main")
    index.ensure_family(IndexFamily.INSTANTIATION)
    index.ensure_family(IndexFamily.PARAMETER_BINDINGS, unit="Main")

    full = index.semantic_facts_for(None)
    assert full.instance_calls
    scoped_budget = index.semantic_facts_for("Main", budget=StorageBudget(max_instances=1))
    assert scoped_budget.instance_calls == ()
    budgeted_full = index.semantic_facts_for(None, budget=StorageBudget(max_instances=1))
    assert budgeted_full.instance_calls == ()
    try:
        index.semantic_facts_for("Missing")
    except KeyError:
        pass
    else:
        raise AssertionError("unknown semantic unit did not raise KeyError")


def test_accesses_family_builds_from_references() -> None:
    index = _project().index
    assert index._accesses_built is False
    accesses = index.accesses
    assert index._accesses_built is True
    assert accesses
    assert all(access.role in set(AccessRole) for access in accesses)
    assert index.accesses_for("Main") == accesses
    assert index.accesses_by_role(AccessRole.READ)
    assert index.accesses_by_role("read") == index.accesses_by_role(AccessRole.READ)
