"""Tests for the pure pre-ProjectIndex unit load proof keys and input proofs.

The load proof is the cheap lookup identity a fresh process computes before
any project-index construction. These tests use synthetic fully proven inputs
only; no loader wiring is involved. They prove cross-process determinism, that
each input changes only its intended digest component, that no source path,
filesystem artifact identity, Python object ID, or display spelling enters a
digest, that unrelated loaded-set additions leave existing proof keys
unchanged while collision additions change only affected units, and that
missing proofs fail closed.
"""

from __future__ import annotations

import hashlib
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

import sattline_parser.project.snapshot_keys as snapshot_keys
from sattline_parser.names import fold_identifier
from sattline_parser.project.dependencies import DependencyDeclarations
from sattline_parser.project.snapshot_keys import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    UNIT_LOAD_PROOF_SCHEMA_VERSION,
    CompanionProof,
    DeclarationSignature,
    DependencyEdgesFingerprint,
    DependencyEdgeSignature,
    ExportedDefinition,
    LoadedUnitView,
    LoadProofMode,
    RegistryCompositionProof,
    RegistryViewCollision,
    RevisionContextProof,
    SidecarFingerprint,
    UnitInputProof,
    UnitInputProofEntry,
    UnitLoadProofKey,
    compute_companion_proof,
    compute_registry_composition_proof,
    compute_revision_context_proof,
    compute_unit_input_proof,
    compute_unit_load_proof_key,
)
from sattline_parser.project.source_proof import SourceSnapshot
from sattline_parser.revisions import (
    DeclarationKind,
    DeclarationRevisionIdentity,
    RevisionUnitContext,
    UnitKind,
)

_SRC = Path(__file__).resolve().parents[2] / "src"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _source(
    raw: bytes = b"program source",
    *,
    path: str = "/proj/Main.s",
    size: int | None = None,
    mtime_ns: int = 1_000,
    ctime_ns: int = 2_000,
) -> SourceSnapshot:
    return SourceSnapshot(
        path=Path(path),
        size=len(raw) if size is None else size,
        mtime_ns=mtime_ns,
        ctime_ns=ctime_ns,
        sha256=_sha(raw),
    )


def _sidecar(text: str = "LibA\n") -> DependencyDeclarations:
    return DependencyDeclarations.from_text(text)


def _edges_for(unit_key: str, *targets: str) -> tuple[DependencyEdgeSignature, ...]:
    return tuple(
        DependencyEdgeSignature(source_unit_key=unit_key, target_unit_key=target, lookup_ordinal=ordinal)
        for ordinal, target in enumerate(targets)
    )


def _main_units() -> tuple[LoadedUnitView, ...]:
    return (
        LoadedUnitView(unit_key="MAIN", view_key="Main"),
        LoadedUnitView(unit_key="LIBA", view_key="LibA"),
    )


def _load_key(
    unit_key: str = "MAIN",
    *,
    raw: bytes = b"program source",
    path: str = "/proj/Main.s",
    size: int | None = None,
    mtime_ns: int = 1_000,
    ctime_ns: int = 2_000,
    sidecar_text: str = "LibA\n",
    edges: tuple[DependencyEdgeSignature, ...] | None = None,
    lookup_order: tuple[str, ...] = ("LIBA",),
    graphics: CompanionProof | None = None,
    distribution: CompanionProof | None = None,
    mode: LoadProofMode = LoadProofMode.DRAFT,
    strict: bool = True,
    load_graphics: bool = True,
    load_distribution: bool = True,
    owner_key: str = "MAIN",
    library_key: str | None = "LIB",
    unit_kind: UnitKind = UnitKind.PROGRAM,
    loaded_units: tuple[LoadedUnitView, ...] | None = None,
    registry: RegistryCompositionProof | None = None,
    schema_version: int = UNIT_LOAD_PROOF_SCHEMA_VERSION,
) -> UnitLoadProofKey:
    """Build a fully proven synthetic load key; every proof input is overridable."""
    resolved_edges = _edges_for(unit_key, "LIBA") if edges is None else edges
    units = _main_units() if loaded_units is None else loaded_units
    resolved_registry = compute_registry_composition_proof(unit_key, units) if registry is None else registry
    return compute_unit_load_proof_key(
        unit_key,
        _source(raw, path=path, size=size, mtime_ns=mtime_ns, ctime_ns=ctime_ns),
        _sidecar(sidecar_text),
        resolved_edges,
        lookup_order,
        graphics=CompanionProof(present=False) if graphics is None else graphics,
        distribution=CompanionProof(present=False) if distribution is None else distribution,
        mode=mode,
        revision_context=RevisionContextProof(owner_key=owner_key, library_key=library_key, unit_kind=unit_kind),
        registry=resolved_registry,
        strict=strict,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
        schema_version=schema_version,
    )


