"""Focused branch coverage for the project inspection CLI helpers."""

from __future__ import annotations

import argparse
from enum import Enum
from pathlib import Path

import pytest

from sattline_parser._json_types import load_json_object, require_json_list, require_json_object
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import project as project_cmd
from sattline_parser.project import LoadMode, LoadValidation, ProjectIndex, SattLineProject, StorageBudget
from sattline_parser.project.instantiation import ModuleInstantiationGraph


def _header(name: str) -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )


_CORE = (
    _header("Core")
    + "TYPEDEFINITIONS\n"
    + "   Child = MODULEDEFINITION DateCode_ 1\n"
    + "   MODULEPARAMETERS\n"
    + "      P: real;\n"
    + "   ModuleDef\n"
    + "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "   ENDDEF (*Child*);\n"
    + "ModuleDef\n"
    + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "ENDDEF (*BasePicture*);\n"
)

_MAIN = (
    _header("Main")
    + "LOCALVARIABLES\n"
    + "   X: real := 0.0;\n"
    + "   Y: integer := 0;\n"
    + "SUBMODULES\n"
    + "   Pump Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child ( P => 1.0 );\n"
    + "   Broken Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Missing;\n"
    + "ModuleDef\n"
    + "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    + "ModuleCode\n"
    + "   EQUATIONBLOCK Eqs :\n"
    + "      Y = MissingRef;\n"
    + "ENDDEF (*BasePicture*);\n"
)


def _root(tmp_path: Path) -> Path:
    (tmp_path / "Core.s").write_bytes(_CORE.encode("cp1252"))
    (tmp_path / "Main.s").write_bytes(_MAIN.encode("cp1252"))
    (tmp_path / "Main.l").write_bytes(b"Core\n")
    return tmp_path


def _args(**values: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "name": None,
        "module": None,
        "limit": None,
        "json": False,
        "jsonl": False,
    }
    defaults.update(values)
    return argparse.Namespace(**defaults)


def test_inspection_helpers_cover_unresolved_text_and_empty_filters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)

    assert main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "references"]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "MissingRef" in out
    assert "unresolved" not in out

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "instances", "--of", "Main"])
        == ExitCode.FINDINGS
    )
    out = capsys.readouterr().out
    assert "moduletype=Missing" in out
    assert "Broken" in out

    assert (
        main(
            [
                "project",
                str(root),
                "--no-cache",
                "--workers",
                "1",
                "--inspect",
                "instantiation",
                "--of",
                "Main",
            ]
        )
        == ExitCode.FINDINGS
    )
    out = capsys.readouterr().out
    assert "unresolved:" in out
    assert "Missing" in out

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "mappings", "--json"])
        == ExitCode.FINDINGS
    )
    payload = load_json_object(capsys.readouterr().out)
    assert payload["mappings"]

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "definitions", "--module", ""])
        == ExitCode.USAGE
    )
    capsys.readouterr()

    with pytest.raises(project_cmd.CliError):
        project_cmd._module_selector("")


def test_inspection_helper_branches(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    index = SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
    ).index

    assert project_cmd._collect_inspection(index, "unknown", (), scoped=False, args=_args()) == []
    selector = project_cmd._module_selector("Main")
    assert selector is not None
    assert project_cmd._row_module_matches({}, selector) is False
    assert project_cmd._row_module_matches({"module_path": [], "display_path": "..."}, selector) is False
    assert project_cmd._row_module_matches({"display_path": "Main.Pump"}, selector) is True
    assert project_cmd._row_name_matches({"name": 3}, ("name",), "X") is False
    assert project_cmd._row_name_matches({"other": "X"}, ("name",), "X") is False
    assert project_cmd._location_text({"source": "S.s", "line": 4}) == "S.s:4"
    assert project_cmd._location_text({"source": "S.s", "line": 4, "column": 2}) == "S.s:4:2"
    assert project_cmd._location_text({}) == "-"
    assert project_cmd._safe(None) == "-"
    assert project_cmd._safe(3) == "3"
    assert project_cmd._enum_value(3) == 3

    class Demo(Enum):
        VALUE = "value"

    assert project_cmd._enum_value(Demo.VALUE) == "value"
    assert project_cmd._enum_text("plain") == "plain"
    assert project_cmd._storage_identity_row(None) is None

    project_cmd._print_inspection_row("references", {"text": "U", "unresolved_reason": "missing"})
    project_cmd._print_inspection_row("module-tree", {"name": "M"})
    project_cmd._print_inspection_row("instances", {"name": "I", "source": "S.s", "line": 1})
    project_cmd._print_inspection_row("mappings", {"display_path": "P", "formal_name": "F", "unresolved_reason": "x"})
    project_cmd._print_inspection_row("accesses", {"text": "A", "unresolved_reason": "missing"})
    project_cmd._print_inspection_row("other", {"name": "O"})
    assert "unresolved" in capsys.readouterr().out

    project_cmd._mark_selector_miss(None)
    state = project_cmd._SelectorState()
    project_cmd._mark_selector_miss(state)
    assert state.other_candidates is True
    relaxed = project_cmd._module_selector("Main/Pump/Child")
    assert relaxed is not None
    args = _args(json=True)
    args.mode = "draft"
    args.sarif = False
    assert (
        project_cmd._report_unmatched_selector(
            "definitions",
            args=args,
            selector=relaxed,
            selector_class="relaxed",
            state=project_cmd._SelectorState(other_candidates=True),
            has_rows=False,
        )
        is True
    )
    capsys.readouterr()
    assert (
        project_cmd._report_unmatched_selector(
            "definitions",
            args=args,
            selector=relaxed,
            selector_class=None,
            state=project_cmd._SelectorState(other_candidates=True),
            has_rows=False,
        )
        is False
    )


