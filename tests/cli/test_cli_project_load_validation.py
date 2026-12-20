"""Project-backed commands request only the project work they consume."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from sattline_parser.cli import main
from sattline_parser.cli._exit import ExitCode
from sattline_parser.project import LoadMode, LoadValidation, SattLineProject, TargetLoadResult

from ..project.test_facts import _MAIN_SOURCE
from ._cli_support import write_source


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    write_source(root, "Main.s", _MAIN_SOURCE)
    return root


def _record_loads(monkeypatch: pytest.MonkeyPatch, *, force: LoadValidation | None = None) -> list[LoadValidation]:
    real_load = SattLineProject.load
    seen: list[LoadValidation] = []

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
        seen.append(validate)
        return real_load(
            roots,
            mode,
            targets,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate if force is None else force,
            workers=workers,
            strict=strict,
            load_graphics=load_graphics,
            load_distribution=load_distribution,
        )

    monkeypatch.setattr(SattLineProject, "load", classmethod(recording_load))
    return seen


def _non_validating_args(root: Path, tmp_path: Path) -> list[tuple[str, list[str]]]:
    queries = tmp_path / "queries.jsonl"
    queries.write_text('{"what": "definitions", "target": "Main"}\n', encoding="utf-8")
    common = [str(root), "--no-cache", "--workers", "1"]
    return [
        ("facts", ["facts", *common, "--family", "semantic-facts", "--of", "Main", "--json"]),
        ("contract", ["contract", *common, "--of", "Main", "--json"]),
        (
            "search",
            [
                "search",
                *common,
                "--node",
                "VarRef",
                "--field",
                "name=SpeedRef",
                "--of",
                "Main",
                "--json",
            ],
        ),
        (
            "query",
            [
                "query",
                "--project-root",
                str(root),
                "--project-what",
                "definitions",
                "--project-target",
                "Main",
                "--no-cache",
                "--workers",
                "1",
                "--json",
            ],
        ),
        (
            "query-batch",
            [
                "query",
                "--project-root",
                str(root),
                "--queries-file",
                str(queries),
                "--no-cache",
                "--workers",
                "1",
                "--json",
            ],
        ),
    ]


@pytest.mark.parametrize("validate_args", [[], ["--validate", "full"]])
def test_non_validating_commands_request_validation_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    validate_args: list[str],
) -> None:
    root = _root(tmp_path)
    for name, argv in _non_validating_args(root, tmp_path):
        seen = _record_loads(monkeypatch)
        assert main([*argv, *validate_args]) == ExitCode.OK, name
        capsys.readouterr()
        assert seen == [LoadValidation.NONE], name


def test_non_validating_commands_do_not_change_output_under_invoked_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    for name, argv in _non_validating_args(root, tmp_path):
        _record_loads(monkeypatch)
        normal_code = main(argv)
        normal = capsys.readouterr()
        _record_loads(monkeypatch, force=LoadValidation.INVOKED)
        invoked_code = main(argv)
        invoked = capsys.readouterr()
        assert normal_code == invoked_code, name
        assert normal.out == invoked.out, name
        assert normal.err == invoked.err, name
        assert normal.out, name


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ([], LoadValidation.INVOKED),
        (["--validate", "full"], LoadValidation.FULL),
        (["--validate", "none"], LoadValidation.NONE),
    ],
)
def test_project_command_keeps_validate_default_and_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    expected: LoadValidation,
) -> None:
    root = _root(tmp_path)
    seen = _record_loads(monkeypatch)
    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--json", "--fail-on", "none", *extra])
        == ExitCode.OK
    )
    capsys.readouterr()
    assert seen == [expected]


def test_project_partial_keeps_validate_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _root(tmp_path)
    real_many = SattLineProject.load_many
    seen: list[LoadValidation] = []

    def recording_many(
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
    ) -> dict[str, TargetLoadResult]:
        del cls
        seen.append(validate)
        return real_many(
            roots,
            mode,
            targets,
            debug=debug,
            cache_dir=cache_dir,
            validate=validate,
            workers=workers,
            strict=strict,
        )

    monkeypatch.setattr(SattLineProject, "load_many", classmethod(recording_many))
    assert (
        main(["project", str(root), "--no-cache", "--workers", "1", "--partial", "--json", "--fail-on", "none"])
        == ExitCode.OK
    )
    capsys.readouterr()
    assert seen == [LoadValidation.INVOKED]
