"""Read-only cache status API (``parser_cache_status``)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sattline_parser.api import parse_source_file
from sattline_parser.project import (
    FILE_AST_CACHE_VERSION,
    CacheDisabledReason,
    FileASTCache,
    ParserCacheStatus,
    parser_cache_status,
)
from sattline_parser.project import _atomic as atomic_module
from sattline_parser.project import ast_cache as ast_cache_module
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.project.ast_cache import _identity_digest, _identity_text_for
from sattline_parser.project.source_proof import source_snapshot

from ._support import write_file

_HEADER = """\"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N\"
\"Original file date: ---\"
\"Program date: 2026-04-23-12:00:00.000, name: {name}\"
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


def _code_path(tmp_path: Path, name: str = "Prog.s") -> Path:
    return write_file(tmp_path / "sources", name, _CODE)


def _write_entries(cache_dir: Path, tmp_path: Path, count: int = 1) -> FileASTCache:
    writer = FileASTCache(cache_dir)
    assert writer.enabled
    for index in range(count):
        code_path = _code_path(tmp_path, f"Prog{index}.s")
        writer.save(code_path, "draft", parse_source_file(code_path), snapshot=source_snapshot(code_path))
    return writer


def _forbid_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("parser_cache_status must not mutate the cache")

    for method in ("write_atomic", "create_exclusive", "link", "unlink", "touch"):
        monkeypatch.setattr(PrivateDirectory, method, forbidden)
    for method in ("mkdir", "chmod", "touch"):
        monkeypatch.setattr(Path, method, forbidden)
    for method in ("mkdir", "chmod", "utime", "unlink", "replace", "link"):
        monkeypatch.setattr(os, method, forbidden)


def test_no_cache_is_reported_as_not_configured() -> None:
    status = parser_cache_status(None)

    assert status == ParserCacheStatus(
        enabled=False,
        disabled_reason=CacheDisabledReason.NOT_CONFIGURED,
        identity_digest=status.identity_digest,
        entry_count=0,
        cache_root=None,
        cache_dir=None,
        identity_matches=False,
        cache_version=FILE_AST_CACHE_VERSION,
    )
    assert status.identity_digest is not None
    assert len(status.identity_digest) == 64


def test_a_missing_cache_is_unavailable_and_is_not_created(tmp_path: Path) -> None:
    cache_dir = tmp_path / "missing-cache"

    status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE
    assert status.identity_digest is not None
    assert status.entry_count == 0
    assert status.cache_root == cache_dir.resolve()
    assert status.cache_dir is None
    assert status.identity_matches is False
    assert status.cache_version == FILE_AST_CACHE_VERSION
    assert not cache_dir.exists()


