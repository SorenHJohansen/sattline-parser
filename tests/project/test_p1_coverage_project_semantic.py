"""Focused coverage tests for project semantics and storage expansion."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import (
    BasePicture,
    FloatLiteral,
    IntLiteral,
    ModuleHeader,
    ScalarDatatype,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import (
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
)
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.models.walk import unit_declarations
from sattline_parser.names import fold_identifier
from sattline_parser.project import (
    CallKind,
    JournalCallLayoutFact,
    JournalLayoutRole,
    JournalRecordLayout,
    ReferenceOrigin,
    ResolvedCall,
    SattLineProgram,
    SattLineProject,
    SemanticCallSite,
    journal_tag_identity,
)
from sattline_parser.project import instance_semantics as instance_semantics_module
from sattline_parser.project import semantic_facts as semantic_facts_module
from sattline_parser.project import storage as storage_module
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.project.instance_semantics import (
    _argument_segments,
    _InstanceCallResolver,
    build_instance_call_sites,
)
from sattline_parser.project.resolution import dependency_entries_from_programs, moduletype_resolver
from sattline_parser.project.semantic_facts import (
    JournalAssociation,
    JournalAssociationStatus,
    JournalIdentity,
    JournalTag,
    _AssignmentLiteral,
    _FactBuilder,
)
from sattline_parser.project.storage import (
    ExpandedCallOccurrence,
    StorageExpansion,
    StorageUnitInput,
    StorageUnresolvedReason,
    build_storage_expansion,
)
from sattline_parser.validation.mapping_storage import (
    BindingStatus,
    FieldPath,
    MappingSourceKind,
    MappingStorage,
    StorageIdentity,
)
from sattline_parser.validation.symbols import Scope, ScopeKind
from sattline_parser.validation.type_graph import FieldDef, TypeGraph

from .._typing_support import invalid_value

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""


def _source(body: str, *, name: str = "Main") -> str:
    return (
        _HEADER.format(name=name)
        + "BasePicture Invocation\n"
        + "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        + "    ) : MODULEDEFINITION DateCode_ 1\n"
        + body
        + "ModuleDef\n"
        + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        + "ENDDEF (*BasePicture*);\n"
    )


def _storage_unit(source: str, *, name: str = "Main") -> StorageUnitInput:
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name=name, code=picture)
    records, _moduletypes = unit_declarations(picture)
    return StorageUnitInput(
        mapping_key=name.casefold(),
        unit_key=UnitIdentity.of(name).key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )


def _expansion_for_source(source: str, *, name: str = "Main") -> StorageExpansion:
    picture = parse_source_text(source, log_failures=False)
    program = SattLineProgram(name=name, code=picture)
    programs = {name.casefold(): program}
    entries = dependency_entries_from_programs(programs)
    lookup = {key: tuple(owners) for key, owners in entries.items()}
    resolver = moduletype_resolver(programs, lookup, dependency_entries=entries)
    records, _moduletypes = unit_declarations(picture)
    unit = StorageUnitInput(
        mapping_key=name.casefold(),
        unit_key=UnitIdentity.of(name).key,
        program=program,
        type_graph=TypeGraph.from_datatypes(records),
    )
    return build_storage_expansion([unit], moduletype_resolver=resolver)


def _resolver() -> _InstanceCallResolver:
    return _InstanceCallResolver(
        definition_key_for_location=lambda _owner, _path, _name: "ROOT",
        definition_key_for_node={},
        definition_lookup=lambda _key: None,
    )


def _occurrence_stub(**attributes: object) -> ExpandedCallOccurrence:
    defaults: dict[str, object] = {
        "scope": None,
        "type_graph": TypeGraph.from_datatypes(()),
        "ast_unit": SimpleNamespace(mapping_key="main", unit_key="MAIN"),
        "runtime_unit": SimpleNamespace(mapping_key="lib", unit_key="LIB"),
    }
    defaults.update(attributes)
    return invalid_value(SimpleNamespace(**defaults))


def _semantic_call(name: str, offset: int) -> ResolvedCall:
    return ResolvedCall(
        owner="OWNER",
        program="Probe",
        source="Probe.s",
        file="Probe.s",
        library=None,
        name=name,
        target=None,
        signature=None,
        call_kind=CallKind.PROCEDURE,
        line=1,
        column=1,
        length=1,
        module_path=("Probe",),
        span=SourceSpan(start=offset, end=offset + 1, line=1, column=1),
        argument_facts=(),
        unresolved_reason=None,
        origin=ReferenceOrigin.SOURCE,
    )


def _layout_fact(
    call: ResolvedCall,
    role: JournalLayoutRole,
    journal: JournalIdentity | None = None,
) -> JournalCallLayoutFact:
    return JournalCallLayoutFact(
        call=call,
        argument_position=4,
        parameter="Variable",
        role=role,
        layout=JournalRecordLayout(record_name="R", definition_key=None, components=()),
        journal=JournalIdentity() if journal is None else journal,
    )


def _tag_key(call: ResolvedCall) -> tuple[str, str, int, str, tuple[str, ...]]:
    return (call.owner, call.source, call.offset, call.name, call.instance_path)


def test_instance_expression_datatypes_cover_every_expression_kind() -> None:
    resolver = _resolver()
    occurrence = _occurrence_stub()

    assert resolver._instance_expression_datatype(occurrence, True) is ScalarDatatype.BOOLEAN
    assert resolver._instance_expression_datatype(occurrence, 7) is ScalarDatatype.INTEGER
    assert resolver._instance_expression_datatype(occurrence, 1.5) is ScalarDatatype.REAL
    assert resolver._instance_expression_datatype(occurrence, "text") is ScalarDatatype.STRING
    assert resolver._instance_expression_datatype(occurrence, Compare(VarRef("X"), "==", 1)) is ScalarDatatype.BOOLEAN
    assert (
        resolver._instance_expression_datatype(occurrence, BoolOp("AND", (VarRef("X"), VarRef("Y"))))
        is ScalarDatatype.BOOLEAN
    )
    assert resolver._instance_expression_datatype(occurrence, NotOp(VarRef("X"))) is ScalarDatatype.BOOLEAN
    assert (
        resolver._instance_expression_datatype(occurrence, BinOp(IntLiteral(1), "+", FloatLiteral(2.0)))
        is ScalarDatatype.REAL
    )
    assert resolver._instance_expression_datatype(occurrence, UnaryOp("-", IntLiteral(1))) is ScalarDatatype.INTEGER
    assert (
        resolver._instance_expression_datatype(occurrence, TernaryOp(branches=((True, IntLiteral(1)),), else_expr=None))
        is ScalarDatatype.INTEGER
    )
    assert (
        resolver._instance_expression_datatype(
            occurrence,
            TernaryOp(branches=((True, IntLiteral(1)),), else_expr=FloatLiteral(2.0)),
        )
        == ScalarDatatype.REAL
    )
    assert resolver._instance_expression_datatype(occurrence, FuncCall("Mystery", ())) is None
    assert resolver._instance_expression_datatype(occurrence, FuncCall("Abs", (IntLiteral(1),))) == (
        ScalarDatatype.INTEGER
    )
    assert resolver._instance_expression_datatype(occurrence, FuncCall("Abs", (True,))) is None
    assert resolver._instance_expression_datatype(occurrence, FuncCall("AbortListJournal", ())) is None
    assert resolver._instance_expression_datatype(occurrence, object()) is None


def test_argument_segments_falls_back_when_segments_have_no_spelling() -> None:
    argument = VarRef("Data.Value", segments=(IdentifierSegment("", False),))
    segments = _argument_segments(argument)
    assert [segment.spelling for segment in segments] == ["Data", "Value"]


def test_definition_owner_and_field_chain_branches() -> None:
    resolver = _resolver()
    owner_calls: list[str] = []

    class OwnerGraph:
        def owner_key_for_unit(self, mapping_key: str) -> tuple[str, str, None]:
            owner_calls.append(mapping_key)
            return ("unit", mapping_key, None)

    occurrence = _occurrence_stub(type_graph=OwnerGraph())
    assert resolver._definition_owner(occurrence, "MAIN") == ("unit", "main", None)
    assert resolver._definition_owner(occurrence, "LIB") == ("unit", "lib", None)
    assert resolver._definition_owner(occurrence, "OTHER") is None
    assert owner_calls == ["main", "lib"]

    field_variable = Variable(name="Value", datatype="integer")
    chain = (FieldDef(name="Value", datatype="integer", variable=field_variable),)
    resolver = _InstanceCallResolver(
        definition_key_for_location=lambda _owner, _path, _name: None,
        definition_key_for_node={id(field_variable): "FIELD"},
        definition_lookup=lambda _key: None,
    )

    class FieldGraph:
        def __init__(self, results: list[tuple[FieldDef, ...] | None]) -> None:
            self._results = list(results)
            self.calls: list[object] = []

        def resolve_field_path(
            self,
            _root_type: ScalarDatatype | str,
            _field_names: tuple[str, ...],
            *,
            owner: object = None,
        ) -> tuple[FieldDef, ...] | None:
            self.calls.append(owner)
            return self._results.pop(0)

    no_fields_graph = FieldGraph([])
    assert (
        resolver._field_chain_key(
            _occurrence_stub(type_graph=no_fields_graph),
            "Rec",
            (),
            None,
        )
        is None
    )
    assert no_fields_graph.calls == []

    none_graph = FieldGraph([None])
    assert (
        resolver._field_chain_key(
            _occurrence_stub(type_graph=none_graph),
            "Rec",
            ("Value",),
            None,
        )
        is None
    )
    assert none_graph.calls == [None]

    fallback_graph = FieldGraph([None, chain])
    owner = ("unit", "main", None)
    assert (
        resolver._field_chain_key(
            _occurrence_stub(type_graph=fallback_graph),
            "Rec",
            ("Value",),
            owner,
        )
        == "FIELD"
    )
    assert fallback_graph.calls == [owner, None]

    both_none_graph = FieldGraph([None, None])
    assert (
        resolver._field_chain_key(
            _occurrence_stub(type_graph=both_none_graph),
            "Rec",
            ("Value",),
            owner,
        )
        is None
    )


def test_reference_key_uses_ast_owner_when_units_differ() -> None:
    data = Variable(name="Data", datatype="Rec")
    scope = Scope(parent=None, declarations={"Data": data})
    owner_calls: list[str] = []

    class ReferenceGraph:
        def owner_key_for_unit(self, mapping_key: str) -> tuple[str, str, None]:
            owner_calls.append(mapping_key)
            return ("unit", mapping_key, None)

        def resolve_field_path(
            self,
            _root_type: ScalarDatatype | str,
            _field_names: tuple[str, ...],
            *,
            owner: object = None,
        ) -> tuple[FieldDef, ...] | None:
            del owner
            return None

    resolver = _InstanceCallResolver(
        definition_key_for_location=lambda _owner, _path, _name: None,
        definition_key_for_node={id(data): "ROOT"},
        definition_lookup=lambda _key: None,
    )
    occurrence = _occurrence_stub(
        scope=scope,
        type_graph=ReferenceGraph(),
        ast_unit=SimpleNamespace(mapping_key="main", unit_key="MAIN"),
        runtime_unit=SimpleNamespace(mapping_key="lib", unit_key="LIB"),
    )
    assert resolver._reference_key(occurrence, VarRef("Data.Value"), None, FieldPath()) == "ROOT"
    assert owner_calls == ["main"]


def test_latest_assignment_returns_none_without_an_active_record() -> None:
    item = _AssignmentLiteral(
        module_path=("Probe",),
        name_key=fold_identifier("Index"),
        offset=10,
        value=1,
        active_until=5,
    )
    builder = _FactBuilder(definitions={}, assignments={"OWNER": (item,)})
    probes = [
        SemanticCallSite(
            call=_semantic_call("Probe", offset),
            arguments=(VarRef("Index"),),
            scope=None,
            type_graph=TypeGraph.from_datatypes(()),
            program_code=BasePicture(header=ModuleHeader(name="Probe")),
        )
        for offset in (5, 20)
    ]
    assert builder.latest_assignment(probes[0], "Index") is None
    assert builder.latest_assignment(probes[1], "Index") is None


def test_layout_reads_without_a_tag_are_skipped() -> None:
    read = _layout_fact(
        _semantic_call("Read", 200),
        JournalLayoutRole.READ_DESTINATION,
        JournalIdentity(journal_node="N", journal_name="J"),
    )
    builder = _FactBuilder(definitions={}, assignments={})
    builder.journal_layouts.append(read)
    builder.build_layout_comparisons()
    assert builder.journal_layout_comparisons == []


def test_layout_candidate_indices_cover_empty_and_inconsistent_identities() -> None:
    read = _layout_fact(
        _semantic_call("Read", 200),
        JournalLayoutRole.READ_DESTINATION,
        JournalIdentity(),
    )
    tag = journal_tag_identity("TAG")
    read_entries = [(0, read, read.journal, tag)]
    empty_bucket: tuple[
        dict[tuple[str, str], list[int]],
        dict[StorageIdentity, list[int]],
        list[int],
        list[int],
    ] = ({}, {}, [], [0])
    assert semantic_facts_module._FactBuilder._layout_candidate_indices(
        JournalIdentity(), read_entries, empty_bucket
    ) == [0]

    inconsistent = invalid_value(
        SimpleNamespace(
            has_journal_name=True,
            journal_node=None,
            journal_name=None,
            channel_storage=None,
        )
    )
    empty_entries_bucket: tuple[
        dict[tuple[str, str], list[int]],
        dict[StorageIdentity, list[int]],
        list[int],
        list[int],
    ] = ({}, {}, [], [])
    assert (
        semantic_facts_module._FactBuilder._layout_candidate_indices(inconsistent, read_entries, empty_entries_bucket)
        == []
    )


def test_layout_comparison_skips_different_journal_association(monkeypatch: pytest.MonkeyPatch) -> None:
    tag = journal_tag_identity("TAG")
    write_call = _semantic_call("Write", 100)
    read_call = _semantic_call("Read", 200)
    builder = _FactBuilder(definitions={}, assignments={})
    builder.journal_layouts.extend(
        [
            _layout_fact(write_call, JournalLayoutRole.WRITE_ENTRY),
            _layout_fact(read_call, JournalLayoutRole.READ_DESTINATION),
        ]
    )
    builder.tag_by_call[_tag_key(write_call)] = tag
    builder.tag_by_call[_tag_key(read_call)] = tag

    def different(
        write_journal: JournalIdentity,
        read_journal: JournalIdentity,
        association_tag: JournalTag,
    ) -> JournalAssociation:
        return JournalAssociation(
            status=JournalAssociationStatus.DIFFERENT,
            write_journal=write_journal,
            read_journal=read_journal,
            tag=association_tag,
        )

    monkeypatch.setattr(semantic_facts_module, "_associate_journals", different)
    builder.build_layout_comparisons()
    assert builder.journal_layout_comparisons == []


def test_storage_task_depth_and_record_depth_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    child_source = _source(
        "SUBMODULES\n"
        "   Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 2\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Child*);\n"
    )
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_DEPTH", 0)
    expansion = _expansion_for_source(child_source)
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT and fact.path[-1] == "Child"
        for fact in expansion.inventory.unresolved
    )

    record_source = _source(
        "TYPEDEFINITIONS\n"
        "   LeafRec = RECORD DateCode_ 1\n"
        "      Leaf: integer;\n"
        "   ENDDEF (*LeafRec*);\n"
        "   OuterRec = RECORD DateCode_ 2\n"
        "      Inner: LeafRec;\n"
        "   ENDDEF (*OuterRec*);\n"
        "LOCALVARIABLES\n"
        "   V: OuterRec;\n"
    )
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_DEPTH", 1)
    deep_expansion = _expansion_for_source(record_source)
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT and "storage expansion depth" in (fact.detail or "")
        for fact in deep_expansion.inventory.unresolved
    )


def test_storage_frame_and_single_instance_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    frame_source = _source(
        "SUBMODULES\n"
        "   FrameA Invocation ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3 ) : MODULEDEFINITION DateCode_ 2 ( Frame_Module )\n"
        "   MODULEPARAMETERS\n"
        "      Value: integer := 0;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*FrameA*);\n"
    )
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_INSTANCES", 1)
    frame_expansion = _expansion_for_source(frame_source)
    assert len(frame_expansion.inventory.instances) == 1
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        and fact.path[-1] == "FrameA"
        and "instance count exceeds" in (fact.detail or "")
        for fact in frame_expansion.inventory.unresolved
    )

    single_source = _source(
        "SUBMODULES\n"
        "   Child Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : MODULEDEFINITION DateCode_ 2\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*Child*);\n"
    )
    single_expansion = _expansion_for_source(single_source)
    assert len(single_expansion.inventory.instances) == 1
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        and fact.path[-1] == "Child"
        and "instance count exceeds" in (fact.detail or "")
        for fact in single_expansion.inventory.unresolved
    )


def _module_with_code(code: str) -> str:
    return _source(
        "TYPEDEFINITIONS\n"
        "   Writer = MODULEDEFINITION DateCode_ 1\n"
        "   LOCALVARIABLES\n"
        "      X: integer;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        f"      {code}\n"
        "   ENDDEF (*Writer*);\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Writer;\n"
    )


def test_storage_code_block_call_and_assignment_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage_module, "_MAX_STORAGE_CODE_BLOCKS", 0)
    code_expansion = _expansion_for_source(_module_with_code("Abs(X);"))
    assert code_expansion.code_blocks == ()
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT and "code block count exceeds" in (fact.detail or "")
        for fact in code_expansion.inventory.unresolved
    )
    monkeypatch.undo()

    monkeypatch.setattr(storage_module, "_MAX_STORAGE_CALLS", 0)
    call_expansion = _expansion_for_source(_module_with_code("Abs(X);"))
    assert call_expansion.calls == ()
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        and "call occurrence count exceeds" in (fact.detail or "")
        for fact in call_expansion.inventory.unresolved
    )
    monkeypatch.undo()

    monkeypatch.setattr(storage_module, "_MAX_STORAGE_ASSIGNMENTS", 0)
    assignment_expansion = _expansion_for_source(_module_with_code("X = 1;"))
    assert assignment_expansion.assignments == ()
    assert any(
        fact.reason is StorageUnresolvedReason.EXPANSION_LIMIT
        and "assignment occurrence count exceeds" in (fact.detail or "")
        for fact in assignment_expansion.inventory.unresolved
    )


def test_storage_location_merges_datatype_and_definition_key() -> None:
    unit = _storage_unit(_source("LOCALVARIABLES\n   X: integer;\n"))
    builder = storage_module._InventoryBuilder(
        [],
        moduletype_resolver=moduletype_resolver({}, {}),
        definition_key_for_location=None,
        definition_key_for_node=None,
    )
    scope = Scope(owner=unit.unit_key, module_path=("Main",), kind=ScopeKind.BASE_PICTURE)
    runtime = storage_module._RuntimeScope(
        scope=scope,
        graph=unit.type_graph,
        ast_unit=unit,
        runtime_unit=unit,
    )
    identity = StorageIdentity(
        owner=unit.unit_key,
        module_path=("Main",),
        folded_segments=("X",),
        field_offset=FieldPath(),
    )
    common: dict[str, object] = {
        "identity": identity,
        "qualified_path": ("Main", "X"),
        "module_path": ("Main",),
        "variable_path": ("X",),
        "field_path": (),
        "modifiers": (),
        "const": False,
        "state": False,
    }
    assert builder._record_location(
        runtime,
        **invalid_value(common),
        datatype="integer",
        definition_key=None,
    )
    assert builder._record_location(
        runtime,
        **invalid_value(common),
        datatype="real",
        definition_key="KEY",
    )
    location = builder._locations[identity]
    assert location.datatype == "integer"
    assert location.definition_key == "KEY"

    assert storage_module._merge_storage_datatype("AnyType", "real") == "real"
    assert storage_module._merge_storage_datatype("real", "AnyType") == "real"
    assert storage_module._merge_storage_datatype("integer", "real") == "integer"


def _mapping_storage(target_name: str, *, selected: bool, occurrence_index: int = 0) -> MappingStorage:
    return MappingStorage(
        target=None,
        target_name=target_name,
        occurrence_index=occurrence_index,
        source_kind=MappingSourceKind.VARIABLE,
        source_segments=(),
        source_literal=None,
        declaring_module="",
        caller_module="",
        field_offset=FieldPath(),
        selected=selected,
    )


def test_storage_frame_variable_mapping_branches() -> None:
    unit = _storage_unit(_source("LOCALVARIABLES\n   X: integer;\n"))
    builder = storage_module._InventoryBuilder(
        [],
        moduletype_resolver=moduletype_resolver({}, {}),
        definition_key_for_location=None,
        definition_key_for_node=None,
    )
    variable = Variable(name="P", datatype="integer")
    unselected = _mapping_storage("P", selected=False, occurrence_index=1)
    other = _mapping_storage("Other", selected=True, occurrence_index=2)
    non_mapping = object()
    scope = Scope(
        parent=None,
        owner=unit.unit_key,
        module_path=("Main",),
        kind=ScopeKind.FRAME,
        declarations={"P": variable},
        mappings=(non_mapping, unselected, other),
        parameters=("P",),
    )
    runtime = storage_module._RuntimeScope(
        scope=scope,
        graph=unit.type_graph,
        ast_unit=unit,
        runtime_unit=unit,
    )
    fallback = builder._resolve_frame_variable(runtime, variable, None)
    assert fallback.status is BindingStatus.RESOLVED
    assert fallback.identity is not None
    assert fallback.source_name == "P"

    matching = _mapping_storage("P", selected=True, occurrence_index=3)
    matching_scope = Scope(
        parent=None,
        owner=unit.unit_key,
        module_path=("Main",),
        kind=ScopeKind.FRAME,
        declarations={"P": variable},
        mappings=(non_mapping, unselected, matching),
        parameters=("P",),
    )
    matching_runtime = replace(runtime, scope=matching_scope)
    resolved = builder._resolve_frame_variable(matching_runtime, variable, None)
    assert resolved.status is not BindingStatus.RESOLVED


def test_storage_instance_semantics_and_public_project_index() -> None:
    source = _source(
        "TYPEDEFINITIONS\n"
        "   Rec = RECORD DateCode_ 1\n"
        "      Value: real;\n"
        "   ENDDEF (*Rec*);\n"
        "TYPEDEFINITIONS\n"
        "   Helper = MODULEDEFINITION DateCode_ 2\n"
        "   MODULEPARAMETERS\n"
        "      Data: AnyType;\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ModuleCode\n"
        "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Abs(Data.Value);\n"
        "   ENDDEF (*Helper*);\n"
        "LOCALVARIABLES\n"
        "   A: Rec;\n"
        "SUBMODULES\n"
        "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Helper ( Data => A );\n"
    )
    project = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )
    assert project.index.instance_calls
    assert instance_semantics_module._file_name(invalid_value(project.get("Main"))) == "Main"

    expansion = _expansion_for_source(source)
    filtered = StorageExpansion(
        inventory=expansion.inventory,
        calls=(expansion.calls[0],),
        assignments=expansion.assignments,
    )
    calls = build_instance_call_sites(
        filtered,
        definition_key_for_location=lambda _owner, _path, _name: "ROOT",
        definition_key_for_node={},
        definition_lookup=lambda _key: None,
    )
    assert len(calls) == 1
