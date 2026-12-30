"""Project-level exact content gate listing for the persistent access cache.

The resolved-access cache serves one signed project-level record per project
state. The serving gate is exact equality of an ordered per-registry listing:
per unit it records the view key, canonical unit key, name spelling, load
mode, exact source path string, body SHA-256 from the recorded source
snapshot, the pure sidecar fingerprint of the loaded dependency declarations,
the ownership triple (file, library, source key) with its stem, the derived
graphics origin triple or absence, the loaded-graphics flag, and the graphics
companion content SHA-256 or absence. Beyond the per-unit entries the listing
records the project's identity-to-view resolution map exactly (including
planning-time alias spellings that :meth:`~sattline_parser.project.project.SattLineProject.combine`
merges), because dependency-name resolution reads that map and two projects
with equal unit entries but different maps can derive different references.
Identical listed inputs plus a deterministic parser imply identical index
derivation, so a match is sound by construction.

:func:`compute_access_gate_listing` is a pure post-load computor over a
:class:`~sattline_parser.project.project.SattLineProject`. It reads no disk:
every content proof comes from the project's recorded source snapshots. Any
input that cannot be proven post-load fails closed to ``None`` (a bypass,
never a warm hit): projects without recorded source snapshots (``from_programs``
and ``combine`` projects that never loaded), units without a recorded body
snapshot, loaded graphics whose companion content snapshot cannot be located
unambiguously, graphics origin triples that are underivable, and AST origin
stamps that disagree with the listed ownership.

The listing deliberately records display metadata (name, file, library,
source key, stem, exact source path) exactly as spelled, because access rows
carry that metadata and a case-only rename changes it while leaving every
content digest identical. Canonical language keys (``unit_key``) are folded
the way the snapshot key models fold them; the view key is the exact registry
key and is never re-folded, because a shared-casefold registry keys units by
their language identity, which Unicode casefolding would collapse.

The JSON codec is strict at every nesting level, mirroring
:mod:`sattline_parser.project.unit_records`: unknown and missing keys are
rejected, nullable-optional keys may be absent or null, canonical unit
ordering and view-key uniqueness are enforced, and any malformed input raises
:class:`~sattline_parser._json_types.JsonShapeError`. Encoding validates the
finished payload through the same strict decoder before returning it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Final

from sattline_parser._json_types import JsonObject, JsonShapeError, JsonValue, require_json_object
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier

from .identity import UnitIdentity
from .models import LoadMode, SattLineProgram
from .ownership import graphics_companion_path, graphics_origin, program_ownership
from .snapshot_keys import compute_sidecar_fingerprint
from .source_proof import SourceSnapshot

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .project import SattLineProject

__all__ = [
    "ACCESS_GATE_SCHEMA_VERSION",
    "AccessGateListing",
    "UnitAccessGateEntry",
    "compute_access_gate_listing",
    "decode_access_gate_listing",
    "encode_access_gate_listing",
]

ACCESS_GATE_SCHEMA_VERSION: Final = 2

_DOMAIN_PREFIX: Final = b"sattline-parser:project-snapshot\x00"
_HEX_DIGITS: Final = frozenset("0123456789abcdef")

# Frozen schema key sets. ``*_KEYS`` is the allowed key set of one nesting
# level; ``*_REQUIRED`` is the subset that must be present. Nullable fields
# are optional: they may be absent or null and decode to ``None``.
_LISTING_KEYS: Final = frozenset({"schema_version", "units", "identity_views"})
_LISTING_REQUIRED: Final = frozenset({"schema_version", "units", "identity_views"})
_ENTRY_KEYS: Final = frozenset(
    {
        "view_key",
        "unit_key",
        "name",
        "mode",
        "source_path",
        "source_sha256",
        "sidecar_sha256",
        "file",
        "library",
        "source_key",
        "stem",
        "graphics_source",
        "graphics_file",
        "graphics_library",
        "graphics_loaded",
        "graphics_sha256",
    }
)
_ENTRY_REQUIRED: Final = frozenset(
    {
        "view_key",
        "unit_key",
        "name",
        "mode",
        "source_path",
        "source_sha256",
        "sidecar_sha256",
        "file",
        "source_key",
        "stem",
        "graphics_loaded",
    }
)


# ---------------------------------------------------------------------------
# Validation helpers (mirroring snapshot_keys.py conventions)
# ---------------------------------------------------------------------------


def _schema_version(value: int) -> int:
    if isinstance(value, bool) or not 0 < value <= 0xFFFFFFFF:
        raise ValueError("access gate schema_version must be an integer between 1 and 2^32-1")
    return value


def _required_text(value: str, field: str, *, fold: bool = False) -> str:
    if not value:
        raise ValueError(f"{field} must be a non-empty string")
    return fold_identifier(value) if fold else value


def _optional_text(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field)


def _digest_text(value: str, field: str) -> str:
    if len(value) != 64 or any(character not in _HEX_DIGITS for character in value):
        raise ValueError(f"{field} must be a lowercase SHA-256 hexadecimal digest")
    return value


def _mode_text(value: str) -> str:
    if not value:
        raise ValueError("mode must be a non-empty string")
    try:
        LoadMode(value)
    except ValueError as exc:
        raise ValueError(f"mode must be a load mode value, got {value!r}") from exc
    return value


def _encode_payload(payload: JsonValue) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _digest(domain: str, schema_version: int, payload: JsonValue) -> str:
    encoded = _encode_payload(payload)
    digest = sha256()
    digest.update(_DOMAIN_PREFIX)
    digest.update(domain.encode("ascii"))
    digest.update(b"\x00")
    digest.update(schema_version.to_bytes(4, "big"))
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UnitAccessGateEntry:
    """The exact content and metadata listing of one loaded unit.

    ``view_key`` is the exact registry view key of the unit and is never
    re-folded: a shared-casefold registry keys units by their language
    identity, which Unicode casefolding would collapse. ``unit_key`` is the
    canonical folded language identity, folded like the snapshot key models
    fold it. ``name``, ``source_path``, ``file``, ``library``, ``source_key``,
    and ``stem`` are exact display spellings: access rows carry them, so the
    gate compares them exactly. ``mode`` is the serialized
    :class:`~sattline_parser.project.models.LoadMode` value of the resolved
    body. The SHA-256 fields are lowercase hexadecimal digests of the exact
    bytes the load read.

    ``graphics_loaded`` records whether the parsed graphics companion model is
    present. When it is true, the graphics origin triple
    (``graphics_source``, ``graphics_file``, ``graphics_library``) and
    ``graphics_sha256`` must all be present; when it is false, all four must
    be ``None``. A loaded graphics whose origin library is ``None`` cannot be
    represented and fails closed at computation time.
    """

    view_key: str
    unit_key: str
    name: str
    mode: str
    source_path: str
    source_sha256: str
    sidecar_sha256: str
    file: str
    library: str | None
    source_key: str
    stem: str
    graphics_source: str | None
    graphics_file: str | None
    graphics_library: str | None
    graphics_loaded: bool
    graphics_sha256: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "view_key", _required_text(self.view_key, "view_key"))
        object.__setattr__(self, "unit_key", _required_text(self.unit_key, "unit_key", fold=True))
        object.__setattr__(self, "name", _required_text(self.name, "name"))
        object.__setattr__(self, "mode", _mode_text(self.mode))
        object.__setattr__(self, "source_path", _required_text(self.source_path, "source_path"))
        object.__setattr__(self, "source_sha256", _digest_text(self.source_sha256, "source_sha256"))
        object.__setattr__(self, "sidecar_sha256", _digest_text(self.sidecar_sha256, "sidecar_sha256"))
        object.__setattr__(self, "file", _required_text(self.file, "file"))
        object.__setattr__(self, "library", _optional_text(self.library, "library"))
        object.__setattr__(self, "source_key", _required_text(self.source_key, "source_key"))
        object.__setattr__(self, "stem", _required_text(self.stem, "stem"))
        object.__setattr__(self, "graphics_source", _optional_text(self.graphics_source, "graphics_source"))
        object.__setattr__(self, "graphics_file", _optional_text(self.graphics_file, "graphics_file"))
        object.__setattr__(self, "graphics_library", _optional_text(self.graphics_library, "graphics_library"))
        if self.graphics_sha256 is not None:
            object.__setattr__(self, "graphics_sha256", _digest_text(self.graphics_sha256, "graphics_sha256"))
        triple = (self.graphics_source, self.graphics_file, self.graphics_library)
        if self.graphics_loaded:
            if any(component is None for component in triple):
                raise ValueError("a loaded graphics entry requires the full graphics origin triple")
            if self.graphics_sha256 is None:
                raise ValueError("a loaded graphics entry requires a graphics sha256")
        else:
            if any(component is not None for component in triple):
                raise ValueError("an entry without loaded graphics cannot carry a graphics origin triple")
            if self.graphics_sha256 is not None:
                raise ValueError("an entry without loaded graphics cannot carry a graphics sha256")


def _entry_payload(entry: UnitAccessGateEntry) -> JsonObject:
    return {
        "view_key": entry.view_key,
        "unit_key": entry.unit_key,
        "name": entry.name,
        "mode": entry.mode,
        "source_path": entry.source_path,
        "source_sha256": entry.source_sha256,
        "sidecar_sha256": entry.sidecar_sha256,
        "file": entry.file,
        "library": entry.library,
        "source_key": entry.source_key,
        "stem": entry.stem,
        "graphics_source": entry.graphics_source,
        "graphics_file": entry.graphics_file,
        "graphics_library": entry.graphics_library,
        "graphics_loaded": entry.graphics_loaded,
        "graphics_sha256": entry.graphics_sha256,
    }


@dataclass(frozen=True, slots=True)
class AccessGateListing:
    """The ordered per-registry listing that gates one cached project record.

    ``units`` holds one entry per loaded unit, sorted by ascending view key
    with no duplicate view keys. ``identity_views`` holds the project's
    language-identity to view-key resolution map as sorted ``(identity, view)``
    pairs with no duplicate identities: dependency-name resolution reads this
    map (including planning-time alias spellings that :meth:`combine` merges),
    so two projects with equal unit entries but different maps can derive
    different references, and the map is therefore exact gate metadata. A
    listing that is not in canonical order is rejected rather than normalized,
    so a non-canonical payload can never decode into a serving gate. ``digest``
    is the domain-separated SHA-256 over the canonical JSON payload, following
    the ``snapshot_keys`` digest pattern; the persistent record name joins the
    parser cache identity with this digest.
    """

    schema_version: int
    units: tuple[UnitAccessGateEntry, ...]
    identity_views: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        units = tuple(self.units)
        seen: set[str] = set()
        previous: str | None = None
        for entry in units:
            if entry.view_key in seen:
                raise ValueError(f"duplicate view key {entry.view_key!r}")
            seen.add(entry.view_key)
            if previous is not None and entry.view_key <= previous:
                raise ValueError("units must be sorted by ascending view_key")
            previous = entry.view_key
        object.__setattr__(self, "units", units)
        pairs = tuple(self.identity_views)
        seen_identities: set[str] = set()
        previous_identity: str | None = None
        for identity, view in pairs:
            if not identity or not view:
                raise ValueError("identity_views pairs must be non-empty strings")
            if identity in seen_identities:
                raise ValueError(f"duplicate identity view key {identity!r}")
            seen_identities.add(identity)
            if previous_identity is not None and identity <= previous_identity:
                raise ValueError("identity_views must be sorted by ascending identity")
            previous_identity = identity
        object.__setattr__(self, "identity_views", pairs)

    @property
    def digest(self) -> str:
        """The domain-separated SHA-256 of the canonical listing payload."""
        payload: JsonObject = {
            "schema_version": self.schema_version,
            "units": [_entry_payload(entry) for entry in self.units],
            "identity_views": [[identity, view] for identity, view in self.identity_views],
        }
        return _digest("access-gate", self.schema_version, payload)


# ---------------------------------------------------------------------------
# Post-load computor
# ---------------------------------------------------------------------------


def _origins_match(program: SattLineProgram, file: str, library: str | None) -> bool:
    """Whether the recorded AST origin stamps agree with the listed ownership.

    Index derivation reads the ``origin_file`` and ``origin_lib`` stamps on
    the picture and its declaration nodes (the type graph owner fallback keys
    on them). The assembler stamps exactly the artifact code file name and
    library, which are the listed ``file`` and ``library``, so a project whose
    stamps disagree cannot be gated on this listing and fails closed.
    """
    code = program.code
    if code.origin_file != file or code.origin_lib != library:
        return False
    datatypes, moduletypes = unit_declarations(code)
    return all(node.origin_file == file and node.origin_lib == library for node in (*datatypes, *moduletypes))


def _locate_companion_snapshot(
    snapshots: Mapping[Path, SourceSnapshot],
    source_path: Path,
    companion_path: Path,
) -> SourceSnapshot | None:
    """Locate the recorded content snapshot of the paired graphics companion.

    Replicates the loader's companion pairing without disk reads: the exact
    derived path wins when a snapshot is recorded there; otherwise a
    fold-based scan over the recorded snapshots (same parent directory,
    matching suffix, fold-matched stem) must find exactly one candidate.
    Absence or ambiguity returns ``None`` and fails closed.
    """
    exact = snapshots.get(companion_path)
    if exact is not None:
        return exact
    parent = source_path.parent
    folded_stem = UnitIdentity.of(source_path.stem).key
    suffix = companion_path.suffix.lower()
    candidates = [
        snapshot
        for path, snapshot in snapshots.items()
        if path.parent == parent and path.suffix.lower() == suffix and UnitIdentity.of(path.stem).key == folded_stem
    ]
    if len(candidates) != 1:
        return None
    return candidates[0]


def _compute_entry(
    view_key: str,
    program: SattLineProgram,
    snapshots: Mapping[Path, SourceSnapshot],
) -> UnitAccessGateEntry | None:
    """Build one unit's gate entry, or ``None`` when any input is unproven."""
    source_path = program.source_path
    if source_path is None:
        return None
    body = snapshots.get(source_path)
    if body is None:
        return None
    try:
        format_mode = LoadMode(program.format.mode)
    except ValueError:
        return None
    file, library, source_key = program_ownership(program)
    if not _origins_match(program, file, library):
        return None
    sidecar_sha256 = compute_sidecar_fingerprint(program.dependency_declarations).sha256
    graphics_loaded = program.graphics is not None
    graphics_source: str | None = None
    graphics_file: str | None = None
    graphics_library: str | None = None
    graphics_sha256: str | None = None
    if graphics_loaded:
        try:
            origin = graphics_origin(program)
            companion_path = graphics_companion_path(program)
        except ValueError:
            return None
        if origin is None or companion_path is None:
            return None
        graphics_source, graphics_file, graphics_library = origin
        if graphics_library is None:
            return None
        companion = _locate_companion_snapshot(snapshots, source_path, companion_path)
        if companion is None:
            return None
        graphics_sha256 = companion.sha256
    try:
        return UnitAccessGateEntry(
            view_key=view_key,
            unit_key=program.identity.key,
            name=program.name,
            mode=format_mode.value,
            source_path=str(source_path),
            source_sha256=body.sha256,
            sidecar_sha256=sidecar_sha256,
            file=file,
            library=library,
            source_key=source_key,
            stem=Path(file).stem,
            graphics_source=graphics_source,
            graphics_file=graphics_file,
            graphics_library=graphics_library,
            graphics_loaded=graphics_loaded,
            graphics_sha256=graphics_sha256,
        )
    except ValueError:
        return None