def test_enabled_status_matches_writer_identity_and_counts_entries(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    writer = _write_entries(cache_dir, tmp_path, count=2)
    try:
        status = parser_cache_status(cache_dir)

        assert status.enabled is True
        assert status.disabled_reason is None
        assert status.identity_digest == writer._identity
        assert status.identity_digest == _identity_digest(_identity_text_for(ast_cache_module._code_fingerprint()))
        assert status.entry_count == 2
        assert status.cache_root == cache_dir.resolve()
        assert status.cache_dir == writer.cache_dir
        assert status.identity_matches is True
        assert status.cache_version == FILE_AST_CACHE_VERSION
    finally:
        writer.close()


def test_populated_entries_count_only_regular_files_for_the_current_identity(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    writer = _write_entries(cache_dir, tmp_path, count=1)
    try:
        prefix = f"{writer._identity}-"
        (writer.cache_dir / f"{'0' * 64}-foreign.pickle").write_bytes(b"foreign")
        (writer.cache_dir / f"{prefix}leftover.pickle.tmp").write_bytes(b"temp")
        (writer.cache_dir / f"{prefix}directory.pickle").mkdir()

        status = parser_cache_status(cache_dir)

        assert status.enabled is True
        assert status.entry_count == 1
        assert status.identity_matches is True
    finally:
        writer.close()


def test_a_foreign_identity_reports_current_digest_without_touching_the_marker_or_entries(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    writer = _write_entries(cache_dir, tmp_path, count=1)
    try:
        marker = writer.cache_dir / ".parser-identity"
        marker.write_text("another identity\n", encoding="ascii")
        marker_bytes = marker.read_bytes()
        marker_mtime = marker.stat().st_mtime_ns
        foreign = writer.cache_dir / f"{'0' * 64}-foreign.pickle"
        foreign.write_bytes(b"foreign entry")
        foreign_mtime = foreign.stat().st_mtime_ns

        status = parser_cache_status(cache_dir)

        assert status.enabled is True
        assert status.disabled_reason is None
        assert status.identity_digest == writer._identity
        assert status.identity_matches is False
        assert status.entry_count == 1
        assert marker.read_bytes() == marker_bytes
        assert marker.stat().st_mtime_ns == marker_mtime
        assert foreign.read_bytes() == b"foreign entry"
        assert foreign.stat().st_mtime_ns == foreign_mtime
    finally:
        writer.close()


def test_a_missing_marker_is_reported_unmatched_without_writing_one(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)
    marker = cache_dir / "file_ast" / ".parser-identity"

    status = parser_cache_status(cache_dir)

    assert status.enabled is True
    assert status.identity_digest is not None
    assert status.identity_matches is False
    assert status.entry_count == 0
    assert not marker.exists()


def test_a_non_regular_marker_is_reported_unmatched_without_raising(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    file_ast = cache_dir / "file_ast"
    file_ast.mkdir(mode=0o700)
    marker = file_ast / ".parser-identity"
    marker.mkdir()

    status = parser_cache_status(cache_dir)

    assert status.enabled is True
    assert status.identity_matches is False
    assert status.entry_count == 0
    assert marker.is_dir()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_an_unreadable_marker_is_reported_unmatched_without_raising(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    file_ast = cache_dir / "file_ast"
    file_ast.mkdir(mode=0o700)
    marker = file_ast / ".parser-identity"
    marker.write_text("whatever\n", encoding="ascii")
    os.chmod(marker, 0o000)
    try:
        status = parser_cache_status(cache_dir)

        assert status.enabled is True
        assert status.identity_matches is False
        assert status.entry_count == 0
        assert marker.exists()
    finally:
        os.chmod(marker, 0o600)


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner and mode bits")
def test_a_loose_cache_root_reports_privacy_without_tightening_it(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o755)

    status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.PRIVACY
    assert status.entry_count == 0
    assert status.cache_root == cache_dir.resolve()
    assert status.cache_dir is None
    assert status.identity_matches is False
    assert (cache_dir.stat().st_mode & 0o777) == 0o755
    assert not (cache_dir / "file_ast").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner and mode bits")
def test_a_loose_ast_cache_directory_reports_privacy_without_tightening_it(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    file_ast = cache_dir / "file_ast"
    file_ast.mkdir(mode=0o755)

    status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.PRIVACY
    assert status.cache_root == cache_dir.resolve()
    assert status.cache_dir is None
    assert (file_ast.stat().st_mode & 0o777) == 0o755


def test_a_private_root_without_its_ast_directory_is_unavailable_and_unchanged(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)

    status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE
    assert status.cache_root == cache_dir.resolve()
    assert status.cache_dir is None
    assert not (cache_dir / "file_ast").exists()


def test_a_file_or_unavailable_fingerprint_is_reported_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    write_file(tmp_path, "cache", "not a directory")

    by_path = parser_cache_status(cache_dir)
    assert by_path.enabled is False
    assert by_path.disabled_reason is CacheDisabledReason.UNAVAILABLE
    assert by_path.entry_count == 0

    def failing_fingerprint() -> str:
        raise OSError("package files unavailable")

    monkeypatch.setattr(ast_cache_module, "_code_fingerprint", failing_fingerprint)
    by_identity = parser_cache_status(cache_dir / "anything")

    assert by_identity.enabled is False
    assert by_identity.disabled_reason is CacheDisabledReason.UNAVAILABLE
    assert by_identity.identity_digest is None
    assert by_identity.cache_root == (cache_dir / "anything").resolve()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink behaviour")
def test_a_symlinked_cache_root_matches_file_ast_cache_behaviour(tmp_path: Path, symlink_supported: None) -> None:
    del symlink_supported
    target = tmp_path / "cache"
    writer = _write_entries(target, tmp_path, count=1)
    try:
        link = tmp_path / "link"
        link.symlink_to(target, target_is_directory=True)
        reader = FileASTCache(link, read_only=True)
        try:
            status = parser_cache_status(link)

            assert reader.enabled is True
            assert status.enabled is True
            assert status.disabled_reason is None
            assert status.identity_digest == reader._identity == writer._identity
            assert status.cache_dir == reader.cache_dir
            assert status.entry_count == 1
            assert status.identity_matches is True
            assert status == parser_cache_status(target)
        finally:
            reader.close()
    finally:
        writer.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink behaviour")
def test_a_symlinked_file_ast_directory_is_not_followed_and_reports_privacy(
    tmp_path: Path, symlink_supported: None
) -> None:
    del symlink_supported
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (cache_dir / "file_ast").symlink_to(outside, target_is_directory=True)

    status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.PRIVACY
    assert status.cache_dir is None
    assert not list(outside.iterdir())


def test_a_changed_cache_version_changes_the_reported_identity_and_marker_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    writer = _write_entries(cache_dir, tmp_path, count=1)
    try:
        marker_text = (writer.cache_dir / ".parser-identity").read_text(encoding="ascii")
        monkeypatch.setattr(ast_cache_module, "FILE_AST_CACHE_VERSION", FILE_AST_CACHE_VERSION + 1)

        status = parser_cache_status(cache_dir)

        assert status.cache_version == FILE_AST_CACHE_VERSION + 1
        assert status.identity_digest == _identity_digest(_identity_text_for(ast_cache_module._code_fingerprint()))
        assert status.identity_digest != writer._identity
        assert status.identity_matches is False
        assert status.entry_count == 0
        assert (writer.cache_dir / ".parser-identity").read_text(encoding="ascii") == marker_text
        assert len(list(writer.cache_dir.glob("*.pickle"))) == 1
    finally:
        writer.close()


def test_status_never_mutates_the_cache_across_missing_enabled_untrusted_and_foreign_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "missing"
    enabled = tmp_path / "enabled"
    writer = _write_entries(enabled, tmp_path, count=1)
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir(mode=0o755)
    marker = writer.cache_dir / ".parser-identity"
    marker.write_text("foreign\n", encoding="ascii")
    entry = next(writer.cache_dir.glob("*.pickle"))
    marker_before = (marker.read_bytes(), marker.stat().st_mtime_ns)
    entry_before = (entry.read_bytes(), entry.stat().st_mtime_ns)
    enabled_mode = writer.cache_dir.stat().st_mode
    untrusted_mode = untrusted.stat().st_mode

    calls: list[bool] = []
    policy_calls: list[bool] = []
    real_private_cache_dir = atomic_module.private_cache_dir
    real_status_policy = ast_cache_module.private_cache_dir

    def spy_private_cache_dir(path: Path, *, create: bool = True) -> Path | None:
        calls.append(create)
        return real_private_cache_dir(path, create=create)

    def spy_status_policy(path: Path, *, create: bool = True) -> Path | None:
        policy_calls.append(create)
        return real_status_policy(path, create=create)

    monkeypatch.setattr(atomic_module, "private_cache_dir", spy_private_cache_dir)
    monkeypatch.setattr(ast_cache_module, "private_cache_dir", spy_status_policy)
    _forbid_mutations(monkeypatch)
    try:
        statuses = [
            parser_cache_status(missing),
            parser_cache_status(enabled),
            parser_cache_status(untrusted),
            parser_cache_status(enabled),
        ]
    finally:
        writer.close()

    assert [status.enabled for status in statuses] == [False, True, False, True]
    untrusted_reason = CacheDisabledReason.UNAVAILABLE if os.name == "nt" else CacheDisabledReason.PRIVACY
    assert [status.disabled_reason for status in statuses] == [
        CacheDisabledReason.UNAVAILABLE,
        None,
        untrusted_reason,
        None,
    ]
    assert calls and not any(calls)
    assert policy_calls and not any(policy_calls)
    assert not missing.exists()
    assert (marker.read_bytes(), marker.stat().st_mtime_ns) == marker_before
    assert (entry.read_bytes(), entry.stat().st_mtime_ns) == entry_before
    assert writer.cache_dir.stat().st_mode == enabled_mode
    assert untrusted.stat().st_mode == untrusted_mode


def test_an_undecodable_marker_is_reported_unmatched_without_raising(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    file_ast = cache_dir / "file_ast"
    file_ast.mkdir(mode=0o700)
    marker = file_ast / ".parser-identity"
    marker.write_bytes(b"\xff\xfe")

    status = parser_cache_status(cache_dir)

    assert status.enabled is True
    assert status.identity_matches is False
    assert status.entry_count == 0
    assert marker.read_bytes() == b"\xff\xfe"


def test_a_marker_read_error_is_reported_unmatched_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)

    def failing_read(_self: PrivateDirectory, _name: str) -> bytes | None:
        raise OSError("marker unreadable")

    monkeypatch.setattr(PrivateDirectory, "read", failing_read)

    status = parser_cache_status(cache_dir)

    assert status.enabled is True
    assert status.identity_matches is False


def test_status_survives_directory_open_and_child_errors_and_lstat_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)

    def failing_open(*_args: object, **_kwargs: object) -> PrivateDirectory | None:
        raise OSError("open failed")

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "open", failing_open)
        status = parser_cache_status(cache_dir)
    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE

    def failing_child(*_args: object, **_kwargs: object) -> PrivateDirectory | None:
        raise OSError("child failed")

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "child", failing_child)
        status = parser_cache_status(cache_dir)
    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE

    def failing_lstat(_self: Path) -> os.stat_result:
        raise OSError("lstat failed")

    with monkeypatch.context() as context:
        context.setattr(Path, "lstat", failing_lstat)
        status = parser_cache_status(tmp_path / "missing")
    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE


def test_status_survives_a_path_resolve_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_resolve(_self: Path) -> Path:
        raise OSError("resolve failed")

    monkeypatch.setattr(Path, "resolve", failing_resolve)

    status = parser_cache_status(tmp_path / "missing")

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE


def test_a_broken_symlink_and_a_symlink_check_error_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink_supported: None
) -> None:
    del symlink_supported
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing")

    broken = parser_cache_status(link)

    assert broken.enabled is False
    assert broken.disabled_reason is CacheDisabledReason.UNAVAILABLE

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    (cache_dir / "file_ast").symlink_to(outside, target_is_directory=True)

    def failing_is_dir(_self: Path) -> bool:
        raise OSError("is_dir failed")

    with monkeypatch.context() as context:
        context.setattr(Path, "is_dir", failing_is_dir)
        failed = parser_cache_status(cache_dir)
    assert failed.enabled is False
    assert failed.disabled_reason is CacheDisabledReason.UNAVAILABLE


def test_an_entry_stat_error_is_ignored_without_failing_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    file_ast = cache_dir / "file_ast"
    file_ast.mkdir(mode=0o700)
    identity_digest = _identity_digest(_identity_text_for(ast_cache_module._code_fingerprint()))
    (file_ast / f"{identity_digest}-entry.pickle").write_bytes(b"entry")

    def failing_stat(_self: PrivateDirectory, _name: str) -> os.stat_result | None:
        raise OSError("stat failed")

    monkeypatch.setattr(PrivateDirectory, "stat", failing_stat)

    status = parser_cache_status(cache_dir)

    assert status.enabled is True
    assert status.entry_count == 0


def test_open_and_child_returning_none_after_policy_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)

    def no_open(*_args: object, **_kwargs: object) -> PrivateDirectory | None:
        return None

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "open", no_open)
        opened = parser_cache_status(cache_dir)
    assert opened.enabled is False
    assert opened.disabled_reason is CacheDisabledReason.UNAVAILABLE

    def no_child(*_args: object, **_kwargs: object) -> PrivateDirectory | None:
        return None

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "child", no_child)
        child = parser_cache_status(cache_dir)
    assert child.enabled is False
    assert child.disabled_reason is CacheDisabledReason.UNAVAILABLE


def test_descriptor_open_failure_after_policy_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)

    def descriptor_exhausted(*_args: object, **_kwargs: object) -> int:
        raise OSError("too many open files")

    def windows_handle_failure(_path: Path) -> int | None:
        return None

    with monkeypatch.context() as context:
        if os.name == "nt":
            context.setattr(atomic_module, "open_windows_directory_handle", windows_handle_failure)
        else:
            context.setattr(atomic_module.os, "open", descriptor_exhausted)
        status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE


def test_a_policy_probe_error_after_a_failed_open_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    (cache_dir / "file_ast").mkdir(mode=0o700)

    def no_open(*_args: object, **_kwargs: object) -> PrivateDirectory | None:
        return None

    def failing_policy(_path: Path, *, create: bool = True) -> Path | None:
        del create
        raise OSError("policy probe failed")

    with monkeypatch.context() as context:
        context.setattr(PrivateDirectory, "open", no_open)
        context.setattr(ast_cache_module, "private_cache_dir", failing_policy)
        status = parser_cache_status(cache_dir)

    assert status.enabled is False
    assert status.disabled_reason is CacheDisabledReason.UNAVAILABLE
