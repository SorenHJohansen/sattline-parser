"""Coverage tests for defensive seams in unit_records, discovery, and load_session.

The strict decode in ``unit_records.py`` pre-validates every key and value
before each model constructor runs, and those pre-checks mirror the model
validation exactly, so the ``except ValueError`` wrappers around the
``UnitInputProofEntry`` and ``UnitInputProof`` constructors and the per-key
``_required`` gate cannot be reached by any payload through the public
``decode_unit_record`` entry point. These tests exercise those defensive
raises directly, with the model classes replaced by refusing factories, and
prove the wrapper re-raises them as :class:`JsonShapeError`. The remaining
tests cover the denied-stat branch of ``validate_roots`` in ``discovery.py``
and the fail-closed semantic-cache construction branch of
``ProjectLoadSession`` in ``load_session.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sattline_parser._json_types import JsonShapeError
from sattline_parser.project import LoadMode, ProjectLoadError, ProjectLoadSession
from sattline_parser.project import load_session as load_session_module
from sattline_parser.project import unit_records as unit_records_module
from sattline_parser.project.discovery import validate_roots
from sattline_parser.project.semantic_cache import UnitSemanticCache
from sattline_parser.project.snapshot_keys import UnitInputProof, UnitInputProofEntry
from sattline_parser.project.unit_records import (
    _decode_input_proof,
    _decode_input_proof_entry,
    _required,
    decode_unit_record,
)

from .test_load_session import _load, _write_tree
from .test_unit_records import _encode_standard, _revision_payload


def test_required_rejects_a_missing_key() -> None:
    """The per-key gate refuses an absent key with a named JsonShapeError."""
    with pytest.raises(JsonShapeError, match="missing required key 'proof_digest'"):
        _required({}, "proof_digest", path="unit record.input_proof.entries[0]")


def test_input_proof_entry_wraps_a_model_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model ValueError during entry construction is re-raised as JsonShapeError."""

    def reject_entry(*, unit_key: str, proof_digest: str) -> UnitInputProofEntry:
        del unit_key, proof_digest
        raise ValueError("entry model refused the payload")

    monkeypatch.setattr(unit_records_module, "UnitInputProofEntry", reject_entry)
    with pytest.raises(JsonShapeError, match="entry model refused the payload"):
        _decode_input_proof_entry(
            {"unit_key": "Main", "proof_digest": "0" * 64},
            path="unit record.input_proof.entries[0]",
        )


def test_input_proof_wraps_a_model_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model ValueError during proof construction is re-raised as JsonShapeError."""

    def reject_proof(*, entries: tuple[UnitInputProofEntry, ...], schema_version: int) -> UnitInputProof:
        del entries, schema_version
        raise ValueError("proof model refused the payload")

    monkeypatch.setattr(unit_records_module, "UnitInputProof", reject_proof)
    with pytest.raises(JsonShapeError, match="proof model refused the payload"):
        _decode_input_proof(
            {"entries": [{"unit_key": "Main", "proof_digest": "0" * 64}], "schema_version": 1},
            path="unit record.input_proof",
        )


def test_decode_rejects_a_non_positive_end_column() -> None:
    """A revision end_column below 1 is refused even when end_line is valid."""
    payload = _encode_standard()
    _revision_payload(payload)["end_column"] = 0
    with pytest.raises(JsonShapeError, match="end_column: must be a positive integer or null"):
        decode_unit_record(payload)


def test_validate_roots_reports_a_root_whose_stat_is_denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A denied ancestor surfaces as a ProjectLoadError naming the root."""
    root = tmp_path / "denied"
    root.mkdir()
    resolved_root = root.resolve()
    original_is_dir = Path.is_dir

    def denied_is_dir(self: Path) -> bool:
        if self == resolved_root:
            raise PermissionError(13, "Permission denied", str(self))
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", denied_is_dir)
    with pytest.raises(ProjectLoadError, match="root is not a readable directory") as excinfo:
        validate_roots([root])
    assert excinfo.value.program == root.name


def test_semantic_cache_refusal_disables_the_session_handle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A semantic-cache OSError fails closed without failing the project load."""
    root = tmp_path / "Lib"
    root.mkdir()
    _write_tree(root)
    cache_dir = tmp_path / "cache"

    def reject_semantic(_path: Path) -> UnitSemanticCache:
        del _path
        raise OSError("semantic cache unavailable")

    monkeypatch.setattr(load_session_module, "UnitSemanticCache", reject_semantic)
    session = ProjectLoadSession([root], LoadMode.DRAFT, cache_dir=cache_dir)
    try:
        assert session.semantic_cache is None
        assert session.owns_semantic_cache is False
        assert session.ast_cache is not None
        project = _load(root, session=session)
        assert set(project.programs()) == {"lib", "main"}
    finally:
        session.close()
