"""Tests for the loader-side pre-ProjectIndex declaration revision inventory reuse.

These tests drive full single-target :meth:`ProjectLoader.resolve` loads
against real source trees with a real :class:`UnitSemanticCache` and prove the
hit/miss/stale/bypass matrix: a cold miss derives and saves without a
``ProjectIndex``, a warm hit returns the equal inventory with zero derivation
and zero source re-reads, own and dependency edits miss or go stale, an exact
context mismatch is stale, a companion edit misses, a disabled handle and a
proof failure bypass semantic work, corruption falls back to derivation,
counters and byte counters match actual work, and shallow and batch resolves
remain semantic-zero. Spies monkeypatch ``declaration_revisions`` and
``Path.read_bytes``; no production test hooks are involved.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Generator, Mapping, Sequence
from pathlib import Path

import pytest

from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import (
    LoadMode,
    ProjectLoader,
    SattLineProject,
    UnitSemanticCache,
)
from sattline_parser.project import revision_reuse as _rr
from sattline_parser.project.assembler import CompanionFacts, ProjectAssembler
from sattline_parser.project.errors import PlanFailureError
from sattline_parser.project.executor import ParseOutcome
from sattline_parser.project.index import ProjectIndex
from sattline_parser.project.load_stats import LoadPhase, LoadStatsTracker
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.ownership import unit_revision_context
from sattline_parser.project.plan import Plan
from sattline_parser.project.planner import ProjectPlanner
from sattline_parser.revisions import (
    DeclarationRevisionInventory,
    RevisionUnitContext,
    UnitKind,
    declaration_revisions,
)
from sattline_parser.source_io import decode_source_bytes as real_decode_source_bytes

from ._support import write_file

_TEST_DIR = Path(__file__).resolve().parent
_SRC = _TEST_DIR.parents[1] / "src"

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: {name}\"
"""

_BODY = """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""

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
"""


def _code(name: str, *, datecode: int = 1) -> str:
    return _HEADER.format(name=name) + _BODY.replace("DateCode_ 1", f"DateCode_ {datecode}")


def _write_single(root: Path, name: str = "Main", *, datecode: int = 1) -> Path:
    write_file(root, f"{name}.s", _code(name, datecode=datecode))
    return root


def _write_with_dependency(root: Path) -> Path:
    write_file(root, "Main.s", _code("Main"))
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _code("Lib"))
    return root


def _write_with_graphics(root: Path) -> Path:
    write_file(root, "Main.s", _code("Main"))
    write_file(root, "Main.g", _GFX)
    return root


def _make_loader(root: Path, cache_dir: Path, *, defer_validation: bool = False) -> ProjectLoader:
    return ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=cache_dir,
        defer_validation=defer_validation,
    )


def _semantic_counts(loader: ProjectLoader) -> tuple[int, int, int, int, int, int]:
    stats = loader.load_stats
    return (
        stats.semantic_hits,
        stats.semantic_misses,
        stats.semantic_saves,
        stats.semantic_corrupt_records,
        stats.semantic_version_mismatches,
        stats.semantic_stale_candidates,
    )


# ---------------------------------------------------------------------------
# Spies
# ---------------------------------------------------------------------------


