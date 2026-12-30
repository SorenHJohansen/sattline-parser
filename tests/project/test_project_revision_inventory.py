"""Tests for project attachment and freshness-preserving reuse of loader revision inventories.

A full single-target :meth:`SattLineProject.load` with a semantic cache handle
records the loader's declaration revision inventories on the project, keyed by
public view key. These tests prove the attachment contract and the reuse
guard: a cold load attaches inventories equal to direct derivation, a warm
load reuses its recording with zero new derivation, an exact context mismatch
forces derivation, a post-load edit still raises :class:`StaleProjectError`
despite a recording, the accessors are read-only and keep the load-time data
without any disk freshness check, and the no-cache, shallow, ``from_programs``,
and ``combine`` paths fall back to the existing derive-or-raise behavior, as
does a batch load without a semantic cache.
Batch :meth:`SattLineProject.load_many` projects carry their own target-local
closure recordings: each target receives only its own closure's recordings, a
shared dependency is recorded equally in both targets, shared-casefold units
keyed differently per target-local view map to the right AST, and a deliberately
broader mapping passed to ``_attach`` is filtered to the attached registry.
Loaded-project regressions cover two language-distinct units sharing one
``str.casefold`` key (each identity-keyed view serves only its own recording)
and a sidecar alias spelling resolved through the identity views (the alias
serves the canonical unit's single recording). A fresh-process probe proves
cold and warm behavior across interpreters. Spies monkeypatch the project
revisions module's ``declaration_revisions`` reference; no production test
hooks are involved.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    StaleProjectError,
    UnitIdentity,
    UnitSemanticCache,
    project_declaration_revisions,
    unit_revision_context,
)
from sattline_parser.project import revisions as project_revisions_module
from sattline_parser.project.models import SattLineProgram
from sattline_parser.revisions import (
    DeclarationRevisionInventory,
    RevisionUnitContext,
    UnitKind,
    declaration_revisions,
)

from .._typing_support import invalid_value
from ._support import write_file

_TEST_DIR = Path(__file__).resolve().parent
_SRC = _TEST_DIR.parents[1] / "src"

_CODE = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: Main"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "TYPEDEFINITIONS\n"
    "   Rec = RECORD DateCode_ 2\n"
    "      Value: integer;\n"
    "   ENDDEF (*Rec*);\n"
    "TYPEDEFINITIONS\n"
    "   TypeA = MODULEDEFINITION DateCode_ 3\n"
    "   ENDDEF (*TypeA*);\n"
    "SUBMODULES\n"
    "   InstA Invocation : TypeA (P => 1);\n"
    "ENDDEF (*BasePicture*);\n"
)

_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: {name}"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
)
_FOOTER = "ENDDEF (*BasePicture*);\n"


def _source(name: str, body: str = "") -> str:
    """One loadable source whose unit name comes from its file stem."""
    return _HEADER.format(name=name) + body + _FOOTER


def _record(name: str, datecode: int) -> str:
    """One record declaration body with a distinguishing name and datecode."""
    return f"TYPEDEFINITIONS\n   {name} = RECORD DateCode_ {datecode}\n      Value: integer;\n   ENDDEF (*{name}*);\n"


def _write_main(root: Path, *, name: str = "Main", content: str = _CODE) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    return write_file(root, f"{name}.s", content)


def _load(
    root: Path,
    *,
    cache_dir: Path | None = None,
    semantic_cache: UnitSemanticCache | None = None,
) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main",),
        validate=LoadValidation.NONE,
        cache_dir=cache_dir,
        semantic_cache=semantic_cache,
    )


def _direct(
    project: SattLineProject, unit: str, *, context: RevisionUnitContext | None = None
) -> DeclarationRevisionInventory:
    """Derive the inventory directly, bypassing any recording."""
    program = project.get(unit)
    resolved = context if context is not None else unit_revision_context(program)
    return declaration_revisions(program.code, _CODE, context=resolved)


class _DerivationSpy:
    """Counts derivations performed by the project-level revision facts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        original = project_revisions_module.declaration_revisions

        def spy(
            picture: BasePicture,
            source_text: str,
            *,
            context: RevisionUnitContext | None = None,
        ) -> DeclarationRevisionInventory:
            self.calls += 1
            return original(picture, source_text, context=context)

        monkeypatch.setattr(project_revisions_module, "declaration_revisions", spy)


