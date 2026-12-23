"""Shallow single-target project resolution and partial result types."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.outcomes import OutcomeKind, OutcomeReason, ResolutionOutcome
from sattline_parser.project import (
    ArtifactLoadError,
    DependencyCycleError,
    DependencyDeclarations,
    DependencyNotFoundError,
    DependencyParseError,
    LoadDiagnosticKind,
    LoadMode,
    LoadValidation,
    ProjectLoader,
    ProjectResolution,
    ProjectUnresolvedFact,
    SattLineProject,
    ShallowLoadResult,
    SourceSnapshot,
)
from sattline_parser.project import executor as executor_module
from sattline_parser.project import planner as planner_module

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""

_BROKEN = "this is not a SattLine program at all $$$"


def _unit(
    name: str,
    *,
    typedefs: str = "",
    locals_block: str = "",
    modulecode: str = "",
) -> str:
    return (
        _HEADER.format(name=name)
        + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
"""
        + typedefs
        + locals_block
        + """
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
"""
        + modulecode
        + """
ENDDEF (*BasePicture*);
"""
    )


_SENSOR_TYPE = (
    "TYPEDEFINITIONS\n   SensorType = RECORD DateCode_ 1\n      Value: integer := 0;\n   ENDDEF (*SensorType*);\n"
)

_MID_TYPE = "TYPEDEFINITIONS\n   MidType = RECORD DateCode_ 1\n      Value: LeafType;\n   ENDDEF (*MidType*);\n"

_LEAF_TYPE = "TYPEDEFINITIONS\n   LeafType = RECORD DateCode_ 1\n      Value: integer;\n   ENDDEF (*LeafType*);\n"


def _chain(tmp_path: Path, *, distant_broken: bool = True, distant_sidecar_bytes: bytes | None = None) -> Path:
    """Write Main -> Mid -> Leaf where Mid uses a type declared by Leaf."""
    write_file(tmp_path, "Main.s", _unit("Main", locals_block="LOCALVARIABLES\n   Item: MidType;\n"))
    write_file(tmp_path, "Main.l", "Mid\n")
    write_file(tmp_path, "Mid.s", _unit("Mid", typedefs=_MID_TYPE))
    write_file(tmp_path, "Mid.l", "Leaf\n")
    if distant_broken:
        write_file(tmp_path, "Leaf.s", _BROKEN)
    else:
        write_file(tmp_path, "Leaf.s", _unit("Leaf", typedefs=_LEAF_TYPE))
    leaf_sidecar = tmp_path / "Leaf.l"
    if distant_sidecar_bytes is not None:
        leaf_sidecar.write_bytes(distant_sidecar_bytes)
    return tmp_path


def _step_unit(name: str) -> str:
    return _unit(
        name,
        locals_block="LOCALVARIABLES\n   Flag: boolean := False;\n",
        modulecode=(
            "ModuleCode\n"
            "SEQUENCE Demo COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "   SEQINITSTEP Init\n"
            "   SEQSTEP Second\n"
            "   SEQTRANSITION Tr WAIT_FOR Flag\n"
            "ENDSEQUENCE\n"
        ),
    )


def _spy_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], list[str]]:
    read_sidecars: list[str] = []
    parsed: list[str] = []
    original_read = planner_module.SidecarDeclarationCache.read_with_snapshot
    original_parse = executor_module.parse_source_bytes

    def recording_read(
        self: planner_module.SidecarDeclarationCache,
        deps_path: Path,
        *,
        reader: Callable[[bytes], DependencyDeclarations] | None = None,
    ) -> tuple[DependencyDeclarations, SourceSnapshot]:
        read_sidecars.append(deps_path.name)
        return original_read(self, deps_path, reader=reader)

    def recording_parse(
        raw_bytes: bytes,
        *,
        debug: Callable[[str], None] | None = None,
        source_path: Path | None = None,
        log_failures: bool = True,
    ) -> BasePicture:
        if source_path is not None:
            parsed.append(source_path.name)
        return original_parse(
            raw_bytes,
            debug=debug,
            source_path=source_path,
            log_failures=log_failures,
        )

    monkeypatch.setattr(planner_module.SidecarDeclarationCache, "read_with_snapshot", recording_read)
    monkeypatch.setattr(executor_module, "parse_source_bytes", recording_parse)
    return read_sidecars, parsed


