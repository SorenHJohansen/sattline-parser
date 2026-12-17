"""Focused coverage tests for parser cache, source decoding, and provenance helpers.

Each test pins one defensive or platform-shaped path in the cache security,
compressed-source scanner, ``SourceDocument`` validation, parser cache helpers,
or ``PrivateDirectory`` path form.
"""

from __future__ import annotations

import ctypes
import os
import time
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest
from lark.tree import Meta

from sattline_parser import _cache_security, source_document, source_io
from sattline_parser._cache_security import _valid_handle_value, windows_directory_is_private
from sattline_parser.errors import SourceTooDeepError
from sattline_parser.preprocessing import compressed
from sattline_parser.preprocessing.compressed import (
    PreprocessError,
    _decode_compact,
    _decode_markers_in_run,
    _markers_outside_opaque_regions,
    is_compressed,
    preprocess_source,
)
from sattline_parser.project import _atomic
from sattline_parser.project._atomic import PrivateDirectory
from sattline_parser.source_document import GENERATED, SourceDocument

from .._typing_support import invalid_value

_HEADER_C = '"Syntax version 2.23, date: 2026-10-26-12:00:00.000 C"\n'


# ---------------------------------------------------------------------------
# ``_cache_security``
# ---------------------------------------------------------------------------


def test_windows_directory_and_ancestor_checks_fail_closed_when_the_descriptor_read_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(path: Path, *, require_owner: bool = True) -> bool:
        del path, require_owner
        raise RuntimeError("descriptor read failed")

    monkeypatch.setattr(_cache_security, "_windows_security_descriptor_is_private", _raise)

    assert windows_directory_is_private(tmp_path) is False
    assert _cache_security.windows_ancestor_is_private(tmp_path) is False


@pytest.mark.parametrize(
    ("handle", "expected"),
    [
        (None, None),
        (ctypes.c_void_p(), None),
        (ctypes.c_void_p(0), None),
        (ctypes.c_void_p(-1), None),
        (ctypes.c_void_p(42), 42),
        (0, None),
        (42, 42),
        ("not-a-handle", None),
    ],
)
def test_valid_handle_value_rejects_null_and_invalid_handles(handle: object, expected: int | None) -> None:
    assert _valid_handle_value(handle) is expected


# ---------------------------------------------------------------------------
# ``preprocessing.compressed``
# ---------------------------------------------------------------------------


def test_lazy_scanner_tokens_supports_len_and_membership() -> None:
    tokens = compressed.SCANNER_TOKENS

    assert len(tokens) > 0
    assert "#70" in tokens
    assert "#not-a-marker" not in tokens


def test_markers_outside_opaque_regions_skips_strings_and_comments() -> None:
    text = "#71 \"x #84\" (* #85 *) '#86' #72"

    assert _markers_outside_opaque_regions(text) == ["#71", "#72"]


def test_weak_marker_rule_masks_strings_before_scanning_structure_keywords() -> None:
    source = " ".join(["#01"] * 10) + ' "literal" MODULEDEFINITION ' + "x" * 3000

    assert is_compressed(source) is False


def test_is_compressed_treats_a_rare_marker_as_plain_text() -> None:
    assert is_compressed("#71 " + "x" * 1000) is False


def test_decode_markers_in_run_handles_empty_and_unknown_runs() -> None:
    parts: list[str] = []
    char_map: list[int] = []
    _decode_markers_in_run("abc", 1, 1, {}, parts, char_map)
    assert parts == []
    assert char_map == []

    mapping = {"#00": "OK"}
    _decode_markers_in_run("A#00", 0, 4, mapping, parts, char_map)
    assert parts == ["AOK"]
    assert char_map == [0, GENERATED, GENERATED]

    with pytest.raises(PreprocessError, match="Unknown compressed marker '#00' at character offset 0"):
        _decode_markers_in_run("#00", 0, 3, {}, [], [])


def test_decode_compact_accepts_a_zero_width_region() -> None:
    decoded, compact = _decode_compact("abc", {}, [("S", 0, 0, True)])

    assert decoded == "abc"
    assert list(compact) == [0, 1, 2]


