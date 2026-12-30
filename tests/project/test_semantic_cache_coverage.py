"""Coverage tests for the defensive paths of semantic_cache.py and revision_reuse.py.

These tests exercise the fail-closed branches the main suites do not reach:
fingerprint walk failures, constructor refusal paths, revalidation failures,
swallowed load, save, and prune exceptions, unreadable payload bodies, resigned
malformed headers, boolean payload schema versions, record source path
mismatches, prune skips for non-regular and unreadable entries, entry cap edge
cases, and the revision reuse consumer's fail-closed skips. Proven-input
helpers are imported from the sibling suites this track owns; those files are
not edited here.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import os
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import IO

import pytest

from sattline_parser._json_types import JsonObject
from sattline_parser.project import LoadMode
from sattline_parser.project import revision_reuse as _rr
from sattline_parser.project import semantic_cache as sc
from sattline_parser.project._atomic import TEMP_SUFFIX, PrivateDirectory
from sattline_parser.project.assembler import ProjectAssembler
from sattline_parser.project.executor import ParseOutcome
from sattline_parser.project.load_stats import LoadStatsTracker
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.plan import Plan
from sattline_parser.project.planner import ProjectPlanner
from sattline_parser.project.semantic_cache import UnitSemanticCache
from sattline_parser.project.source_proof import SourceSnapshot
from sattline_parser.project.unit_records import encode_unit_record
from sattline_parser.revisions import DeclarationRevisionInventory

from .test_revision_reuse import _make_loader, _write_single, _write_with_dependency
from .test_semantic_cache import (
    _RAW_SOURCE_B,
    _context,
    _craft_entry,
    _entry_name,
    _input_proof,
    _inventory,
    _load_key,
    _parts,
    _read_key_bytes,
    _snapshot,
    _write_raw,
    _write_source,
)

# ---------------------------------------------------------------------------
# Code fingerprint walk failures (semantic_cache._code_fingerprint)
# ---------------------------------------------------------------------------


def test_code_fingerprint_skips_unreadable_directories_bytecode_and_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreadable directories, bytecode suffixes, and unreadable files are skipped."""
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "keep.py").write_text("x = 1\n", encoding="utf-8")
    (root / "skipped.pyc").write_bytes(b"bytecode")
    blocked_dir = root / "blocked"
    blocked_dir.mkdir()
    unreadable = root / "unreadable.py"
    unreadable.write_text("y = 2\n", encoding="utf-8")

    real_scandir = os.scandir

    def fake_scandir(path: object) -> Iterator[os.DirEntry[str]]:
        if str(path) == str(blocked_dir):
            raise OSError("denied")
        return real_scandir(str(path))

    def fake_open(path: str, mode: str) -> IO[bytes]:
        if path == str(unreadable):
            raise OSError("denied")
        return open(path, mode)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    monkeypatch.setattr(sc, "open", fake_open, raising=False)
    monkeypatch.setattr(sc, "_PACKAGE_ROOT", root)
    sc._code_fingerprint.cache_clear()
    try:
        first = sc._code_fingerprint()
        sc._code_fingerprint.cache_clear()
        second = sc._code_fingerprint()
    finally:
        sc._code_fingerprint.cache_clear()

    assert first == second
    assert len(first) == 64


# ---------------------------------------------------------------------------
# Constructor refusal paths (UnitSemanticCache.__init__)
# ---------------------------------------------------------------------------


def test_a_resolve_failure_falls_back_to_the_expanded_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resolve failure falls back to the expanded path and the handle still works."""
    key, source, context, input_proof, inventory = _parts(tmp_path)
    original_resolve = Path.resolve
    calls = 0

    def flaky_resolve(self: Path, strict: bool = False) -> Path:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("simulated symlink loop")
        return original_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", flaky_resolve)

    cache = UnitSemanticCache(tmp_path / "cache")

    assert cache.enabled
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    assert cache.load(key, source, context, input_proof) is not None


def test_a_cache_root_open_failure_disables_the_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OSError opening the cache root disables the handle fail-closed."""

    def boom_open(cls: type[PrivateDirectory], path: Path, *, create: bool) -> PrivateDirectory:
        del cls, path, create
        raise OSError("boom")

    monkeypatch.setattr(PrivateDirectory, "open", classmethod(boom_open))

    cache = UnitSemanticCache(tmp_path / "cache")

    assert not cache.enabled


