"""Pure deterministic identity for incremental project snapshots.

This module defines versioned snapshot keys and their fingerprint inputs. It
does not load projects, read files, or reuse analysis. Source paths, filesystem
identities, Python object IDs, and declaration display spellings are excluded
from every digest. Sidecar fingerprints intentionally retain written sidecar
names and normalization facts so a sidecar revision remains visible. Canonical
JSON payloads are domain-separated and hashed with SHA-256.

Ordered inputs keep their meaning: dependency lookup order, declaration
ordinals, field and formal ordinals, and lookup candidate order are preserved.
Set-like inputs are sorted before hashing. Referenced-boundary fingerprints
select only definitions used by references or name lookup and report missing
or untrusted definition signatures explicitly. Declarations default to
untrusted and project revisions default to unproven. Every unit and definition
input must use its canonical planned identity after alias resolution.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Final

from sattline_parser._json_types import JsonObject, JsonValue
from sattline_parser.names import fold_identifier
from sattline_parser.revisions import DeclarationRevisionIdentity, RevisionFallbackReason

from .dependencies import DependencyDeclarations
from .source_proof import SourceSnapshot

__all__ = [
    "SNAPSHOT_KEY_SCHEMA_VERSION",
    "ClosureSnapshotKey",
    "DeclarationPrivacy",
    "DeclarationSignature",
    "DeclarationTrustState",
    "DependencyEdgeSignature",
    "DependencyEdgesFingerprint",
    "ExportFingerprint",
    "ExportedDefinition",
    "FieldSignature",
    "FormalSignature",
    "ModuleTypeUsageEdge",
    "NameLookupEntry",
    "NameLookupState",
    "ProjectSnapshotRevision",
    "ReferencedBoundaryFingerprint",
    "SidecarFingerprint",
    "SnapshotProofState",
    "TypeOwnerState",
    "UnitAnalysisKey",
    "UnitSnapshotKey",
    "compute_closure_snapshot_key",
    "compute_dependency_edges_fingerprint",
    "compute_export_fingerprint",
    "compute_project_snapshot_revision",
    "compute_referenced_boundary_fingerprint",
    "compute_sidecar_fingerprint",
    "compute_unit_analysis_key",
    "compute_unit_snapshot_key",
]

SNAPSHOT_KEY_SCHEMA_VERSION: Final = 2

_DOMAIN_PREFIX: Final = b"sattline-parser:project-snapshot\x00"
_HEX_DIGITS: Final = frozenset("0123456789abcdef")


class DeclarationPrivacy(StrEnum):
    """The established privacy of a declaration, including unknown and N/A."""

    PUBLIC = "public"
    PRIVATE = "private"
    NOT_APPLICABLE = "not-applicable"
    UNKNOWN = "unknown"


class TypeOwnerState(StrEnum):
    """Whether a field or formal type owner is a unit, builtin, or unknown."""

    UNIT = "unit"
    BUILTIN = "builtin"
    UNKNOWN = "unknown"


class DeclarationTrustState(StrEnum):
    """Whether revision checks have established that a declaration is reusable."""

    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"


class NameLookupState(StrEnum):
    """The resolution state captured for one exported-name lookup."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    SHADOWED = "shadowed"
    AMBIGUOUS = "ambiguous"


class SnapshotProofState(StrEnum):
    """Whether every source proof required by a snapshot revision is present."""

    PROVEN = "proven"
    UNPROVEN = "unproven"


def _schema_version(value: int) -> int:
    if isinstance(value, bool) or not 0 < value <= 0xFFFFFFFF:
        raise ValueError("snapshot schema_version must be an integer between 1 and 2^32-1")
    return value


def _ordinal(value: int, field: str) -> int:
    if isinstance(value, bool) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _optional_int(value: int | None, field: str) -> int | None:
    if value is not None and isinstance(value, bool):
        raise ValueError(f"{field} must be an integer or None")
    return value


def _required_text(value: str, field: str, *, fold: bool = False) -> str:
    if not value:
        raise ValueError(f"{field} must be a non-empty string")
    return fold_identifier(value) if fold else value