class _DerivationSpy:
    """Counts calls to the derivation function the consumer uses on a miss."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        original = _rr.declaration_revisions

        def spy(
            picture: BasePicture,
            source_text: str,
            *,
            context: RevisionUnitContext | None = None,
        ) -> DeclarationRevisionInventory:
            self.calls += 1
            return original(picture, source_text, context=context)

        monkeypatch.setattr(_rr, "declaration_revisions", spy)


class _SourceReadSpy:
    """Counts ``Path.read_bytes`` calls made inside the entire consumer call.

    The executor and the AST cache also read source files during a load, so a
    bare ``Path.read_bytes`` spy cannot attribute reads to the consumer. This
    spy wraps the loader's ``reuse_declaration_revisions`` reference to set a
    flag while the whole consumer call runs (proof construction, cache load,
    and miss-path derivation), and only counts source reads made under that
    flag. Parser and executor reads outside the consumer call are excluded.
    A warm hit must record zero consumer source re-reads across the entire
    consumer call, not just the miss path.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        self.calls = 0
        self._root = root.resolve()
        self._in_consumer = False
        original_read = Path.read_bytes
        original_consumer = _rr.reuse_declaration_revisions

        def consumer_spy(
            *,
            cache: UnitSemanticCache | None,
            plans: Sequence[Plan],
            outcomes: Mapping[str, ParseOutcome],
            planner: ProjectPlanner,
            assembler: ProjectAssembler,
            registry: Mapping[str, SattLineProgram],
            view_of_plan: Mapping[str, str],
            mode: LoadMode,
            strict: bool,
            load_graphics: bool,
            load_distribution: bool,
            stats: LoadStatsTracker,
        ) -> Mapping[str, DeclarationRevisionInventory]:
            self._in_consumer = True
            try:
                return original_consumer(
                    cache=cache,
                    plans=plans,
                    outcomes=outcomes,
                    planner=planner,
                    assembler=assembler,
                    registry=registry,
                    view_of_plan=view_of_plan,
                    mode=mode,
                    strict=strict,
                    load_graphics=load_graphics,
                    load_distribution=load_distribution,
                    stats=stats,
                )
            finally:
                self._in_consumer = False

        def read_spy(path: Path) -> bytes:
            if self._in_consumer:
                try:
                    resolved = path.resolve()
                except OSError:
                    resolved = path
                if resolved.is_relative_to(self._root) and resolved.suffix == ".s":
                    self.calls += 1
            return original_read(path)

        monkeypatch.setattr(
            "sattline_parser.project.loader.reuse_declaration_revisions",
            consumer_spy,
        )
        monkeypatch.setattr(Path, "read_bytes", read_spy)


