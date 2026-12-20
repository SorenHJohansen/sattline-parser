"""Non-companion CLI commands skip companion contents they never expose."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject

from ..project.test_facts import _MAIN_SOURCE
from ..project.test_loader import _DISTRIBUTION, _GFX
from ._cli_support import write_source


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Main.g", _GFX)
    write_source(root, "Main.p", _DISTRIBUTION)
    return root


def _record_loads(
    monkeypatch: pytest.MonkeyPatch,
    *,
    force_graphics: bool | None = None,
    force_distribution: bool | None = None,
) -> list[tuple[LoadValidation, bool, bool]]:
    real_load = SattLineProject.load
    seen: list[tuple[LoadValidation, bool, bool]] = []

    def recording_load(
        cls: type[SattLineProject],
        roots: Sequence[Path],
        mode: LoadMode,
        targets: Sequence[str],
        *,
        debug: Callable[[str], None] | None = None,
        cache_dir: Path | None = None,
        validate: LoadValidation = LoadValidation.INVOKED,
        workers: int = 1,
        strict: bool = True,
        load_graphics: bool = True,
        load_distribution: bool = True,
    ) -> SattLineProject:
        del cls
        seen.append((validate, load_graphics, load_distribution))
        return real_load(
            roots,
            mode,
            targets,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate,
            workers=workers,
            strict=strict,
            load_graphics=load_graphics if force_graphics is None else force_graphics,
            load_distribution=load_distribution if force_distribution is None else force_distribution,
        )

    monkeypatch.setattr(SattLineProject, "load", classmethod(recording_load))
    return seen


def _commands(root: Path) -> list[tuple[str, list[str], bool, bool]]:
    common = [str(root), "--no-cache", "--workers", "1"]
    return [
        (
            "facts",
            ["facts", *common, "--family", "call-arguments", "--of", "Main", "--json"],
            True,
            False,
        ),
        ("contract", ["contract", *common, "--of", "Main", "--json"], True, False),
        (
            "search",
            ["search", *common, "--node", "VarRef", "--field", "name=SpeedRef", "--of", "Main", "--json"],
            False,
            False,
        ),
        (
            "query",
            [
                "query",
                "--project-root",
                str(root),
                "--project-what",
                "references",
                "--project-target",
                "Main",
                "--no-cache",
                "--workers",
                "1",
                "--json",
            ],
            True,
            False,
        ),
    ]


@pytest.mark.parametrize("index", range(4))
def test_non_companion_commands_request_only_the_companion_data_they_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    index: int,
) -> None:
    root = _root(tmp_path)
    name, argv, graphics, distribution = _commands(root)[index]
    seen = _record_loads(monkeypatch)
    assert main(argv) == ExitCode.OK, name
    capsys.readouterr()
    assert seen == [(LoadValidation.NONE, graphics, distribution)], name


@pytest.mark.parametrize("index", range(4))
def test_skipping_companion_contents_preserves_command_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    index: int,
) -> None:
    root = _root(tmp_path)
    name, argv, _graphics, _distribution = _commands(root)[index]
    _record_loads(monkeypatch)
    normal_code = main(argv)
    normal = capsys.readouterr()
    _record_loads(monkeypatch, force_graphics=True, force_distribution=True)
    full_code = main(argv)
    full = capsys.readouterr()
    assert normal_code == full_code, name
    assert normal.out == full.out, name
    assert normal.err == full.err, name
    assert normal.out, name


def test_malformed_distribution_does_not_fail_non_companion_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    write_source(root, "Main.p", "not a distribution companion\n")
    for name, argv, _graphics, _distribution in _commands(root):
        assert main(argv) == ExitCode.OK, name
        capsys.readouterr()

    assert main(["project", str(root), "--no-cache", "--workers", "1"]) == ExitCode.FINDINGS
    assert "distribution companion" in capsys.readouterr().out


def test_malformed_graphics_is_skipped_only_by_search(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    (root / "Main.g").write_bytes(b"\x81 graphics\n")
    commands = _commands(root)
    search_name, search_argv, _graphics, _distribution = commands[2]
    assert main(search_argv) == ExitCode.OK, search_name
    capsys.readouterr()
    for name, argv, _graphics, _distribution in (commands[0], commands[1], commands[3]):
        assert main(argv) == ExitCode.FINDINGS, name
        capsys.readouterr()