def _key_for(unit_key: str, loaded_units: tuple[LoadedUnitView, ...]) -> UnitLoadProofKey:
    """Build a minimal fully proven key for an arbitrary unit of *loaded_units*."""
    return _load_key(unit_key=unit_key, owner_key=unit_key, edges=(), lookup_order=(), loaded_units=loaded_units)


def test_load_proof_symbols_are_public_in_the_snapshot_keys_module() -> None:
    expected = {
        "UNIT_LOAD_PROOF_SCHEMA_VERSION",
        "CompanionProof",
        "LoadProofMode",
        "LoadedUnitView",
        "RegistryCompositionProof",
        "RegistryViewCollision",
        "RevisionContextProof",
        "UnitInputProof",
        "UnitInputProofEntry",
        "UnitLoadProofKey",
        "compute_companion_proof",
        "compute_registry_composition_proof",
        "compute_revision_context_proof",
        "compute_unit_input_proof",
        "compute_unit_load_proof_key",
    }
    assert expected <= set(snapshot_keys.__all__)
    assert UNIT_LOAD_PROOF_SCHEMA_VERSION == 1
    assert SNAPSHOT_KEY_SCHEMA_VERSION == 3


def _identity() -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key="MAIN",
        library_key="LIB",
        unit_kind=UnitKind.PROGRAM,
        kind=DeclarationKind.RECORD,
        path_key=("WIDGET",),
        qualified_path_key=(("WIDGET", 0),),
        owner_spelling="Main",
        library_spelling="Lib",
        path_spelling=("Widget",),
    )


def test_snapshot_key_golden_digests_match_schema_v3() -> None:
    """Golden digests of the versioned snapshot-key API."""
    identity = _identity()
    definition = DeclarationSignature(definition_key="def:widget", identity=identity, ordinal=0)
    exported = ExportedDefinition(definition=definition, dependency_ordinal=0)
    source = SourceSnapshot(
        path=Path("/proj/Main.s"),
        size=4,
        mtime_ns=1,
        ctime_ns=2,
        sha256=_sha(b"byte"),
    )
    sidecar = _sidecar("LibA\n")
    edges = _edges_for("Main", "LibA")
    unit = snapshot_keys.compute_unit_snapshot_key("Main", source, sidecar, edges, (exported,), ("LibA",))
    boundary = snapshot_keys.compute_referenced_boundary_fingerprint((exported,), ("def:widget",), ())
    analysis = snapshot_keys.compute_unit_analysis_key(unit, boundary)
    closure = snapshot_keys.compute_closure_snapshot_key((unit,))
    revision = snapshot_keys.compute_project_snapshot_revision(closure, ("Main",))
    assert snapshot_keys.compute_sidecar_fingerprint(sidecar).sha256 == (
        "97b228a786cba006db199f441e9f806f6922a70c9b9a0b331cc7f879682f652b"
    )
    assert snapshot_keys.compute_dependency_edges_fingerprint(edges).sha256 == (
        "b4d3a85b913e1cfeea9ca5e7bb5629f548b4a0bcfd0b5b4df29c7161a4030758"
    )
    assert snapshot_keys.compute_export_fingerprint((exported,), ("LibA",)).sha256 == (
        "2a9e6b8f4ffdfee737a0cfa25fddea60b34ea86ae57ef9a612ef6092fa3ffc4c"
    )
    assert boundary.sha256 == "2aa9a405ceacac950795b958c65b0d26ea84df71188f3c1c2dff22d81eda5e73"
    assert unit.digest == "a5c75d7a285ce8f48b5c3f6cd87c9f4ef3f8372de1af1346c8ce5e55e74a8ad0"
    assert analysis.digest == "4bf617f60e28a20ce8b8aeeec9f13b4018646ef2b40fd21562b054941672dcc8"
    assert closure.digest == "4cf239102b771dbc802f5a30301a60a57cb1b14e189d5ed15d46ac691347aafc"
    assert revision.digest == "29870bd46ed2b81a5a31f65c733426934fb38e8d5b5750c4976709acfc1753e2"


