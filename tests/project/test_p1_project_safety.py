"""Focused regressions for project-layer safety and determinism fixes."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from sattline_parser.models.ast_model import FloatLiteral, IntLiteral, ScalarDatatype, SourceSpan
from sattline_parser.project import (
    GraphicsCursor,
    GraphicsCursorError,
    LoadDiagnosticKind,
    LoadMode,
    ProjectLoader,
    ProjectLoadError,
    SattLineProject,
    SourceIndex,
    parse_distribution_file,
    parse_distribution_text,
    parse_graphics_file,
    parse_graphics_text,
)
from sattline_parser.project import graphics_bindings as bindings
from sattline_parser.project import load_session as loader_module
from sattline_parser.project import parallel as parallel_module
from sattline_parser.project.dependencies import parse_dependency_text
from sattline_parser.project.errors import DependencyParseError
from sattline_parser.project.formats import CompanionIndex, find_companion_beside
from sattline_parser.project.graphics_bindings import (
    MAX_GRAPHICS_MESSAGE_TEXT,
    MAX_GRAPHICS_MESSAGES_PER_TEXT,
    _parse_real_literal,
    parse_graphics_bindings_text,
)
from sattline_parser.project.graphics_bindings import (
    _coerce_graphics_literal as coerce_literal,
)
from sattline_parser.project.graphics_bindings import (
    parse_graphics_literal_payload as parse_literal,
)
from sattline_parser.project.identity import ArtifactIdentity

from ._support import write_file

_HEADER = """"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: {name}"
"""
_CODE = (
    _HEADER.format(name="Prog")
    + """
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""
)
_BROKEN = "this is not a SattLine program at all $$$"
_DISTRIBUTION = 'DistributionData ( Version "Distributiondata version 1.0" ) SourceCodeSystems ( ) ExecutingSystems ( )'


def _source(name: str) -> str:
    return _CODE.replace("Prog", name)


def test_graphics_cursor_rejects_long_and_nonfinite_numerics() -> None:
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor("9" * 5000).read_int()
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor("1e999").read_real()
    with pytest.raises(GraphicsCursorError):
        GraphicsCursor("9" * 5000).read_real()


def test_graphics_literal_conversion_bounds_and_finite_values() -> None:
    assert coerce_literal("9" * 5000) == "9" * 5000
    assert coerce_literal("1e999") == "1e999"
    assert parse_literal("9" * 5000, ScalarDatatype.INTEGER) == (None, "unparsed")
    assert parse_literal("1e999", ScalarDatatype.REAL) == (None, "unparsed")
    assert _parse_real_literal("", "1e999") == (None, "unparsed")


def test_graphics_text_survives_long_literals_and_nonfinite_coordinates() -> None:
    long_digits = "9" * 5000
    text = f" Lit  True  {len(long_digits)} {long_digits}\n"
    model = parse_graphics_text(text)
    assert len(model.bindings) == 1
    assert model.bindings[0].parsed_value == long_digits
    assert model.errors == ()

    record = " 5\n Lit True 4 True  1e999 0.0\n 0.0 0.0\n 0\n"
    bad = parse_graphics_text(record)
    assert bad.position_lost is True
    assert bad.errors


def test_binding_scanner_skips_consumed_payload_and_bounds_messages() -> None:
    inner = " Var X 1 Y"
    payload = inner + " " * (100 - len(inner))
    text = f" Var 0 100 {payload} Lit 0 1 1\n"
    parsed, messages = parse_graphics_bindings_text(text)
    assert messages == ()
    assert [binding.kind for binding in parsed] == ["var", "lit"]

    bad_payload = "(" + "x" * 1000
    warning = parse_graphics_text(f" Expr  True  {len(bad_payload)} {bad_payload}\n")
    assert warning.warnings
    assert (
        len(warning.warnings[0].message)
        <= len("Could not parse graphics expression ") + MAX_GRAPHICS_MESSAGE_TEXT * 2 + 32
    )

    line = " ".join("Expr 0 3 (((" for _ in range(MAX_GRAPHICS_MESSAGES_PER_TEXT + 50))
    _bindings, messages = bindings.parse_graphics_binding_line(line, line=1)
    assert len(messages) <= MAX_GRAPHICS_MESSAGES_PER_TEXT