def _optional_text(value: str | None, field: str, *, fold: bool = False) -> str | None:
    if value is None:
        return None
    return _required_text(value, field, fold=fold)


def _digest_text(value: str, field: str) -> str:
    if len(value) != 64 or any(character not in _HEX_DIGITS for character in value):
        raise ValueError(f"{field} must be a lowercase SHA-256 hexadecimal digest")
    return value


def _modifiers(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({_required_text(value, "modifier", fold=True) for value in values}))


def _json_list(values: Iterable[JsonValue]) -> list[JsonValue]:
    return list(values)


def _encode_payload(payload: JsonValue) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _canonical(payload: JsonValue) -> str:
    return _encode_payload(payload).decode("ascii")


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


def _identity_payload(identity: DeclarationRevisionIdentity) -> JsonObject:
    payload: JsonObject = {
        "owner_key": identity.owner_key,
        "library_key": identity.library_key,
        "unit_kind": identity.unit_kind.value,
        "kind": identity.kind.value,
        "path_key": _json_list(identity.path_key),
        "instance_type_key": identity.instance_type_key,
    }
    return payload


def _type_owner(
    state: TypeOwnerState,
    key: str | None,
    field: str,
) -> tuple[TypeOwnerState, str | None]:
    normalized_state = TypeOwnerState(state)
    normalized_key = _optional_text(key, f"{field} type_owner_key", fold=True)
    if normalized_state is TypeOwnerState.UNIT and normalized_key is None:
        raise ValueError(f"{field} unit type owner requires a type_owner_key")
    if normalized_state is not TypeOwnerState.UNIT and normalized_key is not None:
        raise ValueError(f"{field} builtin or unknown type owner cannot have a type_owner_key")
    return normalized_state, normalized_key


@dataclass(frozen=True, slots=True)
class FieldSignature:
    """The resolution-relevant signature of one record field.

    ``type_owner_state`` distinguishes a resolved unit owner, a builtin type,
    and an owner that has not been established. Unknown owners prevent trust.
    """

    name_key: str
    type_key: str
    type_owner_key: str | None = None
    type_owner_state: TypeOwnerState = TypeOwnerState.UNKNOWN
    ordinal: int = 0
    modifiers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name_key", _required_text(self.name_key, "field name_key", fold=True))
        object.__setattr__(self, "type_key", _required_text(self.type_key, "field type_key", fold=True))
        state, key = _type_owner(self.type_owner_state, self.type_owner_key, "field")
        object.__setattr__(self, "type_owner_state", state)
        object.__setattr__(self, "type_owner_key", key)
        object.__setattr__(self, "ordinal", _ordinal(self.ordinal, "field ordinal"))
        object.__setattr__(self, "modifiers", _modifiers(self.modifiers))


@dataclass(frozen=True, slots=True)
class FormalSignature:
    """The resolution-relevant signature of one module type formal.

    The language model has no formal direction field, so none is invented here.
    Type ownership uses the same explicit states as record fields.
    """

    name_key: str
    type_key: str
    type_owner_key: str | None = None
    type_owner_state: TypeOwnerState = TypeOwnerState.UNKNOWN
    ordinal: int = 0
    modifiers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name_key", _required_text(self.name_key, "formal name_key", fold=True))
        object.__setattr__(self, "type_key", _required_text(self.type_key, "formal type_key", fold=True))
        state, key = _type_owner(self.type_owner_state, self.type_owner_key, "formal")
        object.__setattr__(self, "type_owner_state", state)
        object.__setattr__(self, "type_owner_key", key)
        object.__setattr__(self, "ordinal", _ordinal(self.ordinal, "formal ordinal"))
        object.__setattr__(self, "modifiers", _modifiers(self.modifiers))


def _field_sort_key(field: FieldSignature) -> tuple[int, str, str, str, str]:
    return field.ordinal, field.name_key, field.type_key, field.type_owner_key or "", field.type_owner_state.value


def _formal_sort_key(formal: FormalSignature) -> tuple[int, str, str, str, str]:
    return formal.ordinal, formal.name_key, formal.type_key, formal.type_owner_key or "", formal.type_owner_state.value


