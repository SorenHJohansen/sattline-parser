"""Coverage tests for the defensive paths of ``project/access_cache.py`` and ``project/access_reuse.py``.

The sibling suites (``test_access_cache.py``, ``test_access_reuse.py``) exercise
the round trip, the reachable failure matrix, and the session wiring. This file
covers the remaining lines: constructor fallbacks, fail-closed guards that only
fire when a lower layer misbehaves, maintenance edge cases, and the
defense-in-depth checks that sit behind invariants the codecs already enforce.
Where a guard is unreachable through a fully valid object, the test says so in
its docstring and builds the invalid state deliberately, never by editing the
guard.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

import pytest

from sattline_parser._json_types import JsonObject
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    ResolvedAccess,
    SattLineProject,
)
from sattline_parser.project import access_cache as ac
from sattline_parser.project import access_reuse as ar
from sattline_parser.project._atomic import TEMP_SUFFIX, PrivateDirectory
from sattline_parser.project._store_envelope import HEADER_LENGTH_WIDTH
from sattline_parser.project.access_cache import AccessCache
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
    compute_access_gate_listing,
    encode_access_gate_listing,
)
from sattline_parser.project.access_records import (
    ACCESS_RECORD_SCHEMA_VERSION,
    AccessRecord,
    encode_access_record,
)
from sattline_parser.project.access_reuse import (
    AccessConsumeOutcome,
    AccessReuseStats,
    AccessReuseTracker,
    consume_access_cache,
    save_access_record_if_complete,
)
from sattline_parser.project.introspection import (
    AccessMode,
    AccessRole,
    ReferenceOrigin,
    SymbolKind,
)

from ._support import write_file

_SHA = "0123456789abcdef" * 4


# ---------------------------------------------------------------------------
# Synthetic listings, rows, and records (store side)
# ---------------------------------------------------------------------------


def _make_entry(view_key: str) -> UnitAccessGateEntry:
    return UnitAccessGateEntry(
        view_key=view_key,
        unit_key=view_key.upper(),
        name=view_key,
        mode="draft",
        source_path=f"/tmp/{view_key}.s",
        source_sha256=_SHA,
        sidecar_sha256=_SHA,
        file=f"{view_key}.s",
        library="libs",
        source_key=f"libs/{view_key}.s",
        stem=view_key,
        graphics_source=None,
        graphics_file=None,
        graphics_library=None,
        graphics_loaded=False,
        graphics_sha256=None,
    )


def _make_listing(*view_keys: str) -> AccessGateListing:
    ordered = sorted(view_keys)
    return AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=tuple(_make_entry(view_key) for view_key in ordered),
        identity_views=tuple((view_key, view_key) for view_key in ordered),
    )


def _row(
    *,
    text: str = "Speed",
    span: SourceSpan | None = None,
    target_key: str | None = "libs/Main.s/Speed",
    line: int = 3,
    column: int = 5,
) -> ResolvedAccess:
    if span is not None:
        line = span.line
        column = span.column
    return ResolvedAccess(
        owner="Main",
        program="Main",
        source="Main.s",
        file="Main.s",
        library="libs",
        module_path=(),
        kind=SymbolKind.VARIABLE,
        text=text,
        state=None,
        role=AccessRole.READ,
        mode=AccessMode.READ,
        line=line,
        column=column,
        length=5,
        span=span,
        target_key=target_key,
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )


def _alpha_rows() -> tuple[ResolvedAccess, ...]:
    return (
        _row(span=SourceSpan(start=10, end=15, line=3, column=5), text="Speed", target_key="libs/Main.s/Speed"),
        _row(span=SourceSpan(start=20, end=25, line=4, column=5), text="Temp", target_key="libs/Main.s/Temp"),
    )


def _make_record(listing: AccessGateListing) -> AccessRecord:
    accesses: dict[str, tuple[ResolvedAccess, ...]] = {}
    for entry in listing.units:
        accesses[entry.unit_key] = _alpha_rows() if entry.unit_key == "ALPHA" else ()
    return AccessRecord(listing=listing, accesses=accesses)


def _parts() -> tuple[AccessGateListing, AccessRecord]:
    listing = _make_listing("alpha", "beta")
    return listing, _make_record(listing)


# ---------------------------------------------------------------------------
# Direct store helpers
# ---------------------------------------------------------------------------


def _entry_name(cache: AccessCache, listing: AccessGateListing) -> str:
    return cache._entry_name(listing)


def _entry_path(cache: AccessCache, listing: AccessGateListing) -> Path:
    return cache.cache_dir / _entry_name(cache, listing)


def _read_key_bytes(cache: AccessCache) -> bytes:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        key = ac._ENVELOPE.read_key(directory)
        assert key is not None
        return key
    finally:
        directory.close()


def _write_raw(cache: AccessCache, name: str, data: bytes) -> None:
    directory = PrivateDirectory.open(cache.cache_dir, create=False)
    assert directory is not None
    try:
        directory.write_atomic(name, data)
    finally:
        directory.close()


def _entry_files(cache: AccessCache) -> list[Path]:
    return sorted(cache.cache_dir.glob(f"*{ac._ENTRY_SUFFIX}"))


def _fingerprint_uncached() -> str:
    """Run the code fingerprint walk without touching the lru cache."""
    return ac._code_fingerprint.__wrapped__()


# ---------------------------------------------------------------------------
# Code fingerprint walk: unreadable directories, bytecode, unreadable files
# ---------------------------------------------------------------------------


def _fake_package_root(tmp_path: Path) -> Path:
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "cached.pyc").write_bytes(b"bytecode")
    (root / "unreadable.py").write_text("VALUE = 2\n", encoding="utf-8")
    pycache = root / "__pycache__"
    pycache.mkdir()
    (pycache / "module.pyc").write_bytes(b"bytecode")
    sub = root / "sub"
    sub.mkdir()
    (sub / "inner.py").write_text("VALUE = 3\n", encoding="utf-8")
    return root


def test_the_code_fingerprint_skips_a_directory_that_cannot_be_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fake_package_root(tmp_path)
    monkeypatch.setattr(ac, "_PACKAGE_ROOT", root)
    real_scandir = os.scandir

    def _scandir_with_boom(path: str) -> object:
        if path == str(root / "sub"):
            raise OSError("synthetic scandir failure")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", _scandir_with_boom)

    fingerprint = _fingerprint_uncached()

    assert len(fingerprint) == 64
    int(fingerprint, 16)


def test_the_code_fingerprint_ignores_bytecode_and_pycache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _fake_package_root(tmp_path)
    monkeypatch.setattr(ac, "_PACKAGE_ROOT", root)

    before = _fingerprint_uncached()
    (root / "cached.pyc").write_bytes(b"changed bytecode")
    (root / "__pycache__" / "module.pyc").write_bytes(b"changed bytecode")
    after = _fingerprint_uncached()

    assert before == after


def test_the_code_fingerprint_skips_a_file_that_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _fake_package_root(tmp_path)
    monkeypatch.setattr(ac, "_PACKAGE_ROOT", root)

    def _open_with_boom(path: str, mode: str) -> BinaryIO:
        if path.endswith("unreadable.py"):
            raise OSError("synthetic read failure")
        return open(path, "rb")

    monkeypatch.setattr(ac, "open", _open_with_boom, raising=False)

    fingerprint = _fingerprint_uncached()

    assert len(fingerprint) == 64
    int(fingerprint, 16)


def test_the_code_fingerprint_skips_entries_that_are_neither_files_nor_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink_supported: None
) -> None:
    root = _fake_package_root(tmp_path)
    (root / "linked.py").symlink_to(root / "module.py")
    monkeypatch.setattr(ac, "_PACKAGE_ROOT", root)

    fingerprint = _fingerprint_uncached()

    assert len(fingerprint) == 64
    int(fingerprint, 16)


# ---------------------------------------------------------------------------
# Constructor fallbacks
# ---------------------------------------------------------------------------


def test_init_falls_back_to_the_unresolved_path_when_resolve_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    real_resolve = Path.resolve
    raised = False

    def _flaky_resolve(self: Path, strict: bool = False) -> Path:
        nonlocal raised
        if not raised and self == cache_dir:
            raised = True
            raise RuntimeError("synthetic resolve failure")
        return real_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", _flaky_resolve)

    cache = AccessCache(cache_dir)

    assert raised
    assert cache.enabled
    listing, record = _parts()
    assert cache.save(listing, record) is True
    assert cache.load(listing) == record


def test_init_disables_the_handle_when_the_cache_root_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _open_boom(cls: type[PrivateDirectory], path: Path, *, create: bool) -> PrivateDirectory | None:
        raise OSError("synthetic root open failure")

    monkeypatch.setattr(PrivateDirectory, "open", classmethod(_open_boom))

    cache = AccessCache(tmp_path / "cache")

    assert not cache.enabled


def test_init_closes_the_root_when_the_store_directory_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _child_refused(
        cls: type[PrivateDirectory], parent: PrivateDirectory, name: str, *, create: bool
    ) -> PrivateDirectory | None:
        return None

    monkeypatch.setattr(PrivateDirectory, "child", classmethod(_child_refused))

    cache = AccessCache(tmp_path / "cache")

    assert not cache.enabled
    assert (tmp_path / "cache").is_dir()
    assert not (tmp_path / "cache" / "accesses").exists()


def test_init_disables_the_handle_when_the_code_fingerprint_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fingerprint_boom() -> str:
        raise OSError("synthetic fingerprint failure")

    monkeypatch.setattr(ac, "_code_fingerprint", _fingerprint_boom)

    cache = AccessCache(tmp_path / "cache")

    assert not cache.enabled


# ---------------------------------------------------------------------------
# Ready-directory guards and revalidation refusal
# ---------------------------------------------------------------------------


def test_the_ready_directory_refuses_a_handle_that_is_not_enabled(tmp_path: Path) -> None:
    disabled = AccessCache(tmp_path / "disabled", enabled=False)
    assert disabled._ready_directory() is None

    closed = AccessCache(tmp_path / "closed")
    assert closed.enabled
    closed.close()
    assert closed._ready_directory() is None


def test_a_failed_revalidation_disables_the_handle_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing, record = _parts()
    loader = AccessCache(tmp_path / "load")
    saver = AccessCache(tmp_path / "save")
    pruner = AccessCache(tmp_path / "prune")
    assert loader.enabled and saver.enabled and pruner.enabled

    def _revalidate_refused(self: PrivateDirectory) -> bool:
        return False

    monkeypatch.setattr(PrivateDirectory, "revalidate", _revalidate_refused)

    assert loader.load(listing) is None
    assert loader.misses == 1
    assert not loader.enabled

    assert saver.save(listing, record) is False
    assert saver.saves == 0
    assert not saver.enabled

    pruner.prune()
    assert not pruner.enabled


# ---------------------------------------------------------------------------
# Fail-closed load and save guards
# ---------------------------------------------------------------------------


def test_load_treats_an_internal_cache_failure_as_a_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listing, _record = _parts()
    cache = AccessCache(tmp_path / "cache")

    def _load_boom(gate: AccessGateListing) -> AccessRecord | None:
        raise ValueError("synthetic load failure")

    monkeypatch.setattr(cache, "_load_validated", _load_boom)

    assert cache.load(listing) is None
    assert cache.misses == 1
    assert cache.hits == 0
    assert cache.corrupt_records == 0


def test_load_misses_when_the_payload_body_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True

    def _no_body(self: PrivateDirectory, name: str, offset: int) -> bytes | None:
        return None

    monkeypatch.setattr(PrivateDirectory, "read_from", _no_body)

    assert cache.load(listing) is None
    assert cache.misses == 1
    assert cache.corrupt_records == 0
    assert cache.stale_candidates == 0


def test_save_treats_an_internal_cache_failure_as_a_refused_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")

    def _save_boom(gate: AccessGateListing, candidate: AccessRecord) -> bool:
        raise RuntimeError("synthetic save failure")

    monkeypatch.setattr(cache, "_save_validated", _save_boom)

    assert cache.save(listing, record) is False
    assert cache.saves == 0


def test_save_fails_closed_when_the_hmac_key_cannot_be_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")

    def _no_key(directory: PrivateDirectory, *, create: bool = False) -> bytes | None:
        return None

    monkeypatch.setattr(cache, "_directory_key", _no_key)

    assert cache.save(listing, record) is False
    assert cache.saves == 0
    assert _entry_files(cache) == []


# ---------------------------------------------------------------------------
# Crafted corrupt entries: header signature, header shape, payload shape
# ---------------------------------------------------------------------------


def test_an_entry_signed_with_the_wrong_key_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    key_bytes = _read_key_bytes(cache)
    wrong_key = bytes(byte ^ 0xFF for byte in key_bytes)
    meta = cache._entry_meta(listing)
    body = ac.encode_body(encode_access_record(record))
    data = ac._ENVELOPE.encode_entry(meta, body, wrong_key)
    _write_raw(cache, _entry_name(cache, listing), data)

    assert cache.load(listing) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0
    assert cache.stale_candidates == 0


def test_a_correctly_signed_header_that_is_not_json_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    key_bytes = _read_key_bytes(cache)
    header = b"this header is not a json object"
    body = ac.encode_body(encode_access_record(record))
    header_signature = hmac.new(key_bytes, header, hashlib.sha256).hexdigest().encode("ascii")
    payload_signature = hmac.new(key_bytes, header + b"\n" + body, hashlib.sha256).hexdigest().encode("ascii")
    length_field = f"{len(header):0{HEADER_LENGTH_WIDTH}d}".encode("ascii")
    data = b"".join([ac._CACHE_MAGIC, header_signature, b"\n", payload_signature, b"\n", length_field, header, body])
    _write_raw(cache, _entry_name(cache, listing), data)

    assert cache.load(listing) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_signed_payload_that_is_not_canonical_json_counts_as_corrupt(tmp_path: Path) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    key_bytes = _read_key_bytes(cache)
    meta = cache._entry_meta(listing)
    data = ac._ENVELOPE.encode_entry(meta, b"this payload is not json", key_bytes)
    _write_raw(cache, _entry_name(cache, listing), data)

    assert cache.load(listing) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


@pytest.mark.parametrize("value", [True, "2", 2.0])
def test_a_payload_with_a_non_integer_schema_version_counts_as_corrupt(
    tmp_path: Path, value: bool | str | float
) -> None:
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    key_bytes = _read_key_bytes(cache)
    payload: JsonObject = {"schema_version": value}
    meta = cache._entry_meta(listing)
    data = ac._ENVELOPE.encode_entry(meta, ac.encode_body(payload), key_bytes)
    _write_raw(cache, _entry_name(cache, listing), data)

    assert cache.load(listing) is None
    assert cache.corrupt_records == 1
    assert cache.version_mismatches == 0


def test_a_decoded_record_whose_payload_keys_disagree_with_the_listing_counts_as_corrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover the payload key-set guard behind the AccessRecord invariant.

    The ``AccessRecord`` constructor refuses a payload whose keys differ from
    the listing unit keys, so this store-side guard only fires if a decoder
    ever returns an inconsistent record. The test lifts that constructor
    invariant deliberately to prove the guard, and restores it afterwards.
    """
    listing, record = _parts()
    cache = AccessCache(tmp_path / "cache")
    assert cache.save(listing, record) is True
    key_bytes = _read_key_bytes(cache)
    payload: JsonObject = {
        "schema_version": ACCESS_RECORD_SCHEMA_VERSION,
        "listing": encode_access_gate_listing(listing),
        "units": [],
    }
    meta = cache._entry_meta(listing)
    data = ac._ENVELOPE.encode_entry(meta, ac.encode_body(payload), key_bytes)
    _write_raw(cache, _entry_name(cache, listing), data)

    def _no_post_init(self: AccessRecord) -> None:
        pass

    monkeypatch.setattr(AccessRecord, "__post_init__", _no_post_init)

    assert cache.load(listing) is None
    assert cache.corrupt_records == 1
    assert cache.stale_candidates == 0
    assert cache.version_mismatches == 0