def test_shallow_deep_chain_reports_distant_dependency_without_opening_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _chain(tmp_path, distant_broken=True, distant_sidecar_bytes=b"\x81\n")
    read_sidecars, parsed = _spy_reads(monkeypatch)

    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    assert isinstance(result, ShallowLoadResult)
    assert result.resolution is ProjectResolution.SHALLOW
    assert result.resolution == "shallow"
    assert result.complete is False
    assert result.partial is True
    assert result.target == "Main"
    assert set(result.programs) == {"main", "mid"}
    assert result.programs == result.project.programs()
    assert result.diagnostics == result.project.diagnostics()
    assert result.cache_info == result.project.cache_info
    assert "Main" in result
    assert result.get("main").name == "Main"
    assert sorted(read_sidecars) == ["Main.l", "Mid.l"]
    assert sorted(parsed) == ["Main.s", "Mid.s"]
    assert "Leaf.s" not in parsed


def test_shallow_distant_dependency_fact_carries_ownership_and_outcome(tmp_path: Path) -> None:
    root = _chain(tmp_path, distant_broken=True, distant_sidecar_bytes=b"\x81\n")

    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    [fact] = result.unresolved
    assert fact.owner == "MID"
    assert fact.program == "Mid"
    assert fact.dependency == "Leaf"
    assert fact.library == root.name
    assert fact.file == "Mid.s"
    assert fact.source == f"{root.name}/Mid.s"
    assert fact.path == (root / "Mid.s").resolve()
    assert fact.declared_in == (root / "Mid.l").resolve()
    assert fact.span is not None
    assert (fact.span.line, fact.span.column) == (1, 1)
    assert fact.reason is OutcomeReason.CLOSURE_GAP
    assert fact.outcome.kind is OutcomeKind.UNRESOLVED
    assert fact.outcome.reason is OutcomeReason.CLOSURE_GAP
    assert fact.outcome.owner == "MID"
    assert fact.outcome.unit == "Mid"
    assert fact.outcome.library == root.name
    assert fact.outcome.path == ("Leaf",)
    assert fact.outcome.scope == "shallow"
    assert fact.outcome.span == fact.span

    row = fact.to_json()
    assert row["owner"] == "MID"
    assert row["program"] == "Mid"
    assert row["dependency"] == "Leaf"
    assert row["source"] == f"{root.name}/Mid.s"
    assert row["path"] == str((root / "Mid.s").resolve())
    assert row["declared_in"] == str((root / "Mid.l").resolve())
    assert row["line"] == 1
    assert row["column"] == 1
    assert isinstance(row["outcome"], dict)
    assert row["outcome"]["kind"] == "unresolved"
    assert row["outcome"]["reason"] == "closure_gap"


def test_shallow_unresolved_fact_defaults_and_spans_serialize_explicit_nulls() -> None:
    outcome = ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.CLOSURE_GAP)
    fact = ProjectUnresolvedFact(owner="A", program="Alpha", dependency="Beta", outcome=outcome)

    row = fact.to_json()

    assert fact.path is None
    assert fact.declared_in is None
    assert fact.span is None
    assert row["path"] is None
    assert row["declared_in"] is None
    assert row["span"] is None
    assert row["line"] is None
    assert row["column"] is None
    assert row["outcome"] is not None