def _reject_duplicate_ordinals(items: Iterable[FieldSignature | FormalSignature], kind: str) -> None:
    seen: set[int] = set()
    for item in items:
        if item.ordinal in seen:
            raise ValueError(f"duplicate {kind} ordinal {item.ordinal}")
        seen.add(item.ordinal)


@dataclass(frozen=True, slots=True)
class DeclarationSignature:
    """The stable identity and export contract of one declaration.

    ``definition_key`` is the canonical project-index key. ``identity`` carries
    the parser revision identity, while display spellings on that identity are
    deliberately excluded from fingerprints. Datecodes are revision inputs, not
    per-declaration content hashes. ``ordinal`` is the zero-based source-order
    occurrence index from the revision facts; the project-index duplicate
    ordinal remains inside ``definition_key``. ``trust_state`` defaults to
    ``UNTRUSTED`` and ``privacy`` to ``UNKNOWN``. Callers opt into ``TRUSTED``
    only after revision and contract checks pass. Known fallback reasons are
    recorded with ``RevisionFallbackReason``.
    """

    definition_key: str
    identity: DeclarationRevisionIdentity
    ordinal: int = 0
    datecode: int | None = None
    effective_datecode: int | None = None
    trust_state: DeclarationTrustState = DeclarationTrustState.UNTRUSTED
    fallback_reasons: tuple[RevisionFallbackReason, ...] = ()
    privacy: DeclarationPrivacy = DeclarationPrivacy.UNKNOWN
    modifiers: tuple[str, ...] = ()
    fields: tuple[FieldSignature, ...] = ()
    formals: tuple[FormalSignature, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "definition_key", _required_text(self.definition_key, "definition_key"))
        object.__setattr__(self, "ordinal", _ordinal(self.ordinal, "declaration ordinal"))
        object.__setattr__(self, "datecode", _optional_int(self.datecode, "datecode"))
        object.__setattr__(
            self,
            "effective_datecode",
            _optional_int(self.effective_datecode, "effective_datecode"),
        )
        object.__setattr__(
            self,
            "fallback_reasons",
            tuple(sorted(set(self.fallback_reasons), key=lambda reason: reason.value)),
        )
        if self.trust_state is DeclarationTrustState.TRUSTED and self.fallback_reasons:
            raise ValueError("a trusted declaration cannot have fallback reasons")
        object.__setattr__(self, "privacy", DeclarationPrivacy(self.privacy))
        object.__setattr__(self, "modifiers", _modifiers(self.modifiers))
        object.__setattr__(self, "fields", tuple(sorted(self.fields, key=_field_sort_key)))
        object.__setattr__(self, "formals", tuple(sorted(self.formals, key=_formal_sort_key)))
        _reject_duplicate_ordinals(self.fields, "field")
        _reject_duplicate_ordinals(self.formals, "formal")

    @property
    def contract_complete(self) -> bool:
        """Whether privacy and every field or formal type owner are established."""
        return (
            self.privacy is not DeclarationPrivacy.UNKNOWN
            and all(field.type_owner_state is not TypeOwnerState.UNKNOWN for field in self.fields)
            and all(formal.type_owner_state is not TypeOwnerState.UNKNOWN for formal in self.formals)
        )

    @property
    def trusted_for_reuse(self) -> bool:
        """Whether revision and contract checks established reuse trust."""
        return (
            self.trust_state is DeclarationTrustState.TRUSTED and not self.fallback_reasons and self.contract_complete
        )


@dataclass(frozen=True, slots=True)
class ExportedDefinition:
    """One declaration signature at its dependency precedence ordinal."""

    definition: DeclarationSignature
    dependency_ordinal: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "dependency_ordinal",
            _ordinal(self.dependency_ordinal, "dependency_ordinal"),
        )