def compute_access_gate_listing(project: SattLineProject) -> AccessGateListing | None:
    """Compute the exact gate listing of *project*, or ``None`` to bypass.

    The computor is pure and post-load: it reads the project's recorded
    source snapshots and loaded models, never the disk. ``None`` means the
    gate fails closed to an ordinary cache miss. It returns ``None`` when the
    project records no source snapshots (``from_programs`` and never-loaded
    ``combine`` projects), when any unit lacks a recorded body snapshot or
    source path, when a unit's load mode is not a known
    :class:`~sattline_parser.project.models.LoadMode`, when the AST origin
    stamps disagree with the listed ownership, and when a loaded graphics
    companion's origin triple is underivable, carries no library, or its
    content snapshot cannot be located unambiguously beside the body.
    """
    snapshots = project.source_snapshots
    if not snapshots:
        return None
    entries: list[UnitAccessGateEntry] = []
    for view_key, program in project.programs().items():
        entry = _compute_entry(view_key, program, snapshots)
        if entry is None:
            return None
        entries.append(entry)
    entries.sort(key=lambda entry: entry.view_key)
    identity_views = tuple(sorted(project.identity_views.items()))
    return AccessGateListing(
        schema_version=ACCESS_GATE_SCHEMA_VERSION,
        units=tuple(entries),
        identity_views=identity_views,
    )


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def encode_access_gate_listing(listing: AccessGateListing) -> JsonObject:
    """Encode one access gate listing payload.

    Every field of every entry is written explicitly, with ``None`` for
    nullable-optional fields. The finished payload is validated through
    :func:`decode_access_gate_listing` before it is returned, so a listing
    that would decode as corrupt is refused with :class:`ValueError` here
    instead of being persisted and missed on every later load.
    """
    payload: JsonObject = {
        "schema_version": listing.schema_version,
        "units": [_entry_payload(entry) for entry in listing.units],
        "identity_views": [[identity, view] for identity, view in listing.identity_views],
    }
    try:
        decode_access_gate_listing(payload)
    except ValueError as exc:
        raise ValueError(f"access gate listing inputs violate the listing invariants: {exc}") from exc
    return payload