# ---------------------------------------------------------------------------
# Cold attach and warm reuse
# ---------------------------------------------------------------------------


def test_cold_load_attaches_recording_equal_to_direct_derivation(tmp_path: Path) -> None:
    """A cold load records each inventory and it equals direct derivation."""
    root = tmp_path / "libs"
    _write_main(root)
    project = _load(root, cache_dir=tmp_path / "cache")
    assert project.load_stats.semantic_misses == 1
    assert project.load_stats.semantic_saves == 1

    inventories = project.declaration_revision_inventories
    assert set(inventories) == {"main"}
    recorded = project.declaration_revision_inventory("Main")
    assert recorded is not None
    assert inventories["main"] is recorded
    assert recorded.revisions

    # The accessor resolves names like ``get`` and accepts the held program.
    program = project.get("Main")
    assert project.declaration_revision_inventory(program) is recorded
    assert project.declaration_revision_inventory("MAIN") is recorded
    assert project.declaration_revision_inventory("Missing") is None

    # The recording equals a direct derivation over the same AST and text.
    assert recorded == _direct(project, "Main")

    # The project-level facts reuse the recording and stay equal to it.
    proven = project_declaration_revisions(project, "Main")
    assert proven is recorded
    assert proven == _direct(project, "Main")
    assert project_declaration_revisions(project, program) is recorded
    assert project_declaration_revisions(project, "Main", source_text=_CODE) is recorded


def test_warm_load_reuses_recording_with_zero_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A warm load serves its recording with no new derivation after the load."""
    root = tmp_path / "libs"
    _write_main(root)
    cache_dir = tmp_path / "cache"
    cold = _load(root, cache_dir=cache_dir)
    cold_recorded = cold.declaration_revision_inventory("Main")
    assert cold_recorded is not None

    warm = _load(root, cache_dir=cache_dir)
    assert warm.load_stats.semantic_hits == 1
    assert warm.load_stats.semantic_misses == 0
    assert warm.load_stats.semantic_saves == 0
    warm_recorded = warm.declaration_revision_inventory("Main")
    assert warm_recorded == cold_recorded

    spy = _DerivationSpy(monkeypatch)
    proven = project_declaration_revisions(warm, "Main")
    assert spy.calls == 0
    assert proven is warm_recorded
    assert proven == cold_recorded

    # The older project keeps its own load-time recording untouched.
    assert cold.declaration_revision_inventory("Main") is cold_recorded
    assert cold.declaration_revision_inventories["main"] is cold_recorded

    # The source proof still runs on every call, recording or not: an
    # unreadable source raises even though a recording exists.
    def unreadable(self: Path) -> bytes:
        raise OSError("permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", unreadable)
        with pytest.raises(StaleProjectError, match="could not be read"):
            project_declaration_revisions(warm, "Main")
    assert spy.calls == 0


# ---------------------------------------------------------------------------
# Shared-casefold and alias view keys
# ---------------------------------------------------------------------------


def test_shared_casefold_units_keep_separate_recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Straße and STRASSE share one str.casefold key but stay language-distinct.

    Each identity-keyed public view receives only its own recording, and the
    project-level facts answer each spelling with that unit's own AST
    inventory, never the other unit's.
    """
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    sharp_body = "TYPEDEFINITIONS\n   RecSharp = RECORD DateCode_ 2\n      Value: integer;\n   ENDDEF (*RecSharp*);\n"
    upper_body = "TYPEDEFINITIONS\n   RecUpper = RECORD DateCode_ 7\n      Value: integer;\n   ENDDEF (*RecUpper*);\n"
    (root / "Straße.s").write_text(_source("Sharp", sharp_body), encoding="cp1252", newline="\n")
    (root / "STRASSE.s").write_text(_source("Upper", upper_body), encoding="cp1252", newline="\n")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Straße", "STRASSE"),
        validate=LoadValidation.NONE,
        cache_dir=tmp_path / "cache",
    )
    assert project.load_stats.semantic_misses == 2

    # One shared str.casefold key, two distinct language identities. Both
    # units are keyed by their identity, so the plain casefold key names no
    # single unit and holds no recording.
    assert "Straße".casefold() == "STRASSE".casefold()
    sharp_key = UnitIdentity.of("Straße").key
    upper_key = UnitIdentity.of("STRASSE").key
    assert sharp_key != upper_key
    assert set(project.programs()) == {sharp_key, upper_key}
    assert set(project.declaration_revision_inventories) == {sharp_key, upper_key}

    # Each identity-keyed view holds only its own unit's recording.
    sharp = project.declaration_revision_inventory("Straße")
    upper = project.declaration_revision_inventory("STRASSE")
    assert sharp is not None
    assert upper is not None
    assert sharp is not upper
    assert sharp != upper
    assert project.declaration_revision_inventories[sharp_key] is sharp
    assert project.declaration_revision_inventories[upper_key] is upper
    assert sharp.context.owner_key == sharp_key
    assert upper.context.owner_key == upper_key
    assert [revision.name for revision in sharp.revisions] == ["BasePicture", "RecSharp"]
    assert [revision.name for revision in upper.revisions] == ["BasePicture", "RecUpper"]

    # Each recording equals a direct derivation over its own unit's AST.
    sharp_program = project.get("Straße")
    upper_program = project.get("STRASSE")
    assert sharp == declaration_revisions(
        sharp_program.code,
        _source("Sharp", sharp_body),
        context=unit_revision_context(sharp_program),
    )
    assert upper == declaration_revisions(
        upper_program.code,
        _source("Upper", upper_body),
        context=unit_revision_context(upper_program),
    )

    # The facts answer each spelling with its own AST inventory: no
    # derivation, and no cross-serving between the two views.
    spy = _DerivationSpy(monkeypatch)
    proven_sharp = project_declaration_revisions(project, "Straße")
    proven_upper = project_declaration_revisions(project, "STRASSE")
    assert spy.calls == 0
    assert proven_sharp is sharp
    assert proven_upper is upper
    assert [revision.name for revision in proven_sharp.revisions] == ["BasePicture", "RecSharp"]
    assert [revision.name for revision in proven_upper.revisions] == ["BasePicture", "RecUpper"]
    rec_sharp = next(revision for revision in proven_sharp.revisions if revision.name == "RecSharp")
    rec_upper = next(revision for revision in proven_upper.revisions if revision.name == "RecUpper")
    assert rec_sharp.datecode == 2
    assert rec_upper.datecode == 7
    assert rec_sharp.owner_key == sharp_key
    assert rec_upper.owner_key == upper_key