def test_span_rebase_preserves_literal_metadata() -> None:
    span = SourceSpan(start=1, end=2, line=1, column=2)
    integer = IntLiteral(1, span, True, "2147483648")
    real = FloatLiteral(1.0, span, True, "1e999")
    rebased_int = bindings._rebase_expression_spans(integer, line=3, column=4, start=10)
    rebased_real = bindings._rebase_expression_spans(real, line=3, column=4, start=10)
    assert isinstance(rebased_int, IntLiteral)
    assert (rebased_int.clamped, rebased_int.written) == (True, "2147483648")
    assert isinstance(rebased_real, FloatLiteral)
    assert (rebased_real.clamped, rebased_real.written) == (True, "1e999")


def test_parse_files_accept_string_paths_and_line_breaks(tmp_path: Path) -> None:
    companion = " Lit  True  4 True\n"
    g_file = tmp_path / "Main.g"
    g_file.write_text(companion, encoding="cp1252")
    assert parse_graphics_file(str(g_file)).bindings
    p_file = tmp_path / "Main.p"
    p_file.write_text(_DISTRIBUTION, encoding="cp1252")
    assert parse_distribution_file(str(p_file)).version == "Distributiondata version 1.0"


def test_shared_line_break_contract_for_cursor_distribution_and_dependencies() -> None:
    cursor = GraphicsCursor("a\fb\r\nc\rd")
    assert cursor.read_line() == "a\fb"
    assert cursor.read_line() == "c"
    assert cursor.read_line() == "d"

    distribution = parse_distribution_text(
        'DistributionData\r( Version "Distributiondata version 1.0" )\rSourceCodeSystems ( )\rExecutingSystems ( )'
    )
    assert distribution.version == "Distributiondata version 1.0"
    assert distribution.sections[0].line == 1
    assert distribution.sections[1].line == 3

    declarations = parse_dependency_text("A\rB\r\nC\nD\x0cE")
    assert declarations.spellings == ("A", "B", "C", "D\x0cE")
    assert [entry.line for entry in declarations.entries] == [1, 2, 3, 4]


def test_dependency_parser_supports_lone_cr_without_unicode_splits() -> None:
    with pytest.raises(ValueError, match="unterminated string"):
        parse_distribution_text('DistributionData ( Version "one\rtwo" )')


