"""Benchmarks for realistic project graphs, cache states, and companions."""

from __future__ import annotations

import os
import shutil
from itertools import count
from pathlib import Path

import pytest

from benchmarks._support import (
    Benchmark,
    alias_chain_source,
    flat_project_sources,
    large_distribution_text,
    large_graphics_text,
    minimal_source,
    repeated_instances_source,
    write_source,
    write_tree,
)
from sattline_parser import parse_source_file
from sattline_parser.project import (
    FileASTCache,
    LoadMode,
    LoadValidation,
    ProjectIndex,
    SattLineProject,
    StorageBudget,
    parse_distribution_file,
    parse_graphics_file,
)
from sattline_parser.project.source_proof import source_snapshot

_REPEATED_COUNT = 48
_ALIAS_DEPTH = 24
_GRAPHICS_RECORDS = 80
_DISTRIBUTION_TARGETS = 300


def _load(
    root: Path,
    targets: tuple[str, ...],
    *,
    cache_dir: Path | None = None,
    workers: int = 1,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> SattLineProject:
    return SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        targets,
        cache_dir=cache_dir,
        workers=workers,
        validate=validate,
    )


def _copy_private_cache(template: Path, destination: Path) -> Path:
    shutil.copytree(template, destination)
    os.chmod(destination, 0o700)
    child = destination / "file_ast"
    if child.is_dir():
        os.chmod(child, 0o700)
    return destination


@pytest.fixture(scope="session")
def repeated_instance_index(tmp_path_factory: pytest.TempPathFactory) -> ProjectIndex:
    root = tmp_path_factory.mktemp("bench-repeated")
    write_source(root, "Main", repeated_instances_source("Main", instance_count=_REPEATED_COUNT))
    return _load(root, ("Main",), validate=LoadValidation.NONE).index


@pytest.fixture(scope="session")
def alias_chain_index(tmp_path_factory: pytest.TempPathFactory) -> ProjectIndex:
    root = tmp_path_factory.mktemp("bench-alias")
    write_source(root, "Main", alias_chain_source("Main", depth=_ALIAS_DEPTH))
    return _load(root, ("Main",), validate=LoadValidation.NONE).index


@pytest.fixture(scope="session")
def worker_cache_project(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, tuple[str, ...], Path, Path, int]:
    root = tmp_path_factory.mktemp("bench-worker-project")
    sources, dependencies = flat_project_sources(library_count=4, variable_count=6, equation_count=4)
    write_tree(root, sources, dependencies)
    targets = ("Main",)
    unit_count = len(sources)

    all_cache = tmp_path_factory.mktemp("bench-worker-all-cache") / "cache"
    _load(root, targets, cache_dir=all_cache)

    mixed_template = tmp_path_factory.mktemp("bench-worker-mixed-template") / "cache"
    cache = FileASTCache(mixed_template)
    if not cache.enabled:
        raise RuntimeError("mixed cache template is not usable")
    for name in ("Main", "Lib0"):
        code_path = root / f"{name}.s"
        snapshot = source_snapshot(code_path)
        if snapshot is None:
            raise RuntimeError(f"cannot snapshot {code_path}")
        cache.save(code_path, LoadMode.DRAFT.value, parse_source_file(code_path), snapshot=snapshot)
    cache.close()
    return root, targets, all_cache, mixed_template, unit_count


def test_bench_project_repeated_instances(benchmark: Benchmark, repeated_instance_index: ProjectIndex) -> None:
    instances = benchmark(
        lambda: repeated_instance_index.storage_expansion("Main", budget=StorageBudget()).inventory.instances
    )
    assert len(instances) == _REPEATED_COUNT + 1


def test_bench_project_alias_chain(benchmark: Benchmark, alias_chain_index: ProjectIndex) -> None:
    bindings = benchmark(lambda: alias_chain_index.parameter_bindings("Main", budget=StorageBudget()))
    assert max(binding.alias_depth for binding in bindings) == _ALIAS_DEPTH - 1


