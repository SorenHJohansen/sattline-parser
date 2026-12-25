"""Discovery-only project planning and parity with SattLineProject.load."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from sattline_parser import source_io as source_io_module
from sattline_parser.project import (
    CompanionIndex,
    DependencyCycleError,
    DependencyNotFoundError,
    DependencyParseError,
    FileLookupCache,
    LoadDiagnosticKind,
    LoadMode,
    ProgramFormat,
    ProjectLoadError,
    ProjectLoadSession,
    ProjectLookup,
    ProjectPlan,
    SattLineProject,
    SidecarState,
    TargetDiscoveryError,
    plan_project,
)
from sattline_parser.project import distribution as distribution_module
from sattline_parser.project import executor as executor_module
from sattline_parser.project import graphics_parsing as graphics_module
from sattline_parser.project import planning as planning_module

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: Prog\"
"""

_CODE = (
    _HEADER
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)

_GFX = """" Syntax version 2.23, date: 2026-06-19-12:41:09.218 N "

 5
 None  True  -2.40000E-01 1.08000E+00
  1.38000E+00 1.28000E+00
 0
 2
 Var 0 12 OprPathIndex  Lit 0 2 -1     2
1 1 Var  Invalid  6 PathOK
2 1 Var  Invalid  9 PathNotOK
 0
 None  True
t
           0
"""

_DISTRIBUTION = 'DistributionData ( Version "Distributiondata version 1.0" ) SourceCodeSystems ( ) ExecutingSystems ( )'


def _error_fields(error: ProjectLoadError) -> tuple[object, ...]:
    cycle = error.cycle if isinstance(error, DependencyCycleError) else None
    return (type(error), error.program, error.message, error.dependency, error.path, error.source_line, cycle)


def _write_parity_tree(tmp_path: Path) -> tuple[Path, Path]:
    root_a = tmp_path / "a" / "Lib"
    root_b = tmp_path / "b" / "Other"
    write_file(root_a, "Main.s", _CODE)
    write_file(root_a, "Main.l", "Lib\nEmpty\nUtil\nStray\nFar\nMismatch\n")
    write_file(root_a, "Main.g", _GFX)
    write_file(root_a, "Main.p", _DISTRIBUTION)
    write_file(root_a, "Lib.s", _CODE)
    write_file(root_a, "Lib.l", "Base\n")
    write_file(root_a, "Lib.g", _GFX)
    write_file(root_a, "Lib.p", _DISTRIBUTION)
    write_file(root_a, "Base.s", _CODE)
    write_file(root_a, "Base.l", "")
    write_file(root_a, "Base.p", _DISTRIBUTION)
    write_file(root_a, "Empty.s", _CODE)
    write_file(root_a, "Util.s", _CODE)
    write_file(root_a, "UTIL.s", _CODE)
    write_file(root_a, "Stray.s", _CODE)
    write_file(root_a, "Stray.z", "")
    write_file(root_a, "Far.s", _CODE)
    write_file(root_b, "Far.l", "Lib\n")
    write_file(root_a, "Mismatch.s", _CODE)
    write_file(root_a, "Mismatch.y", "")
    write_file(root_a, "Mismatch.q", "")
    write_file(root_a, "Pump.v2.s", _CODE)
    return root_a, root_b


def _load_and_plan(roots: list[Path], targets: list[str]) -> tuple[SattLineProject, ProjectPlan]:
    project = SattLineProject.load(roots, LoadMode.DRAFT, targets)
    session = ProjectLoadSession(roots, LoadMode.DRAFT)
    try:
        plan = session.plan_project(targets)
    finally:
        session.close()
    return project, plan


