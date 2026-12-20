from __future__ import annotations

import argparse

import pytest
from pytest import CaptureFixture

from sattline_parser.cli import main
from sattline_parser.cli._metadata import CommandSpec
from sattline_parser.cli.cmds import completion as completion_module
from sattline_parser.cli.cmds.completion import generate_completion


def test_bash_completion_lists_commands_options_and_fixed_choices() -> None:
    script = generate_completion("bash")
    assert "complete -F _sattline_complete sattline" in script
    assert "check" in script and "project" in script
    assert "--mode" in script
    assert "draft official" in script


def test_all_shells_render_static_scripts() -> None:
    for shell in ("bash", "zsh", "fish"):
        script = generate_completion(shell)
        assert "sattline" in script
        assert script.endswith("\n")


def test_completion_command_prints_script(capsys: CaptureFixture[str]) -> None:
    assert main(["completion", "fish"]) == 0
    assert "complete -c sattline" in capsys.readouterr().out


def test_generate_completion_rejects_an_unsupported_shell() -> None:
    with pytest.raises(ValueError, match="unsupported shell 'powershell'"):
        generate_completion("powershell")


def test_fish_completion_skips_short_options(monkeypatch: pytest.MonkeyPatch) -> None:
    parser = argparse.ArgumentParser(prog="sattline check", add_help=False)
    parser.add_argument("--mode")
    parser.add_argument("-q", "--quiet", action="store_true")

    def command_parser(name: str) -> argparse.ArgumentParser:
        assert name == "check"
        return parser

    monkeypatch.setattr(completion_module, "COMMAND_SPECS", (CommandSpec("check", "check"),))
    monkeypatch.setattr(completion_module, "_command_parser", command_parser)

    lines = generate_completion("fish").splitlines()
    assert any(line.endswith(" -l quiet") for line in lines)
    assert any(line.endswith(" -l mode") for line in lines)
    assert not any(line.endswith(" -l q") for line in lines)