def test_bench_project_serial_all_hit_load(
    benchmark: Benchmark,
    worker_cache_project: tuple[Path, tuple[str, ...], Path, Path, int],
) -> None:
    root, targets, all_cache, _mixed_template, unit_count = worker_cache_project
    project = benchmark(lambda: _load(root, targets, cache_dir=all_cache, workers=1))
    assert len(project.programs()) == unit_count
    assert project.cache_info.ast_hits == unit_count
    assert project.cache_info.ast_misses == 0


def test_bench_project_worker_all_hit_load(
    benchmark: Benchmark,
    worker_cache_project: tuple[Path, tuple[str, ...], Path, Path, int],
) -> None:
    root, targets, all_cache, _mixed_template, unit_count = worker_cache_project

    def load() -> SattLineProject:
        project = _load(root, targets, cache_dir=all_cache, workers=2)
        if project.cache_info.ast_hits != unit_count or project.cache_info.ast_misses != 0:
            raise RuntimeError(f"unexpected all-hit cache info: {project.cache_info}")
        return project

    project = benchmark.pedantic(load, rounds=3, warmup_rounds=1)
    assert len(project.programs()) == unit_count


def test_bench_project_serial_mixed_load(
    benchmark: Benchmark,
    tmp_path: Path,
    worker_cache_project: tuple[Path, tuple[str, ...], Path, Path, int],
) -> None:
    root, targets, _all_cache, mixed_template, unit_count = worker_cache_project
    run_base = tmp_path / "serial-mixed"
    run_base.mkdir(mode=0o700)
    rounds = count()

    def setup() -> object:
        destination = run_base / f"run-{next(rounds)}"
        arguments: tuple[object, ...] = (_copy_private_cache(mixed_template, destination),)
        kwargs: dict[str, object] = {}
        return (arguments, kwargs)

    def load(cache_dir: object) -> SattLineProject:
        if not isinstance(cache_dir, Path):
            raise RuntimeError("setup did not provide a cache path")
        project = _load(root, targets, cache_dir=cache_dir, workers=1)
        if project.cache_info.ast_hits != 2 or project.cache_info.ast_misses != unit_count - 2:
            raise RuntimeError(f"unexpected mixed cache info: {project.cache_info}")
        return project

    project = benchmark.pedantic(load, setup=setup, rounds=3, warmup_rounds=1)
    assert len(project.programs()) == unit_count


def test_bench_project_worker_mixed_load(
    benchmark: Benchmark,
    tmp_path: Path,
    worker_cache_project: tuple[Path, tuple[str, ...], Path, Path, int],
) -> None:
    root, targets, _all_cache, mixed_template, unit_count = worker_cache_project
    run_base = tmp_path / "worker-mixed"
    run_base.mkdir(mode=0o700)
    rounds = count()

    def setup() -> object:
        destination = run_base / f"run-{next(rounds)}"
        arguments: tuple[object, ...] = (_copy_private_cache(mixed_template, destination),)
        kwargs: dict[str, object] = {}
        return (arguments, kwargs)

    def load(cache_dir: object) -> SattLineProject:
        if not isinstance(cache_dir, Path):
            raise RuntimeError("setup did not provide a cache path")
        project = _load(root, targets, cache_dir=cache_dir, workers=2)
        if project.cache_info.ast_hits != 2 or project.cache_info.ast_misses != unit_count - 2:
            raise RuntimeError(f"unexpected mixed cache info: {project.cache_info}")
        return project

    project = benchmark.pedantic(load, setup=setup, rounds=3, warmup_rounds=1)
    assert len(project.programs()) == unit_count


@pytest.fixture(scope="session")
def cold_worker_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, tuple[str, ...], int]:
    root = tmp_path_factory.mktemp("bench-cold-workers")
    sources, dependencies = flat_project_sources(library_count=4, variable_count=120, equation_count=240)
    write_tree(root, sources, dependencies)
    return root, ("Main",), len(sources)


