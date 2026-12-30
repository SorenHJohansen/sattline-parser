"""Tests for the pure deterministic project snapshot keys."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

import sattline_parser.project
from sattline_parser.project import (
    SNAPSHOT_KEY_SCHEMA_VERSION,
    ClosureSnapshotKey,
    DeclarationPrivacy,
    DeclarationSignature,
    DeclarationTrustState,
    DependencyDeclarations,
    DependencyEdgesFingerprint,
    DependencyEdgeSignature,
    ExportedDefinition,
    ExportFingerprint,
    FieldSignature,
    FormalSignature,
    ModuleTypeUsageEdge,
    NameLookupEntry,
    NameLookupState,
    ProjectSnapshotRevision,
    ReferencedBoundaryFingerprint,
    SidecarFingerprint,
    SnapshotProofState,
    SourceSnapshot,
    TypeOwnerState,
    UnitAnalysisKey,
    UnitSnapshotKey,
    compute_closure_snapshot_key,
    compute_dependency_edges_fingerprint,
    compute_export_fingerprint,
    compute_project_snapshot_revision,
    compute_referenced_boundary_fingerprint,
    compute_sidecar_fingerprint,
    compute_unit_analysis_key,
    compute_unit_snapshot_key,
)
from sattline_parser.revisions import (
    DeclarationKind,
    DeclarationRevisionIdentity,
    RevisionFallbackReason,
    UnitKind,
)


def _identity(
    path_key: tuple[str, ...] = ("Widget",),
    *,
    qualified_path_key: tuple[tuple[str, int], ...] | None = None,
    owner_key: str = "Main",
    library_key: str | None = "Lib",
    unit_kind: UnitKind = UnitKind.PROGRAM,
    kind: DeclarationKind = DeclarationKind.RECORD,
    instance_type_key: str | None = None,
    owner_spelling: str = "Main",
    library_spelling: str | None = "Lib",
    path_spelling: tuple[str, ...] = ("Widget",),
    instance_type_spelling: str | None = None,
) -> DeclarationRevisionIdentity:
    return DeclarationRevisionIdentity(
        owner_key=owner_key,
        library_key=library_key,
        unit_kind=unit_kind,
        kind=kind,
        path_key=path_key,
        qualified_path_key=(
            tuple((segment, 0) for segment in path_key) if qualified_path_key is None else qualified_path_key
        ),
        instance_type_key=instance_type_key,
        owner_spelling=owner_spelling,
        library_spelling=library_spelling,
        path_spelling=path_spelling,
        instance_type_spelling=instance_type_spelling,
    )


def _field(
    name_key: str = "value",
    type_key: str = "Integer",
    *,
    type_owner_key: str | None = None,
    type_owner_state: TypeOwnerState | None = None,
    ordinal: int = 0,
    modifiers: tuple[str, ...] = (),
) -> FieldSignature:
    """Build a field signature; BUILTIN ownership unless a unit owner key is supplied."""
    state = type_owner_state
    if state is None:
        state = TypeOwnerState.UNIT if type_owner_key is not None else TypeOwnerState.BUILTIN
    return FieldSignature(
        name_key=name_key,
        type_key=type_key,
        type_owner_key=type_owner_key,
        type_owner_state=state,
        ordinal=ordinal,
        modifiers=modifiers,
    )


def _formal(
    name_key: str = "speed",
    type_key: str = "Real",
    *,
    type_owner_key: str | None = None,
    type_owner_state: TypeOwnerState | None = None,
    ordinal: int = 0,
    modifiers: tuple[str, ...] = (),
) -> FormalSignature:
    """Build a formal signature; BUILTIN ownership unless a unit owner key is supplied."""
    state = type_owner_state
    if state is None:
        state = TypeOwnerState.UNIT if type_owner_key is not None else TypeOwnerState.BUILTIN
    return FormalSignature(
        name_key=name_key,
        type_key=type_key,
        type_owner_key=type_owner_key,
        type_owner_state=state,
        ordinal=ordinal,
        modifiers=modifiers,
    )


def _declaration(
    definition_key: str = "def:widget",
    *,
    identity: DeclarationRevisionIdentity | None = None,
    ordinal: int = 0,
    datecode: int | None = None,
    effective_datecode: int | None = None,
    trust_state: DeclarationTrustState = DeclarationTrustState.TRUSTED,
    fallback_reasons: tuple[RevisionFallbackReason, ...] = (),
    privacy: DeclarationPrivacy = DeclarationPrivacy.PUBLIC,
    modifiers: tuple[str, ...] = (),
    fields: tuple[FieldSignature, ...] = (),
    formals: tuple[FormalSignature, ...] = (),
) -> DeclarationSignature:
    """Build a clean declaration signature; helpers opt into TRUSTED and PUBLIC explicitly."""
    return DeclarationSignature(
        definition_key=definition_key,
        identity=_identity() if identity is None else identity,
        ordinal=ordinal,
        datecode=datecode,
        effective_datecode=effective_datecode,
        trust_state=trust_state,
        fallback_reasons=fallback_reasons,
        privacy=privacy,
        modifiers=modifiers,
        fields=fields,
        formals=formals,
    )


def _exported(definition: DeclarationSignature, dependency_ordinal: int = 0) -> ExportedDefinition:
    return ExportedDefinition(definition=definition, dependency_ordinal=dependency_ordinal)


def _source(
    raw: bytes,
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
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def _sidecar(text: str = "LibA\n") -> DependencyDeclarations:
    return DependencyDeclarations.from_text(text)


def _unit_key(
    unit_key: str = "Main",
    *,
    raw: bytes = b"program source",
    path: str = "/proj/Main.s",
    size: int | None = None,
    mtime_ns: int = 1_000,
    ctime_ns: int = 2_000,
    sidecar_text: str = "LibA\n",
    edges: tuple[DependencyEdgeSignature, ...] = (),
    definitions: tuple[ExportedDefinition, ...] = (),
    dependency_order: tuple[str, ...] = (),
    schema_version: int = SNAPSHOT_KEY_SCHEMA_VERSION,
) -> UnitSnapshotKey:
    return compute_unit_snapshot_key(
        unit_key,
        _source(raw, path=path, size=size, mtime_ns=mtime_ns, ctime_ns=ctime_ns),
        _sidecar(sidecar_text),
        edges,
        definitions,
        dependency_order,
        schema_version=schema_version,
    )


def _boundary_definitions() -> tuple[ExportedDefinition, ExportedDefinition, ExportedDefinition]:
    return (
        _exported(_declaration("def:a", ordinal=0)),
        _exported(_declaration("def:b", ordinal=1)),
        _exported(_declaration("def:c", ordinal=2)),
    )


def test_snapshot_key_symbols_are_public_through_the_project_surface() -> None:
    expected = {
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
    }
    assert expected <= set(sattline_parser.project.__all__)
    assert SNAPSHOT_KEY_SCHEMA_VERSION == 3


def test_equal_but_distinct_input_graphs_produce_identical_digests() -> None:
    def build() -> tuple[
        SidecarFingerprint,
        DependencyEdgesFingerprint,
        ExportFingerprint,
        ReferencedBoundaryFingerprint,
        UnitSnapshotKey,
        ClosureSnapshotKey,
        ProjectSnapshotRevision,
    ]:
        identity = _identity()
        widget = _exported(
            _declaration(
                "def:widget",
                identity=identity,
                ordinal=0,
                datecode=20260423,
                effective_datecode=20260423,
                privacy=DeclarationPrivacy.PUBLIC,
                modifiers=("visible", "local"),
                fields=(_field("value", "Integer", type_owner_key="Rec", ordinal=0, modifiers=("const",)),),
                formals=(_formal("speed", "Real", ordinal=0),),
            ),
            dependency_ordinal=0,
        )
        gadget = _exported(
            _declaration("def:gadget", identity=_identity(path_key=("Gadget",)), ordinal=1),
            dependency_ordinal=1,
        )
        sidecar = _sidecar("LibA\nLibB\n")
        edges = (
            DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),
            DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1),
        )
        definitions = (widget, gadget)
        dependency_order = ("LibB", "LibA")
        unit = compute_unit_snapshot_key(
            "Main", _source(b"program source"), sidecar, edges, definitions, dependency_order
        )
        closure = compute_closure_snapshot_key(
            (unit,),
            (
                ModuleTypeUsageEdge(
                    source_unit_key="Main",
                    target_unit_key="LibA",
                    module_type_key="def:motor-type",
                    instance_path=("drive",),
                    ordinal=0,
                ),
            ),
        )
        revision = compute_project_snapshot_revision(closure, ("Main", "Lib"))
        boundary = compute_referenced_boundary_fingerprint(
            definitions,
            ("def:widget",),
            (
                NameLookupEntry(
                    name_key="widget",
                    candidate_keys=("def:widget", "def:gadget"),
                    selected_key="def:widget",
                    state=NameLookupState.RESOLVED,
                ),
            ),
            dependency_order,
        )
        return (
            compute_sidecar_fingerprint(sidecar),
            compute_dependency_edges_fingerprint(edges),
            compute_export_fingerprint(definitions, dependency_order),
            boundary,
            unit,
            closure,
            revision,
        )

    first = build()
    second = build()
    for one, two in zip(first, second, strict=True):
        assert one == two
        assert one is not two
    assert first[4].digest == second[4].digest
    assert first[5].digest == second[5].digest
    assert first[6].digest == second[6].digest


def test_set_like_input_order_is_canonicalized() -> None:
    edge_a = DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0)
    edge_b = DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1)
    assert compute_dependency_edges_fingerprint((edge_a, edge_b)) == compute_dependency_edges_fingerprint(
        (edge_b, edge_a)
    )

    first = _exported(_declaration("def:a", ordinal=0))
    second = _exported(_declaration("def:b", ordinal=1))
    assert compute_export_fingerprint((first, second), ("LibA",)) == compute_export_fingerprint(
        (second, first), ("LibA",)
    )

    key_main = _unit_key("Main")
    key_lib = _unit_key("Lib")
    assert (
        compute_closure_snapshot_key((key_main, key_lib)).digest
        == compute_closure_snapshot_key((key_lib, key_main)).digest
    )

    usage_a = ModuleTypeUsageEdge(source_unit_key="Main", target_unit_key="LibA", module_type_key="def:mt", ordinal=0)
    usage_b = ModuleTypeUsageEdge(source_unit_key="Main", target_unit_key="LibB", module_type_key="def:mt", ordinal=1)
    assert (
        compute_closure_snapshot_key((key_main,), (usage_a, usage_b)).digest
        == compute_closure_snapshot_key((key_main,), (usage_b, usage_a)).digest
    )

    closure = compute_closure_snapshot_key((key_main,))
    revision_ba = compute_project_snapshot_revision(closure, ("Lib", "Main", "Main"))
    revision_ab = compute_project_snapshot_revision(closure, ("Main", "Lib"))
    assert revision_ba == revision_ab
    assert revision_ba.digest == revision_ab.digest
    assert revision_ba.target_unit_keys == ("LIB", "MAIN")

    modifiers_shuffled = compute_export_fingerprint(
        (_exported(_declaration("def:a", modifiers=("beta", "alpha", "alpha"))),)
    )
    modifiers_sorted = compute_export_fingerprint((_exported(_declaration("def:a", modifiers=("ALPHA", "BETA"))),))
    assert modifiers_shuffled == modifiers_sorted


def test_field_and_formal_input_order_is_canonicalized_by_ordinal() -> None:
    early = _field("early", "Integer", ordinal=0)
    late = _field("late", "Integer", ordinal=1)
    forward = _declaration("def:a", fields=(early, late))
    backward = _declaration("def:a", fields=(late, early))
    assert forward == backward
    assert compute_export_fingerprint((_exported(forward),)) == compute_export_fingerprint((_exported(backward),))

    formal_early = _formal("early", "Real", ordinal=0)
    formal_late = _formal("late", "Real", ordinal=1)
    assert _declaration("def:a", formals=(formal_early, formal_late)) == _declaration(
        "def:a", formals=(formal_late, formal_early)
    )


def test_dependency_order_and_lookup_candidate_order_are_preserved() -> None:
    definition = _exported(_declaration("def:a"))
    assert compute_export_fingerprint((definition,), ("LibA", "LibB")) != compute_export_fingerprint(
        (definition,), ("LibB", "LibA")
    )
    assert compute_export_fingerprint((definition,), ("liba",)) == compute_export_fingerprint((definition,), ("LIBA",))

    definitions = (_exported(_declaration("def:a")), _exported(_declaration("def:b")))
    forward = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:a", "def:b"),
        selected_key="def:a",
        state=NameLookupState.RESOLVED,
    )
    backward = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:b", "def:a"),
        selected_key="def:a",
        state=NameLookupState.RESOLVED,
    )
    assert compute_referenced_boundary_fingerprint(definitions, (), (forward,)) != (
        compute_referenced_boundary_fingerprint(definitions, (), (backward,))
    )

    other = NameLookupEntry(name_key="gadget", candidate_keys=("def:b",), state=NameLookupState.SHADOWED)
    assert compute_referenced_boundary_fingerprint(definitions, (), (forward, other)) == (
        compute_referenced_boundary_fingerprint(definitions, (), (other, forward))
    )


def test_ordinals_are_preserved() -> None:
    assert compute_export_fingerprint((_exported(_declaration("def:a", ordinal=0)),)) != compute_export_fingerprint(
        (_exported(_declaration("def:a", ordinal=1)),)
    )
    assert compute_export_fingerprint((_exported(_declaration("def:a"), dependency_ordinal=0),)) != (
        compute_export_fingerprint((_exported(_declaration("def:a"), dependency_ordinal=1),))
    )
    field_ordinal_0 = _declaration("def:a", fields=(_field("f", "t", ordinal=0),))
    field_ordinal_1 = _declaration("def:a", fields=(_field("f", "t", ordinal=1),))
    assert compute_export_fingerprint((_exported(field_ordinal_0),)) != compute_export_fingerprint(
        (_exported(field_ordinal_1),)
    )
    formal_ordinal_0 = _declaration("def:a", formals=(_formal("f", "t", ordinal=0),))
    formal_ordinal_1 = _declaration("def:a", formals=(_formal("f", "t", ordinal=1),))
    assert compute_export_fingerprint((_exported(formal_ordinal_0),)) != compute_export_fingerprint(
        (_exported(formal_ordinal_1),)
    )
    edge_ordinal_0 = DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0)
    edge_ordinal_1 = DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=1)
    assert compute_dependency_edges_fingerprint((edge_ordinal_0,)) != compute_dependency_edges_fingerprint(
        (edge_ordinal_1,)
    )


def test_duplicate_field_and_formal_ordinals_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate field ordinal 1"):
        _declaration(
            "def:a",
            fields=(_field("a", "t", ordinal=1), _field("b", "t", ordinal=1)),
        )
    with pytest.raises(ValueError, match="duplicate formal ordinal 2"):
        _declaration(
            "def:a",
            formals=(_formal("a", "t", ordinal=2), _formal("b", "t", ordinal=2)),
        )
    # omitted ordinals default to 0 and collide with each other
    with pytest.raises(ValueError, match="duplicate field ordinal 0"):
        _declaration("def:a", fields=(_field("a", "t"), _field("b", "t")))
    with pytest.raises(ValueError, match="duplicate formal ordinal 0"):
        _declaration("def:a", formals=(_formal("a", "t"), _formal("b", "t")))


def test_source_path_and_stat_metadata_are_excluded_from_the_unit_digest() -> None:
    baseline = _unit_key("Main", raw=b"program source")
    relocated = _unit_key("Main", raw=b"program source", path="/elsewhere/Copy.s", mtime_ns=999_999, ctime_ns=123_456)
    resized = _unit_key("Main", raw=b"program source", size=1)
    assert baseline == relocated == resized
    assert baseline.digest == relocated.digest == resized.digest


def test_source_byte_changes_change_the_unit_digest() -> None:
    original = _unit_key("Main", raw=b"program source")
    same_size_edit = _unit_key("Main", raw=b"program sourcf")
    assert len(b"program source") == len(b"program sourcf")
    assert original.source_sha256 != same_size_edit.source_sha256
    assert original.digest != same_size_edit.digest
    appended = _unit_key("Main", raw=b"program source\n")
    assert appended.digest != original.digest


def test_compute_unit_snapshot_key_rejects_a_missing_source_proof() -> None:
    with pytest.raises(ValueError, match="exact SourceSnapshot proof"):
        compute_unit_snapshot_key("Main", None, _sidecar(), (), ())


def test_unit_key_folding_and_schema_version_change_the_digest() -> None:
    assert _unit_key("Main") == _unit_key("MAIN")
    assert _unit_key("Main").digest == _unit_key("MAIN").digest
    assert _unit_key("Main").digest != _unit_key("Other").digest
    key_v1 = _unit_key("Main", schema_version=1)
    assert key_v1.schema_version == 1
    assert key_v1.sidecar_fingerprint.schema_version == 1
    assert key_v1.dependency_edges_fingerprint.schema_version == 1
    assert key_v1.export_fingerprint.schema_version == 1
    assert key_v1.digest != _unit_key("Main").digest


def test_export_contract_field_changes_change_the_fingerprint() -> None:
    baseline = compute_export_fingerprint(
        (_exported(_declaration("def:a", fields=(_field("value", "Integer", ordinal=0),))),)
    )
    variations = [
        _declaration("def:a"),
        _declaration(
            "def:a",
            fields=(_field("value", "Integer", ordinal=0), _field("extra", "Real", ordinal=1)),
        ),
        _declaration("def:a", fields=(_field("renamed", "Integer", ordinal=0),)),
        _declaration("def:a", fields=(_field("value", "Real", ordinal=0),)),
        _declaration("def:a", fields=(_field("value", "Integer", ordinal=1),)),
        _declaration("def:a", fields=(_field("value", "Integer", ordinal=0, modifiers=("const",)),)),
    ]
    for variation in variations:
        assert compute_export_fingerprint((_exported(variation),)) != baseline


def test_owner_aware_field_types_change_the_fingerprint() -> None:
    builtin = compute_export_fingerprint((_exported(_declaration("def:a", fields=(_field("value", "Integer"),))),))
    unit_owned = compute_export_fingerprint(
        (_exported(_declaration("def:a", fields=(_field("value", "Integer", type_owner_key="RecA"),))),)
    )
    other_owner = compute_export_fingerprint(
        (_exported(_declaration("def:a", fields=(_field("value", "Integer", type_owner_key="RecB"),))),)
    )
    assert builtin != unit_owned
    assert builtin != other_owner
    assert unit_owned != other_owner
    folded_owner = compute_export_fingerprint(
        (_exported(_declaration("def:a", fields=(_field("value", "Integer", type_owner_key="RECA"),))),)
    )
    assert unit_owned == folded_owner
    # the owner state itself is hashed: an unknown owner differs from a builtin owner
    unknown_owner = compute_export_fingerprint(
        (_exported(_declaration("def:a", fields=(FieldSignature(name_key="value", type_key="Integer"),))),)
    )
    assert unknown_owner != builtin


def test_export_contract_formal_changes_change_the_fingerprint() -> None:
    baseline = compute_export_fingerprint(
        (_exported(_declaration("def:a", formals=(_formal("speed", "Real", ordinal=0),))),)
    )
    variations = [
        _declaration("def:a"),
        _declaration("def:a", formals=(_formal("speed", "Integer", ordinal=0),)),
        _declaration("def:a", formals=(_formal("speed", "Real", ordinal=1),)),
        _declaration("def:a", formals=(_formal("speed", "Real", ordinal=0, type_owner_key="RecA"),)),
        _declaration("def:a", formals=(_formal("speed", "Real", ordinal=0, modifiers=("const",)),)),
        _declaration("def:a", formals=(_formal("renamed", "Real", ordinal=0),)),
        # an unknown owner state differs from the baseline builtin owner state
        _declaration("def:a", formals=(FormalSignature(name_key="speed", type_key="Real"),)),
    ]
    for variation in variations:
        assert compute_export_fingerprint((_exported(variation),)) != baseline


def test_privacy_modifiers_datecodes_and_definition_keys_change_the_fingerprint() -> None:
    baseline = compute_export_fingerprint((_exported(_declaration("def:a")),))
    private = compute_export_fingerprint((_exported(_declaration("def:a", privacy=DeclarationPrivacy.PRIVATE)),))
    not_applicable = compute_export_fingerprint(
        (_exported(_declaration("def:a", privacy=DeclarationPrivacy.NOT_APPLICABLE)),)
    )
    unknown = compute_export_fingerprint((_exported(_declaration("def:a", privacy=DeclarationPrivacy.UNKNOWN)),))
    assert len({baseline, private, not_applicable, unknown}) == 4
    assert compute_export_fingerprint((_exported(_declaration("def:a", modifiers=("local",))),)) != baseline
    assert compute_export_fingerprint((_exported(_declaration("def:a", datecode=20260423)),)) != baseline
    assert compute_export_fingerprint((_exported(_declaration("def:a", effective_datecode=20260423)),)) != baseline
    both = compute_export_fingerprint(
        (_exported(_declaration("def:a", datecode=20260423, effective_datecode=20260423)),)
    )
    assert both != compute_export_fingerprint(
        (_exported(_declaration("def:a", datecode=20260423, effective_datecode=20260424)),)
    )
    assert compute_export_fingerprint((_exported(_declaration("def:b")),)) != baseline
    assert compute_export_fingerprint((_exported(_declaration("DEF:A")),)) != baseline


def test_identity_display_spellings_are_excluded_but_identity_keys_are_not() -> None:
    baseline = compute_export_fingerprint((_exported(_declaration("def:a", identity=_identity())),))
    respelled = _identity(owner_spelling="MAIN", library_spelling="LIB", path_spelling=("WIDGET",))
    assert compute_export_fingerprint((_exported(_declaration("def:a", identity=respelled)),)) == baseline
    variations = [
        _identity(owner_key="Other"),
        _identity(library_key=None),
        _identity(library_key="OtherLib"),
        _identity(unit_kind=UnitKind.LIBRARY),
        _identity(kind=DeclarationKind.MODULE),
        _identity(path_key=("Gadget",)),
        _identity(instance_type_key="MotorType"),
    ]
    for variation in variations:
        assert compute_export_fingerprint((_exported(_declaration("def:a", identity=variation)),)) != baseline


def test_declaration_trust_defaults_to_untrusted_and_clean_helpers_opt_in() -> None:
    defaulted = DeclarationSignature(definition_key="def:a", identity=_identity())
    assert defaulted.trust_state is DeclarationTrustState.UNTRUSTED
    assert defaulted.privacy is DeclarationPrivacy.UNKNOWN
    assert defaulted.fallback_reasons == ()
    assert not defaulted.contract_complete
    assert not defaulted.trusted_for_reuse
    trusted = _declaration("def:a")
    assert trusted.trust_state is DeclarationTrustState.TRUSTED
    assert trusted.privacy is DeclarationPrivacy.PUBLIC
    assert trusted.fallback_reasons == ()
    assert trusted.contract_complete
    assert trusted.trusted_for_reuse


def test_trusted_declaration_with_fallback_reasons_is_rejected() -> None:
    with pytest.raises(ValueError, match="trusted declaration cannot have fallback reasons"):
        _declaration(
            "def:a",
            trust_state=DeclarationTrustState.TRUSTED,
            fallback_reasons=(RevisionFallbackReason.CONFLICT,),
        )


@pytest.mark.parametrize(
    "reason",
    list(RevisionFallbackReason),
    ids=[member.value for member in RevisionFallbackReason],
)
def test_every_fallback_reason_is_recorded_and_prevents_reuse(reason: RevisionFallbackReason) -> None:
    declaration = _declaration(
        "def:a",
        trust_state=DeclarationTrustState.UNTRUSTED,
        fallback_reasons=(reason,),
    )
    assert declaration.trust_state is DeclarationTrustState.UNTRUSTED
    assert declaration.fallback_reasons == (reason,)
    assert not declaration.trusted_for_reuse
    baseline = compute_export_fingerprint((_exported(_declaration("def:a")),))
    assert compute_export_fingerprint((_exported(declaration),)) != baseline


def test_fallback_reasons_are_sorted_and_deduplicated() -> None:
    declaration = _declaration(
        "def:a",
        trust_state=DeclarationTrustState.UNTRUSTED,
        fallback_reasons=(
            RevisionFallbackReason.DUPLICATE,
            RevisionFallbackReason.CONFLICT,
            RevisionFallbackReason.DUPLICATE,
        ),
    )
    assert declaration.fallback_reasons == (RevisionFallbackReason.CONFLICT, RevisionFallbackReason.DUPLICATE)
    assert not declaration.trusted_for_reuse


def test_trust_state_changes_the_export_fingerprint() -> None:
    trusted = compute_export_fingerprint((_exported(_declaration("def:a")),))
    untrusted = compute_export_fingerprint(
        (_exported(_declaration("def:a", trust_state=DeclarationTrustState.UNTRUSTED)),)
    )
    assert trusted != untrusted


def test_unknown_privacy_blocks_trust() -> None:
    declaration = _declaration("def:a", privacy=DeclarationPrivacy.UNKNOWN)
    assert declaration.trust_state is DeclarationTrustState.TRUSTED
    assert declaration.privacy is DeclarationPrivacy.UNKNOWN
    assert not declaration.contract_complete
    assert not declaration.trusted_for_reuse
    baseline = compute_export_fingerprint((_exported(_declaration("def:a")),))
    assert compute_export_fingerprint((_exported(declaration),)) != baseline


def test_unknown_field_and_formal_owners_block_trust() -> None:
    unknown_field = FieldSignature(name_key="value", type_key="Integer")
    assert unknown_field.type_owner_state is TypeOwnerState.UNKNOWN
    with_field = _declaration("def:a", fields=(unknown_field,))
    assert not with_field.contract_complete
    assert not with_field.trusted_for_reuse
    unknown_formal = FormalSignature(name_key="speed", type_key="Real")
    assert unknown_formal.type_owner_state is TypeOwnerState.UNKNOWN
    with_formal = _declaration("def:a", formals=(unknown_formal,))
    assert not with_formal.contract_complete
    assert not with_formal.trusted_for_reuse
    baseline = compute_export_fingerprint((_exported(_declaration("def:a", fields=(_field("value", "Integer"),))),))
    assert compute_export_fingerprint((_exported(with_field),)) != baseline


def test_builtin_and_unit_owners_permit_trust_when_otherwise_trusted() -> None:
    declaration = _declaration(
        "def:a",
        fields=(
            _field("builtin_field", "Integer", ordinal=0),
            _field("unit_field", "Rec", type_owner_key="RecA", ordinal=1),
        ),
        formals=(
            _formal("builtin_formal", "Real", ordinal=0),
            _formal("unit_formal", "Rec", type_owner_key="RecA", ordinal=1),
        ),
    )
    assert declaration.contract_complete
    assert declaration.trusted_for_reuse
    not_applicable = _declaration("def:a", privacy=DeclarationPrivacy.NOT_APPLICABLE)
    assert not_applicable.contract_complete
    assert not_applicable.trusted_for_reuse


def test_invalid_type_owner_state_key_combinations_are_rejected() -> None:
    with pytest.raises(ValueError, match="unit type owner requires a type_owner_key"):
        FieldSignature(name_key="value", type_key="Integer", type_owner_state=TypeOwnerState.UNIT)
    with pytest.raises(ValueError, match="cannot have a type_owner_key"):
        FieldSignature(
            name_key="value",
            type_key="Integer",
            type_owner_state=TypeOwnerState.BUILTIN,
            type_owner_key="RecA",
        )
    with pytest.raises(ValueError, match="cannot have a type_owner_key"):
        FieldSignature(
            name_key="value",
            type_key="Integer",
            type_owner_state=TypeOwnerState.UNKNOWN,
            type_owner_key="RecA",
        )
    with pytest.raises(ValueError, match="unit type owner requires a type_owner_key"):
        FormalSignature(name_key="speed", type_key="Real", type_owner_state=TypeOwnerState.UNIT)
    with pytest.raises(ValueError, match="cannot have a type_owner_key"):
        FormalSignature(
            name_key="speed",
            type_key="Real",
            type_owner_state=TypeOwnerState.BUILTIN,
            type_owner_key="RecA",
        )


def test_unrelated_definitions_do_not_change_the_referenced_boundary_digest() -> None:
    definitions = _boundary_definitions()
    baseline = compute_referenced_boundary_fingerprint(definitions, ("def:a",), ())
    changed_unrelated = (
        definitions[0],
        _exported(_declaration("def:b", ordinal=1, privacy=DeclarationPrivacy.PRIVATE)),
        _exported(_declaration("def:c", ordinal=2, datecode=20260423)),
    )
    assert compute_referenced_boundary_fingerprint(changed_unrelated, ("def:a",), ()) == baseline
    extra = (*definitions, _exported(_declaration("def:d", ordinal=3)))
    assert compute_referenced_boundary_fingerprint(extra, ("def:a",), ()) == baseline
    assert compute_referenced_boundary_fingerprint(definitions[:1], ("def:a",), ()) == baseline
    changed_referenced = (
        _exported(_declaration("def:a", ordinal=0, privacy=DeclarationPrivacy.PRIVATE)),
        *definitions[1:],
    )
    assert compute_referenced_boundary_fingerprint(changed_referenced, ("def:a",), ()) != baseline


def test_lookup_candidates_and_selected_keys_join_the_boundary() -> None:
    definitions = _boundary_definitions()
    lookup = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:b",),
        selected_key="def:b",
        state=NameLookupState.RESOLVED,
    )
    baseline = compute_referenced_boundary_fingerprint(definitions, ("def:a",), (lookup,))
    changed_candidate = (
        definitions[0],
        _exported(_declaration("def:b", ordinal=1, privacy=DeclarationPrivacy.PRIVATE)),
        definitions[2],
    )
    assert compute_referenced_boundary_fingerprint(changed_candidate, ("def:a",), (lookup,)) != baseline
    changed_unrelated = (
        definitions[0],
        definitions[1],
        _exported(_declaration("def:c", ordinal=2, privacy=DeclarationPrivacy.PRIVATE)),
    )
    assert compute_referenced_boundary_fingerprint(changed_unrelated, ("def:a",), (lookup,)) == baseline
    selected_only = NameLookupEntry(name_key="widget", selected_key="def:c", state=NameLookupState.RESOLVED)
    selected_baseline = compute_referenced_boundary_fingerprint(definitions, ("def:a",), (selected_only,))
    assert compute_referenced_boundary_fingerprint(changed_unrelated, ("def:a",), (selected_only,)) != selected_baseline


def test_missing_definition_keys_are_explicit_and_hashed() -> None:
    definitions = _boundary_definitions()
    complete = compute_referenced_boundary_fingerprint(definitions, ("def:a",), ())
    missing = compute_referenced_boundary_fingerprint(definitions, ("def:a", "def:missing"), ())
    assert complete.missing_definition_keys == ()
    assert missing.missing_definition_keys == ("def:missing",)
    assert missing.sha256 != complete.sha256
    several = compute_referenced_boundary_fingerprint(definitions, ("def:zeta", "def:missing", "def:zeta"), ())
    assert several.missing_definition_keys == ("def:missing", "def:zeta")
    provided = (*definitions, _exported(_declaration("def:missing", ordinal=3)))
    resolved = compute_referenced_boundary_fingerprint(provided, ("def:a", "def:missing"), ())
    assert resolved.missing_definition_keys == ()
    assert resolved.sha256 != missing.sha256


def test_untrusted_selected_definitions_are_reported_in_the_boundary() -> None:
    trusted_definitions = _boundary_definitions()
    complete = compute_referenced_boundary_fingerprint(trusted_definitions, ("def:a", "def:b"), ())
    assert complete.untrusted_definition_keys == ()
    untrusted_definitions = (
        _exported(_declaration("def:a", ordinal=0, trust_state=DeclarationTrustState.UNTRUSTED)),
        _exported(
            _declaration(
                "def:b",
                ordinal=1,
                trust_state=DeclarationTrustState.UNTRUSTED,
                fallback_reasons=(RevisionFallbackReason.ABSENT_DATECODE,),
            )
        ),
        trusted_definitions[2],
    )
    reported = compute_referenced_boundary_fingerprint(untrusted_definitions, ("def:a", "def:b"), ())
    assert reported.untrusted_definition_keys == ("def:a", "def:b")
    assert reported.missing_definition_keys == ()
    assert reported.sha256 != complete.sha256
    # untrusted definitions outside the selected set are not reported
    narrowed = compute_referenced_boundary_fingerprint(untrusted_definitions, ("def:c",), ())
    assert narrowed.untrusted_definition_keys == ()
    # missing and untrusted keys are reported together
    both = compute_referenced_boundary_fingerprint(untrusted_definitions, ("def:a", "def:missing"), ())
    assert both.missing_definition_keys == ("def:missing",)
    assert both.untrusted_definition_keys == ("def:a",)


def test_incomplete_contracts_are_reported_untrusted_in_the_boundary() -> None:
    complete = _exported(_declaration("def:a", ordinal=0))
    unknown_privacy = _exported(_declaration("def:b", ordinal=1, privacy=DeclarationPrivacy.UNKNOWN))
    unknown_field_owner = _exported(
        _declaration("def:c", ordinal=2, fields=(FieldSignature(name_key="value", type_key="Integer"),))
    )
    definitions = (complete, unknown_privacy, unknown_field_owner)
    reported = compute_referenced_boundary_fingerprint(definitions, ("def:a", "def:b", "def:c"), ())
    assert reported.untrusted_definition_keys == ("def:b", "def:c")
    assert reported.missing_definition_keys == ()
    trusted_only = compute_referenced_boundary_fingerprint(definitions, ("def:a",), ())
    assert trusted_only.untrusted_definition_keys == ()
    assert reported.sha256 != trusted_only.sha256


def test_lookup_state_selection_and_name_change_the_boundary_digest() -> None:
    definitions = _boundary_definitions()
    resolved = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:a",),
        selected_key="def:a",
        state=NameLookupState.RESOLVED,
    )
    baseline = compute_referenced_boundary_fingerprint(definitions, (), (resolved,))
    ambiguous = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:a",),
        selected_key="def:a",
        state=NameLookupState.AMBIGUOUS,
    )
    assert compute_referenced_boundary_fingerprint(definitions, (), (ambiguous,)) != baseline
    unresolved = NameLookupEntry(
        name_key="widget",
        candidate_keys=("def:a",),
        selected_key=None,
        state=NameLookupState.UNRESOLVED,
    )
    assert compute_referenced_boundary_fingerprint(definitions, (), (unresolved,)) != baseline
    renamed = NameLookupEntry(
        name_key="gadget",
        candidate_keys=("def:a",),
        selected_key="def:a",
        state=NameLookupState.RESOLVED,
    )
    assert compute_referenced_boundary_fingerprint(definitions, (), (renamed,)) != baseline
    folded = NameLookupEntry(
        name_key="WIDGET",
        candidate_keys=("def:a",),
        selected_key="def:a",
        state=NameLookupState.RESOLVED,
    )
    assert compute_referenced_boundary_fingerprint(definitions, (), (folded,)) == baseline


def test_sidecar_entry_order_and_facts_change_the_fingerprint() -> None:
    baseline = compute_sidecar_fingerprint(_sidecar("LibA\nLibB\n"))
    assert compute_sidecar_fingerprint(_sidecar("LibB\nLibA\n")) != baseline
    assert compute_sidecar_fingerprint(_sidecar("LibA\nLIBA\n")) != compute_sidecar_fingerprint(_sidecar("LibA\n"))
    assert compute_sidecar_fingerprint(_sidecar(" LibA\n")) != compute_sidecar_fingerprint(_sidecar("LibA\n"))
    assert compute_sidecar_fingerprint(_sidecar("%LIBS%LibA\n")) != compute_sidecar_fingerprint(_sidecar("LibA\n"))


def test_sidecar_spans_and_blank_lines_are_excluded_from_the_fingerprint() -> None:
    compact = compute_sidecar_fingerprint(_sidecar("LibA\nLibB\n"))
    spaced = compute_sidecar_fingerprint(_sidecar("\n\nLibA\n\nLibB\n\n"))
    assert spaced == compact


def test_sidecar_raw_spelling_casing_is_hashed_for_conservative_invalidation() -> None:
    """Written sidecar names are hashed verbatim, so a pure casing edit still invalidates."""
    mixed = _sidecar("Liba\n")
    upper = _sidecar("LIBA\n")
    assert mixed.entries[0].folded_name == upper.entries[0].folded_name
    assert mixed.entries[0].logical_name != upper.entries[0].logical_name
    assert mixed.entries[0].delivered_name != upper.entries[0].delivered_name
    assert compute_sidecar_fingerprint(mixed) != compute_sidecar_fingerprint(upper)


def test_dependency_edge_content_changes_the_fingerprint() -> None:
    baseline = compute_dependency_edges_fingerprint(
        (DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),)
    )
    assert compute_dependency_edges_fingerprint(()) != baseline
    assert (
        compute_dependency_edges_fingerprint(
            (DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=1),)
        )
        != baseline
    )
    assert (
        compute_dependency_edges_fingerprint(
            (DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=0),)
        )
        != baseline
    )
    assert (
        compute_dependency_edges_fingerprint(
            (DependencyEdgeSignature(source_unit_key="Other", target_unit_key="LibA", lookup_ordinal=0),)
        )
        != baseline
    )
    assert (
        compute_dependency_edges_fingerprint(
            (DependencyEdgeSignature(source_unit_key="MAIN", target_unit_key="LIBA", lookup_ordinal=0),)
        )
        == baseline
    )


def test_closure_deduplicates_identical_revisions_of_one_unit() -> None:
    key = _unit_key("Main")
    distinct_but_equal = _unit_key("Main")
    assert key is not distinct_but_equal
    assert key == distinct_but_equal
    single = compute_closure_snapshot_key((key,))
    duplicated = compute_closure_snapshot_key((key, distinct_but_equal))
    assert duplicated.unit_keys == (key,)
    assert duplicated.digest == single.digest
    assert compute_closure_snapshot_key((distinct_but_equal, key)).digest == single.digest


def test_closure_rejects_conflicting_revisions_of_one_unit() -> None:
    original = _unit_key("Main", raw=b"revision one")
    conflicting = _unit_key("Main", raw=b"revision two")
    with pytest.raises(ValueError, match="multiple revisions for unit"):
        compute_closure_snapshot_key((original, conflicting))
    with pytest.raises(ValueError, match="multiple revisions for unit"):
        ClosureSnapshotKey(unit_keys=(original, conflicting))
    with pytest.raises(ValueError, match="multiple revisions for unit"):
        compute_closure_snapshot_key((original, _unit_key("main", raw=b"revision two")))
    other_unit = _unit_key("Lib", raw=b"revision one")
    closure = compute_closure_snapshot_key((original, other_unit))
    assert len(closure.unit_keys) == 2


def test_closure_module_type_usage_edges_change_the_digest() -> None:
    key = _unit_key("Main")
    baseline = compute_closure_snapshot_key((key,)).digest
    edge = ModuleTypeUsageEdge(
        source_unit_key="Main",
        target_unit_key="LibA",
        module_type_key="def:motor-type",
        instance_path=("drive",),
        ordinal=0,
    )
    with_edge = compute_closure_snapshot_key((key,), (edge,))
    assert with_edge.digest != baseline
    variations = [
        ModuleTypeUsageEdge(
            source_unit_key="Main",
            target_unit_key="LibA",
            module_type_key="def:motor-type",
            instance_path=("drive",),
            ordinal=1,
        ),
        ModuleTypeUsageEdge(
            source_unit_key="Main",
            target_unit_key="LibA",
            module_type_key="def:motor-type",
            instance_path=("feed",),
            ordinal=0,
        ),
        ModuleTypeUsageEdge(
            source_unit_key="Main",
            target_unit_key="LibA",
            module_type_key="def:other-type",
            instance_path=("drive",),
            ordinal=0,
        ),
        ModuleTypeUsageEdge(
            source_unit_key="Main",
            target_unit_key="LibB",
            module_type_key="def:motor-type",
            instance_path=("drive",),
            ordinal=0,
        ),
        ModuleTypeUsageEdge(
            source_unit_key="Other",
            target_unit_key="LibA",
            module_type_key="def:motor-type",
            instance_path=("drive",),
            ordinal=0,
        ),
    ]
    for variation in variations:
        assert compute_closure_snapshot_key((key,), (variation,)).digest != with_edge.digest


def test_module_type_key_is_a_verbatim_definition_key_not_a_folded_name() -> None:
    key = _unit_key("Main")
    lower = ModuleTypeUsageEdge(
        source_unit_key="Main",
        target_unit_key="LibA",
        module_type_key="def:motor",
        instance_path=("Drive",),
        ordinal=0,
    )
    case_variant = ModuleTypeUsageEdge(
        source_unit_key="MAIN",
        target_unit_key="LIBA",
        module_type_key="def:Motor",
        instance_path=("drive",),
        ordinal=0,
    )
    # unit keys and instance path segments fold; the definition key is preserved verbatim
    assert lower.source_unit_key == case_variant.source_unit_key
    assert lower.target_unit_key == case_variant.target_unit_key
    assert lower.instance_path == case_variant.instance_path
    assert lower.module_type_key != case_variant.module_type_key
    assert (
        compute_closure_snapshot_key((key,), (lower,)).digest
        != compute_closure_snapshot_key((key,), (case_variant,)).digest
    )
    folded_units = ModuleTypeUsageEdge(
        source_unit_key="MAIN",
        target_unit_key="LIBA",
        module_type_key="def:motor",
        instance_path=("DRIVE",),
        ordinal=0,
    )
    assert (
        compute_closure_snapshot_key((key,), (folded_units,)).digest
        == compute_closure_snapshot_key((key,), (lower,)).digest
    )


def test_revision_defaults_to_unproven_and_explicit_proven_changes_the_digest() -> None:
    closure = compute_closure_snapshot_key((_unit_key("Main"),))
    default_revision = compute_project_snapshot_revision(closure, ("Main",))
    assert default_revision.proof_state is SnapshotProofState.UNPROVEN
    direct_default = ProjectSnapshotRevision(closure_key=closure, target_unit_keys=("Main",))
    assert direct_default.proof_state is SnapshotProofState.UNPROVEN
    assert direct_default == default_revision
    assert direct_default.digest == default_revision.digest
    proven = compute_project_snapshot_revision(closure, ("Main",), SnapshotProofState.PROVEN)
    assert proven.proof_state is SnapshotProofState.PROVEN
    assert proven.digest != default_revision.digest
    explicit_unproven = compute_project_snapshot_revision(closure, ("Main",), SnapshotProofState.UNPROVEN)
    assert explicit_unproven.digest == default_revision.digest


def test_target_set_and_closure_change_the_revision_digest() -> None:
    closure = compute_closure_snapshot_key((_unit_key("Main"),))
    baseline = compute_project_snapshot_revision(closure, ("Main",)).digest
    assert compute_project_snapshot_revision(closure, ("Lib",)).digest != baseline
    assert compute_project_snapshot_revision(closure, ("Main", "Lib")).digest != baseline
    assert compute_project_snapshot_revision(closure, ()).digest != baseline
    other_closure = compute_closure_snapshot_key((_unit_key("Main"), _unit_key("Lib")))
    assert compute_project_snapshot_revision(other_closure, ("Main",)).digest != baseline


def test_unit_analysis_key_equal_but_distinct_inputs_produce_identical_digests() -> None:
    def build() -> UnitAnalysisKey:
        unit = _unit_key("Main", definitions=_boundary_definitions())
        boundary = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a",), ())
        return compute_unit_analysis_key(unit, boundary)

    first = build()
    second = build()
    assert first == second
    assert first is not second
    assert first.digest == second.digest
    assert first.usable


def test_unit_analysis_key_unit_and_boundary_changes_change_the_digest() -> None:
    unit = _unit_key("Main")
    boundary = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a",), ())
    baseline = compute_unit_analysis_key(unit, boundary)
    other_unit = _unit_key("Main", raw=b"other source")
    assert compute_unit_analysis_key(other_unit, boundary).digest != baseline.digest
    other_boundary = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:b",), ())
    assert compute_unit_analysis_key(unit, other_boundary).digest != baseline.digest


def test_unit_analysis_key_usable_flag_and_digest_for_missing_and_untrusted_boundaries() -> None:
    unit = _unit_key("Main")
    clean = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a",), ())
    clean_key = compute_unit_analysis_key(unit, clean)
    assert clean_key.usable
    missing = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a", "def:missing"), ())
    assert missing.missing_definition_keys == ("def:missing",)
    missing_key = compute_unit_analysis_key(unit, missing)
    assert not missing_key.usable
    assert missing_key.digest != clean_key.digest
    untrusted_definitions = (
        _exported(_declaration("def:a", ordinal=0, trust_state=DeclarationTrustState.UNTRUSTED)),
        *_boundary_definitions()[1:],
    )
    untrusted = compute_referenced_boundary_fingerprint(untrusted_definitions, ("def:a",), ())
    assert untrusted.untrusted_definition_keys == ("def:a",)
    untrusted_key = compute_unit_analysis_key(unit, untrusted)
    assert not untrusted_key.usable
    assert untrusted_key.digest != clean_key.digest
    assert untrusted_key.digest != missing_key.digest
    both = compute_referenced_boundary_fingerprint(untrusted_definitions, ("def:a", "def:missing"), ())
    both_key = compute_unit_analysis_key(unit, both)
    assert not both_key.usable
    assert both_key.digest not in {clean_key.digest, missing_key.digest, untrusted_key.digest}


def test_unit_analysis_key_schema_versions_must_match() -> None:
    unit_v1 = _unit_key("Main", schema_version=1)
    unit_v2 = _unit_key("Main")
    boundary_v1 = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a",), (), schema_version=1)
    boundary_v2 = compute_referenced_boundary_fingerprint(_boundary_definitions(), ("def:a",), ())
    # a unit snapshot mismatch is rejected before the boundary is checked
    with pytest.raises(ValueError, match="analysis key and unit snapshot schema versions must match"):
        compute_unit_analysis_key(unit_v1, boundary_v2)
    with pytest.raises(ValueError, match="analysis key and unit snapshot schema versions must match"):
        compute_unit_analysis_key(unit_v2, boundary_v2, schema_version=1)
    with pytest.raises(ValueError, match="analysis key and unit snapshot schema versions must match"):
        UnitAnalysisKey(unit_snapshot=unit_v1, referenced_boundary=boundary_v1)
    # a boundary mismatch is rejected when the unit snapshot version matches
    with pytest.raises(ValueError, match="analysis key and referenced boundary schema versions must match"):
        compute_unit_analysis_key(unit_v2, boundary_v1)
    with pytest.raises(ValueError, match="analysis key and referenced boundary schema versions must match"):
        UnitAnalysisKey(unit_snapshot=unit_v2, referenced_boundary=boundary_v1)
    # consistent version 1 keys are accepted and hash differently from version 2
    key_v1 = compute_unit_analysis_key(unit_v1, boundary_v1, schema_version=1)
    assert key_v1.schema_version == 1
    assert key_v1.usable
    key_v2 = compute_unit_analysis_key(unit_v2, boundary_v2)
    assert key_v2.schema_version == SNAPSHOT_KEY_SCHEMA_VERSION
    assert key_v1.digest != key_v2.digest


def test_unit_snapshot_fingerprint_schema_versions_must_match() -> None:
    with pytest.raises(ValueError, match="schema versions must match"):
        UnitSnapshotKey(
            unit_key="Main",
            source_sha256=hashlib.sha256(b"bytes").hexdigest(),
            sidecar_fingerprint=compute_sidecar_fingerprint(_sidecar(), schema_version=1),
            dependency_edges_fingerprint=compute_dependency_edges_fingerprint((), schema_version=2),
            export_fingerprint=compute_export_fingerprint((), schema_version=1),
            schema_version=1,
        )


def test_closure_and_revision_schema_versions_must_match() -> None:
    key_v1 = _unit_key("Main", schema_version=1)
    with pytest.raises(ValueError, match="schema versions must match"):
        compute_closure_snapshot_key((key_v1,), schema_version=2)
    closure_v1 = compute_closure_snapshot_key((key_v1,), schema_version=1)
    with pytest.raises(ValueError, match="schema versions must match"):
        compute_project_snapshot_revision(closure_v1, schema_version=2)
    with pytest.raises(ValueError, match="schema versions must match"):
        ProjectSnapshotRevision(closure_key=closure_v1, schema_version=2)


@pytest.mark.parametrize("bad_version", [0, -1, 2**32, True])
def test_invalid_schema_versions_are_rejected(bad_version: int) -> None:
    with pytest.raises(ValueError, match="schema_version"):
        compute_sidecar_fingerprint(_sidecar(), schema_version=bad_version)


def test_invalid_digest_text_is_rejected() -> None:
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        SidecarFingerprint(sha256="abc", schema_version=1)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        SidecarFingerprint(sha256="g" * 64, schema_version=1)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        SidecarFingerprint(sha256="A" * 64, schema_version=1)


def test_invalid_ordinals_and_empty_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        FieldSignature(name_key="value", type_key="Integer", ordinal=-1)
    with pytest.raises(ValueError, match="non-negative integer"):
        FieldSignature(name_key="value", type_key="Integer", ordinal=True)
    with pytest.raises(ValueError, match="non-empty string"):
        FieldSignature(name_key="", type_key="Integer")
    with pytest.raises(ValueError, match="non-empty string"):
        _declaration("")
    with pytest.raises(ValueError, match="non-empty string"):
        compute_export_fingerprint((), ("",))


_SRC = Path(__file__).resolve().parents[2] / "src"

_HASH_SEED_SCRIPT = r"""
import hashlib
from pathlib import Path

