"""Unit tests for the project-layer domain model.

Covers the ``sattline_parser.project`` value types, the registry contract, the
DependencyGraph, and the structured load errors. ``SattLineProject.load`` is
end-to-end in ``tests/project/test_loader.py``.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import BasePicture, GraphicsBinding
from sattline_parser.project import (
    ArtifactLoadError,
    DependencyDeclarations,
    DependencyGraph,
    DependencyNotFoundError,
    DependencyParseError,
    GraphicsMessage,
    GraphicsModel,
    LoadMode,
    ProgramFormat,
    ProjectLoadError,
    SattLineProgram,
    SattLineProject,
    UnitIdentity,
)

from ._support import write_file

_SMALL_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def _code() -> BasePicture:
    return parse_source_text(_SMALL_PROGRAM)


def test_load_mode_members() -> None:
    assert issubclass(LoadMode, Enum)
    assert LoadMode.DRAFT.value == "draft"
    assert LoadMode.OFFICIAL.value == "official"
    assert set(LoadMode) == {LoadMode.DRAFT, LoadMode.OFFICIAL}


def test_program_format_fields() -> None:
    fmt = ProgramFormat(mode=LoadMode.DRAFT, code_ext=".s", graphics_ext=".g", deps_ext=".d")
    assert fmt.mode is LoadMode.DRAFT
    assert (fmt.code_ext, fmt.graphics_ext, fmt.deps_ext) == (".s", ".g", ".d")


def test_program_format_extensions_default_to_none() -> None:
    fmt = ProgramFormat(mode=LoadMode.OFFICIAL)
    assert (fmt.code_ext, fmt.graphics_ext, fmt.deps_ext) == (None, None, None)


def test_graphics_message_fields() -> None:
    msg = GraphicsMessage(severity="warning", message="composite label unknown", line=3, column=5)
    assert msg.severity == "warning"
    assert msg.message == "composite label unknown"
    assert (msg.line, msg.column, msg.length) == (3, 5, 1)


def test_graphics_model_holds_parse_result() -> None:
    binding = GraphicsBinding(kind="DspPicturePictureDisplay", raw_text="DspPicturePICT", value=None)
    message = GraphicsMessage(severity="error", message="unable to resolve", line=1, column=1)
    model = GraphicsModel(bindings=(binding,), messages=(message,))

    assert model.bindings == (binding,)
    assert model.messages == (message,)


def test_graphics_model_defaults() -> None:
    model = GraphicsModel()

    assert model.bindings == ()
    assert model.messages == ()


def test_sattline_program_defaults() -> None:
    program = SattLineProgram(name="p1", code=_code())
    assert program.graphics is None
    assert program.dependencies == ()
    assert program.dependency_declarations == DependencyDeclarations.empty()
    assert program.format.mode is LoadMode.OFFICIAL


def test_sattline_program_derives_dependency_declarations_from_dependencies() -> None:
    program = SattLineProgram(name="p1", code=_code(), dependencies=("Dep", "dep"))

    assert program.dependency_declarations.spellings == ("Dep", "dep")
    assert [entry.duplicate for entry in program.dependency_declarations.entries] == [False, True]
    assert program.dependency_declarations.effective_names == ("Dep",)
    assert program.dependency_declarations.lookup_names == ("Dep",)


def test_sattline_program_keeps_explicit_dependency_declarations() -> None:
    declarations = DependencyDeclarations.from_text("First\nLast\nFirst\n")
    program = SattLineProgram(
        name="p1",
        code=_code(),
        dependencies=declarations.spellings,
        dependency_declarations=declarations,
    )

    assert program.dependency_declarations is declarations
    assert program.dependency_declarations.lookup_names == ("Last", "First")


def test_sattline_program_fully_specified() -> None:
    code = _code()
    model = GraphicsModel()
    fmt = ProgramFormat(mode=LoadMode.DRAFT, code_ext=".s", graphics_ext=".g", deps_ext=".d")
    program = SattLineProgram(name="p1", code=code, graphics=model, dependencies=("p2", "P3"), format=fmt)
    assert program.code is code
    assert program.graphics is model
    assert program.dependencies == ("p2", "P3")
    assert program.format is fmt


def test_project_get_contains_programs_case_insensitive() -> None:
    project = SattLineProject.from_programs({"P1": SattLineProgram(name="P1", code=_code())})
    assert "P1" in project
    assert "p1" in project
    assert "nope" not in project
    assert project.get("p1").name == "P1"
    assert list(project.programs()) == ["p1"]
    assert project.programs()["p1"].name == "P1"


def test_from_programs_rejects_a_key_that_disagrees_with_the_program_name() -> None:
    program = SattLineProgram(name="B", code=_code())

    with pytest.raises(ValueError, match="does not match program name"):
        SattLineProject.from_programs({"A": program})


def test_from_programs_rejects_two_keys_that_fold_together() -> None:
    first = SattLineProgram(name="Util", code=_code())
    second = SattLineProgram(name="UTIL", code=_code())

    with pytest.raises(ValueError, match="fold to"):
        SattLineProject.from_programs({"Util": first, "UTIL": second})


def test_from_programs_rejects_two_names_that_casefold_together() -> None:
    """``Straße`` and ``STRASSE`` share a view key, so the mapping cannot hold both."""
    sharp = SattLineProgram(name="Straße", code=_code())
    upper = SattLineProgram(name="STRASSE", code=_code())

    with pytest.raises(ValueError, match="fold to"):
        SattLineProject.from_programs({"Straße": sharp, "STRASSE": upper})


def test_project_get_missing_raises_key_error() -> None:
    project = SattLineProject()
    with pytest.raises(KeyError, match="no loaded program"):
        project.get("missing")


def test_program_exposes_language_and_artifact_identity(tmp_path: Path) -> None:
    program = SattLineProgram(name="Util", code=_code(), source_path=tmp_path / "Util.s")

    assert program.identity == UnitIdentity.of("UTIL")
    assert (program.identity.key, program.identity.spelling) == ("UTIL", "Util")
    assert program.artifact_identity is not None
    assert program.artifact_identity.path == (tmp_path / "Util.s").resolve()
    assert SattLineProgram(name="Util", code=_code()).artifact_identity is None


def test_project_identity_of_uses_the_designated_unit() -> None:
    project = SattLineProject.from_programs({"Util": SattLineProgram(name="Util", code=_code())})

    assert project.identity_of("uTiL") == UnitIdentity.of("Util")
    assert project.identity_of("Unknown") == UnitIdentity.of("Unknown")


def test_project_dependencies_and_dependents() -> None:
    a = SattLineProgram(name="A", code=_code(), dependencies=("B",))
    b = SattLineProgram(name="B", code=_code())
    project = SattLineProject.from_programs({"A": a, "B": b})
    assert project.dependencies_of("A") == ("B",)
    assert project.dependencies_of("a") == ("B",)
    assert project.dependents_of("b") == ("A",)
    assert project.dependents_of("A") == ()


def test_project_graph_derives_nodes_and_edges() -> None:
    a = SattLineProgram(name="A", code=_code(), dependencies=("B",))
    b = SattLineProgram(name="B", code=_code())
    c = SattLineProgram(name="C", code=_code())
    project = SattLineProject.from_programs({"A": a, "B": b, "C": c})
    graph = project.graph()
    assert graph.nodes == ("a", "b", "c")
    assert graph.edges == (("a", "b"),)
    assert graph.dependencies_of("A") == ("b",)
    assert graph.dependencies_of("C") == ()
    assert graph.dependents_of("B") == ("a",)
    assert graph.dependents_of("A") == ()


def test_a_declared_dependency_that_is_not_loaded_keeps_its_own_edge() -> None:
    """``from_programs`` describes declared structure, not just the closure."""
    a = SattLineProgram(name="A", code=_code(), dependencies=("Ghost",))
    project = SattLineProject.from_programs({"A": a})

    graph = project.graph()

    assert graph.nodes == ("a",)
    assert graph.edges == (("a", "ghost"),)


def test_dependency_graph_standalone() -> None:
    graph = DependencyGraph(nodes=("a", "b"), edges=(("a", "b"),))
    assert graph.nodes == ("a", "b")
    assert graph.dependencies_of("other") == ()
    assert graph.dependents_of("other") == ()


def test_dependency_graph_resolves_an_exact_node_before_a_casefolded_one() -> None:
    """Units of a shared casefold key are keyed by language identity."""
    graph = DependencyGraph(nodes=("STRASSE", "STRAßE", "main"), edges=(("main", "STRASSE"),))

    assert graph.dependencies_of("Main") == ("STRASSE",)
    assert graph.dependencies_of("MAIN") == ("STRASSE",)
    assert graph.dependents_of("STRASSE") == ("main",)
    assert graph.dependents_of("strasse") == ("main",)
    assert graph.dependents_of("Straße") == ()


def test_project_load_wires_discovery_and_dependencies(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _SMALL_PROGRAM)
    write_file(tmp_path, "Main.l", "Lib\n")
    write_file(tmp_path, "Lib.s", _SMALL_PROGRAM)
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"])
    assert project.get("Main").dependencies == ("Lib",)
    assert project.get("Lib").name == "Lib"
    assert project.graph().edges == (("main", "lib"),)


def test_project_load_accepts_cache_dir(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _SMALL_PROGRAM)
    cache_dir = tmp_path / "cache"
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=cache_dir)
    assert project.get("Main").name == "Main"
    assert cache_dir.exists()


def test_project_load_error_surfaces_program_and_message() -> None:
    error = ProjectLoadError(program="P1", message="boom")
    assert error.program == "P1"
    assert error.dependency is None
    assert str(error) == "P1: boom"


def test_project_load_error_surfaces_dependency() -> None:
    error = ProjectLoadError(program="P1", message="boom", dependency="D")
    assert error.dependency == "D"
    assert str(error) == "P1: boom (dependency 'D')"


def test_project_load_error_subclasses() -> None:
    assert issubclass(DependencyNotFoundError, ProjectLoadError)
    assert issubclass(DependencyParseError, ProjectLoadError)
    assert issubclass(ArtifactLoadError, ProjectLoadError)
    assert DependencyNotFoundError("P", "not found", dependency="D").program == "P"
    assert DependencyParseError("P", "bad").dependency is None
    assert ArtifactLoadError("P", "missing .g").program == "P"


def test_combine_shares_frozen_programs_without_copying() -> None:
    first = SattLineProject.from_programs({"A": SattLineProgram(name="A", code=_code())})
    second = SattLineProject.from_programs({"B": SattLineProgram(name="B", code=_code())})
    combined = SattLineProject.combine((first, second))

    assert set(combined.programs()) == {"a", "b"}
    assert combined.get("A").code is first.get("A").code
    assert combined.get("B").code is second.get("B").code


def test_combine_keeps_the_first_program_for_a_folded_name() -> None:
    first = SattLineProject.from_programs({"Main": SattLineProgram(name="Main", code=_code())})
    duplicate = SattLineProject.from_programs({"MAIN": SattLineProgram(name="MAIN", code=_code())})

    combined = SattLineProject.combine((first, duplicate))

    assert combined.get("Main").name == "Main"
    assert combined.get("Main").code is first.get("Main").code
    assert combined.get("main").name == "Main"