def test_a_decode_map_length_mismatch_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def _drop_replacement(*args: object) -> list[int]:
        del args
        return []

    monkeypatch.setattr(compressed, "_align_replacement", _drop_replacement)

    with pytest.raises(PreprocessError, match="internal error: decoded text / map length mismatch"):
        preprocess_source(_HEADER_C + "#71\n")


def test_preprocess_source_returns_identity_when_no_marker_changes_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compressed, "SCANNER_TOKENS", {"#00": "#00"})
    source = _HEADER_C + "#00\n"

    document = preprocess_source(source)

    assert document.is_identity()
    assert document.normalized_text == source
    assert document.original_text == source


# ---------------------------------------------------------------------------
# ``source_document``
# ---------------------------------------------------------------------------


def test_from_compact_rejects_an_out_of_range_offset() -> None:
    with pytest.raises(ValueError, match="outside original_text"):
        SourceDocument.from_compact("abc", "ab", array("q", [0, 3]))
    with pytest.raises(ValueError, match="outside original_text"):
        SourceDocument.from_compact("abc", "a", array("q", [-2]))


def test_from_compact_rejects_a_non_increasing_map() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        SourceDocument.from_compact("abc", "ab", array("q", [2, 2]))


def test_from_compact_rejects_a_map_with_the_wrong_length() -> None:
    with pytest.raises(ValueError, match="char_map length must match normalized_text length"):
        SourceDocument.from_compact("abc", "ab", array("q", [0]))


def test_identity_anchor_index_is_empty() -> None:
    indices, values = SourceDocument.identity("abc")._anchor_pairs()

    assert list(indices) == []
    assert list(values) == []


def test_mapped_position_rejects_a_negative_offset() -> None:
    empty = array("q")

    assert source_document._mapped_position(empty, empty, empty, -1) is None


def test_identity_remap_accepts_a_zero_width_span() -> None:
    document = SourceDocument.identity("abc")
    meta = Meta()
    meta.start_pos = 5
    meta.end_pos = 5
    meta.line = 1
    meta.column = 1

    assert document.remap_span(meta)
    assert (meta.start_pos, meta.end_pos) == (3, 3)
    assert (meta.line, meta.column) == (1, 4)