# ---------------------------------------------------------------------------
# Decoding helpers (mirroring unit_records.py conventions)
# ---------------------------------------------------------------------------


def _as_object(value: JsonValue, *, path: str) -> JsonObject:
    if not isinstance(value, dict):
        raise JsonShapeError(f"{path}: expected an object, got {type(value).__name__}")
    return value


def _as_list(value: JsonValue, *, path: str) -> list[JsonValue]:
    if not isinstance(value, list):
        raise JsonShapeError(f"{path}: expected an array, got {type(value).__name__}")
    return value


def _as_str(value: JsonValue, *, path: str) -> str:
    if not isinstance(value, str):
        raise JsonShapeError(f"{path}: expected a string, got {type(value).__name__}")
    return value


def _as_int(value: JsonValue, *, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise JsonShapeError(f"{path}: expected an integer, got {type(value).__name__}")
    return value


def _as_bool(value: JsonValue, *, path: str) -> bool:
    if not isinstance(value, bool):
        raise JsonShapeError(f"{path}: expected a boolean, got {type(value).__name__}")
    return value


def _as_digest(value: JsonValue, *, path: str) -> str:
    text = _as_str(value, path=path)
    if len(text) != 64 or any(character not in _HEX_DIGITS for character in text):
        raise JsonShapeError(f"{path}: expected a lowercase SHA-256 hexadecimal digest")
    return text


def _check_keys(data: JsonObject, *, allowed: frozenset[str], required: frozenset[str], path: str) -> None:
    unknown = sorted(key for key in data if key not in allowed)
    if unknown:
        raise JsonShapeError(f"{path}: unknown keys {unknown!r}")
    missing = sorted(key for key in required if key not in data)
    if missing:
        raise JsonShapeError(f"{path}: missing required keys {missing!r}")


def _required(data: JsonObject, key: str, *, path: str) -> JsonValue:
    if key not in data:
        raise JsonShapeError(f"{path}: missing required key {key!r}")
    return data[key]


def _req_str(data: JsonObject, key: str, *, path: str) -> str:
    return _as_str(_required(data, key, path=path), path=f"{path}.{key}")


def _req_int(data: JsonObject, key: str, *, path: str) -> int:
    return _as_int(_required(data, key, path=path), path=f"{path}.{key}")


def _req_bool(data: JsonObject, key: str, *, path: str) -> bool:
    return _as_bool(_required(data, key, path=path), path=f"{path}.{key}")


def _opt_str(data: JsonObject, key: str, *, path: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_str(value, path=f"{path}.{key}")


def _opt_digest(data: JsonObject, key: str, *, path: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    return _as_digest(value, path=f"{path}.{key}")


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _decode_entry(value: JsonValue, *, path: str) -> UnitAccessGateEntry:
    data = _as_object(value, path=path)
    _check_keys(data, allowed=_ENTRY_KEYS, required=_ENTRY_REQUIRED, path=path)
    view_key = _req_str(data, "view_key", path=path)
    unit_key = _req_str(data, "unit_key", path=path)
    name = _req_str(data, "name", path=path)
    mode = _req_str(data, "mode", path=path)
    source_path = _req_str(data, "source_path", path=path)
    source_sha256 = _as_digest(_required(data, "source_sha256", path=path), path=f"{path}.source_sha256")
    sidecar_sha256 = _as_digest(_required(data, "sidecar_sha256", path=path), path=f"{path}.sidecar_sha256")
    file = _req_str(data, "file", path=path)
    library = _opt_str(data, "library", path=path)
    source_key = _req_str(data, "source_key", path=path)
    stem = _req_str(data, "stem", path=path)
    graphics_source = _opt_str(data, "graphics_source", path=path)
    graphics_file = _opt_str(data, "graphics_file", path=path)
    graphics_library = _opt_str(data, "graphics_library", path=path)
    graphics_loaded = _req_bool(data, "graphics_loaded", path=path)
    graphics_sha256 = _opt_digest(data, "graphics_sha256", path=path)
    try:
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
    except ValueError as exc:
        raise JsonShapeError(f"{path}: {exc}") from exc


def decode_access_gate_listing(
    payload: JsonObject,
    *,
    expected_schema: int = ACCESS_GATE_SCHEMA_VERSION,
) -> AccessGateListing:
    """Decode and strictly validate one access gate listing payload.

    The payload schema version must equal *expected_schema* exactly. Every
    nesting level rejects unknown keys and missing required keys; optional
    nullable keys may be absent or null. Entries are rebuilt through
    :class:`UnitAccessGateEntry`, so digest shapes, mode values, and the
    graphics triple invariants are validated. Canonical unit ordering and
    view-key uniqueness are enforced by :class:`AccessGateListing`: a payload
    whose units are out of order or share a view key is rejected. Any
    malformed input raises :class:`JsonShapeError`; no partial listing is ever
    returned.
    """
    if isinstance(expected_schema, bool) or expected_schema < 1:
        raise ValueError("expected_schema must be a positive integer")
    data = require_json_object(payload, path="access gate listing")
    _check_keys(data, allowed=_LISTING_KEYS, required=_LISTING_REQUIRED, path="access gate listing")
    schema = _req_int(data, "schema_version", path="access gate listing")
    if schema != expected_schema:
        raise JsonShapeError(f"access gate listing.schema_version: expected {expected_schema}, got {schema}")
    items = _as_list(_required(data, "units", path="access gate listing"), path="access gate listing.units")
    entries = tuple(_decode_entry(item, path=f"access gate listing.units[{index}]") for index, item in enumerate(items))
    raw_pairs = _as_list(
        _required(data, "identity_views", path="access gate listing"),
        path="access gate listing.identity_views",
    )
    pairs: list[tuple[str, str]] = []
    for index, item in enumerate(raw_pairs):
        pair = _as_list(item, path=f"access gate listing.identity_views[{index}]")
        if len(pair) != 2:
            raise JsonShapeError(f"access gate listing.identity_views[{index}]: expected a [identity, view] pair")
        pairs.append(
            (
                _as_str(pair[0], path=f"access gate listing.identity_views[{index}][0]"),
                _as_str(pair[1], path=f"access gate listing.identity_views[{index}][1]"),
            )
        )
    try:
        return AccessGateListing(schema_version=schema, units=entries, identity_views=tuple(pairs))
    except ValueError as exc:
        raise JsonShapeError(f"access gate listing: {exc}") from exc