def test_bench_project_cold_serial_load(
    benchmark: Benchmark,
    tmp_path: Path,
    cold_worker_project: tuple[Path, tuple[str, ...], int],
) -> None:
    root, targets, unit_count = cold_worker_project
    run_base = tmp_path / "serial-cold"
    run_base.mkdir(mode=0o700)
    rounds = count()

    def setup() -> object:
        arguments: tuple[object, ...] = (run_base / f"run-{next(rounds)}",)
        kwargs: dict[str, object] = {}
        return (arguments, kwargs)

    def load(cache_dir: object) -> SattLineProject:
        if not isinstance(cache_dir, Path):
            raise RuntimeError("setup did not provide a cache path")
        project = _load(root, targets, cache_dir=cache_dir, workers=1)
        if project.cache_info.ast_misses != unit_count or project.cache_info.ast_hits != 0:
            raise RuntimeError(f"unexpected cold cache info: {project.cache_info}")
        return project

    project = benchmark.pedantic(load, setup=setup, rounds=3, warmup_rounds=1)
    assert len(project.programs()) == unit_count


def test_bench_project_cold_worker_load(
    benchmark: Benchmark,
    tmp_path: Path,
    cold_worker_project: tuple[Path, tuple[str, ...], int],
) -> None:
    root, targets, unit_count = cold_worker_project
    run_base = tmp_path / "worker-cold"
    run_base.mkdir(mode=0o700)
    rounds = count()

    def setup() -> object:
        arguments: tuple[object, ...] = (run_base / f"run-{next(rounds)}",)
        kwargs: dict[str, object] = {}
        return (arguments, kwargs)

    def load(cache_dir: object) -> SattLineProject:
        if not isinstance(cache_dir, Path):
            raise RuntimeError("setup did not provide a cache path")
        project = _load(root, targets, cache_dir=cache_dir, workers=2)
        if project.cache_info.ast_misses != unit_count or project.cache_info.ast_hits != 0:
            raise RuntimeError(f"unexpected cold cache info: {project.cache_info}")
        return project

    project = benchmark.pedantic(load, setup=setup, rounds=3, warmup_rounds=1)
    assert len(project.programs()) == unit_count


@pytest.fixture(scope="session")
def validation_project_root(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, int]:
    root = tmp_path_factory.mktemp("bench-validation-project")
    sources, dependencies = flat_project_sources(library_count=6, variable_count=10, equation_count=10)
    write_tree(root, sources, dependencies)
    return root, len(sources)


def test_bench_project_full_validation_load(
    benchmark: Benchmark,
    validation_project_root: tuple[Path, int],
) -> None:
    root, unit_count = validation_project_root
    project = benchmark(lambda: _load(root, ("Main",), validate=LoadValidation.FULL))
    assert len(project.programs()) == unit_count


@pytest.fixture(scope="session")
def large_companion_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    root = tmp_path_factory.mktemp("bench-companions")
    (root / "Main.s").write_bytes(minimal_source("Main").encode("cp1252"))
    (root / "Main.g").write_bytes(large_graphics_text(_GRAPHICS_RECORDS).encode("cp1252"))
    (root / "Main.p").write_bytes(large_distribution_text(_DISTRIBUTION_TARGETS).encode("cp1252"))
    return root / "Main.g", root / "Main.p", root


def test_bench_parse_large_graphics_companion(
    benchmark: Benchmark,
    large_companion_project: tuple[Path, Path, Path],
) -> None:
    graphics_path, _distribution_path, _root = large_companion_project
    model = benchmark(parse_graphics_file, graphics_path)
    assert len(model.picture_display_records) == _GRAPHICS_RECORDS
    assert model.messages == ()


def test_bench_parse_large_distribution_companion(
    benchmark: Benchmark,
    large_companion_project: tuple[Path, Path, Path],
) -> None:
    _graphics_path, distribution_path, _root = large_companion_project
    distribution = benchmark(parse_distribution_file, distribution_path)
    assert len(distribution.executing_systems) == _DISTRIBUTION_TARGETS


def test_bench_project_load_large_companions(
    benchmark: Benchmark,
    large_companion_project: tuple[Path, Path, Path],
) -> None:
    _graphics_path, _distribution_path, root = large_companion_project
    project = benchmark(lambda: _load(root, ("Main",)))
    program = project.get("Main")
    assert program.graphics is not None
    assert len(program.graphics.picture_display_records) == _GRAPHICS_RECORDS
    assert program.distribution is not None
    assert len(program.distribution.executing_systems) == _DISTRIBUTION_TARGETS
