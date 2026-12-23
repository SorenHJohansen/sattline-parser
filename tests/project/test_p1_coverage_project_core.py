"""Focused coverage tests for the project core modules."""

from __future__ import annotations

import builtins
import errno
from pathlib import Path
from typing import Literal

import pytest

from sattline_parser.api import parse_source_text
from sattline_parser.project import (
    ArtifactLoadError,
    DependencyCycleError,
    DependencyParseError,
    DistributionParseError,
    LoadMode,
    LoadValidation,
    ModuleTypeCycleError,
    ProjectLoadError,
    ProjectLookup,
    SattLineProgram,
    SattLineProject,
    SourceIndex,
)
from sattline_parser.project import discovery as discovery_module
from sattline_parser.project import distribution as distribution_module
from sattline_parser.project import formats as formats_module
from sattline_parser.project import load_session as loader_module
from sattline_parser.project.assembler import ProjectAssembler
from sattline_parser.project.discovery import _is_regular_file, _regular_or_root_error
from sattline_parser.project.errors import PlanFailureError, clone_load_error
from sattline_parser.project.executor import ParseOutcome
from sattline_parser.project.formats import CompanionIndex, CompanionReadError
from sattline_parser.project.identity import resolved_is_within
from sattline_parser.project.loader import ProjectLoader
from sattline_parser.project.models import SidecarState
from sattline_parser.project.plan import Plan, ResolvedArtifact
from sattline_parser.project.planner import ProjectPlanner
from sattline_parser.project.scope import ProjectValidator

from .._typing_support import invalid_value
from ._support import write_file


def _ignore_diagnose(_kind: object, _program: str, _detail: str, _path: Path | None) -> None:
    del _kind, _program, _detail, _path


def _no_scan(_base: Path) -> dict[tuple[str, str], tuple[Path, ...]]:
    del _base
    return {}