# ---------------------------------------------------------------------------
# Entry cap scheduling and maintenance edge cases
# ---------------------------------------------------------------------------


def test_save_runs_the_entry_cap_check_on_its_schedule(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    cache._max_entries = 1
    first = _make_listing("alpha")
    second = _make_listing("beta")
    # The cap-check interval is max(1, 1 // 8) == 1, so every save rechecks.
    # The first save finds one entry at the cap and takes the under-cap return.
    assert cache.save(first, _make_record(first)) is True
    oldest = time.time() - 1000.0
    os.utime(_entry_path(cache, first), (oldest, oldest))

    assert cache.save(second, _make_record(second)) is True

    assert _entry_files(cache) == [_entry_path(cache, second)]


def test_prune_swallows_an_internal_maintenance_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = AccessCache(tmp_path / "cache")

    def _prune_boom() -> None:
        raise OSError("synthetic prune failure")

    monkeypatch.setattr(cache, "_prune_locked", _prune_boom)

    cache.prune()

    assert cache.enabled


def test_prune_removes_only_abandoned_temporary_files(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    assert cache.enabled
    abandoned = cache.cache_dir / f"stale{TEMP_SUFFIX}"
    abandoned.write_bytes(b"partial write")
    old = time.time() - 7200.0
    os.utime(abandoned, (old, old))
    active = cache.cache_dir / f"active{TEMP_SUFFIX}"
    active.write_bytes(b"partial write")
    not_a_file = cache.cache_dir / f"directory{TEMP_SUFFIX}"
    not_a_file.mkdir()

    cache.prune()

    assert not abandoned.exists()
    assert active.is_file()
    assert not_a_file.is_dir()


def test_prune_removes_only_abandoned_foreign_identity_entries(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    assert cache.enabled
    # Short names can never start with the 65-character identity prefix.
    fresh = cache.cache_dir / f"foreign-fresh{ac._ENTRY_SUFFIX}"
    fresh.write_bytes(b"foreign entry")
    stale = cache.cache_dir / f"foreign-stale{ac._ENTRY_SUFFIX}"
    stale.write_bytes(b"foreign entry")
    old = time.time() - 7200.0
    os.utime(stale, (old, old))
    not_a_file = cache.cache_dir / f"foreign-directory{ac._ENTRY_SUFFIX}"
    not_a_file.mkdir()

    cache.prune()

    assert fresh.is_file()
    assert not stale.exists()
    assert not_a_file.is_dir()


def test_the_entry_cap_ignores_non_file_entries_and_an_empty_excess(tmp_path: Path) -> None:
    cache = AccessCache(tmp_path / "cache")
    cache._max_entries = 1
    listing, record = _parts()
    assert cache.save(listing, record) is True
    not_a_file = cache.cache_dir / f"not-an-entry{ac._ENTRY_SUFFIX}"
    not_a_file.mkdir()

    cache.prune()

    # Two names over a cap of one, but only one regular file: the non-file
    # entry is skipped and the excess computes to zero, so nothing is evicted.
    assert not_a_file.is_dir()
    assert _entry_path(cache, listing).is_file()


# ---------------------------------------------------------------------------
# Session-layer consumer and save guards (access_reuse.py)
# ---------------------------------------------------------------------------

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


def _derived_rows(project: SattLineProject) -> dict[str, tuple[ResolvedAccess, ...]]:
    index = project.index
    return {program.identity.key: index.accesses_for(program.name) for program in project.programs().values()}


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


def test_an_unmappable_payload_key_visited_first_rejects_before_any_row_check(tmp_path: Path) -> None:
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
    # GHOST stands first in the payload, so the unmappable key is refused
    # before any row metadata check runs.
    record = AccessRecord(listing=listing, accesses={"GHOST": (), **rows})
    cache = _StubCache(tmp_path / "cache", record)
    project = _load(root)
    try:
        outcome = consume_access_cache(project, project.index, cache)
    finally:
        cache.close()

    assert outcome == AccessConsumeOutcome(status="rejected")
    assert project.index.materialized_unit_accesses == {}
    assert project.index.access_derivations == 0


def test_a_payload_key_missing_from_the_record_listing_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover the listing-membership guard behind the AccessRecord invariant.

    The ``AccessRecord`` constructor refuses a payload whose keys differ from
    the listing unit keys, so this consumer-side guard only fires on an
    inconsistent record. The test lifts that constructor invariant
    deliberately to prove the guard, and restores it afterwards.
    """
    root = _write_two_unit_project(tmp_path / "libs")
    donor = _load(root)
    rows = _derived_rows(donor)
    full_listing = compute_access_gate_listing(donor)
    assert full_listing is not None
    main_entry = next(entry for entry in full_listing.units if entry.unit_key == "MAIN")
    partial_listing = AccessGateListing(
        schema_version=full_listing.schema_version,
        units=(main_entry,),
        identity_views=(),
    )

    def _no_post_init(self: AccessRecord) -> None:
        pass

    monkeypatch.setattr(AccessRecord, "__post_init__", _no_post_init)
    record = AccessRecord(listing=partial_listing, accesses={"MAIN": rows["MAIN"], "LIB": rows["LIB"]})

    plan = ar._plan_attaches(donor.index, record)

    assert plan is None


def test_an_empty_payload_attaches_nothing_and_counts_a_hit(tmp_path: Path) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)
    empty_listing = AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=(),
        identity_views=(),
    )
    record = AccessRecord(listing=empty_listing, accesses={})
    cache = _StubCache(tmp_path / "cache", record)
    try:
        outcome = consume_access_cache(project, project.index, cache, listing=empty_listing)
    finally:
        cache.close()

    assert outcome == AccessConsumeOutcome(status="hit", attached_units=0)
    assert project.index.materialized_unit_accesses == {}


def test_the_opportunistic_save_treats_a_store_failure_as_a_refused_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _write_two_unit_project(tmp_path / "libs")
    project = _load(root)
    _ = project.index.accesses
    listing = compute_access_gate_listing(project)
    assert listing is not None
    cache = AccessCache(tmp_path / "cache")

    def _save_boom(gate: AccessGateListing, candidate: AccessRecord) -> bool:
        raise ValueError("synthetic store failure")

    monkeypatch.setattr(cache, "save", _save_boom)

    assert save_access_record_if_complete(project, project.index, cache, listing=listing) is False
    assert cache.saves == 0


def test_a_bypass_outcome_leaves_the_reuse_tracker_untouched(tmp_path: Path) -> None:
    project = _load(_write_two_unit_project(tmp_path / "libs"))
    tracker = AccessReuseTracker(project.index)

    tracker.record_consume(AccessConsumeOutcome(status="bypass"))

    assert tracker.stats() == AccessReuseStats()


def test_a_graphics_row_whose_metadata_matches_the_listing_passes_the_cross_check(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _main_source())
    write_file(root, "Main.g", _GFX)
    donor = _load(root)
    assert donor.get("Main").graphics is not None
    listing = compute_access_gate_listing(donor)
    assert listing is not None
    entry = listing.units[0]
    assert entry.graphics_loaded
    assert entry.graphics_source is not None
    assert entry.graphics_file is not None
    assert entry.graphics_library is not None
    rows = _derived_rows(donor)
    base_rows = rows["MAIN"]
    assert base_rows
    graphics_row = replace(
        base_rows[0],
        program=entry.name,
        source=entry.graphics_source,
        file=entry.graphics_file,
        library=entry.graphics_library,
        origin=ReferenceOrigin.GRAPHICS,
    )
    record = AccessRecord(listing=listing, accesses={"MAIN": (graphics_row, *base_rows)})

    plan = ar._plan_attaches(donor.index, record)

    internal_key = donor.index.internal_unit_key("MAIN")
    assert internal_key is not None
    assert plan is not None
    assert plan[internal_key] == (graphics_row, *base_rows)