def test_equal_but_distinct_input_graphs_produce_identical_digests() -> None:
    first = _load_key()
    second = _load_key()
    assert first is not second
    assert first.digest == second.digest
    assert len(first.digest) == 64
    assert set(first.digest) <= set("0123456789abcdef")
    first_proof = compute_unit_input_proof((first,))
    second_proof = compute_unit_input_proof((second,))
    assert first_proof is not second_proof
    assert first_proof.digest == second_proof.digest
    assert first_proof == second_proof


def test_load_proof_digest_is_domain_separated_from_snapshot_domains() -> None:
    source = _source(b"byte")
    sidecar = _sidecar("LibA\n")
    edges = _edges_for("Main", "LibA")
    unit = snapshot_keys.compute_unit_snapshot_key("Main", source, sidecar, edges, (), ("LibA",))
    boundary = snapshot_keys.compute_referenced_boundary_fingerprint((), (), ())
    analysis = snapshot_keys.compute_unit_analysis_key(unit, boundary)
    load_proof = _load_key(raw=b"byte")
    digests = {unit.digest, analysis.digest, load_proof.digest}
    assert len(digests) == 3


def test_source_path_and_stat_metadata_are_excluded_from_the_load_proof_digest() -> None:
    base = _load_key()
    relocated = _load_key(path="/elsewhere/Renamed.s", size=999, mtime_ns=1, ctime_ns=2)
    assert base.digest == relocated.digest
    assert base.source_sha256 == relocated.source_sha256


def test_display_spellings_and_file_provenance_are_excluded_from_the_revision_context() -> None:
    written = RevisionUnitContext(
        owner_key="Main",
        owner_spelling="Main",
        library_key="Lib",
        library_spelling="Lib",
        file_name="Main.s",
        source_key="Lib/Main.s",
        unit_kind=UnitKind.PROGRAM,
    )
    respelled = RevisionUnitContext(
        owner_key="MAIN",
        owner_spelling="MAIN",
        library_key="LIB",
        library_spelling="LIB",
        file_name="Renamed.x",
        source_key="LIB/Renamed.x",
        unit_kind=UnitKind.PROGRAM,
    )
    assert compute_revision_context_proof(written) == compute_revision_context_proof(respelled)
    base = _load_key()
    other = compute_unit_load_proof_key(
        "MAIN",
        _source(),
        _sidecar(),
        _edges_for("MAIN", "LIBA"),
        ("LIBA",),
        graphics=CompanionProof(present=False),
        distribution=CompanionProof(present=False),
        mode=LoadProofMode.DRAFT,
        revision_context=compute_revision_context_proof(respelled),
        registry=compute_registry_composition_proof("MAIN", _main_units()),
    )
    assert base.digest == other.digest


def test_unit_key_folding_is_normalized() -> None:
    assert _load_key(unit_key="Main", owner_key="Main").digest == _load_key().digest
    assert _load_key().unit_key == fold_identifier("Main")


def test_each_proof_input_changes_its_own_digest_component() -> None:
    base = _load_key()
    graphics_present = CompanionProof(present=True, sha256=_sha(b"graphics"))
    variants = {
        "source bytes": _load_key(raw=b"changed source"),
        "sidecar": _load_key(sidecar_text="LibA\nLibB\n"),
        "dependency edges": _load_key(edges=_edges_for("MAIN", "LIBA", "LIBB")),
        "dependency lookup order": _load_key(lookup_order=("LIBB", "LIBA")),
        "graphics presence and content": _load_key(graphics=graphics_present),
        "graphics content": _load_key(graphics=CompanionProof(present=True, sha256=_sha(b"other graphics"))),
        "distribution presence and content": _load_key(
            distribution=CompanionProof(present=True, sha256=_sha(b"distribution"))
        ),
        "mode": _load_key(mode=LoadProofMode.OFFICIAL),
        "strict": _load_key(strict=False),
        "load_graphics flag": _load_key(load_graphics=False),
        "load_distribution flag": _load_key(load_distribution=False),
        "revision owner key": _load_key(owner_key="OTHER"),
        "revision library key": _load_key(library_key=None),
        "revision unit kind": _load_key(unit_kind=UnitKind.LIBRARY),
        "registry view key": _load_key(
            loaded_units=(
                LoadedUnitView(unit_key="MAIN", view_key="MainX"),
                LoadedUnitView(unit_key="LIBA", view_key="LibA"),
            )
        ),
        "schema version": _load_key(schema_version=2),
    }
    for label, variant in variants.items():
        assert variant.digest != base.digest, label
    graphics_only = _load_key(load_graphics=False, graphics=CompanionProof(present=True))
    assert graphics_only.digest != _load_key(load_graphics=False).digest
    assert graphics_only.digest != base.digest