_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: {name}\"
"""

_CODE = (
    _HEADER.format(name="Main")
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)

_RECORD_CODE = (
    _HEADER.format(name="Main")
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   Rec = RECORD DateCode_ 1
      Value: integer;
   ENDDEF (*Rec*);
LOCALVARIABLES
   Holder: Rec;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)

_DISTRIBUTION = 'DistributionData ( Version "Distributiondata version 1.0" ) SourceCodeSystems ( ) ExecutingSystems ( )'


def _plan(tmp_path: Path, name: str = "Main") -> Plan:
    code_path = write_file(tmp_path, f"{name}.s", _CODE)
    return Plan(
        key=f"plan-{name}",
        name=name,
        declared_by=None,
        artifact=ResolvedArtifact(
            code_path=code_path,
            resolved_base=tmp_path,
            library=tmp_path.name,
            deps_path=None,
            sidecar=SidecarState.ABSENT,
            dependencies=(),
        ),
    )


def _project() -> SattLineProject:
    return SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(_RECORD_CODE, log_failures=False))}
    )


def test_assembler_collects_runtime_and_load_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(tmp_path)
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry={},
        resolved_dependencies={},
        target_plan_keys=set(),
    )
    assembler = ProjectAssembler(
        mode=LoadMode.DRAFT,
        registry={},
        validator=validator,
        debug=None,
        companions=CompanionIndex(),
        diagnose=_ignore_diagnose,
    )

    failures = assembler.assemble_collecting([plan], outcomes={plan.key: ParseOutcome(ast=None)})
    failure = failures[plan.key]
    assert isinstance(failure, PlanFailureError)
    assert isinstance(failure.cause, RuntimeError)

    def raise_load_error(_plan: Plan, _basepicture: object) -> None:
        raise ProjectLoadError("Main", "boom")

    monkeypatch.setattr(assembler, "_assemble_body", raise_load_error)
    outcome = ParseOutcome(ast=parse_source_text(_CODE, log_failures=False))
    collected = assembler.assemble_collecting([plan], outcomes={plan.key: outcome})
    assert isinstance(collected[plan.key], ProjectLoadError)


def test_discovery_surfaces_non_absent_stat_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def deny_stat(_self: Path) -> object:
        raise OSError(errno.EACCES, "denied")

    with monkeypatch.context() as context:
        context.setattr(Path, "stat", deny_stat)
        with pytest.raises(OSError):
            _is_regular_file(Path("/unexpected"))

    def raise_oserror(_path: Path, *, base: Path | None = None) -> bool:
        del base
        raise OSError(errno.EACCES, "denied")

    base = tmp_path / "root"
    base.mkdir()
    with monkeypatch.context() as context:
        context.setattr(discovery_module, "_regular_metadata", raise_oserror)
        with pytest.raises(ProjectLoadError, match="cannot read"):
            _regular_or_root_error(base / "Main.s", base=base)

    write_file(base, "Main.s", _CODE)
    with monkeypatch.context() as context:
        context.setattr(discovery_module, "_regular_metadata", raise_oserror)
        index = SourceIndex([base])
        with pytest.raises(ProjectLoadError, match="cannot read"):
            index.find_in_index(base=base, name="Main", extensions=(".s",))


def test_distribution_family_edges_and_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink_supported: None
) -> None:
    del symlink_supported
    long_version = "Distributiondata version " + "1" * 33
    text = f'DistributionData ( Version "{long_version}" ) SourceCodeSystems ( ) ExecutingSystems ( )'
    assert distribution_module.parse_distribution_text(text).version == long_version

    def raise_value_error(_value: object) -> int:
        del _value
        raise ValueError("bad int")

    with monkeypatch.context() as context:
        context.setattr(builtins, "int", raise_value_error)
        family = distribution_module._family_from_version("Distributiondata version 1.0")
    assert family is distribution_module.DistributionVersionFamily.UNKNOWN

    outside = tmp_path.with_name(tmp_path.name + "-outside")
    outside.mkdir()
    target = write_file(outside, "Real.p", _DISTRIBUTION)
    link = tmp_path / "Link.p"
    link.symlink_to(target)
    with pytest.raises(DistributionParseError, match="escapes"):
        distribution_module.parse_distribution_file(link)


def test_error_conversion_without_cause_and_cycle_clones(tmp_path: Path) -> None:
    path = tmp_path / "Artifact.s"
    kinds: tuple[Literal["parse", "graphics", "distribution"], ...] = ("parse", "graphics", "distribution")
    last_failure: PlanFailureError | None = None
    for kind in kinds:
        failure = PlanFailureError(kind, "Item", path, detail="detail")
        last_failure = failure
        for dependency in (None, "Dep"):
            error = failure.to_error(program="Main", dependency=dependency)
            assert error.__cause__ is None

    cycle = DependencyCycleError(("A", "B"))
    cycle.__cause__ = RuntimeError("cause")
    cloned_cycle = clone_load_error(cycle)
    assert isinstance(cloned_cycle, DependencyCycleError)
    assert cloned_cycle.cycle == ("A", "B")
    assert cloned_cycle.__cause__ is cycle.__cause__

    module_cycle = ModuleTypeCycleError("Main", ("Type", "Type"))
    module_cycle.__cause__ = RuntimeError("module")
    cloned_module_cycle = clone_load_error(module_cycle)
    assert isinstance(cloned_module_cycle, ModuleTypeCycleError)
    assert cloned_module_cycle.program == "Main"
    assert cloned_module_cycle.cycle == ("Type", "Type")
    assert cloned_module_cycle.__cause__ is module_cycle.__cause__
    assert last_failure is not None
    assert isinstance(
        last_failure.to_error(program="Main", dependency="Dep"), (ArtifactLoadError, DependencyParseError)
    )


def test_read_bounded_companion_rejects_growth_and_scan_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write_file(tmp_path, "Growing.g", "")

    def growing_read(_descriptor: int, _size: int) -> bytes:
        return b"x"

    with monkeypatch.context() as context:
        context.setattr(formats_module.os, "read", growing_read)
        with pytest.raises(CompanionReadError, match="over the 0 byte limit"):
            formats_module.read_bounded_companion_bytes(path, limit=0)

    body = write_file(tmp_path, "Main.s", _CODE)
    exact = write_file(tmp_path, "Main.g", "")
    index = CompanionIndex()
    monkeypatch.setattr(index, "_scan", _no_scan)
    assert index.find(body, (".g",)) == exact


def test_resolved_is_within_returns_false_on_resolution_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_runtime_error(_self: Path, *, strict: bool = False) -> Path:
        del strict
        raise RuntimeError("loop")

    with monkeypatch.context() as context:
        context.setattr(Path, "resolve", raise_runtime_error)
        assert resolved_is_within(Path("A"), Path(".")) is False


def test_index_caches_suffix_lookup_and_accepts_none_inventory_unit() -> None:
    index = _project().index
    first = index.definitions_by_suffix("Rec")
    second = index.definitions_by_suffix("Rec")
    assert first == second
    assert first is second
    assert first

    assert index.storage_inventory_for(invalid_value(None)) is index.storage_inventory


def test_loader_disables_broken_cache_handles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_private(_path: Path, *, create: bool = True) -> Path | None:
        del create
        raise OSError("cannot inspect cache")

    with monkeypatch.context() as context:
        context.setattr(loader_module, "private_cache_dir", reject_private)
        loader = ProjectLoader(
            roots=[tmp_path],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=tmp_path / "cache",
        )
    assert loader._secure_cache_dir is None
    assert loader._lookup_cache is None
    assert loader._ast_cache is None

    def reject_ast_cache(_path: Path) -> object:
        raise OSError("cannot open ast cache")

    with monkeypatch.context() as context:
        context.setattr(loader_module, "FileASTCache", reject_ast_cache)
        cached_loader = ProjectLoader(
            roots=[tmp_path],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=tmp_path / "cache2",
        )
    assert cached_loader._lookup_cache is not None
    assert cached_loader._ast_cache is None
    cached_loader._lookup_cache._disable()


def test_loader_resolve_many_returns_planning_error_for_every_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
        defer_validation=True,
    )

    def raise_plan_error(_targets: object) -> object:
        raise ProjectLoadError("Main", "planning broke")

    monkeypatch.setattr(loader._planner, "resolve_many", raise_plan_error)
    loaded, failures = loader.resolve_many(["Main", "Other"])
    assert loaded == {}
    assert set(failures) == {"Main", "Other"}
    assert all(isinstance(error, ProjectLoadError) for error in failures.values())


def test_loader_requester_fallback_and_blocker_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loader = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
        defer_validation=True,
    )

    assert loader._requester_key("T", frozenset({"T"}), "F") == "T"

    loader._planner.resolved_dependencies = {"T": ("A",), "A": ("F",), "F": ()}
    assert loader._requester_key("T", frozenset({"T", "A", "F"}), "F") == "A"

    plan = _plan(tmp_path)
    loader._planner.plans = [plan]
    blocker = ProjectLoadError("Main", "blocked")
    result = loader._closure_failure("Main", plan.key, frozenset({plan.key}), {plan.key: blocker})
    assert isinstance(result, ProjectLoadError)
    assert result is not blocker
    assert result.message == "blocked"


def test_planner_records_names_without_a_transaction_log(tmp_path: Path) -> None:
    planner = ProjectPlanner(
        lookup=ProjectLookup([tmp_path], LoadMode.DRAFT),
        mode=LoadMode.DRAFT,
        debug=None,
        diagnose=lambda *_args, **_kwargs: None,
    )
    planner._record_name("Alpha", "key", tmp_path / "Alpha.s")
    assert planner.resolved_names["alpha"] == ("Alpha", "key")


def test_load_many_handles_resolve_failures_duplicate_and_missing_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_file(tmp_path, "Main.s", _CODE)

    results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Main", "Main"])
    assert set(results) == {"Main"}
    assert results["Main"].ok

    def raise_resolve_error(_self: ProjectLoader, _targets: object) -> object:
        raise ProjectLoadError("Main", "resolve broke")

    with monkeypatch.context() as context:
        context.setattr(ProjectLoader, "resolve_many", raise_resolve_error)
        failed = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["A", "B"])
    assert set(failed) == {"A", "B"}
    assert all(result.error is not None for result in failed.values())

    def return_no_targets(_self: ProjectLoader, _targets: object) -> tuple[dict[str, object], dict[str, object]]:
        return {}, {}

    with monkeypatch.context() as context:
        context.setattr(ProjectLoader, "resolve_many", return_no_targets)
        missing = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Ghost"])
    assert missing == {}


def test_scope_reachability_caches_and_skips_cycles() -> None:
    validator = ProjectValidator(
        validate=LoadValidation.INVOKED,
        registry={},
        resolved_dependencies={
            "A": ("B", "C"),
            "B": ("D",),
            "C": ("D",),
            "D": (),
        },
        target_plan_keys=set(),
    )
    first = validator.closure(["A"])
    second = validator.closure(["A", "B"])
    assert first == second == frozenset({"A", "B", "C", "D"})
