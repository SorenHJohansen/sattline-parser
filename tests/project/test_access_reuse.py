"""Tests for the session-layer resolved-access cache reuse (``project/access_reuse.py``).

Covers the consumer (warm hit attach, all-or-nothing rejection, fail-closed
bypasses), the opportunistic save (only when every unit is materialized,
laziness preserved), the session wiring (borrowed handles stay open, owned
``cache_dir`` handles open-use-close per operation, descriptor stability),
the negative matrix (graphics edit, case-only rename, unrelated unit edit,
tampered entry, schema version bump, ``from_programs`` bypass), and a
fresh-process proof that a warm interpreter serves byte-identical rows with
zero access derivations.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    ReferenceOrigin,
    ResolvedAccess,
    SattLineProject,
)
from sattline_parser.project import access_cache as ac
from sattline_parser.project import access_reuse as ar
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.access_cache import AccessCache
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
    compute_access_gate_listing,
)
from sattline_parser.project.access_records import AccessRecord, encode_access_record
from sattline_parser.project.access_reuse import (
    AccessConsumeOutcome,
    AccessReuseStats,
    consume_access_cache,
    consume_with_owned_cache,
    save_access_record_if_complete,
    save_with_owned_cache,
)
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.query_session import ProjectQuerySession
from sattline_parser.project.session import ProjectSession

from ._support import write_file

_TEST_DIR = Path(__file__).resolve().parent
_SRC = _TEST_DIR.parents[1] / "src"

_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: {name}"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
)
_FOOTER = "ENDDEF (*BasePicture*);\n"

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

_GFX_EDITED = _GFX.replace("-2.40000E-01", "-2.50000E-01")

_SHA = "0123456789abcdef" * 4


def _source(name: str, *, locals_: str = "", code: str = "") -> str:
    local_block = f"LOCALVARIABLES\n{locals_}" if locals_ else ""
    code_block = f"ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n{code}" if code else ""
    return (
        _HEADER.format(name=name)
        + "\n"
        + local_block
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + code_block
        + _FOOTER
    )


def _main_source() -> str:
    return _source("Main", locals_="   MainValue: integer := 0;\n", code="      MainValue = Abs(MainValue);\n")


def _lib_source() -> str:
    return _source("Lib", locals_="   LibValue: integer := 0;\n", code="      LibValue = Abs(LibValue);\n")


def _write_two_unit_project(root: Path) -> Path:
    write_file(root, "Main.s", _main_source())
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _lib_source())
    return root


def _load(root: Path) -> SattLineProject:
    return SattLineProject.load([root], mode=LoadMode.DRAFT, targets=("Main",), validate=LoadValidation.NONE)


def _from_programs_project() -> SattLineProject:
    return SattLineProject.from_programs(
        {
            "Lib": SattLineProgram(name="Lib", code=parse_source_text(_lib_source(), log_failures=False)),
            "Main": SattLineProgram(
                name="Main",
                code=parse_source_text(_main_source(), log_failures=False),
                dependencies=("Lib",),
            ),
        }
    )


_TWO_UNIT_QUERIES: tuple[dict[str, object], ...] = (
    {"what": "accesses"},
    {"what": "accesses", "target": "Main"},
    {"what": "accesses", "target": "Lib"},
)
_ONE_UNIT_QUERIES: tuple[dict[str, object], ...] = (
    {"what": "accesses"},
    {"what": "accesses", "target": "Main"},
)


def _query_rows(session: ProjectQuerySession, queries: tuple[dict[str, object], ...]) -> tuple[str, ...]:
    """The canonical JSON of every query's rows, in order."""
    return tuple(json.dumps(session.query(query), sort_keys=True, separators=(",", ":")) for query in queries)