def test_sidecar_alias_resolves_to_canonical_unit_recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sidecar alias spelling resolved through the identity views serves the

    canonical unit's single recording, not a plan-key or alias-key duplicate.
    """
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    body = "TYPEDEFINITIONS\n   BaseRec = RECORD DateCode_ 5\n      Value: integer;\n   ENDDEF (*BaseRec*);\n"
    (root / "Base.s").write_text(_source("Base", body), encoding="cp1252", newline="\n")
    (root / "Main.s").write_text(_source("Main"), encoding="cp1252", newline="\n")
    (root / "Main.l").write_text("AliasBase\n", encoding="cp1252", newline="\n")
    try:
        (root / "AliasBase.s").symlink_to(root / "Base.s")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")

    project = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Base", "Main"),
        validate=LoadValidation.NONE,
        cache_dir=tmp_path / "cache",
    )
    assert project.load_stats.semantic_misses == 2

    # One body behind two spellings, one recording: the mapping holds only the
    # canonical view keys, with no alias-key or per-spelling duplicate.
    assert set(project.declaration_revision_inventories) == {"base", "main"}
    assert project.get("AliasBase") is project.get("Base")

    base = project.declaration_revision_inventory("Base")
    assert base is not None
    assert base.context.owner_key == UnitIdentity.of("Base").key
    assert [revision.name for revision in base.revisions] == ["BasePicture", "BaseRec"]

    # The alias spelling resolves through the identity views to the same
    # canonical recording.
    assert project.declaration_revision_inventory("AliasBase") is base

    # The facts answer the alias with the canonical unit's own AST inventory,
    # with no derivation and no alias-context duplicate.
    spy = _DerivationSpy(monkeypatch)
    proven_alias = project_declaration_revisions(project, "AliasBase")
    proven_base = project_declaration_revisions(project, "Base")
    assert spy.calls == 0
    assert proven_alias is base
    assert proven_base is base
    assert proven_alias.context.owner_key == UnitIdentity.of("Base").key
    assert [revision.name for revision in proven_alias.revisions] == ["BasePicture", "BaseRec"]
    base_program = project.get("Base")
    assert proven_alias == declaration_revisions(
        base_program.code,
        _source("Base", body),
        context=unit_revision_context(base_program),
    )


# ---------------------------------------------------------------------------
# Context guard
# ---------------------------------------------------------------------------


def test_exact_context_mismatch_forces_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Any context difference from the recording forces a fresh derivation."""
    root = tmp_path / "libs"
    _write_main(root)
    project = _load(root, cache_dir=tmp_path / "cache")
    program = project.get("Main")
    recorded = project.declaration_revision_inventory("Main")
    assert recorded is not None
    spy = _DerivationSpy(monkeypatch)

    # A different unit kind resolves a different context: derive.
    by_kind = project_declaration_revisions(project, "Main", unit_kind=UnitKind.PROGRAM)
    assert spy.calls == 1
    assert by_kind is not recorded
    assert by_kind.context.unit_kind is UnitKind.PROGRAM
    assert by_kind == _direct(project, "Main", context=unit_revision_context(program, unit_kind=UnitKind.PROGRAM))

    # An owner override through an explicit context: derive.
    override = unit_revision_context(program, owner_key="Other", owner_spelling="OtherUnit")
    by_override = project_declaration_revisions(project, "Main", context=override)
    assert spy.calls == 2
    assert by_override.context == override
    assert by_override == _direct(project, "Main", context=override)

    # Display metadata only: identical folded keys, different spellings.
    renamed = replace(recorded.context, owner_spelling="MAIN", file_name="renamed.s")
    assert renamed != recorded.context
    by_display = project_declaration_revisions(project, "Main", context=renamed)
    assert spy.calls == 3
    assert by_display.context == renamed
    assert by_display == _direct(project, "Main", context=renamed)

    # A context exactly equal to the recording still reuses it.
    assert project_declaration_revisions(project, "Main", context=recorded.context) is recorded
    assert spy.calls == 3


