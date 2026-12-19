"""``sattline facts``: project fact family queries, selectors, and errors."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sattline_parser._json_types import JsonObject, JsonValue, load_json_object, require_json_list, require_json_object
from sattline_parser.cli import _project_load as load_module
from sattline_parser.cli import main
from sattline_parser.cli._errors import CliError
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli.cmds import facts as facts_cmd
from sattline_parser.project import FACT_FAMILIES

from ..project.test_facts import _MAIN_SOURCE, _OTHER_SOURCE
from ..project.test_graphics_connections import GRAPHICS_CONNECTION_SOURCE
from ._cli_support import PARSE_ERROR_SOURCE, write_source

_FACTS_FILE = Path(facts_cmd.__file__)


def _root(tmp_path: Path) -> Path:
    write_source(tmp_path, "Main.s", _MAIN_SOURCE)
    write_source(tmp_path, "Other.s", _OTHER_SOURCE)
    return tmp_path


def _base_args(root: Path | None = None) -> list[str]:
    args = ["facts"]
    if root is not None:
        args.append(str(root))
    return [*args, "--no-cache", "--workers", "1"]


def _json_payload(capsys: pytest.CaptureFixture[str]) -> JsonObject:
    return load_json_object(capsys.readouterr().out)


def _obj(value: object) -> JsonObject:
    return require_json_object(value)


def _list(value: object) -> list[JsonValue]:
    return require_json_list(value)


def _text(value: object) -> str:
    assert isinstance(value, str)
    return value


def _payload_rows(payload: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in _list(payload["rows"])]


def _payload_findings(payload: JsonObject) -> list[JsonObject]:
    return [_obj(item) for item in _list(payload["findings"])]


@pytest.mark.parametrize("family", FACT_FAMILIES)
def test_every_family_emits_a_schema_json_document(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    family: str,
) -> None:
    root = _root(tmp_path)
    assert main([*_base_args(root), "--family", family, "--of", "Main", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert payload["schema"] == "sattline.v1.facts"
    assert payload["mode"] == "draft"
    assert payload["family"] == family
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    rows = _payload_rows(payload)
    assert payload["count"] == len(rows)
    assert payload["budget_exhausted"] is False
    if family != "graphics-connections":
        assert rows
    for row in rows:
        assert row["family"] == family
        assert row["owner"] == "MAIN"
        assert row["program"] == "Main"
        assert row["library"] == root.name
        assert row["source"] == f"{root.name}/Main.s"
        assert row["file"] == "Main.s"
        assert "severity" not in row
        assert "rule" not in row
        assert "finding" not in row
        assert row["outcome"] is None or isinstance(row["outcome"], dict)


def test_facts_text_output_for_every_family(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    for family in FACT_FAMILIES:
        assert main([*_base_args(root), "--family", family, "--of", "Main", "--limit", "1"]) == ExitCode.OK
        out = capsys.readouterr().out
        lines = out.splitlines()
        expected_count = 0 if family == "graphics-connections" else 1
        assert lines[0] == f"{family}: {expected_count}"
        if expected_count == 0:
            assert len(lines) == 1
        else:
            assert len(lines) == 2
            assert "program=Main" in lines[1]
    assert main([*_base_args(root), "--family", "storage-inventory", "--name", "Value", "--limit", "1"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert "locations" in out
    assert "Main.A.Value" in out
    assert "aliases=Main.First.Data.Value" in out
    assert "modifiers=opsave" in out
    assert "outcome=resolved/none" in out
    assert (
        main([*_base_args(root), "--family", "parameter-bindings", "--formal", "Data", "--limit", "1"]) == ExitCode.OK
    )
    out = capsys.readouterr().out
    assert "bindings" in out
    assert "formal_name=Data" in out
    assert "outcome=inherited/none" in out


def test_facts_jsonl_is_one_compact_schema_document(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert main([*_base_args(root), "--family", "call-arguments", "--jsonl", "--limit", "2"]) == ExitCode.OK
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["schema"] == "sattline.v1.facts"
    assert payload["mode"] == "draft"
    assert payload["family"] == "call-arguments"
    assert payload["count"] == 2
    assert len(payload["rows"]) == 2
    assert payload["ok"] is True


def test_facts_selectors_and_valid_empty_result(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _root(tmp_path)
    assert (
        main(
            [
                *_base_args(root),
                "--family",
                "storage-inventory",
                "--of",
                "main",
                "--module",
                "Main/First",
                "--instance",
                "Main/First",
                "--name",
                "value",
                "--limit",
                "1",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["count"] == 1
    assert _payload_rows(payload)[0]["display_path"] == "Main.A.Value"

    assert (
        main(
            [
                *_base_args(root),
                "--family",
                "parameter-bindings",
                "--formal",
                "data",
                "--unresolved-only",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["count"] == 1
    row = _payload_rows(payload)[0]
    assert row["formal_name"] == "Data"
    assert row["instance_path"] == ["Main", "NoSource"]
    assert "status" not in row
    assert _obj(row["outcome"])["kind"] == "unresolved"
    assert _obj(row["outcome"])["reason"] == "source_unresolved"

    assert (
        main(
            [
                *_base_args(root),
                "--family",
                "call-arguments",
                "--name",
                "Abs",
                "--instance",
                "Main/Second",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["rows"]
    assert all(_list(row["instance_path"])[:2] == ["Main", "Second"] for row in _payload_rows(payload))
    assert any(
        _obj(argument)["literal"] == 7 for row in _payload_rows(payload) for argument in _list(row["argument_facts"])
    )

    assert main([*_base_args(root), "--family", "journal-facts", "--module", "Main/First", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert payload["rows"]

    assert main([*_base_args(root), "--family", "event-facts", "--unresolved-only", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert payload["rows"]
    assert all(
        _obj(row["outcome"])["kind"] in {"unresolved", "ambiguous", "unproven"} for row in _payload_rows(payload)
    )

    assert main([*_base_args(root), "--family", "storage-inventory", "--name", "NoSuchName", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert payload["ok"] is True
    assert payload["counts"] == {"error": 0}
    assert payload["findings"] == []
    assert payload["count"] == 0
    assert payload["rows"] == []


def test_facts_query_errors_are_findings_not_empty_success(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    cases = (
        ("--of", "MissingUnit", "program 'MissingUnit' is not in the loaded graph"),
        ("--instance", "Main/Missing", "instance 'Main/Missing' is not in the loaded project"),
        ("--formal", "NoFormal", "formal 'NoFormal' is not bound in the loaded project"),
    )
    for flag, value, message in cases:
        assert (
            main(
                [
                    *_base_args(root),
                    "--family",
                    "parameter-bindings",
                    flag,
                    value,
                    "--json",
                ]
            )
            == ExitCode.FINDINGS
        )
        payload = _json_payload(capsys)
        assert payload["schema"] == "sattline.v1.facts"
        assert payload["mode"] == "draft"
        assert payload["family"] == "parameter-bindings"
        assert payload["ok"] is False
        assert payload["counts"] == {"error": 1}
        assert payload["rows"] == []
        assert payload["count"] == 0
        assert payload["budget_exhausted"] is False
        [finding] = _payload_findings(payload)
        assert finding["rule"] == "PROJECT_QUERY_ERROR"
        assert finding["severity"] == "error"
        assert message in _text(finding["message"])

    assert main([*_base_args(root), "--family", "storage-inventory", "--of", "Nope", "--jsonl"]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 1
    payload = json.loads(out)
    assert _payload_findings(payload)[0]["rule"] == "PROJECT_QUERY_ERROR"
    assert payload["count"] == 0

    assert main([*_base_args(root), "--family", "storage-inventory", "--of", "Nope"]) == ExitCode.FINDINGS
    out = capsys.readouterr().out
    assert "program 'Nope' is not in the loaded graph" in out


def test_facts_usage_errors_unknown_family_and_unsupported_formal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    assert main([*_base_args(root), "--family", "unknown", "--json"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "invalid choice" in err

    assert main([*_base_args(root), "--family", "storage-inventory", "--formal", "Data"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "--formal applies only to --family parameter-bindings" in err

    assert main([*_base_args(root), "--json"]) == ExitCode.USAGE
    assert "--family" in capsys.readouterr().err

    assert main([*_base_args(root), "--family", "storage-inventory", "--limit", "0"]) == ExitCode.USAGE
    assert "must be 1 or greater" in capsys.readouterr().err


def test_facts_load_failure_is_a_finding(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)
    assert main([*_base_args(tmp_path), "--family", "storage-inventory", "--json"]) == ExitCode.FINDINGS
    payload = _json_payload(capsys)
    assert payload["schema"] == "sattline.v1.facts"
    assert payload["ok"] is False
    assert payload["rows"] == []
    assert payload["count"] == 0
    assert payload["budget_exhausted"] is False
    [finding] = _payload_findings(payload)
    assert finding["rule"] == "PROJECT_LOAD_ERROR"
    assert finding["file"] == str(tmp_path / "Broken.s")
    assert "cannot load project" in _text(finding["message"])

    assert main([*_base_args(tmp_path), "--family", "storage-inventory"]) == ExitCode.FINDINGS
    assert "cannot load project" in capsys.readouterr().out


def test_facts_project_load_flags_roots_and_search_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gc = tmp_path / "LibA" / "UnitLib"
    other = tmp_path / "LibB" / "UnitLib"
    gc.mkdir(parents=True)
    other.mkdir(parents=True)
    write_source(gc, "Main.s", _MAIN_SOURCE)
    write_source(other, "Main.s", _MAIN_SOURCE.replace("name: Main", "name: Main"))

    assert (
        main(
            [
                "facts",
                "--search-path",
                r"LibA\UnitLib,LibB\UnitLib",
                "--search-path-base",
                str(tmp_path),
                "--targets",
                "Main",
                "--mode",
                "draft",
                "--strict",
                "--validate",
                "none",
                "--fail-on",
                "none",
                "--cache-dir",
                str(tmp_path / "cache"),
                "--workers",
                "1",
                "--family",
                "storage-inventory",
                "--limit",
                "1",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    row = _payload_rows(payload)[0]
    assert row["source"] == "UnitLib/Main.s"
    assert row["library"] == "UnitLib"
    assert row["file"] == "Main.s"
    assert row["owner"] == "MAIN"

    assert (
        main(
            [
                *_base_args(other),
                "--mode",
                "official",
                "--no-strict",
                "--targets",
                "Main",
                "--family",
                "call-arguments",
                "--limit",
                "1",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["count"] == 1

    assert (
        main(
            [
                *_base_args(gc),
                "--targets",
                "Main",
                "--family",
                "parameter-bindings",
                "--limit",
                "1",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    assert _json_payload(capsys)["count"] == 1


def test_facts_root_and_load_flag_validation_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    assert main([*_base_args(root), "--search-path", str(root), "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "either ROOT... or --search-path" in capsys.readouterr().err

    assert (
        main(
            [
                "facts",
                "--search-path-base",
                str(tmp_path),
                "--family",
                "storage-inventory",
            ]
        )
        == ExitCode.USAGE
    )
    assert "--search-path-base requires --search-path" in capsys.readouterr().err

    assert main(["facts", "--search-path", " , ,, ", "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "no entries" in capsys.readouterr().err

    assert main(["facts", "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "expected at least one root" in capsys.readouterr().err

    assert main(["facts", str(tmp_path / "Absent"), "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err

    not_dir = tmp_path / "not-dir.txt"
    not_dir.write_text("x", encoding="utf-8")
    assert main(["facts", str(not_dir), "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "not a directory" in capsys.readouterr().err

    assert main([*_base_args(root), "--targets", " , ", "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "--targets requires at least one program name" in capsys.readouterr().err

    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["facts", str(empty), "--family", "storage-inventory"]) == ExitCode.USAGE
    out = capsys.readouterr().err
    assert "no source files directly under" in out
    assert main(["facts", str(empty), "--mode", "official", "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "use --mode draft to read .s sources" in capsys.readouterr().err

    assert main(["--debug", *_base_args(root), "--family", "storage-inventory", "--json"]) == ExitCode.OK
    capsys.readouterr()
    assert main(["--debug", "facts", str(tmp_path / "Absent"), "--family", "storage-inventory"]) == ExitCode.USAGE
    capsys.readouterr()


def test_discovery_skips_invalid_stems_directories_and_other_suffixes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Root"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Bad.v2.s", _MAIN_SOURCE)
    (root / "notes.txt").write_text("not a source\n", encoding="utf-8")
    (root / "Nested").mkdir()
    assert (
        main([*_base_args(root), "--family", "storage-inventory", "--of", "Main", "--limit", "1", "--json"])
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert _payload_rows(payload)[0]["program"] == "Main"


def test_facts_parse_failure_in_flag_namespace_is_not_used(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    real_exists = Path.exists

    def failing_exists(self: Path) -> bool:
        if self == root:
            raise OSError(13, "Permission denied")
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", failing_exists)
    assert main([*_base_args(root), "--family", "storage-inventory"]) == ExitCode.USAGE
    assert "cannot read" in capsys.readouterr().err


def test_facts_load_helper_branch_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert load_module._parse_targets("A, B") == ("A", "B")
    assert load_module._parse_targets(None) is None
    assert load_module._cache_dir(argparse.Namespace(no_cache=True, cache_dir=None)) is None
    explicit = tmp_path / "cache"
    assert load_module._cache_dir(argparse.Namespace(no_cache=False, cache_dir=str(explicit))) == explicit
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert load_module._cache_dir(argparse.Namespace(no_cache=False, cache_dir=None)) == (
        tmp_path / "sattline-parser" / "project"
    )
    assert load_module._default_cache_dir() == tmp_path / "sattline-parser" / "project"
    monkeypatch.setenv("XDG_CACHE_HOME", "relative-cache")
    assert load_module._default_cache_dir() is None
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)

    def missing_home(_cls: type[Path]) -> Path:
        raise RuntimeError("no home directory")

    monkeypatch.setattr(Path, "home", classmethod(missing_home))
    assert load_module._default_cache_dir() is None
    monkeypatch.undo()

    monkeypatch.setattr("sattline_parser.cli._project_load.os.cpu_count", lambda: None)
    assert load_module._default_workers() == 1
    monkeypatch.setattr("sattline_parser.cli._project_load.os.cpu_count", lambda: 96)
    assert load_module._default_workers() == load_module._MAX_DEFAULT_WORKERS

    load_module._debug_sink("hello")
    assert "debug: hello" in capsys.readouterr().err

    root = tmp_path / "walk"
    root.mkdir()
    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> object:
        if self == root:
            raise OSError(13, "Permission denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)
    with pytest.raises(CliError, match="cannot read"):
        load_module._root_entries(root)
    monkeypatch.undo()


def test_facts_cli_contains_no_fact_computation() -> None:
    source = _FACTS_FILE.read_text(encoding="utf-8")
    assert "query_facts" in source
    for forbidden in (
        "ProjectIndex",
        "storage_inventory",
        "storage_expansion",
        "semantic_facts",
        "parameter_bindings",
        "parse_source",
        "walk(",
        "expand",
    ):
        assert forbidden not in source


def test_version_lists_facts_command_and_schema(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert "facts" in _list(payload["commands"])
    assert _obj(payload["schemas"])["facts"] == "sattline.v1.facts"


def test_graphics_connections_family_json_text_and_selectors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "graphics_root"
    root.mkdir()
    write_source(root, "Main.s", GRAPHICS_CONNECTION_SOURCE)
    assert main([*_base_args(root), "--family", "graphics-connections", "--json"]) == ExitCode.OK
    payload = _json_payload(capsys)
    assert payload["schema"] == "sattline.v1.facts"
    assert payload["family"] == "graphics-connections"
    assert payload["ok"] is True
    assert payload["count"] == 1
    row = _payload_rows(payload)[0]
    assert row["kind"] == "connections"
    assert row["owner"] == "MAIN"
    assert row["program"] == "Main"
    assert row["source"] == f"{root.name}/Main.s"
    assert row["file"] == "Main.s"
    assert row["wire_kind"] == "connection"
    assert row["companion_record_shape"] == "unproven"
    assert row["endpoint_instance_paths"] == [["Main", "First"], ["Main", "Second"]]
    outcome = _obj(row["outcome"])
    assert outcome["kind"] == "resolved"
    assert "severity" not in row and "rule" not in row and "finding" not in row

    assert (
        main(
            [
                *_base_args(root),
                "--family",
                "graphics-connections",
                "--of",
                "Main",
                "--module",
                "Main/TypeDef:Leaf",
                "--instance",
                "Main/First",
                "--name",
                "InParam",
                "--json",
            ]
        )
        == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["count"] == 1

    assert (
        main([*_base_args(root), "--family", "graphics-connections", "--name", "NoSuchName", "--json"]) == ExitCode.OK
    )
    payload = _json_payload(capsys)
    assert payload["ok"] is True
    assert payload["rows"] == []

    assert main([*_base_args(root), "--family", "graphics-connections"]) == ExitCode.OK
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "graphics-connections: 1"
    assert "program=Main" in out
    assert "outcome=resolved/none" in out

    assert (
        main([*_base_args(root), "--family", "graphics-connections", "--of", "Missing", "--json"]) == ExitCode.FINDINGS
    )
    payload = _json_payload(capsys)
    assert payload["ok"] is False
    findings = _payload_findings(payload)
    assert findings
