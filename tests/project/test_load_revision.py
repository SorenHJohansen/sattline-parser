"""Tests for the incremental loader revision token and reuse report API."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import (
    LOAD_REVISION_SCHEMA_VERSION,
    LoadMode,
    LoadReuseReport,
    ProjectLoadRevision,
    SattLineProject,
    SnapshotProofState,
    UnitReuseEntry,
    UnitReuseKind,
    compute_project_load_revision,
)

from ._support import write_file


def _source(name: str = "Main", *, extra_record: bool = False) -> str:
    lines = [
        '"Syntax version 2.23"',
        '"Original file date: ---"',
        f'"Program date: ---, name: {name}"',
        "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1",
        "TYPEDEFINITIONS",
        "   RecA = RECORD DateCode_ 2",
        "      Field: integer;",
        "   ENDDEF (* rec A *);",
    ]
    if extra_record:
        lines.extend(
            [
                "   RecB = RECORD DateCode_ 3",
                "      Other: integer;",
                "   ENDDEF (* rec B *);",
            ]
        )
    lines.extend(
        [
            "MODULEDEF",
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            "ENDDEF (* BasePicture *);",
        ]
    )
    return "\n".join(lines) + "\n"


def _load(root: Path, *, cache_dir: Path | None = None, targets: list[str] | None = None) -> SattLineProject:
    return SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        targets if targets is not None else ["Main"],
        cache_dir=cache_dir,
    )


# ---------------------------------------------------------------------------
# compute_project_load_revision: pure function tests
# ---------------------------------------------------------------------------


def test_revision_deterministic_across_input_order() -> None:
    """The same unit proofs in any order produce the same digest."""
    proofs_a = (("unit_b", "a" * 64), ("unit_a", "b" * 64))
    proofs_b = (("unit_a", "b" * 64), ("unit_b", "a" * 64))
    rev_a = compute_project_load_revision(proofs_a, SnapshotProofState.PROVEN)
    rev_b = compute_project_load_revision(proofs_b, SnapshotProofState.PROVEN)
    assert rev_a.digest == rev_b.digest


def test_revision_changes_with_source_content() -> None:
    """A change to any unit's source SHA-256 changes the digest."""
    rev_a = compute_project_load_revision((("unit_a", "a" * 64),), SnapshotProofState.PROVEN)
    rev_b = compute_project_load_revision((("unit_a", "b" * 64),), SnapshotProofState.PROVEN)
    assert rev_a.digest != rev_b.digest


def test_revision_changes_with_unit_set() -> None:
    """Adding or removing a unit changes the digest."""
    rev_one = compute_project_load_revision((("unit_a", "a" * 64),), SnapshotProofState.PROVEN)
    rev_two = compute_project_load_revision(
        (("unit_a", "a" * 64), ("unit_b", "b" * 64)),
        SnapshotProofState.PROVEN,
    )
    assert rev_one.digest != rev_two.digest
    assert rev_one.unit_count == 1
    assert rev_two.unit_count == 2


def test_revision_changes_with_proof_state() -> None:
    """PROVEN and UNPROVEN produce different digests for the same units."""
    proofs = (("unit_a", "a" * 64),)
    rev_proven = compute_project_load_revision(proofs, SnapshotProofState.PROVEN)
    rev_unproven = compute_project_load_revision(proofs, SnapshotProofState.UNPROVEN)
    assert rev_proven.digest != rev_unproven.digest
    assert rev_proven.proof_state is SnapshotProofState.PROVEN
    assert rev_unproven.proof_state is SnapshotProofState.UNPROVEN


def test_revision_rejects_invalid_digest() -> None:
    """A malformed source SHA-256 is rejected."""
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        compute_project_load_revision((("unit_a", "not-a-digest"),), SnapshotProofState.PROVEN)


def test_revision_rejects_empty_unit_key() -> None:
    """An empty unit key is rejected."""
    with pytest.raises(ValueError, match="non-empty"):
        compute_project_load_revision((("", "a" * 64),), SnapshotProofState.PROVEN)


def test_revision_rejects_invalid_schema_version() -> None:
    """An out-of-range schema version is rejected."""
    with pytest.raises(ValueError, match="schema_version"):
        compute_project_load_revision(
            (("unit_a", "a" * 64),),
            SnapshotProofState.PROVEN,
            schema_version=0,
        )