def test_symlink_escape_is_rejected_for_sources_and_companions(tmp_path: Path, symlink_supported: None) -> None:
    del symlink_supported
    outside = tmp_path.with_name(tmp_path.name + "-outside")
    outside.mkdir()
    secret = outside / "Secret.s"
    secret.write_text(_source("Secret"), encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    (root / "Main.s").symlink_to(secret)
    index = SourceIndex([root])
    assert index.find_in_index(base=root, name="Main", extensions=(".s",)) is None
    with pytest.raises(ProjectLoadError):
        SattLineProject.load([root], LoadMode.DRAFT, ["Main"])

    body = write_file(root, "Real.s", _source("Real"))
    outside_g = outside / "Main.g"
    outside_g.write_text(" Lit True 4 True\n", encoding="utf-8")
    (root / "Real.g").symlink_to(outside_g)
    assert find_companion_beside(body, (".g",)) is None
    project = SattLineProject.load([root], LoadMode.DRAFT, ["Real"])
    assert project.get("Real").graphics is None
    assert any(d.kind is LoadDiagnosticKind.GRAPHICS_MISSING for d in project.diagnostics())
    with pytest.raises(ValueError, match="escapes"):
        parse_graphics_file(root / "Real.g")


def test_exact_companion_match_still_reports_case_collision(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    body = write_file(tmp_path, "Main.s", "")
    write_file(tmp_path, "Main.g", "")
    write_file(tmp_path, "MAIN.G", "")
    reported: list[tuple[LoadDiagnosticKind, str, str, Path | None]] = []
    index = CompanionIndex(lambda kind, program, detail, path: reported.append((kind, program, detail, path)))
    found = index.find(body, (".g",))
    assert found == tmp_path / "Main.g"
    assert len(reported) == 1
    kind, _program, detail, path = reported[0]
    assert kind is LoadDiagnosticKind.FOLDED_NAME_COLLISION
    assert "MAIN.G" in detail and "Main.g" in detail
    assert path == tmp_path / "Main.g"


def test_source_index_prefers_newly_appeared_higher_priority_extension(tmp_path: Path) -> None:
    root = tmp_path / "p"
    write_file(root, "Lib.x")
    index = SourceIndex([root])
    assert index.find_in_index(base=root, name="Lib", extensions=(".s", ".x")) == root / "Lib.x"
    write_file(root, "Lib.s")
    assert index.find_in_index(base=root, name="Lib", extensions=(".s", ".x")) == root / "Lib.s"


def test_artifact_identity_uses_filesystem_identity(tmp_path: Path) -> None:
    path = write_file(tmp_path, "Main.s")
    status = path.stat()
    identity = ArtifactIdentity.of(path)
    assert identity.key == f"{status.st_dev}:{status.st_ino}"
    alias = tmp_path / "Alias.s"
    try:
        alias.symlink_to(path)
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")
    assert ArtifactIdentity.of(alias) == identity


def test_load_many_unreadable_root_returns_per_target_failures(tmp_path: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("mode bits deny reads on POSIX, and root bypasses them")
    write_file(tmp_path, "Main.s", _source("Main"))
    tmp_path.chmod(0)
    try:
        results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Main"])
        assert list(results) == ["Main"]
        assert isinstance(results["Main"].error, ProjectLoadError)
        assert results["Main"].project is None
    finally:
        tmp_path.chmod(0o755)


def test_shared_broken_dependency_errors_are_per_target_and_order_independent(tmp_path: Path) -> None:
    write_file(tmp_path, "Shared.s", _BROKEN)
    for name in ("A", "C"):
        write_file(tmp_path, f"{name}.s", _source(name))
        write_file(tmp_path, f"{name}.l", "Shared\n")

    first = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["A", "C"])
    second = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["C", "A"])

    assert list(first) == ["A", "C"]
    assert list(second) == ["C", "A"]
    a_error = first["A"].error
    c_error = first["C"].error
    assert isinstance(a_error, DependencyParseError)
    assert isinstance(c_error, DependencyParseError)
    assert a_error is not c_error
    assert (a_error.program, a_error.dependency) == ("A", "Shared")
    assert (c_error.program, c_error.dependency) == ("C", "Shared")
    second_a = second["A"].error
    second_c = second["C"].error
    assert isinstance(second_a, DependencyParseError)
    assert isinstance(second_c, DependencyParseError)
    assert (second_a.program, second_a.dependency) == ("A", "Shared")
    assert (second_c.program, second_c.dependency) == ("C", "Shared")


def test_shared_dependency_diagnostics_are_visible_to_every_target(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    write_file(tmp_path, "Shared.s", _source("Shared"))
    write_file(tmp_path, "SHARED.s", _source("SHARED"))
    for name in ("A", "C"):
        write_file(tmp_path, f"{name}.s", _source(name))
        write_file(tmp_path, f"{name}.l", "Shared\n")
    results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["A", "C"])
    for target in ("A", "C"):
        project = results[target].project
        assert project is not None
        collisions = [d for d in project.diagnostics() if d.kind is LoadDiagnosticKind.FOLDED_NAME_COLLISION]
        assert any(d.program == "Shared" for d in collisions)


def test_load_many_diagnostic_order_is_independent_of_target_order(tmp_path: Path, case_sensitive_fs: None) -> None:
    del case_sensitive_fs
    write_file(tmp_path, "Alpha.s", _source("Alpha"))
    write_file(tmp_path, "ALPHA.s", _source("ALPHA"))
    write_file(tmp_path, "Alpha.l", "Shared\n")
    write_file(tmp_path, "Shared.s", _source("Shared"))
    write_file(tmp_path, "Beta.s", _source("Beta"))
    write_file(tmp_path, "Beta.l", "Shared\n")

    single = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Alpha"]).diagnostics()
    forward = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Alpha", "Beta"])["Alpha"].project
    backward = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, ["Beta", "Alpha"])["Alpha"].project
    assert forward is not None and backward is not None
    assert forward.diagnostics() == backward.diagnostics() == single


