"""``sattline project`` inspection of resolved project facts."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser._json_types import (
    JsonObject,
    load_json_object,
    require_json_list,
    require_json_object,
    require_json_string,
)
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode


def _header(name: str) -> str:
    return (
        '"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        f'"Program date: 2026-06-19-12:00:00.000, name: {name}"\n\n'
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n\n"
    )


_FOOTER = "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"

_CORE_SOURCE = (
    _header("Core")
    + """TYPEDEFINITIONS
   InnerRec = RECORD DateCode_ 1
      Count: integer := 1;
   ENDDEF (*InnerRec*);
   OuterRec = RECORD DateCode_ 2
      Inner: InnerRec;
   ENDDEF (*OuterRec*);
TYPEDEFINITIONS
   CoreType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Speed: real;
   LOCALVARIABLES
      Running: boolean := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Running = Speed > 0.0;
   ENDDEF (*CoreType*);
"""
    + _FOOTER
    + "ENDDEF (*BasePicture*);\n"
)

_MAIN_SOURCE = (
    _header("Main")
    + """LOCALVARIABLES
   Data: OuterRec;
   SpeedRef: real := 50.0;
SUBMODULES
   Pump Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : CoreType (
      Speed => SpeedRef);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   SpeedRef = Abs(SpeedRef);
   Data.Inner.Count = Abs(Data.Inner.Count);