# ---------------------------------------------------------------------------
# Freshness proof is never weakened by a recording
# ---------------------------------------------------------------------------


def test_post_load_edit_and_text_mismatch_raise_despite_recording(tmp_path: Path) -> None:
    """A recording never weakens the read, hash, decode, or text proof."""
    root = tmp_path / "libs"
    path = _write_main(root)
    project = _load(root, cache_dir=tmp_path / "cache")
    recorded = project.declaration_revision_inventory("Main")
    assert recorded is not None

    with pytest.raises(StaleProjectError, match="supplied source text"):
        project_declaration_revisions(project, "Main", source_text=_CODE.replace("Rec", "Other"))

    edited = _CODE.replace("DateCode_ 2", "DateCode_ 3")
    assert len(edited) == len(_CODE)
    path.write_text(edited, encoding="utf-8")

    # The accessor performs no freshness check and keeps the load-time data.
    assert project.declaration_revision_inventory("Main") is recorded
    with pytest.raises(StaleProjectError, match="changed after the loaded AST"):
        project_declaration_revisions(project, "Main")


# ---------------------------------------------------------------------------
# Read-only accessors
# ---------------------------------------------------------------------------


def test_accessors_are_read_only_and_keep_load_time_data(tmp_path: Path) -> None:
    """The mapping and the property refuse mutation; recordings stay load-time."""
    root = tmp_path / "libs"
    path = _write_main(root)
    project = _load(root, cache_dir=tmp_path / "cache")
    inventories = project.declaration_revision_inventories
    recorded = project.declaration_revision_inventory("Main")
    assert recorded is not None

    with pytest.raises(TypeError, match="does not support item assignment"):
        invalid_value(inventories)["main"] = recorded
    with pytest.raises(AttributeError, match="no setter"):
        invalid_value(project).declaration_revision_inventories = {}

    # A foreign program object that merely shares the name records nothing.
    held = project.get("Main")
    foreign = held.with_code(held.code)
    assert foreign is not held
    assert project.declaration_revision_inventory(foreign) is None

    # The recording is the load-time data: a post-load edit changes nothing
    # about what the accessor returns.
    path.write_text(_CODE.replace("DateCode_ 2", "DateCode_ 3"), encoding="utf-8")
    assert project.declaration_revision_inventory("Main") is recorded
    assert project.declaration_revision_inventories["main"] is recorded
    assert set(project.declaration_revision_inventories) == {"main"}