class _ProjectIndexSpy:
    """Raises if any ``ProjectIndex`` is constructed while active.

    Ordinary load never builds an index (it is lazy), so a bare
    ``project._index is None`` assertion is vacuous. This spy makes any index
    construction during the loader call under test fail loudly, covering both
    cold and warm consumer paths.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.constructed = 0
        spy = self

        def raising_init(_self: ProjectIndex, *args: object, **kwargs: object) -> None:
            spy.constructed += 1
            raise AssertionError("ProjectIndex must not be constructed during the loader call")

        monkeypatch.setattr(ProjectIndex, "__init__", raising_init)


# ---------------------------------------------------------------------------
# Cold miss and warm hit
# ---------------------------------------------------------------------------


def test_cold_miss_derives_and_saves_without_project_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cold load derives each inventory, saves it, and builds no index."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"
    derivation = _DerivationSpy(monkeypatch)
    index_spy = _ProjectIndexSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    programs = loader.resolve(["Main"])

    hits, misses, saves, corrupt, version, stale = _semantic_counts(loader)
    assert hits == 0
    assert misses == 2  # Main and Lib
    assert saves == 2
    assert corrupt == 0
    assert version == 0
    assert stale == 0
    assert derivation.calls == 2

    inventories = loader.declaration_revision_inventories
    assert set(inventories) == {"main", "lib"}
    for inventory in inventories.values():
        assert isinstance(inventory, DeclarationRevisionInventory)
        assert inventory.revisions

    # No ProjectIndex was constructed during the loader call: the spy would
    # have raised. A project built from this same loader result also has no
    # index, proving the consumer did not trigger one.
    assert index_spy.constructed == 0
    project = SattLineProject.from_programs(programs)
    assert project._index is None


def test_warm_hit_returns_equal_inventory_with_zero_derivation_and_zero_rereads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warm load serves the stored inventory with no derivation or re-read."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    # Cold load: derive and save, with the index spy active.
    cold_index_spy = _ProjectIndexSpy(monkeypatch)
    first = _make_loader(root, cache_dir)
    first_programs = first.resolve(["Main"])
    first_inventories = first.declaration_revision_inventories
    assert set(first_inventories) == {"main", "lib"}
    assert _semantic_counts(first)[1] == 2  # two misses
    assert cold_index_spy.constructed == 0

    # Warm load: spy on derivation, source re-reads across the entire consumer
    # call, and ProjectIndex construction.
    derivation = _DerivationSpy(monkeypatch)
    reads = _SourceReadSpy(monkeypatch, root)
    warm_index_spy = _ProjectIndexSpy(monkeypatch)

    second = _make_loader(root, cache_dir)
    second_programs = second.resolve(["Main"])

    hits, misses, saves, _corrupt, _version, stale = _semantic_counts(second)
    assert hits == 2
    assert misses == 0
    assert saves == 0
    assert stale == 0
    assert derivation.calls == 0
    assert reads.calls == 0
    assert warm_index_spy.constructed == 0

    second_inventories = second.declaration_revision_inventories
    assert set(second_inventories) == set(first_inventories)
    for key in first_inventories:
        assert second_inventories[key] == first_inventories[key]

    # Projects built from these same loader results have no index.
    assert SattLineProject.from_programs(first_programs)._index is None
    assert SattLineProject.from_programs(second_programs)._index is None


# ---------------------------------------------------------------------------
# Invalidation: own edit, dependency edit, companion edit
# ---------------------------------------------------------------------------


def test_own_edit_misses_and_recomputes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Editing a unit's own source changes its proof key: a miss, then a save."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    first = _make_loader(root, cache_dir)
    first.resolve(["Main"])
    assert _semantic_counts(first)[1] == 1

    # Edit the source: same path, new content.
    write_file(root, "Main.s", _code("Main", datecode=2))

    derivation = _DerivationSpy(monkeypatch)
    second = _make_loader(root, cache_dir)
    second.resolve(["Main"])

    hits, misses, saves, _corrupt, _version, _stale = _semantic_counts(second)
    assert hits == 0
    assert misses == 1
    assert saves == 1
    assert derivation.calls == 1
    assert set(second.declaration_revision_inventories) == {"main"}


def test_dependency_edit_is_stale_and_recomputes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Editing a dependency invalidates the dependent through the input proof."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    first = _make_loader(root, cache_dir)
    first.resolve(["Main"])
    assert _semantic_counts(first)[1] == 2

    # Edit only the dependency's source.
    write_file(root, "Lib.s", _code("Lib", datecode=2))

    derivation = _DerivationSpy(monkeypatch)
    second = _make_loader(root, cache_dir)
    second.resolve(["Main"])

    hits, misses, saves, _corrupt, _version, stale = _semantic_counts(second)
    assert hits == 0
    # Lib's proof key changed (new source hash): an ordinary miss.
    # Main's proof key is unchanged but its input proof now includes Lib's new
    # digest: a stale candidate on top of the miss.
    assert misses == 2
    assert stale == 1  # Main
    assert saves == 2
    assert derivation.calls == 2
    assert set(second.declaration_revision_inventories) == {"main", "lib"}


def test_companion_edit_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Editing a graphics companion changes the proof key: a miss, then a save."""
    root = _write_with_graphics(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    first = _make_loader(root, cache_dir)
    first.resolve(["Main"])
    assert _semantic_counts(first)[1] == 1
    assert _semantic_counts(first)[2] == 1

    # Edit the graphics companion.
    write_file(root, "Main.g", _GFX.replace("PathOK", "PathBad"))

    derivation = _DerivationSpy(monkeypatch)
    second = _make_loader(root, cache_dir)
    second.resolve(["Main"])

    hits, misses, saves, _corrupt, _version, _stale = _semantic_counts(second)
    assert hits == 0
    assert misses == 1
    assert saves == 1
    assert derivation.calls == 1


def test_exact_context_mismatch_is_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A display-metadata context change with identical folded identity is stale."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    first = _make_loader(root, cache_dir)
    first.resolve(["Main"])
    assert _semantic_counts(first)[1] == 1

    # Monkeypatch the shared context helper so the second load derives a
    # context with a different display file name but the same folded identity
    # inputs. The proof key digest is unchanged (display metadata is not
    # hashed), so the cache finds the entry but rejects it as a stale candidate.
    original_context = _rr.unit_revision_context

    def changed_context(
        program: SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
        owner_key: str | None = None,
        owner_spelling: str | None = None,
    ) -> RevisionUnitContext:
        context = original_context(
            program,
            unit_kind=unit_kind,
            owner_key=owner_key,
            owner_spelling=owner_spelling,
        )
        return RevisionUnitContext(
            owner_key=context.owner_key,
            owner_spelling=context.owner_spelling,
            library_key=context.library_key,
            library_spelling=context.library_spelling,
            file_name=f"renamed_{context.file_name}",
            source_key=f"renamed_{context.source_key}",
            unit_kind=context.unit_kind,
        )

    monkeypatch.setattr(_rr, "unit_revision_context", changed_context)

    derivation = _DerivationSpy(monkeypatch)
    second = _make_loader(root, cache_dir)
    second.resolve(["Main"])

    hits, misses, saves, _corrupt, _version, stale = _semantic_counts(second)
    assert hits == 0
    assert misses == 1
    assert stale == 1
    assert saves == 1
    assert derivation.calls == 1


# ---------------------------------------------------------------------------
# Bypass: disabled handle, no handle, proof failure
# ---------------------------------------------------------------------------


def test_no_cache_handle_does_no_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a semantic cache handle the consumer returns immediately."""
    root = _write_single(tmp_path / "src")
    derivation = _DerivationSpy(monkeypatch)
    reads = _SourceReadSpy(monkeypatch, root)

    loader = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
    )
    loader.resolve(["Main"])

    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert reads.calls == 0
    assert loader.declaration_revision_inventories == {}


def test_disabled_handle_does_no_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicitly disabled handle never touches disk or counters."""
    root = _write_single(tmp_path / "src")
    handle = UnitSemanticCache(tmp_path / "cache", enabled=False)
    assert not handle.enabled
    derivation = _DerivationSpy(monkeypatch)

    loader = ProjectLoader(
        roots=[root],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
        semantic_cache=handle,
    )
    loader.resolve(["Main"])

    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert handle.hits == 0
    assert handle.misses == 0
    assert handle.saves == 0
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}


