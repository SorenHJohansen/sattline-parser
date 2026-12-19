"""Reusable project query session, request validation, and selectors."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sattline_parser.project import (
    ExpandedModuleInstance,
    ProjectQueryError,
    ProjectQueryOutcome,
    ProjectQueryRequest,
    ProjectQueryRequestError,
    ProjectQuerySession,
    ResolvedDefinition,
    ResolvedParameterBinding,
    SattLineProject,
    parse_query_requests,
)
from sattline_parser.project import query_session as session_module

from .._typing_support import invalid_value
from .test_facts import _project


def _session() -> tuple[SattLineProject, ProjectQuerySession]:
    project = _project()
    return project, ProjectQuerySession(project)


def test_project_query_request_validation_and_mapping_shape() -> None:
    request = ProjectQueryRequest.from_mapping(
        {"what": "mappings", "target": "Main", "module": "Reader", "name": "Data", "limit": 2}
    )
    assert request == ProjectQueryRequest(what="mappings", target="Main", module="Reader", name="Data", limit=2)
    assert ProjectQueryRequest.from_mapping({"what": "definitions"}) == ProjectQueryRequest("definitions")

    cases: tuple[tuple[dict[str, object], str], ...] = (
        ({"what": "nope"}, "unknown project query kind"),
        ({"what": "definitions", "bogus": 1}, "unknown query field: 'bogus'"),
        ({}, "query request requires 'what'"),
        ({"what": 3}, "query field 'what' must be a string"),
        ({"what": "definitions", "target": 3}, "query field 'target' must be a string"),
        ({"what": "definitions", "module": 3}, "query field 'module' must be a string"),
        ({"what": "definitions", "name": 3}, "query field 'name' must be a string"),
        ({"what": "definitions", "limit": True}, "query field 'limit' must be a positive integer"),
        ({"what": "definitions", "limit": 0}, "query field 'limit' must be a positive integer"),
    )
    for payload, message in cases:
        with pytest.raises(ProjectQueryRequestError, match=message):
            ProjectQueryRequest.from_mapping(payload)

    with pytest.raises(ProjectQueryRequestError, match="unknown project query kind"):
        ProjectQueryRequest(what="nope")
    with pytest.raises(ProjectQueryRequestError, match="query field 'target' must be a string"):
        ProjectQueryRequest(what="definitions", target=invalid_value(3))
    with pytest.raises(ProjectQueryRequestError, match="query field 'limit' must be a positive integer"):
        ProjectQueryRequest(what="definitions", limit=0)


def test_parse_query_requests_validates_lines_and_empty_input() -> None:
    requests = parse_query_requests('\n{"what": "definitions"}\n  \n{"what": "calls", "target": "Main", "limit": 1}\n')
    assert requests == (
        ProjectQueryRequest("definitions"),
        ProjectQueryRequest("calls", target="Main", limit=1),
    )
    with pytest.raises(ProjectQueryRequestError, match=r"line 2: invalid JSON"):
        parse_query_requests('\n{"what": \n')
    with pytest.raises(ProjectQueryRequestError, match=r"line 1: request must be a JSON object"):
        parse_query_requests("[]\n")
    with pytest.raises(ProjectQueryRequestError, match=r"line 2: unknown query field"):
        parse_query_requests('\n{"what": "definitions", "extra": 1}\n')
    with pytest.raises(ProjectQueryRequestError, match="contains no requests"):
        parse_query_requests(" \n\t\n")


def test_lightweight_unit_records_do_not_build_definitions() -> None:
    project = _project()
    index = project.index
    records = session_module.project_unit_records(index)
    assert set(records) == {"MAIN", "OTHER"}
    assert records["MAIN"].program == "Main"
    assert records["MAIN"].owner == "MAIN"
    assert index._contexts == {}
    assert index._definitions_built is False
    assert session_module.resolve_project_unit(project, records, None) is None
    assert session_module.resolve_project_unit(project, records, "Other") is records["OTHER"]

    class _AlienProject:
        def get(self, _selector: str) -> object:
            raise KeyError(_selector)

    with pytest.raises(ProjectQueryError, match="Missing"):
        session_module.resolve_project_unit(invalid_value(_AlienProject()), records, "Missing")
    with pytest.raises(ProjectQueryError, match="Missing"):
        session_module.resolve_project_unit(project, records, "Missing")
    assert session_module.record_for_program(records, None) is None
    assert session_module.record_for_program(records, "Main") is records["MAIN"]
    assert session_module.record_for_program(records, "Missing") is None


def test_project_session_reuses_one_project_and_index(monkeypatch: pytest.MonkeyPatch) -> None:
    project, session = _session()
    assert session.project is project
    assert session.index is project.index
    first = session.execute({"what": "definitions", "target": "Main"})
    assert isinstance(first, ProjectQueryOutcome)
    assert first.ok is True
    assert first.error is None
    assert first.rows
    contexts = dict(session.index._contexts)
    context_ids = {key: id(value) for key, value in contexts.items()}
    second = session.execute(ProjectQueryRequest("definitions", target="Main"))
    assert second.ok is True
    assert second.rows == first.rows
    assert {key: id(value) for key, value in session.index._contexts.items()} == context_ids

    failed = session.execute({"what": "definitions", "target": "Missing"})
    assert failed.ok is False
    assert isinstance(failed.error, ProjectQueryError)
    outcomes = session.execute_many([{"what": "calls", "target": "Main", "limit": 1}, failed.request])
    assert len(outcomes) == 2
    assert outcomes[1].ok is False
    assert session.execute_many([]) == ()
    assert len(session.query({"what": "calls", "target": "Main", "limit": 1})) == 1
    with pytest.raises(TypeError):
        session.query(invalid_value(object()))
    with pytest.raises(TypeError, match="expected SattLineProject"):
        ProjectQuerySession(invalid_value(object()))
    with pytest.raises(TypeError, match="expected SattLineProject"):
        session_module._collect_project_query(
            invalid_value(object()),
            project.index,
            ProjectQueryRequest("definitions"),
        )
    del monkeypatch


def test_project_query_selectors_match_module_names_and_paths() -> None:
    _project_value, session = _session()
    mappings_reader = session.query({"what": "mappings", "target": "Main", "module": "Reader", "limit": 1})
    assert len(mappings_reader) == 1
    assert mappings_reader[0]["kind"] == "mapping"
    assert mappings_reader[0]["moduletype_name"] == "Reader"
    assert mappings_reader[0]["instance_path"] == ["Main", "First"]

    for selector in ("Main/TypeDef:Reader", "Main/Reader", "main/typedef:reader", "Main/First", "First"):
        rows = session.query({"what": "mappings", "target": "Main", "module": selector})
        assert rows, selector
        assert all(row["moduletype_name"] == "Reader" for row in rows)

    instances = session.query({"what": "instances", "target": "Main", "module": "Reader"})
    assert {_row_text(row["instance_kind"]) for row in instances} == {"module_type"}
    assert all(row["moduletype_name"] == "Reader" for row in instances)
    assert session.query({"what": "instances", "target": "Main", "module": "Main/First"})

    for what, selector in (
        ("definitions", "Reader"),
        ("references", "Main/TypeDef:Reader"),
        ("calls", "Main/TypeDef:Reader"),
        ("accesses", "Main"),
    ):
        rows = session.query({"what": what, "target": "Main", "module": selector, "limit": 1})
        assert len(rows) == 1, what


def test_project_query_selectors_reject_unknown_and_explain_path_shape() -> None:
    _project_value, session = _session()
    with pytest.raises(ProjectQueryError, match="module selector requires a path"):
        session.query({"what": "definitions", "module": ""})
    with pytest.raises(ProjectQueryError, match="not in the loaded graph"):
        session.query({"what": "definitions", "module": "Missing"})
    with pytest.raises(ProjectQueryError, match="not in the loaded graph"):
        session.query({"what": "definitions", "target": "Main", "module": "UnknownModule"})
    with pytest.raises(ProjectQueryError, match="not in the loaded graph"):
        session.query({"what": "mappings", "target": "Main", "module": "Main/First/Reader"})
    with pytest.raises(ProjectQueryError, match="known module or module type"):
        session.query({"what": "calls", "target": "Main", "module": "Main/TypeDef:RecA"})
    with pytest.raises(ProjectQueryError, match="matching module or instance path"):
        session.query({"what": "references", "target": "Main", "module": "Main/TypeDef:RecA"})
    with pytest.raises(ProjectQueryError, match="matching module or instance path"):
        session.query({"what": "accesses", "target": "Main", "module": "Main/TypeDef:RecA"})

    assert session.query({"what": "calls", "target": "Main", "module": "Main/TypeDef:RecA", "name": "NoSuchName"}) == ()
    assert session.query({"what": "references", "target": "Main", "name": "NoSuchName"}) == ()


def test_project_query_limit_builds_only_requested_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    _project_value, session = _session()
    full_mappings = session.query({"what": "mappings", "target": "Main"})
    assert len(full_mappings) > 1
    calls = 0
    original = session_module._project_mapping_row

    def counting_mapping_row(
        binding: ResolvedParameterBinding,
        record: session_module._ProjectUnit | None,
        instance: ExpandedModuleInstance | None = None,
    ) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return original(binding, record, instance)

    monkeypatch.setattr(session_module, "_project_mapping_row", counting_mapping_row)
    limited = session.query({"what": "mappings", "target": "Main", "limit": 1})
    assert len(limited) == 1
    assert calls == 1

    definition_calls = 0
    original_definition = session_module._project_definition_row

    def counting_definition_row(definition: ResolvedDefinition) -> dict[str, object]:
        nonlocal definition_calls
        definition_calls += 1
        return original_definition(definition)

    monkeypatch.setattr(session_module, "_project_definition_row", counting_definition_row)
    limited_defs = session.query({"what": "definitions", "target": "Main", "limit": 1})
    assert len(limited_defs) == 1
    assert definition_calls == 1


def test_mapping_row_branch_paths_for_missing_record_and_instance_path() -> None:
    project = _project()
    instance = next(
        item for item in project.index.storage_expansion("Main").inventory.instances if item.parameter_bindings
    )
    binding = instance.parameter_bindings[0]
    row_without_record = session_module._project_mapping_row(binding, None)
    assert row_without_record["owner"] is None
    assert row_without_record["moduletype_name"] is None
    empty_path_binding = replace(binding, instance_path=())
    row = session_module._project_mapping_row(empty_path_binding, None, instance)
    assert row["program"] is None
    assert row["instance_path"] == []
    assert row["moduletype_name"] == instance.moduletype_name


def _row_text(value: object) -> str:
    assert isinstance(value, str)
    return value