def test_failed_target_rolls_back_alias_names(tmp_path: Path, symlink_supported: None) -> None:
    write_file(tmp_path, "Base.s", _source("Base"))
    write_file(tmp_path, "Main.s", _source("Main"))
    write_file(tmp_path, "Main.l", "Base\n")
    try:
        (tmp_path / "Alias.s").symlink_to(tmp_path / "Base.s")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem cannot create a symlink")
    write_file(tmp_path, "Broken.s", _source("Broken"))
    write_file(tmp_path, "Broken.l", "Ghost\nAlias\n")

    for targets in (["Main", "Broken"], ["Broken", "Main"]):
        results = SattLineProject.load_many([tmp_path], LoadMode.DRAFT, targets)
        assert results["Broken"].error is not None
        project = results["Main"].project
        assert project is not None
        assert "Base" in project
        assert "Alias" not in project


def test_prebuilt_loader_detects_nesting_at_resolve_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for index in range(3):
        write_file(tmp_path, f"Unit{index}.s", _source(f"Unit{index}"))
    loader = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=None,
        workers=4,
    )
    calls: list[int] = []

    def forbidden(max_workers: int) -> object:
        calls.append(max_workers)
        raise AssertionError("nested load must not start a pool")

    monkeypatch.setattr(parallel_module, "process_pool", forbidden)
    with caplog.at_level(logging.WARNING), parallel_module.load_in_progress():
        registry = loader.resolve(("Unit0", "Unit1", "Unit2"))
    assert len(registry) == 3
    assert calls == []
    assert any("worker pool not started" in record.getMessage() for record in caplog.records)


def test_disabled_ast_cache_does_not_pass_cache_dir_to_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_file(tmp_path, "Main.s", _source("Main"))
    cache_dir = tmp_path / "cache"
    cache = loader_module.FileASTCache(cache_dir)
    assert cache.enabled
    cache._disable()

    def disabled(_cache_dir: Path) -> loader_module.FileASTCache:
        return cache

    monkeypatch.setattr(loader_module, "FileASTCache", disabled)
    loader = ProjectLoader(
        roots=[tmp_path],
        mode=LoadMode.DRAFT,
        debug=None,
        cache_dir=cache_dir,
        workers=2,
    )
    assert loader._executor._secure_cache_dir is None
    loader.resolve(("Main",))


def test_loader_validates_roots_before_cache_construction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Path] = []

    def reject(_cache_dir: Path) -> Path | None:
        seen.append(Path("/called"))
        return None

    monkeypatch.setattr(loader_module, "private_cache_dir", reject)
    with pytest.raises(ProjectLoadError, match="not a readable directory"):
        ProjectLoader(
            roots=[tmp_path / "missing"],
            mode=LoadMode.DRAFT,
            debug=None,
            cache_dir=tmp_path / "cache",
        )
    assert seen == []


def test_cache_construction_oserror_disables_the_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_file(tmp_path, "Main.s", _source("Main"))

    def broken(_cache_dir: Path) -> loader_module.FileLookupCache:
        raise OSError("cache unavailable")

    monkeypatch.setattr(loader_module, "FileLookupCache", broken)
    project = SattLineProject.load([tmp_path], LoadMode.DRAFT, ["Main"], cache_dir=tmp_path / "cache")
    assert "Main" in project.programs().values() or project.get("Main")
    assert project.cache_info.enabled is False


def test_companion_directory_permission_error_does_not_raise(tmp_path: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("mode bits deny reads on POSIX, and root bypasses them")
    body = write_file(tmp_path, "Main.s", "")
    (tmp_path / "Main.g").write_text("", encoding="utf-8")
    tmp_path.chmod(0)
    try:
        assert find_companion_beside(body, (".g",)) is None
    finally:
        tmp_path.chmod(0o755)