def test_a_missing_semantic_child_directory_disables_the_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused semantic child directory closes the root and disables the handle."""

    def no_child(
        cls: type[PrivateDirectory],
        parent: PrivateDirectory,
        name: str,
        *,
        create: bool,
    ) -> None:
        del cls, parent, name, create
        return None

    monkeypatch.setattr(PrivateDirectory, "child", classmethod(no_child))

    cache = UnitSemanticCache(tmp_path / "cache")

    assert not cache.enabled


def test_a_fingerprint_failure_disables_the_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OSError from the code fingerprint disables the handle fail-closed."""

    def boom_fingerprint() -> str:
        raise OSError("boom")

    monkeypatch.setattr(sc, "_code_fingerprint", boom_fingerprint)

    cache = UnitSemanticCache(tmp_path / "cache")

    assert not cache.enabled


# ---------------------------------------------------------------------------
# Revalidation and readiness failures
# ---------------------------------------------------------------------------


def test_a_disabled_or_closed_handle_has_no_ready_directory(tmp_path: Path) -> None:
    """A disabled handle and a closed handle both ready no directory."""
    disabled = UnitSemanticCache(tmp_path / "cache", enabled=False)
    assert disabled._ready_directory() is None

    live = UnitSemanticCache(tmp_path / "live")
    assert live.enabled
    live.close()
    assert live._ready_directory() is None


def _false_revalidate(self: PrivateDirectory) -> bool:
    del self
    return False


def test_a_failed_revalidation_disables_the_handle_on_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed revalidation on load disables the handle and counts one miss."""
    key, source, context, input_proof, _inv = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(PrivateDirectory, "revalidate", _false_revalidate)

    assert cache.load(key, source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.hits == 0
    assert not cache.enabled


def test_a_failed_revalidation_disables_the_handle_on_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed revalidation on save refuses the write and disables the handle."""
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(PrivateDirectory, "revalidate", _false_revalidate)

    assert cache.save(key, source, context, input_proof, None, inventory) is False
    assert cache.saves == 0
    assert not cache.enabled