def test_proof_failure_bypasses_semantic_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A unit whose proof construction fails is skipped fail-closed."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    def failing_build(**kwargs: object) -> None:
        raise ValueError("synthetic proof failure")

    monkeypatch.setattr(_rr, "_build_unit_proof", failing_build)
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])

    # The load itself succeeds; only semantic work is skipped.
    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}


def test_loaded_companion_without_snapshot_fails_proof_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loaded+present companion without a content snapshot bypasses the unit."""
    root = _write_with_graphics(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    # Simulate the assembler recording presence without a snapshot while the
    # load flag is on: the proof key construction must fail closed.
    original_facts = ProjectAssembler.companion_facts_for

    def broken_facts(self: ProjectAssembler, plan_key: str) -> CompanionFacts:
        facts = original_facts(self, plan_key)
        return CompanionFacts(
            graphics_present=True,
            graphics_snapshot=None,
            distribution_present=facts.distribution_present,
            distribution_snapshot=facts.distribution_snapshot,
        )

    monkeypatch.setattr(ProjectAssembler, "companion_facts_for", broken_facts)
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])

    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}


# ---------------------------------------------------------------------------
# Corruption fallback
# ---------------------------------------------------------------------------


def test_corruption_falls_back_to_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A corrupt cache entry is counted and the unit is re-derived."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    first = _make_loader(root, cache_dir)
    first.resolve(["Main"])
    assert _semantic_counts(first)[2] == 1  # one save

    # Corrupt every semantic cache entry by truncating it.
    semantic_dir = cache_dir / "semantic"
    entries = list(semantic_dir.glob("*.json"))
    assert entries
    for entry in entries:
        entry.write_bytes(b"CORRUPTED")

    derivation = _DerivationSpy(monkeypatch)
    second = _make_loader(root, cache_dir)
    second.resolve(["Main"])

    hits, misses, saves, corrupt, _version, _stale = _semantic_counts(second)
    assert hits == 0
    assert misses == 1
    assert corrupt >= 1
    assert saves == 1
    assert derivation.calls == 1
    assert set(second.declaration_revision_inventories) == {"main"}


# ---------------------------------------------------------------------------
# Byte counters
# ---------------------------------------------------------------------------


def test_miss_read_increments_byte_counters(tmp_path: Path) -> None:
    """The miss re-read increments bytes_read and bytes_hashed by the file size.

    An injected semantic cache without a ``cache_dir`` leaves the AST cache
    disabled, so the executor reads the source once per load for parsing and
    the consumer's miss path adds exactly one more read+hash on a cold load
    and zero on a warm hit. The byte delta between the cold and warm load is
    therefore exactly the consumer's miss re-read.
    """
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"
    source_size = (root / "Main.s").stat().st_size

    def load_with_handle() -> ProjectLoader:
        handle = UnitSemanticCache(cache_dir)
        loader = ProjectLoader(
            roots=[root],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=None,
            semantic_cache=handle,
        )
        loader.resolve(["Main"])
        return loader

    cold = load_with_handle()
    cold_stats = cold.load_stats
    assert _semantic_counts(cold)[1] == 1  # one miss
    assert _semantic_counts(cold)[2] == 1  # one save

    warm = load_with_handle()
    warm_stats = warm.load_stats
    assert _semantic_counts(warm)[0] == 1  # one hit
    assert _semantic_counts(warm)[1] == 0  # zero misses

    # Both loads read the source once for parsing (no AST cache). The cold
    # load additionally re-reads and re-hashes it in the consumer's miss path.
    assert cold_stats.bytes_read - warm_stats.bytes_read == source_size
    assert cold_stats.bytes_hashed - warm_stats.bytes_hashed == source_size


# ---------------------------------------------------------------------------
# Shallow and batch resolves bypass semantic reuse
# ---------------------------------------------------------------------------


def test_resolve_shallow_remains_semantic_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Shallow resolves bypass the consumer entirely."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    loader.resolve_shallow("Main")

    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}


def test_resolve_many_cold_miss_derives_and_saves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch cold load derives and saves inventories for the union registry."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"
    derivation = _DerivationSpy(monkeypatch)
    index_spy = _ProjectIndexSpy(monkeypatch)

    loader = _make_loader(root, cache_dir, defer_validation=True)
    loaded, failures = loader.resolve_many(["Main"])

    assert not failures
    assert "Main" in loaded
    hits, misses, saves, corrupt, version, stale = _semantic_counts(loader)
    assert hits == 0
    assert misses == 2  # Main and Lib
    assert saves == 2
    assert corrupt == 0
    assert version == 0
    assert stale == 0
    assert derivation.calls == 2
    assert index_spy.constructed == 0

    # The union-view property covers every assembled unit.
    assert set(loader.declaration_revision_inventories) == {"main", "lib"}

    # The LoadedTarget carries target-local view-keyed inventories.
    target = loaded["Main"]
    assert set(target.declaration_revision_inventories) == {"main", "lib"}
    for key in ("main", "lib"):
        assert target.declaration_revision_inventories[key] == loader.declaration_revision_inventories[key]


def test_resolve_many_warm_hit_zero_derivation_zero_rereads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch warm load serves stored inventories with no derivation or re-read."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    # Cold batch load: derive and save.
    first = _make_loader(root, cache_dir, defer_validation=True)
    first_loaded, first_failures = first.resolve_many(["Main"])
    assert not first_failures
    first_inventories = first_loaded["Main"].declaration_revision_inventories
    assert set(first_inventories) == {"main", "lib"}

    # Warm batch load: spy on derivation, source re-reads, and index construction.
    derivation = _DerivationSpy(monkeypatch)
    reads = _SourceReadSpy(monkeypatch, root)
    index_spy = _ProjectIndexSpy(monkeypatch)

    second = _make_loader(root, cache_dir, defer_validation=True)
    second_loaded, second_failures = second.resolve_many(["Main"])

    assert not second_failures
    hits, misses, saves, _corrupt, _version, stale = _semantic_counts(second)
    assert hits == 2
    assert misses == 0
    assert saves == 0
    assert stale == 0
    assert derivation.calls == 0
    assert reads.calls == 0
    assert index_spy.constructed == 0

    second_inventories = second_loaded["Main"].declaration_revision_inventories
    assert set(second_inventories) == set(first_inventories)
    for key in first_inventories:
        assert second_inventories[key] == first_inventories[key]


def test_resolve_many_per_target_filtering_no_cross_target_leakage(tmp_path: Path) -> None:
    """Each LoadedTarget carries only its own closure's inventories."""
    root = tmp_path / "src"
    root.mkdir()
    # Main depends on Lib; Other is independent.
    write_file(root, "Main.s", _code("Main"))
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _code("Lib"))
    write_file(root, "Other.s", _code("Other"))
    cache_dir = tmp_path / "cache"

    loader = _make_loader(root, cache_dir, defer_validation=True)
    loaded, failures = loader.resolve_many(["Main", "Other"])

    assert not failures
    assert set(loaded) == {"Main", "Other"}

    # The union property covers all three units.
    assert set(loader.declaration_revision_inventories) == {"main", "lib", "other"}

    # Main's target sees Main and Lib but not Other.
    main_target = loaded["Main"]
    assert set(main_target.programs) == {"main", "lib"}
    assert set(main_target.declaration_revision_inventories) == {"main", "lib"}
    assert "other" not in main_target.declaration_revision_inventories

    # Other's target sees only Other.
    other_target = loaded["Other"]
    assert set(other_target.programs) == {"other"}
    assert set(other_target.declaration_revision_inventories) == {"other"}
    assert "main" not in other_target.declaration_revision_inventories
    assert "lib" not in other_target.declaration_revision_inventories


