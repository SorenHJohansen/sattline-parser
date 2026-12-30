"""Loader-side pre-ProjectIndex declaration revision inventory reuse.

This module is the Phase 3C consumer of version 3 records through the
semantic cache: it runs inside :meth:`ProjectLoader.resolve` and :meth:`ProjectLoader.resolve_many`
after assembly and the registry post-order assertion, before validation, and
reuses a cached :class:`~sattline_parser.revisions.DeclarationRevisionInventory`
when the current load proofs match the proofs a stored record was built from.
It never builds a ``ProjectIndex``: the inventory is derived from the
assembled AST and the exact source bytes alone, so a warm hit attaches the
stored inventory with no source re-read and no derivation, and a cold miss
derives and saves without any index construction.

The core entry point is
:func:`reuse_declaration_revisions_by_plan`, which returns inventories keyed
by plan key. The registry composition proofs still need the actual union
:meth:`~ProjectLoader._name_registry` view, so the caller supplies
``view_of_plan`` even though the results are plan-keyed; target-local view
keys can differ from the union view for shared-casefold groups, and only the
plan key is stable across both. :func:`reuse_declaration_revisions` is the
view-keyed wrapper for full single-target resolve: it calls the by-plan core
and re-keys the results through the supplied ``view_of_plan``.

For every planned unit the consumer builds the cheap pre-index
:class:`~sattline_parser.project.snapshot_keys.UnitLoadProofKey` from the
canonical :class:`~sattline_parser.project.identity.UnitIdentity`, the
executor outcome's exact source snapshot, the plan sidecar, the planner's
lookup dependencies as canonical edges and lookup order, the assembler's
per-role companion presence and content proofs, the load mode and strict and
companion flags, the full
:func:`~sattline_parser.project.ownership.unit_revision_context` plus its
:func:`~sattline_parser.project.snapshot_keys.compute_revision_context_proof`,
and the
:func:`~sattline_parser.project.snapshot_keys.compute_registry_composition_proof`
over the full loaded registry view. It then computes the transitive-closure
:class:`~sattline_parser.project.snapshot_keys.UnitInputProof` so a change in
any dependency invalidates every dependent record coarsely.

A ``None`` or disabled cache handle returns immediately without proof work or
counter changes. A proof construction failure skips the affected unit
fail-closed: a loaded companion present without a content snapshot, a content
proof without its load flag, a missing executor snapshot, or an inconsistency
in the registry view all bypass semantic work for that unit without failing
the project load. In a batch resolve, a plan whose assembly failed is absent
from the registry, so its dependents are skipped fail-closed through the
incomplete-closure check.

On a cache hit the stored record's inventory is attached directly. On a miss
the consumer re-reads the source bytes, hashes them with
:func:`~sattline_parser.project.source_proof.source_snapshot`, requires SHA
equality with the executor outcome snapshot, decodes with
:func:`~sattline_parser.source_io.decode_source_bytes`, strips one leading
BOM character exactly as :func:`~sattline_parser.source_io.parse_source_text`
does, derives the inventory from the assembled AST and the exact context,
saves with ``analysis_key_digest=None``, and attaches the derived inventory
even when the save returns ``False``. Any read, hash, decode, or derivation
failure skips semantic work for that unit without failing the project load.
The miss re-read increments the shared
:class:`~sattline_parser.project.load_stats.LoadStatsTracker` ``bytes_read``
and ``bytes_hashed`` counters.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType

from sattline_parser.errors import PARSE_FAILURES
from sattline_parser.revisions import (
    DeclarationRevisionInventory,
    RevisionUnitContext,
    declaration_revisions,
)
from sattline_parser.source_io import decode_source_bytes

from .assembler import ProjectAssembler
from .executor import ParseOutcome
from .identity import UnitIdentity
from .load_stats import LoadStatsTracker
from .models import LoadMode, SattLineProgram
from .ownership import unit_revision_context
from .plan import Plan
from .planner import ProjectPlanner
from .semantic_cache import UnitSemanticCache
from .snapshot_keys import (
    DependencyEdgeSignature,
    LoadedUnitView,
    LoadProofMode,
    UnitInputProof,
    UnitLoadProofKey,
    compute_companion_proof,
    compute_registry_composition_proof,
    compute_revision_context_proof,
    compute_unit_input_proof,
    compute_unit_load_proof_key,
)
from .source_proof import SourceSnapshot, source_snapshot

__all__ = ["reuse_declaration_revisions", "reuse_declaration_revisions_by_plan"]


def _transitive_closure(
    key: str,
    resolved_dependencies: Mapping[str, tuple[str, ...]],
) -> frozenset[str]:
    """Plan keys of *key* and every unit it reaches through resolved deps."""
    seen: set[str] = set()
    pending = [key]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        pending.extend(resolved_dependencies.get(current, ()))
    return frozenset(seen)


def _build_unit_proof(
    *,
    plan: Plan,
    unit_key: str,
    unit_key_of_plan: Mapping[str, str],
    loaded_views: Sequence[LoadedUnitView],
    outcomes: Mapping[str, ParseOutcome],
    planner: ProjectPlanner,
    assembler: ProjectAssembler,
    registry: Mapping[str, SattLineProgram],
    proof_mode: LoadProofMode,
    strict: bool,
    load_graphics: bool,
    load_distribution: bool,
) -> tuple[UnitLoadProofKey, RevisionUnitContext, SourceSnapshot]:
    """Build one plan's load proof key, full revision context, and source proof.

    Raises :class:`ValueError` when any proof input is missing or inconsistent,
    and :class:`KeyError` when a registry, outcome, or companion-fact lookup
    misses; the caller skips the unit fail-closed on either. A loaded companion
    that is present without a content snapshot, a content proof without its
    load flag, a missing executor source snapshot, or a registry view
    inconsistency all surface here from the proof constructors or lookups.
    """
    outcome = outcomes.get(plan.key)
    if outcome is None or outcome.snapshot is None:
        raise ValueError(f"plan {plan.key!r} has no executor source snapshot")
    source = outcome.snapshot
    program = registry[plan.key]

    # Resolved direct dependency edges and lookup order as canonical unit keys.
    edges: list[DependencyEdgeSignature] = []
    lookup_order: list[str] = []
    for ordinal, dependency_key in enumerate(planner.lookup_dependencies.get(plan.key, ())):
        dependency_unit_key = unit_key_of_plan.get(dependency_key)
        if dependency_unit_key is None:
            raise ValueError(f"dependency plan {dependency_key!r} has no canonical unit key")
        edges.append(
            DependencyEdgeSignature(
                source_unit_key=unit_key,
                target_unit_key=dependency_unit_key,
                lookup_ordinal=ordinal,
            )
        )
        lookup_order.append(dependency_unit_key)

    # Per-role companion presence and content proofs from the assembler's
    # recorded facts. Presence comes from the resolved companion path, not
    # from whether the parsed content is None.
    facts = assembler.companion_facts_for(plan.key)
    graphics = compute_companion_proof(facts.graphics_snapshot, present=facts.graphics_present)
    distribution = compute_companion_proof(facts.distribution_snapshot, present=facts.distribution_present)

    # The full revision context and its folded identity proof, from the shared
    # ownership helper so the consumer and the project-level revision facts
    # cannot drift apart.
    context = unit_revision_context(program)
    revision_context = compute_revision_context_proof(context)

    # The registry composition proof over the full loaded registry view.
    registry_proof = compute_registry_composition_proof(unit_key, loaded_views)

    proof_key = compute_unit_load_proof_key(
        unit_key,
        source,
        plan.artifact.dependency_declarations,
        edges,
        lookup_order,
        graphics=graphics,
        distribution=distribution,
        mode=proof_mode,
        revision_context=revision_context,
        registry=registry_proof,
        strict=strict,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
    )
    return proof_key, context, source


def _derive_on_miss(
    *,
    cache: UnitSemanticCache,
    proof_key: UnitLoadProofKey,
    source: SourceSnapshot,
    context: RevisionUnitContext,
    input_proof: UnitInputProof,
    program: SattLineProgram,
    stats: LoadStatsTracker,
) -> DeclarationRevisionInventory | None:
    """Re-read, verify, decode, derive, and save one unit's inventory.

    Returns ``None`` when any step fails; the unit simply gets no inventory
    and the project load continues. The derived inventory is returned even
    when the cache save refuses the write: the save is best effort and the
    derivation is the authoritative result for this load.
    """
    path = program.source_path
    if path is None:
        return None
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return None
    stats.bytes_read += len(raw_bytes)
    snapshot = source_snapshot(path, raw_bytes)
    if snapshot is None:
        return None
    stats.bytes_hashed += len(raw_bytes)
    if snapshot.sha256 != source.sha256:
        # The source changed between the executor's read and this re-read.
        return None
    try:
        text = decode_source_bytes(raw_bytes, source_path=path, log_failures=False)
    except PARSE_FAILURES:
        return None
    # parse_source_text strips one leading BOM character after decoding;
    # match it so derivation sees the same text the parser saw.
    text = text[1:] if text.startswith("\ufeff") else text
    try:
        inventory = declaration_revisions(program.code, text, context=context)
    except Exception:  # noqa: BLE001 - a derivation failure skips semantic work only
        return None
    cache.save(proof_key, snapshot, context, input_proof, None, inventory)
    return inventory


def reuse_declaration_revisions_by_plan(
    *,
    cache: UnitSemanticCache | None,
    plans: Sequence[Plan],
    outcomes: Mapping[str, ParseOutcome],
    planner: ProjectPlanner,
    assembler: ProjectAssembler,
    registry: Mapping[str, SattLineProgram],
    view_of_plan: Mapping[str, str],
    mode: LoadMode,
    strict: bool,
    load_graphics: bool,
    load_distribution: bool,
    stats: LoadStatsTracker,
) -> Mapping[str, DeclarationRevisionInventory]:
    """Reuse or derive declaration revision inventories, keyed by plan key.

    Returns an immutable mapping from plan key to the unit's
    :class:`~sattline_parser.revisions.DeclarationRevisionInventory`. The
    actual union *view_of_plan* is still required: the registry composition
    proofs hash the loaded-registry view, and target-local view keys can
    differ from the union view for shared-casefold groups, so only the plan
    key is a stable result key across both. A ``None`` or disabled *cache*
    returns an empty mapping immediately without proof work or counter
    changes. Units whose proof construction fails, whose transitive closure
    has an unproven member, or whose miss-path re-read, hash, decode, or
    derivation fails are skipped fail-closed; the project load itself never
    fails because of semantic reuse. Plans absent from *registry* (failed
    assembly in a batch resolve) are skipped, and their dependents are skipped
    through the incomplete-closure check.
    """
    if cache is None or not cache.enabled:
        return MappingProxyType({})

    proof_mode = LoadProofMode(mode.value)

    # Canonical unit key and registry view of every assembled plan.
    unit_key_of_plan: dict[str, str] = {}
    loaded_views: list[LoadedUnitView] = []
    for plan in plans:
        program = registry.get(plan.key)
        view_key = view_of_plan.get(plan.key)
        if program is None or view_key is None:
            continue
        unit_key = UnitIdentity.of(program.name).key
        unit_key_of_plan[plan.key] = unit_key
        loaded_views.append(LoadedUnitView(unit_key=unit_key, view_key=view_key))

    # Pass 1: build each plan's load proof key. A construction failure skips
    # that unit fail-closed; no semantic work happens for it. ValueError comes
    # from the proof constructors, KeyError from registry, outcome, or
    # companion-fact lookups that miss.
    proof_keys: dict[str, UnitLoadProofKey] = {}
    contexts: dict[str, RevisionUnitContext] = {}
    sources: dict[str, SourceSnapshot] = {}
    for plan in plans:
        unit_key = unit_key_of_plan.get(plan.key)
        if unit_key is None:
            continue
        try:
            proof_key, context, source = _build_unit_proof(
                plan=plan,
                unit_key=unit_key,
                unit_key_of_plan=unit_key_of_plan,
                loaded_views=loaded_views,
                outcomes=outcomes,
                planner=planner,
                assembler=assembler,
                registry=registry,
                proof_mode=proof_mode,
                strict=strict,
                load_graphics=load_graphics,
                load_distribution=load_distribution,
            )
        except (ValueError, KeyError):
            continue
        proof_keys[plan.key] = proof_key
        contexts[plan.key] = context
        sources[plan.key] = source

    # Pass 2: serve each proven unit from the cache or derive and save.
    inventories: dict[str, DeclarationRevisionInventory] = {}
    for plan in plans:
        proof_key = proof_keys.get(plan.key)
        if proof_key is None:
            continue
        program = registry.get(plan.key)
        context = contexts.get(plan.key)
        source = sources.get(plan.key)
        if program is None or context is None or source is None:
            continue
        closure = _transitive_closure(plan.key, planner.resolved_dependencies)
        closure_proofs = [proof_keys[key] for key in closure if key in proof_keys]
        if len(closure_proofs) != len(closure):
            # A closure member failed proof construction or was not assembled:
            # the input proof would be incomplete, so this unit is skipped
            # fail-closed.
            continue
        try:
            input_proof = compute_unit_input_proof(closure_proofs)
        except ValueError:
            continue

        record = cache.load(proof_key, source, context, input_proof)
        if record is not None:
            inventories[plan.key] = record.inventory
            continue

        inventory = _derive_on_miss(
            cache=cache,
            proof_key=proof_key,
            source=source,
            context=context,
            input_proof=input_proof,
            program=program,
            stats=stats,
        )
        if inventory is not None:
            inventories[plan.key] = inventory

    return MappingProxyType(inventories)


def reuse_declaration_revisions(
    *,
    cache: UnitSemanticCache | None,
    plans: Sequence[Plan],
    outcomes: Mapping[str, ParseOutcome],
    planner: ProjectPlanner,
    assembler: ProjectAssembler,
    registry: Mapping[str, SattLineProgram],
    view_of_plan: Mapping[str, str],
    mode: LoadMode,
    strict: bool,
    load_graphics: bool,
    load_distribution: bool,
    stats: LoadStatsTracker,
) -> Mapping[str, DeclarationRevisionInventory]:
    """Reuse or derive declaration revision inventories, keyed by public view key.

    This is the view-keyed wrapper for full single-target resolve: it calls
    :func:`reuse_declaration_revisions_by_plan` and re-keys the plan-keyed
    results through *view_of_plan*. Plans missing from *view_of_plan* are
    dropped. All fail-closed and counter behavior is inherited from the
    by-plan core.
    """
    by_plan = reuse_declaration_revisions_by_plan(
        cache=cache,
        plans=plans,
        outcomes=outcomes,
        planner=planner,
        assembler=assembler,
        registry=registry,
        view_of_plan=view_of_plan,
        mode=mode,
        strict=strict,
        load_graphics=load_graphics,
        load_distribution=load_distribution,
        stats=stats,
    )
    return MappingProxyType(
        {view_of_plan[plan_key]: inventory for plan_key, inventory in by_plan.items() if plan_key in view_of_plan}
    )