# ---------------------------------------------------------------------------
# Fallback paths
# ---------------------------------------------------------------------------


def test_load_without_semantic_cache_falls_back_to_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No cache handle and a disabled handle both leave the recording empty."""
    root = tmp_path / "libs"
    _write_main(root)

    plain = _load(root)
    assert plain.declaration_revision_inventories == {}
    assert plain.declaration_revision_inventory("Main") is None
    spy = _DerivationSpy(monkeypatch)
    proven = project_declaration_revisions(plain, "Main")
    assert spy.calls == 1
    assert proven == _direct(plain, "Main")

    disabled = _load(root, semantic_cache=UnitSemanticCache(tmp_path / "cache", enabled=False))
    assert disabled.declaration_revision_inventories == {}
    assert disabled.declaration_revision_inventory("Main") is None
    proven_disabled = project_declaration_revisions(disabled, "Main")
    assert spy.calls == 2
    assert proven_disabled == _direct(disabled, "Main")


def test_shallow_load_falls_back_to_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Shallow loads bypass semantic reuse and derive on demand."""
    root = tmp_path / "libs"
    _write_main(root)
    cache_dir = tmp_path / "cache"
    spy = _DerivationSpy(monkeypatch)

    shallow = SattLineProject.load_shallow(
        [root],
        mode=LoadMode.DRAFT,
        target="Main",
        validate=LoadValidation.NONE,
        cache_dir=cache_dir,
    ).project
    assert shallow.declaration_revision_inventories == {}
    assert shallow.declaration_revision_inventory("Main") is None
    proven_shallow = project_declaration_revisions(shallow, "Main")
    assert spy.calls == 1
    assert proven_shallow == _direct(shallow, "Main")


def test_from_programs_and_combine_fall_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``from_programs`` and ``combine`` record nothing and keep old behavior."""
    root = tmp_path / "libs"
    path = _write_main(root)

    code = parse_source_text(_CODE, log_failures=False)
    without_source = SattLineProject.from_programs({"Main": SattLineProgram(name="Main", code=code)})
    assert without_source.declaration_revision_inventories == {}
    assert without_source.declaration_revision_inventory("Main") is None
    with pytest.raises(StaleProjectError, match="no recorded source path"):
        project_declaration_revisions(without_source, "Main")

    with_path = SattLineProject.from_programs({"Main": SattLineProgram(name="Main", code=code, source_path=path)})
    assert with_path.declaration_revision_inventory("Main") is None
    with pytest.raises(StaleProjectError, match="no source snapshot"):
        project_declaration_revisions(with_path, "Main")

    # Combine drops the recordings but keeps the merged source proofs, so the
    # facts derive again instead of reusing either source project's recording.
    other_root = tmp_path / "other"
    _write_main(other_root, name="Other", content=_CODE.replace("name: Main", "name: Other"))
    first = SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main",),
        validate=LoadValidation.NONE,
        cache_dir=tmp_path / "cache-a",
    )
    second = SattLineProject.load(
        [other_root],
        mode=LoadMode.DRAFT,
        targets=("Other",),
        validate=LoadValidation.NONE,
        cache_dir=tmp_path / "cache-b",
    )
    assert first.declaration_revision_inventory("Main") is not None
    assert second.declaration_revision_inventory("Other") is not None

    combined = SattLineProject.combine([first, second])
    assert combined.declaration_revision_inventories == {}
    assert combined.declaration_revision_inventory("Main") is None
    assert combined.declaration_revision_inventory("Other") is None

    spy = _DerivationSpy(monkeypatch)
    proven_main = project_declaration_revisions(combined, "Main")
    assert spy.calls == 1
    assert proven_main == _direct(combined, "Main")
    proven_other = project_declaration_revisions(combined, "Other")
    assert spy.calls == 2
    assert proven_other == declaration_revisions(
        combined.get("Other").code,
        _CODE.replace("name: Main", "name: Other"),
        context=unit_revision_context(combined.get("Other")),
    )


# ---------------------------------------------------------------------------
# Batch load_many recordings
# ---------------------------------------------------------------------------


def _load_many(root: Path, targets: tuple[str, ...], *, cache_dir: Path | None = None) -> dict[str, SattLineProject]:
    """Load several targets and return each successful target's project."""
    results = SattLineProject.load_many(
        [root],
        mode=LoadMode.DRAFT,
        targets=targets,
        validate=LoadValidation.NONE,
        cache_dir=cache_dir,
    )
    projects: dict[str, SattLineProject] = {}
    for target, result in results.items():
        assert result.error is None, f"target {target} failed: {result.error}"
        assert result.project is not None
        projects[target] = result.project
    return projects


