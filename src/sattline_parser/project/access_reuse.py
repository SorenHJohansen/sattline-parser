"""Session-layer consumer and opportunistic save for the persistent access cache.

This module wires the signed project-level store of
:mod:`sattline_parser.project.access_cache` into the query session layer. It
contains no store machinery of its own: the gate listing comes from
:mod:`sattline_parser.project.access_gate`, the record codec from
:mod:`sattline_parser.project.access_records`, and the signed envelope from
:mod:`sattline_parser.project.access_cache`. Every input that is missing,
stale, corrupt, unproven, or version-mismatched is a miss or a bypass, never
a warm hit.

:func:`consume_access_cache` is the consumer. Given a project, its
already-materialized :class:`~sattline_parser.project.index.ProjectIndex`,
and an :class:`~sattline_parser.project.access_cache.AccessCache` handle, it
computes the gate listing (``None`` means bypass: the store is never
touched), calls ``store.load(listing)``, and on a hit maps every payload
canonical unit key through ``index.internal_unit_key`` and attaches the rows
through ``index.attach_unit_accesses``. The attach phase is all-or-nothing:
:func:`_plan_attaches` validates every canonical key and every row owner
against the exact guards ``attach_unit_accesses`` applies, so a candidate
that would fail any attach is rejected before anything is attached, and a
candidate that passes attaches completely. Any exception in proof
computation or in the attach phase means bypass or rejection, never a
partial warm state. On a miss the consumer derives nothing; index laziness
is preserved absolutely.

:func:`save_access_record_if_complete` is the opportunistic save. It runs
after index families derive and saves only when
``index.materialized_unit_accesses`` covers every loaded unit, mapping
internal keys back to canonical keys through the project registry and
``index.internal_unit_key`` and building the
:class:`~sattline_parser.project.access_records.AccessRecord` under the
record codec's exact key-set rule. It never derives anything to complete the
set: if some unit never derives, no save happens.

Handle lifetime follows the load-session discipline. An injected handle is
borrowed and stays open; the ``cache_dir`` entry points
(:func:`consume_with_owned_cache` and :func:`save_with_owned_cache`)
construct an owned handle, use it, and close it before returning, so a
session that was given a directory never leaks a descriptor. No handle is
stored on ``SattLineProject`` and no module-level handle registry exists.
:class:`AccessReuseTracker` accumulates the per-session counters behind the
frozen :class:`AccessReuseStats` snapshot, including the delta of the
index's genuine access derivation counter since the session opened, so a
test can prove a warm hit derived nothing.

Residual risk, recorded honestly: a project built by ``combine`` can merge
recorded source snapshots from two different loads. When both loads recorded
a graphics companion beside the same body, the gate computor already fails
closed on the ambiguous fold-matched pairing. But when the two loads read
different companion content at the same path and the merge keeps one
snapshot beside a graphics model parsed from the other load's bytes, the
listing records a companion SHA-256 that the loaded model was not derived
from, and no post-load check can detect the mis-attribution, because the
companion content proof exists only as a recorded snapshot and the loaded
graphics model cannot be re-hashed post-load. The same hole exists for body
snapshots: ``combine`` keeps the earliest program per identity but merges
snapshots setdefault-by-path, so a combined unit's AST can be parsed from one
load's bytes while the listing records another load's body SHA-256 at the
same path. The gate's ambiguity check, the exact listing equality, and the
signed envelope bound the exposure; they do not eliminate it. Selective
revalidation at the pre-index boundary is the planned remedy and remains
deferred.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from .access_cache import AccessCache
from .access_gate import AccessGateListing, compute_access_gate_listing
from .access_records import AccessRecord
from .introspection import ReferenceOrigin

if TYPE_CHECKING:
    from pathlib import Path

    from .index import ProjectIndex
    from .introspection import ResolvedAccess
    from .project import SattLineProject

__all__ = [
    "AccessConsumeOutcome",
    "AccessReuseStats",
    "AccessReuseTracker",
    "consume_access_cache",
    "consume_with_owned_cache",
    "probe_gate_listing",
    "save_access_record_if_complete",
    "save_with_owned_cache",
]

#: The exception types a proof computation, plan build, or attach can raise.
#: Everything within them is a bypass, a miss, or a rejected candidate,
#: never a partial warm state and never a session failure.
_REUSE_FAILURE_EXCEPTIONS: Final = (OSError, ValueError, TypeError, RuntimeError, KeyError)


# ---------------------------------------------------------------------------
# Result and stats types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessConsumeOutcome:
    """The result of one consumer run against one cache handle.

    ``status`` is ``"bypass"`` when the gate listing cannot be computed (the
    project fails closed and the store is never touched), ``"miss"`` when the
    store held no servable record, ``"rejected"`` when the store returned a
    record the index refused (nothing attached), and ``"hit"`` when every
    payload unit attached. ``attached_units`` counts the units attached on a
    hit and is zero otherwise.
    """

    status: Literal["bypass", "miss", "rejected", "hit"]
    attached_units: int = 0


@dataclass(frozen=True, slots=True)
class AccessReuseStats:
    """A frozen snapshot of one session's resolved-access reuse counters.

    ``derivations`` is the delta of the index's genuine per-unit access
    derivation counter since the session opened, so a warm hit that attached
    every unit and derived nothing reads as zero.
    """

    hits: int = 0
    misses: int = 0
    saves: int = 0
    attached_units: int = 0
    rejected_candidates: int = 0
    derivations: int = 0


class AccessReuseTracker:
    """The mutable per-session accumulator behind :class:`AccessReuseStats`.

    The derivation baseline is captured when the session opens, before the
    consumer runs; the consumer itself never derives, so the baseline equals
    the post-consumer count and the delta measures only what the session's
    own queries derived.
    """

    def __init__(self, index: ProjectIndex) -> None:
        self._index = index
        self._derivation_baseline = index.access_derivations
        self._hits = 0
        self._misses = 0
        self._saves = 0
        self._attached_units = 0
        self._rejected_candidates = 0

    def record_consume(self, outcome: AccessConsumeOutcome) -> None:
        """Fold one consumer outcome into the counters."""
        if outcome.status == "hit":
            self._hits += 1
            self._attached_units += outcome.attached_units
        elif outcome.status == "miss":
            self._misses += 1
        elif outcome.status == "rejected":
            self._rejected_candidates += 1

    def record_save(self, saved: bool) -> None:
        """Count one opportunistic save attempt that stored a record."""
        if saved:
            self._saves += 1

    def stats(self) -> AccessReuseStats:
        """A frozen snapshot of every counter at call time."""
        return AccessReuseStats(
            hits=self._hits,
            misses=self._misses,
            saves=self._saves,
            attached_units=self._attached_units,
            rejected_candidates=self._rejected_candidates,
            derivations=self._index.access_derivations - self._derivation_baseline,
        )


# ---------------------------------------------------------------------------
# Gate listing proof
# ---------------------------------------------------------------------------


def probe_gate_listing(project: SattLineProject) -> AccessGateListing | None:
    """The current gate listing, or ``None`` when proof computation fails closed."""
    try:
        return compute_access_gate_listing(project)
    except _REUSE_FAILURE_EXCEPTIONS:
        return None


# ---------------------------------------------------------------------------
# Consumer
# ---------------------------------------------------------------------------


def _plan_attaches(
    index: ProjectIndex,
    record: AccessRecord,
) -> dict[str, tuple[ResolvedAccess, ...]] | None:
    """Map every payload key and validate every row, or return ``None``.

    Canonical keys map through :meth:`~sattline_parser.project.index.ProjectIndex.internal_unit_key`
    and must designate distinct loaded units. Every row is then cross-checked
    against the listing entry for its unit: the program spelling must match,
    and the source, file, and library metadata must equal the listed ownership
    triple for ``SOURCE`` rows or the listed graphics origin triple for
    ``GRAPHICS`` rows, mirroring exactly how :meth:`ProjectIndex._make_reference`
    stamps rows. An internally inconsistent but signature-valid payload is
    rejected here rather than served. Owner and loaded-unit guards live in
    :meth:`~sattline_parser.project.index.ProjectIndex.attach_unit_accesses_many`,
    which applies the whole plan all-or-nothing, so this plan carries no
    hand-copied attach guards that could drift.
    """
    entries = {entry.unit_key: entry for entry in record.listing.units}
    programs = index.programs_by_unit()
    plan: dict[str, tuple[ResolvedAccess, ...]] = {}
    for canonical_key, rows in record.accesses.items():
        internal_key = index.internal_unit_key(canonical_key)
        if internal_key is None or internal_key in plan or internal_key not in programs:
            return None
        entry = entries.get(canonical_key)
        if entry is None:
            return None
        for access in rows:
            if access.program != entry.name:
                return None
            if access.origin is ReferenceOrigin.GRAPHICS:
                if (
                    not entry.graphics_loaded
                    or access.source != entry.graphics_source
                    or access.file != entry.graphics_file
                    or access.library != entry.graphics_library
                ):
                    return None
            elif access.source != entry.source_key or access.file != entry.file or access.library != entry.library:
                return None
        plan[internal_key] = rows
    return plan


def consume_access_cache(
    project: SattLineProject,
    index: ProjectIndex,
    cache: AccessCache,
    *,
    listing: AccessGateListing | None = None,
) -> AccessConsumeOutcome:
    """Consume one cached record into *index*, failing closed everywhere.

    The gate listing is computed first unless *listing* supplies the session's
    already-probed listing; ``None`` bypasses without touching the store. A
    store miss derives nothing. A store hit is attached all-or-nothing through
    :meth:`~sattline_parser.project.index.ProjectIndex.attach_unit_accesses_many`:
    any unmappable canonical key, any row whose metadata disagrees with the
    listing, or any attach refusal rejects the whole candidate with nothing
    attached. Any exception within the documented failure set in proof
    computation, the store read, or the attach phase means bypass, miss, or
    rejection, never a partial warm state.
    """
    if listing is None:
        listing = probe_gate_listing(project)
    if listing is None:
        return AccessConsumeOutcome(status="bypass")
    try:
        record = cache.load(listing)
    except _REUSE_FAILURE_EXCEPTIONS:
        return AccessConsumeOutcome(status="miss")
    if record is None:
        return AccessConsumeOutcome(status="miss")
    try:
        plan = _plan_attaches(index, record)
        if plan is None:
            return AccessConsumeOutcome(status="rejected")
        if not plan:
            return AccessConsumeOutcome(status="hit", attached_units=0)
        if not index.attach_unit_accesses_many(plan):
            return AccessConsumeOutcome(status="rejected")
    except _REUSE_FAILURE_EXCEPTIONS:
        return AccessConsumeOutcome(status="rejected")
    return AccessConsumeOutcome(status="hit", attached_units=len(plan))


def consume_with_owned_cache(
    project: SattLineProject,
    index: ProjectIndex,
    cache_dir: Path,
    *,
    listing: AccessGateListing | None = None,
) -> AccessConsumeOutcome:
    """Run the consumer through an owned handle on *cache_dir*, then close it.

    The gate listing is probed before the handle is constructed unless
    *listing* supplies it, so a bypass project touches nothing: no directory,
    key, or descriptor is created.
    """
    if listing is None:
        listing = probe_gate_listing(project)
    if listing is None:
        return AccessConsumeOutcome(status="bypass")
    cache = AccessCache(cache_dir)
    try:
        return consume_access_cache(project, index, cache, listing=listing)
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# Opportunistic save
# ---------------------------------------------------------------------------


def _build_record(listing: AccessGateListing, index: ProjectIndex) -> AccessRecord | None:
    """Build the record for the current materialized state, or ``None``.

    Every loaded unit must already have a materialized tuple; nothing is
    derived to complete the set. Internal keys map back to canonical keys
    through the project registry and ``index.internal_unit_key``, and the
    record codec's exact key-set rule is enforced by the
    :class:`AccessRecord` constructor, whose ``ValueError`` fails closed.
    """
    programs = index.programs_by_unit()
    materialized = index.materialized_unit_accesses
    if set(materialized) != set(programs):
        return None
    accesses: dict[str, tuple[ResolvedAccess, ...]] = {}
    for internal_key, rows in materialized.items():
        canonical_key = programs[internal_key].identity.key
        if index.internal_unit_key(canonical_key) != internal_key:
            # A canonical key shared by several loaded units cannot designate
            # one of them, so the key-keyed payload cannot represent this
            # state and the save fails closed.
            return None
        accesses[canonical_key] = rows
    try:
        return AccessRecord(listing=listing, accesses=accesses)
    except ValueError:
        return None


def save_access_record_if_complete(
    project: SattLineProject,
    index: ProjectIndex,
    cache: AccessCache,
    *,
    listing: AccessGateListing | None = None,
) -> bool:
    """Save one record when every loaded unit's accesses are materialized.

    Never derives anything: when some loaded unit has no materialized tuple
    the save is skipped, preserving index laziness absolutely. *listing*
    supplies the session's already-probed listing when available. Returns
    whether a record was stored; store failures within the documented
    exception set read as ``False``.
    """
    if listing is None:
        listing = probe_gate_listing(project)
    if listing is None:
        return False
    record = _build_record(listing, index)
    if record is None:
        return False
    try:
        return cache.save(listing, record)
    except _REUSE_FAILURE_EXCEPTIONS:
        return False


def save_with_owned_cache(
    project: SattLineProject,
    index: ProjectIndex,
    cache_dir: Path,
    *,
    listing: AccessGateListing | None = None,
) -> bool:
    """Run the opportunistic save through an owned handle, then close it.

    The gate listing is probed before the handle is constructed unless
    *listing* supplies it, so a bypass project touches nothing: no directory,
    key, or descriptor is created.
    """
    if listing is None:
        listing = probe_gate_listing(project)
    if listing is None:
        return False
    cache = AccessCache(cache_dir)
    try:
        return save_access_record_if_complete(project, index, cache, listing=listing)
    finally:
        cache.close()