def test_revision_schema_version_recorded() -> None:
    """The schema version is recorded on the token."""
    rev = compute_project_load_revision((("unit_a", "a" * 64),), SnapshotProofState.PROVEN)
    assert rev.schema_version == LOAD_REVISION_SCHEMA_VERSION


def test_project_load_revision_validates_digest() -> None:
    """ProjectLoadRevision rejects a malformed digest."""
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        ProjectLoadRevision(
            digest="invalid",
            proof_state=SnapshotProofState.PROVEN,
            unit_count=1,
        )


def test_project_load_revision_validates_unit_count() -> None:
    """ProjectLoadRevision rejects a negative unit count."""
    with pytest.raises(ValueError, match="non-negative"):
        ProjectLoadRevision(
            digest="a" * 64,
            proof_state=SnapshotProofState.PROVEN,
            unit_count=-1,
        )


def test_unit_reuse_entry_validates_fields() -> None:
    """UnitReuseEntry rejects empty keys and invalid kinds."""
    with pytest.raises(ValueError, match="non-empty"):
        UnitReuseEntry(unit_key="", view_key="v", reuse_kind=UnitReuseKind.FRESH_PARSE)
    with pytest.raises(ValueError, match="non-empty"):
        UnitReuseEntry(unit_key="u", view_key="", reuse_kind=UnitReuseKind.FRESH_PARSE)


# ---------------------------------------------------------------------------
# SattLineProject.snapshot_revision
# ---------------------------------------------------------------------------


def test_snapshot_revision_none_for_from_programs(tmp_path: Path) -> None:
    """from_programs records no load proof, so the token is None."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    programs = project.programs()
    combined = SattLineProject.from_programs(dict(programs))
    assert combined.snapshot_revision is None


def test_snapshot_revision_present_after_load(tmp_path: Path) -> None:
    """A loaded project carries a proven revision token."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    revision = project.snapshot_revision
    assert revision is not None
    assert revision.proof_state is SnapshotProofState.PROVEN
    assert revision.unit_count == 1
    assert len(revision.digest) == 64


def test_snapshot_revision_stable_across_loads(tmp_path: Path) -> None:
    """Two loads of the same tree produce the same revision digest."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    first = _load(root)
    second = _load(root)
    rev_first = first.snapshot_revision
    rev_second = second.snapshot_revision
    assert rev_first is not None
    assert rev_second is not None
    assert rev_first.digest == rev_second.digest


def test_snapshot_revision_changes_on_source_edit(tmp_path: Path) -> None:
    """Editing a unit's source changes the revision digest."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    first = _load(root)
    rev_first = first.snapshot_revision
    assert rev_first is not None

    write_file(root, "Main.s", _source(extra_record=True))
    second = _load(root)
    rev_second = second.snapshot_revision
    assert rev_second is not None
    assert rev_first.digest != rev_second.digest


def test_snapshot_revision_stable_across_processes(tmp_path: Path) -> None:
    """The revision digest is stable across separate loads (fresh process simulation)."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    write_file(root, "Lib.s", _source(name="Lib"))

    # First "process": load and record the digest.
    project_a = SattLineProject.load([root], LoadMode.DRAFT, ["Main", "Lib"])
    rev_a = project_a.snapshot_revision
    assert rev_a is not None

    # Second "process": a completely fresh load of the same tree.
    project_b = SattLineProject.load([root], LoadMode.DRAFT, ["Main", "Lib"])
    rev_b = project_b.snapshot_revision
    assert rev_b is not None
    assert rev_a.digest == rev_b.digest
    assert rev_a.unit_count == rev_b.unit_count == 2


def test_snapshot_revision_covers_multiple_units(tmp_path: Path) -> None:
    """The token covers every loaded unit."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    write_file(root, "Lib.s", _source(name="Lib"))
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Main", "Lib"])
    revision = project.snapshot_revision
    assert revision is not None
    assert revision.unit_count == 2


# ---------------------------------------------------------------------------
# SattLineProject.reuse_report
# ---------------------------------------------------------------------------