def test_batch_targets_receive_only_their_own_closure_recordings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each batch target project keeps only its own closure's recordings."""
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    lib_a_body = _record("RecA", 1)
    lib_b_body = _record("RecB", 2)
    (root / "LibA.s").write_text(_source("LibA", lib_a_body), encoding="cp1252", newline="\n")
    (root / "LibB.s").write_text(_source("LibB", lib_b_body), encoding="cp1252", newline="\n")
    (root / "MainA.s").write_text(_source("MainA"), encoding="cp1252", newline="\n")
    (root / "MainA.l").write_text("LibA\n", encoding="cp1252", newline="\n")
    (root / "MainB.s").write_text(_source("MainB"), encoding="cp1252", newline="\n")
    (root / "MainB.l").write_text("LibB\n", encoding="cp1252", newline="\n")

    projects = _load_many(root, ("MainA", "MainB"), cache_dir=tmp_path / "cache")
    project_a = projects["MainA"]
    project_b = projects["MainB"]

    # Each project holds exactly its own closure's view keys.
    assert set(project_a.declaration_revision_inventories) == {"maina", "liba"}
    assert set(project_b.declaration_revision_inventories) == {"mainb", "libb"}
    assert project_a.declaration_revision_inventory("LibB") is None
    assert project_a.declaration_revision_inventory("MainB") is None
    assert project_b.declaration_revision_inventory("LibA") is None
    assert project_b.declaration_revision_inventory("MainA") is None

    # Every recording equals a direct derivation over its own unit's AST.
    for project, unit, name, body in (
        (project_a, "MainA", "MainA", ""),
        (project_a, "LibA", "LibA", lib_a_body),
        (project_b, "MainB", "MainB", ""),
        (project_b, "LibB", "LibB", lib_b_body),
    ):
        program = project.get(unit)
        recorded = project.declaration_revision_inventory(unit)
        assert recorded is not None
        assert recorded == declaration_revisions(
            program.code,
            _source(name, body),
            context=unit_revision_context(program),
        )

    # The facts reuse the batch recordings with no new derivation.
    spy = _DerivationSpy(monkeypatch)
    assert project_declaration_revisions(project_a, "LibA") is project_a.declaration_revision_inventory("LibA")
    assert project_declaration_revisions(project_b, "LibB") is project_b.declaration_revision_inventory("LibB")
    assert spy.calls == 0