def test_a_failed_revalidation_disables_the_handle_on_prune(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed revalidation on prune stops maintenance and disables the handle."""
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(PrivateDirectory, "revalidate", _false_revalidate)

    cache.prune()

    assert not cache.enabled


# ---------------------------------------------------------------------------
# Swallowed exceptions in load, save, and prune
# ---------------------------------------------------------------------------


def test_prune_swallows_maintenance_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected prune failure is swallowed; maintenance is best effort."""

    def boom_prune() -> None:
        raise RuntimeError("boom")

    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(cache, "_prune_locked", boom_prune)

    cache.prune()

    assert cache.enabled


def test_load_swallows_unexpected_validation_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected load failure is a miss, never a raised error."""

    def boom_load(*args: object) -> None:
        del args
        raise RuntimeError("boom")

    key, source, context, input_proof, _inv = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(cache, "_load_validated", boom_load)

    assert cache.load(key, source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.hits == 0


def test_an_unreadable_payload_body_is_a_plain_miss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A payload body that cannot be read is an ordinary miss, not corruption."""

    def no_body(self: PrivateDirectory, name: str, offset: int) -> None:
        del self, name, offset
        return None

    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    monkeypatch.setattr(PrivateDirectory, "read_from", no_body)

    assert cache.load(key, source, context, input_proof) is None
    assert cache.misses == 1
    assert cache.corrupt_records == 0


# ---------------------------------------------------------------------------
# Crafted entries: malformed headers, schema shapes, and source proofs
# ---------------------------------------------------------------------------


def test_a_resigned_non_object_header_counts_as_corrupt(tmp_path: Path) -> None:
    """A correctly signed header that is not a JSON object counts as corrupt."""
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    key_bytes = _read_key_bytes(cache)

    header = b"[]"
    body = sc._encode_body(encode_unit_record(key, source, context, input_proof, None, inventory))
    header_signature = hmac.new(key_bytes, header, hashlib.sha256).hexdigest().encode("ascii")
    payload_signature = hmac.new(key_bytes, header + b"\n" + body, hashlib.sha256).hexdigest().encode("ascii")
    length_field = f"{len(header):0{sc._HEADER_LENGTH_WIDTH}d}".encode("ascii")
    raw = b"".join([sc._CACHE_MAGIC, header_signature, b"\n", payload_signature, b"\n", length_field, header, body])
    _write_raw(cache, _entry_name(cache, key), raw)

    assert cache.load(key, source, context, input_proof) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0
    assert cache.misses == 1


def test_a_boolean_payload_schema_version_counts_as_corrupt(tmp_path: Path) -> None:
    """A boolean payload schema version is corrupt, never a version mismatch."""

    def bool_schema(payload: JsonObject) -> None:
        payload["schema_version"] = True

    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    _craft_entry(cache, key, source, context, input_proof, inventory, payload_mutate=bool_schema)

    assert cache.load(key, source, context, input_proof) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_record_source_path_mismatch_is_an_ordinary_miss(tmp_path: Path) -> None:
    """A record proving another path is an ordinary miss, never a stale candidate."""
    first = _write_source(tmp_path / "a", "Main.s")
    second = _write_source(tmp_path / "b", "Main.s")
    source_a = _snapshot(first)
    source_b = _snapshot(second)
    assert source_a.sha256 == source_b.sha256
    assert source_a.path != source_b.path

    key = _load_key(source_a.sha256)
    context = _context()
    input_proof = _input_proof(key)
    inventory = _inventory(context)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source_a, context, input_proof, None, inventory) is True

    # The signed header proves path A while the payload record proves path B.
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(key, source_a, input_proof)
    payload = encode_unit_record(key, source_b, context, input_proof, None, inventory)
    _write_raw(cache, _entry_name(cache, key), sc._encode_entry(meta, sc._encode_body(payload), key_bytes))

    assert cache.load(key, source_a, context, input_proof) is None
    assert cache.misses == 1
    assert cache.stale_candidates == 0
    assert cache.corrupt_records == 0


# ---------------------------------------------------------------------------
# Prune and entry cap edge cases
# ---------------------------------------------------------------------------


def test_prune_skips_non_regular_temporary_entries(
    tmp_path: Path,
    symlink_supported: None,
) -> None:
    """Temporary names that are not regular files are left alone."""
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    directory_entry = cache.cache_dir / f"stale{TEMP_SUFFIX}"
    directory_entry.mkdir()
    link_entry = cache.cache_dir / f"link{TEMP_SUFFIX}"
    link_entry.symlink_to(cache.cache_dir / "missing-target")

    cache.prune()

    assert directory_entry.is_dir()
    assert link_entry.is_symlink()


def test_prune_vanished_sources_without_a_key_removes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a readable HMAC key, prune cannot prove a source vanished."""

    def no_key(directory: PrivateDirectory, *, create: bool = False) -> None:
        del directory, create
        return None

    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    entry = cache.cache_dir / _entry_name(cache, key)
    assert entry.exists()
    source.path.unlink()
    monkeypatch.setattr(cache, "_directory_key", no_key)

    cache.prune()

    assert entry.exists()


def test_prune_skips_entries_whose_header_cannot_be_read(tmp_path: Path) -> None:
    """An entry whose signed header cannot be read is left alone by prune."""
    key, source, context, input_proof, inventory = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.save(key, source, context, input_proof, None, inventory) is True
    garbage = cache.cache_dir / f"{cache._identity}-{'0' * 64}{sc._ENTRY_SUFFIX}"
    _write_raw(cache, garbage.name, b"garbage")

    cache.prune()

    assert garbage.exists()


def test_the_entry_cap_skips_non_regular_entries_and_stops_at_zero_excess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-regular .json names are skipped and zero excess evicts nothing."""
    cache = UnitSemanticCache(tmp_path / "cache")
    assert cache.enabled
    monkeypatch.setattr(cache, "_max_entries", 1)
    regular = cache.cache_dir / "aaa.json"
    regular.write_bytes(b"{}")
    non_regular = cache.cache_dir / "bbb.json"
    non_regular.mkdir()

    cache.prune()

    assert regular.exists()
    assert non_regular.is_dir()