def test_reuse_report_fresh_parse_no_cache(tmp_path: Path) -> None:
    """Without a cache, all units are fresh parses."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    report = project.reuse_report
    assert isinstance(report, LoadReuseReport)
    assert report.units_reused == ()
    assert len(report.units_fresh) == 1
    assert report.ast_hits == 0
    assert report.full_load_fallback is False
    assert report.fallback_units == ()


def test_reuse_report_with_ast_cache(tmp_path: Path) -> None:
    """A warm AST cache classifies units as reused."""
    root = tmp_path / "roots"
    cache_dir = tmp_path / "cache"
    write_file(root, "Main.s", _source())

    # Cold load: populates the cache.
    _load(root, cache_dir=cache_dir)

    # Warm load: should hit the AST cache.
    project = _load(root, cache_dir=cache_dir)
    report = project.reuse_report
    assert report.ast_hits >= 1
    assert len(report.units_reused) >= 1
    assert report.full_load_fallback is False


def test_reuse_report_unit_reuse_entries(tmp_path: Path) -> None:
    """Each unit gets a UnitReuseEntry with its classification."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    report = project.reuse_report
    assert len(report.unit_reuse) == 1
    entry = report.unit_reuse[0]
    assert isinstance(entry, UnitReuseEntry)
    assert entry.view_key in project.programs()
    assert entry.reuse_kind in (UnitReuseKind.FRESH_PARSE, UnitReuseKind.AST_CACHE, UnitReuseKind.FRAGMENT_CACHE)
    assert entry.unit_key  # non-empty canonical identity


def test_reuse_report_counters_match_load_stats(tmp_path: Path) -> None:
    """The reuse report counters mirror LoadStats."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    report = project.reuse_report
    stats = project.load_stats
    assert report.ast_hits == stats.ast_hits
    assert report.ast_misses == stats.ast_misses
    assert report.semantic_hits == stats.semantic_hits
    assert report.semantic_misses == stats.semantic_misses
    assert report.semantic_saves == stats.semantic_saves
    assert report.semantic_corrupt_records == stats.semantic_corrupt_records
    assert report.semantic_version_mismatches == stats.semantic_version_mismatches
    assert report.semantic_stale_candidates == stats.semantic_stale_candidates


def test_reuse_report_includes_revision(tmp_path: Path) -> None:
    """The reuse report carries the same revision token as snapshot_revision."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    report = project.reuse_report
    revision = project.snapshot_revision
    assert report.revision is not None
    assert revision is not None
    assert report.revision.digest == revision.digest


def test_reuse_report_from_programs_empty(tmp_path: Path) -> None:
    """from_programs reports zero counters and empty unit lists."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    project = _load(root)
    combined = SattLineProject.from_programs(dict(project.programs()))
    report = combined.reuse_report
    assert report.revision is None
    assert report.units_reused == ()
    assert report.units_fresh == ("main",)
    assert report.ast_hits == 0
    assert report.ast_misses == 0
    assert report.full_load_fallback is False


def test_reuse_report_load_many(tmp_path: Path) -> None:
    """load_many projects each carry their own reuse report."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    write_file(root, "Other.s", _source(name="Other"))
    results = SattLineProject.load_many([root], LoadMode.DRAFT, ["Main", "Other"])
    assert "Main" in results
    assert "Other" in results
    main_project = results["Main"].project
    assert main_project is not None
    report = main_project.reuse_report
    assert isinstance(report, LoadReuseReport)
    revision = main_project.snapshot_revision
    assert revision is not None
    assert revision.unit_count >= 1


def test_reuse_report_load_shallow(tmp_path: Path) -> None:
    """load_shallow projects carry a reuse report."""
    root = tmp_path / "roots"
    write_file(root, "Main.s", _source())
    result = SattLineProject.load_shallow([root], LoadMode.DRAFT, "Main")
    report = result.project.reuse_report
    assert isinstance(report, LoadReuseReport)
    revision = result.project.snapshot_revision
    assert revision is not None


def test_unit_reuse_kind_values() -> None:
    """UnitReuseKind exposes the three documented values."""
    assert UnitReuseKind.AST_CACHE.value == "ast-cache"
    assert UnitReuseKind.FRAGMENT_CACHE.value == "fragment-cache"
    assert UnitReuseKind.FRESH_PARSE.value == "fresh-parse"
