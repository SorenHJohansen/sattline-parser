"""Public project scope access, GLOBAL routing, and scope/storage conformance."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import DataType, Variable
from sattline_parser.models.expressions import VarRef
from sattline_parser.models.identifiers import IdentifierSegment
from sattline_parser.outcomes import OutcomeKind, OutcomeReason
from sattline_parser.project import ProjectIndex, SattLineProgram, SattLineProject
from sattline_parser.project import index as index_module
from sattline_parser.project.identity import UnitIdentity
from sattline_parser.semantics import ScopeGraph, ScopeKind
from sattline_parser.validation.mapping_storage import GlobalResolution
from sattline_parser.validation.symbols import Scope
from sattline_parser.validation.symbols import ScopeKind as InternalScopeKind
from sattline_parser.validation.typing import FieldGraph


def _source(
    name: str,
    *,
    typedefs: str = "",
    locals_: str = "",
    submodules: str = "",
    module_code: str = "",
) -> str:
    typedef_block = f"TYPEDEFINITIONS\n{typedefs}" if typedefs else ""
    local_block = f"LOCALVARIABLES\n{locals_}" if locals_ else ""
    body_block = f"SUBMODULES\n{submodules}" if submodules else ""
    code_block = (
        "ModuleCode\n   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n" + module_code if module_code else ""
    )
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
        f"{typedef_block}{local_block}{body_block}"
        "ModuleDef\n"
        "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"{code_block}"
        "ENDDEF (*BasePicture*);\n"
    )


def _moduletype(name: str, params: tuple[str, ...]) -> str:
    parameter_lines = "".join(f"      {parameter}: integer;\n" for parameter in params)
    parameter_block = f"   MODULEPARAMETERS\n{parameter_lines}" if params else ""
    return (
        f"   {name} = MODULEDEFINITION DateCode_ 1\n"
        f"{parameter_block}"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        f"   ENDDEF (*{name}*);\n"
    )


def _instance(label: str, type_name: str, mappings: str = "") -> str:
    tail = f" (\n      {mappings});" if mappings else ";"
    return f"   {label} Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : {type_name}{tail}"


def test_project_scope_graph_is_public_cached_and_owner_library_aware() -> None:
    lib_a = SattLineProgram(
        name="LibA",
        library="LibA",
        code=parse_source_text(_source("LibA", typedefs=_moduletype("SharedType", ("AParam",))), log_failures=False),
    )
    lib_b = SattLineProgram(
        name="LibB",
        library="LibB",
        code=parse_source_text(_source("LibB", typedefs=_moduletype("SharedType", ("BParam",))), log_failures=False),
    )
    main_dep = SattLineProgram(
        name="MainDep",
        library="MainLib",
        code=parse_source_text(
            _source("MainDep", submodules=_instance("Inst", "SharedType")),
            log_failures=False,
        ),
        dependencies=("LibA", "LibB"),
    )
    main_local = SattLineProgram(
        name="MainLocal",
        library="MainLib",
        code=parse_source_text(
            _source(
                "MainLocal",
                typedefs=_moduletype("SharedType", ("LocalParam",)),
                submodules=_instance("Inst", "SharedType"),
            ),
            log_failures=False,
        ),
        dependencies=("LibA", "LibB"),
    )
    project = SattLineProject.from_programs(
        {
            "LibA": lib_a,
            "LibB": lib_b,
            "MainDep": main_dep,
            "MainLocal": main_local,
        }
    )
    index = project.index

    graph = index.scope_graph("MainDep")
    assert isinstance(graph, ScopeGraph)
    assert index.scope_graph("maindep") is graph
    assert graph.owner == UnitIdentity.of("MainDep").key
    assert graph.library == "MainLib"
    assert graph.record_graph is index.type_graph("MainDep")
    assert graph.root.owner == UnitIdentity.of("MainDep").key
    assert graph.root.library == "MainLib"

    resolved_type = graph.resolve_moduletype("sharedtype")
    assert resolved_type.kind is OutcomeKind.INHERITED
    assert resolved_type.moduletype is not None
    assert resolved_type.moduletype.name == "SharedType"
    assert [parameter.name for parameter in resolved_type.moduletype.moduleparameters] == ["BParam"]
    assert resolved_type.outcome.inherited_from is not None
    assert resolved_type.outcome.inherited_from.target == "SharedType"
    lib_b_owner = UnitIdentity.of("LibB").key
    assert (
        resolved_type.outcome.owner,
        resolved_type.outcome.library,
        resolved_type.outcome.inherited_from.owner,
        resolved_type.outcome.inherited_from.library,
    ) == (lib_b_owner, "LibB", lib_b_owner, "LibB")
    missing_type = graph.resolve_moduletype("MissingType")
    assert missing_type.reason is OutcomeReason.UNKNOWN_MODULE_TYPE
    assert missing_type.moduletype is None

    instance_scope = graph.scope_at(("MainDep", "Inst")).scope
    assert instance_scope is not None
    assert instance_scope.kind is ScopeKind.MODULE_TYPE_INSTANCE
    assert instance_scope.lookup("BParam").declaration is not None
    assert instance_scope.lookup("AParam").reason is OutcomeReason.SCOPE_MISSING
    assert instance_scope.caller_scope is not None
    assert instance_scope.lookup("Missing").reason is OutcomeReason.SCOPE_MISSING

    local_graph = index.scope_graph("MainLocal")
    local_resolution = local_graph.resolve_moduletype("SharedType")
    assert local_resolution.kind is OutcomeKind.RESOLVED
    assert local_resolution.local is True
    assert local_resolution.moduletype is not None
    assert local_resolution.outcome.owner == UnitIdentity.of("MainLocal").key
    local_instance = local_graph.scope_at(("MainLocal", "Inst")).scope
    assert local_instance is not None
    assert local_instance.lookup("LocalParam").declaration is not None
    assert local_instance.lookup("AParam").reason is OutcomeReason.SCOPE_MISSING

    try:
        index.scope_graph("MissingUnit")
    except KeyError as exc:
        assert "no loaded program" in str(exc)
    else:
        raise AssertionError("unknown unit must raise KeyError")


def test_project_index_global_lookup_routes_through_shared_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root_var = Variable(name="Global", datatype="real")
    root_scope = Scope(
        owner="GlobalCaller",
        module_path=("GlobalCaller",),
        kind=InternalScopeKind.BASE_PICTURE,
        declarations={"GLOBAL": root_var},
    )
    frame_scope = Scope(
        parent=root_scope,
        owner="GlobalCaller",
        module_path=("GlobalCaller", "Frame"),
        kind=InternalScopeKind.FRAME,
        declarations={"GLOBAL": Variable(name="Global", datatype="integer")},
    )
    real_resolve = index_module.resolve_global
    calls: list[tuple[object, object]] = []

    def spy(
        scope: Scope,
        source: tuple[IdentifierSegment, ...] | VarRef | str | None,
        records: Mapping[str, DataType] | None = None,
        type_graph: FieldGraph | None = None,
    ) -> GlobalResolution:
        calls.append((scope, source))
        return real_resolve(scope, source, records, type_graph)

    monkeypatch.setattr(index_module, "resolve_global", spy)
    assert ProjectIndex._lookup_global(frame_scope, IdentifierSegment("Global")) == (root_scope, root_var)
    assert ProjectIndex._lookup_global(frame_scope, IdentifierSegment("Missing")) is None
    assert calls
    assert calls[0][0] is frame_scope
    assert calls[0][1] == (IdentifierSegment("Global"),)


def test_project_scope_resolution_matches_parameter_bindings_and_globals() -> None:
    source = _source(
        "Main",
        typedefs=_moduletype("ChildType", ("Param", "Gain")),
        locals_=("   Shared: integer State := 0;\n   Fixed: integer Const := 0;\n   Actual: integer := 0;\n"),
        submodules=_instance(
            "Child",
            "ChildType",
            mappings="Param => GLOBAL Shared,\n      Gain => Fixed",
        ),
    )
    project = SattLineProject.from_programs(
        {"Main": SattLineProgram(name="Main", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.scope_graph("Main")
    root = graph.root
    shared_declaration = root.lookup("Shared").declaration
    fixed_declaration = root.lookup("Fixed").declaration
    assert shared_declaration is not None
    assert shared_declaration.state is True
    assert fixed_declaration is not None
    assert fixed_declaration.const is True
    child_scope = graph.scope_at(("Main", "Child")).scope
    assert child_scope is not None
    assert child_scope.kind is ScopeKind.MODULE_TYPE_INSTANCE
    assert child_scope.caller_scope is root
    assert child_scope.lookup("Param").declaration is not None
    assert child_scope.lookup("Shared").reason is OutcomeReason.BOUNDARY_BLOCKED

    global_mapping = child_scope.resolve_mapping("Param")
    assert global_mapping.kind is OutcomeKind.INHERITED
    assert global_mapping.state is True
    assert global_mapping.storage is not None
    assert global_mapping.storage.owner == UnitIdentity.of("Main").key
    assert global_mapping.storage.segments == ("SHARED",)

    gain_mapping = child_scope.resolve_mapping("Gain")
    assert gain_mapping.kind is OutcomeKind.INHERITED
    assert gain_mapping.const is True
    assert gain_mapping.writable is False
    assert gain_mapping.storage is not None
    assert gain_mapping.storage.segments == ("FIXED",)

    bindings = {binding.formal_name: binding for binding in index.parameter_bindings("Main")}
    assert bindings["Param"].source_storage is not None
    assert global_mapping.storage is not None
    assert bindings["Param"].source_storage.owner == global_mapping.storage.owner
    assert bindings["Param"].source_storage.module_path == global_mapping.storage.module_path
    assert bindings["Param"].source_storage.folded_segments == global_mapping.storage.segments
    assert bindings["Param"].alias_depth == (global_mapping.alias_depth or 0)
    assert bindings["Gain"].source_storage is not None
    assert gain_mapping.storage is not None
    assert bindings["Gain"].source_storage.owner == gain_mapping.storage.owner
    assert bindings["Gain"].source_storage.folded_segments == gain_mapping.storage.segments


def test_project_scope_sequences_match_storage_expansion_helpers() -> None:
    source = _source(
        "SeqUnit",
        locals_="   Sink: boolean := False;\n",
        module_code=(
            "      SEQUENCE Phase (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0\n"
            "         SEQINITSTEP StartStep\n"
            "         SEQTRANSITION TrStart WAIT_FOR StartStep.X\n"
            "         SEQSTEP Running\n"
            "            ACTIVECODE\n"
            "               Sink = Running.X;\n"
            "      ENDSEQUENCE\n"
        ),
    )
    project = SattLineProject.from_programs(
        {"SeqUnit": SattLineProgram(name="SeqUnit", code=parse_source_text(source, log_failures=False))}
    )
    index = project.index
    graph = index.scope_graph("SeqUnit")
    generated = graph.root.generated_sequences
    assert set(generated) == {"PHASE", "STARTSTEP", "TRSTART", "RUNNING"}
    locations = index.storage_locations("SeqUnit")
    display_paths = {location.display_path for location in locations}
    assert any(path.startswith("SeqUnit.Phase.") for path in display_paths)
    assert any(path.startswith("SeqUnit.StartStep.") for path in display_paths)
    assert any(path.startswith("SeqUnit.Running.") for path in display_paths)
    declaration_names = {declaration.name for declaration in graph.root.declarations.values()}
    assert {"Phase", "StartStep", "TrStart", "Running"} <= declaration_names
    first = graph.scope_at(("SeqUnit",)).scope
    assert first is not None
    assert first is graph.root
    assert first.caller_scope is None
    assert first.is_boundary is False