def test_batch_shared_dependency_reuses_one_recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dependency shared by two batch targets is recorded in both projects."""
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    shared_body = _record("SharedRec", 4)
    (root / "Shared.s").write_text(_source("Shared", shared_body), encoding="cp1252", newline="\n")
    (root / "MainA.s").write_text(_source("MainA"), encoding="cp1252", newline="\n")
    (root / "MainA.l").write_text("Shared\n", encoding="cp1252", newline="\n")
    (root / "MainB.s").write_text(_source("MainB"), encoding="cp1252", newline="\n")
    (root / "MainB.l").write_text("Shared\n", encoding="cp1252", newline="\n")

    projects = _load_many(root, ("MainA", "MainB"), cache_dir=tmp_path / "cache")
    project_a = projects["MainA"]
    project_b = projects["MainB"]

    assert set(project_a.declaration_revision_inventories) == {"maina", "shared"}
    assert set(project_b.declaration_revision_inventories) == {"mainb", "shared"}

    # One shared body, one set of facts: both targets carry an equal recording.
    shared_a = project_a.declaration_revision_inventory("Shared")
    shared_b = project_b.declaration_revision_inventory("Shared")
    assert shared_a is not None
    assert shared_b is not None
    assert shared_a == shared_b
    assert [revision.name for revision in shared_a.revisions] == ["BasePicture", "SharedRec"]
    program = project_a.get("Shared")
    assert shared_a == declaration_revisions(
        program.code,
        _source("Shared", shared_body),
        context=unit_revision_context(program),
    )

    # The facts reuse the shared recording in both projects, with no derivation.
    spy = _DerivationSpy(monkeypatch)
    assert project_declaration_revisions(project_a, "Shared") is shared_a
    assert project_declaration_revisions(project_b, "Shared") is shared_b
    assert spy.calls == 0


def test_batch_shared_casefold_target_local_views_map_to_right_ast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unit keyed differently per target-local view keeps its own AST facts.

    MainBoth's closure holds Straße and STRASSE together, so both are keyed by
    language identity; MainUpper's closure holds only STRASSE, keyed by the
    plain casefold view. Each target-local view must map to the STRASSE AST
    inventory, and Straße must not be served in MainUpper's project.
    """
    root = tmp_path / "libs"
    root.mkdir(parents=True, exist_ok=True)
    sharp_body = _record("RecSharp", 2)
    upper_body = _record("RecUpper", 7)
    (root / "Straße.s").write_text(_source("Sharp", sharp_body), encoding="cp1252", newline="\n")
    (root / "STRASSE.s").write_text(_source("Upper", upper_body), encoding="cp1252", newline="\n")
    (root / "MainBoth.s").write_text(_source("MainBoth"), encoding="cp1252", newline="\n")
    (root / "MainBoth.l").write_text("Straße\nSTRASSE\n", encoding="cp1252", newline="\n")
    (root / "MainUpper.s").write_text(_source("MainUpper"), encoding="cp1252", newline="\n")
    (root / "MainUpper.l").write_text("STRASSE\n", encoding="cp1252", newline="\n")

    projects = _load_many(root, ("MainBoth", "MainUpper"), cache_dir=tmp_path / "cache")
    both = projects["MainBoth"]
    upper_only = projects["MainUpper"]

    sharp_key = UnitIdentity.of("Straße").key
    upper_key = UnitIdentity.of("STRASSE").key
    assert sharp_key != upper_key

    # Target-local view keys differ for the same unit across the two projects.
    assert set(both.programs()) == {sharp_key, upper_key, "mainboth"}
    assert set(upper_only.programs()) == {"mainupper", "strasse"}
    assert set(both.declaration_revision_inventories) == {sharp_key, upper_key, "mainboth"}
    assert set(upper_only.declaration_revision_inventories) == {"mainupper", "strasse"}

    # Each target-local view maps to the right AST inventory.
    both_upper = both.declaration_revision_inventories[upper_key]
    local_upper = upper_only.declaration_revision_inventories["strasse"]
    assert [revision.name for revision in both_upper.revisions] == ["BasePicture", "RecUpper"]
    assert [revision.name for revision in local_upper.revisions] == ["BasePicture", "RecUpper"]
    assert both_upper == local_upper
    sharp_recording = both.declaration_revision_inventory("Straße")
    assert sharp_recording is not None
    assert [revision.name for revision in sharp_recording.revisions] == ["BasePicture", "RecSharp"]
    # Straße is not loaded in MainUpper's closure and must not be served there.
    assert upper_only.declaration_revision_inventory("Straße") is None

    # The facts answer each target-local view with the right AST, no derivation.
    spy = _DerivationSpy(monkeypatch)
    proven_both_upper = project_declaration_revisions(both, "STRASSE")
    proven_local_upper = project_declaration_revisions(upper_only, "STRASSE")
    proven_sharp = project_declaration_revisions(both, "Straße")
    assert spy.calls == 0
    assert proven_both_upper is both_upper
    assert proven_local_upper is local_upper
    assert proven_sharp is sharp_recording
    assert [revision.name for revision in proven_both_upper.revisions] == ["BasePicture", "RecUpper"]
    assert [revision.name for revision in proven_local_upper.revisions] == ["BasePicture", "RecUpper"]
    assert [revision.name for revision in proven_sharp.revisions] == ["BasePicture", "RecSharp"]
    rec_upper = next(revision for revision in proven_local_upper.revisions if revision.name == "RecUpper")
    assert rec_upper.datecode == 7
    assert rec_upper.owner_key == upper_key