def test_plan_matches_load_discovery_formats_and_artifacts(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    root_a, root_b = _write_parity_tree(tmp_path)
    project, plan = _load_and_plan([root_a, root_b], ["Main"])

    assert isinstance(plan, ProjectPlan)
    assert plan.roots == (root_a.resolve(), root_b.resolve())
    assert plan.mode is LoadMode.DRAFT
    assert plan.strict is True
    assert plan.load_stats.discovery_seconds > 0.0

    loaded_programs = list(project.programs().values())
    assert [artifact.code_path for artifact in plan.artifacts] == [program.source_path for program in loaded_programs]
    assert plan.closure == tuple(artifact.key for artifact in plan.artifacts)
    assert plan.targets["Main"] == plan.artifact(plan.targets["Main"]).key
    assert plan.artifact(plan.targets["Main"]).name == "Main"

    loaded_by_path = {program.source_path: program for program in loaded_programs}
    for artifact in plan.artifacts:
        program = loaded_by_path[artifact.code_path]
        assert artifact.name == program.name
        assert artifact.resolved_base == program.resolved_base
        assert artifact.library == program.library
        assert artifact.family is program.format.mode
        assert artifact.format == program.format
        assert artifact.deps_path == program.deps_path
        assert artifact.sidecar is program.sidecar
        assert artifact.dependencies == program.dependencies
        assert artifact.dependency_declarations == program.dependency_declarations
        assert artifact.format.graphics_ext == (
            artifact.graphics_path.suffix.lower() if artifact.graphics_path is not None else None
        )
        assert artifact.format.distribution_ext == (
            artifact.distribution_path.suffix.lower() if artifact.distribution_path is not None else None
        )
    consumer = plan.artifact(plan.targets["Main"])
    assert len(consumer.resolved_dependencies) == 6
    assert consumer.format == ProgramFormat(
        mode=LoadMode.DRAFT,
        code_ext=".s",
        graphics_ext=".g",
        deps_ext=".l",
        distribution_ext=".p",
    )


def test_plan_matches_load_discovery_diagnostics_and_edges(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    root_a, root_b = _write_parity_tree(tmp_path)
    project, plan = _load_and_plan([root_a, root_b], ["Main"])

    assert plan.diagnostics == project.diagnostics()
    assert plan.dependency_edges == tuple(
        (artifact.key, dependency) for artifact in plan.artifacts for dependency in artifact.resolved_dependencies
    )
    consumer = plan.artifact(plan.targets["Main"])
    assert all(dependency in plan.closure for dependency in consumer.resolved_dependencies)
    expected = (
        (LoadDiagnosticKind.SIDECAR_MISSING, "Empty"),
        (LoadDiagnosticKind.SIDECAR_EMPTY, "Base"),
        (LoadDiagnosticKind.SIDECAR_FAMILY_MISMATCH, "Stray"),
        (LoadDiagnosticKind.SIDECAR_ELSEWHERE, "Far"),
        (LoadDiagnosticKind.SKIPPED_FILE, "Pump.v2"),
        (LoadDiagnosticKind.FOLDED_NAME_COLLISION, "Util"),
        (LoadDiagnosticKind.GRAPHICS_MISSING, "Empty"),
        (LoadDiagnosticKind.COMPANION_FAMILY_MISMATCH, "Mismatch"),
    )
    for kind, program in expected:
        assert any(d.kind is kind and d.program == program for d in plan.diagnostics)

    with pytest.raises(KeyError, match="no planned artifact"):
        plan.artifact("missing-key")


def test_plan_preserves_root_shadowing_for_default_targets(tmp_path: Path) -> None:
    first = tmp_path / "one" / "Lib"
    second = tmp_path / "two" / "Lib"
    write_file(first, "Alpha.s", _CODE)
    write_file(second, "Beta.s", _CODE)

    project = SattLineProject.load([first, second], LoadMode.DRAFT)
    plan = plan_project([first, second], LoadMode.DRAFT)
    assert set(project.programs()) == {"alpha"}
    assert [artifact.name for artifact in plan.artifacts] == ["Alpha"]
    assert dict(plan.targets) == {"Alpha": plan.artifacts[0].key}
    assert plan.roots == (first.resolve(),)
    assert plan.diagnostics == project.diagnostics()


def test_plan_matches_load_official_fallback_and_strict_companion_policy(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "DraftDep\n")
    write_file(root, "DraftDep.s", _CODE)

    relaxed_project = SattLineProject.load([root], LoadMode.OFFICIAL, ["Main"], strict=False)
    relaxed_plan = plan_project([root], LoadMode.OFFICIAL, ["Main"], strict=False)
    assert relaxed_plan.diagnostics == relaxed_project.diagnostics()
    assert not any(d.kind is LoadDiagnosticKind.GRAPHICS_MISSING for d in relaxed_plan.diagnostics)
    main = relaxed_plan.artifact(relaxed_plan.targets["Main"])
    assert main.family is LoadMode.DRAFT
    assert main.format.mode is LoadMode.DRAFT
    assert main.format.code_ext == ".s"
    assert relaxed_project.get("Main").format == main.format

    strict_root = tmp_path / "StrictLib"
    write_file(strict_root, "Main.s", _CODE)
    write_file(strict_root, "Main.x", _CODE)
    write_file(strict_root, "Main.y", "")
    strict_project = SattLineProject.load([strict_root], LoadMode.OFFICIAL, ["Main"])
    strict_plan = plan_project([strict_root], LoadMode.OFFICIAL, ["Main"])
    assert strict_plan.diagnostics == strict_project.diagnostics()
    strict_main = strict_plan.artifact(strict_plan.targets["Main"])
    assert strict_main.code_path.name == "Main.x"
    assert strict_main.family is LoadMode.OFFICIAL
    assert strict_main.format == strict_project.get("Main").format
    assert strict_main.format.graphics_ext == ".y"


def test_plan_does_not_read_bodies_or_parse_companion_contents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "Lib"
    body = write_file(root, "Main.s", _CODE)
    sidecar = write_file(root, "Main.l", "")
    graphics = write_file(root, "Main.g", "not valid graphics")
    distribution = write_file(root, "Main.p", "not valid distribution")
    reads: list[Path] = []
    original_open = Path.open
    original_os_open = os.open

    def allowed(path: Path) -> bool:
        return path.suffix.lower() in (".l", ".z")

    def guarded_read_bytes(self: Path) -> bytes:
        reads.append(self)
        if not allowed(self):
            raise AssertionError(f"planning read non-sidecar file {self}")
        with original_open(self, "rb") as handle:
            return handle.read()

    def refuse_path_read(self: Path, *_args: object, **_kwargs: object) -> object:
        reads.append(self)
        raise AssertionError(f"planning read_text or opened non-sidecar file {self}")

    def guarded_os_open(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        if not allowed(Path(path)):
            raise AssertionError(f"planning opened non-sidecar file {path}")
        return original_os_open(path, flags, mode)

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("planning must not parse source or companion content")

    with monkeypatch.context() as context:
        context.setattr(Path, "read_bytes", guarded_read_bytes)
        context.setattr(Path, "read_text", refuse_path_read)
        context.setattr(Path, "open", refuse_path_read)
        context.setattr(os, "open", guarded_os_open)
        context.setattr(executor_module, "parse_code_file", refuse)
        context.setattr(source_io_module, "parse_source_bytes", refuse)
        context.setattr(graphics_module, "parse_graphics_file", refuse)
        context.setattr(graphics_module, "parse_graphics_text", refuse)
        context.setattr(distribution_module, "parse_distribution_file", refuse)
        context.setattr(distribution_module, "parse_distribution_text", refuse)
        plan = plan_project([root], LoadMode.DRAFT, ["Main"])

    artifact = plan.artifact(plan.targets["Main"])
    assert artifact.code_path == body
    assert artifact.graphics_path == graphics
    assert artifact.distribution_path == distribution
    assert artifact.sidecar is SidecarState.EMPTY
    assert reads == [sidecar]
    assert plan.load_stats.ast_hits == 0
    assert plan.load_stats.ast_misses == 0


def test_plan_discovery_failures_match_load_errors(tmp_path: Path) -> None:
    missing_target = tmp_path / "missing-target"
    write_file(missing_target, "Other.s", _CODE)
    missing_dependency = tmp_path / "missing-dependency"
    write_file(missing_dependency, "Main.s", _CODE)
    write_file(missing_dependency, "Main.l", "Ghost\n")
    unsafe_dependency = tmp_path / "unsafe-dependency"
    write_file(unsafe_dependency, "Main.s", _CODE)
    write_file(unsafe_dependency, "Main.l", "C:\\Libraries\\Bad*Name\n")
    cycle_root = tmp_path / "cycle"
    write_file(cycle_root, "A.s", _CODE)
    write_file(cycle_root, "A.l", "B\n")
    write_file(cycle_root, "B.s", _CODE)
    write_file(cycle_root, "B.l", "A\n")
    bad_sidecar = tmp_path / "bad-sidecar"
    write_file(bad_sidecar, "Main.s", _CODE)
    (bad_sidecar / "Main.l").write_bytes(b"\x81\n")
    file_root = write_file(tmp_path / "file-root", "notes.txt", "not a library")

    cases: tuple[tuple[Path, tuple[str, ...]], ...] = (
        (missing_target, ("Ghost",)),
        (missing_dependency, ("Main",)),
        (unsafe_dependency, ("Main",)),
        (cycle_root, ("A",)),
        (bad_sidecar, ("Main",)),
        (file_root, ("Main",)),
    )
    for root, targets in cases:
        with pytest.raises(ProjectLoadError) as load_info:
            SattLineProject.load([root], LoadMode.DRAFT, list(targets))
        with pytest.raises(ProjectLoadError) as plan_info:
            plan_project([root], LoadMode.DRAFT, list(targets))
        assert _error_fields(plan_info.value) == _error_fields(load_info.value)

    with pytest.raises(DependencyNotFoundError) as missing_plan:
        plan_project([missing_target], LoadMode.DRAFT, ["Ghost"])
    assert missing_plan.value.dependency is None
    with pytest.raises(DependencyParseError):
        plan_project([bad_sidecar], LoadMode.DRAFT, ["Main"])
    with pytest.raises(DependencyCycleError) as cycle_plan:
        plan_project([cycle_root], LoadMode.DRAFT, ["A"])
    assert cycle_plan.value.cycle[0] == cycle_plan.value.cycle[-1]


def test_plan_revalidates_removed_and_invalid_roots_for_reused_sessions(tmp_path: Path) -> None:
    removed = tmp_path / "Removed"
    write_file(removed, "Main.s", _CODE)
    session = ProjectLoadSession([removed], LoadMode.DRAFT)
    try:
        removed.rename(tmp_path / "moved")
        with pytest.raises(ProjectLoadError) as load_info:
            SattLineProject.load([removed], LoadMode.DRAFT, ["Main"], session=session)
        with pytest.raises(ProjectLoadError) as session_info:
            session.plan_project(["Main"])
        with pytest.raises(ProjectLoadError) as module_info:
            plan_project([removed], LoadMode.DRAFT, ["Main"], session=session)
        assert _error_fields(session_info.value) == _error_fields(load_info.value)
        assert _error_fields(module_info.value) == _error_fields(load_info.value)
    finally:
        session.close()

    replaced = tmp_path / "Replaced"
    write_file(replaced, "Main.s", _CODE)
    replaced_session = ProjectLoadSession([replaced], LoadMode.DRAFT)
    try:
        replaced.rename(tmp_path / "old-replaced")
        replaced.write_text("not a directory", encoding="utf-8")
        with pytest.raises(ProjectLoadError) as file_load:
            SattLineProject.load([replaced], LoadMode.DRAFT, ["Main"], session=replaced_session)
        with pytest.raises(ProjectLoadError) as file_session:
            replaced_session.plan_project(["Main"])
        with pytest.raises(ProjectLoadError) as file_module:
            plan_project([replaced], LoadMode.DRAFT, ["Main"], session=replaced_session)
        assert _error_fields(file_session.value) == _error_fields(file_load.value)
        assert _error_fields(file_module.value) == _error_fields(file_load.value)
    finally:
        replaced_session.close()


def test_plan_validates_roots_before_session_configuration_errors(tmp_path: Path) -> None:
    valid_root = tmp_path / "Valid"
    write_file(valid_root, "Main.s", _CODE)
    invalid_root = write_file(tmp_path / "invalid-root", "notes.txt", "not a directory")
    session = ProjectLoadSession([valid_root], LoadMode.DRAFT)
    try:
        with pytest.raises(ProjectLoadError) as load_config:
            SattLineProject.load([invalid_root], LoadMode.OFFICIAL, ["Main"], session=session)
        with pytest.raises(ProjectLoadError) as module_config:
            plan_project([invalid_root], LoadMode.OFFICIAL, ["Main"], session=session)
        assert _error_fields(module_config.value) == _error_fields(load_config.value)

        lookup = ProjectLookup([valid_root], LoadMode.DRAFT)
        with pytest.raises(ProjectLoadError) as load_handle:
            SattLineProject.load(
                [invalid_root],
                LoadMode.DRAFT,
                ["Main"],
                session=session,
                lookup=lookup,
            )
        with pytest.raises(ProjectLoadError) as module_handle:
            plan_project(
                [invalid_root],
                LoadMode.DRAFT,
                ["Main"],
                session=session,
                lookup=lookup,
            )
        assert _error_fields(module_handle.value) == _error_fields(load_handle.value)
    finally:
        session.close()


def test_plan_default_targets_missing_root_matches_load_discovery_error(tmp_path: Path) -> None:
    missing = tmp_path / "absent"
    with pytest.raises(TargetDiscoveryError) as load_info:
        SattLineProject.load([missing], LoadMode.DRAFT)
    with pytest.raises(TargetDiscoveryError) as plan_info:
        plan_project([missing], LoadMode.DRAFT)
    assert type(plan_info.value) is type(load_info.value)
    assert plan_info.value.root == load_info.value.root
    assert plan_info.value.detail == load_info.value.detail
    assert str(plan_info.value) == str(load_info.value)

    empty = tmp_path / "empty"
    empty.mkdir()
    empty_project = SattLineProject.load([empty], LoadMode.DRAFT)
    empty_plan = plan_project([empty], LoadMode.DRAFT)
    assert empty_plan.diagnostics == empty_project.diagnostics()
    assert empty_plan.artifacts == ()
    assert empty_plan.closure == ()
    assert empty_plan.dependency_edges == ()
    assert dict(empty_plan.targets) == {}


def test_plan_project_with_lookup_cache_and_direct_handles(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _CODE)
    lookup = ProjectLookup([root], LoadMode.DRAFT)
    companions = CompanionIndex()
    lookup_cache = FileLookupCache(tmp_path / "cache")
    debug: list[str] = []
    try:
        plan = plan_project(
            [root],
            LoadMode.DRAFT,
            ["Main"],
            lookup=lookup,
            companions=companions,
            lookup_cache=lookup_cache,
            debug=debug.append,
        )
        assert lookup.cache is lookup_cache
        assert plan.load_stats.lookup_queries > 0
        assert plan.load_stats.lookup_hits + plan.load_stats.lookup_misses > 0
        assert debug
    finally:
        lookup_cache.close()


def test_plan_project_session_validation_and_closed_session(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    other_root = tmp_path / "Other"
    write_file(root, "Main.s", _CODE)
    other_root.mkdir()
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    lookup = ProjectLookup([root], LoadMode.DRAFT)
    try:
        with pytest.raises(ValueError, match="session cannot be combined"):
            plan_project([root], LoadMode.DRAFT, ["Main"], session=session, lookup=lookup)
        with pytest.raises(ValueError, match="session cannot be combined"):
            plan_project([root], LoadMode.DRAFT, ["Main"], session=session, companions=CompanionIndex())
        with pytest.raises(ValueError, match="session configuration"):
            plan_project([other_root], LoadMode.DRAFT, ["Main"], session=session)
        with pytest.raises(ValueError, match="session configuration"):
            plan_project([root], LoadMode.OFFICIAL, ["Main"], session=session)
        with pytest.raises(ValueError, match="session configuration"):
            plan_project([root], LoadMode.DRAFT, ["Main"], strict=False, session=session)

        plan = plan_project([root], LoadMode.DRAFT, ["Main"], session=session)
        assert plan.artifacts
        assert session.closed is False
        with pytest.raises(ProjectLoadError):
            session.plan_project(["Ghost"])
    finally:
        session.close()
    with pytest.raises(RuntimeError, match="closed"):
        plan_project([root], LoadMode.DRAFT, ["Main"], session=session)


def test_plan_reuses_sidecar_cache_across_plans_and_loads(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _CODE)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        first = session.plan_project(["Main"])
        assert first.load_stats.sidecar_reads == 1
        assert session.sidecar_cache.misses == 1
        second = session.plan_project()
        assert second.load_stats.sidecar_reads == 0
        assert session.sidecar_cache.hits == 1
        project = SattLineProject.load([root], LoadMode.DRAFT, ["Main"], session=session)
        assert project.load_stats.sidecar_reads == 0
        assert session.sidecar_cache.hits >= 2

        write_file(root, "Other.s", _CODE)
        (root / "Main.l").write_text("Other\n", encoding="cp1252")
        updated = session.plan_project(["Main"])
        assert {artifact.name for artifact in updated.artifacts} == {"Main", "Other"}
        assert session.sidecar_cache.misses == 2
    finally:
        session.close()


def test_plan_diagnostics_are_deduplicated_and_counts_explicit_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    original_resolve = planning_module.ProjectPlanner.resolve

    def resolve_with_duplicates(
        self: planning_module.ProjectPlanner,
        targets: Sequence[str],
    ) -> None:
        original_resolve(self, targets)
        self._diagnose(LoadDiagnosticKind.SIDECAR_MISSING, "Dup", "same", None)
        self._diagnose(LoadDiagnosticKind.SIDECAR_MISSING, "Dup", "same", None)

    monkeypatch.setattr(planning_module.ProjectPlanner, "resolve", resolve_with_duplicates)
    plan = plan_project([root], LoadMode.DRAFT, ["Main"])
    duplicates = [diagnostic for diagnostic in plan.diagnostics if diagnostic.program == "Dup"]
    assert len(duplicates) == 1
    assert duplicates[0].detail == "same"


def test_inventory_and_plan_share_source_index_without_second_root_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Lib"
    write_file(root, "Main.s", _CODE)
    write_file(root, "Main.l", "")
    write_file(root, "Main.g", _GFX)
    listings: list[Path] = []
    original = Path.iterdir

    def counting(self: Path) -> Iterator[Path]:
        listings.append(self)
        return original(self)

    monkeypatch.setattr(Path, "iterdir", counting)
    session = ProjectLoadSession([root], LoadMode.DRAFT)
    try:
        inventory = session.inventory()
        assert len(listings) == 1
        session.plan_project(["Main"])
        listings_after_plan = len(listings)
        sidecar_files = session.sidecar_cache.workspace_sidecars()
        refreshed = session.inventory()
        assert len(listings) == listings_after_plan
        assert [file.name for file in sidecar_files] == ["Main.l"]
        assert [file.name for file in inventory.files] == ["Main.g", "Main.l", "Main.s"]
        assert refreshed == inventory
    finally:
        session.close()