def test_set_like_inputs_are_sorted_and_ordered_inputs_retain_order() -> None:
    edge_a = DependencyEdgeSignature(source_unit_key="MAIN", target_unit_key="LIBA", lookup_ordinal=0)
    edge_b = DependencyEdgeSignature(source_unit_key="MAIN", target_unit_key="LIBB", lookup_ordinal=1)
    assert _load_key(edges=(edge_a, edge_b)).digest == _load_key(edges=(edge_b, edge_a)).digest
    assert _load_key(lookup_order=("LIBA", "LIBB")).digest != _load_key(lookup_order=("LIBB", "LIBA")).digest
    units = _main_units()
    assert _load_key(loaded_units=units).digest == _load_key(loaded_units=tuple(reversed(units))).digest
    first = _load_key()
    second = _key_for("LIBA", _main_units())
    assert compute_unit_input_proof((first, second)).digest == compute_unit_input_proof((second, first)).digest


def test_unrelated_loaded_set_additions_leave_existing_proof_keys_unchanged() -> None:
    extended = (
        *_main_units(),
        LoadedUnitView(unit_key="OTHER", view_key="Other"),
        LoadedUnitView(unit_key="LIBB", view_key="LibB"),
    )
    assert _load_key().digest == _load_key(loaded_units=extended).digest
    assert _key_for("LIBA", _main_units()).digest == _key_for("LIBA", extended).digest


def test_collision_additions_change_only_affected_units() -> None:
    # Two spellings that share one str.casefold-normalized registry view key
    # but stay distinct under the language identity fold; the proof records
    # the collision without asserting how the loader registers the units.
    assert "Straße".casefold() == "STRASSE".casefold()
    assert fold_identifier("Straße") != fold_identifier("STRASSE")
    sharp_s = LoadedUnitView(unit_key="STRAßE", view_key="Straße")
    double_s = LoadedUnitView(unit_key="STRASSE", view_key="STRASSE")
    liba = LoadedUnitView(unit_key="LIBA", view_key="LibA")
    other = LoadedUnitView(unit_key="OTHER", view_key="Other")
    base_units = (sharp_s, liba, other)
    collision_units = (sharp_s, double_s, liba, other)

    base_key = _key_for("STRAßE", base_units)
    collision_key = _key_for("STRAßE", collision_units)
    assert base_key.registry.collisions == ()
    assert len(collision_key.registry.collisions) == 1
    collision = collision_key.registry.collisions[0]
    assert collision.view_key == "strasse"
    assert collision.unit_keys == tuple(sorted({fold_identifier("Straße"), fold_identifier("STRASSE")}))
    assert base_key.digest != collision_key.digest

    # The other member of the new collision is affected too.
    assert _key_for("STRASSE", collision_units).registry.collisions == (collision,)

    # Unrelated units keep their proof keys unchanged.
    assert _key_for("LIBA", base_units).digest == _key_for("LIBA", collision_units).digest
    assert _key_for("OTHER", base_units).digest == _key_for("OTHER", collision_units).digest

    # A collision between two other units never touches the proven unit.
    unrelated_collision = (*_main_units(), sharp_s, double_s)
    assert _load_key().digest == _load_key(loaded_units=unrelated_collision).digest


def test_unit_input_proof_maps_canonical_unit_keys_to_full_proof_digests() -> None:
    first = _load_key()
    second = _key_for("LIBA", _main_units())
    proof = compute_unit_input_proof((second, first, first))
    assert [entry.unit_key for entry in proof.entries] == sorted({first.unit_key, second.unit_key})
    assert proof.proof_for("Main") == first.digest
    assert proof.proof_for("LIBA") == second.digest
    assert proof.proof_for("Missing") is None
    assert proof.digest != compute_unit_input_proof((first,)).digest
    changed = _load_key(raw=b"changed source")
    assert compute_unit_input_proof((changed, second)).proof_for("MAIN") == changed.digest
    assert compute_unit_input_proof((changed, second)).digest != proof.digest