def _synthetic_entry(view_key: str, unit_key: str) -> UnitAccessGateEntry:
    return UnitAccessGateEntry(
        view_key=view_key,
        unit_key=unit_key,
        name=view_key,
        mode="draft",
        source_path=f"/tmp/{view_key}.s",
        source_sha256=_SHA,
        sidecar_sha256=_SHA,
        file=f"{view_key}.s",
        library=None,
        source_key=f"{view_key}.s",
        stem=view_key,
        graphics_source=None,
        graphics_file=None,
        graphics_library=None,
        graphics_loaded=False,
        graphics_sha256=None,
    )


class _StubCache(AccessCache):
    """A handle whose load returns one crafted record, bypassing the store."""

    def __init__(self, cache_dir: Path, record: AccessRecord | None) -> None:
        super().__init__(cache_dir)
        self._crafted = record

    def load(self, listing: AccessGateListing) -> AccessRecord | None:
        return self._crafted


def _derived_rows(project: SattLineProject) -> dict[str, tuple[ResolvedAccess, ...]]:
    """Every unit's derived access tuple, keyed by canonical unit key."""
    index = project.index
    return {program.identity.key: index.accesses_for(program.name) for program in project.programs().values()}


# ---------------------------------------------------------------------------
# Fresh-process proof
# ---------------------------------------------------------------------------

_FRESH_PROCESS_SCRIPT = """
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project.access_cache import AccessCache
from sattline_parser.project.access_gate import compute_access_gate_listing
from sattline_parser.project.query_session import ProjectQuerySession

root = Path(sys.argv[2])
cache_dir = Path(sys.argv[3])
mode = sys.argv[4]

project = SattLineProject.load([root], mode=LoadMode.DRAFT, targets=("Main",), validate=LoadValidation.NONE)
if mode == "cache":
    session = ProjectQuerySession(project, access_cache_dir=cache_dir)
else:
    session = ProjectQuerySession(project)

queries = (
    {"what": "accesses"},
    {"what": "accesses", "target": "Main"},
    {"what": "accesses", "target": "Lib"},
)
for query in queries:
    rows = session.query(query)
    print("ROW " + json.dumps(rows, sort_keys=True, separators=(",", ":")))

stats = session.access_reuse_stats
print(
    "STATS hits={0} misses={1} saves={2} attached={3} rejected={4} derivations={5}".format(
        stats.hits,
        stats.misses,
        stats.saves,
        stats.attached_units,
        stats.rejected_candidates,
        stats.derivations,
    )
)
print("INDEX derivations={0}".format(project.index.access_derivations))

if mode == "cache":
    listing = compute_access_gate_listing(project)
    assert listing is not None
    store = AccessCache(cache_dir)
    try:
        record = store.load(listing)
        verdict = "hit" if record is not None else "miss"
        print("STORE {0} hits={1} misses={2}".format(verdict, store.hits, store.misses))
    finally:
        store.close()
"""


def _run_fresh_process(root: Path, cache_dir: Path, mode: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS_SCRIPT, str(_SRC), str(root), str(cache_dir), mode],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _parse_process_output(
    result: subprocess.CompletedProcess[str],
) -> tuple[list[str], dict[str, int], int, str | None]:
    rows: list[str] = []
    stats: dict[str, int] = {}
    index_derivations = -1
    store: str | None = None
    for line in result.stdout.splitlines():
        if line.startswith("ROW "):
            rows.append(line[len("ROW ") :])
        elif line.startswith("STATS "):
            for part in line[len("STATS ") :].split():
                key, value = part.split("=")
                stats[key] = int(value)
        elif line.startswith("INDEX derivations="):
            index_derivations = int(line[len("INDEX derivations=") :])
        elif line.startswith("STORE "):
            store = line
    return rows, stats, index_derivations, store