def test_resolve_many_assembly_failure_skips_dependents_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed assembly skips the failed unit and its dependents fail-closed."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    # Make Lib's assembly fail by breaking its parse outcome.
    original_assemble = ProjectAssembler._assemble_one

    def failing_assemble(self: ProjectAssembler, plan: Plan, outcome: ParseOutcome) -> None:
        if plan.name == "Lib":
            raise PlanFailureError("parse", plan.name, plan.artifact.code_path, cause=RuntimeError("boom"))
        original_assemble(self, plan, outcome)

    monkeypatch.setattr(ProjectAssembler, "_assemble_one", failing_assemble)
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir, defer_validation=True)
    loaded, failures = loader.resolve_many(["Main"])

    # Main's closure contains the failed Lib, so Main fails too.
    assert "Main" in failures
    assert "Main" not in loaded
    # No semantic work happened for any unit: Lib failed assembly, and Main's
    # closure is incomplete so it is skipped fail-closed.
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}


def test_resolve_many_shared_casefold_target_local_vs_union_views(tmp_path: Path) -> None:
    """Target-local view keys can differ from union view keys for shared casefolds.

    Two language-distinct units share one casefold key in the union view, so
    the union keys them by language identity. Each target's closure contains
    only one of them, so the target-local view keys it by the plain casefold
    name. The by-plan mapping must route each inventory to the correct
    target-local view key.
    """
    root = tmp_path / "src"
    root.mkdir()
    # "Straße" and "STRASSE" share a casefold key but are language-distinct.
    # Content stays ASCII-only; the unit name comes from the file stem.
    write_file(root, "Straße.s", _code("Sharp"))
    write_file(root, "STRASSE.s", _code("Upper"))
    cache_dir = tmp_path / "cache"

    loader = _make_loader(root, cache_dir, defer_validation=True)
    loaded, failures = loader.resolve_many(["Straße", "STRASSE"])

    assert not failures
    assert set(loaded) == {"Straße", "STRASSE"}

    # In the union view both units collide on the casefold key "strasse", so
    # both are keyed by their language identity instead.
    union_keys = set(loader.declaration_revision_inventories)
    assert len(union_keys) == 2
    assert "strasse" not in union_keys  # the shared casefold key is not used

    # Each target's closure contains only one unit, so the target-local view
    # has no collision and keys the unit by the plain casefold name.
    sharp_target = loaded["Straße"]
    upper_target = loaded["STRASSE"]

    assert set(sharp_target.programs) == {"strasse"}
    assert set(sharp_target.declaration_revision_inventories) == {"strasse"}
    assert set(upper_target.programs) == {"strasse"}
    assert set(upper_target.declaration_revision_inventories) == {"strasse"}

    # The inventories under the same target-local view key are different
    # units (different contexts), proving the by-plan routing is correct.
    sharp_inventory = sharp_target.declaration_revision_inventories["strasse"]
    upper_inventory = upper_target.declaration_revision_inventories["strasse"]
    assert sharp_inventory.context.owner_spelling == "Straße"
    assert upper_inventory.context.owner_spelling == "STRASSE"
    assert sharp_inventory != upper_inventory

    # The union-view inventories are keyed by language identity and match the
    # target-local inventories for the same underlying units.
    union_by_spelling = {inv.context.owner_spelling: inv for inv in loader.declaration_revision_inventories.values()}
    assert union_by_spelling["Straße"] == sharp_inventory
    assert union_by_spelling["STRASSE"] == upper_inventory