@dataclass(frozen=True, slots=True)
class NameLookupEntry:
    """The candidates and outcome for one folded exported-name lookup."""

    name_key: str
    candidate_keys: tuple[str, ...] = ()
    selected_key: str | None = None
    state: NameLookupState = NameLookupState.UNRESOLVED

    def __post_init__(self) -> None:
        object.__setattr__(self, "name_key", _required_text(self.name_key, "lookup name_key", fold=True))
        object.__setattr__(
            self,
            "candidate_keys",
            tuple(_required_text(key, "lookup candidate key") for key in self.candidate_keys),
        )
        object.__setattr__(
            self,
            "selected_key",
            _optional_text(self.selected_key, "lookup selected_key"),
        )


@dataclass(frozen=True, slots=True)
class DependencyEdgeSignature:
    """One resolved direct dependency edge in language identity space."""

    source_unit_key: str
    target_unit_key: str
    lookup_ordinal: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "source_unit_key",
            _required_text(self.source_unit_key, "source_unit_key", fold=True),
        )
        object.__setattr__(
            self,
            "target_unit_key",
            _required_text(self.target_unit_key, "target_unit_key", fold=True),
        )
        object.__setattr__(self, "lookup_ordinal", _ordinal(self.lookup_ordinal, "lookup_ordinal"))


@dataclass(frozen=True, slots=True)
class ModuleTypeUsageEdge:
    """One module type use that can invalidate a concrete instance closure.

    ``module_type_key`` is a canonical project-index definition key, not a
    display name. It is preserved verbatim like ``definition_key``; unit keys
    and instance path segments are folded language identities.
    """

    source_unit_key: str
    target_unit_key: str
    module_type_key: str
    instance_path: tuple[str, ...] = ()
    ordinal: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "source_unit_key",
            _required_text(self.source_unit_key, "source_unit_key", fold=True),
        )
        object.__setattr__(
            self,
            "target_unit_key",
            _required_text(self.target_unit_key, "target_unit_key", fold=True),
        )
        object.__setattr__(
            self,
            "module_type_key",
            _required_text(self.module_type_key, "module_type_key"),
        )
        object.__setattr__(
            self,
            "instance_path",
            tuple(_required_text(segment, "instance path segment", fold=True) for segment in self.instance_path),
        )
        object.__setattr__(self, "ordinal", _ordinal(self.ordinal, "module type usage ordinal"))


@dataclass(frozen=True, slots=True)
class SidecarFingerprint:
    """Digest of sidecar entries and their effective lookup order."""

    sha256: str
    schema_version: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", _digest_text(self.sha256, "sidecar sha256"))
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))


@dataclass(frozen=True, slots=True)
class DependencyEdgesFingerprint:
    """Digest of resolved direct dependency edges."""

    sha256: str
    schema_version: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", _digest_text(self.sha256, "dependency edges sha256"))
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))


@dataclass(frozen=True, slots=True)
class ExportFingerprint:
    """Digest of exported declaration signatures and dependency precedence."""

    sha256: str
    schema_version: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", _digest_text(self.sha256, "export sha256"))
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))


@dataclass(frozen=True, slots=True)
class ReferencedBoundaryFingerprint:
    """Digest of only the definitions and lookup data a unit references.

    ``missing_definition_keys`` and ``untrusted_definition_keys`` make an
    unusable boundary explicit. Later cache layers must treat either non-empty
    tuple as a miss rather than as a warm cache hit.
    """

    sha256: str
    schema_version: int
    missing_definition_keys: tuple[str, ...] = ()
    untrusted_definition_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", _digest_text(self.sha256, "referenced boundary sha256"))
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        object.__setattr__(
            self,
            "missing_definition_keys",
            tuple(sorted({_required_text(key, "missing definition key") for key in self.missing_definition_keys})),
        )
        object.__setattr__(
            self,
            "untrusted_definition_keys",
            tuple(sorted({_required_text(key, "untrusted definition key") for key in self.untrusted_definition_keys})),
        )


def _field_payload(field: FieldSignature) -> JsonObject:
    return {
        "name_key": field.name_key,
        "type_key": field.type_key,
        "type_owner_key": field.type_owner_key,
        "type_owner_state": field.type_owner_state.value,
        "ordinal": field.ordinal,
        "modifiers": _json_list(field.modifiers),
    }


