from __future__ import annotations

from pytest import CaptureFixture

from sattline_parser.cli import main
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