# ---------------------------------------------------------------------------
# ``source_io``
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
def test_ancestor_chain_refuses_a_path_that_cannot_resolve(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def _fail(self: Path) -> Path:
        del self
        raise error_type("cannot resolve")

    monkeypatch.setattr(Path, "resolve", _fail)

    assert not source_io._ancestor_chain_is_private(Path("/tmp/cache"))


@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
def test_private_cache_dir_refuses_a_path_that_cannot_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    def _fail(self: Path) -> Path:
        del self
        raise error_type("cannot resolve")

    monkeypatch.setattr(Path, "resolve", _fail)

    assert source_io.private_cache_dir(tmp_path / "missing-cache") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner check")
def test_private_cache_dir_refuses_without_a_platform_owner_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _private(_path: Path) -> bool:
        return True

    monkeypatch.setattr(source_io, "_ancestor_chain_is_private", _private)
    monkeypatch.setattr(source_io, "_getuid", None)

    assert source_io.private_cache_dir(tmp_path / "cache") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX owner check")
def test_private_cache_dir_refuses_a_leaf_owned_by_another_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _private(_path: Path) -> bool:
        return True

    def _other_uid() -> int:
        return -1

    monkeypatch.setattr(source_io, "_ancestor_chain_is_private", _private)
    monkeypatch.setattr(source_io, "_getuid", _other_uid)

    assert source_io.private_cache_dir(tmp_path / "cache") is None


def test_parser_kernel_fingerprint_skips_an_unreadable_kernel_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_io._parser_kernel_fingerprint.cache_clear()
    try:
        monkeypatch.setattr(source_io, "_PARSER_KERNEL_FILES", (tmp_path / "missing.py",))
        digest = source_io._parser_kernel_fingerprint()
    finally:
        source_io._parser_kernel_fingerprint.cache_clear()

    assert len(digest) == 64


def test_prune_staging_files_tolerates_an_unlink_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = tmp_path / "stale.tmp"
    stale.write_bytes(b"partial")
    old = time.time() - 7200
    os.utime(stale, (old, old))

    def _deny_unlink(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise OSError("denied")

    monkeypatch.setattr(source_io.os, "unlink", _deny_unlink)

    source_io._prune_lark_staging_files(tmp_path)

    assert stale.exists()


def test_warm_lark_lexers_ignores_missing_lexer_and_optional_attributes() -> None:
    source_io._warm_lark_lexers(invalid_value(SimpleNamespace(parser=SimpleNamespace(lexer=None))))

    calls: list[int] = []

    class _Basic:
        @property
        def scanner(self) -> object:
            calls.append(id(self))
            return object()

    root = _Basic()
    lexer = SimpleNamespace(lexers=None, root_lexer=root)
    parser = SimpleNamespace(parser=SimpleNamespace(lexer=lexer))

    source_io._warm_lark_lexers(invalid_value(parser))

    assert calls == [id(root)]


def test_warm_default_parser_ignores_a_parser_creation_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail() -> object:
        raise RuntimeError("cannot build parser")

    monkeypatch.setattr(source_io, "_default_parser", _fail)

    source_io.warm_default_parser()


def test_reject_too_deep_structure_logs_when_failures_are_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[dict[str, object]] = []

    def _capture(**kwargs: object) -> None:
        logged.append(kwargs)

    monkeypatch.setattr(source_io, "_log_parser_failure", _capture)
    deep: object = None
    for _ in range(source_io.MAX_SOURCE_DEPTH + 2):
        deep = [deep]

    with pytest.raises(SourceTooDeepError):
        source_io._reject_too_deep_structure(
            invalid_value(deep),
            src="x",
            source_path=None,
            log_failures=True,
        )

    assert [entry["stage"] for entry in logged] == ["depth"]


# ---------------------------------------------------------------------------
# ``project._atomic`` path form
# ---------------------------------------------------------------------------


def _missing_windows_handle(_path: Path) -> int | None:
    del _path
    return None


def test_windows_open_refuses_when_the_directory_handle_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_atomic, "_USES_DIRECTORY_DESCRIPTOR", False)
    monkeypatch.setattr(_atomic, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(_atomic, "open_windows_directory_handle", _missing_windows_handle)

    assert PrivateDirectory.open(tmp_path, create=True) is None


def test_windows_open_keeps_the_opened_handle_and_closes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_atomic, "_USES_DIRECTORY_DESCRIPTOR", False)
    monkeypatch.setattr(_atomic, "os", SimpleNamespace(name="nt"))
    seen: list[int] = []

    def _open(_path: Path) -> int:
        return 99

    def _close(handle: int) -> None:
        seen.append(handle)

    monkeypatch.setattr(_atomic, "open_windows_directory_handle", _open)
    monkeypatch.setattr(_atomic, "close_windows_handle", _close)

    handle = PrivateDirectory.open(tmp_path, create=True)

    assert handle is not None
    assert handle._win_handle == 99
    handle.close()
    assert seen == [99]


def test_path_mode_revalidate_refuses_a_handle_that_lost_its_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = tmp_path.lstat()
    seen: list[int] = []
    closed: list[int] = []

    def _not_private(handle: int) -> bool:
        seen.append(handle)
        return False

    monkeypatch.setattr(_atomic, "windows_handle_is_private", _not_private)
    # The synthetic handle must never reach the real Win32 CloseHandle.
    monkeypatch.setattr(_atomic, "close_windows_handle", closed.append)
    handle = PrivateDirectory(
        tmp_path,
        descriptor=None,
        identity=(info.st_dev, info.st_ino),
        owner=info.st_uid,
        win_handle=7,
    )

    try:
        assert not handle.revalidate()
    finally:
        handle.close()
    assert seen == [7]
    assert closed == [7]
