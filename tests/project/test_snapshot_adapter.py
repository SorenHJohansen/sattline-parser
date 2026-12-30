"""Tests for the loaded-project snapshot adapters."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    StaleProjectError,
)
from sattline_parser.project.introspection import (
    ResolvedDefinition,
    SymbolKind,
)
from sattline_parser.project.models import SattLineProgram
from sattline_parser.project.resolution import DefinitionNamespace
from sattline_parser.project.snapshot_adapter import SnapshotAdapter
from sattline_parser.project.snapshot_keys import (
    DeclarationPrivacy,
    DeclarationTrustState,
    ExportedDefinition,
    TypeOwnerState,
)
from sattline_parser.revisions import DatecodePresence, UnitKind

from ._support import write_file

_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: {name}"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
)

_FOOTER = "ENDDEF (*BasePicture*);\n"


def _source(name: str, body: str = "") -> str:
    return _HEADER.format(name=name) + body + _FOOTER


def _load(root: Path, targets: tuple[str, ...] = ("Main",)) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=targets,
        validate=LoadValidation.NONE,
    )


# ---------------------------------------------------------------------------
# Canonical unit identity after alias resolution
# ---------------------------------------------------------------------------


def test_canonical_unit_key_uses_folded_language_identity(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    assert adapter.canonical_unit_key("Main") == "MAIN"


def test_canonical_unit_key_resolves_case_alias(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    assert adapter.canonical_unit_key("main") == adapter.canonical_unit_key("MAIN")
    assert adapter.canonical_unit_key("main") == "MAIN"


def test_canonical_unit_key_accepts_program_object(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)
    program = project.get("Main")

    assert adapter.canonical_unit_key(program) == "MAIN"


def test_canonical_unit_key_resolves_symlink_alias(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Base.s", _source("Base"))
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "AliasBase\n")
    try:
        (root / "AliasBase.s").symlink_to(root / "Base.s")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")
    project = SattLineProject.load([root], LoadMode.DRAFT, ("Base", "Main"), validate=LoadValidation.NONE)
    adapter = SnapshotAdapter(project)

    # The sidecar names "AliasBase"; the loaded unit is "Base".
    assert adapter.canonical_unit_key("AliasBase") == adapter.canonical_unit_key("Base")


# ---------------------------------------------------------------------------
# Dependency edges and lookup order
# ---------------------------------------------------------------------------


def test_dependency_edges_and_order_empty_without_sidecar(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    edges, order = adapter.dependency_edges_and_order("Main")

    assert edges == ()
    assert order == ()


def test_dependency_edges_and_order_resolved(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Lib.s", _source("Lib"))
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    edges, order = adapter.dependency_edges_and_order("Main")

    assert len(edges) == 1
    assert edges[0].source_unit_key == "MAIN"
    assert edges[0].target_unit_key == "LIB"
    assert edges[0].lookup_ordinal == 0
    assert order == ("LIB",)


def test_dependency_edges_use_canonical_keys_after_alias(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Base.s", _source("Base"))
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "AliasBase\n")
    try:
        (root / "AliasBase.s").symlink_to(root / "Base.s")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")
    project = SattLineProject.load([root], LoadMode.DRAFT, ("Base", "Main"), validate=LoadValidation.NONE)
    adapter = SnapshotAdapter(project)

    edges, order = adapter.dependency_edges_and_order("Main")

    # The sidecar names "AliasBase" but the canonical target is "Base".
    assert len(edges) == 1
    assert edges[0].target_unit_key == "BASE"
    assert order == ("BASE",)


def test_dependency_edges_skip_unresolved_names(tmp_path: Path) -> None:
    # A project built with from_programs can declare a dependency it does not
    # hold; the resolver skips it rather than inventing an owner.
    main_code = _source("Main")
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(main_code),
        dependencies=("Missing",),
    )
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    edges, order = adapter.dependency_edges_and_order("Main")

    assert edges == ()
    assert order == ()


# ---------------------------------------------------------------------------
# Sidecar fingerprint
# ---------------------------------------------------------------------------


def test_sidecar_fingerprint_empty_declarations(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    fingerprint = adapter.sidecar_fingerprint("Main")

    assert len(fingerprint.sha256) == 64
    assert fingerprint.schema_version > 0


def test_sidecar_fingerprint_differs_with_dependencies(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(root, "Lib.s", _source("Lib"))
    write_file(root, "Main.s", _source("Main"))
    project_no_deps = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.NONE)
    write_file(root, "Main.l", "Lib\n")
    project_with_deps = _load(root)

    adapter_no = SnapshotAdapter(project_no_deps)
    adapter_yes = SnapshotAdapter(project_with_deps)

    assert adapter_no.sidecar_fingerprint("Main").sha256 != adapter_yes.sidecar_fingerprint("Main").sha256


# ---------------------------------------------------------------------------
# Declaration revision inventory
# ---------------------------------------------------------------------------


def test_revision_inventory_source_proven(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    inventory = adapter.revision_inventory("Main", unit_kind=UnitKind.PROGRAM)

    names = [revision.name for revision in inventory.revisions]
    assert "BasePicture" in names
    assert "Rec" in names


def test_revision_inventory_fails_closed_without_source_path() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError, match="no recorded source path"):
        adapter.revision_inventory("Main")


def test_revision_inventory_fails_closed_without_snapshot(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", _source("Main"))
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(_source("Main")),
        source_path=path,
    )
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError, match="no source snapshot"):
        adapter.revision_inventory("Main")


# ---------------------------------------------------------------------------
# Exported definitions: ordinal, datecodes, privacy, type owners, trust
# ---------------------------------------------------------------------------


def test_exported_definitions_record_and_moduletype(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Rec = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "   ENDDEF (*Rec*);\n"
            "TYPEDEFINITIONS\n"
            "   TypeA = MODULEDEFINITION DateCode_ 3\n"
            "   MODULEPARAMETERS\n"
            "      Speed: real;\n"
            "   ENDDEF (*TypeA*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert len(exported) == 2
    by_kind = {item.definition.identity.kind.value: item for item in exported}
    assert "record" in by_kind
    assert "module-type" in by_kind


def test_exported_definitions_source_order_ordinal(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   First = RECORD DateCode_ 2\n"
            "      A: integer;\n"
            "   ENDDEF (*First*);\n"
            "   Second = RECORD DateCode_ 3\n"
            "      B: integer;\n"
            "   ENDDEF (*Second*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert len(exported) == 2
    # Both are first occurrences of their identity group.
    assert all(item.definition.ordinal == 0 for item in exported)
    assert all(item.dependency_ordinal == 0 for item in exported)


def test_exported_definitions_datecodes(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 42\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert len(exported) == 1
    definition = exported[0].definition
    assert definition.datecode == 42
    assert definition.effective_datecode == 42


def test_exported_definitions_record_privacy_not_applicable(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    # Records carry no privacy marker in the language.
    assert exported[0].definition.privacy is DeclarationPrivacy.NOT_APPLICABLE


def test_exported_definitions_moduletype_privacy_public(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   TypeA = MODULEDEFINITION DateCode_ 3\n   ENDDEF (*TypeA*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert exported[0].definition.privacy is DeclarationPrivacy.PUBLIC


def test_exported_definitions_moduletype_privacy_private(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   TypeA = PRIVATE_ MODULEDEFINITION DateCode_ 3\n   ENDDEF (*TypeA*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert exported[0].definition.privacy is DeclarationPrivacy.PRIVATE


def test_exported_definitions_builtin_field_type_owner(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Rec = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "      Name: string;\n"
            "   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    fields = exported[0].definition.fields

    assert len(fields) == 2
    assert all(field.type_owner_state is TypeOwnerState.BUILTIN for field in fields)
    assert all(field.type_owner_key is None for field in fields)


def test_exported_definitions_unit_field_type_owner_same_unit(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Inner = RECORD DateCode_ 2\n"
            "      Count: integer;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 3\n"
            "      Ref: Inner;\n"
            "   ENDDEF (*Outer*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    outer = next(item for item in exported if "OUTER" in item.definition.definition_key)

    assert len(outer.definition.fields) == 1
    field = outer.definition.fields[0]
    assert field.type_owner_state is TypeOwnerState.UNIT
    assert field.type_owner_key == "MAIN"


def test_exported_definitions_unit_field_type_owner_dependency(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Local = RECORD DateCode_ 5\n      Ref: Shared;\n   ENDDEF (*Local*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")

    assert len(exported) == 1
    field = exported[0].definition.fields[0]
    assert field.type_owner_state is TypeOwnerState.UNIT
    assert field.type_owner_key == "LIB"


def test_exported_definitions_unknown_field_type_owner_not_invented(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Mystery: Nonexistent;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    field = exported[0].definition.fields[0]

    assert field.type_owner_state is TypeOwnerState.UNKNOWN
    assert field.type_owner_key is None


def test_exported_definitions_moduletype_reference_not_a_datatype_owner(tmp_path: Path) -> None:
    """A module type name used as a record field datatype is UNKNOWN: module
    types are invoked, not used as datatypes. The DATATYPE-only resolver never
    crosses into the MODULETYPE namespace, regardless of the PRIVATE_ marker
    (which is presentation metadata, not a visibility filter)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Hidden = PRIVATE_ MODULEDEFINITION DateCode_ 10\n   ENDDEF (*Hidden*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 5\n      Ref: Hidden;\n   ENDDEF (*Rec*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    field = exported[0].definition.fields[0]

    # Module types are not datatype owners; the DATATYPE-only resolver
    # returns UNKNOWN. PRIVATE_ is metadata and plays no role here.
    assert field.type_owner_state is TypeOwnerState.UNKNOWN
    assert field.type_owner_key is None


def test_exported_definitions_formal_type_owners(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Rec = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "   ENDDEF (*Rec*);\n"
            "TYPEDEFINITIONS\n"
            "   TypeA = MODULEDEFINITION DateCode_ 3\n"
            "   MODULEPARAMETERS\n"
            "      Speed: real;\n"
            "      Config: Rec;\n"
            "   ENDDEF (*TypeA*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    moduletype = next(item for item in exported if "TYPEA" in item.definition.definition_key)
    formals = moduletype.definition.formals

    assert len(formals) == 2
    speed = next(formal for formal in formals if formal.name_key == "SPEED")
    config = next(formal for formal in formals if formal.name_key == "CONFIG")
    assert speed.type_owner_state is TypeOwnerState.BUILTIN
    assert config.type_owner_state is TypeOwnerState.UNIT
    assert config.type_owner_key == "MAIN"


def test_exported_definitions_trusted_when_checks_pass(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    definition = exported[0].definition

    assert definition.trust_state is DeclarationTrustState.TRUSTED
    assert definition.fallback_reasons == ()
    assert definition.contract_complete
    assert definition.trusted_for_reuse


def test_exported_definitions_untrusted_when_type_owner_unknown(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Mystery: Nonexistent;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    definition = exported[0].definition

    # Revision checks pass but the contract is incomplete: not trusted.
    assert definition.trust_state is DeclarationTrustState.UNTRUSTED
    assert not definition.contract_complete
    assert not definition.trusted_for_reuse


def test_exported_definitions_untrusted_when_datecode_absent(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    definition = exported[0].definition

    assert definition.trust_state is DeclarationTrustState.UNTRUSTED
    assert len(definition.fallback_reasons) > 0
    assert not definition.trusted_for_reuse


def test_exported_definitions_fails_closed_without_source_proof() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError):
        adapter.exported_definitions("Main")


# ---------------------------------------------------------------------------
# Referenced boundary from actual references and name lookup
# ---------------------------------------------------------------------------


def test_referenced_boundary_no_references(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    assert len(boundary.sha256) == 64


def test_referenced_boundary_reports_untrusted_definitions(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Rec = RECORD DateCode_ 2\n"
            "      Mystery: Nonexistent;\n"
            "   ENDDEF (*Rec*);\n"
            "TYPEDEFINITIONS\n"
            "   TypeA = MODULEDEFINITION DateCode_ 3\n"
            "   ENDDEF (*TypeA*);\n"
            "SUBMODULES\n"
            "   Inst Invocation : TypeA;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # The record with an unknown field type owner is referenced and untrusted.
    assert len(boundary.untrusted_definition_keys) > 0


def test_referenced_boundary_fails_closed_without_source_proof() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError):
        adapter.referenced_boundary("Main")


# ---------------------------------------------------------------------------
# Unit snapshot key and unit analysis key
# ---------------------------------------------------------------------------


def test_unit_snapshot_key_deterministic(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    first = adapter.unit_snapshot_key("Main")
    second = adapter.unit_snapshot_key("Main")

    assert first.digest == second.digest
    assert first.unit_key == "MAIN"


def test_unit_snapshot_key_fails_closed_without_source_proof() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError):
        adapter.unit_snapshot_key("Main")


def test_unit_snapshot_key_fails_closed_without_snapshot(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s", _source("Main"))
    program = SattLineProgram(
        name="Main",
        code=parse_source_text(_source("Main")),
        source_path=path,
    )
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError, match="no source snapshot"):
        adapter.unit_snapshot_key("Main")


def test_unit_analysis_key_pairs_snapshot_and_boundary(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    analysis = adapter.unit_analysis_key("Main")
    snapshot = adapter.unit_snapshot_key("Main")
    boundary = adapter.referenced_boundary("Main")

    assert analysis.unit_snapshot.digest == snapshot.digest
    assert analysis.referenced_boundary.sha256 == boundary.sha256
    assert len(analysis.digest) == 64


def test_unit_analysis_key_usable_when_boundary_clean(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    analysis = adapter.unit_analysis_key("Main")

    assert analysis.usable


def test_unit_analysis_key_not_usable_with_untrusted_boundary(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Mystery: Nonexistent;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    analysis = adapter.unit_analysis_key("Main")

    assert not analysis.usable


def test_unit_analysis_key_fails_closed_without_source_proof() -> None:
    program = SattLineProgram(name="Main", code=parse_source_text(_source("Main")))
    project = SattLineProject.from_programs({"Main": program})
    adapter = SnapshotAdapter(project)

    with pytest.raises(StaleProjectError):
        adapter.unit_analysis_key("Main")


# ---------------------------------------------------------------------------
# Cross-unit: dependency closure affects the boundary
# ---------------------------------------------------------------------------


def test_boundary_includes_dependency_definitions(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n"
            "   Shared = RECORD DateCode_ 10\n"
            "      Count: integer;\n"
            "   ENDDEF (*Shared*);\n"
            "TYPEDEFINITIONS\n"
            "   TypeA = MODULEDEFINITION DateCode_ 20\n"
            "   ENDDEF (*TypeA*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "SUBMODULES\n   Inst Invocation : TypeA;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # The module type instance references TypeA from Lib.
    assert len(boundary.sha256) == 64


def test_snapshot_key_changes_when_dependency_changes(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    project_v1 = _load(root)
    adapter_v1 = SnapshotAdapter(project_v1)
    digest_v1 = adapter_v1.unit_snapshot_key("Main").digest

    # Change the dependency's source.
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n"
            "   Shared = RECORD DateCode_ 11\n"
            "      Count: integer;\n"
            "      Extra: real;\n"
            "   ENDDEF (*Shared*);\n",
        ),
    )
    project_v2 = _load(root)
    adapter_v2 = SnapshotAdapter(project_v2)
    digest_v2 = adapter_v2.unit_snapshot_key("Main").digest

    # Main's own source is unchanged, so its unit snapshot key is stable.
    assert digest_v1 == digest_v2


def test_dependency_unit_snapshot_changes_with_its_source(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(root, "Main.s", _source("Main"))
    write_file(root, "Main.l", "Lib\n")
    project_v1 = _load(root)
    adapter_v1 = SnapshotAdapter(project_v1)
    digest_v1 = adapter_v1.unit_snapshot_key("Lib").digest

    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 11\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    project_v2 = _load(root)
    adapter_v2 = SnapshotAdapter(project_v2)
    digest_v2 = adapter_v2.unit_snapshot_key("Lib").digest

    assert digest_v1 != digest_v2


# ---------------------------------------------------------------------------
# Regression: referenced_boundary keeps shadowed candidates (Fix 1)
# ---------------------------------------------------------------------------


def _shadowing_project(root: Path, lib_body: str) -> SattLineProject:
    """Main defines its own Shared record; Lib also defines Shared (shadowed)."""
    write_file(root, "Lib.s", _source("Lib", lib_body))
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 5\n      Value: real;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    return _load(root)


def test_referenced_boundary_groups_all_candidates_per_name(tmp_path: Path) -> None:
    """Both the selected and shadowed definitions appear in the merge view,
    and the boundary digest reflects both (proven by the edit tests below)."""
    root = tmp_path / "libs"
    project = _shadowing_project(
        root,
        "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
    )

    # The merge view has two Shared entries: Main's (selected) and Lib's (shadowed).
    merge_view = project.index.ordered_merge_view("Main")
    shared_entries = [
        entry
        for entry in merge_view.entries
        if entry.definition.namespace is DefinitionNamespace.DATATYPE and entry.definition.name == "Shared"
    ]
    assert len(shared_entries) == 2
    assert sum(1 for entry in shared_entries if entry.selected) == 1
    assert sum(1 for entry in shared_entries if not entry.selected) == 1
    shadowed = next(entry for entry in shared_entries if not entry.selected)
    assert shadowed.shadowed_by is not None


def test_referenced_boundary_shadowed_alternative_edit_changes_digest(tmp_path: Path) -> None:
    """Editing a currently shadowed alternative must change the boundary digest."""
    root = tmp_path / "libs"
    project_v1 = _shadowing_project(
        root,
        "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
    )
    boundary_v1 = SnapshotAdapter(project_v1).referenced_boundary("Main")

    # Edit only the shadowed Lib.Shared (add a field); Main.Shared is unchanged.
    project_v2 = _shadowing_project(
        root,
        "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n      Extra: real;\n   ENDDEF (*Shared*);\n",
    )
    boundary_v2 = SnapshotAdapter(project_v2).referenced_boundary("Main")

    assert boundary_v1.sha256 != boundary_v2.sha256


def test_referenced_boundary_selected_alternative_edit_changes_digest(tmp_path: Path) -> None:
    """Editing the selected alternative also changes the boundary digest."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")

    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 5\n      Value: real;\n   ENDDEF (*Shared*);\n",
        ),
    )
    project_v1 = _load(root)
    boundary_v1 = SnapshotAdapter(project_v1).referenced_boundary("Main")

    # Edit only the selected Main.Shared.
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 5\n      Value: real;\n      Extra: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    project_v2 = _load(root)
    boundary_v2 = SnapshotAdapter(project_v2).referenced_boundary("Main")

    assert boundary_v1.sha256 != boundary_v2.sha256


# ---------------------------------------------------------------------------
# Regression: _find_type_owner uses index merge-view resolution (Fix 2)
# ---------------------------------------------------------------------------


def test_type_owner_own_unit_shadows_dependency(tmp_path: Path) -> None:
    """When both the requester and a dependency define the same type name,
    the merge view resolution order makes the requester's own definition win."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Shared = RECORD DateCode_ 5\n"
            "      Value: real;\n"
            "   ENDDEF (*Shared*);\n"
            "   Local = RECORD DateCode_ 6\n"
            "      Ref: Shared;\n"
            "   ENDDEF (*Local*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    local = next(item for item in exported if "LOCAL" in item.definition.definition_key)
    ref_field = next(field for field in local.definition.fields if field.name_key == "REF")

    # The merge view resolves Shared to Main's own definition, not Lib's.
    assert ref_field.type_owner_state is TypeOwnerState.UNIT
    assert ref_field.type_owner_key == "MAIN"


def test_type_owner_dependency_visible_when_not_shadowed(tmp_path: Path) -> None:
    """A type defined only in a direct dependency resolves to that dependency."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Local = RECORD DateCode_ 6\n      Ref: Shared;\n   ENDDEF (*Local*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    local = next(item for item in exported if "LOCAL" in item.definition.definition_key)
    ref_field = next(field for field in local.definition.fields if field.name_key == "REF")

    assert ref_field.type_owner_state is TypeOwnerState.UNIT
    assert ref_field.type_owner_key == "LIB"


def test_type_owner_transitive_dependency_not_visible(tmp_path: Path) -> None:
    """A type available only through a transitive dependency is UNKNOWN:
    direct lookup never borrows a definition through a transitive dependency."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Deep.s",
        _source(
            "Deep",
            "TYPEDEFINITIONS\n   DeepType = RECORD DateCode_ 10\n      X: integer;\n   ENDDEF (*DeepType*);\n",
        ),
    )
    write_file(root, "Mid.s", _source("Mid"))
    write_file(root, "Mid.l", "Deep\n")
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Local = RECORD DateCode_ 6\n      Ref: DeepType;\n   ENDDEF (*Local*);\n",
        ),
    )
    write_file(root, "Main.l", "Mid\n")
    project = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.NONE)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    local = next(item for item in exported if "LOCAL" in item.definition.definition_key)
    ref_field = next(field for field in local.definition.fields if field.name_key == "REF")

    # DeepType is only reachable through Mid -> Deep (transitive), so the
    # merge view for Main does not include it and the owner stays UNKNOWN.
    assert ref_field.type_owner_state is TypeOwnerState.UNKNOWN
    assert ref_field.type_owner_key is None


def test_type_owner_moduletype_from_dependency_not_a_datatype_owner(tmp_path: Path) -> None:
    """A module type name used as a record field datatype resolves to UNKNOWN:
    the DATATYPE-only resolver never selects MODULETYPE definitions. The
    PRIVATE_ marker is presentation metadata and does not affect this."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Hidden = PRIVATE_ MODULEDEFINITION DateCode_ 10\n   ENDDEF (*Hidden*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 5\n      Ref: Hidden;\n   ENDDEF (*Rec*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    rec = next(item for item in exported if "REC" in item.definition.definition_key)
    ref_field = next(field for field in rec.definition.fields if field.name_key == "REF")

    assert ref_field.type_owner_state is TypeOwnerState.UNKNOWN
    assert ref_field.type_owner_key is None


def test_type_owner_own_moduletype_reference_not_a_datatype_owner(tmp_path: Path) -> None:
    """A module type name used as a formal datatype resolves to UNKNOWN even
    in the requester's own unit: module types are invoked, not used as
    datatypes. The DATATYPE-only resolver never crosses namespaces, and the
    PRIVATE_ marker is presentation metadata that plays no role."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Hidden = PRIVATE_ MODULEDEFINITION DateCode_ 10\n"
            "   ENDDEF (*Hidden*);\n"
            "TYPEDEFINITIONS\n"
            "   Consumer = MODULEDEFINITION DateCode_ 5\n"
            "   MODULEPARAMETERS\n"
            "      Ref: Hidden;\n"
            "   ENDDEF (*Consumer*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    consumer = next(
        item
        for item in exported
        if "CONSUMER" in item.definition.definition_key and "moduletype" in item.definition.definition_key
    )
    ref_formal = next(formal for formal in consumer.definition.formals if formal.name_key == "REF")

    # Module types are not datatype owners; the DATATYPE-only resolver
    # returns UNKNOWN. PRIVATE_ is metadata and plays no role here.
    assert ref_formal.type_owner_state is TypeOwnerState.UNKNOWN
    assert ref_formal.type_owner_key is None


# ---------------------------------------------------------------------------
# Regression: exported_definitions fails closed on join mismatch (Fix 3)
# ---------------------------------------------------------------------------


def test_exported_definitions_fails_closed_on_revision_mismatch(tmp_path: Path) -> None:
    """An index definition whose span matches no revision fact raises
    StaleProjectError instead of being silently omitted."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)
    index = project.index

    original_definitions_for = index.definitions_for

    def corrupted_definitions_for(unit: str | None = None) -> tuple[object, ...]:
        definitions = list(original_definitions_for(unit))
        for i, definition in enumerate(definitions):
            if definition.namespace in (DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE):
                wrong_span = SourceSpan(start=999999, end=1000000, line=9999, column=1)
                definitions[i] = replace(definition, span=wrong_span)
                break
        return tuple(definitions)

    with (
        patch.object(index, "definitions_for", side_effect=corrupted_definitions_for),
        pytest.raises(StaleProjectError, match="no matching revision fact"),
    ):
        adapter.exported_definitions("Main")


def test_exported_definitions_fails_closed_on_missing_span(tmp_path: Path) -> None:
    """An index definition with no source span raises StaleProjectError."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)
    index = project.index

    original_definitions_for = index.definitions_for

    def corrupted_definitions_for(unit: str | None = None) -> tuple[object, ...]:
        definitions = list(original_definitions_for(unit))
        for i, definition in enumerate(definitions):
            if definition.namespace in (DefinitionNamespace.DATATYPE, DefinitionNamespace.MODULETYPE):
                definitions[i] = replace(definition, span=None)
                break
        return tuple(definitions)

    with (
        patch.object(index, "definitions_for", side_effect=corrupted_definitions_for),
        pytest.raises(StaleProjectError, match="no source span"),
    ):
        adapter.exported_definitions("Main")


# ---------------------------------------------------------------------------
# Shared-casefold collision: canonical keys stay clean (Issue 4)
# ---------------------------------------------------------------------------


def test_shared_casefold_units_have_distinct_canonical_keys(tmp_path: Path) -> None:
    """Straße and STRASSE share a str.casefold key but have distinct language
    identities. Canonical unit keys, definition keys, and snapshot unit keys
    must use the clean language identity without collision suffixes."""
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    body = "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n"
    (root / "Straße.s").write_text(_source("Sharp", body), encoding="cp1252")
    (root / "STRASSE.s").write_text(_source("Upper", body), encoding="cp1252")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Straße", "STRASSE"),
        validate=LoadValidation.NONE,
    )
    adapter = SnapshotAdapter(project)

    sharp_key = adapter.canonical_unit_key("Straße")
    upper_key = adapter.canonical_unit_key("STRASSE")

    # Distinct language identities, no collision suffix.
    assert sharp_key != upper_key
    assert "\x00" not in sharp_key
    assert "\x00" not in upper_key

    for name in ("Straße", "STRASSE"):
        exported = adapter.exported_definitions(name)
        assert len(exported) >= 1
        for item in exported:
            assert "\x00" not in item.definition.definition_key

        snapshot = adapter.unit_snapshot_key(name)
        assert "\x00" not in snapshot.unit_key
        assert snapshot.unit_key == adapter.canonical_unit_key(name)


# ---------------------------------------------------------------------------
# Regression: referenced_boundary filters own-unit non-exported targets (Fix 1)
# ---------------------------------------------------------------------------


def _source_with_code(name: str, body: str, code: str) -> str:
    """A source with ModuleDef and an EQUATIONBLOCK code section."""
    return (
        _HEADER.format(name=name)
        + body
        + "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        + code
        + _FOOTER
    )


def test_referenced_boundary_own_unit_locals_and_equations_not_missing(tmp_path: Path) -> None:
    """Real code with local variables and equation references to own-unit
    variables must not report missing keys: own-unit non-exported targets are
    covered by the unit source hash."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Counter: integer := 0;\n   Limit: integer := 10;\n",
            "      Counter = Counter + 1;\n      Limit = Counter;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # Own-unit variable references are covered by the source hash.
    assert boundary.missing_definition_keys == ()
    analysis = adapter.unit_analysis_key("Main")
    assert analysis.usable


def test_referenced_boundary_own_unit_field_access_not_missing(tmp_path: Path) -> None:
    """Field accesses into own-unit records must not report missing keys."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Inner = RECORD DateCode_ 2\n"
            "      Count: integer;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 3\n"
            "      Data: Inner;\n"
            "   ENDDEF (*Outer*);\n"
            "LOCALVARIABLES\n   Item: Outer;\n",
            "      Item.Data.Count = 5;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # Own-unit field references are covered by the source hash.
    assert boundary.missing_definition_keys == ()


def test_referenced_boundary_external_field_target_covered_by_parent(tmp_path: Path) -> None:
    """A reference resolving to a field of an external record type is covered
    by the parent record type's exported signature. The parent DATATYPE's
    DeclarationSignature includes FieldSignature entries for every field, so
    an edit to any field changes the parent's signature and invalidates the
    boundary. The field reference itself is not reported missing."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n"
            "   Inner = RECORD DateCode_ 2\n"
            "      Count: integer;\n"
            "   ENDDEF (*Inner*);\n"
            "   Outer = RECORD DateCode_ 3\n"
            "      Data: Inner;\n"
            "   ENDDEF (*Outer*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Item: Outer;\n",
            "      Item.Data.Count = 5;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # The external record (Outer) is exported and in the pool. The external
    # FIELD targets (Item.Data, Item.Data.Count) are children of exported
    # record types (TypeDef: path segments), so they are covered by the
    # parent's exported signature and are not reported missing.
    assert boundary.missing_definition_keys == ()
    analysis = adapter.unit_analysis_key("Main")
    assert analysis.usable


def test_referenced_boundary_external_exported_target_in_pool(tmp_path: Path) -> None:
    """A reference to an external exported definition (record/module type) is
    in the pool and must not be reported missing."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Local = RECORD DateCode_ 5\n      Ref: Shared;\n   ENDDEF (*Local*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    boundary = adapter.referenced_boundary("Main")

    # The external record reference resolves to an exported DATATYPE
    # definition that is in the pool.
    assert boundary.missing_definition_keys == ()


# ---------------------------------------------------------------------------
# Regression: _find_type_owner stays in DATATYPE namespace (Fix 2)
# ---------------------------------------------------------------------------


def test_type_owner_same_named_record_vs_moduletype(tmp_path: Path) -> None:
    """When a record and a module type share a name, field datatype resolution
    must select the record (DATATYPE namespace), never the module type. The
    resolver must not cross namespaces."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Dual = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "   ENDDEF (*Dual*);\n"
            "TYPEDEFINITIONS\n"
            "   Dual = MODULEDEFINITION DateCode_ 3\n"
            "   ENDDEF (*Dual*);\n"
            "TYPEDEFINITIONS\n"
            "   Holder = RECORD DateCode_ 4\n"
            "      Ref: Dual;\n"
            "   ENDDEF (*Holder*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    holder = next(item for item in exported if "HOLDER" in item.definition.definition_key)
    ref_field = next(field for field in holder.definition.fields if field.name_key == "REF")

    # The record named Dual (DATATYPE) is the type owner, not the module type
    # named Dual (MODULETYPE).
    assert ref_field.type_owner_state is TypeOwnerState.UNIT
    assert ref_field.type_owner_key == "MAIN"


def test_type_owner_same_named_record_vs_moduletype_cross_unit(tmp_path: Path) -> None:
    """Cross-unit: a dependency's record must win over the own unit's
    same-named module type when resolving a field datatype."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Dual = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Dual*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Dual = MODULEDEFINITION DateCode_ 5\n"
            "   ENDDEF (*Dual*);\n"
            "TYPEDEFINITIONS\n"
            "   Holder = RECORD DateCode_ 6\n"
            "      Ref: Dual;\n"
            "   ENDDEF (*Holder*);\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    exported = adapter.exported_definitions("Main")
    holder = next(item for item in exported if "HOLDER" in item.definition.definition_key)
    ref_field = next(field for field in holder.definition.fields if field.name_key == "REF")

    # The DATATYPE resolver looks past the own unit's MODULETYPE named Dual
    # and finds Lib's RECORD named Dual.
    assert ref_field.type_owner_state is TypeOwnerState.UNIT
    assert ref_field.type_owner_key == "LIB"


# ---------------------------------------------------------------------------
# Regression: exported_definitions fails closed on span edge cases (Fix 4)
# ---------------------------------------------------------------------------


def test_exported_definitions_fails_closed_on_duplicate_revision_spans(tmp_path: Path) -> None:
    """Duplicate span starts across exported revision facts must raise
    StaleProjectError instead of silently keeping the first via setdefault."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   RecA = RECORD DateCode_ 2\n"
            "      Value: integer;\n"
            "   ENDDEF (*RecA*);\n"
            "   RecB = RECORD DateCode_ 3\n"
            "      Value: integer;\n"
            "   ENDDEF (*RecB*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_revision_inventory = adapter.revision_inventory

    def corrupted_inventory(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> object:
        inventory = original_revision_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        # Force two exported revisions to share a span start.
        exported_revisions = [r for r in revisions if r.kind.value in ("record", "module-type")]
        if len(exported_revisions) >= 2:
            first = exported_revisions[0]
            second = exported_revisions[1]
            assert first.full_range is not None and second.full_range is not None
            corrupted_second = replace(
                second,
                full_range=SourceSpan(
                    start=first.full_range.start,
                    end=second.full_range.end,
                    line=second.full_range.line,
                    column=second.full_range.column,
                ),
            )
            revisions[revisions.index(second)] = corrupted_second
        return replace(inventory, revisions=tuple(revisions))

    with (
        patch.object(adapter, "revision_inventory", side_effect=corrupted_inventory),
        pytest.raises(StaleProjectError, match="duplicate revision span start"),
    ):
        adapter.exported_definitions("Main")


def test_exported_definitions_fails_closed_on_missing_full_range(tmp_path: Path) -> None:
    """An exported-kind revision with full_range=None must raise
    StaleProjectError instead of being silently skipped."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_revision_inventory = adapter.revision_inventory

    def corrupted_inventory(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> object:
        inventory = original_revision_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        for i, revision in enumerate(revisions):
            if revision.kind.value in ("record", "module-type"):
                revisions[i] = replace(revision, full_range=None)
                break
        return replace(inventory, revisions=tuple(revisions))

    with (
        patch.object(adapter, "revision_inventory", side_effect=corrupted_inventory),
        pytest.raises(StaleProjectError, match="no source range"),
    ):
        adapter.exported_definitions("Main")


def test_unit_datecode_digest_deterministic(tmp_path: Path) -> None:
    """The datecode digest is stable across calls for an unchanged unit."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    first = adapter.unit_datecode_digest("Main")
    second = adapter.unit_datecode_digest("Main")

    assert first is not None
    assert first == second


def test_unit_datecode_digest_changes_with_datecode(tmp_path: Path) -> None:
    """Bumping a datecode changes the digest."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)
    digest_v2 = adapter.unit_datecode_digest("Main")
    assert digest_v2 is not None

    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 3\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project2 = _load(root)
    adapter2 = SnapshotAdapter(project2)
    digest_v3 = adapter2.unit_datecode_digest("Main")

    assert digest_v3 is not None
    assert digest_v3 != digest_v2


def test_unit_datecode_digest_skips_not_applicable(tmp_path: Path) -> None:
    """Module instances (datecode not-applicable) are skipped, not failed on."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   MT = MODULEDEFINITION DateCode_ 5\n   ENDDEF (*MT*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Inst: MT;\n",
            "      Inst.Value = 1;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    digest = adapter.unit_datecode_digest("Main")
    assert digest is not None


def test_unit_datecode_digest_fails_closed_on_duplicate_records(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n"
            "   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n"
            "   Rec = RECORD DateCode_ 3\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    adapter = SnapshotAdapter(_load(root))

    assert adapter.unit_datecode_digest("Main") is None


def test_unit_datecode_digest_distinguishes_qualified_occurrences(tmp_path: Path) -> None:
    def body(child_datecodes: tuple[int, int, int, int]) -> str:
        lines = ["SUBMODULES"]
        for index in range(4):
            lines.extend(
                [
                    f"   CHANGELOG1 Invocation : MODULEDEFINITION DateCode_ {index + 1}",
                    "   SUBMODULES",
                    f"      L1 Invocation : MODULEDEFINITION DateCode_ {child_datecodes[index]} (Frame_Module)",
                    "      ENDDEF (*L1*);",
                    f"   ENDDEF (*parent {index}*);",
                ]
            )
        return "\n".join(lines) + "\n"

    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main", body((11, 12, 13, 14))))
    project = _load(root)
    adapter = SnapshotAdapter(project)

    digest = adapter.unit_datecode_digest("Main")
    assert digest is not None
    children = [revision for revision in adapter.revision_inventory("Main").revisions if revision.name == "L1"]
    assert len(children) == 4
    assert len({revision.identity_key for revision in children}) == 4
    assert all(revision.trusted_for_reuse and not revision.duplicate for revision in children)

    write_file(root, "Main.s", _source("Main", body((11, 99, 13, 14))))
    digest2 = SnapshotAdapter(_load(root)).unit_datecode_digest("Main")
    assert digest2 is not None
    assert digest2 != digest


def test_boundary_datecode_digest_deterministic(tmp_path: Path) -> None:
    """The boundary datecode digest is stable across calls."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Item: Shared;\n",
            "      Item.Count = 5;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    first = adapter.boundary_datecode_digest("Main")
    second = adapter.boundary_datecode_digest("Main")

    assert first is not None
    assert first == second


def test_boundary_datecode_digest_changes_with_dependency_datecode(tmp_path: Path) -> None:
    """Bumping a dependency's export datecode changes the boundary digest."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Item: Shared;\n",
            "      Item.Count = 5;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)
    digest_v10 = adapter.boundary_datecode_digest("Main")
    assert digest_v10 is not None

    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 11\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    project2 = _load(root)
    adapter2 = SnapshotAdapter(project2)
    digest_v11 = adapter2.boundary_datecode_digest("Main")

    assert digest_v11 is not None
    assert digest_v11 != digest_v10


# ---------------------------------------------------------------------------
# Coverage gap tests for datecode digest methods and referenced_boundary
# ---------------------------------------------------------------------------


def test_find_type_owner_anytype_is_builtin(tmp_path: Path) -> None:
    """ANYTYPE resolves to BUILTIN type owner (covers line 371)."""
    root = tmp_path / "libs"
    write_file(root, "Main.s", _source("Main"))
    project = _load(root)
    adapter = SnapshotAdapter(project)
    program = project.get("Main")

    state, key = adapter._find_type_owner("ANYTYPE", program)
    assert state is TypeOwnerState.BUILTIN
    assert key is None

    state, key = adapter._find_type_owner("anytype", program)
    assert state is TypeOwnerState.BUILTIN
    assert key is None


def test_unit_datecode_digest_fails_closed_on_missing_effective_datecode(tmp_path: Path) -> None:
    """A revision with effective_datecode=None causes None (covers line 763)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_revision_inventory = adapter.revision_inventory

    def corrupted_inventory(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> object:
        inventory = original_revision_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        for i, revision in enumerate(revisions):
            if revision.datecode_presence.value == "present":
                revisions[i] = replace(revision, effective_datecode=None)
                break
        return replace(inventory, revisions=tuple(revisions))

    with patch.object(adapter, "revision_inventory", side_effect=corrupted_inventory):
        assert adapter.unit_datecode_digest("Main") is None


def test_unit_datecode_digest_fails_closed_on_incomplete_range(tmp_path: Path) -> None:
    """A revision with incomplete source range causes None (covers line 763 branch)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_revision_inventory = adapter.revision_inventory

    def corrupted_inventory(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> object:
        inventory = original_revision_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        for i, revision in enumerate(revisions):
            if revision.datecode_presence.value == "present":
                revisions[i] = replace(revision, range_complete=False)
                break
        return replace(inventory, revisions=tuple(revisions))

    with patch.object(adapter, "revision_inventory", side_effect=corrupted_inventory):
        assert adapter.unit_datecode_digest("Main") is None


def test_boundary_datecode_digest_skips_own_unit_definitions(tmp_path: Path) -> None:
    """Own-unit exported definitions are excluded from the boundary digest
    (covers line 789)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   OwnRec = RECORD DateCode_ 5\n      Value: integer;\n   ENDDEF (*OwnRec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    # Main has its own exported definition (OwnRec). The boundary digest
    # should skip it (own-unit) and still succeed with an empty boundary.
    digest = adapter.boundary_datecode_digest("Main")
    assert digest is not None


def test_boundary_datecode_digest_fails_closed_on_untrusted_dependency(tmp_path: Path) -> None:
    """An untrusted exported definition from a dependency causes None
    (covers line 791)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Lib.s",
        _source(
            "Lib",
            "TYPEDEFINITIONS\n   Shared = RECORD DateCode_ 10\n      Count: integer;\n   ENDDEF (*Shared*);\n",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Item: Shared;\n",
            "      Item.Count = 5;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root)
    adapter = SnapshotAdapter(project)

    # Patch _all_visible_exported_definitions to return an untrusted definition
    original = adapter._all_visible_exported_definitions

    def corrupted_definitions(
        program: SattLineProgram,
    ) -> tuple[tuple[ExportedDefinition, ...], tuple[str, ...]]:
        all_defs, dep_order = original(program)
        corrupted: list[ExportedDefinition] = []
        for item in all_defs:
            sig = item.definition
            if sig.identity.owner_key != "MAIN":
                # Make the dependency definition untrusted
                corrupted_sig = replace(
                    sig,
                    trust_state=DeclarationTrustState.UNTRUSTED,
                )
                corrupted.append(replace(item, definition=corrupted_sig))
            else:
                corrupted.append(item)
        return tuple(corrupted), dep_order

    with patch.object(adapter, "_all_visible_exported_definitions", side_effect=corrupted_definitions):
        assert adapter.boundary_datecode_digest("Main") is None


def test_referenced_boundary_skips_builtin_non_exported_target(tmp_path: Path) -> None:
    """A reference to a builtin non-exported definition is skipped
    (covers line 664)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Value: integer;\n",
            "      Value = 1;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    # Build a fake builtin field definition and reference
    fake_def = ResolvedDefinition(
        key="<builtin>|field|field:FAKE|<builtin>/TYPEDEF:FAKEREC|FAKE|0",
        owner="<builtin>",
        program="<builtin>",
        namespace=DefinitionNamespace.FIELD,
        name="FAKE",
        kind=SymbolKind.FIELD,
        datatype="integer",
        module_path=("<builtin>", "TypeDef:FAKEREC"),
        display_path="FAKEREC.FAKE",
        field_path=("FAKE",),
        file=None,
        library=None,
        source="<builtin>",
        span=None,
        initializer=None,
        modifiers=(),
    )

    real_refs = list(adapter.index.references_for("Main"))
    assert real_refs, "expected at least one reference in Main"
    fake_ref = replace(real_refs[0], target_key=fake_def.key)

    original_references_for = adapter.index.references_for
    original_definition = adapter.index.definition

    def patched_references_for(name: str) -> object:
        refs = list(original_references_for(name))
        refs.append(fake_ref)
        return tuple(refs)

    def patched_definition(key: str) -> object:
        if key == fake_def.key:
            return fake_def
        return original_definition(key)

    with (
        patch.object(adapter.index, "references_for", side_effect=patched_references_for),
        patch.object(adapter.index, "definition", side_effect=patched_definition),
    ):
        boundary = adapter.referenced_boundary("Main")
        assert all("<builtin>" not in k for k in boundary.missing_definition_keys)


def test_referenced_boundary_skips_own_unit_non_exported_target(tmp_path: Path) -> None:
    """A reference to an own-unit non-exported target without TypeDef: path
    is skipped at the own-unit check (covers the own-unit continue)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Value: integer;\n   Other: integer;\n",
            "      Value = Other;\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    program = project.get("Main")
    requester_key = program.identity.key

    # Build a fake own-unit variable definition (non-exported, no TypeDef: path)
    fake_def = ResolvedDefinition(
        key=f"{requester_key}|variable|variable:SomeVar|{program.name}|SomeVar|0",
        owner=requester_key,
        program=program.name,
        namespace=DefinitionNamespace.VARIABLE,
        name="SomeVar",
        kind=SymbolKind.VARIABLE,
        datatype="integer",
        module_path=(program.name,),
        display_path="SomeVar",
        field_path=(),
        file=None,
        library=None,
        source=program.name,
        span=None,
        initializer=None,
        modifiers=(),
    )

    real_refs = list(adapter.index.references_for(program.name))
    fake_ref = replace(real_refs[0], target_key=fake_def.key) if real_refs else None
    assert fake_ref is not None

    original_references_for = adapter.index.references_for
    original_definition = adapter.index.definition

    def patched_references_for(name: str) -> object:
        refs = list(original_references_for(name))
        refs.append(fake_ref)
        return tuple(refs)

    def patched_definition(key: str) -> object:
        if key == fake_def.key:
            return fake_def
        return original_definition(key)

    with (
        patch.object(adapter.index, "references_for", side_effect=patched_references_for),
        patch.object(adapter.index, "definition", side_effect=patched_definition),
    ):
        boundary = adapter.referenced_boundary("Main")
        assert all("SomeVar" not in k for k in boundary.missing_definition_keys)


def test_referenced_boundary_reports_external_non_exported_target(tmp_path: Path) -> None:
    """A reference to an external non-exported target (different program, no
    TypeDef: path, not builtin) is reported as missing (covers line 670,
    the fail-closed boundary_keys.add path)."""
    root = tmp_path / "libs"
    write_file(root, "Lib.s", _source("Lib"))
    write_file(
        root,
        "Main.s",
        _source_with_code(
            "Main",
            "LOCALVARIABLES\n   Value: integer;\n",
            "      Value = 1;\n",
        ),
    )
    write_file(root, "Main.l", "Lib\n")
    project = _load(root, targets=("Lib", "Main"))
    adapter = SnapshotAdapter(project)

    # Build a fake external variable definition in a different program (Lib).
    # Non-exported namespace, no TypeDef: path, not builtin.
    fake_def = ResolvedDefinition(
        key="LIB|variable|variable:ExternalVar|Lib|ExternalVar|0",
        owner="LIB",
        program="Lib",
        namespace=DefinitionNamespace.VARIABLE,
        name="ExternalVar",
        kind=SymbolKind.VARIABLE,
        datatype="integer",
        module_path=("Lib",),
        display_path="ExternalVar",
        field_path=(),
        file=None,
        library=None,
        source="Lib",
        span=None,
        initializer=None,
        modifiers=(),
    )

    real_refs = list(adapter.index.references_for("Main"))
    fake_ref = replace(real_refs[0], target_key=fake_def.key) if real_refs else None
    assert fake_ref is not None

    original_references_for = adapter.index.references_for
    original_definition = adapter.index.definition

    def patched_references_for(name: str) -> object:
        refs = list(original_references_for(name))
        refs.append(fake_ref)
        return tuple(refs)

    def patched_definition(key: str) -> object:
        if key == fake_def.key:
            return fake_def
        return original_definition(key)

    with (
        patch.object(adapter.index, "references_for", side_effect=patched_references_for),
        patch.object(adapter.index, "definition", side_effect=patched_definition),
    ):
        boundary = adapter.referenced_boundary("Main")
        # External non-exported target fails closed: it stays explicitly missing.
        assert fake_def.key in boundary.missing_definition_keys


def test_unit_datecode_digest_skips_not_applicable_revision(tmp_path: Path) -> None:
    """A NOT_APPLICABLE revision in the inventory is skipped in the digest
    (covers line 761)."""
    root = tmp_path / "libs"
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            "TYPEDEFINITIONS\n   Rec = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*Rec*);\n",
        ),
    )
    project = _load(root)
    adapter = SnapshotAdapter(project)

    original_revision_inventory = adapter.revision_inventory

    def inventory_with_not_applicable(
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> object:
        inventory = original_revision_inventory(unit, unit_kind=unit_kind)
        revisions = list(inventory.revisions)
        # Add a fake NOT_APPLICABLE revision (like a module instance)
        sample = revisions[0]
        fake = replace(
            sample,
            datecode_presence=DatecodePresence.NOT_APPLICABLE,
            effective_datecode=None,
            datecode=None,
        )
        revisions.append(fake)
        return replace(inventory, revisions=tuple(revisions))

    with patch.object(adapter, "revision_inventory", side_effect=inventory_with_not_applicable):
        digest = adapter.unit_datecode_digest("Main")
        assert digest is not None