# ---------------------------------------------------------------------------
# Review regressions: BOM parity, timing, KeyError fail-closed, context parity
# ---------------------------------------------------------------------------


def test_bom_strip_matches_parse_source_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The consumer strips one leading \\ufeff after decode, matching parse_source_text.

    cp1252 decoding cannot produce \\ufeff, so the strip is defensive for the
    same direct-text case parse_source_text handles. This test monkeypatches
    decode_source_bytes in the consumer to return BOM-prefixed text, then
    proves the derived inventory equals a direct derivation on the stripped
    text, with identical spans.
    """
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"
    source_path = root / "Main.s"
    raw = source_path.read_bytes()
    real_text = real_decode_source_bytes(raw, source_path=source_path, log_failures=False)
    bom_text = "\ufeff" + real_text

    # Monkeypatch the consumer's decode to return BOM-prefixed text.
    def bom_decode(raw_bytes: bytes, **kwargs: object) -> str:
        return bom_text

    monkeypatch.setattr(_rr, "decode_source_bytes", bom_decode)

    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])
    cold_inventory = loader.declaration_revision_inventories["main"]

    # Direct derivation on the BOM-stripped text must match exactly.
    program = loader._registry[next(iter(loader._registry))]
    context = unit_revision_context(program)
    stripped = bom_text[1:] if bom_text.startswith("\ufeff") else bom_text
    direct = declaration_revisions(program.code, stripped, context=context)
    assert direct == cold_inventory
    for direct_rev, cold_rev in zip(direct.revisions, cold_inventory.revisions, strict=True):
        assert direct_rev.full_range == cold_rev.full_range
        assert direct_rev.end_line == cold_rev.end_line
        assert direct_rev.end_column == cold_rev.end_column

    # Warm hit returns the equal inventory.
    monkeypatch.undo()
    warm = _make_loader(root, cache_dir)
    warm.resolve(["Main"])
    assert _semantic_counts(warm)[0] == 1
    assert warm.declaration_revision_inventories["main"] == cold_inventory


def test_bom_strip_noop_without_bom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a leading \\ufeff the strip is a no-op and derivation is unchanged."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    # Normal load: no BOM, strip is a no-op.
    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])
    inventory = loader.declaration_revision_inventories["main"]
    assert inventory.revisions

    # Warm hit returns the equal inventory.
    warm = _make_loader(root, cache_dir)
    warm.resolve(["Main"])
    assert _semantic_counts(warm)[0] == 1
    assert warm.declaration_revision_inventories["main"] == inventory


def test_consumer_runs_inside_assembly_phase(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The consumer call sits inside the assembly timed_phase block.

    Spies wrap LoadStatsTracker.timed_phase to record phase entry/exit order
    and wrap the consumer's derivation function to record when miss-path work
    runs. The derivation must fire after the assembly phase opens and before
    it closes, so the consumer's proof and derivation work is included in
    assembly_seconds.
    """
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    events: list[str] = []
    original_timed_phase = LoadStatsTracker.timed_phase
    original_derive = _rr.declaration_revisions

    @contextlib.contextmanager
    def spied_timed_phase(self: LoadStatsTracker, phase: LoadPhase) -> Generator[None]:
        events.append(f"enter:{phase}")
        with original_timed_phase(self, phase):
            yield
        events.append(f"exit:{phase}")

    def spied_derive(
        picture: BasePicture,
        source_text: str,
        *,
        context: RevisionUnitContext | None = None,
    ) -> DeclarationRevisionInventory:
        events.append("derive")
        return original_derive(picture, source_text, context=context)

    monkeypatch.setattr(LoadStatsTracker, "timed_phase", spied_timed_phase)
    monkeypatch.setattr(_rr, "declaration_revisions", spied_derive)

    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])

    enter_assembly = events.index("enter:assembly")
    exit_assembly = events.index("exit:assembly")
    derive_at = events.index("derive")
    assert enter_assembly < derive_at < exit_assembly
    # The consumer must also run before the validation phase opens.
    assert derive_at < events.index("enter:validation")


