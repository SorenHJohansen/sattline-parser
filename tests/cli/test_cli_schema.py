"""Exported JSON Schema documents and the ``sattline schema`` command."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser import SCHEMA_IDS, SCHEMA_REGISTRY, SCHEMAS, schema_document, schema_ids
from sattline_parser._json_types import JsonObject, load_json_object, require_json_object
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.schemas import _object, _string

from ._cli_support import PARSE_ERROR_SOURCE, write_source
from ._schema_validator import schema_errors

_PROJECT_SOURCE = (
    '"Syntax version 2.23, date: 2026-10-28-00:00:00.000 N"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-10-28-00:00:00.000, name: Main"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
    "TYPEDEFINITIONS\n"
    "   Child = MODULEDEFINITION DateCode_ 1\n"
    "   MODULEPARAMETERS\n"
    "      Param: integer := 1;\n"
    "   LOCALVARIABLES\n"
    "      ChildValue: integer := 0;\n"
    "   ModuleDef\n"
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   ModuleCode\n"
    "   EQUATIONBLOCK Child COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      ChildValue = Param;\n"
    "   ENDDEF (*Child*);\n"
    "LOCALVARIABLES\n"
    "   Flag: boolean := False;\n"
    "   Count: integer := 0;\n"
    "SUBMODULES\n"
    "   First Invocation ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5 ) : Child (\n"
    "      Param => Count);\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "   Count = Abs(Count);\n"
    "   Flag = True;\n"
    "ENDDEF (*BasePicture*);\n"
)

_GRAPHICS = '" Syntax version 2.23 "\r\n Var 0 12 OprPathIndex  Lit 0 2 -1     2\r\n Var 0 8 OtherVar\r\n'
_GRAPHICS_WARNING = " Expr  True  3 (((\r\n"
_PATTERN = '{"node": "FuncCall", "fields": {"name": "Abs"}}'


def _named_source(name: str) -> str:
    return _PROJECT_SOURCE.replace("name: Main", f"name: {name}")


def _run_json(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, JsonObject]:
    code = main(argv)
    out = capsys.readouterr().out
    return code, load_json_object(out)


def _assert_payload(schema_id: str, payload: JsonObject) -> None:
    errors = schema_errors(payload, SCHEMA_REGISTRY[schema_id])
    assert errors == [], errors


def test_registry_ids_match_the_version_schema_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert list(SCHEMA_REGISTRY) == list(SCHEMA_IDS)
    assert schema_ids() == SCHEMA_IDS
    assert list(SCHEMAS.values()) == list(SCHEMA_IDS)
    assert set(SCHEMA_REGISTRY) == set(SCHEMAS.values())

    assert main(["version", "--json"]) == ExitCode.OK
    payload = load_json_object(capsys.readouterr().out)
    assert payload["schemas"] == SCHEMAS
    assert set(require_json_object(payload["schemas"]).values()) == set(SCHEMA_REGISTRY)


def test_every_schema_document_is_self_describing_and_copy_safe() -> None:
    for schema_id, document in SCHEMA_REGISTRY.items():
        assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert document["$id"] == f"urn:sattline:schema:{schema_id}"
        properties = require_json_object(document["properties"])
        schema_property = require_json_object(properties["schema"])
        assert schema_property["const"] == schema_id
        assert isinstance(document.get("$defs"), dict)

    document = schema_document("check")
    assert document == SCHEMA_REGISTRY["sattline.v1.check"]
    document["title"] = "changed"
    assert schema_document("sattline.v1.check")["title"] != "changed"
    with pytest.raises(KeyError, match="unknown schema id"):
        schema_document("sattline.v1.missing")


def test_schema_command_prints_one_document(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema", "check"]) == ExitCode.OK
    assert load_json_object(capsys.readouterr().out) == SCHEMA_REGISTRY["sattline.v1.check"]

    assert main(["schema", "sattline.v1.check"]) == ExitCode.OK
    assert load_json_object(capsys.readouterr().out) == SCHEMA_REGISTRY["sattline.v1.check"]


def test_schema_command_prints_all_documents_separately(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema", "--all"]) == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(SCHEMA_IDS)
    documents = [load_json_object(line) for line in lines]
    assert [document["$id"] for document in documents] == [
        f"urn:sattline:schema:{schema_id}" for schema_id in SCHEMA_IDS
    ]
    assert documents == [SCHEMA_REGISTRY[schema_id] for schema_id in SCHEMA_IDS]


def test_schema_command_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["schema"]) == ExitCode.USAGE
    assert "expected a schema id or --all" in capsys.readouterr().err

    assert main(["schema", "check", "--all"]) == ExitCode.USAGE
    assert "--all cannot be combined" in capsys.readouterr().err

    assert main(["schema", "sattline.v1.missing"]) == ExitCode.USAGE
    assert "unknown schema id" in capsys.readouterr().err


def test_representative_cli_payloads_validate_against_exported_schemas(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    main_source = write_source(root, "Main.s", _PROJECT_SOURCE)
    broken = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)
    old_source = write_source(tmp_path, "Old.s", _PROJECT_SOURCE)
    new_source = write_source(
        tmp_path,
        "New.s",
        _PROJECT_SOURCE.replace("Count = Abs(Count);", "Count = Abs(Count + 1);"),
    )
    drawing = write_source(tmp_path, "Drawing.y", _GRAPHICS)
    warning_drawing = write_source(tmp_path, "Warning.y", _GRAPHICS_WARNING)
    partial_root = tmp_path / "Partial"
    partial_root.mkdir()
    write_source(partial_root, "Good.s", _named_source("Good"))
    write_source(partial_root, "Bad.s", "this is not SattLine")
    queries = tmp_path / "queries.jsonl"
    queries.write_text('{"what": "definitions"}\n', encoding="utf-8")

    project_base = [str(root), "--no-cache", "--workers", "1", "--validate", "none"]
    cases: list[tuple[str, list[str]]] = [
        ("sattline.v1.version", ["version", "--json"]),
        ("sattline.v1.check", ["check", str(main_source), "--json"]),
        ("sattline.v1.check", ["check", str(broken), "--json"]),
        ("sattline.v1.parse", ["parse", str(main_source), "--json"]),
        ("sattline.v1.parse", ["parse", str(main_source), "--tree", "--depth", "3", "--json"]),
        ("sattline.v1.parse", ["parse", str(broken), "--json"]),
        ("sattline.v1.query", ["query", str(main_source), "--what", "symbols", "--json"]),
        (
            "sattline.v1.query",
            [
                "query",
                "--project-root",
                str(root),
                "--project-what",
                "definitions",
                "--project-target",
                "Main",
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ],
        ),
        (
            "sattline.v1.query",
            [
                "query",
                "--project-root",
                str(root),
                "--queries-file",
                str(queries),
                "--json",
                "--no-cache",
                "--workers",
                "1",
            ],
        ),
        ("sattline.v1.search", ["search", *project_base, "--pattern", _PATTERN, "--json"]),
        (
            "sattline.v1.search",
            ["search", *project_base, "--pattern", _PATTERN, "--module", "Missing", "--json"],
        ),
        ("sattline.v1.review", ["review", str(main_source), "--json"]),
        ("sattline.v1.project", ["project", *project_base, "--json"]),
        ("sattline.v1.project", ["project", *project_base, "--graph", "--json"]),
        ("sattline.v1.project", ["project", *project_base, "--of", "Missing", "--json"]),
        *[
            (
                "sattline.v1.project",
                ["project", *project_base, "--inspect", kind, "--json"],
            )
            for kind in (
                "module-tree",
                "definitions",
                "references",
                "instances",
                "mappings",
                "accesses",
                "instantiation",
            )
        ],
        (
            "sattline.v1.project.partial",
            ["project", str(partial_root), "--partial", "--json", "--no-cache", "--workers", "1"],
        ),
        (
            "sattline.v1.facts",
            ["facts", *project_base, "--family", "storage-inventory", "--of", "Main", "--json"],
        ),
        (
            "sattline.v1.facts",
            ["facts", *project_base, "--family", "storage-inventory", "--of", "Main", "--summary", "--json"],
        ),
        (
            "sattline.v1.facts",
            ["facts", *project_base, "--family", "parameter-bindings", "--of", "Main", "--json"],
        ),
        ("sattline.v1.contract", ["contract", *project_base, "--of", "Main", "--json"]),
        ("sattline.v1.contract", ["contract", *project_base, "--of", "Missing", "--json"]),
        ("sattline.v1.graphics", ["graphics", str(drawing), "--json"]),
        ("sattline.v1.graphics", ["graphics", str(warning_drawing), "--json"]),
        ("sattline.v1.decode", ["decode", str(main_source), "--report"]),
        ("sattline.v1.decode", ["decode", str(main_source), "--json"]),
        ("sattline.v1.diff", ["diff", str(old_source), str(new_source), "--json"]),
        ("sattline.v1.diff", ["diff", str(old_source), str(new_source), "--semantic", "--json"]),
        ("sattline.v1.corpus", ["corpus", str(root), "--json"]),
        ("sattline.v1.rules", ["rules", "--json"]),
    ]

    covered: set[str] = set()
    for schema_id, argv in cases:
        code, payload = _run_json(capsys, argv)
        assert code in (ExitCode.OK, ExitCode.FINDINGS), (argv, code)
        _assert_payload(schema_id, payload)
        covered.add(schema_id)

    assert covered == set(SCHEMA_REGISTRY)


def test_jsonl_summary_payloads_validate_against_exported_schemas(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = write_source(tmp_path, "Broken.s", PARSE_ERROR_SOURCE)
    valid = write_source(
        tmp_path,
        "Valid.s",
        _named_source("Valid"),
    )
    cases = (
        ("sattline.v1.check", ["check", str(valid), "--jsonl"]),
        ("sattline.v1.parse", ["parse", str(source), "--jsonl"]),
        ("sattline.v1.query", ["query", str(source), "--jsonl"]),
        ("sattline.v1.review", ["review", str(source), "--jsonl"]),
        ("sattline.v1.rules", ["rules", "--jsonl"]),
    )
    for schema_id, argv in cases:
        code = main(argv)
        lines = capsys.readouterr().out.splitlines()
        assert code in (ExitCode.OK, ExitCode.FINDINGS), (argv, code)
        assert lines, argv
        summary = load_json_object(lines[-1])
        assert summary["schema"] == schema_id
        _assert_payload(schema_id, summary)


def test_schema_object_builder_supports_optional_keywords() -> None:
    assert _object() == {"type": "object"}

    described = _object(
        {"name": _string()},
        required=("name",),
        additional=False,
        any_of=(_object({"kind": _string()}),),
        description="one named value",
    )
    assert described == {
        "type": "object",
        "description": "one named value",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
        "additionalProperties": False,
        "anyOf": [{"type": "object", "properties": {"kind": {"type": "string"}}}],
    }