def test_a_fresh_process_reuses_the_saved_record_byte_identical(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache_dir = tmp_path / "cache"

    first = _run_fresh_process(root, cache_dir, "cache")
    assert first.returncode == 0, first.stderr
    first_rows, first_stats, first_index_derivations, first_store = _parse_process_output(first)
    assert len(first_rows) == 3
    assert first_stats["hits"] == 0
    assert first_stats["misses"] == 1
    assert first_stats["saves"] == 1
    assert first_stats["derivations"] > 0
    assert first_index_derivations > 0
    assert first_store is not None and first_store.startswith("STORE hit")

    second = _run_fresh_process(root, cache_dir, "cache")
    assert second.returncode == 0, second.stderr
    second_rows, second_stats, second_index_derivations, second_store = _parse_process_output(second)
    assert second_rows == first_rows
    assert second_stats == {
        "hits": 1,
        "misses": 0,
        "saves": 0,
        "attached": 2,
        "rejected": 0,
        "derivations": 0,
    }
    assert second_index_derivations == 0
    assert second_store is not None and second_store.startswith("STORE hit")

    control = _run_fresh_process(root, cache_dir, "off")
    assert control.returncode == 0, control.stderr
    control_rows, control_stats, _control_index_derivations, control_store = _parse_process_output(control)
    assert control_rows == first_rows
    assert control_stats == {
        "hits": 0,
        "misses": 0,
        "saves": 0,
        "attached": 0,
        "rejected": 0,
        "derivations": first_stats["derivations"],
    }
    assert control_store is None


# ---------------------------------------------------------------------------
# Session wiring: warm hit, borrowed handles, owned handles
# ---------------------------------------------------------------------------


def test_a_warm_session_attaches_before_any_query_and_derives_nothing(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache_dir = tmp_path / "cache"

    cold = ProjectQuerySession(_load(root), access_cache_dir=cache_dir)
    cold_rows = _query_rows(cold, _TWO_UNIT_QUERIES)
    assert cold.access_reuse_stats == AccessReuseStats(misses=1, saves=1, derivations=2)

    warm_project = _load(root)
    warm = ProjectQuerySession(warm_project, access_cache_dir=cache_dir)
    # The hit attached every unit at open, before any query ran.
    assert warm.access_reuse_stats == AccessReuseStats(hits=1, attached_units=2)
    assert set(warm_project.index.materialized_unit_accesses) == {"MAIN", "LIB"}
    assert warm_project.index.access_derivations == 0

    assert _query_rows(warm, _TWO_UNIT_QUERIES) == cold_rows
    assert warm.access_reuse_stats == AccessReuseStats(hits=1, attached_units=2, derivations=0)
    assert warm_project.index.access_derivations == 0


def test_an_injected_handle_is_borrowed_and_never_closed(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        rows = _query_rows(first, _TWO_UNIT_QUERIES)
        assert first.access_reuse_stats == AccessReuseStats(misses=1, saves=1, derivations=2)
        assert cache.misses == 1
        assert cache.saves == 1
        # The session never closed the borrowed handle.
        assert cache.enabled

        listing = compute_access_gate_listing(first.project)
        assert listing is not None
        assert cache.load(listing) is not None
        assert cache.hits == 1

        second = ProjectQuerySession(_load(root), access_cache=cache)
        assert second.access_reuse_stats == AccessReuseStats(hits=1, attached_units=2)
        assert _query_rows(second, _TWO_UNIT_QUERIES) == rows
        assert cache.enabled
    finally:
        cache.close()


def test_the_base_session_exposes_zero_counters_without_a_cache(tmp_path: Path) -> None:
    session = ProjectSession(_load(_write_two_unit_project(tmp_path / "libs")))
    assert session.access_reuse_stats == AccessReuseStats()


def test_passing_both_a_handle_and_a_directory_is_refused(tmp_path: Path) -> None:
    project = _load(_write_two_unit_project(tmp_path / "libs"))
    cache = AccessCache(tmp_path / "cache")
    try:
        with pytest.raises(ValueError, match="not both"):
            ProjectQuerySession(project, access_cache=cache, access_cache_dir=tmp_path / "cache")
    finally:
        cache.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="requires /proc/self/fd")
def test_descriptor_count_is_stable_across_owned_handle_cycles(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")

    def _cycle(cache_dir: Path) -> None:
        session = ProjectQuerySession(_load(root), access_cache_dir=cache_dir)
        session.query({"what": "accesses"})

    _cycle(tmp_path / "warmup")
    baseline = len(os.listdir("/proc/self/fd"))
    for index in range(5):
        _cycle(tmp_path / f"cache{index}")
    assert len(os.listdir("/proc/self/fd")) == baseline


# ---------------------------------------------------------------------------
# Negative matrix
# ---------------------------------------------------------------------------


def test_a_graphics_companion_edit_misses_and_rows_match_the_control(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _main_source())
    write_file(root, "Main.g", _GFX)
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        assert first.project.get("Main").graphics is not None
        _query_rows(first, _ONE_UNIT_QUERIES)
        assert first.access_reuse_stats.saves == 1
        before = compute_access_gate_listing(first.project)
        assert before is not None and before.units[0].graphics_loaded

        write_file(root, "Main.g", _GFX_EDITED)
        edited_project = _load(root)
        assert edited_project.get("Main").graphics is not None
        after = compute_access_gate_listing(edited_project)
        assert after is not None
        assert before.digest != after.digest

        second = ProjectQuerySession(edited_project, access_cache=cache)
        assert second.access_reuse_stats.hits == 0
        assert second.access_reuse_stats.misses == 1

        control = ProjectQuerySession(_load(root))
        assert _query_rows(second, _ONE_UNIT_QUERIES) == _query_rows(control, _ONE_UNIT_QUERIES)
    finally:
        cache.close()


def test_a_case_only_source_rename_with_identical_content_misses(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _main_source())
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        _query_rows(first, _ONE_UNIT_QUERIES)
        assert first.access_reuse_stats.saves == 1
        before = compute_access_gate_listing(first.project)
        assert before is not None

        (root / "Main.s").rename(root / "MAIN.s")
        renamed_project = _load(root)
        after = compute_access_gate_listing(renamed_project)
        assert after is not None
        assert before.digest != after.digest
        assert before.units[0].source_sha256 == after.units[0].source_sha256

        second = ProjectQuerySession(renamed_project, access_cache=cache)
        assert second.access_reuse_stats.hits == 0
        assert second.access_reuse_stats.misses == 1

        control = ProjectQuerySession(_load(root))
        assert _query_rows(second, _ONE_UNIT_QUERIES) == _query_rows(control, _ONE_UNIT_QUERIES)
    finally:
        cache.close()


def test_an_unrelated_unit_edit_misses_coarsely(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        _query_rows(first, _TWO_UNIT_QUERIES)
        assert first.access_reuse_stats.saves == 1

        # Only Lib changes; Main stays byte-identical, and the miss is coarse.
        write_file(
            root,
            "Lib.s",
            _source(
                "Lib",
                locals_="   LibValue: integer := 0;\n   ExtraValue: real := 0.0;\n",
                code="      LibValue = Abs(LibValue);\n",
            ),
        )
        second = ProjectQuerySession(_load(root), access_cache=cache)
        assert second.access_reuse_stats.hits == 0
        assert second.access_reuse_stats.misses == 1

        control = ProjectQuerySession(_load(root))
        assert _query_rows(second, _TWO_UNIT_QUERIES) == _query_rows(control, _TWO_UNIT_QUERIES)
    finally:
        cache.close()


def test_a_tampered_entry_counts_corrupt_and_misses(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        _query_rows(first, _TWO_UNIT_QUERIES)
        assert cache.saves == 1

        listing = compute_access_gate_listing(first.project)
        assert listing is not None
        entry = cache.cache_dir / cache._entry_name(listing)
        raw = bytearray(entry.read_bytes())
        raw[-1] ^= 0xFF
        entry.write_bytes(bytes(raw))

        second = ProjectQuerySession(_load(root), access_cache=cache)
        assert second.access_reuse_stats.hits == 0
        assert second.access_reuse_stats.misses == 1
        assert cache.corrupt_records == 1
        assert cache.version_mismatches == 0
    finally:
        cache.close()


def _read_key_bytes(cache: AccessCache) -> bytes:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        key = ac._ENVELOPE.read_key(directory)
        assert key is not None
        return key
    finally:
        directory.close()


def _rewrite_entry(
    cache: AccessCache,
    listing: AccessGateListing,
    record: AccessRecord,
    meta_mutate: Callable[[dict[str, object]], None],
) -> None:
    """Rewrite one entry re-signed with a deliberately mutated header."""
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(listing)
    meta_mutate(meta)
    body = ac.encode_body(encode_access_record(record))
    data = ac._ENVELOPE.encode_entry(meta, body, key_bytes)
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        directory.write_atomic(cache._entry_name(listing), data)
    finally:
        directory.close()


def test_a_schema_version_bump_counts_a_version_mismatch(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache = AccessCache(tmp_path / "cache")
    try:
        first = ProjectQuerySession(_load(root), access_cache=cache)
        _query_rows(first, _TWO_UNIT_QUERIES)
        listing = compute_access_gate_listing(first.project)
        assert listing is not None
        record = cache.load(listing)
        assert record is not None

        def _bump(meta: dict[str, object]) -> None:
            meta["cache_version"] = ac.ACCESS_CACHE_VERSION + 1

        _rewrite_entry(cache, listing, record, _bump)

        second = ProjectQuerySession(_load(root), access_cache=cache)
        assert second.access_reuse_stats.hits == 0
        assert second.access_reuse_stats.misses == 1
        assert cache.version_mismatches == 1
        assert cache.corrupt_records == 0
    finally:
        cache.close()


def test_a_from_programs_project_bypasses_with_zero_counters(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    session = ProjectQuerySession(_from_programs_project(), access_cache_dir=cache_dir)
    rows = _query_rows(session, _TWO_UNIT_QUERIES)
    assert session.access_reuse_stats == AccessReuseStats(derivations=2)
    # The bypass touched nothing: no cache directory was ever created.
    assert not cache_dir.exists()

    cache = AccessCache(tmp_path / "other")
    try:
        injected = ProjectQuerySession(_from_programs_project(), access_cache=cache)
        assert _query_rows(injected, _TWO_UNIT_QUERIES) == rows
        assert injected.access_reuse_stats == AccessReuseStats(derivations=2)
        assert cache.hits == 0
        assert cache.misses == 0
        assert cache.saves == 0
        # A direct save also fails closed on a project without snapshots.
        assert save_access_record_if_complete(injected.project, injected.index, cache) is False
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Consumer unit tests
# ---------------------------------------------------------------------------


def test_an_unmappable_canonical_key_rejects_the_whole_candidate(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    rows = _derived_rows(donor)
    listing = AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=(
            _synthetic_entry("alpha", "LIB"),
            _synthetic_entry("beta", "MAIN"),
            _synthetic_entry("gamma", "GHOST"),
        ),
        identity_views=(("GHOST", "gamma"), ("LIB", "alpha"), ("MAIN", "beta")),
    )
    record = AccessRecord(listing=listing, accesses={**rows, "GHOST": ()})
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}
    assert project.index.access_derivations == 0


def test_an_owner_mismatch_rejects_the_whole_candidate_with_nothing_attached(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    rows = _derived_rows(donor)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    wrong_owner = replace(rows["MAIN"][0], owner="LIB")
    record = AccessRecord(listing=listing, accesses={"LIB": rows["LIB"], "MAIN": (wrong_owner,)})
    cache = AccessCache(tmp_path / "cache")
    try:
        # The store accepts the crafted record; only the consumer's attach
        # guards refuse it.
        assert cache.save(listing, record) is True
        project = _load(root)
        outcome = consume_access_cache(project, project.index, cache)
        assert outcome == AccessConsumeOutcome(status="rejected")
        assert project.index.materialized_unit_accesses == {}
        assert project.index.access_derivations == 0
        assert cache.hits == 1
    finally:
        cache.close()


def test_a_rejected_candidate_is_counted_and_self_heals(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    rows = _derived_rows(donor)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    record = AccessRecord(
        listing=listing,
        accesses={"LIB": rows["LIB"], "MAIN": (replace(rows["MAIN"][0], owner="LIB"),)},
    )
    cache = AccessCache(tmp_path / "cache")
    try:
        assert cache.save(listing, record) is True

        session = ProjectQuerySession(_load(root), access_cache=cache)
        stats = session.access_reuse_stats
        assert stats.rejected_candidates == 1
        assert stats.hits == 0
        assert session.project.index.materialized_unit_accesses == {}

        _query_rows(session, _TWO_UNIT_QUERIES)
        healed = session.access_reuse_stats
        assert healed.rejected_candidates == 1
        assert healed.saves == 1
        stored = cache.load(listing)
        assert stored is not None
        assert stored.accesses["MAIN"] == session.project.index.accesses_for("Main")
    finally:
        cache.close()


def test_an_attach_refusal_rejects_the_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    record = AccessRecord(listing=listing, accesses=_derived_rows(donor))
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)

    def _refuse(attaches: Mapping[str, tuple[ResolvedAccess, ...]]) -> bool:
        return False

    monkeypatch.setattr(project.index, "attach_unit_accesses_many", _refuse)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}


def test_an_attach_exception_rejects_the_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    record = AccessRecord(listing=listing, accesses=_derived_rows(donor))
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)

    def _explode(attaches: Mapping[str, tuple[ResolvedAccess, ...]]) -> bool:
        raise RuntimeError("attach exploded")

    monkeypatch.setattr(project.index, "attach_unit_accesses_many", _explode)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}


def test_a_proof_computation_exception_bypasses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)

    def _explode(project: SattLineProject) -> AccessGateListing | None:
        raise ValueError("proof exploded")

    monkeypatch.setattr(ar, "compute_access_gate_listing", _explode)
    cache = AccessCache(tmp_path / "cache")
    try:
        assert consume_access_cache(project, project.index, cache) == AccessConsumeOutcome(status="bypass")
        assert save_access_record_if_complete(project, project.index, cache) is False
    finally:
        cache.close()
    cache_dir = tmp_path / "owned"
    assert consume_with_owned_cache(project, project.index, cache_dir) == AccessConsumeOutcome(status="bypass")
    assert not cache_dir.exists()


def test_the_consumer_and_save_check_derive_nothing(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)
    cache = AccessCache(tmp_path / "cache")
    try:
        outcome = consume_access_cache(project, project.index, cache)
        assert outcome == AccessConsumeOutcome(status="miss")
        assert project.index.access_derivations == 0
        assert project.index.materialized_unit_accesses == {}

        # The save check never derives to complete the set either.
        assert save_access_record_if_complete(project, project.index, cache) is False
        assert project.index.access_derivations == 0
        assert cache.saves == 0
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Opportunistic save
# ---------------------------------------------------------------------------


def test_the_opportunistic_save_waits_for_every_unit(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    cache = AccessCache(tmp_path / "cache")
    try:
        session = ProjectQuerySession(_load(root), access_cache=cache)
        assert session.access_reuse_stats.misses == 1

        # A per-unit query derives only that unit; no save happens yet.
        session.query({"what": "accesses", "target": "Main"})
        assert set(session.project.index.materialized_unit_accesses) == {"MAIN"}
        assert cache.saves == 0
        assert session.access_reuse_stats.saves == 0

        # The project-wide query derives the rest; the save now completes.
        session.query({"what": "accesses"})
        assert cache.saves == 1
        stats = session.access_reuse_stats
        assert stats.saves == 1
        assert stats.derivations == 2

        listing = compute_access_gate_listing(session.project)
        assert listing is not None
        record = cache.load(listing)
        assert record is not None
        assert set(record.accesses) == {"MAIN", "LIB"}

        # Once saved the check disarms: further queries store nothing.
        session.query({"what": "accesses"})
        assert cache.saves == 1
    finally:
        cache.close()


def test_the_save_fails_closed_when_a_canonical_key_is_unmappable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)
    _ = project.index.accesses
    cache = AccessCache(tmp_path / "cache")

    def _unmappable(canonical_key: str) -> str | None:
        return None

    monkeypatch.setattr(project.index, "internal_unit_key", _unmappable)
    try:
        assert save_access_record_if_complete(project, project.index, cache) is False
        assert cache.saves == 0
    finally:
        cache.close()


def test_the_save_fails_closed_when_the_listing_key_set_disagrees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)
    _ = project.index.accesses
    listing = compute_access_gate_listing(project)
    assert listing is not None
    ghost = AccessGateListing(
        schema_version=listing.schema_version,
        units=(*listing.units, _synthetic_entry("zzz", "GHOST")),
        identity_views=tuple(sorted((*listing.identity_views, ("GHOST", "zzz")))),
    )

    def _ghost_listing(project: SattLineProject) -> AccessGateListing:
        return ghost

    monkeypatch.setattr(ar, "compute_access_gate_listing", _ghost_listing)
    cache = AccessCache(tmp_path / "cache")
    try:
        assert save_access_record_if_complete(project, project.index, cache) is False
        assert cache.saves == 0
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Review findings: metadata cross-check, batch attach, save probe, load guard
# ---------------------------------------------------------------------------


def test_a_row_with_mismatched_display_metadata_rejects_the_candidate(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    rows = _derived_rows(donor)
    key = next(k for k, v in rows.items() if v)
    tampered = tuple(replace(row, file="wrong.s") for row in rows[key])
    record = AccessRecord(listing=listing, accesses={**rows, key: tampered})
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}


def test_a_graphics_row_on_a_unit_without_graphics_rejects_the_candidate(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    rows = _derived_rows(donor)
    key = next(k for k, v in rows.items() if v)
    graphics_row = replace(rows[key][0], origin=ReferenceOrigin.GRAPHICS)
    record = AccessRecord(listing=listing, accesses={**rows, key: (graphics_row, *rows[key][1:])})
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}


def test_a_candidate_with_one_bad_owner_attaches_nothing(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    rows = _derived_rows(donor)
    keys = [k for k, v in rows.items() if v]
    assert keys
    source_key = keys[0]
    other_key = next(k for k in rows if k != source_key)
    entries = {entry.unit_key: entry for entry in listing.units}
    source_internal = donor.index.internal_unit_key(source_key)
    assert source_internal is not None
    entry = entries[other_key]
    bad_row = replace(
        rows[source_key][0],
        owner=source_internal,
        program=entry.name,
        source=entry.source_key,
        file=entry.file,
        library=entry.library,
    )
    record = AccessRecord(listing=listing, accesses={**rows, other_key: (bad_row,)})
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}


def test_save_with_owned_cache_bypasses_without_creating_directories(tmp_path: Path) -> None:
    project = _from_programs_project()
    cache_dir = tmp_path / "cache"
    assert save_with_owned_cache(project, project.index, cache_dir) is False
    assert not cache_dir.exists()


def test_a_store_load_exception_is_a_miss(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)

    class _ExplodingCache(_StubCache):
        def load(self, listing: AccessGateListing) -> AccessRecord | None:
            raise KeyError("boom")

    cache = _ExplodingCache(tmp_path / "cache", None)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()
    assert outcome == AccessConsumeOutcome(status="miss")
    assert project.index.materialized_unit_accesses == {}