def _formal_payload(formal: FormalSignature) -> JsonObject:
    return {
        "name_key": formal.name_key,
        "type_key": formal.type_key,
        "type_owner_key": formal.type_owner_key,
        "type_owner_state": formal.type_owner_state.value,
        "ordinal": formal.ordinal,
        "modifiers": _json_list(formal.modifiers),
    }


def _declaration_payload(definition: DeclarationSignature) -> JsonObject:
    return {
        "definition_key": definition.definition_key,
        "identity": _identity_payload(definition.identity),
        "ordinal": definition.ordinal,
        "datecode": definition.datecode,
        "effective_datecode": definition.effective_datecode,
        "trust_state": definition.trust_state.value,
        "fallback_reasons": _json_list(reason.value for reason in definition.fallback_reasons),
        "privacy": definition.privacy.value,
        "modifiers": _json_list(definition.modifiers),
        "fields": _json_list(_field_payload(field) for field in definition.fields),
        "formals": _json_list(_formal_payload(formal) for formal in definition.formals),
    }


def _exported_payload(exported: ExportedDefinition) -> JsonObject:
    return {
        "definition": _declaration_payload(exported.definition),
        "dependency_ordinal": exported.dependency_ordinal,
    }


def _lookup_payload(entry: NameLookupEntry) -> JsonObject:
    return {
        "name_key": entry.name_key,
        "candidate_keys": _json_list(entry.candidate_keys),
        "selected_key": entry.selected_key,
        "state": entry.state.value,
    }


def _dependency_payload(edge: DependencyEdgeSignature) -> JsonObject:
    return {
        "source_unit_key": edge.source_unit_key,
        "target_unit_key": edge.target_unit_key,
        "lookup_ordinal": edge.lookup_ordinal,
    }


def _usage_payload(edge: ModuleTypeUsageEdge) -> JsonObject:
    return {
        "source_unit_key": edge.source_unit_key,
        "target_unit_key": edge.target_unit_key,
        "module_type_key": edge.module_type_key,
        "instance_path": _json_list(edge.instance_path),
        "ordinal": edge.ordinal,
    }


def _dependency_sort_key(edge: DependencyEdgeSignature) -> tuple[str, str, int]:
    return edge.source_unit_key, edge.target_unit_key, edge.lookup_ordinal


def _usage_sort_key(edge: ModuleTypeUsageEdge) -> tuple[str, str, str, tuple[str, ...], int]:
    return edge.source_unit_key, edge.target_unit_key, edge.module_type_key, edge.instance_path, edge.ordinal


