"""Project-layer declaration revision facts and source-proof coupling."""

from __future__ import annotations

from pathlib import Path

import pytest

import sattline_parser
from sattline_parser import declaration_revisions, parse_source_text
from sattline_parser.project import (
    LoadMode,
    LoadValidation,
    SattLineProject,
    StaleProjectError,
    project_declaration_revisions,
    unit_revision_context,
)
from sattline_parser.project import revisions as project_revisions_module
from sattline_parser.project.models import SattLineProgram
from sattline_parser.revisions import DatecodeConflictState, RevisionUnitContext, UnitKind
from sattline_parser.source_io import decode_source_bytes

from ._support import write_file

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


def _load_project(
    root: Path,
    *,
    cache_dir: Path | None = None,
    validate: LoadValidation = LoadValidation.NONE,
) -> SattLineProject:
    return SattLineProject.load(
        [root],
        mode=LoadMode.DRAFT,
        targets=("Main",),
        validate=validate,
        cache_dir=cache_dir,
    )


def _write_main(root: Path, *, name: str = "Main.s", content: str = _CODE) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    return write_file(root, name, content)


def test_unit_revision_context_uses_program_identity_and_ownership(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    path = _write_main(root)
    project = _load_project(root)
    program = project.get("Main")

    context = unit_revision_context(program, unit_kind=UnitKind.PROGRAM)
    assert context.owner_key == program.identity.key == "MAIN"
    assert context.owner_spelling == program.identity.spelling == "Main"
    assert context.library_key == "LIBS"
    assert context.library_spelling == "libs"
    assert context.file_name == path.name == "Main.s"
    assert context.source_key == "libs/Main.s"
    assert context.unit_kind is UnitKind.PROGRAM

    overridden = unit_revision_context(
        program,
        unit_kind=UnitKind.LIBRARY,
        owner_key="Other",
        owner_spelling="OtherUnit",
    )
    assert overridden.owner_key == "OTHER"
    assert overridden.owner_spelling == "OtherUnit"
    assert overridden.unit_kind is UnitKind.LIBRARY

    key_only = unit_revision_context(program, owner_key="OnlyKey")
    assert key_only.owner_key == "ONLYKEY"
    assert key_only.owner_spelling == "OnlyKey"

    default_context = unit_revision_context(program)
    assert default_context.unit_kind is UnitKind.UNKNOWN

    inventory = declaration_revisions(program.code, _CODE, context=context)
    expected = declaration_revisions(program.code, _CODE, context=context)
    assert inventory == expected
    assert [revision.name for revision in inventory.revisions] == [
        "BasePicture",
        "Rec",
        "TypeA",
        "InstA",
    ]
    rec = next(revision for revision in inventory.revisions if revision.name == "Rec")
    assert rec.owner_key == "MAIN"
    assert rec.library_key == "LIBS"
    assert rec.file_name == "Main.s"
    assert rec.source_key == "libs/Main.s"
    assert rec.datecode == 2

    custom = RevisionUnitContext(owner_key="custom", owner_spelling="Custom")
    custom_inventory = declaration_revisions(program.code, _CODE, context=custom)
    assert custom_inventory.context == custom
    assert custom_inventory.revisions[0].owner_key == "CUSTOM"


def test_project_declaration_revisions_prove_source_and_match_core(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    _write_main(root)
    project = _load_project(root)
    program = project.get("Main")

    proven = project_declaration_revisions(project, "Main", unit_kind=UnitKind.PROGRAM)
    expected = declaration_revisions(
        program.code,
        _CODE,
        context=unit_revision_context(program, unit_kind=UnitKind.PROGRAM),
    )
    assert proven == expected
    assert proven.context.unit_kind is UnitKind.PROGRAM
    assert proven.conflicts == ()
    assert proven.duplicates == ()

    by_program = project_declaration_revisions(project, program)
    assert by_program == declaration_revisions(
        program.code,
        _CODE,
        context=unit_revision_context(program),
    )

    with_supplied = project_declaration_revisions(
        project,
        "Main",
        source_text=_CODE,
        unit_kind=UnitKind.PROGRAM,
    )
    assert with_supplied == proven

    with pytest.raises(StaleProjectError, match="supplied source text"):
        project_declaration_revisions(project, "Main", source_text=_CODE.replace("Rec", "Other"))

    for name in ("unit_revision_context", "project_declaration_revisions"):
        assert name in sattline_parser.project.__all__
    assert "unit_declaration_revisions" not in sattline_parser.project.__all__
    assert sattline_parser.project.unit_revision_context is project_revisions_module.unit_revision_context
    assert (
        sattline_parser.project.project_declaration_revisions is project_revisions_module.project_declaration_revisions
    )
    assert project_declaration_revisions is project_revisions_module.project_declaration_revisions


def test_project_revision_facts_reject_missing_and_stale_proofs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = parse_source_text(_CODE, log_failures=False)
    without_source = SattLineProgram(name="Main", code=code)
    project_without_source = SattLineProject.from_programs({"Main": without_source})
    with pytest.raises(StaleProjectError, match="no recorded source path"):
        project_declaration_revisions(project_without_source, "Main")

    existing = write_file(tmp_path / "direct", "Main.s", _CODE)
    with_path = SattLineProgram(name="Main", code=code, source_path=existing)
    project_without_proof = SattLineProject.from_programs({"Main": with_path})
    assert project_without_proof.source_snapshots == {}
    with pytest.raises(StaleProjectError, match="no source snapshot"):
        project_declaration_revisions(project_without_proof, "Main")

    root = tmp_path / "libs"
    path = _write_main(root)
    project = _load_project(root)
    edited = _CODE.replace("DateCode_ 2", "DateCode_ 3")
    assert len(edited) == len(_CODE)
    path.write_text(edited, encoding="utf-8")
    with pytest.raises(StaleProjectError, match="changed after the loaded AST"):
        project_declaration_revisions(project, "Main")

    fresh_root = tmp_path / "fresh"
    _write_main(fresh_root)
    fresh_project = _load_project(fresh_root)

    def unreadable(self: Path) -> bytes:
        raise OSError("permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", unreadable)
        with pytest.raises(StaleProjectError, match="could not be read"):
            project_declaration_revisions(fresh_project, "Main")


def test_project_revision_facts_bom_decoding_and_cache_hit_parity(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    bom_code = _CODE.replace(
        "BasePicture Invocation",
        "(* caf\xe9 *)\nBasePicture Invocation",
        1,
    )
    path = root / "Main.s"
    raw_bytes = b"\xef\xbb\xbf" + bom_code.encode("cp1252")
    path.write_bytes(raw_bytes)
    cache_dir = tmp_path / "cache"

    first_project = _load_project(root, cache_dir=cache_dir)
    first_program = first_project.get("Main")
    decoded = decode_source_bytes(raw_bytes, source_path=path, log_failures=False)
    assert decoded == bom_code
    assert decoded.startswith('"Syntax version 2.23"')
    assert "(* caf\xe9 *)" in decoded
    assert b"\xef\xbb\xbf" in raw_bytes
    assert first_project.source_snapshots[path].sha256
    assert first_project.cache_info.ast_misses == 1

    first_facts = project_declaration_revisions(first_project, "Main", source_text=decoded)
    expected = declaration_revisions(
        first_program.code,
        decoded,
        context=unit_revision_context(first_program),
    )
    assert first_facts == expected
    assert first_facts == project_declaration_revisions(first_project, "Main")

    second_project = _load_project(root, cache_dir=cache_dir)
    second_program = second_project.get("Main")
    assert second_project.cache_info.ast_hits == 1
    second_facts = project_declaration_revisions(second_project, "Main")
    assert second_facts == first_facts
    assert second_facts == declaration_revisions(
        second_program.code,
        decoded,
        context=unit_revision_context(second_program),
    )


_CONFLICT_CODE = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: Main"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "TYPEDEFINITIONS\n"
    "   Rec = RECORD DateCode_ 2\n"
    "      Value: integer;\n"
    "   ENDDEF (*first rec*);\n"
    "TYPEDEFINITIONS\n"
    "   Rec = RECORD DateCode_ 3\n"
    "      Value: integer;\n"
    "   ENDDEF (*second rec*);\n"
    "TYPEDEFINITIONS\n"
    "   Same = RECORD DateCode_ 6\n"
    "      Value: integer;\n"
    "   ENDDEF (*first same*);\n"
    "TYPEDEFINITIONS\n"
    "   Same = RECORD DateCode_ 6\n"
    "      Value: integer;\n"
    "   ENDDEF (*second same*);\n"
    "TYPEDEFINITIONS\n"
    "   TypeA = MODULEDEFINITION DateCode_ 4\n"
    "   ENDDEF (*first type*);\n"
    "TYPEDEFINITIONS\n"
    "   TypeA = MODULEDEFINITION DateCode_ 5\n"
    "   ENDDEF (*second type*);\n"
    "ENDDEF (*BasePicture*);\n"
)


@pytest.mark.parametrize("validate", [LoadValidation.NONE, LoadValidation.INVOKED, LoadValidation.FULL])
def test_project_revision_conflicts_and_duplicates_do_not_depend_on_load_validation(
    tmp_path: Path,
    validate: LoadValidation,
) -> None:
    root = tmp_path / "libs"
    _write_main(root, content=_CONFLICT_CODE)
    project = _load_project(root, validate=validate)

    inventory = project_declaration_revisions(project, "Main")
    records = [revision for revision in inventory.revisions if revision.name == "Rec"]
    same = [revision for revision in inventory.revisions if revision.name == "Same"]
    types = [revision for revision in inventory.revisions if revision.name == "TypeA"]
    assert len(records) == len(same) == len(types) == 2
    for member in records:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.CONFLICT
    for member in types:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.CONFLICT
    for member in same:
        assert member.duplicate is True
        assert member.datecode_conflict is DatecodeConflictState.NONE
    assert {revision.name for revision in inventory.conflicts} == {"Rec", "TypeA"}
    assert {revision.name for revision in inventory.duplicates} == {"Rec", "Same", "TypeA"}


def test_project_revision_facts_reject_undecodable_proven_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    _write_main(root)
    project = _load_project(root)

    def fail_decode(*args: object, **kwargs: object) -> str:
        raise ValueError("undecodable source")

    monkeypatch.setattr(project_revisions_module, "decode_source_bytes", fail_decode)
    with pytest.raises(StaleProjectError, match="could not be decoded"):
        project_declaration_revisions(project, "Main")
