"""Lazy CLI startup, static command metadata, and import boundaries."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from sattline_parser import __version__
from sattline_parser import cli as cli_module
from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.cli._metadata import COMMAND_SPECS, COMMANDS, SCHEMAS, CommandSpec
from sattline_parser.cli.cmds import _common

_SRC = Path(__file__).resolve().parents[2] / "src"


def _run_probe(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
    )


def test_importing_the_cli_does_not_load_command_or_project_modules() -> None:
    completed = _run_probe(
        "import contextlib, io, json, sys\n"
        "import sattline_parser.cli as cli\n"
        "before = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
        "buffer = io.StringIO()\n"
        "with contextlib.redirect_stdout(buffer):\n"
        "    status = cli.main(['version', '--json'])\n"
        "after = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
        "print(json.dumps({'status': status, 'before': before, 'after': after, 'output': buffer.getvalue()}))\n"
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == 0
    assert payload["output"].startswith("{")
    before = payload["before"]
    after = payload["after"]
    assert "sattline_parser.project" not in before
    assert "sattline_parser.cli.cmds" not in before
    assert "lark" not in before
    command_modules = [name for name in after if name.startswith("sattline_parser.cli.cmds.")]
    assert command_modules == ["sattline_parser.cli.cmds.version"]
    assert "sattline_parser.project" not in after
    assert "sattline_parser.validation" not in after
    assert "sattline_parser.models" not in after
    assert "sattline_parser.grammar" not in after
    assert "lark" not in after


def test_top_level_help_does_not_load_command_modules() -> None:
    completed = _run_probe(
        "import contextlib, io, json, sys\n"
        "import sattline_parser.cli as cli\n"
        "buffer = io.StringIO()\n"
        "status = 0\n"
        "try:\n"
        "    with contextlib.redirect_stdout(buffer):\n"
        "        cli.main(['--help'])\n"
        "except SystemExit as exc:\n"
        "    status = exc.code\n"
        "loaded = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
        "print(json.dumps({'status': status, 'loaded': loaded, 'help': buffer.getvalue()}))\n"
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == 0
    loaded = payload["loaded"]
    assert not [name for name in loaded if name.startswith("sattline_parser.cli.cmds")]
    assert "sattline_parser.project" not in loaded
    for spec in COMMAND_SPECS:
        assert f"    {spec.name} " in payload["help"]


def test_source_command_help_does_not_load_the_project_layer() -> None:
    completed = _run_probe(
        "import contextlib, io, json, sys\n"
        "import sattline_parser.cli as cli\n"
        "buffer = io.StringIO()\n"
        "status = 0\n"
        "try:\n"
        "    with contextlib.redirect_stdout(buffer):\n"
        "        cli.main(['parse', '--help'])\n"
        "except SystemExit as exc:\n"
        "    status = exc.code\n"
        "loaded = sorted(name for name in sys.modules if name.startswith('sattline_parser'))\n"
        "print(json.dumps({'status': status, 'project': [name for name in loaded if name.startswith('sattline_parser.project')]}))\n"
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == 0
    assert payload["project"] == []


def test_version_json_lists_all_commands_and_schemas(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version", "--json"]) == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)

    assert payload["schema"] == "sattline.v1.version"
    assert payload["tool"] == "sattline"
    assert payload["version"] == __version__
    assert payload["commands"] == list(COMMANDS)
    assert payload["schemas"] == SCHEMAS

    assert main(["version"]) == ExitCode.OK
    assert capsys.readouterr().out == f"sattline {__version__}\n"


@pytest.mark.parametrize("spec", COMMAND_SPECS, ids=lambda spec: spec.name)
def test_every_command_registers_help(capsys: pytest.CaptureFixture[str], spec: CommandSpec) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main([spec.name, "--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert output.startswith(f"usage: sattline {spec.name}")


def test_top_level_help_lists_commands_in_metadata_order(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    positions = [output.index(f"    {spec.name} ") for spec in COMMAND_SPECS]
    assert positions == sorted(positions)


def test_unknown_command_error_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["explain"]) == ExitCode.USAGE

    error = capsys.readouterr().err
    for name in COMMANDS:
        assert name in error


def test_lazy_parser_loads_for_usage_help_and_namespace() -> None:
    lazy = cli_module._LazyParser(prog="sattline version")

    assert lazy.format_usage().startswith("usage: sattline version")
    assert lazy.format_help().startswith("usage: sattline version")
    parsed, extras = lazy.parse_known_args([], argparse.Namespace())
    assert isinstance(parsed, argparse.Namespace)
    assert extras == []
    parsed_default, extras_default = lazy.parse_known_args([])
    assert isinstance(parsed_default, argparse.Namespace)
    assert extras_default == []


def test_lazy_parser_rejects_a_module_without_a_register_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lazy = cli_module._LazyParser(prog="sattline version")

    def fake_import(name: str) -> types.ModuleType:
        return types.ModuleType(name)

    monkeypatch.setattr(cli_module, "import_module", fake_import)

    with pytest.raises(RuntimeError, match="has no register function"):
        lazy.parse_known_args([])


def test_cli_package_attribute_lookup_loads_only_the_named_command() -> None:
    module = cli_module.check

    assert module is importlib.import_module("sattline_parser.cli.cmds.check")
    with pytest.raises(AttributeError, match="has no attribute"):
        _ = cli_module.not_a_command


def test_project_format_table_failure_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_import(name: str) -> types.ModuleType:
        return types.ModuleType(name)

    monkeypatch.setattr(_common, "import_module", fake_import)

    with pytest.raises(RuntimeError, match="project format tables"):
        _common.reject_companion("sample.g")
    assert _common.reject_companion("sample.s") is None
