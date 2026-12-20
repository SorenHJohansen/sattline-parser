from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

import sattline_parser.review as review_module
from sattline_parser.models.ast_model import SourceSpan
from sattline_parser.project import (
    LoadMode,
    ProjectQueryRequest,
    ProjectQuerySession,
    SattLineProgram,
    SattLineProject,
    discover_targets,
)
from sattline_parser.project.locate import LocatedEntity, LocateRequest, build_entity_index
from sattline_parser.project.session import ProjectSession, StaleProjectError
from sattline_parser.source_io import parse_source_file, parse_source_text
from tests._typing_support import invalid_value
from tests.project.test_locate import _SOURCE

_LOAD_SOURCE = """"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: Prog"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _project(path: Path) -> SattLineProject:
    program = SattLineProgram(name="LocateSample", code=parse_source_file(path, log_failures=False), source_path=path)
    return SattLineProject.from_programs({"LocateSample": program})


def test_session_refuses_a_read_after_a_same_size_edit_with_same_mtime(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))
    before = path.stat()
    session.locate(LocateRequest("SpeedRef"))

    path.write_bytes(path.read_bytes().replace(b"SpeedRef", b"SpeedXef"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert session.freshness().stale
    with pytest.raises(StaleProjectError):
        session.locate(LocateRequest("SpeedRef"))


def test_refresh_discards_derived_indexes(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))
    first = session.entity_index()
    session.refresh(_project(path))
    assert session.entity_index() is not first


def test_session_slices_exact_original_text_and_context(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))
    entity = session.locate(LocateRequest("SpeedRef")).matches[0].entity
    exact = session.source_slice(entity)
    assert exact.slice_text == exact.span_text == "SpeedRef"
    context = session.source_slice(entity, lines=1)
    assert context.slice_text == "LOCALVARIABLES\n   SpeedRef: real := 50.0;\n\n"


def test_locate_reuses_loaded_ast_and_indexes_comments_and_literals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))

    def fail_review(*args: object, **kwargs: object) -> object:
        raise AssertionError("locate must not reparse source through review_source_file")

    def fail_parse(*args: object, **kwargs: object) -> object:
        raise AssertionError("locate must not reparse source")

    monkeypatch.setattr(review_module, "review_source_file", fail_review)
    monkeypatch.setattr(review_module, "review_source_text", fail_review)
    monkeypatch.setattr(review_module, "parse_source_text", fail_parse)

    literal_matches = [
        match for match in session.locate(LocateRequest("50.0")).matches if match.entity.kind == "literal"
    ]
    assert len(literal_matches) == 1
    literal = literal_matches[0].entity
    assert literal.span is not None
    assert _SOURCE[literal.span.start : literal.span.end] == "50.0"

    comment_matches = [
        match for match in session.locate(LocateRequest("LocateSample")).matches if match.entity.kind == "comment"
    ]
    assert len(comment_matches) == 1
    comment = comment_matches[0].entity
    assert comment.span is not None
    assert _SOURCE[comment.span.start : comment.span.end] == "(*LocateSample*)"


def test_build_entity_index_decodes_source_text_when_not_supplied(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    project = _project(path)
    index = build_entity_index(project, project.index)
    comment = next(record.entity for record in index.records if record.entity.kind == "comment")
    assert comment.span is not None
    assert _SOURCE[comment.span.start : comment.span.end] == "(*LocateSample*)"


def test_project_query_session_shares_session_state_and_freshness(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectQuerySession(_project(path))
    assert session.query(ProjectQueryRequest("definitions", target="LocateSample"))
    assert session.freshness().fresh
    path.write_text(_SOURCE.replace("SpeedRef", "SpeedXef"), encoding="cp1252")
    with pytest.raises(StaleProjectError):
        session.query(ProjectQueryRequest("definitions", target="LocateSample"))


def _write_unit(root: Path, name: str, suffix: str = ".s", text: str = _LOAD_SOURCE) -> Path:
    path = root / f"{name}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="cp1252")
    return path


def test_session_reports_added_unit_for_default_load_discovery(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main")
    project = SattLineProject.load([root], LoadMode.DRAFT)
    session = ProjectSession(project)
    assert session.freshness().fresh

    _write_unit(root, "Added")

    state = session.freshness()
    assert state.stale
    assert state.added == ("Added",)
    assert state.changed == ()
    assert state.removed == ()
    with pytest.raises(StaleProjectError, match="Added"):
        session.locate(LocateRequest("SpeedRef"))


def test_session_retains_default_scope_from_discover_targets(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main")
    targets = discover_targets([root], mode=LoadMode.DRAFT)
    project = SattLineProject.load([root], LoadMode.DRAFT, targets)
    session = ProjectSession(project)
    assert session.freshness().fresh

    _write_unit(root, "Added")

    assert session.freshness().added == ("Added",)


def test_session_ignores_added_file_outside_explicit_target_set(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main")
    project = SattLineProject.load([root], LoadMode.DRAFT, targets=("Main",))
    session = ProjectSession(project)
    assert session.freshness().fresh

    _write_unit(root, "Other")

    state = session.freshness()
    assert state.fresh
    assert state.added == ()


def test_session_ignores_added_files_outside_roots_and_ignored_entries(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main")
    project = SattLineProject.load([root], LoadMode.DRAFT)
    session = ProjectSession(project)
    other_root = tmp_path / "OtherLib"
    _write_unit(other_root, "Outside")

    _write_unit(root, "Notes", suffix=".txt")
    _write_unit(root, "Pump.v2")
    _write_unit(root, "Nested/Gamma")
    (root / "Folder.s").mkdir()

    assert session.freshness().fresh


def test_session_uses_selected_mode_and_strictness_for_added_units(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main", suffix=".x")
    project = SattLineProject.load([root], LoadMode.OFFICIAL, strict=True)
    session = ProjectSession(project)
    assert session.freshness().fresh

    _write_unit(root, "DraftOnly", suffix=".s")
    assert session.freshness().fresh

    _write_unit(root, "OfficialOnly", suffix=".x")
    assert session.freshness().added == ("OfficialOnly",)

    relaxed_root = tmp_path / "Relaxed"
    _write_unit(relaxed_root, "Main", suffix=".x")
    relaxed = ProjectSession(SattLineProject.load([relaxed_root], LoadMode.OFFICIAL, strict=False))
    _write_unit(relaxed_root, "DraftFallback", suffix=".s")
    assert relaxed.freshness().added == ("DraftFallback",)


def test_session_detects_changed_and_removed_loaded_units(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    main_path = _write_unit(root, "Main")
    other_path = _write_unit(root, "Other")
    session = ProjectSession(SattLineProject.load([root], LoadMode.DRAFT))
    assert session.freshness().fresh

    other_path.write_text(_LOAD_SOURCE + "\n", encoding="cp1252")
    changed = session.freshness()
    assert changed.changed == ("other",)
    assert changed.removed == ()
    assert changed.added == ()

    main_path.unlink()
    removed = session.freshness()
    assert removed.removed == ("main",)
    assert removed.changed == ("other",)
    assert removed.added == ()


def test_session_detects_loaded_same_size_edit_with_preserved_mtime(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    path = _write_unit(root, "Main")
    session = ProjectSession(SattLineProject.load([root], LoadMode.DRAFT))
    before = path.stat()
    replacement = _LOAD_SOURCE.replace("Prog", "Prag")
    assert len(replacement) == len(_LOAD_SOURCE)
    path.write_bytes(replacement.encode("cp1252"))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    state = session.freshness()
    assert state.stale
    assert state.changed == ("main",)
    assert state.added == ()
    assert state.removed == ()


def test_session_from_programs_keeps_no_discovery_scope(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))
    _write_unit(tmp_path, "NewUnit")

    state = session.freshness()
    assert state.fresh
    assert state.added == ()


def test_load_many_projects_retain_the_shared_discovery_scope(tmp_path: Path) -> None:
    root = tmp_path / "Lib"
    _write_unit(root, "Main")
    result = SattLineProject.load_many([root], LoadMode.DRAFT)
    project = result["Main"].project
    assert project is not None
    session = ProjectSession(project)
    _write_unit(root, "Added")
    assert session.freshness().added == ("Added",)


def test_session_exposes_project_and_index_and_rejects_foreign_projects(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    project = _project(path)
    session = ProjectSession(project)

    assert session.project is project
    assert session.index is project.index
    with pytest.raises(TypeError, match="expected SattLineProject, got object"):
        ProjectSession(invalid_value(object()))
    with pytest.raises(TypeError, match="expected SattLineProject, got object"):
        session.refresh(invalid_value(object()))


def test_session_source_slice_rejects_missing_span_unknown_unit_and_missing_source(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252", newline="\n")
    session = ProjectSession(_project(path))
    entity = session.locate(LocateRequest("SpeedRef")).matches[0].entity

    with pytest.raises(ValueError, match="entity has no source span"):
        session.source_slice(replace(entity, span=None))
    with pytest.raises(ValueError, match="unknown unit 'Missing'"):
        session.source_slice(replace(entity, unit="Missing"))

    sourceless = SattLineProgram(name="NoPath", code=parse_source_text(_SOURCE, log_failures=False))
    sourceless_session = ProjectSession(SattLineProject.from_programs({"NoPath": sourceless}))
    sourceless_entity = LocatedEntity(
        id="literal:NoPath",
        unit="NoPath",
        kind="literal",
        name="50.0",
        module_path=(),
        span=SourceSpan(start=0, end=0, line=1, column=1),
        is_definition=False,
    )
    with pytest.raises(ValueError, match="unit 'NoPath' has no source file"):
        sourceless_session.source_slice(sourceless_entity)
