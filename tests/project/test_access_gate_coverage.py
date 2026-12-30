"""Coverage tests for the defensive paths of the access gate and record codecs.

These tests cover the lines the main codec and computor suites do not reach:
the constructor validation raises of :class:`UnitAccessGateEntry` and
:class:`AccessGateListing`, the decode shape-helper raises, the defensive
``_required`` missing-key raises (unreachable through the public decoders,
which reject missing keys earlier in ``_check_keys``), the
``expected_schema`` guards, the encode-time re-validation refusal, and the
fail-closed computor bypasses for a unit without a source path, an unknown
load mode, disagreeing AST origin stamps, an underivable or library-less
graphics origin, an invalid graphics companion extension, and an entry that
cannot be constructed. Computor bypasses are triggered on real loaded
projects by swapping one unit for a ``dataclasses.replace`` variant, or by
monkeypatching the derived graphics helpers where the post-load state cannot
arise from a real load.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project import access_gate as gate_module
from sattline_parser.project import access_records as records_module
from sattline_parser.project.access_gate import (
    ACCESS_GATE_SCHEMA_VERSION,
    AccessGateListing,
    UnitAccessGateEntry,
    compute_access_gate_listing,
    decode_access_gate_listing,
    encode_access_gate_listing,
)
from sattline_parser.project.access_records import (
    AccessRecord,
    decode_access_record,
    encode_access_record,
)
from sattline_parser.project.introspection import (
    AccessMode,
    AccessRole,
    ReferenceOrigin,
    ResolvedAccess,
    SymbolKind,
)
from sattline_parser.project.models import SattLineProgram

from .._typing_support import invalid_value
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


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _source(name: str) -> str:
    return _HEADER.format(name=name) + _FOOTER


def _write_main(root: Path, *, graphics: bool = False) -> SattLineProject:
    write_file(root, "Main.s", _source("Main"))
    if graphics:
        write_file(root, "Main.g", _GFX)
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main",),
        validate=LoadValidation.NONE,
    )


def _swap_main_program(project: SattLineProject, monkeypatch: pytest.MonkeyPatch, program: SattLineProgram) -> None:
    """Replace the loaded ``main`` unit of *project* with *program*."""
    monkeypatch.setattr(project, "_programs", {**project._programs, "main": program})


def _entry(
    *,
    view_key: str = "alpha",
    unit_key: str = "ALPHA",
    name: str = "alpha",
    mode: str = "draft",
    source_path: str = "/tmp/alpha.s",
    source_sha256: str = _SHA,
    sidecar_sha256: str = _SHA,
    file: str = "alpha.s",
    library: str | None = "libs",
    source_key: str = "libs/alpha.s",
    stem: str = "alpha",
    graphics_source: str | None = None,
    graphics_file: str | None = None,
    graphics_library: str | None = None,
    graphics_loaded: bool = False,
    graphics_sha256: str | None = None,
) -> UnitAccessGateEntry:
    return UnitAccessGateEntry(
        view_key=view_key,
        unit_key=unit_key,
        name=name,
        mode=mode,
        source_path=source_path,
        source_sha256=source_sha256,
        sidecar_sha256=sidecar_sha256,
        file=file,
        library=library,
        source_key=source_key,
        stem=stem,
        graphics_source=graphics_source,
        graphics_file=graphics_file,
        graphics_library=graphics_library,
        graphics_loaded=graphics_loaded,
        graphics_sha256=graphics_sha256,
    )


def _listing(*, schema_version: int = ACCESS_GATE_SCHEMA_VERSION) -> AccessGateListing:
    return AccessGateListing(
        schema_version=schema_version,
        units=(_entry(),),
        identity_views=(("ALPHA", "alpha"),),
    )


def _row(*, span: SourceSpan | None = None) -> ResolvedAccess:
    return ResolvedAccess(
        owner="Main",
        program="Main",
        source="Main.s",
        file="Main.s",
        library="libs",
        module_path=(),
        kind=SymbolKind.VARIABLE,
        text="Speed",
        state=None,
        role=AccessRole.READ,
        mode=AccessMode.READ,
        line=3 if span is None else span.line,
        column=5 if span is None else span.column,
        length=5,
        span=span,
        target_key="libs/Main.s/Speed",
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )


def _record_payload() -> JsonObject:
    record = AccessRecord(
        listing=_listing(),
        accesses={"ALPHA": (_row(span=SourceSpan(start=10, end=15, line=3, column=5)),)},
    )
    return encode_access_record(record)


# ---------------------------------------------------------------------------
# Payload navigation helpers
# ---------------------------------------------------------------------------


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


def _row_payload(payload: JsonObject, unit: int, row: int) -> JsonObject:
    return _as_object(_as_array(_unit_payload(payload, unit)["accesses"])[row])


# ---------------------------------------------------------------------------
# Gate listing model validation raises
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", [0, -1, True, 2**32])
def test_listing_rejects_an_out_of_range_schema_version(version: int) -> None:
    with pytest.raises(ValueError, match="schema_version must be an integer"):
        AccessGateListing(schema_version=version, units=(), identity_views=())


def test_entry_rejects_empty_required_text() -> None:
    with pytest.raises(ValueError, match="view_key must be a non-empty string"):
        _entry(view_key="")
    with pytest.raises(ValueError, match="name must be a non-empty string"):
        _entry(name="")
    with pytest.raises(ValueError, match="stem must be a non-empty string"):
        _entry(stem="")


def test_entry_rejects_a_wrong_length_digest() -> None:
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        _entry(source_sha256="abc")


def test_entry_rejects_a_non_hexadecimal_digest() -> None:
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        _entry(sidecar_sha256="g" * 64)


def test_entry_rejects_an_empty_mode() -> None:
    with pytest.raises(ValueError, match="mode must be a non-empty string"):
        _entry(mode="")


def test_entry_rejects_a_graphics_triple_without_loaded_graphics() -> None:
    with pytest.raises(ValueError, match="cannot carry a graphics origin triple"):
        _entry(graphics_source="libs/alpha.g")
    with pytest.raises(ValueError, match="cannot carry a graphics origin triple"):
        _entry(graphics_file="alpha.g")
    with pytest.raises(ValueError, match="cannot carry a graphics origin triple"):
        _entry(graphics_library="libs")


def test_listing_rejects_empty_identity_view_pairs() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_entry(),),
            identity_views=(("", "alpha"),),
        )
    with pytest.raises(ValueError, match="non-empty strings"):
        AccessGateListing(
            schema_version=ACCESS_GATE_SCHEMA_VERSION,
            units=(_entry(),),
            identity_views=(("ALPHA", ""),),
        )


# ---------------------------------------------------------------------------
# Gate decode shape-helper raises
# ---------------------------------------------------------------------------


def test_decode_rejects_a_non_object_unit_entry() -> None:
    payload = encode_access_gate_listing(_listing())
    payload["units"] = [42]
    with pytest.raises(JsonShapeError, match="expected an object"):
        decode_access_gate_listing(payload)


def test_decode_rejects_a_non_array_units() -> None:
    payload = encode_access_gate_listing(_listing())
    payload["units"] = 42
    with pytest.raises(JsonShapeError, match="expected an array"):
        decode_access_gate_listing(payload)


def test_decode_rejects_a_non_string_field() -> None:
    payload = encode_access_gate_listing(_listing())
    _unit_payload(payload)["view_key"] = 42
    with pytest.raises(JsonShapeError, match="expected a string"):
        decode_access_gate_listing(payload)


@pytest.mark.parametrize("value", ["2", True])
def test_decode_rejects_a_non_integer_schema_version(value: str | bool) -> None:
    payload = encode_access_gate_listing(_listing())
    payload["schema_version"] = value
    with pytest.raises(JsonShapeError, match="expected an integer"):
        decode_access_gate_listing(payload)


def test_decode_rejects_a_non_boolean_graphics_loaded() -> None:
    payload = encode_access_gate_listing(_listing())
    _unit_payload(payload)["graphics_loaded"] = "yes"
    with pytest.raises(JsonShapeError, match="expected a boolean"):
        decode_access_gate_listing(payload)


def test_gate_required_helper_rejects_a_missing_key() -> None:
    # The public decoder rejects missing keys in _check_keys first, so this
    # defensive raise is only reachable by calling the helper directly.
    with pytest.raises(JsonShapeError, match="missing required key"):
        gate_module._required({}, "view_key", path="access gate listing.units[0]")


@pytest.mark.parametrize("expected", [0, -1, True])
def test_decode_rejects_an_invalid_expected_schema(expected: int) -> None:
    with pytest.raises(ValueError, match="expected_schema must be a positive integer"):
        decode_access_gate_listing(encode_access_gate_listing(_listing()), expected_schema=expected)


def test_encode_refuses_a_listing_that_would_not_decode() -> None:
    # A schema version inside the constructor's accepted range but different
    # from the codec version cannot round-trip, so encoding refuses it.
    listing = _listing(schema_version=ACCESS_GATE_SCHEMA_VERSION + 1)
    with pytest.raises(ValueError, match="violate the listing invariants"):
        encode_access_gate_listing(listing)


# ---------------------------------------------------------------------------
# Computor fail-closed bypasses on real loaded projects
# ---------------------------------------------------------------------------


def test_computor_returns_none_when_a_unit_lacks_a_source_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _write_main(tmp_path / "libs")
    assert compute_access_gate_listing(project) is not None
    program = project.programs()["main"]
    _swap_main_program(project, monkeypatch, dataclasses.replace(program, source_path=None))
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_load_mode_is_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _write_main(tmp_path / "libs")
    assert compute_access_gate_listing(project) is not None
    program = project.programs()["main"]
    broken_format = dataclasses.replace(program.format, mode=invalid_value("segdraft"))
    _swap_main_program(project, monkeypatch, dataclasses.replace(program, format=broken_format))
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_origin_stamps_disagree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _write_main(tmp_path / "libs")
    assert compute_access_gate_listing(project) is not None
    program = project.programs()["main"]
    # The recorded library no longer matches the AST origin stamps, so the
    # listing cannot prove the ownership the index derivation would read.
    _swap_main_program(project, monkeypatch, dataclasses.replace(program, library="other"))
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_graphics_extension_is_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_main(tmp_path / "libs", graphics=True)
    assert compute_access_gate_listing(project) is not None
    program = project.programs()["main"]
    assert program.graphics is not None
    # An invalid recorded extension makes the companion derivation raise
    # ValueError from with_suffix, which the computor must fail closed on.
    broken_format = dataclasses.replace(program.format, graphics_ext="bogus")
    _swap_main_program(project, monkeypatch, dataclasses.replace(program, format=broken_format))
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_graphics_origin_is_underivable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_main(tmp_path / "libs", graphics=True)
    assert compute_access_gate_listing(project) is not None

    def _no_origin(program: SattLineProgram) -> tuple[str, str, str | None] | None:
        return None

    monkeypatch.setattr(gate_module, "graphics_origin", _no_origin)
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_graphics_companion_path_is_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_main(tmp_path / "libs", graphics=True)
    assert compute_access_gate_listing(project) is not None

    def _no_companion(program: SattLineProgram) -> Path | None:
        return None

    monkeypatch.setattr(gate_module, "graphics_companion_path", _no_companion)
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_graphics_origin_has_no_library(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_main(tmp_path / "libs", graphics=True)
    assert compute_access_gate_listing(project) is not None

    def _libraryless_origin(program: SattLineProgram) -> tuple[str, str, str | None] | None:
        return ("libs/Main.g", "Main.g", None)

    monkeypatch.setattr(gate_module, "graphics_origin", _libraryless_origin)
    assert compute_access_gate_listing(project) is None


def test_computor_returns_none_when_the_entry_construction_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_main(tmp_path / "libs")
    assert compute_access_gate_listing(project) is not None
    program = project.programs()["main"]
    # An empty recorded name cannot build a valid entry, so the unit fails
    # closed instead of producing a listing with empty display metadata.
    _swap_main_program(project, monkeypatch, dataclasses.replace(program, name=""))
    assert compute_access_gate_listing(project) is None


# ---------------------------------------------------------------------------
# Access record decode shape-helper raises
# ---------------------------------------------------------------------------


def test_record_decode_rejects_a_non_object_listing() -> None:
    payload = _record_payload()
    payload["listing"] = 42
    with pytest.raises(JsonShapeError, match="expected an object"):
        decode_access_record(payload)


def test_record_decode_rejects_a_non_array_units() -> None:
    payload = _record_payload()
    payload["units"] = 42
    with pytest.raises(JsonShapeError, match="expected an array"):
        decode_access_record(payload)


def test_record_decode_rejects_a_non_string_row_field() -> None:
    payload = _record_payload()
    _row_payload(payload, 0, 0)["owner"] = 42
    with pytest.raises(JsonShapeError, match="expected a string"):
        decode_access_record(payload)


@pytest.mark.parametrize("value", ["2", True])
def test_record_decode_rejects_a_non_integer_schema_version(value: str | bool) -> None:
    payload = _record_payload()
    payload["schema_version"] = value
    with pytest.raises(JsonShapeError, match="expected an integer"):
        decode_access_record(payload)


def test_record_required_helper_rejects_a_missing_key() -> None:
    # The public decoder rejects missing keys in _check_keys first, so this
    # defensive raise is only reachable by calling the helper directly.
    with pytest.raises(JsonShapeError, match="missing required key"):
        records_module._required({}, "units", path="access record")


@pytest.mark.parametrize("expected", [0, -1, True])
def test_record_decode_rejects_an_invalid_expected_schema(expected: int) -> None:
    with pytest.raises(ValueError, match="expected_schema must be a positive integer"):
        decode_access_record(_record_payload(), expected_schema=expected)