def test_shallow_resolves_cross_edges_between_direct_dependencies(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _unit("Main"))
    write_file(tmp_path, "Main.l", "Left\nRight\nBase\n")
    write_file(tmp_path, "Left.s", _unit("Left"))
    write_file(tmp_path, "Left.l", "Base\n")
    write_file(tmp_path, "Right.s", _unit("Right"))
    write_file(tmp_path, "Base.s", _unit("Base"))
    write_file(tmp_path, "Base.l", "Leaf\n")
    write_file(tmp_path, "Leaf.s", _BROKEN)

    result = SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert set(result.programs) == {"main", "left", "right", "base"}
    assert result.project.dependencies_of("Left") == ("Base",)
    assert result.project.graph().edges.count(("left", "base")) == 1
    assert [(fact.owner, fact.program, fact.dependency) for fact in result.unresolved] == [("BASE", "Base", "Leaf")]


def test_shallow_direct_dependency_failures_still_fail(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _unit("Main"))
    write_file(tmp_path, "Main.l", "Mid\n")
    write_file(tmp_path, "Mid.s", _BROKEN)

    with pytest.raises(DependencyParseError) as exc_info:
        SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert exc_info.value.program == "Main"
    assert exc_info.value.dependency == "Mid"
    assert exc_info.value.path == tmp_path / "Mid.s"


def test_shallow_missing_direct_dependency_fails(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _unit("Main"))
    write_file(tmp_path, "Main.l", "Ghost\n")

    with pytest.raises(DependencyNotFoundError) as exc_info:
        SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert exc_info.value.program == "Main"
    assert exc_info.value.dependency == "Ghost"


def test_shallow_broken_target_fails_as_artifact_error(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _BROKEN)

    with pytest.raises(ArtifactLoadError) as exc_info:
        SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert exc_info.value.program == "Main"
    assert exc_info.value.path == tmp_path / "Main.s"


def test_shallow_cycle_inside_direct_scope_is_rejected(tmp_path: Path) -> None:
    write_file(tmp_path, "Main.s", _unit("Main"))
    write_file(tmp_path, "Main.l", "Mid\n")
    write_file(tmp_path, "Mid.s", _unit("Mid"))
    write_file(tmp_path, "Mid.l", "Main\n")

    with pytest.raises(DependencyCycleError) as exc_info:
        SattLineProject.load_shallow([tmp_path], LoadMode.DRAFT, "Main")

    assert exc_info.value.cycle == ("main", "mid", "main")


@pytest.mark.parametrize("validate", list(LoadValidation))
def test_shallow_validation_matches_full_load_for_resolved_subset(
    tmp_path: Path,
    validate: LoadValidation,
) -> None:
    root = _chain(tmp_path, distant_broken=False)
    full = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=validate)

    shallow = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", validate=validate)

    assert set(shallow.programs) == {"main", "mid"}
    for key in ("main", "mid"):
        assert shallow.programs[key].diagnostics == full.programs()[key].diagnostics
    assert [fact.dependency for fact in shallow.unresolved] == ["Leaf"]
    unknown_codes = {
        diagnostic.code
        for program in shallow.programs.values()
        for diagnostic in program.diagnostics
        if "UNKNOWN" in diagnostic.code.name
    }
    assert unknown_codes == set()


def test_shallow_preserves_target_diagnostic_order_and_spans(tmp_path: Path) -> None:
    root = tmp_path
    write_file(root, "Main.s", _step_unit("Main"))
    write_file(root, "Main.l", "Mid\n")
    write_file(root, "Mid.s", _unit("Mid"))
    write_file(root, "Mid.l", "Leaf\n")
    write_file(root, "Leaf.s", _unit("Leaf"))
    full = SattLineProject.load([root], LoadMode.DRAFT, ("Main",))

    shallow = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    full_diagnostics = full.get("Main").diagnostics
    shallow_diagnostics = shallow.get("Main").diagnostics
    assert shallow_diagnostics == full_diagnostics
    assert [(d.code.name, None if d.span is None else (d.span.line, d.span.column)) for d in shallow_diagnostics] == [
        ("CONSECUTIVE_SEQUENCE_STEPS", (16, 4))
    ]
    assert [fact.dependency for fact in shallow.unresolved] == ["Leaf"]