def test_batch_without_semantic_cache_falls_back_to_derivation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch load with no semantic cache records nothing and derives."""
    root = tmp_path / "libs"
    _write_main(root)

    projects = _load_many(root, ("Main",))
    batched = projects["Main"]
    assert batched.declaration_revision_inventories == {}
    assert batched.declaration_revision_inventory("Main") is None

    spy = _DerivationSpy(monkeypatch)
    proven = project_declaration_revisions(batched, "Main")
    assert spy.calls == 1
    assert proven == _direct(batched, "Main")


def test_attach_filters_broader_inventory_mapping(tmp_path: Path) -> None:
    """_attach keeps only recordings whose view key names an attached unit."""
    root = tmp_path / "libs"
    _write_main(root)
    loaded = _load(root, cache_dir=tmp_path / "cache")
    program = loaded.get("Main")
    recorded = loaded.declaration_revision_inventory("Main")
    assert recorded is not None

    # A deliberately broader mapping: an extra-target key and a stale-view key
    # beside the valid one must not leak into the attached project.
    broader = {"main": recorded, "ghost": recorded, "Main": recorded}
    project = SattLineProject()
    project._attach({"main": program}, copy_ast=False, declaration_revision_inventories=broader)

    assert set(project.declaration_revision_inventories) == {"main"}
    assert project.declaration_revision_inventories["main"] is recorded
    assert project.declaration_revision_inventory("Main") is recorded
    assert project.declaration_revision_inventory("ghost") is None
    with pytest.raises(TypeError, match="does not support item assignment"):
        invalid_value(project.declaration_revision_inventories)["ghost"] = recorded


# ---------------------------------------------------------------------------
# Fresh-process warm probe
# ---------------------------------------------------------------------------

_FRESH_PROCESS_SCRIPT = """
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    project_declaration_revisions,
)
from sattline_parser.project import revisions as project_revisions
from sattline_parser.revisions import UnitKind

root = Path(sys.argv[2])
cache_dir = Path(sys.argv[3])

project = SattLineProject.load(
    [root],
    mode=LoadMode.DRAFT,
    targets=("Main",),
    validate=LoadValidation.NONE,
    cache_dir=cache_dir,
)
stats = project.load_stats
print(f"hits={stats.semantic_hits} misses={stats.semantic_misses} saves={stats.semantic_saves}")
recorded = project.declaration_revision_inventory("Main")
print(f"recorded={'yes' if recorded is not None else 'no'}")

calls = 0
original = project_revisions.declaration_revisions


def spy(picture, source_text, *, context=None):
    global calls
    calls += 1
    return original(picture, source_text, context=context)


project_revisions.declaration_revisions = spy

result = project_declaration_revisions(project, "Main")
print(f"derivations={calls}")
print(f"reuse={result is recorded}")
digest = hashlib.sha256(
    repr(
        [
            (revision.identity_key, revision.datecode, revision.end_line, revision.end_column)
            for revision in result.revisions
        ]
    ).encode()
).hexdigest()
print(f"digest={digest}")

forced = project_declaration_revisions(project, "Main", unit_kind=UnitKind.PROGRAM)
print(f"forced_derivations={calls}")
print(f"forced_kind={forced.context.unit_kind}")
"""


def _run_fresh_process(root: Path, cache_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _FRESH_PROCESS_SCRIPT,
            str(_SRC),
            str(root),
            str(cache_dir),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_fresh_process_cold_then_warm_probe(tmp_path: Path) -> None:
    """A fresh process records on a cold load and reuses on a warm load."""
    root = tmp_path / "libs"
    _write_main(root)
    cache_dir = tmp_path / "cache"

    cold = _run_fresh_process(root, cache_dir)
    assert cold.returncode == 0, cold.stderr
    cold_lines = cold.stdout.splitlines()
    assert cold_lines[0] == "hits=0 misses=1 saves=1"
    assert cold_lines[1] == "recorded=yes"
    assert cold_lines[2] == "derivations=0"
    assert cold_lines[3] == "reuse=True"
    cold_digest = cold_lines[4]
    assert cold_digest.startswith("digest=")
    assert cold_lines[5] == "forced_derivations=1"
    assert cold_lines[6] == "forced_kind=program"

    warm = _run_fresh_process(root, cache_dir)
    assert warm.returncode == 0, warm.stderr
    warm_lines = warm.stdout.splitlines()
    assert warm_lines[0] == "hits=1 misses=0 saves=0"
    assert warm_lines[1] == "recorded=yes"
    assert warm_lines[2] == "derivations=0"
    assert warm_lines[3] == "reuse=True"
    assert warm_lines[4] == cold_digest
    assert warm_lines[5] == "forced_derivations=1"
    assert warm_lines[6] == "forced_kind=program"
