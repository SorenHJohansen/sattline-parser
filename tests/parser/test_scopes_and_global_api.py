"""Public scope/global API export, import-boundary, and reason coverage tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import sattline_parser.semantics as semantics
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    MappingSource,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Variable,
)
from sattline_parser.models.expressions import VarRef
from sattline_parser.names import fold_identifier
from sattline_parser.outcomes import OutcomeKind, OutcomeReason, ResolutionOutcome
from sattline_parser.semantics import (
    LexicalScope,
    RecordGraph,
    ScopeGraph,
    ScopeKind,
    VisibleDefinitions,
    resolve_global,
    resolve_mapping,
    resolve_name,
    resolve_variable,
)
from sattline_parser.validation.mapping_storage import build_mapping_storage
from sattline_parser.validation.public_scope import lexical_scope_from_core
from sattline_parser.validation.symbols import Scope

_SRC = Path(__file__).resolve().parents[2] / "src"


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
    )


def _var(name: str, datatype: str = "integer", *, const: bool = False, state: bool = False) -> Variable:
    return Variable(name=name, datatype=datatype, const=const, state=state)


def _scope(
    declarations: list[Variable] | None = None,
    *,
    owner: str = "Unit",
    module_path: tuple[str, ...] = ("Base",),
    kind: ScopeKind = ScopeKind.BASE_PICTURE,
    parent: Scope | None = None,
    mappings: tuple[object, ...] = (),
    parameters: tuple[str, ...] = (),
) -> Scope:
    return Scope(
        parent=parent,
        owner=owner,
        module_path=module_path,
        kind=kind,
        declarations={fold_identifier(variable.name): variable for variable in declarations or []},
        mappings=mappings,
        parameters=parameters,
    )


def _mapping(target: str, source: str | None, *, is_global: bool = False) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(target),
        source_type=MappingSource.VARIABLE if source is not None and not is_global else MappingSource.VALUE,
        is_duration=False,
        is_source_global=is_global,
        source=None if source is None else VarRef(source),
    )


class _CyclingScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        return (self, self)


class _NoCapabilityScope(Scope):
    def declaration_scopes(self) -> tuple[Scope, ...]:
        raise TypeError("scope capability unavailable")


def test_semantics_import_does_not_load_project_layer() -> None:
    completed = _run("import sys, sattline_parser.semantics; print('sattline_parser.project' in sys.modules)")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


def test_semantics_publishes_scope_api_and_no_raw_scope_type() -> None:
    expected = {
        "LexicalScope",
        "ScopeGraph",
        "ScopeDeclaration",
        "ScopeMapping",
        "ScopeDeclarationResolution",
        "ScopeVariableResolution",
        "ScopeBindingResolution",
        "ScopeGlobalResolution",
        "ScopeModuleTypeResolution",
        "ScopePathResolution",
        "ScopeKind",
        "ScopeOrigin",
        "MappingSourceKind",
        "GeneratedSequenceDeclaration",
        "SequenceKind",
        "FieldAvailability",
        "VisibleDefinitions",
        "available_fields",
        "resolve_name",
        "resolve_variable",
        "resolve_mapping",
        "resolve_global",
        "resolve_moduletype",
    }
    assert expected <= set(semantics.__all__)
    assert "Scope" not in semantics.__all__
    assert "resolve_var" not in semantics.__all__


def test_public_resolution_reasons_are_explicit_and_closed() -> None:
    record = DataType(name="Rec", description=None, datecode=None, var_list=[_var("Leaf")])
    alias_target = _var("Alias")
    alias_binding = build_mapping_storage(
        [_mapping("Alias", "Value")],
        [alias_target],
        declaring_module="Root",
        caller_module="Root",
    )[0]
    caller = _scope(
        [alias_target, _var("Value")],
        owner="Root",
        mappings=(alias_binding,),
    )
    child = lexical_scope_from_core(
        _scope(
            [_var("Target"), _var("BadTarget")],
            owner="Child",
            module_path=("Base", "Child"),
            kind=ScopeKind.SINGLE_MODULE,
            parent=caller,
            mappings=(
                _mapping("Target", "Alias"),
                _mapping("BadTarget", "Missing"),
            ),
            parameters=("Target", "BadTarget"),
        )
    )

    assert resolve_name(child, "Target").kind is OutcomeKind.RESOLVED
    assert resolve_name(child, "Alias").reason is OutcomeReason.BOUNDARY_BLOCKED
    assert resolve_name(child, "NoSuch").reason is OutcomeReason.SCOPE_MISSING
    assert child.resolve_variable("").reason is OutcomeReason.SOURCE_MISSING
    assert child.resolve_variable("NoSuch").reason is OutcomeReason.SCOPE_MISSING
    assert child.resolve_variable("Target").kind is OutcomeKind.INHERITED
    assert resolve_variable(child, "Target").kind is OutcomeKind.INHERITED
    assert child.resolve_mapping("Target").kind is OutcomeKind.INHERITED
    assert child.resolve_mapping("BadTarget").reason is OutcomeReason.SCOPE_MISSING
    assert child.resolve_mapping("NoFormal").reason is OutcomeReason.UNKNOWN_TARGET
    assert child.resolve_mapping("Target", occurrence_index=1).reason is OutcomeReason.SOURCE_MISSING

    bad_root = lexical_scope_from_core(
        _scope(
            [_var("A")],
            owner="Broken",
            kind=ScopeKind.SINGLE_MODULE,
            mappings=(
                build_mapping_storage(
                    [_mapping("A", "Missing")],
                    [_var("A")],
                    declaring_module="Unit",
                    caller_module="Unit",
                )[0],
            ),
        )
    )
    assert bad_root.resolve_variable("A").reason is OutcomeReason.ALIAS_BROKEN
    cycle_root = lexical_scope_from_core(
        _scope(
            [_var("A")],
            owner="Cycle",
            kind=ScopeKind.SINGLE_MODULE,
            mappings=(
                build_mapping_storage(
                    [_mapping("A", "A")],
                    [_var("A")],
                    declaring_module="Unit",
                    caller_module="Unit",
                )[0],
            ),
        )
    )
    assert cycle_root.resolve_variable("A").reason is OutcomeReason.ALIAS_CYCLE
    assert cycle_root.resolve_mapping("A").reason is OutcomeReason.ALIAS_CYCLE

    record_graph = RecordGraph.from_datatypes([record])
    known = lexical_scope_from_core(_scope([_var("Value", "Rec")], owner="Root"))
    assert known.resolve_variable("Value.Missing", record_graph=record_graph).reason is OutcomeReason.UNKNOWN_FIELD
    assert known.resolve_variable("Value.Missing").reason is OutcomeReason.FIELD_UNPROVEN

    missing_instance = ModuleTypeInstance(
        header=ModuleHeader(name="Inst"),
        moduletype_name="NoSuchType",
    )
    picture = BasePicture(
        header=ModuleHeader(name="Root"),
        submodules=[missing_instance],
    )
    graph = ScopeGraph.from_basepicture(picture)
    assert graph.resolve_moduletype("NoSuchType").reason is OutcomeReason.UNKNOWN_MODULE_TYPE

    assert child.resolve_global("NoGlobal").reason is OutcomeReason.GLOBAL_TOP
    assert child.resolve_global("").reason is OutcomeReason.SOURCE_MISSING
    assert resolve_global(child, "NoGlobal").reason is OutcomeReason.GLOBAL_TOP
    cycle = lexical_scope_from_core(
        _CyclingScope(
            parent=None,
            owner="Cycle",
            module_path=("Base",),
            kind=ScopeKind.BASE_PICTURE,
            declarations={fold_identifier("Known"): _var("Known")},
        )
    )
    assert cycle.resolve_global("Known").reason is OutcomeReason.GLOBAL_CYCLE
    no_capability = lexical_scope_from_core(
        _NoCapabilityScope(
            parent=None,
            owner="NoCapability",
            module_path=("Base",),
            kind=ScopeKind.BASE_PICTURE,
            declarations={fold_identifier("Known"): _var("Known")},
        )
    )
    assert no_capability.resolve_global("Known").reason is OutcomeReason.GLOBAL_NO_CAPABILITY

    formals_unknown_picture = BasePicture(
        header=ModuleHeader(name="Root"),
        localvariables=[_var("Actual")],
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="Inst"),
                moduletype_name="Unknown",
                parametermappings=[_mapping("P", "Actual")],
            )
        ],
    )
    formals_unknown_graph = ScopeGraph.from_basepicture(formals_unknown_picture)
    formals_unknown = formals_unknown_graph.scope_at(("Root", "Inst")).scope
    assert formals_unknown is not None
    outcome = formals_unknown.resolve_mapping("P")
    assert outcome.kind is OutcomeKind.UNPROVEN
    assert outcome.reason is OutcomeReason.FORMALS_UNKNOWN

    assert isinstance(outcome.outcome, ResolutionOutcome)
    assert isinstance(child, LexicalScope)
    assert isinstance(graph, ScopeGraph)
    assert isinstance(VisibleDefinitions(), VisibleDefinitions)
    assert resolve_mapping(child, "Target").resolved is True


def test_public_moduletype_picture_mapping_resolution() -> None:
    moduletype = ModuleTypeDef(
        name="Pump",
        moduleparameters=[_var("Speed")],
    )
    instance = ModuleTypeInstance(
        header=ModuleHeader(name="Inst"),
        moduletype_name="Pump",
        parametermappings=[_mapping("Speed", "Actual")],
    )
    picture = BasePicture(
        header=ModuleHeader(name="Root"),
        localvariables=[_var("Actual")],
        submodules=[instance],
        moduletype_defs=[moduletype],
    )
    graph = ScopeGraph.from_basepicture(picture)
    scope = graph.scope_at(("Root", "Inst")).scope
    assert scope is not None
    assert scope.resolve_mapping("Speed").resolved is True
    assert resolve_mapping(scope, "Speed").kind is OutcomeKind.INHERITED