def test_project_sarif_target_and_rule_filters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--sarif",
            "--target",
            "Main",
        ]
    )
    assert code in (ExitCode.OK, ExitCode.FINDINGS)
    capsys.readouterr()

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--sarif",
            "--rule",
            "SL-V019",
        ]
    )
    assert code == ExitCode.FINDINGS
    capsys.readouterr()


def test_instantiation_unresolved_rows_follow_module_and_name_filters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert [require_json_object(row)["name"] for row in require_json_list(payload["unresolved"])] == ["Broken"]

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--module",
            "Main/Pump",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert [require_json_object(row)["name"] for row in require_json_list(payload["nodes"])] == ["Pump"]
    assert payload["unresolved"] == []

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--name",
            "Pump",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert [require_json_object(row)["name"] for row in require_json_list(payload["nodes"])] == ["Pump"]
    assert payload["unresolved"] == []

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--name",
            "Broken",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert [require_json_object(row)["name"] for row in require_json_list(payload["unresolved"])] == ["Broken"]


def test_instantiation_known_selector_without_rows_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--module",
            "Main/X",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    findings = [require_json_object(item) for item in require_json_list(payload["findings"])]
    assert findings
    assert findings[0]["rule"] == "PROJECT_QUERY_ERROR"
    message = str(findings[0]["message"])
    assert "module selector 'Main/X' names a known module or module type" in message
    assert "no instantiation row has a matching module or instance path" in message


def test_instantiation_scoping_multiple_units_and_limit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--target",
            "Core,Main",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert payload["inspect"] == "instantiation"

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--limit",
            "1",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    assert len(require_json_list(payload["nodes"])) == 1
    assert len(require_json_list(payload["edges"])) == 1


def test_instantiation_filters_and_duplicate_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)
    project = SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
    )
    graph = project.index.instantiation_graph("Main")

    def fake_graph(
        _self: ProjectIndex, unit: str | None = None, budget: StorageBudget | None = None
    ) -> ModuleInstantiationGraph:
        del unit, budget
        return graph

    monkeypatch.setattr(ProjectIndex, "instantiation_graph", fake_graph)
    # Exercise the filter and duplicate branches through the public CLI path.
    assert main(
        ["project", str(root), "--no-cache", "--workers", "1", "--inspect", "instantiation", "--of", "Main"]
    ) in (
        ExitCode.OK,
        ExitCode.FINDINGS,
    )
    capsys.readouterr()

    assert main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--name",
            "Pump",
            "--module",
            "Main/Pump",
            "--limit",
            "1",
        ]
    ) in (ExitCode.OK, ExitCode.FINDINGS)
    capsys.readouterr()
    assert main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "instantiation",
            "--of",
            "Main",
            "--name",
            "Nope",
        ]
    ) in (ExitCode.OK, ExitCode.FINDINGS)
    capsys.readouterr()
    assert project is not None


def test_inspection_rows_cover_scoped_filters_and_limits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    cases = (
        ("references", "--of", "Main", "--json"),
        ("references", "--module", "Nope", "--json"),
        ("references", "--module", "Child", "--json"),
        ("references", "--limit", "1", "--json"),
        ("module-tree", "--of", "Main", "--limit", "1", "--json"),
        ("instances", "--of", "Main", "--module", "Nope", "--json"),
        ("instances", "--of", "Main", "--limit", "1", "--json"),
        ("mappings", "--of", "Main", "--json"),
        ("mappings", "--of", "Main", "--name", "Nope", "--json"),
        ("mappings", "--of", "Main", "--module", "Nope", "--json"),
        ("mappings", "--of", "Main", "--module", "Main/Broken", "--json"),
        ("mappings", "--module", "Child", "--json"),
        ("mappings", "--of", "Main", "--limit", "1", "--json"),
        ("accesses", "--of", "Main", "--json"),
        ("accesses", "--of", "Main", "--name", "Nope", "--json"),
        ("accesses", "--of", "Main", "--module", "Nope", "--json"),
        ("accesses", "--of", "Main", "--module", "Child", "--json"),
        ("accesses", "--of", "Main", "--limit", "1", "--json"),
        ("instantiation", "--of", "Main", "--module", "Nope", "--json"),
        ("instantiation", "--of", "Main", "--module", "Child", "--json"),
    )
    for kind, *flags in cases:
        code = main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", kind, *flags])
        assert code in (ExitCode.OK, ExitCode.FINDINGS)
        capsys.readouterr()


def test_instantiation_duplicate_dedup_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)
    project = SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
    )
    graph = project.index.instantiation_graph("Main")

    def fake_graph(
        _self: ProjectIndex, unit: str | None = None, budget: StorageBudget | None = None
    ) -> ModuleInstantiationGraph:
        del unit, budget
        return graph

    monkeypatch.setattr(ProjectIndex, "instantiation_graph", fake_graph)
    args = _args()
    nodes, edges, _unresolved = project_cmd._collect_instantiation(
        project.index,
        [project.get("Main"), project.get("Main")],
        scoped=True,
        args=args,
    )
    assert nodes
    assert edges
    assert len({row["key"] for row in nodes}) == len(nodes)
    capsys.readouterr()


def test_project_inspection_rejects_reverse_and_depth(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert (
        main(
            [
                "project",
                str(root),
                "--no-cache",
                "--inspect",
                "definitions",
                "--of",
                "Main",
                "--reverse",
            ]
        )
        == ExitCode.USAGE
    )
    assert "--reverse and --depth" in capsys.readouterr().err
    assert (
        main(
            [
                "project",
                str(root),
                "--no-cache",
                "--inspect",
                "definitions",
                "--of",
                "Main",
                "--depth",
                "1",
            ]
        )
        == ExitCode.USAGE
    )
    capsys.readouterr()
