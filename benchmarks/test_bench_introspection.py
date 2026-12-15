"""Benchmarks for the resolved project index: build, queries, and memory."""

from __future__ import annotations

import gc
import tracemalloc
from collections.abc import Callable
from typing import Protocol

import pytest

from sattline_parser.project import LoadMode, ProjectIndex, SattLineProject

_ROOT_KEYWORD = '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'


class _Benchmark(Protocol):
    def __call__[T](self, function: Callable[..., T], *args: object, **kwargs: object) -> T: ...


def _model_source(name: str, *, type_count: int, dependency: str | None) -> str:
    blocks: list[str] = []
    for index in range(type_count):
        instance = ""
        if dependency is not None and index == 0:
            instance = (
                "   SUBMODULES\n"
                "      Child Invocation\n"
                "         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4\n"
                f"          ) : {dependency}Type0;\n"
            )
        blocks.append(
            f"   {name}Type{index} = MODULEDEFINITION DateCode_ 1\n"
            "   MODULEPARAMETERS\n"
            f"      P{index}: real;\n"
            "   LOCALVARIABLES\n"
            f"      V{index}: integer := 0;\n"
            f"{instance}"
            "   ModuleDef\n"
            "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "   ModuleCode\n"
            "   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
            f"      V{index} = Abs(P{index});\n"
            f"   ENDDEF (*{name}Type{index}*);\n"
        )
    locals_block = "".join(f"   Value{index}: real := {index}.0;\n" for index in range(20))
    code = "".join(f"      Value{index} = Abs(Value{index});\n" for index in range(20))
    return (
        _ROOT_KEYWORD
        + '"Original file date: ---"\n'
        + f'"Program date: 2026-04-23-12:00:00.000, name: {name}"\n\n'
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        + "TYPEDEFINITIONS\n"
        + "".join(blocks)
        + "LOCALVARIABLES\n"
        + locals_block
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n"
        + "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + code
        + "ENDDEF (*BasePicture*);\n"
    )


@pytest.fixture(scope="session")
def scale_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[SattLineProject, int]:
    """A multi-library project with many declarations and calls."""
    root = tmp_path_factory.mktemp("bench-introspection")
    unit_count = 8
    type_count = 12
    names = [f"Unit{index}" for index in range(unit_count)]
    for index, name in enumerate(names):
        directory = root / f"Lib{index}"
        directory.mkdir()
        dependency = names[index - 1] if index > 0 else None
        (directory / f"{name}.s").write_text(
            _model_source(name, type_count=type_count, dependency=dependency),
            encoding="utf-8",
        )
        if dependency is not None:
            (directory / f"{name}.l").write_text(f"{dependency}\n", encoding="utf-8")
    project = SattLineProject.load(
        [root / f"Lib{index}" for index in range(unit_count)],
        mode=LoadMode.DRAFT,
        targets=("Unit7",),
    )
    return project, unit_count * (type_count * 3 + 21)


def test_bench_resolved_index_build(benchmark: _Benchmark, scale_project: tuple[SattLineProject, int]) -> None:
    project, expected = scale_project
    snapshot = project.programs()

    def build() -> ProjectIndex:
        return ProjectIndex(snapshot)

    index = benchmark(build)
    assert len(index.definitions) >= expected


def test_bench_resolved_index_queries(benchmark: _Benchmark, scale_project: tuple[SattLineProject, int]) -> None:
    project, _expected = scale_project
    index = project.index

    def query() -> int:
        total = len(index.definitions_by_suffix("Value7"))
        total += len(index.calls_by_name("Abs"))
        total += len(index.target_visible_definitions("Unit7"))
        total += len(index.module_tree("Unit7"))
        return total

    assert benchmark(query) > 0


def test_bench_resolved_index_build_once_identity(
    benchmark: _Benchmark, scale_project: tuple[SattLineProject, int]
) -> None:
    project, _expected = scale_project
    first = project.index

    def access() -> ProjectIndex:
        return project.index

    assert benchmark(access) is first


def test_resolved_index_memory_budget(scale_project: tuple[SattLineProject, int]) -> None:
    project, _expected = scale_project
    snapshot = project.programs()
    gc.collect()
    tracemalloc.start()
    try:
        index = ProjectIndex(snapshot)
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(index.definitions) > 0
    assert peak < 64 * 1024 * 1024
    assert current < 32 * 1024 * 1024