from sattline_parser.project import (
    DeclarationPrivacy,
    DeclarationSignature,
    DeclarationTrustState,
    DependencyDeclarations,
    DependencyEdgeSignature,
    ExportedDefinition,
    FieldSignature,
    ModuleTypeUsageEdge,
    NameLookupEntry,
    NameLookupState,
    SourceSnapshot,
    TypeOwnerState,
    compute_closure_snapshot_key,
    compute_dependency_edges_fingerprint,
    compute_export_fingerprint,
    compute_project_snapshot_revision,
    compute_referenced_boundary_fingerprint,
    compute_sidecar_fingerprint,
    compute_unit_analysis_key,
    compute_unit_snapshot_key,
)
from sattline_parser.revisions import DeclarationKind, DeclarationRevisionIdentity, UnitKind

identity = DeclarationRevisionIdentity(
    owner_key="Main",
    library_key="Lib",
    unit_kind=UnitKind.PROGRAM,
    kind=DeclarationKind.RECORD,
    path_key=("Widget",),
    qualified_path_key=(("Widget", 0),),
)
alpha = ExportedDefinition(
    definition=DeclarationSignature(
        definition_key="def:alpha",
        identity=identity,
        ordinal=0,
        datecode=7,
        effective_datecode=7,
        trust_state=DeclarationTrustState.TRUSTED,
        privacy=DeclarationPrivacy.PUBLIC,
        modifiers=tuple({"beta", "alpha", "gamma"}),
        fields=(
            FieldSignature(
                name_key="value",
                type_key="Integer",
                type_owner_state=TypeOwnerState.BUILTIN,
                ordinal=0,
            ),
        ),
    ),
    dependency_ordinal=0,
)
beta = ExportedDefinition(
    definition=DeclarationSignature(
        definition_key="def:beta",
        identity=identity,
        ordinal=1,
        trust_state=DeclarationTrustState.TRUSTED,
        privacy=DeclarationPrivacy.PUBLIC,
        modifiers=tuple({"delta"}),
    ),
    dependency_ordinal=1,
)
definitions = tuple({alpha, beta})
source = SourceSnapshot(
    path=Path("/proj/Main.s"),
    size=4,
    mtime_ns=1_000,
    ctime_ns=2_000,
    sha256=hashlib.sha256(b"byte").hexdigest(),
)
sidecar = DependencyDeclarations.from_text("LibA\nLibB\n")
edges = tuple(
    {
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1),
    }
)
dependency_order = ("LibB", "LibA")
unit = compute_unit_snapshot_key("Main", source, sidecar, edges, definitions, dependency_order)
usage = ModuleTypeUsageEdge(
    source_unit_key="Main",
    target_unit_key="LibA",
    module_type_key="def:motor-type",
    instance_path=("drive",),
    ordinal=0,
)
closure = compute_closure_snapshot_key((unit,), (usage,))
boundary = compute_referenced_boundary_fingerprint(
    definitions,
    tuple({"def:beta", "def:alpha", "def:missing"}),
    (
        NameLookupEntry(
            name_key="widget",
            candidate_keys=("def:alpha", "def:beta"),
            selected_key="def:alpha",
            state=NameLookupState.RESOLVED,
        ),
    ),
    dependency_order,
)
analysis = compute_unit_analysis_key(unit, boundary)
revision = compute_project_snapshot_revision(closure, tuple({"Main", "Lib"}))
print(compute_sidecar_fingerprint(sidecar).sha256)
print(compute_dependency_edges_fingerprint(edges).sha256)
print(compute_export_fingerprint(definitions, dependency_order).sha256)
print(boundary.sha256)
print(boundary.missing_definition_keys)
print(boundary.untrusted_definition_keys)
print(unit.digest)
print(closure.digest)
print(revision.digest)
print(analysis.digest)
"""


def _run_hash_seed_script(seed: str) -> list[str]:
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["PYTHONPATH"] = str(_SRC) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", _HASH_SEED_SCRIPT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _expected_hash_seed_lines() -> list[str]:
    identity = _identity()
    alpha = _exported(
        _declaration(
            "def:alpha",
            identity=identity,
            ordinal=0,
            datecode=7,
            effective_datecode=7,
            privacy=DeclarationPrivacy.PUBLIC,
            modifiers=("alpha", "beta", "gamma"),
            fields=(_field("value", "Integer", ordinal=0),),
        ),
        dependency_ordinal=0,
    )
    beta = _exported(
        _declaration("def:beta", identity=identity, ordinal=1, modifiers=("delta",)),
        dependency_ordinal=1,
    )
    definitions = (alpha, beta)
    sidecar = _sidecar("LibA\nLibB\n")
    edges = (
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibA", lookup_ordinal=0),
        DependencyEdgeSignature(source_unit_key="Main", target_unit_key="LibB", lookup_ordinal=1),
    )
    dependency_order = ("LibB", "LibA")
    unit = compute_unit_snapshot_key("Main", _source(b"byte"), sidecar, edges, definitions, dependency_order)
    usage = ModuleTypeUsageEdge(
        source_unit_key="Main",
        target_unit_key="LibA",
        module_type_key="def:motor-type",
        instance_path=("drive",),
        ordinal=0,
    )
    closure = compute_closure_snapshot_key((unit,), (usage,))
    boundary = compute_referenced_boundary_fingerprint(
        definitions,
        ("def:alpha", "def:beta", "def:missing"),
        (
            NameLookupEntry(
                name_key="widget",
                candidate_keys=("def:alpha", "def:beta"),
                selected_key="def:alpha",
                state=NameLookupState.RESOLVED,
            ),
        ),
        dependency_order,
    )
    analysis = compute_unit_analysis_key(unit, boundary)
    revision = compute_project_snapshot_revision(closure, ("Lib", "Main"))
    return [
        compute_sidecar_fingerprint(sidecar).sha256,
        compute_dependency_edges_fingerprint(edges).sha256,
        compute_export_fingerprint(definitions, dependency_order).sha256,
        boundary.sha256,
        str(boundary.missing_definition_keys),
        str(boundary.untrusted_definition_keys),
        unit.digest,
        closure.digest,
        revision.digest,
        analysis.digest,
    ]


def test_digests_are_identical_across_python_hash_seeds() -> None:
    first = _run_hash_seed_script("0")
    second = _run_hash_seed_script("12345")
    assert first == second
    assert first == _expected_hash_seed_lines()