# ---------------------------------------------------------------------------
# Revision reuse: captured consumer calls and fail-closed skips
# ---------------------------------------------------------------------------


class _CapturedConsumer:
    """The keyword arguments of one real consumer call during a resolve."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.called = False
        self.plans: Sequence[Plan] = ()
        self.outcomes: Mapping[str, ParseOutcome] = {}
        self.planner: ProjectPlanner | None = None
        self.assembler: ProjectAssembler | None = None
        self.registry: Mapping[str, SattLineProgram] = {}
        self.view_of_plan: Mapping[str, str] = {}
        self.mode: LoadMode = LoadMode.DRAFT
        self.strict = True
        self.load_graphics = True
        self.load_distribution = True
        self._original = _rr.reuse_declaration_revisions_by_plan

        def spy(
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
            self.called = True
            self.plans = plans
            self.outcomes = outcomes
            self.planner = planner
            self.assembler = assembler
            self.registry = registry
            self.view_of_plan = view_of_plan
            self.mode = mode
            self.strict = strict
            self.load_graphics = load_graphics
            self.load_distribution = load_distribution
            return self._original(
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

        monkeypatch.setattr(_rr, "reuse_declaration_revisions_by_plan", spy)

    def run(
        self,
        *,
        cache: UnitSemanticCache,
        outcomes: Mapping[str, ParseOutcome] | None = None,
        planner: ProjectPlanner | None = None,
        registry: Mapping[str, SattLineProgram] | None = None,
    ) -> Mapping[str, DeclarationRevisionInventory]:
        """Run the consumer again with captured arguments and optional overrides."""
        assert self.planner is not None
        assert self.assembler is not None
        return self._original(
            cache=cache,
            plans=self.plans,
            outcomes=self.outcomes if outcomes is None else outcomes,
            planner=self.planner if planner is None else planner,
            assembler=self.assembler,
            registry=self.registry if registry is None else registry,
            view_of_plan=self.view_of_plan,
            mode=self.mode,
            strict=self.strict,
            load_graphics=self.load_graphics,
            load_distribution=self.load_distribution,
            stats=LoadStatsTracker(),
        )


def _capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_dependency: bool,
) -> _CapturedConsumer:
    """Run one real resolve and capture the consumer call it makes."""
    root = _write_with_dependency(tmp_path / "src") if with_dependency else _write_single(tmp_path / "src")
    capture = _CapturedConsumer(monkeypatch)
    loader = _make_loader(root, tmp_path / "cache")
    loader.resolve(["Main"])
    assert capture.called
    return capture


def _plan_key_with_view(capture: _CapturedConsumer, view: str) -> str:
    for plan_key, view_key in capture.view_of_plan.items():
        if view_key == view:
            return plan_key
    raise AssertionError(f"no plan with view key {view!r}")


class _VanishingRegistry(Mapping[str, SattLineProgram]):
    """A registry whose nth lookup raises KeyError, so .get returns None."""

    def __init__(self, inner: Mapping[str, SattLineProgram], fail_on_call: int) -> None:
        self._inner = dict(inner)
        self._fail_on = fail_on_call
        self.calls = 0

    def __getitem__(self, key: str) -> SattLineProgram:
        self.calls += 1
        if self.calls == self._fail_on:
            raise KeyError(key)
        return self._inner[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._inner)

    def __len__(self) -> int:
        return len(self._inner)


def test_transitive_closure_skips_already_seen_plan_keys() -> None:
    """Diamond and cyclic dependency graphs terminate without revisiting nodes."""
    diamond = {"a": ("b", "c"), "b": ("d",), "c": ("d",), "d": ()}
    assert _rr._transitive_closure("a", diamond) == frozenset({"a", "b", "c", "d"})

    cyclic = {"a": ("b",), "b": ("a",)}
    assert _rr._transitive_closure("a", cyclic) == frozenset({"a", "b"})


def test_a_missing_executor_snapshot_skips_the_unit_and_its_dependents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A unit without an executor snapshot is skipped, and so are its dependents."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=True)
    lib_key = _plan_key_with_view(capture, "lib")
    outcomes = {
        key: dataclasses.replace(outcome, snapshot=None) if key == lib_key else outcome
        for key, outcome in capture.outcomes.items()
    }
    cache = UnitSemanticCache(tmp_path / "cold-cache")
    assert cache.enabled

    result = capture.run(cache=cache, outcomes=outcomes)

    assert not result
    assert cache.misses == 0


def test_a_dependency_without_a_canonical_unit_key_skips_the_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lookup dependency with no canonical unit key skips only that unit."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=True)
    main_key = _plan_key_with_view(capture, "main")
    lib_key = _plan_key_with_view(capture, "lib")
    assert capture.planner is not None
    planner = capture.planner
    mutated = dict(planner.lookup_dependencies)
    mutated[main_key] = (*mutated.get(main_key, ()), "GhostPlan")
    monkeypatch.setattr(planner, "lookup_dependencies", mutated)
    cache = UnitSemanticCache(tmp_path / "cold-cache")
    assert cache.enabled

    result = capture.run(cache=cache)

    assert set(result) == {lib_key}
    assert cache.misses == 1
    assert cache.saves == 1


def test_a_vanished_registry_entry_skips_the_unit_in_the_serving_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A registry entry that vanishes between proof and serving passes is skipped."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    registry = _VanishingRegistry(capture.registry, fail_on_call=3)
    cache = UnitSemanticCache(tmp_path / "cold-cache")
    assert cache.enabled

    result = capture.run(cache=cache, registry=registry)

    assert not result
    assert registry.calls == 3
    assert cache.misses == 0


def test_an_input_proof_construction_failure_skips_the_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ValueError from input proof construction skips the unit fail-closed."""

    def boom_input_proof(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise ValueError("boom")

    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    monkeypatch.setattr(_rr, "compute_unit_input_proof", boom_input_proof)
    cache = UnitSemanticCache(tmp_path / "cold-cache")
    assert cache.enabled

    result = capture.run(cache=cache)

    assert not result
    assert cache.misses == 0


# ---------------------------------------------------------------------------
# Revision reuse: miss-path derivation failures (_derive_on_miss)
# ---------------------------------------------------------------------------


def test_a_program_without_a_source_path_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A program with no source path derives no inventory."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=None),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_read == 0


def test_an_unreadable_source_file_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source file that cannot be re-read derives no inventory."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=tmp_path / "gone.s"),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_read == 0


def test_an_unhashable_source_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source whose snapshot cannot be computed derives no inventory."""

    def no_snapshot(path: Path | str, raw_bytes: bytes | None = None) -> SourceSnapshot | None:
        del path, raw_bytes
        return None

    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    monkeypatch.setattr(_rr, "source_snapshot", no_snapshot)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=source.path),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_read > 0
    assert stats.bytes_hashed == 0


def test_a_source_that_changed_between_reads_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A re-read whose hash differs from the executor snapshot derives nothing."""
    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    changed = _write_source(tmp_path / "other", "Other.s", _RAW_SOURCE_B)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=changed),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_hashed > 0


def test_an_undecodable_source_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A decode failure on the re-read derives no inventory."""

    def boom_decode(*args: object, **kwargs: object) -> str:
        del args, kwargs
        raise ValueError("boom")

    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    monkeypatch.setattr(_rr, "decode_source_bytes", boom_decode)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=source.path),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_hashed > 0


def test_a_derivation_failure_derives_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An exception from the derivation itself derives no inventory."""

    def boom_derivation(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise RuntimeError("boom")

    capture = _capture(tmp_path, monkeypatch, with_dependency=False)
    program = next(iter(capture.registry.values()))
    key, source, context, input_proof, _inv = _parts(tmp_path)
    monkeypatch.setattr(_rr, "declaration_revisions", boom_derivation)
    cache = UnitSemanticCache(tmp_path / "direct-cache")
    stats = LoadStatsTracker()

    result = _rr._derive_on_miss(
        cache=cache,
        proof_key=key,
        source=source,
        context=context,
        input_proof=input_proof,
        program=dataclasses.replace(program, source_path=source.path),
        stats=stats,
    )

    assert result is None
    assert stats.bytes_hashed > 0