def test_missing_proofs_fail_closed() -> None:
    with pytest.raises(ValueError, match="exact SourceSnapshot proof"):
        compute_unit_load_proof_key(
            "MAIN",
            None,
            _sidecar(),
            (),
            (),
            graphics=CompanionProof(present=False),
            distribution=CompanionProof(present=False),
            mode=LoadProofMode.DRAFT,
            revision_context=RevisionContextProof(owner_key="MAIN"),
            registry=compute_registry_composition_proof("MAIN", _main_units()),
        )
    with pytest.raises(ValueError, match="not part of the loaded registry"):
        compute_registry_composition_proof("MAIN", ())
    with pytest.raises(ValueError, match="multiple view keys"):
        compute_registry_composition_proof(
            "MAIN",
            (
                LoadedUnitView(unit_key="MAIN", view_key="Main"),
                LoadedUnitView(unit_key="MAIN", view_key="Other"),
            ),
        )
    with pytest.raises(ValueError, match="not an own edge"):
        _load_key(edges=_edges_for("LIBA", "MAIN"))


def test_companion_presence_and_sha_combinations_are_validated() -> None:
    with pytest.raises(ValueError, match="absent companion"):
        CompanionProof(present=False, sha256=_sha(b"graphics"))
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        CompanionProof(present=True, sha256="abc")
    with pytest.raises(ValueError, match="loaded graphics companion requires a content SHA-256 proof"):
        _load_key(graphics=CompanionProof(present=True))
    with pytest.raises(ValueError, match="graphics content proof requires the graphics load flag"):
        _load_key(load_graphics=False, graphics=CompanionProof(present=True, sha256=_sha(b"graphics")))
    with pytest.raises(ValueError, match="loaded distribution companion requires a content SHA-256 proof"):
        _load_key(distribution=CompanionProof(present=True))
    with pytest.raises(ValueError, match="distribution content proof requires the distribution load flag"):
        _load_key(
            load_distribution=False,
            distribution=CompanionProof(present=True, sha256=_sha(b"distribution")),
        )
    # Presence without content is valid exactly when the load flag is disabled.
    presence_only = _load_key(load_graphics=False, graphics=CompanionProof(present=True))
    assert presence_only.graphics == CompanionProof(present=True)
    assert compute_companion_proof(None, present=False) == CompanionProof(present=False)
    snapshot_proof = compute_companion_proof(_source(b"graphics"), present=True)
    assert snapshot_proof == CompanionProof(present=True, sha256=_sha(b"graphics"))


