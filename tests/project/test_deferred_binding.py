"""Per-unit deferred type-reference binding and diagnostics preservation."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from sattline_parser.api import parse_source_text
from sattline_parser.models.ast_model import BasePicture, DataType, ModuleTypeDef
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject
from sattline_parser.project import scope as scope_module
from sattline_parser.project.models import SattLineProgram, SidecarState
from sattline_parser.project.plan import ResolvedArtifact
from sattline_parser.project.scope import ProjectValidator
from sattline_parser.validation.diagnostics import Diagnostic, DiagnosticCode

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-06-19-12:00:00.000, name: {name}\"
"""


def _source(name: str, body: str = "") -> str:
    return (
        _HEADER.format(name=name)
        + f"""
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
{body}
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""
    )


def _project_files(root: Path) -> None:
    write_file(
        root,
        "Dep.s",
        _source(
            "Dep",
            """
TYPEDEFINITIONS
   Viewer = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Out: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Viewer COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Out = DepUndefined;
   ENDDEF (*Viewer*);
LOCALVARIABLES
   DepBad: MissingDepType;
""",
        ),
    )
    write_file(
        root,
        "Main.s",
        _source(
            "Main",
            """
LOCALVARIABLES
   MainBad: MissingMainType;
   Out: integer;
SUBMODULES
   Display Invocation ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4 ) : Viewer;
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Out = MainUndefined;
""",
        ),
    )
    write_file(root, "Main.l", "Dep\n")


def _spy_binding(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    original = scope_module.check_type_references

    def spy(
        bp: BasePicture,
        errors: list[Diagnostic],
        *,
        external_datatypes: Sequence[DataType] = (),
        external_moduletype_defs: Sequence[ModuleTypeDef] = (),
    ) -> None:
        calls.append(bp.name)
        original(
            bp,
            errors,
            external_datatypes=external_datatypes,
            external_moduletype_defs=external_moduletype_defs,
        )

    monkeypatch.setattr(scope_module, "check_type_references", spy)
    return calls


def test_warm_load_defers_type_reference_binding_per_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    _project_files(root)
    cache_dir = tmp_path / "cache"
    calls = _spy_binding(monkeypatch)

    cold = SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        cache_dir=cache_dir,
        validate=LoadValidation.NONE,
    )
    assert cold.cache_info.ast_misses == 2
    assert calls == []

    warm = SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        cache_dir=cache_dir,
        validate=LoadValidation.NONE,
    )
    assert warm.cache_info.ast_hits == 2
    assert warm.cache_info.ast_misses == 0
    assert calls == []

    main_diagnostics = warm.get("Main").diagnostics
    assert [diagnostic.code.name for diagnostic in main_diagnostics] == ["UNKNOWN_DATATYPE_NAME"]
    assert len(calls) == 1
    assert warm.get("Main").diagnostics == main_diagnostics
    assert len(calls) == 1

    dep_diagnostics = warm.get("Dep").diagnostics
    assert [diagnostic.code.name for diagnostic in dep_diagnostics] == ["UNKNOWN_DATATYPE_NAME"]
    assert len(calls) == 2
    assert warm.get("Dep").diagnostics == dep_diagnostics
    assert len(calls) == 2


def test_deferred_binding_preserves_invoked_diagnostic_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    _project_files(root)
    calls = _spy_binding(monkeypatch)

    project = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.INVOKED)
    assert calls == []

    main_codes = [diagnostic.code.name for diagnostic in project.get("Main").diagnostics]
    dep_codes = [diagnostic.code.name for diagnostic in project.get("Dep").diagnostics]
    assert main_codes == ["UNKNOWN_DATATYPE_NAME", "UNDEFINED_VARIABLE"]
    assert dep_codes == ["UNKNOWN_DATATYPE_NAME", "UNDEFINED_VARIABLE"]
    assert sorted(calls) == ["BasePicture", "BasePicture"]


def test_deferred_binding_preserves_full_validation_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    _project_files(root)
    calls = _spy_binding(monkeypatch)

    project = SattLineProject.load([root], LoadMode.DRAFT, ("Main",), validate=LoadValidation.FULL)
    assert calls == []
    assert [diagnostic.code.name for diagnostic in project.get("Main").diagnostics] == [
        "UNKNOWN_DATATYPE_NAME",
        "UNDEFINED_VARIABLE",
    ]
    assert len(calls) == 1
    assert [diagnostic.code.name for diagnostic in project.get("Dep").diagnostics] == [
        "UNKNOWN_DATATYPE_NAME",
        "UNDEFINED_VARIABLE",
    ]
    assert len(calls) == 2


def test_program_appended_diagnostics_shortcut_and_eager_path() -> None:
    picture = parse_source_text(_source("Main"), log_failures=False)
    program = SattLineProgram(name="Main", code=picture)
    extra = Diagnostic(code=DiagnosticCode.UNDEFINED_VARIABLE, message="extra")

    assert program.diagnostics == ()
    assert program.with_appended_diagnostics(()) is program
    appended = program.with_appended_diagnostics((extra,))
    assert appended.diagnostics == (extra,)
    assert program.diagnostics == ()


def test_diagnostics_loader_is_not_forced_by_code_copy() -> None:
    picture = parse_source_text(_source("Main"), log_failures=False)
    calls: list[int] = []

    def loader() -> tuple[Diagnostic, ...]:
        calls.append(1)
        return ()

    program = SattLineProgram(name="Main", code=picture, _diagnostics_loader=loader)
    copied = program.with_code(picture)

    assert calls == []
    assert copied.diagnostics == ()
    assert calls == [1]
    assert copied.diagnostics == ()
    assert calls == [1]


def test_artifact_diagnostics_eager_entry_point_keeps_binding_diagnostics(tmp_path: Path) -> None:
    picture = parse_source_text(
        _source("Main", "LOCALVARIABLES\n   Bad: MissingType;\n"),
        log_failures=False,
    )
    program = SattLineProgram(name="Main", code=picture)
    validator = ProjectValidator(
        validate=LoadValidation.NONE,
        registry={"main": program},
        resolved_dependencies={"main": ()},
        target_plan_keys={"main"},
        lookup_dependencies={"main": ()},
    )
    artifact = ResolvedArtifact(
        code_path=tmp_path / "Main.s",
        resolved_base=tmp_path,
        library=tmp_path.name,
        deps_path=None,
        sidecar=SidecarState.ABSENT,
        dependencies=(),
    )

    diagnostics = validator.artifact_diagnostics(picture, key="main", artifact=artifact)

    assert [diagnostic.code.name for diagnostic in diagnostics] == ["UNKNOWN_DATATYPE_NAME"]
