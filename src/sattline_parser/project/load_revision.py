"""Consumer-facing incremental loader revision and reuse reporting.

This module defines the lightweight API surface a later analysis layer
consumes to decide what it can reuse from one project load to the next. It
derives everything from data the load already records: source snapshots,
executor outcomes, and load counters. It never builds a ``ProjectIndex``,
never persists live objects, and never reads the filesystem after the load
completes.

The project snapshot revision token (:class:`ProjectLoadRevision`) is a
stable, deterministic digest over the canonical folded language identity and
the exact source SHA-256 of every loaded unit. Filesystem paths, Python
object IDs, display spellings, and stat metadata never enter the digest, so
the same project state produces the same token in any process on any machine.

The reuse report (:class:`LoadReuseReport`) classifies each unit by how its
body reached the loaded registry (:class:`UnitReuseKind`), surfaces the
load's cache activity counters, and flags any unit that fell back to a full
load because its proof was unprovable, its cache record was corrupt or
version-mismatched, or the topology changed.

Closure-wide families (storage expansion, instance scopes, parameter
bindings, instantiation graphs) are explicitly out of scope here; they are
deferred to a separate go/no-go track. The lite revision token covers unit
body source content only; sidecar-only edits, companion content changes, and
dependency-topology changes surface through the reuse counters and fallback
flags rather than through the token digest.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import Final

from .snapshot_keys import SnapshotProofState

__all__ = [
    "LOAD_REVISION_SCHEMA_VERSION",
    "LoadReuseReport",
    "ProjectLoadRevision",
    "UnitReuseEntry",
    "UnitReuseKind",
    "compute_project_load_revision",
]

LOAD_REVISION_SCHEMA_VERSION: Final = 1

_DOMAIN_PREFIX: Final = b"sattline-parser:project-load-revision\x00"
_HEX_DIGITS: Final = frozenset("0123456789abcdef")


class UnitReuseKind(StrEnum):
    """How one unit's body reached the loaded registry."""

    AST_CACHE = "ast-cache"
    FRAGMENT_CACHE = "fragment-cache"
    FRESH_PARSE = "fresh-parse"


def _digest_text(value: str, field: str) -> str:
    if len(value) != 64 or any(character not in _HEX_DIGITS for character in value):
        raise ValueError(f"{field} must be a lowercase SHA-256 hexadecimal digest")
    return value


def _required_text(value: str, field: str) -> str:
    if not value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


@dataclass(frozen=True, slots=True)
class ProjectLoadRevision:
    """Stable deterministic token for one loaded project snapshot.

    The digest aggregates the canonical folded language identity and exact
    source SHA-256 of every loaded unit, sorted by unit key, plus the proof
    state and schema version. It is stable across processes and changes when
    any unit's body source content changes or a unit is added or removed.
    """

    digest: str
    proof_state: SnapshotProofState
    unit_count: int
    schema_version: int = LOAD_REVISION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "digest", _digest_text(self.digest, "revision digest"))
        object.__setattr__(self, "proof_state", SnapshotProofState(self.proof_state))
        if isinstance(self.unit_count, bool) or self.unit_count < 0:
            raise ValueError("unit_count must be a non-negative integer")
        if isinstance(self.schema_version, bool) or not 0 < self.schema_version <= 0xFFFFFFFF:
            raise ValueError("schema_version must be an integer between 1 and 2^32-1")


@dataclass(frozen=True, slots=True)
class UnitReuseEntry:
    """How one unit's body reached the loaded registry in this load."""

    unit_key: str
    view_key: str
    reuse_kind: UnitReuseKind

    def __post_init__(self) -> None:
        object.__setattr__(self, "unit_key", _required_text(self.unit_key, "unit_key"))
        object.__setattr__(self, "view_key", _required_text(self.view_key, "view_key"))
        object.__setattr__(self, "reuse_kind", UnitReuseKind(self.reuse_kind))


@dataclass(frozen=True, slots=True)
class LoadReuseReport:
    """Consumer-facing summary of one load's reuse activity.

    ``units_reused`` lists the view keys of units served from a cache (AST or
    fragment); ``units_fresh`` lists the view keys of units parsed fresh from
    source. ``unit_reuse`` carries the per-unit classification. The cache
    counters mirror the same-named fields on ``LoadStats``. ``full_load_fallback``
    is ``True`` when any unit fell back to a full load because its proof was
    unprovable, its cache record was corrupt or version-mismatched, or the
    topology changed; ``fallback_units`` names those units.
    """

    revision: ProjectLoadRevision | None
    units_reused: tuple[str, ...]
    units_fresh: tuple[str, ...]
    unit_reuse: tuple[UnitReuseEntry, ...]
    full_load_fallback: bool
    fallback_units: tuple[str, ...]
    ast_hits: int
    ast_misses: int
    semantic_hits: int
    semantic_misses: int
    semantic_saves: int
    semantic_corrupt_records: int
    semantic_version_mismatches: int
    semantic_stale_candidates: int


def compute_project_load_revision(
    unit_proofs: tuple[tuple[str, str], ...],
    proof_state: SnapshotProofState,
    *,
    schema_version: int = LOAD_REVISION_SCHEMA_VERSION,
) -> ProjectLoadRevision:
    """Compute the stable revision token from per-unit identity and source proofs.

    *unit_proofs* carries one ``(unit_key, source_sha256)`` pair per loaded
    unit. The pairs are sorted by unit key before hashing, so input order does
    not affect the digest. *proof_state* is recorded in the token and joins
    the digest; callers select ``PROVEN`` only when every unit has an exact
    source proof.
    """
    if isinstance(schema_version, bool) or not 0 < schema_version <= 0xFFFFFFFF:
        raise ValueError("schema_version must be an integer between 1 and 2^32-1")
    state = SnapshotProofState(proof_state)
    sorted_proofs = sorted(
        (
            (_required_text(unit_key, "unit_key"), _digest_text(source_sha256, "source_sha256"))
            for unit_key, source_sha256 in unit_proofs
        ),
        key=lambda item: item[0],
    )
    payload = {
        "units": [[unit_key, source_sha256] for unit_key, source_sha256 in sorted_proofs],
        "proof_state": state.value,
        "schema_version": schema_version,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    digest = sha256()
    digest.update(_DOMAIN_PREFIX)
    digest.update(schema_version.to_bytes(4, "big"))
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)
    return ProjectLoadRevision(
        digest=digest.hexdigest(),
        proof_state=state,
        unit_count=len(sorted_proofs),
        schema_version=schema_version,
    )