ENDDEF (*BasePicture*);
"""
)


def _module_project(tmp_path: Path) -> Path:
    (tmp_path / "Core.s").write_bytes(_CORE_SOURCE.encode("cp1252"))
    (tmp_path / "Main.s").write_bytes(_MAIN_SOURCE.encode("cp1252"))
    (tmp_path / "Main.l").write_bytes(b"Core\n")
    return tmp_path


def _project_json(root: Path, *flags: str, capsys: pytest.CaptureFixture[str]) -> JsonObject:
    code = main(["project", str(root), "--no-cache", "--workers", "1", "--json", *flags])
    assert code in (ExitCode.OK, ExitCode.FINDINGS)
    return load_json_object(capsys.readouterr().out)


def _objects(value: object) -> list[JsonObject]:
    return [require_json_object(item) for item in require_json_list(value)]


def _first_named(rows: list[JsonObject], name: str) -> JsonObject:
    return next(row for row in rows if row["name"] == name)


def test_inspection_preserves_quoted_type_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "Core.s").write_bytes(_CORE_SOURCE.replace("CoreType", "'A.B'").encode("cp1252"))
    payload = _project_json(tmp_path, "--inspect", "definitions", "--module", "Core.TypeDef:'A.B'", capsys=capsys)
    assert _first_named(_objects(payload["rows"]), "Running")["module_path"] == ["Core", "TypeDef:'A.B'"]


def test_project_inspect_definitions_json_and_selectors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    payload = _project_json(root, "--inspect", "definitions", capsys=capsys)

    assert payload["schema"] == "sattline.v1.project"
    assert payload["mode"] == "draft"
    assert payload["inspect"] == "definitions"
    assert payload["validation"] == []
    rows = _objects(payload["rows"])
    assert rows
    assert payload["rows"] == payload["definitions"]
    core_type = _first_named(rows, "CoreType")
    assert core_type["kind"] == "moduletype"
    assert core_type["program"] == "Core"
    assert core_type["module_path"] == ["Core", "TypeDef:CoreType"]
    assert core_type["display_path"] == "Core.TypeDef:CoreType"
    assert core_type["file"] == "Core.s"
    assert core_type["library"] == root.name
    assert core_type["field_path"] == []
    assert isinstance(core_type["line"], int)
    assert isinstance(core_type["column"], int)
    assert isinstance(core_type["modifiers"], list)
    count = _first_named(rows, "Count")
    assert count["kind"] == "field"
    assert count["datatype"] == "integer"
    assert count["field_path"] == ["Count"]
    assert count["initializer"] == 1

    by_name = _project_json(root, "--inspect", "definitions", "--name", "coretype", capsys=capsys)
    assert [row["name"] for row in _objects(by_name["rows"])] == ["CoreType"]

    by_module = _project_json(
        root, "--inspect", "definitions", "--module", "Core.TypeDef:CoreType.Speed", capsys=capsys
    )
    assert [row["name"] for row in _objects(by_module["rows"])] == ["Speed"]

    limited = _project_json(root, "--inspect", "definitions", "--limit", "2", capsys=capsys)
    assert len(_objects(limited["rows"])) == 2

    scoped = _project_json(root, "--of", "Main", "--inspect", "definitions", capsys=capsys)
    scoped_rows = _objects(scoped["rows"])
    assert scoped_rows
    assert {require_json_string(row["program"]) for row in scoped_rows} == {"Main"}


@pytest.mark.parametrize(
    ("flag", "kind"),
    [
        ("--module-tree", "module-tree"),
        ("--definitions", "definitions"),
        ("--references", "references"),
        ("--instances", "instances"),
        ("--mappings", "mappings"),
        ("--accesses", "accesses"),
        ("--instantiation", "instantiation"),
    ],
)
def test_project_convenience_inspection_flags_select_kinds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flag: str, kind: str
) -> None:
    root = _module_project(tmp_path)
    code = main(["project", str(root), "--no-cache", "--workers", "1", "--json", flag])
    assert code in (ExitCode.OK, ExitCode.FINDINGS)
    payload = load_json_object(capsys.readouterr().out)
    assert payload["inspect"] == kind


def test_project_inspect_aliases_and_conflicting_options(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    for alias in ("module-tree", "module-trees", "tree"):
        payload = _project_json(root, "--inspect", alias, "--of", "Main", capsys=capsys)
        assert payload["inspect"] == "module-tree"
        assert payload["module_trees"] == payload["rows"]

    for args in (
        ["--inspect", "definitions", "--definitions"],
        ["--definitions", "--references"],
        ["--inspect", "definitions", "--graph"],
        ["--inspect", "definitions", "--sarif"],
        ["--name", "SpeedRef"],
        ["--module", "Main"],
        ["--limit", "1"],
    ):
        assert main(["project", str(root), "--no-cache", *args]) == ExitCode.USAGE
        assert capsys.readouterr().err


def test_project_module_tree_rows_and_selectors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    payload = _project_json(root, "--inspect", "module-tree", "--of", "Main", capsys=capsys)
    rows = _objects(payload["rows"])
    assert rows[0]["kind"] == "root"
    assert rows[0]["name"] == "Main"
    assert rows[0]["path"] == ["Main"]
    assert rows[0]["display_path"] == "Main"
    assert rows[0]["parent_path"] is None
    pump = _first_named(rows, "Pump")
    assert pump["kind"] == "instance"
    assert pump["path"] == ["Main", "Pump"]
    assert pump["parent_path"] == ["Main"]
    assert pump["display_path"] == "Main.Pump"
    assert require_json_string(pump["origin"]).endswith("Main.s")

    by_module = _project_json(root, "--inspect", "module-tree", "--of", "Main", "--module", "Main/Pump", capsys=capsys)
    module_rows = _objects(by_module["rows"])
    assert all(require_json_string(row["display_path"]).startswith("Main.Pump") for row in module_rows)
    assert any(row["name"] == "Pump" for row in module_rows)

    by_name = _project_json(root, "--inspect", "module-tree", "--of", "Main", "--name", "speedref", capsys=capsys)
    assert [row["name"] for row in _objects(by_name["rows"])] == ["SpeedRef"]


def test_project_inspect_references_and_accesses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    references = _project_json(root, "--inspect", "references", "--name", "Data.Inner.Count", capsys=capsys)
    assert references["references"] == references["rows"]
    ref_rows = _objects(references["rows"])
    assert ref_rows
    reference = ref_rows[0]
    assert reference["text"] == "Data.Inner.Count"
    assert reference["name"] == reference["text"]
    assert reference["module_path"] == ["Main"]
    assert reference["module_context"] == "Main"
    assert reference["target_key"]
    assert reference["unresolved_reason"] is None
    assert reference["origin"] == "source"
    assert reference["access_role"] in {
        "read",
        "write",
        "read-write",
        "mapping-target",
        "mapping-source",
        "output-argument",
        "graphics-reference",
    }
    assert isinstance(reference["line"], int)
    assert isinstance(reference["column"], int)
    assert isinstance(reference["length"], int)

    accesses = _project_json(root, "--inspect", "accesses", "--name", "SpeedRef", capsys=capsys)
    assert accesses["accesses"] == accesses["rows"]
    access_rows = _objects(accesses["rows"])
    assert access_rows
    assert all(row["text"] == "SpeedRef" for row in access_rows)
    assert {require_json_string(row["role"]) for row in access_rows} >= {"write", "read"}
    access = access_rows[0]
    assert access["mode"] in {"read", "write", "read-write"}
    assert access["module_path"] == ["Main"]
    assert access["origin"] == "source"
    assert access["line"] is not None and access["column"] is not None


def test_project_inspect_instances_and_mappings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    instances = _project_json(root, "--inspect", "instances", "--of", "Main", "--name", "pump", capsys=capsys)
    assert instances["instances"] == instances["rows"]
    instance_rows = _objects(instances["rows"])
    assert len(instance_rows) == 1
    instance = instance_rows[0]
    assert instance["name"] == "Pump"
    assert instance["program"] == "Main"
    assert instance["kind"] == "module_type"
    assert instance["status"] == "resolved"
    assert instance["unresolved_reason"] is None
    assert instance["moduletype_name"] == "CoreType"
    assert instance["path"] == ["Main", "Pump"]
    assert instance["parent_path"] == ["Main"]
    assert instance["display_path"] == "Main.Pump"
    bindings = _objects(instance["parameter_bindings"])
    assert len(bindings) == 1
    assert bindings[0]["formal_name"] == "Speed"
    assert bindings[0]["source_text"] == "SpeedRef"

    mappings = _project_json(root, "--inspect", "mappings", "--name", "speed", capsys=capsys)
    assert mappings["mappings"] == mappings["rows"]
    mapping_rows = _objects(mappings["rows"])
    assert len(mapping_rows) == 1
    mapping = mapping_rows[0]
    assert mapping["instance_path"] == ["Main", "Pump"]
    assert mapping["display_path"] == "Main.Pump"
    assert mapping["program"] == "Main"
    assert mapping["formal_name"] == "Speed"
    assert mapping["formal_datatype"] == "real"
    assert mapping["source_kind"] == "variable"
    assert mapping["source_text"] == "SpeedRef"
    assert mapping["source_datatype"] == "real"
    assert mapping["status"] == "resolved"
    assert mapping["reason"] == "none"
    assert mapping["unresolved_reason"] is None
    assert isinstance(mapping["alias_depth"], int)
    storage = require_json_object(mapping["source_storage"])
    assert storage["owner"]
    assert isinstance(storage["module_path"], list)
    assert isinstance(storage["folded_segments"], list)
    field_offset = require_json_object(storage["field_offset"])
    assert isinstance(field_offset["folded_segments"], list)


def test_project_instantiation_graph_json_and_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    payload = _project_json(root, "--inspect", "instantiation", "--of", "Main", capsys=capsys)
    assert payload["inspect"] == "instantiation"
    assert payload["rows"] == payload["nodes"]
    assert payload["graph"] == {
        "nodes": payload["nodes"],
        "edges": payload["edges"],
        "unresolved": payload["unresolved"],
    }
    assert payload["instantiation"] == payload["graph"]
    pump = _first_named(_objects(payload["nodes"]), "Pump")
    assert pump["key"] == "Main.Pump"
    assert pump["kind"] == "instance"
    assert pump["owner"] == "MAIN"
    assert pump["program"] == "Main"
    assert pump["module_path"] == ["Main", "Pump"]
    assert pump["display_path"] == "Main.Pump"
    assert pump["status"] == "resolved"
    assert pump["unresolved_reason"] is None
    assert pump["moduletype_name"] == "CoreType"
    assert pump["definition_key"]
    node_bindings = _objects(pump["parameter_bindings"])
    assert node_bindings[0]["formal_name"] == "Speed"
    edge_rows = _objects(payload["edges"])
    assert len(edge_rows) == 1
    edge = edge_rows[0]
    assert edge["source_key"] == "Main"
    assert edge["target_key"] == "Main.Pump"
    assert edge["instance_name"] == "Pump"
    assert edge["moduletype_name"] == "CoreType"
    assert edge["display_path"] == "Main.Pump"
    assert edge["resolved"] is True
    assert edge["status"] == "resolved"
    assert edge["unresolved_reason"] is None
    assert edge["cycle"] is False
    assert payload["unresolved"] == []

    filtered = _project_json(root, "--inspect", "instantiation", "--of", "Main", "--module", "Main/Pump", capsys=capsys)
    assert [row["name"] for row in _objects(filtered["nodes"])] == ["Pump"]

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--instantiation", "--of", "Main"]) == ExitCode.OK
    )
    out = capsys.readouterr().out
    assert "nodes: 2" in out
    assert "edges: 1" in out
    assert "unresolved: 0" in out
    assert "Main -> Main.Pump instance=Pump moduletype=CoreType status=resolved" in out


def test_project_inspection_text_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _module_project(tmp_path)

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "definitions", "--name", "CoreType"])
        == ExitCode.OK
    )
    out = capsys.readouterr().out
    assert "Core.TypeDef:CoreType" in out
    assert "moduletype" in out
    assert "datatype=-" in out

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "mappings", "--name", "speed"])
        == ExitCode.OK
    )
    out = capsys.readouterr().out
    assert "Main.Pump Speed <= SpeedRef status=resolved reason=none" in out

    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--inspect", "accesses", "--name", "SpeedRef"])
        == ExitCode.OK
    )
    out = capsys.readouterr().out
    assert "write/write SpeedRef" in out
    assert "read/read SpeedRef" in out

    assert main(["project", str(root), "--no-cache", "--workers", "1", "--module-tree", "--of", "Main"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "module-tree: 4" in out
    assert "instance Main.Pump" in out


def test_project_inspect_shared_module_type_selectors_and_unknown_selector(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _module_project(tmp_path)

    by_type = _project_json(root, "--inspect", "definitions", "--module", "CoreType", capsys=capsys)
    names = [row["name"] for row in _objects(by_type["rows"])]
    assert "CoreType" in names
    assert "Speed" in names

    instances = _project_json(root, "--inspect", "instances", "--of", "Main", "--module", "CoreType", capsys=capsys)
    assert [row["name"] for row in _objects(instances["rows"])] == ["Pump"]

    mappings = _project_json(root, "--inspect", "mappings", "--of", "Main", "--module", "CoreType", capsys=capsys)
    assert [row["formal_name"] for row in _objects(mappings["rows"])] == ["Speed"]

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "definitions",
            "--module",
            "Nope",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    findings = _objects(payload["findings"])
    assert findings
    assert findings[0]["rule"] == "PROJECT_QUERY_ERROR"
    assert "module selector 'Nope' is not in the loaded project" in require_json_string(findings[0]["message"])


def test_project_inspect_known_selector_without_rows_and_name_filtered_empty_success(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _module_project(tmp_path)

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "definitions",
            "--module",
            "Main/Pump",
            "--json",
        ]
    )
    assert code == ExitCode.FINDINGS
    payload = load_json_object(capsys.readouterr().out)
    findings = _objects(payload["findings"])
    assert findings
    assert findings[0]["rule"] == "PROJECT_QUERY_ERROR"
    message = require_json_string(findings[0]["message"])
    assert "module selector 'Main/Pump' names a known module or module type" in message
    assert "no definitions row has a matching module or instance path" in message
    assert payload["rows"] == []

    code = main(
        [
            "project",
            str(root),
            "--no-cache",
            "--workers",
            "1",
            "--inspect",
            "definitions",
            "--module",
            "CoreType",
            "--name",
            "NoSuchDefinition",
            "--json",
        ]
    )
    assert code == ExitCode.OK
    payload = load_json_object(capsys.readouterr().out)
    assert payload["rows"] == []
    assert "findings" not in payload