def _dependency_order(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(_required_text(value, "dependency order unit key", fold=True) for value in values)


def compute_sidecar_fingerprint(
    declarations: DependencyDeclarations,
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> SidecarFingerprint:
    """Hash sidecar resolution facts without hashing spans or file metadata."""
    version = _schema_version(schema_version)
    entries: list[JsonValue] = []
    for ordinal, entry in enumerate(declarations.entries):
        entries.append(
            {
                "ordinal": ordinal,
                "logical_name": entry.logical_name,
                "effective_name": entry.effective_name,
                "delivered_name": entry.delivered_name,
                "folded_name": entry.folded_name,
                "duplicate": entry.duplicate,
                "trimmed": entry.trimmed,
                "truncated": entry.truncated,
                "path_prefix": entry.path_prefix,
                "problem": None if entry.problem is None else entry.problem.value,
            }
        )
    payload: JsonObject = {
        "entries": entries,
        "lookup_order": _json_list(entry.folded_name for entry in declarations.lookup_order),
    }
    return SidecarFingerprint(sha256=_digest("sidecar", version, payload), schema_version=version)


def compute_dependency_edges_fingerprint(
    edges: Iterable[DependencyEdgeSignature],
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> DependencyEdgesFingerprint:
    """Hash resolved direct edges, sorting only the set-like edge collection."""
    version = _schema_version(schema_version)
    ordered = sorted(edges, key=_dependency_sort_key)
    payload: JsonObject = {"edges": _json_list(_dependency_payload(edge) for edge in ordered)}
    return DependencyEdgesFingerprint(
        sha256=_digest("dependency-edges", version, payload),
        schema_version=version,
    )


def compute_export_fingerprint(
    definitions: Iterable[ExportedDefinition],
    dependency_order: Sequence[str] = (),
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> ExportFingerprint:
    """Hash exported contracts and the dependency order that can shadow them."""
    version = _schema_version(schema_version)
    ordered = sorted(definitions, key=lambda item: _canonical(_exported_payload(item)))
    payload: JsonObject = {
        "definitions": _json_list(_exported_payload(item) for item in ordered),
        "dependency_order": _json_list(_dependency_order(dependency_order)),
    }
    return ExportFingerprint(sha256=_digest("export", version, payload), schema_version=version)


def compute_referenced_boundary_fingerprint(
    definitions: Iterable[ExportedDefinition],
    boundary_definition_keys: Iterable[str],
    lookup_entries: Iterable[NameLookupEntry],
    dependency_order: Sequence[str] = (),
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> ReferencedBoundaryFingerprint:
    """Hash only definitions used by references or name lookup.

    Lookup candidates and selected keys join ``boundary_definition_keys``
    automatically, so shadowed and ambiguous alternatives retain their
    signatures. Definitions outside that selected set cannot affect the digest.
    Missing selected signatures and signatures without explicit revision trust
    are returned explicitly and included in the digest.
    """
    version = _schema_version(schema_version)
    definition_list = list(definitions)
    lookup_list = list(lookup_entries)
    selected_keys = {_required_text(key, "boundary definition key") for key in boundary_definition_keys}
    for entry in lookup_list:
        selected_keys.update(entry.candidate_keys)
        if entry.selected_key is not None:
            selected_keys.add(entry.selected_key)
    selected_definitions = [item for item in definition_list if item.definition.definition_key in selected_keys]
    found_keys = {item.definition.definition_key for item in selected_definitions}
    missing_keys = tuple(sorted(selected_keys - found_keys))
    untrusted_keys = tuple(
        sorted(
            {item.definition.definition_key for item in selected_definitions if not item.definition.trusted_for_reuse}
        )
    )
    ordered_definitions = sorted(selected_definitions, key=lambda item: _canonical(_exported_payload(item)))
    ordered_lookup = sorted(lookup_list, key=lambda item: _canonical(_lookup_payload(item)))
    payload: JsonObject = {
        "definitions": _json_list(_exported_payload(item) for item in ordered_definitions),
        "lookup_entries": _json_list(_lookup_payload(entry) for entry in ordered_lookup),
        "dependency_order": _json_list(_dependency_order(dependency_order)),
        "missing_definition_keys": _json_list(missing_keys),
        "untrusted_definition_keys": _json_list(untrusted_keys),
    }
    return ReferencedBoundaryFingerprint(
        sha256=_digest("referenced-boundary", version, payload),
        schema_version=version,
        missing_definition_keys=missing_keys,
        untrusted_definition_keys=untrusted_keys,
    )


def _fingerprint_payload(
    fingerprint: SidecarFingerprint | DependencyEdgesFingerprint | ExportFingerprint,
) -> JsonObject:
    return {"sha256": fingerprint.sha256, "schema_version": fingerprint.schema_version}


def _unit_payload(key: UnitSnapshotKey) -> JsonObject:
    return {
        "unit_key": key.unit_key,
        "source_sha256": key.source_sha256,
        "sidecar_fingerprint": _fingerprint_payload(key.sidecar_fingerprint),
        "dependency_edges_fingerprint": _fingerprint_payload(key.dependency_edges_fingerprint),
        "export_fingerprint": _fingerprint_payload(key.export_fingerprint),
        "schema_version": key.schema_version,
    }


@dataclass(frozen=True, slots=True)
class UnitSnapshotKey:
    """The stable content and export identity of one project unit.

    ``unit_key`` is the canonical planned language identity after alias
    resolution, never a filesystem identity or a case-folded view key.
    """

    unit_key: str
    source_sha256: str
    sidecar_fingerprint: SidecarFingerprint
    dependency_edges_fingerprint: DependencyEdgesFingerprint
    export_fingerprint: ExportFingerprint
    schema_version: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "unit_key", _required_text(self.unit_key, "unit_key", fold=True))
        object.__setattr__(self, "source_sha256", _digest_text(self.source_sha256, "source_sha256"))
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        fingerprints = (
            self.sidecar_fingerprint,
            self.dependency_edges_fingerprint,
            self.export_fingerprint,
        )
        if any(fingerprint.schema_version != self.schema_version for fingerprint in fingerprints):
            raise ValueError("unit snapshot fingerprint schema versions must match")

    @property
    def digest(self) -> str:
        """The canonical cache digest for this key."""
        return _digest("unit-snapshot", self.schema_version, _unit_payload(self))


@dataclass(frozen=True, slots=True)
class UnitAnalysisKey:
    """The unit snapshot and referenced boundary that key one analysis record."""

    unit_snapshot: UnitSnapshotKey
    referenced_boundary: ReferencedBoundaryFingerprint
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        if self.unit_snapshot.schema_version != self.schema_version:
            raise ValueError("analysis key and unit snapshot schema versions must match")
        if self.referenced_boundary.schema_version != self.schema_version:
            raise ValueError("analysis key and referenced boundary schema versions must match")

    @property
    def usable(self) -> bool:
        """Whether the boundary is complete and trusted enough for a cache hit."""
        return not (
            self.referenced_boundary.missing_definition_keys or self.referenced_boundary.untrusted_definition_keys
        )

    @property
    def digest(self) -> str:
        """The canonical persistent-record digest for this analysis input."""
        payload: JsonObject = {
            "unit_snapshot_sha256": self.unit_snapshot.digest,
            "referenced_boundary_sha256": self.referenced_boundary.sha256,
            "missing_definition_keys": _json_list(self.referenced_boundary.missing_definition_keys),
            "untrusted_definition_keys": _json_list(self.referenced_boundary.untrusted_definition_keys),
            "schema_version": self.schema_version,
        }
        return _digest("unit-analysis", self.schema_version, payload)


def _closure_payload(key: ClosureSnapshotKey) -> JsonObject:
    return {
        "unit_keys": _json_list(unit_key.digest for unit_key in key.unit_keys),
        "module_type_usage_edges": _json_list(_usage_payload(edge) for edge in key.module_type_usage_edges),
        "schema_version": key.schema_version,
    }


@dataclass(frozen=True, slots=True)
class ClosureSnapshotKey:
    """The sorted unit keys and module type usage edges in one closure.

    Identical revisions of one canonical unit are deduplicated. Conflicting
    revisions of one unit in the same closure raise ``ValueError``. Callers
    must resolve aliases to canonical planned identities before constructing
    any unit, dependency, usage-edge, or target input.
    """

    unit_keys: tuple[UnitSnapshotKey, ...]
    module_type_usage_edges: tuple[ModuleTypeUsageEdge, ...] = ()
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        if any(key.schema_version != self.schema_version for key in self.unit_keys):
            raise ValueError("closure unit key schema versions must match")
        units: dict[str, UnitSnapshotKey] = {}
        for key in self.unit_keys:
            previous = units.get(key.unit_key)
            if previous is None:
                units[key.unit_key] = key
            elif previous.digest != key.digest:
                raise ValueError(f"closure contains multiple revisions for unit {key.unit_key!r}")
        object.__setattr__(
            self,
            "unit_keys",
            tuple(sorted(units.values(), key=lambda key: key.digest)),
        )
        object.__setattr__(
            self,
            "module_type_usage_edges",
            tuple(sorted(self.module_type_usage_edges, key=_usage_sort_key)),
        )

    @property
    def digest(self) -> str:
        """The canonical cache digest for this closure."""
        return _digest("closure-snapshot", self.schema_version, _closure_payload(self))


@dataclass(frozen=True, slots=True)
class ProjectSnapshotRevision:
    """An immutable project generation token with explicit proof state.

    The default is ``UNPROVEN`` so omitting a trust decision cannot create a
    proven revision accidentally.
    """

    closure_key: ClosureSnapshotKey
    target_unit_keys: tuple[str, ...] = ()
    proof_state: SnapshotProofState = SnapshotProofState.UNPROVEN
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema_version", _schema_version(self.schema_version))
        if self.closure_key.schema_version != self.schema_version:
            raise ValueError("project revision and closure schema versions must match")
        object.__setattr__(
            self,
            "target_unit_keys",
            tuple(sorted({_required_text(key, "target unit key", fold=True) for key in self.target_unit_keys})),
        )

    @property
    def digest(self) -> str:
        """The public revision token for this project generation."""
        payload: JsonObject = {
            "closure_sha256": self.closure_key.digest,
            "target_unit_keys": _json_list(self.target_unit_keys),
            "proof_state": self.proof_state.value,
            "schema_version": self.schema_version,
        }
        return _digest("project-revision", self.schema_version, payload)


def compute_unit_snapshot_key(
    unit_key: str,
    source: SourceSnapshot | None,
    sidecar: DependencyDeclarations,
    dependency_edges: Iterable[DependencyEdgeSignature],
    exported_definitions: Iterable[ExportedDefinition],
    dependency_order: Sequence[str] = (),
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> UnitSnapshotKey:
    """Build one unit key from an exact source proof and pure fingerprint inputs.

    The source path and stat metadata are intentionally excluded. ``unit_key``
    must be the canonical planned language identity after alias resolution. A
    caller with no exact source proof cannot build a silent empty proof.
    """
    if source is None:
        raise ValueError("an exact SourceSnapshot proof is required")
    version = _schema_version(schema_version)
    return UnitSnapshotKey(
        unit_key=unit_key,
        source_sha256=source.sha256,
        sidecar_fingerprint=compute_sidecar_fingerprint(sidecar, schema_version=version),
        dependency_edges_fingerprint=compute_dependency_edges_fingerprint(
            dependency_edges,
            schema_version=version,
        ),
        export_fingerprint=compute_export_fingerprint(
            exported_definitions,
            dependency_order,
            schema_version=version,
        ),
        schema_version=version,
    )


def compute_unit_analysis_key(
    unit_snapshot: UnitSnapshotKey,
    referenced_boundary: ReferencedBoundaryFingerprint,
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> UnitAnalysisKey:
    """Pair one unit snapshot with the exact boundary used to analyze it."""
    version = _schema_version(schema_version)
    return UnitAnalysisKey(
        unit_snapshot=unit_snapshot,
        referenced_boundary=referenced_boundary,
        schema_version=version,
    )


def compute_closure_snapshot_key(
    unit_keys: Iterable[UnitSnapshotKey],
    module_type_usage_edges: Iterable[ModuleTypeUsageEdge] = (),
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> ClosureSnapshotKey:
    """Build a closure key without traversing or recursing through the graph.

    Every unit key and usage-edge unit key must already use its canonical
    planned identity after alias resolution. This function does not infer
    aliases from paths, file identities, or content.
    """
    version = _schema_version(schema_version)
    return ClosureSnapshotKey(
        unit_keys=tuple(unit_keys),
        module_type_usage_edges=tuple(module_type_usage_edges),
        schema_version=version,
    )


def compute_project_snapshot_revision(
    closure_key: ClosureSnapshotKey,
    target_unit_keys: Sequence[str] = (),
    proof_state: SnapshotProofState = SnapshotProofState.UNPROVEN,
    *,
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> ProjectSnapshotRevision:
    """Build the immutable revision token for one target set and proof state.

    Target keys must use the same canonical planned identities as the closure.
    The default proof state is ``UNPROVEN``. Callers select ``PROVEN`` only
    after every required source proof is present.
    """
    version = _schema_version(schema_version)
    return ProjectSnapshotRevision(
        closure_key=closure_key,
        target_unit_keys=tuple(target_unit_keys),
        proof_state=proof_state,
        schema_version=version,
    )
