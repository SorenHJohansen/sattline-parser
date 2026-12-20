from __future__ import annotations

import os
from pathlib import Path

import pytest

import sattline_parser.review as review_module
from sattline_parser.project import ProjectQueryRequest, ProjectQuerySession, SattLineProgram, SattLineProject
from sattline_parser.project.locate import LocateRequest, build_entity_index
from sattline_parser.project.session import ProjectSession, StaleProjectError
from sattline_parser.source_io import parse_source_file
from tests.project.test_locate import _SOURCE


def _project(path: Path) -> SattLineProject:
    program = SattLineProgram(name="LocateSample", code=parse_source_file(path, log_failures=False), source_path=path)
    return SattLineProject.from_programs({"LocateSample": program})


def test_session_refuses_a_read_after_a_same_size_edit_with_same_mtime(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252")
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
    path.write_text(_SOURCE, encoding="cp1252")
    session = ProjectSession(_project(path))
    first = session.entity_index()
    session.refresh(_project(path))
    assert session.entity_index() is not first


def test_session_slices_exact_original_text_and_context(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252")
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
    path.write_text(_SOURCE, encoding="cp1252")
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
    path.write_text(_SOURCE, encoding="cp1252")
    project = _project(path)
    index = build_entity_index(project, project.index)
    comment = next(record.entity for record in index.records if record.entity.kind == "comment")
    assert comment.span is not None
    assert _SOURCE[comment.span.start : comment.span.end] == "(*LocateSample*)"


def test_project_query_session_shares_session_state_and_freshness(tmp_path: Path) -> None:
    path = tmp_path / "LocateSample.s"
    path.write_text(_SOURCE, encoding="cp1252")
    session = ProjectQuerySession(_project(path))
    assert session.query(ProjectQueryRequest("definitions", target="LocateSample"))
    assert session.freshness().fresh
    path.write_text(_SOURCE.replace("SpeedRef", "SpeedXef"), encoding="cp1252")
    with pytest.raises(StaleProjectError):
        session.query(ProjectQueryRequest("definitions", target="LocateSample"))