def test_shallow_diagnostics_keep_discovery_rows_and_sources(tmp_path: Path) -> None:
    root = _chain(tmp_path, distant_broken=True)
    write_file(root, "Pump.v2.s", _unit("Bad"))

    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    kinds = [diagnostic.kind for diagnostic in result.diagnostics]
    assert LoadDiagnosticKind.SKIPPED_FILE in kinds
    assert LoadDiagnosticKind.GRAPHICS_MISSING in kinds
    for diagnostic in result.diagnostics:
        if diagnostic.kind is LoadDiagnosticKind.GRAPHICS_MISSING:
            assert diagnostic.program in {"Main", "Mid"}
            assert diagnostic.path in {root / "Main.s", root / "Mid.s"}
    main_program = result.get("Main")
    assert main_program.source_path == (root / "Main.s").resolve()
    assert main_program.library == root.name


def test_shallow_cache_counts_only_resolved_subset(tmp_path: Path) -> None:
    root = _chain(tmp_path, distant_broken=True)
    cache_dir = root / "cache"

    cold = SattLineProject.load_shallow(
        [root],
        LoadMode.DRAFT,
        "Main",
        cache_dir=cache_dir,
    )
    warm = SattLineProject.load_shallow(
        [root],
        LoadMode.DRAFT,
        "Main",
        cache_dir=cache_dir,
    )

    assert cold.cache_info.ast_misses == 2
    assert cold.cache_info.ast_hits == 0
    assert warm.cache_info.ast_misses == 0
    assert warm.cache_info.ast_hits == 2
    assert warm.cache_info.enabled is True
    assert (cache_dir / "file_lookup_cache.json").exists()
    assert [fact.dependency for fact in warm.unresolved] == ["Leaf"]


def test_shallow_serial_and_worker_results_are_identical(tmp_path: Path) -> None:
    root = _chain(tmp_path, distant_broken=True)

    serial = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", workers=1)
    parallel = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main", workers=2)

    assert serial.programs == parallel.programs
    assert serial.unresolved == parallel.unresolved
    assert serial.diagnostics == parallel.diagnostics
    assert serial.cache_info == parallel.cache_info
    assert serial.resolution == parallel.resolution
    assert serial.complete is parallel.complete is False
    assert serial.partial is parallel.partial is True


def test_shallow_loader_and_result_invariants(tmp_path: Path) -> None:
    root = _chain(tmp_path, distant_broken=True)
    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")

    with pytest.raises(ValueError, match="never complete"):
        ShallowLoadResult(target="Main", project=result.project, complete=True)
    with pytest.raises(ValueError, match="shallow resolution"):
        ShallowLoadResult(
            target="Main",
            project=result.project,
            resolution=ProjectResolution.CLOSURE,
        )
    with pytest.raises(ValueError, match="requires a target"):
        ShallowLoadResult(target="", project=result.project)

    resolved = ResolutionOutcome(kind=OutcomeKind.RESOLVED)
    unresolved = ResolutionOutcome(kind=OutcomeKind.UNRESOLVED, reason=OutcomeReason.CLOSURE_GAP)
    with pytest.raises(ValueError, match="unresolved, ambiguous, or unproven"):
        ProjectUnresolvedFact(owner="MAIN", program="Main", dependency="Mid", outcome=resolved)
    with pytest.raises(ValueError, match="requires owner, program, and declared dependency"):
        ProjectUnresolvedFact(owner="", program="Main", dependency="Mid", outcome=unresolved)

    loader = ProjectLoader(roots=[root], mode=LoadMode.DRAFT, debug=None, cache_dir=None)
    loader.resolve_shallow("Main")
    with pytest.raises(RuntimeError, match="already resolved"):
        loader.resolve_shallow("Main")
    deferred = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
        defer_validation=True,
    )
    with pytest.raises(RuntimeError, match="defers validation"):
        deferred.resolve_shallow("Main")
