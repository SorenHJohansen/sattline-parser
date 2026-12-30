# Incremental loader API

The incremental loader API is the consumer-facing surface a later analysis
layer uses to decide what it can reuse from one project load to the next. It
answers four questions about a loaded :class:`~sattline_parser.project.SattLineProject`:

1. What is the stable revision token for this snapshot?
2. Which units were incrementally updated and which were fully reloaded?
3. How many units were served from cache versus parsed fresh?
4. Did any unit fall back to a full load, and why?

The API is deliberately lightweight. It derives everything from data the load
already records (source snapshots, executor outcomes, and load counters). It
never builds a :class:`~sattline_parser.project.index.ProjectIndex`, never
persists live objects, and never reads the filesystem after the load
completes. Closure-wide families (storage expansion, instance scopes,
parameter bindings, instantiation graphs) are explicitly out of scope; they
are deferred to a separate go/no-go track.

## Project snapshot revision token

:attr:`SattLineProject.snapshot_revision` returns a
:class:`~sattline_parser.project.ProjectLoadRevision` or `None`.

| Property | Type | Meaning |
| --- | --- | --- |
| `snapshot_revision` | `ProjectLoadRevision \| None` | Stable deterministic token for this snapshot, or `None` when no load proof exists |

A `None` token means the project was built by
:meth:`~sattline_parser.project.SattLineProject.from_programs` or
:meth:`~sattline_parser.project.SattLineProject.combine`, which record no
per-unit load proof. A loaded project always carries a token.

### ProjectLoadRevision

| Field | Type | Meaning |
| --- | --- | --- |
| `digest` | `str` | Lowercase SHA-256 hex of the canonical revision payload |
| `proof_state` | `SnapshotProofState` | `PROVEN` when every loaded unit has an exact source proof, `UNPROVEN` otherwise |
| `unit_count` | `int` | Number of loaded units the token covers |
| `schema_version` | `int` | Revision payload schema version |

The digest is computed over the canonical folded language identity and the
exact source SHA-256 of every loaded unit, sorted by unit key, plus the proof
state and schema version. Filesystem paths, Python object IDs, display
spellings, and stat metadata never enter the digest. The same project state
produces the same digest in any process on any machine.

The token covers unit body source content. Sidecar-only edits, companion
content changes, and dependency-topology changes are not yet part of the
lite token; they surface through the reuse counters and fallback flags
below. Closing that gap is part of the full Phase 3E closure families.

### Stability contract

- Same source bytes, same unit names, same load mode: same digest, across
  processes and restarts.
- Any change to a unit's body source bytes: the digest changes.
- A unit added or removed: the digest changes.
- The digest does not change when only file mtime, ctime, or path spelling
  changes while content stays identical.

## Applied dirty scopes

:attr:`SattLineProject.reuse_report` returns a
:class:`~sattline_parser.project.LoadReuseReport` describing which units were
incrementally updated and which were fully reloaded.

| Field | Type | Meaning |
| --- | --- | --- |
| `units_reused` | `tuple[str, ...]` | View keys of units served from a cache (AST or fragment) |
| `units_fresh` | `tuple[str, ...]` | View keys of units parsed fresh from source |
| `unit_reuse` | `tuple[UnitReuseEntry, ...]` | Per-unit reuse classification |

### UnitReuseEntry

| Field | Type | Meaning |
| --- | --- | --- |
| `unit_key` | `str` | Canonical folded language identity of the unit |
| `view_key` | `str` | Project view key under which the unit is registered |
| `reuse_kind` | `UnitReuseKind` | How the unit's body reached the registry |

### UnitReuseKind

| Value | Meaning |
| --- | --- |
| `AST_CACHE` | The whole-file AST was served from the AST cache |
| `FRAGMENT_CACHE` | The body was assembled incrementally from cached declaration fragments |
| `FRESH_PARSE` | The body was parsed fresh from source with no cache involvement |

A unit served from the semantic cache (its declaration revision inventory was
reused) still reports its body-level kind (`AST_CACHE`, `FRAGMENT_CACHE`, or
`FRESH_PARSE`); semantic reuse is visible through the counters below.

## Reuse counters

`LoadReuseReport` surfaces the load's cache activity counters alongside the
per-unit classification:

| Field | Type | Meaning |
| --- | --- | --- |
| `ast_hits` | `int` | Whole-file AST cache hits this load |
| `ast_misses` | `int` | Whole-file AST cache misses this load |
| `semantic_hits` | `int` | Semantic cache hits (revision inventory reused) |
| `semantic_misses` | `int` | Semantic cache misses (inventory derived fresh) |
| `semantic_saves` | `int` | Semantic cache records written |
| `semantic_corrupt_records` | `int` | Corrupt semantic records rejected |
| `semantic_version_mismatches` | `int` | Semantic records rejected for version mismatch |
| `semantic_stale_candidates` | `int` | Stale semantic candidates rejected |

These mirror the same-named fields on
:class:`~sattline_parser.project.LoadStats`. They are surfaced here so a
consumer reading only the reuse report sees the complete reuse picture
without also reading load stats.

## Full-load fallback

| Field | Type | Meaning |
| --- | --- | --- |
| `full_load_fallback` | `bool` | `True` when any unit fell back to a full load |
| `fallback_units` | `tuple[str, ...]` | View keys of units that triggered a fallback |

A unit triggers a full-load fallback when:

- Its source proof is unprovable (missing snapshot, unreadable source, or a
  hash mismatch between the executor read and a verification re-read).
- Its semantic cache record is corrupt or version-mismatched.
- The dependency topology changed in a way that invalidates cached
  composition proofs.

The loader always preserves correctness: a fallback unit is parsed fresh and
the project load itself never fails because of a cache problem. The fallback
flags let a consumer detect that reuse was incomplete and decide whether to
trust cached analysis results derived from this snapshot.

## Usage pattern

```python
from pathlib import Path

from sattline_parser.project import LoadMode, SattLineProject

project = SattLineProject.load(
    [Path("programs")],
    LoadMode.DRAFT,
    cache_dir=Path(".cache"),
)

revision = project.snapshot_revision
if revision is not None and revision.proof_state.value == "proven":
    token = revision.digest  # stable across processes

report = project.reuse_report
if report.full_load_fallback:
    # Some units could not be proven reusable; treat cached analysis
    # results for report.fallback_units with suspicion.
    pass

reused = len(report.units_reused)
fresh = len(report.units_fresh)
```

## Relationship to other documents

- [project.md](project.md) owns discovery, loading, caches, and load stats.
- [api.md](api.md) owns the public import surface and stability boundary.
- The snapshot key models live in
  `src/sattline_parser/project/snapshot_keys.py`; the lite revision token in
  `src/sattline_parser/project/load_revision.py` is intentionally simpler and
  does not require a project index.
