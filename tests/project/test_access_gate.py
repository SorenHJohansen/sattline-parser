"""Tests for the project-level exact content gate listing.

These tests cover the strict JSON codec (round-trip, unknown and missing
keys, bad digests, non-canonical unit ordering, duplicate view keys), the
post-load computor on real loaded projects, and the fail-closed bypass cases:
projects without recorded source snapshots, a missing body snapshot, and a
loaded graphics companion whose fold-based pairing is ambiguous. They also
prove that a case-only source rename changes the listed metadata while the
content digests stay equal, that the listing digest is stable across two
identical loads, and that the sidecar fingerprint joins the listing.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
)
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
    compute_access_gate_listing,
    decode_access_gate_listing,
    encode_access_gate_listing,
)
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.snapshot_keys import compute_sidecar_fingerprint
from sattline_parser.project.source_proof import SourceSnapshot, source_snapshot

from ._support import write_file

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

_SHA = "0123456789abcdef" * 4

_NULLABLE_KEYS = ("library", "graphics_source", "graphics_file", "graphics_library", "graphics_sha256")


def _source(name: str, body: str = "") -> str:
    return _HEADER.format(name=name) + body + _FOOTER


def _load(root: Path, targets: tuple[str, ...] = ("Main",)) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=targets,
        validate=LoadValidation.NONE,
    )


class _ExactSpellingSnapshots(Mapping[Path, SourceSnapshot]):
    """Recorded snapshots keyed by exact path spelling.

    ``WindowsPath`` compares and hashes case-insensitively, so a plain dict
    collapses two recorded spellings that differ only by case into one entry,
    and a case-insensitive filesystem cannot hold them as two files either.
    Keying by the exact path string keeps every recorded spelling distinct for
    the gate's fold scan on every platform, which is the state a
    case-sensitive filesystem records.
    """

    def __init__(self, entries: Iterable[tuple[Path, SourceSnapshot]]) -> None:
        self._by_spelling: dict[str, tuple[Path, SourceSnapshot]] = {
            str(path): (path, snapshot) for path, snapshot in entries
        }

    def __getitem__(self, path: Path) -> SourceSnapshot:
        return self._by_spelling[str(path)][1]

    def __iter__(self) -> Iterator[Path]:
        return (path for path, _snapshot in self._by_spelling.values())

    def __len__(self) -> int:
        return len(self._by_spelling)


def _write_project(root: Path) -> Path:
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    write_file(root, "Lib.s", _source("Lib"))
    return root


def _as_object(value: JsonValue) -> JsonObject:
    if not isinstance(value, dict):
        raise AssertionError(f"expected an object, got {type(value).__name__}")
    return value


def _as_array(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise AssertionError(f"expected an array, got {type(value).__name__}")
    return value


def _unit_payload(payload: JsonObject, index: int = 0) -> JsonObject:
    return _as_object(_as_array(payload["units"])[index])


def _make_entry(
    view_key: str,
    *,
    graphics_loaded: bool = False,
    library: str | None = "libs",
) -> UnitAccessGateEntry:
    return UnitAccessGateEntry(
        view_key=view_key,
        unit_key=view_key.upper(),
        name=view_key,
        mode="draft",
        source_path=f"/tmp/{view_key}.s",
        source_sha256=_SHA,
        sidecar_sha256=_SHA,
        file=f"{view_key}.s",
        library=library,
        source_key=f"{library}/{view_key}.s" if library else f"{view_key}.s",
        stem=view_key,
        graphics_source=f"{library}/g.g" if graphics_loaded else None,
        graphics_file="g.g" if graphics_loaded else None,
        graphics_library=library if graphics_loaded else None,
        graphics_loaded=graphics_loaded,
        graphics_sha256=_SHA if graphics_loaded else None,
    )


def _make_listing() -> AccessGateListing:
    return AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=(
            _make_entry("alpha", graphics_loaded=True),
            _make_entry("beta", library=None),
        ),
        identity_views=(("ALPHA", "alpha"), ("BETA", "beta")),
    )


# ---------------------------------------------------------------------------
# Codec
# ---------------------------------------------------------------------------


def test_codec_round_trip() -> None:
    listing = _make_listing()
    payload = encode_access_gate_listing(listing)
    assert set(payload) == {"schema_version", "units", "identity_views"}
    assert payload["schema_version"] == ACCESS_GATE_SCHEMA_VERSION
    decoded = decode_access_gate_listing(payload)
    assert decoded == listing
    assert decoded.digest == listing.digest


def test_codec_nullable_keys_may_be_absent_or_null() -> None:
    payload = encode_access_gate_listing(_make_listing())
    for key in _NULLABLE_KEYS:
        del _unit_payload(payload, 1)[key]
    decoded = decode_access_gate_listing(payload)
    beta = decoded.units[1]
    assert beta.library is None
    assert beta.graphics_source is None
    assert beta.graphics_file is None
    assert beta.graphics_library is None
    assert beta.graphics_sha256 is None
    assert decoded.units[0] == _make_entry("alpha", graphics_loaded=True)


def test_codec_rejects_absent_graphics_sha256_when_loaded() -> None:
    payload = encode_access_gate_listing(_make_listing())
    del _unit_payload(payload, 0)["graphics_sha256"]
    with pytest.raises(JsonShapeError, match="graphics sha256"):
        decode_access_gate_listing(payload)


def test_codec_rejects_unknown_key() -> None:
    payload = encode_access_gate_listing(_make_listing())
    _unit_payload(payload, 0)["bogus"] = 1
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_gate_listing(payload)


def test_codec_rejects_unknown_top_level_key() -> None:
    payload = encode_access_gate_listing(_make_listing())
    payload["extra"] = True
    with pytest.raises(JsonShapeError, match="unknown keys"):
        decode_access_gate_listing(payload)


def test_codec_rejects_missing_key() -> None:
    payload = encode_access_gate_listing(_make_listing())
    del _unit_payload(payload, 0)["source_sha256"]
    with pytest.raises(JsonShapeError, match="missing required keys"):
        decode_access_gate_listing(payload)


def test_codec_rejects_missing_top_level_key() -> None:
    payload = encode_access_gate_listing(_make_listing())
    del payload["units"]
    with pytest.raises(JsonShapeError, match="missing required keys"):
        decode_access_gate_listing(payload)


def test_codec_rejects_bad_sha256() -> None:
    payload = encode_access_gate_listing(_make_listing())
    _unit_payload(payload, 0)["source_sha256"] = "A" * 64
    with pytest.raises(JsonShapeError, match="lowercase SHA-256"):
        decode_access_gate_listing(payload)


def test_codec_rejects_bad_graphics_sha256() -> None:
    payload = encode_access_gate_listing(_make_listing())
    _unit_payload(payload, 0)["graphics_sha256"] = "not-a-digest"
    with pytest.raises(JsonShapeError, match="lowercase SHA-256"):
        decode_access_gate_listing(payload)


def test_codec_rejects_wrong_unit_ordering() -> None:
    payload = encode_access_gate_listing(_make_listing())
    _as_array(payload["units"]).reverse()
    with pytest.raises(JsonShapeError, match="sorted"):
        decode_access_gate_listing(payload)


def test_listing_constructor_rejects_wrong_unit_ordering() -> None:
    with pytest.raises(ValueError, match="sorted"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_make_entry("beta"), _make_entry("alpha")),
            identity_views=(),
        )


def test_codec_rejects_duplicate_view_key() -> None:
    payload = encode_access_gate_listing(_make_listing())
    units = _as_array(payload["units"])
    units[1] = dict(_unit_payload(payload, 0))
    with pytest.raises(JsonShapeError, match="duplicate view key"):
        decode_access_gate_listing(payload)


def test_listing_constructor_rejects_duplicate_view_key() -> None:
    with pytest.raises(ValueError, match="duplicate view key"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_make_entry("alpha"), _make_entry("alpha")),
            identity_views=(),
        )


def test_codec_rejects_wrong_schema_version() -> None:
    payload = encode_access_gate_listing(_make_listing())
    payload["schema_version"] = ACCESS_GATE_SCHEMA_VERSION + 1
    with pytest.raises(JsonShapeError, match="schema_version"):
        decode_access_gate_listing(payload)


def test_entry_rejects_loaded_graphics_without_triple() -> None:
    with pytest.raises(ValueError, match="graphics origin triple"):
        UnitAccessGateEntry(
            view_key="alpha",
            unit_key="ALPHA",
            name="alpha",
            mode="draft",
            source_path="/tmp/alpha.s",
            source_sha256=_SHA,
            sidecar_sha256=_SHA,
            file="alpha.s",
            library="libs",
            source_key="libs/alpha.s",
            stem="alpha",
            graphics_source=None,
            graphics_file=None,
            graphics_library=None,
            graphics_loaded=True,
            graphics_sha256=_SHA,
        )


def test_entry_rejects_graphics_sha256_without_loaded_graphics() -> None:
    with pytest.raises(ValueError, match="without loaded graphics"):
        UnitAccessGateEntry(
            view_key="alpha",
            unit_key="ALPHA",
            name="alpha",
            mode="draft",
            source_path="/tmp/alpha.s",
            source_sha256=_SHA,
            sidecar_sha256=_SHA,
            file="alpha.s",
            library="libs",
            source_key="libs/alpha.s",
            stem="alpha",
            graphics_source=None,
            graphics_file=None,
            graphics_library=None,
            graphics_loaded=False,
            graphics_sha256=_SHA,
        )


def test_entry_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="load mode"):
        UnitAccessGateEntry(
            view_key="alpha",
            unit_key="ALPHA",
            name="alpha",
            mode="segdraft",
            source_path="/tmp/alpha.s",
            source_sha256=_SHA,
            sidecar_sha256=_SHA,
            file="alpha.s",
            library="libs",
            source_key="libs/alpha.s",
            stem="alpha",
            graphics_source=None,
            graphics_file=None,
            graphics_library=None,
            graphics_loaded=False,
            graphics_sha256=None,
        )


# ---------------------------------------------------------------------------
# Computor on real loaded projects
# ---------------------------------------------------------------------------


def test_computor_on_loaded_project(tmp_path: Path) -> None:
    root = _write_project(tmp_path / "libs")
    project = _load(root)
    listing = compute_access_gate_listing(project)
    assert listing is not None
    assert listing.schema_version == ACCESS_GATE_SCHEMA_VERSION
    assert [entry.view_key for entry in listing.units] == ["lib", "main"]

    main = listing.units[1]
    program = project.get("Main")
    source_path = program.source_path
    assert source_path is not None
    body = project.source_snapshots[source_path]
    assert main.unit_key == "MAIN"
    assert main.name == "Main"
    assert main.mode == "draft"
    assert main.source_path == str(root / "Main.s")
    assert main.source_sha256 == body.sha256
    assert main.sidecar_sha256 == compute_sidecar_fingerprint(program.dependency_declarations).sha256
    assert main.file == "Main.s"
    assert main.library == root.name
    assert main.source_key == f"{root.name}/Main.s"
    assert main.stem == "Main"
    assert main.graphics_loaded is False
    assert main.graphics_source is None
    assert main.graphics_file is None
    assert main.graphics_library is None
    assert main.graphics_sha256 is None

    lib = listing.units[0]
    lib_program = project.get("Lib")
    assert lib.unit_key == "LIB"
    assert lib.sidecar_sha256 == compute_sidecar_fingerprint(lib_program.dependency_declarations).sha256
    assert lib.graphics_loaded is False


def test_computor_graphics_loaded(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.g", _GFX)
    project = _load(root)
    assert project.get("Main").graphics is not None

    listing = compute_access_gate_listing(project)
    assert listing is not None
    (entry,) = listing.units
    companion = project.source_snapshots[root / "Main.g"]
    assert entry.graphics_loaded is True
    assert entry.graphics_file == "Main.g"
    assert entry.graphics_library == root.name
    assert entry.graphics_source == f"{root.name}/Main.g"
    assert entry.graphics_sha256 == companion.sha256


def test_computor_graphics_absent(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    assert project.get("Main").graphics is None

    listing = compute_access_gate_listing(project)
    assert listing is not None
    (entry,) = listing.units
    assert entry.graphics_loaded is False
    assert entry.graphics_source is None
    assert entry.graphics_file is None
    assert entry.graphics_library is None
    assert entry.graphics_sha256 is None


# ---------------------------------------------------------------------------
# Fail-closed bypasses
# ---------------------------------------------------------------------------


def test_computor_from_programs_returns_none() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    assert compute_access_gate_listing(project) is None


def test_computor_combine_without_snapshots_returns_none() -> None:
    first = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(_source("Main")))}
    )
    second = SattLineProject.from_programs({"Lib": SattLineProgram(name="Lib", code=parse_source_text(_source("Lib")))})
    combined = SattLineProject.combine([first, second])
    assert compute_access_gate_listing(combined) is None


def test_computor_missing_body_snapshot_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _write_project(tmp_path / "libs")
    project = _load(root)
    assert compute_access_gate_listing(project) is not None

    source_path = project.get("Main").source_path
    assert source_path is not None
    remaining = dict(project.source_snapshots)
    del remaining[source_path]
    monkeypatch.setattr(project, "_source_snapshots", remaining)
    assert compute_access_gate_listing(project) is None


def test_computor_fold_variant_graphics_pairing(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "MAIN.g", _GFX)
    project = _load(root)
    assert project.get("Main").graphics is not None

    listing = compute_access_gate_listing(project)
    assert listing is not None
    (entry,) = listing.units
    # The origin triple uses the derived path spelling; the content proof is
    # the fold-matched companion the loader actually paired and read.
    companion = project.source_snapshots[root / "MAIN.g"]
    assert entry.graphics_loaded is True
    assert entry.graphics_file == "Main.g"
    assert entry.graphics_library == root.name
    assert entry.graphics_source == f"{root.name}/Main.g"
    assert entry.graphics_sha256 == companion.sha256


def test_computor_ambiguous_graphics_pairing_returns_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "MAIN.g", _GFX)
    project = _load(root)
    assert compute_access_gate_listing(project) is not None

    # A second fold-matched companion snapshot beside the same body makes the
    # pairing ambiguous. A project combined from two loads of one directory
    # can record exactly this state, and the gate cannot prove which content
    # the loaded graphics model was parsed from. The snapshots are keyed by
    # exact spelling so the case-variant companion stays a distinct entry on
    # Windows, where WindowsPath dict keys would collapse it into MAIN.g.
    extra_path = root / "Main.G"
    write_file(root, "Main.G", _GFX)
    extra = source_snapshot(extra_path)
    assert extra is not None
    snapshots = _ExactSpellingSnapshots([*project.source_snapshots.items(), (extra_path, extra)])
    monkeypatch.setattr(project, "_source_snapshots", snapshots)
    assert compute_access_gate_listing(project) is None


def test_computor_graphics_loaded_without_companion_snapshot_returns_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.g", _GFX)
    project = _load(root)
    assert compute_access_gate_listing(project) is not None

    remaining = dict(project.source_snapshots)
    del remaining[root / "Main.g"]
    monkeypatch.setattr(project, "_source_snapshots", remaining)
    assert compute_access_gate_listing(project) is None


# ---------------------------------------------------------------------------
# Listing sensitivity
# ---------------------------------------------------------------------------


def test_case_only_rename_changes_metadata_not_digests(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    first = compute_access_gate_listing(_load(root))
    assert first is not None

    (root / "Main.s").rename(root / "MAIN.s")
    second = compute_access_gate_listing(_load(root))
    assert second is not None

    first_entry = first.units[0]
    second_entry = second.units[0]
    assert first.digest != second.digest
    assert first_entry.source_path != second_entry.source_path
    assert first_entry.file == "Main.s"
    assert second_entry.file == "MAIN.s"
    assert first_entry.stem == "Main"
    assert second_entry.stem == "MAIN"
    assert first_entry.source_sha256 == second_entry.source_sha256
    assert first_entry.sidecar_sha256 == second_entry.sidecar_sha256
    assert first_entry.name == second_entry.name == "Main"
    assert first_entry.view_key == second_entry.view_key == "main"
    assert first_entry.unit_key == second_entry.unit_key == "MAIN"


def test_digest_stable_across_two_identical_loads(tmp_path: Path) -> None:
    root = _write_project(tmp_path / "libs")
    first = compute_access_gate_listing(_load(root))
    second = compute_access_gate_listing(_load(root))
    assert first is not None
    assert second is not None
    assert first == second
    assert first.digest == second.digest


def test_sidecar_fingerprint_changes_when_declarations_change(tmp_path: Path) -> None:
    root = _write_project(tmp_path / "libs")
    first = compute_access_gate_listing(_load(root))
    assert first is not None

    write_file(root, "Main.l", "Lib\nLib\n")
    second = compute_access_gate_listing(_load(root))
    assert second is not None

    first_main = next(entry for entry in first.units if entry.view_key == "main")
    second_main = next(entry for entry in second.units if entry.view_key == "main")
    assert first_main.sidecar_sha256 != second_main.sidecar_sha256
    assert first_main.source_sha256 == second_main.source_sha256
    assert first.digest != second.digest


# ---------------------------------------------------------------------------
# Identity view map (review finding: alias spellings are gate metadata)
# ---------------------------------------------------------------------------


def test_listing_constructor_rejects_unsorted_identity_views() -> None:
    with pytest.raises(ValueError, match="sorted"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_make_entry("alpha"),),
            identity_views=(("B", "beta"), ("A", "alpha")),
        )


def test_listing_constructor_rejects_duplicate_identity_views() -> None:
    with pytest.raises(ValueError, match="duplicate identity"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_make_entry("alpha"),),
            identity_views=(("A", "alpha"), ("A", "other")),
        )


def test_codec_rejects_a_malformed_identity_view_pair() -> None:
    payload = encode_access_gate_listing(_make_listing())
    payload["identity_views"] = [["ONLY-ONE"]]
    with pytest.raises(JsonShapeError, match="pair"):
        decode_access_gate_listing(payload)


def test_the_digest_changes_when_identity_views_change() -> None:
    listing = _make_listing()
    changed = AccessGateListing(
        schema_version=listing.schema_version,
        units=listing.units,
        identity_views=(("ALPHA", "alpha"), ("BETA", "other")),
    )
    assert changed.digest != listing.digest


def test_the_computor_records_the_project_identity_views(tmp_path: Path) -> None:
    root = _write_project(tmp_path / "libs")
    project = _load(root)
    listing = compute_access_gate_listing(project)
    assert listing is not None
    assert listing.identity_views == tuple(sorted(project.identity_views.items()))