def test_keyerror_in_proof_construction_skips_unit_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A KeyError from companion-fact lookup skips the unit without failing."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    original_facts = ProjectAssembler.companion_facts_for

    def raising_facts(self: ProjectAssembler, plan_key: str) -> CompanionFacts:
        raise KeyError(plan_key)

    monkeypatch.setattr(ProjectAssembler, "companion_facts_for", raising_facts)
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    # The load itself must succeed; only semantic work is skipped.
    programs = loader.resolve(["Main"])
    assert set(programs) == {"main", "lib"}
    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}
    monkeypatch.setattr(ProjectAssembler, "companion_facts_for", original_facts)


def test_keyerror_in_registry_lookup_skips_unit_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A KeyError from a registry lookup inside proof building skips the unit."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    original_build = _rr._build_unit_proof

    def raising_build(**kwargs: object) -> object:
        raise KeyError("synthetic registry miss")

    monkeypatch.setattr(_rr, "_build_unit_proof", raising_build)
    derivation = _DerivationSpy(monkeypatch)

    loader = _make_loader(root, cache_dir)
    programs = loader.resolve(["Main"])
    assert set(programs) == {"main"}
    assert _semantic_counts(loader) == (0, 0, 0, 0, 0, 0)
    assert derivation.calls == 0
    assert loader.declaration_revision_inventories == {}
    monkeypatch.setattr(_rr, "_build_unit_proof", original_build)