def test_companion_absence_is_caller_attested_not_model_proven() -> None:
    # Presence is a required keyword-only input with no default: the model
    # guarantees an explicit presence decision, never a derived one, so a
    # caller holding an unresolved presence cannot silently record absence.
    parameter = inspect.signature(compute_companion_proof).parameters["present"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty
    # A content snapshot proves presence; it cannot be discarded to claim absence.
    with pytest.raises(ValueError, match="proves presence"):
        compute_companion_proof(_source(b"graphics"), present=False)
    # An unresolved presence can only be recorded as presence without content,
    # which the load flag validation rejects when contents were loaded.
    with pytest.raises(ValueError, match="loaded graphics companion requires a content SHA-256 proof"):
        _load_key(graphics=compute_companion_proof(None, present=True))
    # Absence is only an explicit caller attestation: the compute path adds no
    # evidence beyond the caller's decision, and the later store or adapter
    # must prove presence from resolved artifact data.
    assert compute_companion_proof(None, present=False) == CompanionProof(present=False)


def test_load_proof_sub_proof_schema_versions_are_validated() -> None:
    base = _load_key()

    def _direct_key(
        sidecar: SidecarFingerprint,
        edges: DependencyEdgesFingerprint,
        schema_version: int,
    ) -> UnitLoadProofKey:
        return UnitLoadProofKey(
            unit_key="MAIN",
            source_sha256=base.source_sha256,
            sidecar_fingerprint=sidecar,
            dependency_edges_fingerprint=edges,
            graphics=CompanionProof(present=False),
            distribution=CompanionProof(present=False),
            mode=LoadProofMode.DRAFT,
            revision_context=RevisionContextProof(owner_key="MAIN"),
            registry=compute_registry_composition_proof("MAIN", _main_units()),
            schema_version=schema_version,
        )

    mismatched_sidecar = SidecarFingerprint(
        sha256=base.sidecar_fingerprint.sha256,
        schema_version=UNIT_LOAD_PROOF_SCHEMA_VERSION,
    )
    mismatched_edges = DependencyEdgesFingerprint(
        sha256=base.dependency_edges_fingerprint.sha256,
        schema_version=UNIT_LOAD_PROOF_SCHEMA_VERSION,
    )
    with pytest.raises(ValueError, match="sidecar fingerprint must use the snapshot key schema version"):
        _direct_key(mismatched_sidecar, base.dependency_edges_fingerprint, UNIT_LOAD_PROOF_SCHEMA_VERSION)
    with pytest.raises(ValueError, match="dependency edges fingerprint must use the snapshot key schema version"):
        _direct_key(base.sidecar_fingerprint, mismatched_edges, UNIT_LOAD_PROOF_SCHEMA_VERSION)
    # The outer load-proof schema version stays independent of the sub-proof
    # versions, in direct construction and through the compute path.
    direct = _direct_key(base.sidecar_fingerprint, base.dependency_edges_fingerprint, 2)
    assert direct.schema_version == 2
    computed = _load_key(schema_version=2)
    assert computed.schema_version == 2
    assert computed.sidecar_fingerprint.schema_version == SNAPSHOT_KEY_SCHEMA_VERSION
    assert computed.dependency_edges_fingerprint.schema_version == SNAPSHOT_KEY_SCHEMA_VERSION
    assert computed.digest != base.digest


def test_registry_composition_fields_are_validated() -> None:
    with pytest.raises(ValueError, match="at least two distinct unit keys"):
        RegistryViewCollision(view_key="main", unit_keys=("MAIN",))
    with pytest.raises(ValueError, match="non-empty string"):
        LoadedUnitView(unit_key="MAIN", view_key="")
    collision = RegistryViewCollision(view_key="main", unit_keys=("LIBA", "LIBB"))
    with pytest.raises(ValueError, match="must share the proof view key"):
        RegistryCompositionProof(view_key="other", collisions=(collision,))
    with pytest.raises(ValueError, match="duplicate registry collision"):
        RegistryCompositionProof(
            view_key="main",
            collisions=(
                collision,
                RegistryViewCollision(view_key="main", unit_keys=("MAIN", "LIBA")),
            ),
        )
    with pytest.raises(ValueError, match="must contain the proven unit key"):
        _load_key(
            loaded_units=_main_units(),
            registry=RegistryCompositionProof(view_key="main", collisions=(collision,)),
        )


def test_invalid_digests_keys_and_schema_versions_are_rejected() -> None:
    base = _load_key()
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        UnitLoadProofKey(
            unit_key="MAIN",
            source_sha256="abc",
            sidecar_fingerprint=base.sidecar_fingerprint,
            dependency_edges_fingerprint=base.dependency_edges_fingerprint,
            graphics=CompanionProof(present=False),
            distribution=CompanionProof(present=False),
            mode=LoadProofMode.DRAFT,
            revision_context=RevisionContextProof(owner_key="MAIN"),
            registry=compute_registry_composition_proof("MAIN", _main_units()),
        )
    with pytest.raises(ValueError, match="non-empty string"):
        RevisionContextProof(owner_key="")
    with pytest.raises(ValueError, match="schema_version"):
        _load_key(schema_version=0)
    with pytest.raises(ValueError, match="schema_version"):
        _load_key(schema_version=True)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        UnitInputProofEntry(unit_key="MAIN", proof_digest="abc")
    with pytest.raises(ValueError, match="schema_version"):
        UnitInputProof(schema_version=0)


def test_unit_input_proof_rejects_conflicting_digests_and_version_mismatch() -> None:
    key = _load_key()
    other_digest = _load_key(raw=b"changed source").digest
    with pytest.raises(ValueError, match="multiple digests for unit"):
        UnitInputProof(
            entries=(
                UnitInputProofEntry(unit_key="MAIN", proof_digest=key.digest),
                UnitInputProofEntry(unit_key="MAIN", proof_digest=other_digest),
            )
        )
    with pytest.raises(ValueError, match="schema versions must match"):
        compute_unit_input_proof((_load_key(schema_version=2),))


def test_existing_optional_int_validation_is_preserved() -> None:
    with pytest.raises(ValueError, match="must be an integer or None"):
        DeclarationSignature(definition_key="def:widget", identity=_identity(), datecode=True)


def test_registry_collision_unit_keys_are_sorted_and_deduplicated() -> None:
    collision = RegistryViewCollision(view_key="Main", unit_keys=("LIBB", "LIBA", "LIBA"))
    assert collision.view_key == "main"
    assert collision.unit_keys == ("LIBA", "LIBB")
    proof = RegistryCompositionProof(view_key="MAIN", collisions=(collision,))
    assert proof.view_key == "main"
    assert proof.collisions == (collision,)


_HASH_SEED_SCRIPT = r"""
import hashlib
from pathlib import Path

from sattline_parser.project.dependencies import DependencyDeclarations
from sattline_parser.project.snapshot_keys import (
    UNIT_LOAD_PROOF_SCHEMA_VERSION,
    CompanionProof,
    DependencyEdgeSignature,
    LoadProofMode,
    LoadedUnitView,
    RevisionContextProof,
    compute_companion_proof,
    compute_registry_composition_proof,
    compute_unit_input_proof,
    compute_unit_load_proof_key,
)
from sattline_parser.project.source_proof import SourceSnapshot
from sattline_parser.revisions import UnitKind

source = SourceSnapshot(
    path=Path("/proj/Main.s"),
    size=4,
    mtime_ns=1,
    ctime_ns=2,
    sha256=hashlib.sha256(b"byte").hexdigest(),
)
sidecar = DependencyDeclarations.from_text("LibA\n")
edges = (
    DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),
    DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1),
)
registry = compute_registry_composition_proof(
    "Main",
    (
        LoadedUnitView(unit_key="Main", view_key="Main"),
        LoadedUnitView(unit_key="LibA", view_key="LibA"),
        LoadedUnitView(unit_key="LibB", view_key="LibB"),
    ),
)
key = compute_unit_load_proof_key(
    "Main",
    source,
    sidecar,
    edges,
    ("LibB", "LibA"),
    graphics=compute_companion_proof(None, present=False),
    distribution=CompanionProof(present=True, sha256=hashlib.sha256(b"dist").hexdigest()),
    mode=LoadProofMode.DRAFT,
    revision_context=RevisionContextProof(owner_key="Main", library_key="Lib", unit_kind=UnitKind.PROGRAM),
    registry=registry,
)
proof = compute_unit_input_proof((key,))
print(UNIT_LOAD_PROOF_SCHEMA_VERSION)
print(key.digest)
print(proof.digest)
print(proof.proof_for("Main"))
print(proof.proof_for("Missing"))
"""


def _working_python() -> str:
    """Return an interpreter that runs ``-c`` scripts in this process environment."""
    candidates = (sys.executable, str(Path(sys.base_prefix) / "bin" / "python3"))
    for candidate in candidates:
        try:
            result = subprocess.run(
                [candidate, "-c", "print(4242)"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.strip() == "4242":
            return candidate
    raise AssertionError("no working python interpreter found for the cross-process check")


def _run_hash_seed_script(seed: str) -> list[str]:
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["PYTHONPATH"] = str(_SRC) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [_working_python(), "-c", _HASH_SEED_SCRIPT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _expected_hash_seed_lines() -> list[str]:
    edges = (
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1),
    )
    registry = compute_registry_composition_proof(
        "Main",
        (
            LoadedUnitView(unit_key="Main", view_key="Main"),
            LoadedUnitView(unit_key="LibA", view_key="LibA"),
            LoadedUnitView(unit_key="LibB", view_key="LibB"),
        ),
    )
    key = compute_unit_load_proof_key(
        "Main",
        _source(b"byte", size=4, mtime_ns=1, ctime_ns=2),
        _sidecar("LibA\n"),
        edges,
        ("LibB", "LibA"),
        graphics=compute_companion_proof(None, present=False),
        distribution=CompanionProof(present=True, sha256=_sha(b"dist")),
        mode=LoadProofMode.DRAFT,
        revision_context=RevisionContextProof(owner_key="Main", library_key="Lib", unit_kind=UnitKind.PROGRAM),
        registry=registry,
    )
    proof = compute_unit_input_proof((key,))
    return [
        str(UNIT_LOAD_PROOF_SCHEMA_VERSION),
        key.digest,
        proof.digest,
        str(proof.proof_for("Main")),
        str(proof.proof_for("Missing")),
    ]


def test_digests_are_identical_across_python_hash_seeds() -> None:
    first = _run_hash_seed_script("0")
    second = _run_hash_seed_script("12345")
    assert first == second
    assert first == _expected_hash_seed_lines()
