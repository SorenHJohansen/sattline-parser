"""Selectable companion parsing for callers that never inspect companions."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser.project import LoadMode, LoadValidation, ProjectLoadError, SattLineProject

from .test_loader import _CODE, _DISTRIBUTION, _GFX


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "Lib"
    root.mkdir()
    (root / "Main.s").write_text(_CODE, encoding="cp1252")
    return root


def _load(root: Path, *, load_graphics: bool = True, load_distribution: bool = True) -> SattLineProject:
    return SattLineProject.load(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
    )


def test_default_load_still_parses_and_rejects_unusable_companions(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "Main.g").write_bytes(b"\x81 graphics\n")
    (root / "Main.p").write_text("not a distribution companion\n", encoding="cp1252")
    with pytest.raises(ProjectLoadError):
        _load(root)


def test_companion_flags_skip_contents_but_keep_format_probes(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "Main.g").write_text(_GFX, encoding="cp1252")
    (root / "Main.p").write_text(_DISTRIBUTION, encoding="cp1252")

    full = _load(root).get("Main")
    assert full.format.graphics_ext == ".g"
    assert full.format.distribution_ext == ".p"
    assert full.graphics is not None
    assert full.distribution is not None
    assert full.has_executing_system is True

    skipped = _load(root, load_graphics=False, load_distribution=False).get("Main")
    assert skipped.format.graphics_ext == ".g"
    assert skipped.format.distribution_ext == ".p"
    assert skipped.distribution_path == root / "Main.p"
    assert skipped.graphics is None
    assert skipped.distribution is None
    assert skipped.has_executing_system is None


def test_unusable_companions_are_skipped_only_when_their_contents_are_not_loaded(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "Main.g").write_bytes(b"\x81 graphics\n")
    (root / "Main.p").write_text("not a distribution companion\n", encoding="cp1252")

    with pytest.raises(ProjectLoadError):
        _load(root, load_graphics=True, load_distribution=False)
    with pytest.raises(ProjectLoadError):
        _load(root, load_graphics=False, load_distribution=True)

    both_skipped = _load(root, load_graphics=False, load_distribution=False).get("Main")
    assert both_skipped.format.graphics_ext == ".g"
    assert both_skipped.format.distribution_ext == ".p"
    assert both_skipped.graphics is None
    assert both_skipped.distribution is None


def test_load_many_honors_companion_flags_for_every_target(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "Main.g").write_text(_GFX, encoding="cp1252")
    (root / "Main.p").write_text(_DISTRIBUTION, encoding="cp1252")

    skipped = SattLineProject.load_many(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
        load_graphics=False,
        load_distribution=False,
    )["Main"]
    assert skipped.project is not None
    loaded = skipped.project.get("Main")
    assert loaded.format.graphics_ext == ".g"
    assert loaded.graphics is None
    assert loaded.distribution is None

    full = SattLineProject.load_many(
        [root],
        LoadMode.DRAFT,
        ("Main",),
        validate=LoadValidation.NONE,
        load_graphics=True,
        load_distribution=True,
    )["Main"]
    assert full.project is not None
    assert full.project.get("Main").graphics is not None
    assert full.project.get("Main").distribution is not None