def test_consumer_context_matches_project_unit_revision_context(tmp_path: Path) -> None:
    """The consumer context is identical to project unit_revision_context."""
    root = _write_with_dependency(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    loader = _make_loader(root, cache_dir)
    loader.resolve(["Main"])

    # The consumer builds contexts via the shared ownership helper. Prove
    # parity by comparing against a direct call on the same program objects.
    for program in loader._registry.values():
        expected = unit_revision_context(program)
        # The consumer's context is embedded in each derived inventory.
        view_key = program.name.casefold()
        inventory = loader.declaration_revision_inventories.get(view_key)
        assert inventory is not None
        assert inventory.context == expected


# ---------------------------------------------------------------------------
# Fresh-interpreter warm/cold probe
# ---------------------------------------------------------------------------

_FRESH_PROCESS_SCRIPT = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from sattline_parser.project import LoadMode, ProjectLoader

root = Path(sys.argv[2])
cache_dir = Path(sys.argv[3])

loader = ProjectLoader(
    roots=[root],
    mode=LoadMode.DRAFT,
    debug=None,
    cache_dir=cache_dir,
)
loader.resolve(["Main"])
stats = loader.load_stats
inventories = loader.declaration_revision_inventories
print(f"hits={stats.semantic_hits} misses={stats.semantic_misses} saves={stats.semantic_saves}")
print(f"inventories={sorted(inventories)}")
for key in sorted(inventories):
    print(f"{key}:revisions={len(inventories[key].revisions)}")
"""


def _run_fresh_process(root: Path, cache_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _FRESH_PROCESS_SCRIPT,
            str(_SRC),
            str(root),
            str(cache_dir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_fresh_interpreter_cold_then_warm(tmp_path: Path) -> None:
    """A fresh process sees a cold miss, then a warm hit with equal inventory."""
    root = _write_single(tmp_path / "src")
    cache_dir = tmp_path / "cache"

    cold = _run_fresh_process(root, cache_dir)
    assert cold.returncode == 0, cold.stderr
    cold_lines = cold.stdout.splitlines()
    assert cold_lines[0] == "hits=0 misses=1 saves=1"
    assert cold_lines[1] == "inventories=['main']"
    cold_revision_count = cold_lines[2]

    warm = _run_fresh_process(root, cache_dir)
    assert warm.returncode == 0, warm.stderr
    warm_lines = warm.stdout.splitlines()
    assert warm_lines[0] == "hits=1 misses=0 saves=0"
    assert warm_lines[1] == "inventories=['main']"
    assert warm_lines[2] == cold_revision_count
