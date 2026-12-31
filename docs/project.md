# Project layer

The project layer turns a set of SattLine artifact files into a resolved graph
of `SattLineProgram` instances. It owns discovery, draft/official selection,
dependency resolution, graphics and distribution companion loading,
parser-owned caches, and project-scope validation.

A **program** here is one loaded source artifact (one `.x` or `.s` file), not
one executable top-level program. Loading one target can produce many
`SattLineProgram` entries through its dependency closure.

A SattLine program or library is one unit made of four files: the code body,
the dependency sidecar, the graphics companion, and the distribution companion.
Draft is `.s`, `.l`, `.g`, `.p`; official is `.x`, `.z`, `.y`, `.q`. The loader
resolves each role by mode; a missing sidecar is reported as a diagnostic and a
missing companion is recorded as absent, never invented.

## Artifact formats

```mermaid
flowchart LR
    BODY{"resolved body"} -->|".s"| D["draft family<br/>.l deps<br/>.g graphics<br/>.p distribution"]
    BODY -->|".x"| O["official family<br/>.z deps<br/>.y graphics<br/>.q distribution"]
```

| Artifact | Draft | Official |
| --- | --- | --- |
| Code body | `.s` | `.x` |
| Dependency sidecar | `.l` | `.z` |
| Graphics companion | `.g` | `.y` |
| Distribution companion | `.p` | `.q` |

The **resolved body's suffix decides the artifact family for the whole unit**.
A `.s` body pairs only with `.l`, `.g`, and `.p`; an `.x` body pairs only with
`.z`, `.y`, and `.q`. Artifacts never fall back across families, so a draft body
is never paired with an official sidecar or companion, and the reverse never
happens either.

Fallback policy is separate from mode selection. Draft selection prefers `.s`
and keeps its one-way fallback to `.x`. Official selection prefers `.x` and is
strict by default, so it rejects a draft `.s` body. With `strict=False` the
selection routine falls back in both directions: official selection tries `.x`
then `.s` when no `.x` body exists. `SattLineProject.load`,
`SattLineProject.load_many`, `ProjectLoader`, `ProjectLookup`, and the
`code_ext_candidates`, `deps_ext_candidates`, and `candidate_extensions`
functions accept the explicit strict option, and strict remains the default for
project loading. The CLI exposes `--strict` / `--no-strict` with strict as the
default.

Once the body is resolved, every other role has exactly one candidate extension,
chosen by the body suffix. See `body_mode`, `deps_extensions_for_code`,
`companion_extensions_for_code`, and `distribution_extensions_for_code` in
`project/formats.py`. An official load that falls back to a `.s` body reports
the draft artifact family and pairs that body with its `.l`, `.g`, and `.p`
artifacts.

There is no "guess the extension" step. A companion has exactly one candidate
extension and a sidecar has exactly one too, both chosen by the body suffix. A
companion whose stem matches its body under the language name table still pairs,
so a tree copied from a case-insensitive filesystem keeps working. The exact
stem is tried first; a case variant is found through the directory index. Only a
regular file pairs: a directory named like a companion is not one.

`ProgramFormat.mode` is the artifact family of the **resolved body**, not the
mode the caller requested. A draft load that fell back to an `.x` body reports
`OFFICIAL`, because the body's suffix is what decides which sidecars and
companions can pair with it.

## Discovery

`ProjectLookup` resolves a name across the caller's roots, in the caller's order.

```mermaid
flowchart LR
    R1["1. first root"] --> R2["2. second root"] --> R3["3. ..."] --> R4["N. last root"]
```

`ordered_lookup_bases` is that order. It resolves each entry, keeps the first
position of a repeated root, and drops a root whose directory name an earlier
root already holds under the language name table. That is the loading path of
the real session: one library per name, and the first library found is the only
one opened. A shadowed root contributes nothing, including a unit the earlier
library does not define. There is no requester precedence, no cluster sorting,
and no special last root. `SattLineProject.load` and the CLI both pass an
ordered sequence, so the rule is one rule: earlier entries win.

A root with no directory name, such as a filesystem root or a Windows drive
root, is compared by path only, so `C:\` and `D:\` stay two roots.

`parse_search_path` turns the path-list notation into that sequence:
`parse_search_path(r"LibA\UnitLib,LibB\OtherLib", base=Path("/sattline"))` yields
the two roots in the written order, relative entries resolved under the base,
backslashes accepted, empty entries and duplicates dropped. Duplicate detection
has two rules: a repeated resolved path is the same root, and a repeated
directory name is the same library. Path comparison uses the platform's rule,
so a case-only difference is two roots on a case-sensitive filesystem and one
root on Windows; library names fold with `fold_identifier`, so `Lib` and `LIB`
are one library everywhere.

Each effective root is indexed once by `SourceIndex`:

```
fold_identifier(stem) -> {extension -> Path}
```

Only code and dependency extensions are indexed. Graphics and distribution
companions are resolved from their code path and never appear in the index. A
miss in the index falls back to a `stat` check for each candidate extension, and
a hit updates the index. Only a regular file resolves: a directory or a FIFO
named like a body is not one, so it neither shadows a real body in a later root
nor gets opened. An index hit is re-statted before it is returned, so a body
deleted after the index was built reports a miss instead of a later "failed to
parse".

The dependency sidecar reader extracts each entry's logical library name before
any filesystem lookup. Blank and space-only lines are ignored, and ordinary
spaces around a name are trimmed. A known path prefix is removed before lookup
for `:`, `/`, `\`, and `%LIBS%` prefixes, while the original and extracted
values are both preserved; unrecognised legacy separators are not guessed. The
extracted name is validated against the SattLine identifier charset by the
shared rule in `project/unit_names.py`, so separators, drive or alternate-stream
colons, UNC prefixes, parent references, control characters, and the
Windows-invalid filename characters are refused on every platform; Windows
device names are refused on Windows. A line beyond the 100-byte native
destination is truncated on reading: the original text is preserved and the
delivered truncated name is reported. The `stat` fallback additionally requires
the candidate to resolve inside the lookup base.

Default target discovery uses the same name rule, so `sattline project <dir>`
never offers a name the resolver would refuse. A code file directly under a
root whose stem cannot be a unit name, such as `Pump.v2.s`, is left out of the
target set and reported once as `SKIPPED_FILE`: a whole-tree load carries on
instead of failing on an unresolvable target.

A configured root that is not a readable directory (a regular file, a missing
path, or a directory under a denied ancestor) is a load failure naming that
root, not an empty root. The check runs before any target is resolved, so
`SattLineProject.load` never reports a missing body for a root it could not
search.

`ProjectLookup.find` resolves only a code body or a dependency sidecar. It
raises `ValueError` for `ArtifactKind.GRAPHICS` and
`ArtifactKind.DISTRIBUTION`, because a companion has no root-ordered meaning: a
search across the roots could return another unit's companion. Companions reach
a program only through `resolve_graphics_companion_path` and
`resolve_distribution_companion_path`, which anchor to the selected body.

`find_deps_beside(code_path, name)` is deliberately different from
`find_deps(name)`. A SattLine library is a body plus a sidecar at **one**
prefix. Resolving the sidecar through the whole root list could pair a body with
an unrelated library's sidecar, so the body's own directory decides. The body's
suffix also decides which sidecar extension may pair, through
`deps_extensions_for_code`.

## Loading

```mermaid
sequenceDiagram
    autonumber
    participant L as ProjectLoader
    participant PL as ProjectPlanner
    participant F as ProjectLookup
    participant X as ParseExecutor
    participant A as ProjectAssembler
    participant VAL as ProjectValidator

    Note over L: phase 1: discover, sequential, I/O only
    L->>PL: resolve(targets)
    PL->>PL: resolve the artifact before it recurses
    PL->>PL: identity already on the active artifact stack? raise DependencyCycleError
    PL->>F: find_code_with_base(name)
    F-->>PL: code_path, resolved_base
    PL->>PL: plan key = resolved code path
    PL->>PL: plan key already planned? reuse it
    PL->>PL: and report a sidecar at the alias prefix as unused
    PL->>F: find_deps_beside(code_path, name)
    F-->>PL: deps_path or None
    PL->>PL: read raw dependency entries and effective list
    loop each effective entry from the end
        PL->>PL: visit(dep delivered name, declared_by=name)
    end
    PL->>PL: append a Plan, so plans come out post-order
    Note over L: phase 2: parse every planned body
    L->>X: parse(plans)
    alt workers > 1
        X->>X: parent prelookup serves AST cache hits
        alt all plans hit
            X->>X: return hits in plan order with no pool
        else miss plans remain
            X->>X: one task per miss plan, in workers processes
        end
    else workers = 1
        X->>X: parse in this process
    end
    Note over L: phase 3: assemble, sequential, plan order
    L->>A: assemble(plans, outcomes)
    A->>A: set origin_file and origin_lib
    A->>A: record datecodes
    A->>A: resolve and parse graphics companion
    A->>A: resolve and parse distribution companion
    A->>VAL: check type bindings and validate FULL or target datecodes
    A->>A: store SattLineProgram in registry
    Note over L: phase 4: validate invoked scope
    L->>VAL: validate invoked bodies when scope is INVOKED
    VAL-->>L: diagnostics
```

Discovery resolves paths and reads sidecars; it never parses a body. That split
is what makes the parse phase parallel: the whole closure is known before any
parse starts, so the parent can check every plan in the AST cache before a pool
exists, and the assembled registry does not depend on which worker finished
first.

A plan is identified by its **resolved artifact identity**
(`ArtifactIdentity`), which is the resolved code path compared by the platform's
own rule. Because every name resolves through the same ordered path, one name
reaches one body per load. When two roots hold `Util.s`, the body in the earlier
root is planned, parsed, and validated; the later body is never read. When two
roots carry the same library name, the later root is not in the path at all, so
a unit that only it holds is not found. There is no ambiguity to report and no
second body to expose, so the registry holds one unit per name by construction
and every loaded unit has a distinct `library` label.

Planning is iterative. Each unit is a frame on an explicit stack, so a dependency
chain of any legal length is planned without growing the Python call stack. A
400-unit chain loads; a 400-unit loop raises `DependencyCycleError` with its
canonical path instead of a `RecursionError`.

One body reached under two names, for example directly and through a symlink, is
one plan with two spellings. Every spelling is kept as an alias, so a dependency
name returned by `dependencies_of` is always a name `get` resolves, and every
`graph()` endpoint is a node. See [aliases](#aliases).

Post-order is an invariant: the registry is built dependencies-first, so a
program's diagnostics are computed against a complete prefix of its closure.
`_assert_registry_post_order` checks this and raises `RuntimeError` if a
dependency appears after its consumer. A cycle never reaches that check because
the loader rejects it first.

Discovery runs to completion before any body is parsed, which changes two
observable orders:

- **Errors.** A discovery failure (a missing body, an unreadable sidecar, a
  cycle) is raised before any body-parse failure, because the whole closure is
  resolved first. With two targets, `B`'s unreadable sidecar therefore wins over
  `A`'s broken body even when `A` was requested first. Structural errors win
  over everything.
- **Diagnostics.** `SattLineProject.diagnostics()` reports only the non-fatal
  load conditions: a missing or empty sidecar, a sidecar elsewhere, a sidecar
  from the other artifact family, a companion from the other artifact family, a
  missing graphics companion in strict loading, a code file whose stem cannot
  be a unit name, a folded-name collision, and an alias prefix whose sidecar
  declarations were not used. The alias report is about a prefix, not a second
  visit: a library reached twice under its own prefix is silent. A failure to
  resolve or parse raises instead. Discovery rows come first, in discovery
  order, then assembly rows in plan order.

A missing dependency sidecar is a recoverable loading condition: the body still
loads with zero dependencies, `sidecar` is `SidecarState.ABSENT`, and
`SIDECAR_MISSING` explains the condition. An empty sidecar declares zero
dependencies too, but stays distinct as `SidecarState.EMPTY` with
`SIDECAR_EMPTY`. A missing graphics companion leaves `graphics` as `None`;
strict loading reports `GRAPHICS_MISSING`, while `strict=False` loads the source
without that report. A missing distribution companion is always tolerated and
recorded as absent, so `has_executing_system` is `None`. Standalone source
parsing through `parse_source_file`, `parse_source_text`, and `parse_source_bytes`
never requires any companion.

`SattLineProject.load` also accepts `load_graphics` and `load_distribution`,
both true by default. Their path probing still fills `ProgramFormat` and reports
the same missing or family-mismatch diagnostics, but `False` skips reading and
parsing that companion's contents. The parsed `graphics` or `distribution`
model then stays `None`, and a skipped distribution still records its resolved
`distribution_path`. This lets a caller that never inspects companion data
avoid that work; the default still parses every paired companion and fails the
load when one is unusable.

Type-reference binding checks run as each file is assembled against the
definitions directly visible to it: the file itself and its effective direct
dependency list in lookup order. Loading still walks the transitive dependency
closure, but a transitive dependency is not directly visible. `validate=INVOKED`
additionally runs **after** the graph is complete, because it needs the whole
invocation graph. The loader walks `invoked_moduletypes` and appends the
invoked-scope diagnostics.

### Partial success

`SattLineProject.load` keeps its all-or-nothing contract: it either returns one
complete registry or raises. A caller that loads several independent consumers
can use `SattLineProject.load_many` instead:

```python
results = SattLineProject.load_many(
    roots=roots,
    mode=mode,
    targets=("ConsumerA", "ConsumerB", "ConsumerC"),
)

for target, result in results.items():
    if result.ok:
        project = result.project
    else:
        print(target, result.error)
```

The result is keyed by the target spelling the caller supplied, and each value
is a `TargetLoadResult`. `SattLineProject.combine(projects)` builds one snapshot
over several already loaded projects, sharing their frozen ASTs without copying
them. Units with the same folded language identity keep the earliest project in
the sequence; language-distinct units that share a `str.casefold` key remain
separate and are keyed by their language identities, matching a single loaded
project. Exactly one of `project` and `error` is set. A target
whose own closure fails, whether during discovery, parsing, assembly, or
module-type cycle checking, reports that error without stopping the other
targets.

Discovery and parsing are shared. The union of the targets is planned once, so
a library common to several consumers is resolved and parsed once, and the
loader's caches see one read per body. Each successful target then receives a
project over its own closure only. Scoped validation, module-type cycle
checking, and unit-specific load diagnostics are applied against that target
alone, so one consumer's findings never appear in another consumer's project.
A skipped-file finding belongs to no loaded unit, so every target reports it.

`load_many` accepts the same `load_graphics` and `load_distribution` options as
`load`, applying them to every target in the shared pass.

A plan that never finished because its target failed is rolled back before the
next target is planned, so a later target can plan the same artifact cleanly. A
dependency that did finish before the failure stays planned and is reused.

### Shallow single-target resolution

`SattLineProject.load_shallow(roots, mode, target, ...)` is the explicit partial
entry point for a single file/target. Ordinary `load` and `load_many` remain
unchanged. `ProjectResolution` names `closure` and `shallow`; shallow returns a
`ShallowLoadResult` whose `complete` is always false and whose `partial` is
always true. It never presents the subset as a complete project.

Shallow planning strictly loads the target and its effective direct
dependencies, resolving cross-edges among that resolved subset. Every declared
dependency beyond that frontier becomes a `ProjectUnresolvedFact` with the
owning unit identity, program spelling, dependency name, source ownership,
sidecar span, and shared `UNRESOLVED`/`CLOSURE_GAP` outcome. Distant bodies and
sidecars are not opened or read. A failure inside the needed set still raises
the normal project load error; an out-of-scope provider is explicit unresolved
coverage rather than a false unknown-type diagnostic. `LoadedShallowTarget`
carries the per-target shallow result, and the subset snapshot exposes its
programs, diagnostics, and cache counters.

Validation for a partial unit marks visibility incomplete in its shared
validation context (`partial_unit_keys`). A record type whose declaration
cannot be selected because the closure is incomplete, or whose selected owner
is outside the partial unit, resolves to an unproven untranscribed shape instead
of a missing or builtin-only shape. Field checks through such a shape stay
unproven, so a shallow load does not report a false `UNDEFINED_VARIABLE` when a
skipped provider or a shadowing dependency could supply the field. Known local
record shapes, including records declared in a partial unit itself, still report
definite missing fields. The same distinction reaches the standalone
`validate_basepicture` and `validate_moduletype_definitions` entry points
through their `partial_unit_keys` parameter.

### Shared load session and injectable handles

`SattLineProject.load`, `SattLineProject.load_many`,
`SattLineProject.load_shallow`, and `ProjectLoader` accept `session=` for a
`ProjectLoadSession`. A session holds one ordered `ProjectLookup` with its
`SourceIndex`, one `CompanionIndex`, and optional lookup, whole-file AST,
fragment, and semantic cache handles, so several target loads in one run share
directory listings, ordered resolutions, companion scans, and open cache
handles. A `cache_dir=` creates and owns the lookup, whole-file AST, fragment,
and semantic cache handles; the fragment cache is created only when the
whole-file AST cache is enabled, while the semantic cache is created
independently of AST and fragment enablement. Injected `lookup_cache=`,
`ast_cache=`, and `semantic_cache=` handles stay borrowed, and injected lookup
and AST handles leave the fragment cache unset. The entry points also
accept direct `lookup=`, `companions=`, `lookup_cache=`, `ast_cache=`, and
`semantic_cache=` arguments. `cache_dir` cannot be combined with injected
cache handles, and a supplied lookup must match the session roots, mode, and
strictness. A `session=` cannot be combined with direct handles or `cache_dir`.

The semantic cache handle is forwarded through every entry point:
`SattLineProject.load`, `load_shallow`, `load_many`, `ProjectLoader`, and
`plan_project` all accept `semantic_cache=`. `ProjectLoader.resolve` and
`ProjectLoader.resolve_many` drive the handle through the pre-ProjectIndex
declaration revision inventory consumer after assembly and before validation;
`resolve_shallow` and `plan_project` bypass semantic reuse entirely and their
counters stay zero. The per-load semantic counters in `LoadStats` report the
handle's activity as deltas over the shared handle's lifetime counters. With
no `cache_dir` and no injected semantic handle, the semantic cache is
bypassed entirely. An injected `enabled=False` handle is an explicit bypass
that never touches disk. Semantic enablement is separate from `CacheInfo`,
which describes the lookup and AST
caches only.

A session's `close()` is idempotent: it flushes the lookup cache and closes cache
handles the session created from `cache_dir=`, including an owned semantic
cache handle. Injected cache handles are borrowed and stay open for their
owner, although `close()` and the end of a loader still flush lookup cache
mutations. Flush or close failures in session cleanup are suppressed because
caches are optimizations, and every cleanup step is attempted even when one
fails; the end of a loader likewise never turns a cache flush failure into a
load failure. `flush()` writes pending lookup cache mutations. A closed session
rejects further loads, flushes, invalidations, and context-manager entry with
`RuntimeError`. Cache handle construction failures and privacy refusals
disable that handle fail closed, as `CacheInfo` reports.
`session.invalidate()` clears the cached root index and companion directory
index so a workspace edit between loads on the same session is visible; it
never clears persistent cache entries, including semantic cache entries. A new
session reopens the persisted cache entries. `session.lookup` is available for
dependency path queries between loads.

The thread-safety contract is explicit: one session and one `ProjectLoader` are
single-threaded. Callers must serialize use of one session, and mutable session
lookup, companion index, and per-load stat bindings take no locks. A read-only
`FileASTCache` handle (`read_only=True`) may be shared with background threads
or workers for reads: it never writes, prunes, or touches entries, and the
handle lock serializes its reads, cached-key state, hit and miss counters, and
bound stat tracker updates. A read-write `FileASTCache` handle, a
`FileLookupCache` handle, and all session loads stay on the owning call path.
Cross-process cache correctness comes from atomic writes, signed entries, and
source validation, not from process-local locks.

### Root inventory, discovery plan, and sidecar cache

`SourceIndex.inventory()`, `ProjectLookup.inventory()`, and
`ProjectLoadSession.inventory()` return a read-only `RootInventory`. It lists
every regular file directly under each effective root in lookup order and by
name inside each root, with the `FileMetadata` stat size and metadata recorded
while the root listing was built. Each `InventoryFile` carries its extension,
its `ArtifactKind` and draft or official family when the extension is a
SattLine artifact extension, its `UnitIdentity`, and whether its stem is a
valid unit name. Folded-name collisions are exposed as `NameCollision` values
in the same deterministic order. Building an inventory never opens a file and
never performs a second directory scan. A missing or non-directory root is
rejected with the same `ProjectLoadError` a load raises, and `SourceIndex`
normalizes its roots through `ordered_lookup_bases`, so shadowed roots are not
inventoried. An inventory is a snapshot of the root listing: files discovered
later through lookup before `ProjectLoadSession.invalidate()` do not change it,
and they and their collisions appear on the next scan after invalidation.

`ProjectLoadSession.plan_project(targets)` and the module-level `plan_project`
function return a discovery-only `ProjectPlan` without parsing any body or
companion content. `ProjectPlan` carries `artifacts` in post-order,
`targets` from every requested spelling to its artifact key, `diagnostics`,
`load_stats`, `closure`, `dependency_edges`, and `artifact(key)`.
Each `PlannedArtifact` carries the resolved code path, base, library, family,
`ProgramFormat`, dependency sidecar path and `SidecarState`, parsed dependency
declarations, resolved graphics and distribution companion paths, and the
resolved direct dependency plan keys in lookup order. Companion diagnostics and
sidecar diagnostics match `SattLineProject.load`; planning reads sidecars but
never bodies or companion contents. Discovery failures raise the same
`ProjectLoadError` subclasses as `SattLineProject.load`, and default target
discovery raises the same `TargetDiscoveryError`; an unparseable body or
companion does not fail planning by itself. `plan_project` accepts a matching
`session=` or optional `lookup=`, `companions=`, `lookup_cache=`, and `debug=`
arguments, and closes only a temporary session it created.

A session owns one metadata-validated `SidecarDeclarationCache` exposed as
`session.sidecar_cache`. Its `read(path)` returns parsed `DependencyDeclarations`
through the session and validates the file's current stat metadata on every
read; a changed size, timestamp, mode, or identity, a vanished file, or an
invalidation is a miss that reads the sidecar again, while a hit reads no bytes.
`workspace_sidecars()` enumerates every configured-workspace sidecar file
(`.l` and `.z`) as `InventoryFile` values from the source index's cached root
listing, so reverse-consumer discovery can find sidecars without another
`iterdir` pass. The cache reports cumulative `hits` and `misses`, and
`ProjectLoadSession.invalidate()` clears it together with the root and companion
directory listings. Byte limits, reverse-consumer selection, warning wording,
skip targets, and ICF inputs remain consumer policy.

## Load source proof

Every successful load records the source proof for every artifact whose
contents it read: code bodies, dependency sidecars, graphics companions, and
distribution companions. `SourceSnapshot` carries `path`, `size`, `mtime_ns`,
`ctime_ns`, and the lowercase hexadecimal `sha256` digest of the exact bytes
read. `source_snapshot(path, raw_bytes=None)` returns that proof for a path, or
`None` when the path is missing or unreadable; passing already-read `raw_bytes`
makes the digest describe exactly those bytes and only stats the file for
metadata.

The digest is always computed from the bytes, on every platform, so a same-size
edit with a restored modification instant still changes the proof. On POSIX the
status-change instant also changes; on Windows `ctime_ns` is the creation
instant, so consumers keep full digest comparison there instead of treating a
matching stat as proof of unchanged content. AST cache hits return the proof
their signed source validation read, and metadata-validated sidecar cache hits
return the proof captured when the sidecar was read. Companions are read during
assembly on every load, so their proof covers those reads; a companion whose
contents were skipped with `load_graphics=False` or `load_distribution=False`
was not read and has no proof entry.

A source that cannot be stat-ed after its bytes were read has no fabricated
snapshot entry; a normal successful read has one. `SattLineProject.source_snapshots`
is a read-only mapping of artifact path to `SourceSnapshot` for a load. `ProjectLoader.source_snapshots`,
`LoadedTarget.source_snapshots`, `LoadedShallowTarget.source_snapshots`,
`ShallowLoadResult.source_snapshots`, and `TargetLoadResult.source_snapshots`
expose the same proof scoped to the loader or target that produced it.
`ProjectSession` seeds its freshness snapshots from the loaded project's proof
and exposes `ProjectSession.source_snapshots`; `SattLineProject.combine` merges
the proof maps of its source projects, and a project built with `from_programs`
has no load proof.

The parser keeps no process-local source digest memo. A load already hashes
each artifact's exact bytes once for its proof and for cache validation, while a
status-keyed memo would still rely on platform stat metadata and would return a
digest not proven by the current load's bytes. The measured decision was that
the memo would not justify that weaker proof, so a consumer keeps its own
bounded manifest digest memo for non-source inputs and uses parser source proof
for source artifacts.

## Snapshot keys

`project/snapshot_keys.py` defines pure deterministic identity for incremental
project snapshots. It adds versioned snapshot revision and key models only; no
loader or reuse behavior is wired to them yet.

Every digest is a canonical domain-separated SHA-256 over a JSON payload. The
domain prefix, a domain name, the schema version, and the payload length are
all mixed into the hash, keeping fingerprint families domain-separated even
when their payloads happen to match. Source paths, filesystem identities,
Python object IDs, and declaration display spellings are excluded from every
digest. Sidecar fingerprints intentionally retain written sidecar names and
normalization facts so a sidecar revision remains visible. Unit identity uses
language identity and exact content proofs, never a path, an inode, or an object
address.

Ordered inputs keep their meaning. Dependency lookup order, declaration
ordinals, field and formal ordinals, and lookup candidate order are preserved
in the payload. Set-like inputs are sorted before hashing, so the same
collection hashes identically regardless of the order it was assembled in.

The key models form a chain:

| Model | What it identifies |
| --- | --- |
| `SidecarFingerprint` | Sidecar entries and their effective lookup order |
| `DependencyEdgesFingerprint` | Resolved direct dependency edges |
| `ExportFingerprint` | Exported declaration signatures and dependency precedence |
| `ReferencedBoundaryFingerprint` | Only the definitions and lookup data a unit references, with explicit `missing_definition_keys` and `untrusted_definition_keys` |
| `UnitSnapshotKey` | One canonical planned unit's source content proof plus its sidecar, dependency-edge, and export fingerprints |
| `UnitAnalysisKey` | One unit snapshot paired with the exact referenced boundary used to analyze it, with an explicit `usable` flag and a persistent-record `digest` |
| `ClosureSnapshotKey` | The sorted canonical unit keys and module type usage edges in one closure |
| `ProjectSnapshotRevision` | An immutable project generation token over a closure key, a target unit set, and an explicit `SnapshotProofState`, defaulting to `UNPROVEN` |

Closure keys deduplicate identical revisions of one canonical unit and reject
conflicting revisions of that unit in the same closure. Every unit, dependency,
usage-edge, definition, and target input must use its canonical planned identity
after alias resolution. These pure functions do not infer aliases from paths,
file identities, or content. `ModuleTypeUsageEdge.module_type_key` is a
canonical project-index definition key preserved verbatim, not a display name.

`compute_unit_snapshot_key` requires an exact `SourceSnapshot` proof and a
canonical planned language identity; a caller with no exact source proof cannot
build a unit key with a silent empty proof.
`compute_referenced_boundary_fingerprint` selects only definitions used by
references or name lookup, joining lookup candidates and selected keys
automatically so shadowed and ambiguous alternatives retain their signatures.
Definitions outside that selected set cannot affect the digest. Missing
selected signatures are returned in `missing_definition_keys`, and selected
signatures without explicit revision trust are returned in
`untrusted_definition_keys`. Both tuples are included in the digest, and a later
cache layer must treat either non-empty tuple as unusable input rather than a
warm hit.

`DeclarationSignature` carries the stable identity and export contract of one
declaration: its canonical project-index `definition_key`, its parser revision
`identity`, source-order occurrence `ordinal`, written and effective datecodes,
privacy, modifiers, and sorted field and formal signatures. The separate
project-index duplicate ordinal remains inside `definition_key`. Datecodes are
revision inputs, not per-declaration content hashes. Field and formal ordinals
must be unique within their signature so positional mappings cannot be reordered
silently.

`trust_state` defaults to `DeclarationTrustState.UNTRUSTED`, and `privacy`
defaults to `DeclarationPrivacy.UNKNOWN`. Callers select `TRUSTED` only after
revision and contract checks pass. `contract_complete` requires established
privacy and a `TypeOwnerState` of `UNIT` or `BUILTIN` for every field and formal;
`UNKNOWN` owners block trust. A unit owner requires a folded key, while builtin
and unknown owners cannot carry one. No formal direction is invented because the
language model does not provide one. A trusted signature cannot carry fallback
reasons. `fallback_reasons` records the applicable `RevisionFallbackReason`
values, including absent datecodes, conflicts, duplicates, and incomplete ranges.
`NameLookupEntry` captures the candidates and outcome for one folded exported-name
lookup with a `NameLookupState` of `RESOLVED`, `UNRESOLVED`, `SHADOWED`, or
`AMBIGUOUS`.

Project revisions default to `SnapshotProofState.UNPROVEN`. Callers select
`PROVEN` only after every required source proof is present.

All keys and fingerprints carry a `schema_version` (currently
`SNAPSHOT_KEY_SCHEMA_VERSION` = 3), and nested fingerprints must share the
same schema version as their parent key.

`compute_unit_analysis_key` pairs one `UnitSnapshotKey` with the exact
`ReferencedBoundaryFingerprint` used to analyze that unit, producing a
`UnitAnalysisKey`. Its `usable` property is false when the boundary reports
missing or untrusted definitions, so a later cache layer can fail closed
instead of treating an incomplete boundary as a warm hit. Its `digest` is the
canonical persistent-record key over the unit snapshot digest, the boundary
digest, and the explicit missing and untrusted key tuples. The unit snapshot
and referenced boundary schema versions must match the analysis key schema
version.

### Unit load proof keys

`project/snapshot_keys.py` also defines the cheap pre-`ProjectIndex` load
proof: versioned `UnitLoadProofKey` lookup identities with their own schema
version (`UNIT_LOAD_PROOF_SCHEMA_VERSION` = 1) and digest domain
(`unit-load-proof`), plus the immutable `UnitInputProof` mapping from
canonical unit key to full proof digest. These pure models are now consumed by
the version 3 record codec and semantic cache store. The existing
`UnitSnapshotKey` and `UnitAnalysisKey` inputs use
`SNAPSHOT_KEY_SCHEMA_VERSION` = 3. No loader adapter computes load proofs during a load yet.

A load proof covers the canonical unit identity after alias resolution, the
exact own source SHA-256, the own sidecar fingerprint, the resolved direct
dependency edges and their lookup order, the own graphics and distribution
companion presence and content proofs, the load mode and strict and companion
flags, the revision-context identity inputs, and the loaded-registry view and
collision composition facts that can change definition keys. Source paths,
filesystem artifact identities, Python object IDs, and display spellings are
excluded from every digest, and no key graph is serialized. Display-varying
revision context (owner and library display spellings, source file name, and
library-qualified source key) is excluded from digests so it can be compared
later as exact record-proof metadata.

| Model | What it captures |
| --- | --- |
| `LoadProofMode` | `DRAFT` or `OFFICIAL`, mirroring the project `LoadMode` values |
| `CompanionProof` | One own companion's explicit `present` flag and optional content `sha256`; an absent companion never carries a digest, and a present companion whose contents were not loaded carries presence without a digest |
| `RevisionContextProof` | The folded identity inputs of one unit's revision context: `owner_key`, `library_key`, and `unit_kind`; display spellings and file provenance are dropped |
| `LoadedUnitView` | One loaded unit's `unit_key` (canonical folded language identity) and registry `view_key`, normalized with `str.casefold` for collision proofing |
| `RegistryViewCollision` | Distinct canonical unit identities sharing one normalized casefold registry view key, with at least two sorted unit keys |
| `RegistryCompositionProof` | One unit's `view_key` plus the collision groups containing that unit; every collision must share the proof view key and contain the proven unit key |
| `UnitLoadProofKey` | The full pre-index lookup identity: unit key, source SHA-256, sidecar and dependency-edge fingerprints (at `SNAPSHOT_KEY_SCHEMA_VERSION`), companion proofs, mode, revision context, registry composition, dependency lookup order, strict and companion load flags, and schema version |
| `UnitInputProofEntry` | One canonical unit key and that unit's full load-proof digest |
| `UnitInputProof` | An immutable mapping from canonical unit key to full load-proof digest, sorted by unit key, with identical revisions deduplicated and conflicting digests rejected; `proof_for(unit_key)` answers a lookup and `digest` hashes the whole mapping |

`compute_companion_proof(snapshot, *, present)` builds a companion proof from
an exact content snapshot and an explicit presence decision. Presence is
always an explicit caller-attested input, not independent proof of absence:
`None` can mean the companion is absent or that its presence was never proven,
so the function never derives absence from a missing snapshot. The eventual
loader adapter must establish presence from resolved artifact data. A snapshot
proves presence and supplies the SHA-256 of the exact bytes read, so it must
agree with `present=True`.

`compute_revision_context_proof(context)` keeps only the folded identity
inputs of a `RevisionUnitContext`, dropping display spellings and file
provenance.

`compute_registry_composition_proof(unit_key, loaded_units)` builds one
unit's registry composition proof from the full loaded registry. The unit
must be present; a missing unit fails closed, and one unit with two different
view keys is rejected. Only collision groups containing the proven unit join
the proof, so unrelated loaded-set additions leave existing proof keys
unchanged while a collision addition changes only the affected units. The
loader may register shared-casefold units under language identity rather than
the ordinary casefold view; adapters supply that actual registry view, and the
proof normalizes it only for collision comparison.

`compute_unit_load_proof_key(...)` builds one unit's cheap pre-index lookup
key from exact proof inputs. The source path and stat metadata are
intentionally excluded. Every dependency edge must be one of the unit's own
resolved direct edges. A caller with no exact source proof cannot build a
silent empty proof, and companion proofs are required so a missing proof
fails closed. Companion flag validation rejects a loaded companion without a
content proof and a content proof without its load flag.

`compute_unit_input_proof(keys)` maps every key's canonical unit key to its
full load-proof digest. All keys must share the mapping schema version;
identical revisions of one unit are deduplicated and conflicting digests
raise `ValueError`.

## Unit analysis records

`project/unit_records.py` defines the strict versioned JSON codec for
persisted unit analysis records at `UNIT_RECORD_SCHEMA_VERSION` = 3. A
version 3 `UnitRecord` pairs one load-proof key digest with the exact source
proof, the full revision unit context (including display metadata), the
current input-proof mapping, an optional advisory analysis key digest, and
the full declaration revision inventory the record was produced from. The
payload is plain JSON with frozen schema names: every field is written
explicitly, no key graph is serialized, and the store compares the proof key
digest, the current input proofs, and the exact display context after
decoding. Version 2 payloads are discarded; there is no compatibility shim.
The codec is the payload format for the semantic cache handle, driven by the
full single-target and batch resolve consumers documented under Semantic cache;
shallow and planning paths perform no semantic reads or writes.

The record-level `context` carries the full `RevisionUnitContext`, including
display spellings, the source file name, and the source key. Those
display-varying fields never enter a digest; they are serialized so the store
can compare them later as exact record-proof metadata. Only the folded
identity inputs of the context are validated against the load proof key at
encode time, through `compute_revision_context_proof`.

The `input_proof` mapping records the full load-proof digest of every current
input unit, keyed by canonical unit key. Encoding requires the mapping to
contain the proof key's own unit entry with the proof key's own digest, so a
record never claims inputs it was not built from. The optional
`analysis_key_digest` is advisory metadata only: it may be null for a
pre-validation save and is never a serving gate.

`encode_unit_record(proof_key, source, context, input_proof,
analysis_key_digest, inventory)` requires a `UnitLoadProofKey`, a
`SourceSnapshot` whose SHA-256 matches the proof key's own source digest, a
`RevisionUnitContext` whose folded identity inputs match the proof key's
revision context proof, a `UnitInputProof` whose schema version matches the
proof key and whose own unit entry carries the proof key's digest, an optional
advisory `analysis_key_digest` (null or a lowercase SHA-256 hexadecimal
digest), and the full declaration inventory; any violation raises
`ValueError`. The payload carries the record schema version, the proof key
digest, the advisory analysis key digest, the exact source proof, the full
revision unit context, the input-proof mapping, and the full declaration
inventory. Before returning, the encoder validates the finished payload
through `decode_unit_record`, so an invalid source proof, context, input
proof, or inventory is refused with `ValueError` instead of being written as
an entry that every later load would reject. Input is never normalized or
repaired.

`decode_unit_record(payload, *, expected_schema=UNIT_RECORD_SCHEMA_VERSION)`
is strict at every nesting level. Unknown keys and missing required keys are
rejected, optional nullable keys may be absent or null, every enumeration is
rebuilt through its constructor, duplicate input-proof unit entries are
rejected, and occurrence indices and counts, span shape, range completeness,
and optional end positions are validated. The effective datecode is
recomputed from the written datecode and a mismatch is rejected. The folded
segments of each identity's `qualified_path_key` must exactly match its
`path_key`, so display and matching identities cannot diverge. The record
context must exactly equal the inventory context, every revision context must
exactly equal the record context, and each revision identity's owner,
library, unit kind, and display spellings must exactly match that context.
Any malformed input raises `JsonShapeError` (a `ValueError` subclass) and
never yields a partial record. A payload written with a different schema
version is rejected instead of being decoded into the current model.

## Semantic cache

`project/semantic_cache.py` defines `UnitSemanticCache`, a parser-owned signed
semantic cache for version 3 unit declaration revision records. It is a peer
of `FileASTCache` and `FragmentASTCache` under `<cache_dir>/semantic` with its
own signed-envelope magic (`SATTLINE-PARSER-SEMANTIC-V2`), HMAC key file
(`.semantic-hmac-key`), cache identity, and schema version
(`SEMANTIC_CACHE_VERSION` = 2). It stores one record per `UnitLoadProofKey`:
the full version 3 `UnitRecord` the analysis produced from that exact load
proof, source proof, revision context, and input-proof mapping. Entries with
older record schemas are discarded, never decoded. Record and snapshot schema
versions join the cache identity, so older entries are unreachable by name and
rejected by header validation even though the envelope magic remains V2. The handle is forwarded through
`ProjectLoadSession`, `ProjectLoader`, and every `SattLineProject` load entry
point. `ProjectLoader.resolve` and `ProjectLoader.resolve_many` drive it
through the pre-ProjectIndex declaration revision inventory consumer after
assembly and before validation; `resolve_shallow` and `plan_project` bypass
semantic reuse entirely. The per-load semantic counters in `LoadStats`
report the handle's activity as deltas.

The payload is the canonical JSON unit record from `project/unit_records.py`,
never the AST codec and never a pickle. Entry names are the parser identity
prefix plus `proof_key.digest`; source paths are proof metadata carried in
the signed header and the record, never key input, so identical content at
two paths shares one proof digest and the path proof is what keeps the two
display contexts apart.

Every entry is wrapped in the same signed, header-prefixed envelope shape as
the sibling caches. The signed JSON header records the cache version, the
record schema version, the load proof schema version, the proof key digest,
the input-proof digest, the source path, and the source SHA-256, so a load
can reject a stale, foreign, or wrong-version entry from its header before
decoding the payload, and pruning can drop an entry whose recorded source
path has vanished without decoding anything. The input-proof digest enables
early stale rejection: a load whose current input proof hashes differently
rejects the entry from its header without decoding the payload. The header is
covered by its own HMAC and the payload signature covers both, so a header
cannot be paired with a different payload. The cache, record, load-proof, and
snapshot-key schema versions all join the identity, so a schema bump makes
every older entry unreachable by name before its payload is ever inspected.

A load first verifies the current proofs against the proof key: the current
source SHA-256 against `proof_key.source_sha256`, the folded context identity
via `compute_revision_context_proof` against `proof_key.revision_context`,
the input-proof schema version, and the input proof's own unit digest against
`proof_key.digest`. Any mismatch is an ordinary miss. It then decodes
strictly and requires the record's proof key digest, the exact source path
and SHA-256, the exact full `RevisionUnitContext` equality including display
metadata, and the exact `UnitInputProof` equality. A same-path, well-formed
existing entry whose current input proof or exact full context differs is
counted in `stale_candidates`; missing entries, proof-key mismatches, and
cross-path or source-proof mismatches are ordinary misses; corruption and
version mismatches keep their own counters
(`corrupt_records` and `version_mismatches`). The advisory
`analysis_key_digest` is record metadata only: it is not a load parameter and
never a serving gate. A hit returns the full `UnitRecord` so later validation
can inspect the advisory metadata and proofs; a partial record is never
returned.

The cache root is opened through `PrivateDirectory` with the same privacy and
revalidation rules as the sibling caches; a privacy refusal disables the
handle fail-closed. A read-only handle (`read_only=True`, for worker
processes) reads entries but never creates a directory or key, writes,
touches, or prunes. A disabled handle (`enabled=False`) skips reads and
writes entirely. Cache writes are best effort and atomic: `save` validates
through `encode_unit_record` and returns `True` only after one durable atomic
write; any validation, encoding, key, or filesystem failure returns `False`
and never fails a project load, and a partial record is never exposed.
`prune()` removes foreign-identity, vanished-source, temporary, and excess
entries past `MAX_SEMANTIC_CACHE_ENTRIES` (1024); a disabled or read-only
handle removes nothing.

### Declaration revision inventory reuse

`project/revision_reuse.py` is the loader-side consumer of the version 3
semantic cache. It runs inside `ProjectLoader.resolve` and
`ProjectLoader.resolve_many` after assembly and the registry post-order
assertion, before validation, and reuses a cached `DeclarationRevisionInventory`
when the current load proofs match the proofs a stored record was built from.
It never builds a `ProjectIndex`: the inventory is derived from the assembled
AST and the exact source bytes alone, so a warm hit attaches the stored
inventory with no source re-read and no derivation, and a cold miss derives
and saves without any index construction. `resolve_shallow` and `plan_project`
bypass semantic reuse entirely and their semantic counters stay zero.

The core entry point is `reuse_declaration_revisions_by_plan`, which returns
inventories keyed by plan key. The registry composition proofs still need the
actual union view, so the caller supplies `view_of_plan` even though the
results are plan-keyed; target-local view keys can differ from the union view
for shared-casefold groups, and only the plan key is stable across both.
`reuse_declaration_revisions` is the view-keyed wrapper for full single-target
resolve: it calls the by-plan core and re-keys the results through the
supplied `view_of_plan`.

In a batch resolve (`resolve_many`), the consumer runs once over the union
registry before per-target validation. Successfully assembled units only:
plans whose assembly failed are absent from the registry, and their dependents
are skipped fail-closed through the incomplete-closure check. Each
`LoadedTarget` then carries only its own closure's inventories, keyed by
target-local public view keys, which can differ from the union view for
shared-casefold groups that collide in the union view but are unambiguous
inside one target's closure.

For every planned unit the consumer builds the cheap pre-index
`UnitLoadProofKey` from the canonical `UnitIdentity`, the executor outcome's
exact source snapshot, the plan sidecar, the planner's lookup dependencies as
canonical edges and lookup order, the assembler's per-role companion presence
and content proofs (`CompanionFacts`), the load mode and strict and companion
flags, the full `unit_revision_context` (now living in `ownership.py`) plus
its `compute_revision_context_proof`, and the
`compute_registry_composition_proof` over the full loaded registry view. It
then computes the transitive-closure `UnitInputProof` so a change in any
dependency invalidates every dependent record coarsely.

A `None` or disabled cache handle returns an empty mapping immediately
without proof work or counter changes. A proof construction failure skips the
affected unit fail-closed: a loaded companion present without a content
snapshot, a content proof without its load flag, a missing executor snapshot,
or an inconsistency in the registry view all bypass semantic work for that
unit without failing the project load.

On a cache hit the stored record's inventory is attached directly. On a miss
the consumer re-reads the source bytes, hashes them with `source_snapshot`,
requires SHA equality with the executor outcome snapshot, decodes with
`decode_source_bytes`, strips one leading BOM character exactly as
`parse_source_text` does, derives the inventory from the assembled AST and
the exact context, saves with `analysis_key_digest=None`, and attaches the
derived inventory even when the save returns `False`. Any read, hash, decode,
or derivation failure skips semantic work for that unit without failing the
project load. The miss re-read increments the shared `LoadStatsTracker`
`bytes_read` and `bytes_hashed` counters, so a cold resolve reports real
source re-read bytes alongside the semantic misses and saves.

`ProjectLoader.declaration_revision_inventories` exposes the union-view result
as an immutable mapping from public view key to `DeclarationRevisionInventory`,
filled by `resolve` and `resolve_many` when a semantic cache handle is
attached. For `resolve_many` the keys are union view keys over every
successfully assembled unit; per-target slices with target-local view keys are
on each `LoadedTarget.declaration_revision_inventories`. The mapping is empty
when no semantic cache is attached, when the handle is disabled, and after
`resolve_shallow`.

`SattLineProject.load` attaches the loader's inventories to the project as a
read-only `declaration_revision_inventories` property keyed by public view
key, and `declaration_revision_inventory(unit)` answers one unit's recording.
`SattLineProject.load_many` attaches each successful target's own closure
inventories the same way, keyed by that target's local public view keys; the
`_attach` step filters the supplied mapping to keys that name an attached
unit, so a broader mapping cannot leak extra-target or stale-view recordings.
The property is a load-time snapshot: it is never revalidated against disk,
and the accessor performs no freshness check. `from_programs`, `combine`, and
`load_shallow` leave the mapping empty, as does a load with no semantic cache
handle or a disabled handle. `project_declaration_revisions` still performs
its full source proof on every call and reuses a recording only when the
resolved context exactly equals the recorded context; any difference falls
back to the ordinary derivation path.

## Resolved-access cache

`project/access_cache.py` defines `AccessCache`, a parser-owned signed store
for one resolved-access record per project state, a peer of the semantic cache
under `<cache_dir>/accesses` with its own envelope magic
(`SATTLINE-PARSER-ACCESSES-V1`), HMAC key file (`.accesses-hmac-key`), cache
identity, and schema versions (`ACCESS_CACHE_VERSION` = 1,
`ACCESS_RECORD_SCHEMA_VERSION` = 1, `ACCESS_GATE_SCHEMA_VERSION` = 1). Both
stores share the signed-envelope machinery in `project/_store_envelope.py`.
Entry names join the parser cache identity with the gate listing digest, so a
schema bump makes every older entry unreachable by name.

The serving gate is exact equality of the ordered per-registry listing computed
by `compute_access_gate_listing` in `project/access_gate.py`. Per unit the
listing records the view key, canonical unit key, name spelling, load mode,
exact source path string, body SHA-256 from the recorded source snapshot, the
sidecar fingerprint of the loaded dependency declarations, file, library,
source key, stem, the derived graphics origin triple or absence, the
loaded-graphics flag, and the graphics companion content SHA-256 or absence.
Beyond the per-unit entries the listing records the project's identity-to-view
resolution map exactly (`SattLineProject.identity_views`), including
planning-time alias spellings that `combine` merges, because dependency-name
resolution reads that map and two projects with equal unit entries but
different maps can derive different references. Identical listed inputs plus a
deterministic parser imply identical derivation, so a match is sound by
construction. Anything underivable post-load fails closed to an ordinary miss:
projects built by `from_programs` or `combine` without recorded source
snapshots, missing body or companion snapshots, and ambiguous companion
fold-matching.

Invalidation is coarse by design: any content or metadata change anywhere in
the registry misses the whole record and derivation runs normally. Selective
per-unit reuse remains deferred to the pre-index boundary revalidator.

`ProjectSession` and `ProjectQuerySession` accept optional keyword-only
`access_cache` (a borrowed handle that stays open) or `access_cache_dir` (an
owned handle opened, used, and closed per operation; passing both raises
`ValueError`). At session open the consumer in `project/access_reuse.py` looks
up the record and, on a hit, attaches every unit's cached access tuples through
`ProjectIndex.attach_unit_accesses` all-or-nothing, with no `ScopeBuilder`
context construction and no reference derivation; `ProjectIndex.access_derivations`
counts genuine derivations only, so a warm hit derives nothing. A miss derives
lazily as today and saves the record opportunistically once every loaded unit's
accesses are materialized, so index laziness is preserved. `refresh` resets the
consumer state and runs it again. `ProjectSession.access_reuse_stats` exposes
the frozen per-session counters. No handle is stored on `SattLineProject` and
no module-level handle registry exists.

Residual risk, recorded honestly: a project built by `combine` can merge
recorded source snapshots from two different loads. When both loads recorded a
graphics companion beside the same body, the gate computor fails closed on the
ambiguous fold-matched pairing. But when the two loads read different companion
content at the same path and the merge keeps one snapshot beside a graphics
model parsed from the other load's bytes, the listing records a companion
SHA-256 the loaded model was not derived from, and no post-load check detects
the mis-attribution. The same hole exists for body snapshots: `combine` keeps
the earliest program per identity but merges snapshots setdefault-by-path, so a
combined unit's AST can be parsed from one load's bytes while the listing
records another load's body SHA-256 at the same path. The ambiguity check,
exact listing equality, and signed envelope bound the exposure; they do not
eliminate it.

## Snapshot adapter

`project/snapshot_adapter.py` defines `SnapshotAdapter`, which builds the pure
snapshot key inputs from a loaded `SattLineProject`. Construct it once per
loaded project and call its methods per unit. Every unit and definition input
uses its canonical folded language identity after alias resolution; filesystem
identities, view keys, and display spellings never enter a digest. No loader
wiring or persistent index serialization uses this adapter yet.

| Method | Returns |
| --- | --- |
| `canonical_unit_key(unit)` | The canonical folded language identity (`UnitIdentity` key, CP1252 fold) of `unit` after alias resolution, never a filesystem identity or case-folded view key |
| `dependency_edges_and_order(unit)` | `(edges, order)`: one `DependencyEdgeSignature` per resolved direct dependency in lookup order, plus the tuple of canonical target unit keys in the same order. Declared names that designate no loaded unit are skipped |
| `sidecar_fingerprint(unit)` | The `SidecarFingerprint` of the unit's dependency declarations |
| `revision_inventory(unit, *, unit_kind=UnitKind.UNKNOWN)` | The source-proven `DeclarationRevisionInventory` for the unit |
| `exported_definitions(unit)` | The unit's own exported declaration signatures (records and module types) as `ExportedDefinition` values, each with `dependency_ordinal=0` |
| `referenced_boundary(unit)` | The `ReferencedBoundaryFingerprint` from the unit's actual resolved references and ordered merge-view name lookup |
| `unit_snapshot_key(unit)` | The `UnitSnapshotKey` for the unit |
| `unit_analysis_key(unit)` | The `UnitAnalysisKey` pairing the unit snapshot with its referenced boundary |
| `unit_datecode_digest(unit)` | A SHA-256 over the sorted `(identity_key, effective_datecode)` pairs of every datecode-carrying declaration revision in the unit, or `None` when any such revision is not `trusted_for_reuse` (fail closed). Revisions with `DatecodePresence.NOT_APPLICABLE` (module instances) are skipped |
| `boundary_datecode_digest(unit)` | A SHA-256 over the sorted `(definition_key, effective_datecode)` pairs of every visible exported definition from dependency units, or `None` when any such definition is not `trusted_for_reuse` (fail closed). Own-unit definitions are excluded; they are covered by `unit_datecode_digest` |
| `index` (property) | The project's resolved `ProjectIndex`, constructed on first access |

`unit_datecode_digest` and `boundary_datecode_digest` provide cheap
datecode-based content digests that avoid hashing source text or walking
definition signatures. Datecodes are the authoritative version token: an
unchanged effective datecode proves unchanged content. `unit_datecode_digest`
covers the unit's own declarations; `boundary_datecode_digest` covers the
visible exported definitions from dependency units. Both return `None` (fail
closed) when any contributing revision or definition is not `trusted_for_reuse`,
and callers must treat `None` as "cache bypass" rather than computing a
fallback digest.

Every method that needs source proof fails closed with `StaleProjectError`
when the project's recorded source snapshot is missing, unreadable, or stale,
rather than silently producing an empty proof. `exported_definitions` also
fails closed when an index definition, a revision fact, and the AST node
cannot be joined by source span, when a required span is missing, or when
duplicate span starts make the join ambiguous. Omitting a definition would
silently drop it from the export fingerprint, so these mismatches are reported
instead of proceeding with incomplete data.

Unavailable data stays explicit `UNKNOWN`; `NOT_APPLICABLE` is used only where
the language genuinely has no marker. Records, modules, frame modules, base
pictures, and module type instances carry no privacy marker, so their privacy
is `NOT_APPLICABLE`; only module type definitions carry `PUBLIC` or `PRIVATE`
(the `PRIVATE_` prefix). No formal direction is invented because the language
model has no formal direction field.

Type owner resolution for record fields and module-type formals uses only the
`DATATYPE` namespace in the project index's ordered merge view: the
requester's own records first, then direct dependencies in lookup order, with
shadowing already applied. Module types are invoked rather than used as field
or formal datatypes, so a same-named module type never becomes the owner.
Scalar datatypes and builtin record specs are `BUILTIN`. The `PRIVATE_` marker
is presentation metadata and adds no visibility skip. A type reachable only
through a transitive dependency is `UNKNOWN`, because direct lookup never
borrows through a transitive dependency. Anything the merge view does not
resolve stays `UNKNOWN`; no owner is invented.

`TRUSTED` requires both revision checks (complete range, present datecode, no
conflict, no duplicate) and contract checks (privacy established, every field
and formal type owner established) to pass. When either side fails, the
signature stays `UNTRUSTED` and records the applicable `RevisionFallbackReason`
values.

`referenced_boundary` collects the definition keys the unit's resolved
references actually selected, then builds name lookup entries from the ordered
merge view. Every merge-view entry for a name joins its `candidate_keys` in
merge order, so shadowed alternatives retain their signatures and an edit to a
shadowed definition changes the boundary digest. Own-unit variables,
parameters, fields, and program targets are covered by the unit source hash and
do not become missing exports. Exported-namespace targets require signatures;
external non-exported targets and unresolved target keys remain explicitly
missing so the boundary fails closed. Signatures without explicit revision
trust are also reported on the result.

### Per-unit semantic-site composition

The project index stores semantic call sites per unit in
`_unit_semantic_sites` (keyed by stable unit identity) instead of a global
append-only list. `_resolve_call` returns the resolved call together with its
`SemanticCallSite`, and `_ensure_unit_calls` stores the sites under the unit
key. Generic sites are composed in `_ordered_unit_keys` order for
deterministic output, so repeated or scoped `semantic_facts` queries return
identical results without duplicating sites. The access deduplication key is
shared between per-unit and project-wide finalization through
`_access_dedupe_key`, so the project-wide access tuple equals the deduped
union of per-unit accesses. Declaration node-key mapping has a single writer:
lazy declaration-key collection records only the owner mapping, and the full
context build assigns `_definitions_by_node_id` directly, so lazy and full
builds produce identical keys.

## Dependencies and direct visibility

A dependency sidecar is parsed into a `DependencyDeclarations` model on
`SattLineProgram.dependency_declarations`. Each raw entry exposes the raw line
text and its source span, the extracted logical name, the decoded effective
name, the delivered name after the 100-byte native destination limit, duplicate
occurrences, and normalization facts. Blank and space-only lines are ignored.
Ordinary spaces around a name are trimmed. Known path prefixes for `:`, `/`,
`\`, and `%LIBS%` are removed before lookup while preserving the original and
extracted values; unrecognised legacy separators are not guessed. A line over
100 bytes is truncated on reading, preserving the original text and reporting
the delivered truncated name.

The effective list keeps one entry per folded unit name at its first file
position, and a repeated name does not move its earlier position. Lookup reads
that effective list backwards, so the last listed unique dependency has first
choice. Loading walks dependency edges from the end of the effective list and
still loads the full transitive dependency closure. Direct reference visibility
is narrower: a reference checks the optional system root, then the referencing
unit itself, then its effective direct dependency list in lookup order. A
transitive dependency is loaded and validated as its own unit but is not
directly visible from its dependent's dependents.

One ordered `DefinitionResolver` serves module types, records, reachability,
cycle edges, and validation. Selection takes the requester unit, name,
namespace, and effective list. It checks the optional system root, the
requester's own local declaration, then ordered external units, and returns the
definition, its owning unit, and the dependency entry that supplied it. Results
are typed `SelectionStatus` values: `FOUND`, `MISSING`, or `PRIVATE` when a
caller supplies a privacy predicate. The built-in module-type resolver does not
filter the `PRIVATE_` declaration marker, so a marked definition resolves
through ordered direct visibility like any other. Multiple dependencies never
raise an ambiguity error because order chooses one. Module-type recursion edges
use the selected owner from the same resolver under direct visibility, not the
transitive closure.

## Identity

The project layer keeps several comparisons apart, and conflating them has caused
real bugs. They now have names.

| Identity | Type or rule | Used for |
| --- | --- | --- |
| Unit name in the project view | `str.casefold()`, or `fold_identifier` for every unit of a shared casefold key | `programs()` keys, graph node names |
| Language identity of a unit | `UnitIdentity`, `fold_identifier` (CP1252 table) | artifact resolution, `get`, `__contains__`, the symbol index, the lookup cache key |
| Language identity inside a unit | `fold_identifier` | record, module-type, field, and variable lookup |
| Artifact identity | `ArtifactIdentity`, resolved path compared with `os.path.normcase` | roots, plan keys, the cycle stack |
| Logical spelling | `SattLineProgram.name`, `UnitIdentity.spelling` | what a diagnostic quotes |

Artifact resolution uses the language identity, not Unicode case folding. A
dependency named `STRASSE` never resolves to `Straße.s`, even though
`str.casefold` equates the two: the candidate's stem must match the requested
name under `fold_identifier`. `SourceIndex` is keyed by that identity, the
lookup cache uses the same key (`LOOKUP_CACHE_VERSION` covers the rule), and the
`stat` fallback requires a regular file inside the root. A `str.casefold` match
the language rejects is a missing dependency, never a successful resolution.

`programs()` keys stay `str.casefold`, which keeps every ordinary ASCII name at
the key it has always had. That key is a view key, not the language name table:
two language names that differ outside the CP1252 fold, such as `Straße` and
`STRASSE`, share one. When that happens the shared key names no single unit, so
every unit in the group is keyed by its language identity instead. Every loaded
unit then has one key, none is dropped, and each keeps its own identity in
`get`, the graph, and the symbol index. `get` and `__contains__` accept a view
key as written, and any other spelling must match a loaded unit's name under
`fold_identifier`, so a casefold-only name designates the unit whose language
identity it is and never the unit that happens to share its Unicode fold.
Module-type, record, field, and variable lookup inside a unit use
`fold_identifier` and keep them apart. A filesystem path is never case-folded
unconditionally: `ArtifactIdentity`
resolves it and lets the platform decide, so `/lib` and `/Lib` are two roots on
a case-sensitive filesystem and one directory on Windows.

`UnitIdentity.of(name)` and `ArtifactIdentity.of(path)` are exported for a
consumer that needs the same comparisons, and the top-level package exports the
cached `fold_identifier` key directly. Equality and hashing use the key, so two
spellings of one identity are equal.

The loaded models expose those identities directly: `SattLineProgram.identity`
is the unit's `UnitIdentity`, `SattLineProgram.artifact_identity` is the
`ArtifactIdentity` of its resolved body (or `None` when there is no path), and
`SattLineProject.identity_of(name)` answers with the identity of the unit the
name designates. A consumer should use these, or `UnitIdentity.of`, for every
unit-name comparison. `str.casefold()` is a project view detail, not the
language identity table, and must not replace it for resolution.

### Aliases

One body can be reached under more than one name, for example directly and
through a symlink. The body is planned once, and every spelling that reached it
is kept as an alias, so `dependencies_of` only returns names `get` resolves and
every `graph()` endpoint is also a node. An alias is a name for a unit, not a
second unit: `programs()` still holds one entry per body, and
`get(alias).name` is the spelling that planned the body first. The alias table
is keyed by language identity, so `AliasBase` resolves to the body that
`Base` planned while a casefold-only spelling of either name does not.
`dependencies_of` and `dependents_of` resolve their argument the same way, so a
`programs()` view key, an alias, and a source spelling all designate the unit
they name.

The body is resolved before its sidecar, so a spelling that reaches a body this
load already planned reads no sidecar for that spelling. A sidecar at a
*different* prefix, which is what an alias prefix is, is resolved but never read:
it is reported as `LoadDiagnosticKind.ALIAS_DECLARATIONS_UNUSED`, and its
declarations do not reach the registry. An unreadable file at that prefix is
therefore not a load failure, because the body alone still supplies the unit and
its real sidecar.

A second visit under the prefix the plan already read is not an alias. A diamond
(`Top -> Left/Right -> Base`) and two targets that share a dependency both reach
one library twice, and its sidecar was read on the first visit, so the load
reports nothing. The report compares the sidecar each plan actually read with the
sidecar at the visiting spelling's prefix, not the visit count.

### Folded-name collisions

Two files in one root whose stems fold to one language identity, such as
`Util.s` and `UTIL.s`, are an ambiguity: the language considers them one unit and
the filesystem holds two. The index keeps the first in sorted name order and
records a `NameCollision`; the loader reports
`LoadDiagnosticKind.FOLDED_NAME_COLLISION` naming every file and the winner. Two
loaded units whose names share a project view key are reported the same way.
That shared key names no single unit, so both are keyed by their language
identity: `get`, `programs()`, the index, and the graph see one unit per name,
and a dependent's declared spelling round-trips through `get`. The load still
succeeds: the layout is reported as ambiguous instead of one unit disappearing
without a finding or an edge retargeting at the other unit.

## Cycles

A recursive dependency has no finite load order, so the loader rejects it. The
planner resolves an artifact before it recurses, so the cycle check follows
physical files: when the resolved artifact is already on the active stack, it
raises `DependencyCycleError` with the canonical cycle path, for example
`("alpha", "beta", "alpha")`. The names in the path are the logical names that
formed the loop, folded, because that is what a reader can act on. The ordinary
fold is `str.casefold`; when two units in the path share that key but remain
distinct under the language name table, such as `Straße` and `STRASSE`, each is
shown by its language identity so the loop stays distinguishable. The error is
structural: a cycle inside an unparseable dependency still fails the load.

Following artifacts rather than names matters because two different names for
one body, such as a symlink alias, still form a cycle even though no name
repeats. The diagnostics section of [identity](#identity) names the comparison
each layer uses.

A cycle is identified by its directed node sequence, not by its member set.
Rotations of the same sequence describe the same cycle, so every path is
rotated to start at its smallest node name before it is reported.

`SattLineProject.cycles()` stays available for a project built directly with
`from_programs`: it enumerates the cycles in the declared graph edges.
`SattLineProject.load` never returns one because the loader has already raised.
Enumeration is linear on a DAG because the search is confined to strongly
connected components. It is exponential in the worst case for a dense component
because every elementary cycle is reported.

## Module-type recursion

A module type that instantiates itself, directly or through other module types,
has no finite expansion. After the registry is complete, for each program the
loader builds the instantiation graph over the module types that program can
see and rejects the first cycle with `ModuleTypeCycleError`. A graph node is one
*definition*, identified by its owning program and folded type name, so two
libraries that reuse a name are not merged.

A reference binds to what its own file can directly see. Selection checks the
optional system root, the referencing file's own definition, then the
referencing unit's effective direct dependency list in lookup order, never
through a transitive dependency and never to a definition the referencing unit
cannot resolve. The `PRIVATE_` marker does not hide a module type from that
selection. Module-type recursion edges use the selected owner from the same
ordered resolver. A wrapper that defines `Motor` around a dependency's `Valve`
therefore cannot capture the dependency's `Valve -> Motor` reference, even
though the wrapper is the unit being checked. Only a cycle whose definitions
all lie in the checked unit's closure is reported, so an unrelated closure's
layout cannot fail this one.

The check runs before validation and is not governed by `LoadValidation`, so
`validate=NONE` cannot let a recursive type through. Unused module types in a
loaded dependency are checked
too, because the type itself is structurally invalid. The search stops at the
first cycle it finds, so a dense instantiation graph cannot make rejection
enumerate an exponential number of elementary cycles.

## Sidecars

```mermaid
stateDiagram-v2
    [*] --> Missing: no sidecar in the body's family
    [*] --> Empty: file exists, no names
    [*] --> Present: file exists with names
    Missing --> Elsewhere: a sidecar exists but not beside the body
    Missing --> FamilyMismatch: a sidecar sits beside the body in the other family
    Elsewhere --> Missing: diagnostic only, not paired
    FamilyMismatch --> Missing: diagnostic only, not paired
    Empty --> Present: names added
    Present --> Empty: names removed
```

`SidecarState` distinguishes absent, empty, and present. Conflating absent with
empty would silently drop a dependency chain: a library with an empty sidecar
is still a library whose body was found, while a missing sidecar may indicate a
layout mistake. `SIDECAR_ELSEWHERE` reports a stray file in another directory
without pairing it. `SIDECAR_FAMILY_MISMATCH` reports a sidecar that sits beside
the body but belongs to the other artifact family, for example a `.z` beside a
`.s` body. The stray is found by the body's stem under the language name table,
so `STRASSE.z` is not a stray sidecar for `Straße.s` and the report is
`SIDECAR_MISSING` instead. Neither stray is ever paired.

## Validation scopes

```mermaid
flowchart TB
    A["all loaded files"] --> B["check declaration type bindings"]
    T["targets"] --> R["invoked_moduletypes"]
    R --> M["program key -> invoked module type names"]
    T --> TV["validate each target in full"]
    M --> DV["validate only invoked module types<br/>in each dependency file"]
    TV --> D["diagnostics"]
    DV --> D
    B --> D
```

All scopes check datatype references on record fields, parameters and local
variables, and module-type instance references, including those in unused
declarations and nested modules. A reference resolves through the ordered
selector: the optional system root, the containing file, then its effective
direct dependency list in lookup order, not a transitive dependency, a consumer,
or an unrelated target. Loading still loads the transitive dependency closure.
The finding belongs to the containing file. Builtin datatype typo suggestions
and unknown datatype or module-type names are reported once.

| Scope | Checks in addition to type-reference binding |
| --- | --- |
| `NONE` | None beyond the type-reference binding every scope runs |
| `INVOKED` | Each target in full and transitively invoked module types in dependencies |
| `FULL` | Every loaded file in full |

The unconditional pass does not check executable bodies, initializers or
default expressions, parameter mappings, write checks, or other declaration
rules. Any such checks remain scoped as before. `invoked_moduletypes`
walks the target's module tree, follows every `ModuleTypeInstance` reference
into loaded definitions, and continues through their submodules. Each reference
is selected through the same ordered direct resolver: the optional system root,
the referencing unit itself, then its effective direct dependency list in lookup
order. `PRIVATE_` does not filter that selection. Only reached dependency
module types receive the additional checks. Their containing files'
record definitions still supply their local type shapes, but unrelated record
declarations and base parameters do not receive additional checks merely because
a module type is invoked.

Datecode conflicts keep their existing scope: `NONE` skips them, `INVOKED`
reports them on targets, and `FULL` reports them on loaded files as assembled.

Every finding the loader produces is final. A load is all or nothing, so a
definition can never be missing from a closure that a finding was computed
against: a missing or unparseable artifact raises instead of leaving a program
out. `DATECODE_CONFLICT` compares declarations that did load, and the mapping
and transfer rules see every definition directly visible to their program: the
optional system root, the program itself, and its effective direct dependency
list in lookup order.

## Load failures

A missing or unparseable artifact raises `ProjectLoadError` and its subclasses.
There is no partial project: `SattLineProject.load` either returns a complete
registry or raises. That applies to a configured root that is not a readable
directory, a missing body, an unreadable dependency sidecar, a malformed
companion, and a parse failure in any body the closure reaches. Validation
findings never raise, because they are findings and not load failures.

The error carries the artifact it is about (`path`) and, when the raise site has
the source at hand, the text of the failing line (`source_line`, bounded). A
body parse failure also keeps the parser exception as its cause, so the program,
the dependency edge, the artifact, the line and column, and the parser sentence
all describe the same failure. The CLI renders `path` as the finding's `file`
and `source_line` as its excerpt; it does not re-read the tree to fill them in.

The two structural errors are fatal in the same way: a recursive sidecar chain
and a module type that instantiates itself.

## Datecodes

A module type or datatype declaration shadows a same-named declaration held by a
dependency, so a program and its libraries may carry different revisions without
a finding. A conflict is reported only when one unit declares the same name
itself with two different effective datecodes. The AST preserves the written
datecode, and the effective value reduces values at or above 2,000,000,000 by
that threshold once. Duplicate record and module-type findings are independent
of datecodes. Datecode findings belong to an explicitly selected program, not to
a library import. Ownership comes from the target set, not from discovery order,
so a target that was first reached as a dependency still reports its own
conflict in either target order.

`SL-V057` message formatting and within-unit grouping share the pure helpers in
`sattline_parser.revisions`, so project conflict reporting and revision facts
agree on folded identity and effective datecodes while preserving the
validation scope, report order, first-conflict span, and messages.

### Declaration revision facts

`sattline_parser.project` exposes source-proven declaration revision facts over
a loaded project:

| Name | Signature summary | Returns |
| --- | --- | --- |
| `unit_revision_context` | `(program, *, unit_kind=UnitKind.UNKNOWN, owner_key=None, owner_spelling=None)` | `RevisionUnitContext` from `program.identity` and the shared ownership helpers |
| `project_declaration_revisions` | `(project, unit, *, source_text=None, unit_kind=UnitKind.UNKNOWN, context=None)` | source-proven `DeclarationRevisionInventory` for a loaded unit |

The project helper looks up the unit's `SourceSnapshot` in
`SattLineProject.source_snapshots`, reads the source bytes once, verifies the
recorded size and SHA-256, and decodes them with `decode_source_bytes` so
header, coded-stream, and UTF-8 BOM handling match the parse pipeline. A
supplied `source_text` must equal that decoded text. A missing snapshot,
unreadable path, changed bytes, or mismatched text raises `StaleProjectError`
instead of returning facts for mismatched data. This proof runs on every
call, including calls that reuse a recording. When the load recorded a
declaration revision inventory for the unit and the resolved context exactly
equals the recorded inventory's context, the recorded inventory is returned
instead of deriving again; any difference in unit kind, owner or context
overrides, or display metadata, a missing recording, or a project built
without semantic reuse follows the ordinary derivation path. The core
`declaration_revisions` function derives the same facts from an AST and exact
text without that project proof. Revision identities retain `path_key` for
display and use `qualified_path_key` for matching, with one occurrence index
per same-named sibling scope. Repeated modules under same-named parents thus
have distinct identities for comparison, incremental reuse, and fragment
caching. Records and module types keep their unit-wide duplicate grouping.
See [api.md](api.md#declaration-revision-facts) for the grouping and comparison
rules.

## Models

```mermaid
classDiagram
    class SattLineProject {
        from_programs(programs)
        load(roots, mode, targets)
        load_many(roots, mode, targets)
        load_shallow(roots, mode, target)
        load_stats
        source_snapshots
        get(name)
        programs()
        diagnostics()
        cache_info
        cycles()
        libraries()
        dependencies_of(name)
        dependents_of(name)
        graph()
        invoked_moduletypes(targets)
        identity_of(name)
        index
        semantic_facts
    }
    class SattLineProgram {
        name: str
        code: BasePicture
        graphics: GraphicsModel | None
        distribution_path: Path | None
        distribution: DistributionData | None
        dependencies: tuple[str, ...]
        dependency_declarations: DependencyDeclarations
        format: ProgramFormat
        source_path: Path | None
        deps_path: Path | None
        sidecar: SidecarState
        library: str | None
        resolved_base: Path | None
        diagnostics: tuple[Diagnostic, ...]
        identity: UnitIdentity
        artifact_identity: ArtifactIdentity | None
    }
    class TargetLoadResult {
        target: str
        project: SattLineProject | None
        error: ProjectLoadError | None
        ok: bool
        source_snapshots: Mapping[Path, SourceSnapshot]
    }
    class CacheInfo {
        enabled: bool
        disabled_reason: CacheDisabledReason | None
        ast_hits: int
        ast_misses: int
        lookup_hits: int
        lookup_misses: int
    }
    class LoadStats {
        root_listings: int
        files_stat_ed: int
        sidecar_reads: int
        bytes_read: int
        bytes_hashed: int
        ast_hits: int
        ast_misses: int
        ast_saves: int
        lookup_hits: int
        lookup_misses: int
        lookup_queries: int
        lookup_remembered: int
        semantic_hits: int
        semantic_misses: int
        semantic_saves: int
        semantic_corrupt_records: int
        semantic_version_mismatches: int
        semantic_stale_candidates: int
        discovery_seconds: float
        parse_seconds: float
        ast_read_seconds: float
        ast_signature_seconds: float
        decode_seconds: float
        ast_save_seconds: float
        freeze_seconds: float
        copy_freeze_seconds: float
        assembly_seconds: float
        validation_seconds: float
    }
    class ProjectLoadSession {
        roots
        mode
        strict
        lookup
        companions
        lookup_cache
        ast_cache
        fragment_cache
        semantic_cache
        sidecar_cache
        closed
        flush()
        close()
        invalidate()
    }
    class DistributionData {
        version: str
        versions: tuple[str, ...]
        sections: tuple[DistributionSection, ...]
        source_code_systems: tuple[DistributionTarget, ...]
        executing_systems: tuple[DistributionTarget, ...]
        owner_declarations: tuple[DistributionTarget, ...]
        version_family: DistributionVersionFamily
        facts: tuple[DistributionFact, ...]
        messages: tuple[DistributionMessage, ...]
        has_executing_system: bool
    }
    class DistributionTarget {
        kind: str
        name: str
        attributes: tuple[tuple[str, str], ...]
        role: DistributionTargetRole
        written_download: str | None
        effective_download: str | bool | None
        effective_download_setting: DistributionDownloadSetting | None
        download_defaulted: bool
        recognised_kind: DistributionSystemKind | None
        name_byte_length: int
    }
    class DependencyDeclarations {
        entries: tuple[DependencyEntry, ...]
        effective
        lookup_order
    }
    class DependencyEntry {
        text: str
        span: SourceSpan
        logical_name: str
        decoded effective name
        delivered name after 100-byte limit
        duplicate and normalization facts
    }
    class DependencyGraph {
        nodes: tuple[str, ...]
        edges: tuple[tuple[str, str], ...]
    }
    class ProjectIndex {
        definition(key)
        definitions_of(name)
        definitions_by_suffix(suffix)
        definitions_at(file_key, line, column)
        references_to(key)
        references_at(file_key, line, column)
        usages_of(name)
        defined_names()
        calls_by_name(name)
        calls_by_file(file_key)
        target_view(unit)
        target_visible_definitions(unit)
        ordered_merge_view(unit)
        module_tree(unit)
        loading_closure(unit)
        type_graph(unit)
        storage_inventory
        storage_inventory_for(unit)
        expanded_module_instances(unit)
        storage_locations(unit)
        unresolved_storage(unit)
        instance_calls
        semantic_facts
        journal_facts
        event_facts
        semantic_call_relationships
    }
    class ResolvedDefinition {
        key
        owner
        namespace
        name
        kind
        datatype
        module_path
        display_path
        field_path
        file
        library
        source
        span
        initializer
        modifiers
    }
    class ResolvedReference {
        owner
        source
        file
        library
        kind
        text
        state
        line
        column
        length
        module_path
        target_key
        unresolved_reason
        origin
    }
    class ResolvedCall {
        owner
        source
        name
        target
        signature
        call_kind
        line
        column
        length
        module_path
        argument_facts
        unresolved_reason
        origin
        instance_path
    }
    class OrderedMergeView {
        target
        owners
        entries
        selected
    }
    class ModuleTree {
        root
        nodes
    }
    class StorageInventory {
        instances
        locations
        unresolved
        opsave_locations
    }
    class ExpandedModuleInstance {
        unit
        path
        kind
        moduletype_name
        status
        parameter_bindings
    }
    class StorageLocation {
        unit
        program
        library
        storage
        qualified_path
        module_path
        variable_path
        field_path
        datatype
        modifiers
        const
        state
        definition_key
        alias_paths
    }
    class StorageUnresolvedFact {
        unit
        path
        kind
        reason
        detail
    }
    class TargetView {
        lookup_datatype(name)
        lookup_moduletype(name)
        visible_definitions
        merge_view
    }
    class ProgramFormat {
        mode: LoadMode
        code_ext: str | None
        graphics_ext: str | None
        deps_ext: str | None
        distribution_ext: str | None
    }

    SattLineProject --> SattLineProgram
    SattLineProject --> DependencyGraph
    SattLineProject --> ProjectIndex
    SattLineProject --> CacheInfo
    SattLineProject --> LoadStats
    SattLineProject --> ProjectLoadSession
    ProjectIndex --> ResolvedDefinition
    ProjectIndex --> ResolvedReference
    ProjectIndex --> ResolvedCall
    ProjectIndex --> TargetView
    ProjectIndex --> OrderedMergeView
    ProjectIndex --> ModuleTree
    ProjectIndex --> StorageInventory
    StorageInventory --> ExpandedModuleInstance
    StorageInventory --> StorageLocation
    StorageInventory --> StorageUnresolvedFact
    TargetLoadResult --> SattLineProject
    SattLineProgram --> ProgramFormat
    SattLineProgram --> DependencyDeclarations
    SattLineProgram --> DistributionData
    DependencyDeclarations --> DependencyEntry
    DistributionData --> DistributionSection
    DistributionData --> DistributionTarget
    DistributionData --> DistributionFact
```

`SattLineProject` keys programs by view key internally while preserving the
caller's original spelling on `SattLineProgram.name`. The view key is
`str.casefold()`, except for the units of a shared casefold key, which use their
language identity instead. `get`, `__contains__`, `dependencies_of`, and
`dependents_of` are case-insensitive under the language name table.
`dependencies_of` returns the declared spelling in declaration order, and
`dependents_of` returns each dependent's declared spelling in load order, so a
name either method returns can be passed back to `get`.

`SattLineProgram.dependency_declarations` carries the raw and effective
dependency model: every raw sidecar entry with its raw text, source span,
extracted logical name, decoded effective name, delivered name after the
100-byte native limit, duplicate and normalization facts, the effective list
with one entry per folded name at its first file position, and the reversed
lookup order. See
[dependencies and direct visibility](#dependencies-and-direct-visibility).

A `DependencyGraph` resolves a name by its exact node key first, then by the
casefolded spelling, then by the language identity, so a unit keyed by its
identity is reachable under any of its spellings.

`graph()` returns every declared edge. In a loaded project every declared
dependency is also loaded, because a missing one fails the load. A project
assembled directly with `from_programs` may declare an edge to a program it does
not hold; the graph keeps that edge, because it describes the declared structure,
not just the resolved closure.

### Snapshot

A project owns an immutable snapshot. `load` freezes the trees the loader
produced in place; `from_programs` deep-copies first, so the caller keeps
ownership of the tree it passed in. Freezing replaces every reachable list with
a tuple, every mapping with a read-only mapping, and locks every mutable model
node. Assigning a field or appending to a container on an attached tree raises.

The snapshot is what makes the lazy index safe: `project.index` cannot go stale
because the tree it was built from cannot change. Build a new project if the
source changed.

`SattLineProject.validation_context` returns the owner-aware
`ValidationLoadContext` attached to the snapshot. A load shares one context
across assembly, every target validator, and all `load_many` targets; a
`from_programs` snapshot creates one lazily when the property is first read.
The context caches builtin record definitions, unit declarations, owner-keyed
record definitions, unit visibility contexts, and origin-to-owner mappings, with
no process-global mutable cache. Ambiguous origins resolve to no owner instead
of leaking a definition between units or libraries. The shared builtin record
catalogue is immutable and read-only.

## Resolved introspection

`SattLineProject.index` is a resolved `ProjectIndex` over the immutable snapshot.
It builds definition, reference, call, module tree, access, storage, semantic,
and instantiation families lazily on first access and caches each family for the
lifetime of the project. Unit-scoped accessors
`definitions_for(unit)`, `references_for(unit)`, `calls_for(unit)`,
`accesses_for(unit)`, `module_tree(unit)`, `type_graph(unit)`,
`scope_graph(unit)`, and the scoped storage, semantic, instantiation, and
parameter-binding queries build only the unit contexts they need, including the
dependency closure those facts resolve through. Query methods accept an optional
`unit` to build only that unit's family data and an optional positive `limit` to
return a sorted prefix after filtering. `ensure_family(family, unit=...)`
uses the same cache entries that the unit-scoped queries use.
`definitions_by_suffix` answers from a folded reverse suffix index with a cached
result key for repeated folded queries. `definitions_at`, `references_at`, and
`accesses_at` use sorted per-source location indexes with line bisection while
preserving canonical order and multiplicity for spans sharing a line or source.
Reference, call, and access queries collect from only the selected units, apply
filters and limits while collecting, and keep unresolved entries, deduplication,
ordering, and call signature data. Unit-scoped query methods do not force
project-wide definitions, references, calls, or accesses finalization; calls
without `unit` on `definition` and `defined_names` build the project-wide
definitions and references families. The all-unit aggregates and `module_trees()`
merge the same cached unit results when read, and a unit-scoped result equals
the filtered all-unit projection. `ProjectIndex.programs_by_unit()` returns a
read-only mapping from unit key to loaded program without building definitions,
references, or any resolved family; fact and query commands use it as a
lightweight unit catalog. Storage expansion resolves dependency type graphs
through a cached per-unit type-graph builder and computes declaration keys
through a pruned declaration-only walk instead of forcing full unit contexts,
so units that only supply module-type declarations or datatype fields are not
given scope graphs, references, or calls. Module-type reachability traverses
submodule containers directly and caches each unit's result. Accessing the
index or definitions never expands storage or computes semantic facts.
Rebuilding an index from the same snapshot yields the same declaration keys and
ordered fact tuples, and reading `project.index` again returns the same object.
The index shares the ordered `DefinitionResolver` pair and `ScopeBuilder`; it
has no second resolver and no process-global cache.

```mermaid
flowchart LR
    P["SattLineProject.index"] --> I["ProjectIndex"]
    I --> D["definitions_of / definitions_by_suffix / definitions_at"]
    I --> R["references_to / references_at"]
    I --> C["calls_by_name / calls_by_file"]
    I --> V["target_view / ordered_merge_view"]
    I --> M["module_tree"]
    D --> RD["ResolvedDefinition"]
    R --> RR["ResolvedReference"]
    C --> RC["ResolvedCall"]
```

A `ResolvedDefinition` carries a stable `key` built from the owning unit,
namespace, declaration identity (kind and folded name), module and field path,
and declaration ordinal. It also carries `name`, `kind`, the effective
`datatype`, `module_path`, `display_path`, `field_path`, `file`, `library`,
`source`, `span`, `initializer`, and active `modifiers`.

| Definition kind | Declaration |
| --- | --- |
| `PROGRAM` | the unit itself |
| `DATATYPE` | a record declaration |
| `MODULETYPE` | a module-type declaration |
| `PARAMETER` | a module parameter |
| `VARIABLE` | a local variable or generated sequence variable |
| `FIELD` | a record field, including a lazily registered builtin record field |

Builtin record fields are resolved through the same declaration model when a
reference reaches one, such as a generated SFC sequence field. A builtin field
definition has the stable `<builtin>` owner, its record name and `TypeDef:`
module path, and the field's datatype, so the reference has a real
`target_key` instead of resolving only through datatype inference.

A `ResolvedReference` carries the source identity (`source`, plus `file` and
`library`), original-source `line`, `column`, and `length`, written `text`, the
optional `state` suffix, `module_path` and `module_context`, and either a
selected `target_key` or a typed `UnresolvedReason`. Reasons distinguish no
selected owner, unknown field, unknown datatype, and an unknown call rule.
Ordered lookup never creates an ambiguous result: two
dependencies with the same definition name keep the order winner. References
come from every `VarRef`, datatype reference, and `ModuleTypeInstance`. Graphics
references and calls from parsed graphics expressions join only when the binding
span and the graphics companion origin are both known.

| Reference kind | Node |
| --- | --- |
| `VARIABLE` | a simple `VarRef` |
| `FIELD` | a dotted `VarRef` or graphics path reference |
| `MODULETYPE` | a `ModuleTypeInstance` |
| `DATATYPE` | a custom record datatype on a declaration |

A `ResolvedCall` carries the written `name`, selected canonical `target`, the
resolved builtin `signature`, `call_kind` (`FUNCTION`, `PROCEDURE`, or
`UNKNOWN`), source location, `module_path`, `span`, `origin`, a typed
`unresolved_reason`, and `argument_facts` with position, argument kind,
inferred datatype, documented direction, literal value, selected reference key,
text, and span. An unknown call name is `UNKNOWN_RULE` rather than a guessed
missing builtin.

| Query | Result |
| --- | --- |
| `definition(key, *, unit=None)` | declaration with the stable key, optionally only in one unit |
| `definitions_of(name, *, kind=None, unit=None, limit=None)` | declarations with that folded name |
| `definitions_by_suffix(suffix, *, kind=None, unit=None, limit=None)` | declarations whose folded name or display path ends with the suffix |
| `definitions_at(file_key, line, column=None, *, unit=None, limit=None)` | declarations whose span covers the position |
| `references_to(key, *, unit=None, limit=None)` | references selected to the declaration key |
| `references_at(file_key, line, column=None, *, unit=None, limit=None)` | references whose span covers the position |
| `calls_by_name(name, *, unit=None, limit=None)` | calls whose written name matches the folded name |
| `calls_by_file(file_key, *, unit=None, limit=None)` | calls in the source file |
| `usages_of(name, *, kind=None, unit=None, limit=None)` | references whose written text matches the name |
| `defined_names(*, kind=None, unit=None, limit=None)` | defined spellings, first spelling per folded key |
| `accesses_to(key, *, unit=None, limit=None)` | accesses whose selected target is the declaration key |
| `accesses_by_role(role, *, unit=None, limit=None)` | accesses with the given role |
| `accesses_by_file(file_key, *, unit=None, limit=None)` | accesses in the source file |
| `accesses_at(file_key, line, column=None, *, unit=None, limit=None)` | accesses whose span covers the position |
| `writes_for(key, *, unit=None, limit=None)` | accesses to the key that write or read-modify-write it |
| `reads_for(key, *, unit=None, limit=None)` | accesses to the key that read or read-modify-write it |

Results sort by unit key and source offset, then the stable declaration key, and
are deduplicated. Position queries accept the library-qualified file key, a bare
file name, a stem, or a unit name. `references_to` reads only the target key, so
a consumer can answer usages without rescanning source text. Every query with
`unit` builds only that unit's context and the dependency contexts its
resolution needs. A positive `limit` applies after filters and sorting, and a
non-positive or non-integer limit raises `ValueError`. Unit-scoped query methods,
including `definition(key, unit=...)` and `defined_names(unit=...)`, do not
finalize project-wide families; `definition(key)` and `defined_names()` without
`unit` build the project-wide definitions and references families. Reference
queries retain unresolved entries, call queries retain unknown signatures and
never drop unresolved calls, and repeated queries reuse cached unit families.
`references_to` and `accesses_to` select the target owner unit and the units
whose dependency lookup closure reaches that owner, including transitive owners
reached by nested field chains; builtin targets may be referenced from any
loaded unit.

### Target view and ordered merge

`ProjectIndex.target_view(unit)` returns a `TargetView` implementing the
target-view protocol (`lookup_datatype`, `lookup_moduletype`). Selection checks
the target unit itself and its effective direct dependency list in lookup order.
The transitive loading closure never grants direct visibility, and
`ProjectIndex.loading_closure(unit)` exposes that closure separately as a set of
unit keys.

`TargetView.visible_definitions` returns the winning definitions visible to the
target, and `ProjectIndex.ordered_merge_view(unit)` returns an `OrderedMergeView`
over the target's own definitions followed by record and module-type definitions
from each direct dependency in lookup order. A later declaration with the same
namespace and folded name stays in the view as a shadowed entry carrying the
winning key in `shadowed_by`. The `PRIVATE_` marker is preserved as definition
metadata and does not hide a module type from the merge. `OrderedMergeView.selected`
returns winners only, matching the ordered resolver.

Record-field traversal keeps the resolved declaration and its owning unit
throughout nested records. When a field's datatype names a record, that name is
resolved in the defining unit's ordered visibility, not by falling back to a
same-named record visible at the referencing program. The same graph therefore
answers reference resolution, expression datatype inference, and journal layout
construction with one owner-aware record.

### Module tree

`ProjectIndex.module_tree(unit)` returns a `ModuleTree` whose pre-order traversal
yields the unit root, nested single and frame modules, record and module-type
definitions, their variable and field definitions, and module-type instances.
Each `ModuleNode` carries its kind, name, full `path`, display path, owner,
source `origin`, and a `definition_key` or resolved instance `target_key`.
Record and module-type definitions use synthetic `TypeDef:<name>` path segments,
so a record field path is distinct from a runtime module path. Instances are
`INSTANCE` nodes, not definitions, and project runtime navigation paths are not
treated as ordinary declarations.

### Resolved access roles

`ResolvedReference` carries an `access_role` and derived `role` and `mode`
properties. `ProjectIndex.accesses` exposes the same occurrences as
`ResolvedAccess` values with owner, program, source identity, location,
module path, kind, written text, optional state suffix, `AccessRole`,
`AccessMode`, target key or unresolved reason, and origin. `AccessRole` values
are `READ`, `WRITE`, `READ_WRITE`, `OUTPUT_ARGUMENT`, `MAPPING_TARGET`,
`MAPPING_SOURCE`, `STATE_READ`, and `GRAPHICS_REFERENCE`; `AccessMode` is
`READ`, `WRITE`, or `READ_WRITE`. Assignment targets are writes, direct
arguments of builtin `out` or `inout` parameters are output arguments, mapping
targets and sources keep their binding role, a state-suffixed read is a state
read, and authoritative graphics references are graphics references. Output
arguments use write mode for `out` and read-write mode for `inout`. Queries are
`accesses_for(unit)`, `accesses_to(key, *, unit=None, limit=None)`,
`accesses_by_role(role, *, unit=None, limit=None)`,
`accesses_by_file(file_key, *, unit=None, limit=None)`,
`accesses_at(file_key, line, column=None, *, unit=None, limit=None)`,
`writes_for(key, *, unit=None, limit=None)`, and
`reads_for(key, *, unit=None, limit=None)`; results sort deterministically,
filters and positive limits apply before returning the sorted prefix, and
unknown units raise `KeyError` like the other scoped queries.

### Module instantiation graphs and parameter bindings

`ProjectIndex.moduletype_instantiation_graph(unit=None)` returns the static
`ModuleInstantiationGraph` over loaded program roots and module-type
definitions. Its `ModuleInstantiationNode` values identify a root or module type
with a stable key, kind, owning unit, program, definition key, module path, and
source span. `ModuleInstantiationEdge` values record every written module-type
instance reference with its source and target keys, instance and module-type
names, module path, display path, resolved flag, `InstantiationStatus`, typed
`UnresolvedReason`, cycle marker, and span. Missing and cyclic references
remain in the graph with their reason instead of disappearing; a
unit scope restricts the graph to that unit's root and the definitions reachable
from its resolved instances. `ProjectIndex.instantiation_graph(unit=None,
budget=None)` and its `module_instantiation_graph` alias return the concrete
expanded graph derived from storage expansion, with one node per program,
module, frame, or module-type instance and edges from parent paths to child
paths, including expanded unresolved facts and bindings.
`ProjectIndex.parameter_bindings(unit=None, instance_path=None, formal=None,
unresolved_only=False, budget=None)` returns `ResolvedParameterBinding` values
from expanded instances, preserving expansion order and exposing status, reason,
and `unresolved_reason` for every binding. `SattLineProject` forwards
`instantiation_graph`, `moduletype_instantiation_graph`, `parameter_bindings`,
and `semantic_facts_for`.

`invoked_moduletypes(programs, targets, *, lookup_dependencies=None, resolver=None)`
is exported from `sattline_parser.project`. It returns the module types each
unit actually reaches, which is why a dependency file is validated only for the
parts a target invokes. Its keys are the mapping keys the caller supplied (the
loader passes plan keys), its values are module-type names folded with
`fold_identifier`. `lookup_dependencies` maps each program key to its effective
direct dependency keys in lookup order; when omitted, the effective direct
dependencies are derived from each program's `dependency_declarations`.
`resolver` lets the loader pass the shared `DefinitionResolver` it already uses
for validation and cycle analysis. See [validation scopes](#validation-scopes).

`SattLineProject.invoked_moduletypes(targets=None)` is the same walk over the
project's own view keys, so a consumer does not need to rebuild the key space.
It follows resolved dependency edges, including an alias spelling, through the
same direct lookup mapping, and every selected target appears in the result
with an empty set when it reaches no module types. Pass target names, or omit
them to treat every loaded unit as a target.

### Journal and event semantic facts

`ProjectIndex.semantic_facts` carries policy-free semantic relationships over
resolved calls, records, storage offsets, and aliases.
`SattLineProject.semantic_facts` forwards to the same object. On the index, the
facts are also reachable as `journal_facts`, `event_facts`, and
`semantic_call_relationships`; those three accessors are index properties, not
attributes of `SattLineProject`. Every relationship states a `read`, `write`,
`registration`, `containment`, `resolution`, or `constraint` fact; none carries
a finding, severity, or rule verdict. The builder runs once with the index over
the same scopes, type graph, and `DefinitionResolver`, with no second resolver
and no process-global cache.

The journal facts are:

| Fact | Meaning |
| --- | --- |
| `JournalCallLayoutFact`, `JournalLayoutComparisonFact` | Ordered scalar record components and resolved datatypes by position. Renames are ignored, count and type mismatches are incompatible, and reordering equal datatypes stays compatible. `compare_journal_layouts(left, right)` compares two `JournalRecordLayout` values directly |
| `JournalTagFact`, `journal_tag_identity(text)` | A case-sensitive, 32-byte space-padded journal tag key, separate from identifier folding. Names beyond 32 bytes carry `beyond_limit=True` |
| `JournalTagIndexFact` | Tag-index state for `-1`, `0`, positive, and below `-1`, with name-lookup and bypass flags and whether a successful write may update a negative index argument. `argument_key`, `storage`, and `JournalFacts.tag_index_uses_for` expose shared indexing |
| `JournalFilteredReadFact` | Key containment in destination record storage using resolved offsets and alias identity, destination key reads before replacement, and status write on failure. `JournalEffectFact` records the ordered effects |
| `JournalChannelEffectFact` | Separate channel-status and explicit-status effects for open, write, read, and close, including channel status updates through input-declared arguments |
| `JournalActionFact` | Distinct dictionary-tag actions: a dictionary read through a string destination is supported, a dictionary write is rejected, and other reads and writes stay ordinary actions |
| `JournalIdentity`, `JournalAssociation` | Journal calls are associated by resolved journal node and journal name, else by channel storage identity, together with the tag identity. Different journals with the same tag are not compared, the same journal is compared across owning units, and an uncertain association stays explicitly `UNRESOLVED` |

The event facts are:

| Fact | Meaning |
| --- | --- |
| `EventConditionNameFact` | Definition-name character rules (`_`, letters, digits, `$` allowed after the first character), 30-byte limit, and case-sensitive registration comparison. An unresolved name variable leaves `name` unknown and keeps the written reference separately in `written`; only a resolved constant string forms a registration key. Duplicate registered names fail separately in `EventRegistrationFact` and `EventFacts.duplicate_failures` |
| `EventValueConstraintFact` | Class clamps below 1 to 1, severity clamps to `0..127`, time filter accepts `0..3600` seconds and converts to milliseconds, type accepts `1..6`, and an invalid initial state becomes 2. Invalid inputs carry `EventFailureFact` outcomes |
| `EventTriggerFact` | Trigger actions 1 activate/create, 2 deactivate, and 3 acknowledge; other values are invalid. Dynamic creation accepts only event types 1, 3, and 5. Missing events may be deactivated or acknowledged without error |
| `EventDefinitionFact`, `EventObjectCallFact` | A definition registers monitored, old-monitored, state, transition-time, text, and object variables with their resolved storage. Later event-object calls link back to the definition and expose hidden reads and updates. Resolved storage identity matches first; declaration identity is only an unambiguous fallback when storage identity is unavailable |
| `EventPendingTimeFilterStatusFact` | Status code `700` as the named meaning `pending-time-filter`, not a policy verdict |
| `InteractorEventPropertiesFact` | Typed text, tag, severity, and class values in native order, with `COMPLETE`, `PARTIAL`, and `NONE` group presence |
| `EventQueueOutputLayoutFact` | The positional `EventQueueItem` output layout, expanding `Time` into two integer components (`Date` and `Time`) and keeping the separate `OverFlow` boolean output |

The public fact types and helpers are exported from `sattline_parser.project`.


### Instance-aware semantic facts and expanded storage

A module-type definition is a template, not one executed call site. The index
builds an instance-aware semantic view by walking each concrete module-type
invocation and specializing the calls written in its body. Parameter mappings
are followed through caller aliases, so argument datatypes, literal values,
storage identities, and reference targets are concrete for each invocation,
including complex expressions over mapped formals. Module-type body assignments
are collected under the concrete instance path with their control-flow ranges,
so instance journal tags and event calls see the values assigned in that
invocation. `ResolvedCall.instance_path` names the invocation path of a
specialized call;
`ProjectIndex.instance_calls` and `SemanticFacts.instance_calls` expose those
concrete calls. Journal and event facts run over the specialized calls instead
of treating an unbound module-type formal as a call argument, so two
invocations of the same generic journal module can report different record
layouts, tags, and destination datatypes. The ordinary `ProjectIndex.calls`
keeps the declaration-site call once for source introspection.

`ProjectIndex.storage_inventory` exposes expanded storage facts over the same
snapshot. `StorageBudget` carries validated `max_depth`, `max_instances`,
`max_locations`, `max_calls`, `max_assignments`, and `max_code_blocks` limits,
with `DEFAULT_STORAGE_BUDGET` as the default. `build_storage_expansion` and
`build_storage_inventory` accept `targets` (unit keys or mapping keys) so only
those roots expand, plus a `budget` and an optional `StorageExpansionScope`, and
`StorageExpansion.budget_exhausted` reports whether a subject limit fired.
`ProjectIndex.storage_expansion(unit=None, budget=None, scope=None)` returns the
full expansion, scoped to one unit or all units. A scoped expansion without an
explicit budget is cached by unit and scope for the immutable index lifetime;
an explicit budget always builds a fresh expansion. `storage_inventory_for`,
`expanded_module_instances`, `storage_locations`, and `unresolved_storage`
accept the same optional budget and scope. A target-scoped expansion spends its
own budget instead of sharing one global budget with every loaded unit, and each
exhausted limit emits an explicit `expansion-limit` unresolved fact.

`StorageExpansionScope` narrows one expansion to a selected subject without
turning sibling or ancestor expansion into budget failures. `paths` names
absolute runtime paths whose subtrees are the subject. Ancestor paths expand as
non-budgeted support context so alias canonical paths stay stable, depth is
measured relative to the subject root, and only subject expansion spends the
budget. `moduletype_key` with an optional `relative_path` scopes a module-type
definition by expanding every matching concrete instance and selecting the
relative subtree under each instance path. Paths outside the subject are pruned
rather than reported as unrelated budget exhaustion.

| Type or query | Meaning |
| --- | --- |
| `ExpandedModuleInstance` | One concrete program, single-module, frame, or module-type invocation, with its fully qualified `path`, `kind`, resolved `moduletype_name`, target status, parameter bindings, and source span |
| `ResolvedParameterBinding` | One selected mapping formal resolved through caller aliases, with formal datatype, source kind and text, final source storage, effective datatype, literal value, status, reason, and alias depth |
| `StorageLocation` | One unique effective leaf storage location, keyed by its `StorageIdentity`, with unit and program keys, library, fully qualified path, root variable path, field path, datatype, effective modifiers, `const`, `state`, declaration key, and every qualified alias path. `opsave`, `identity`, `display_path`, and `field_offset` are derived properties (`opsave` is true when `opsave` is in `modifiers`) |
| `StorageUnresolvedFact` | One explicit coverage gap: an unknown module type, module-type or record cycle, unresolved parameter or source, unknown datatype or field, an unmodeled record shape, or an expansion budget limit |
| `StorageInventory` | The ordered `instances`, `locations`, and `unresolved` tuples plus `opsave_locations` |
| `storage_inventory_for(unit)`, `expanded_module_instances(unit)`, `storage_locations(unit)`, `unresolved_storage(unit)` | The same facts restricted to one loaded unit, raising `KeyError` for an unknown unit |

Sibling instances with the same label keep distinct runtime paths. Later
occurrences use `#2`, `#3`, and so on in declaration order, skipping names
already in use. The instance name retains its original spelling.

Record fields expand iteratively down to scalar leaves. Cycle detection uses
both the defining unit and the folded record name. A root variable and
its fields keep the resolved declaration key while each leaf gets a distinct
effective identity, such as separate product paths under one campaign record
that reference the same field declaration. Effective modifiers combine the
root declaration, alias formals, and fields along the path, so a leaf is
marked `OpSave` when any declaration in that storage path persists it; merged
alias locations also combine `const`, `state`, datatype, and declaration key
consistently with those modifiers. Two formals that alias one actual storage
resolve to the same `StorageIdentity` and merge into one location with both
qualified paths in `alias_paths`; the inventory never counts the same storage
twice because of an alias. A frame expands its local variables and module code
under its runtime path while remaining transparent for scope lookup and nested
module paths. Module and record expansion is iterative and bounded by hard
depth, instance, location, call, and assignment budgets; exceeding a budget
reports an unresolved `expansion-limit` fact instead of expanding without
bound. A module-type expansion that cannot resolve a definition or would
recurse reports an unresolved fact instead of inventing storage.

`ProjectIndex.type_graph(unit)` returns the public owner-aware `RecordGraph` for
a loaded unit. The graph resolves record and field lookups with explicit unit
and library ownership, distinguishes declared, builtin, fieldless, opaque, and
untranscribed shapes, derives modifiers through one shared helper, and reports
ambiguous duplicates through explicit candidates. Missing fields on known shapes
are unresolved, while field access on unknown or opaque shapes is unproven. The
same resolved declaration and owning unit answer ordinary references, expression
datatype inference, and journal layouts; `ProjectIndex._type_graph(unit)` keeps
the canonical internal graph for internal consumers.

Leaf expansion is shared through `sattline_parser.semantics.expand_leaf_paths`.
Storage expansion and the legacy `TypeGraph` leaf helpers route through that
core, and storage maps expansion issues onto its existing
`StorageUnresolvedReason` values and budget limits. Storage expansion keeps
terminal locations for fieldless, empty, opaque, unknown, and cyclic shapes.
Two adapters remain outside the core: `validation/mapping_storage.py` walks
mapping segments and `project/semantic_facts.py` builds journal layout
components. Both share the canonical graph. Journal layout conformance and the
mapping field walker boundary over nested, fieldless, opaque, ambiguous, cyclic,
unknown-record, and unknown-field shapes are pinned by tests against public
leaf expansion.

`ProjectIndex.scope_graph(unit)` returns the public owner-aware `ScopeGraph` for
a loaded unit. It wraps the same `ScopeBuilder`, record graph, and mapping
resolver used by validation; lookups return shared outcomes for missing names,
boundary blocks, inactive mappings, broken aliases, alias cycles, missing module
types, and `GLOBAL` top, cycle, capability, source, and field failures.
`ProjectIndex._lookup_global` routes through the shared `resolve_global`
resolver, and `VisibleDefinitions` uses later-entry precedence matching ordered
visibility. Storage expansion reuses the canonical scope helpers, mapping
builder, and alias and `GLOBAL` resolvers, while its runtime-expanded scopes
keep manual sibling-path disambiguation and budget accounting; conformance tests
compare public scope resolution against parameter bindings and expanded storage
sequences.

### Concrete instance scopes and occurrences

`ConcreteInstanceScopes` projects one immutable `StorageExpansion` into
read-only concrete runtime scopes. Reach it through
`instance_scopes(project_or_index, *, unit=None, budget=None, scope=None)`, a
`SattLineProject` or `ProjectIndex` `instance_scopes(...)` method, or
`ConcreteInstanceScopes.from_expansion(expansion)` for a parser-built
expansion. The projection adds no second resolver: each concrete scope wraps
the expanded runtime lexical scope, its record graph, and its caller chain
created by storage expansion.

| Query | Result |
| --- | --- |
| `scopes`, `scope_at(instance_path)` | Concrete scopes in expansion order, or an explicit `InstanceScopeResolution` with a resolved scope or the unresolved instance status |
| `resolve_variable(instance_path, reference)`, `resolve_global(instance_path, source)` | `InstanceVariableResolution` with the selected declaration key and owner, effective storage identity, folded and source-spelled field path, datatype, mapping and `GLOBAL` provenance, alias chain and depth, literal value, owning unit, display path, and qualified reference path |
| `resolve_mapping(instance_path, formal, occurrence_index=None)` | `InstanceBindingResolution` with the formal declaration, effective source storage and display path, written mapping source text, literal value, target and source field paths, owning unit, and matching `ResolvedParameterBinding` |
| `occurrences(instance_path=None, *, unit=None)` | Ordered `InstanceOccurrences` over expanded code blocks, with separate reference, assignment, and call projections |

`ConcreteInstanceScope` exposes the concrete lexical scope, declarations,
parameters, mappings, record graph, and parameter bindings, plus the same
resolution methods for its own instance. Instance paths accept a string with
slash or dot separators or a segment sequence and match under the language
fold. `instance_path` filters select a path prefix.

Resolution results preserve shared `ResolutionOutcome` kinds and reasons,
unresolved facts from the expansion, mapping display paths, literal source
text, `GLOBAL` climbs through concrete caller scopes, and frame and module
boundary behavior. Occurrence calls and assignments are the exact expansion
nodes admitted by `StorageBudget` call and assignment limits, ordered by code
block expansion order and AST walk order; references walk the expanded code
blocks in that same order. Recursive module-type cycles and budget limits stay
explicit unresolved facts and produce no invented scopes or occurrences.

Frame scopes resolve their own declarations through the expansion's frame
storage and mapping rules, including frame-local storage identities and mapped
frame parameters; `GLOBAL` resolution continues to climb concrete caller scopes
and skip frames as the language rule requires. Parameter bindings are populated
for scoped support ancestors as well as subject instances.

Default and scoped expansions and their wrappers are cached on the owning
`ProjectIndex` for that index lifetime and are never shared across projects.
An explicit `StorageBudget` always builds a fresh expansion and wrapper. A
wrapper built directly from an expansion lives for the wrapper and cache
results are per wrapper; a manually assembled expansion without parser-captured
runtime scope data raises `ValueError` instead of falling back to partial data.

### Journal identity, event storage, and assignment control flow

Journal layout comparisons keep calls associated with a resolved journal
identity. The journal node and journal name arguments win when both sides have
them; an open channel's journal node and name are carried to calls that use the
same channel storage, and otherwise equal channel storage identities associate
two calls. Comparisons also require matching tag identities. Two different
journals with the same tag are therefore not compared, the same journal reached
from different units is compared, and an association that cannot be decided
stays explicitly `JournalAssociationStatus.UNRESOLVED` with an unresolved
compatibility instead of being guessed.

Event condition changes match a definition by resolved storage identity first.
When storage identity is unavailable, declaration identity is a fallback only
when it selects exactly one definition.

Assignment facts track control-flow state per module container. A non-literal
assignment records an explicit unknown value so it invalidates an earlier
literal; a later call cannot fall back to a stale literal or initializer.
Conditional `IF` branches start from the same incoming state, branch-local
assignments expire at the branch boundary, and a merged value stays known only
when every reachable path agrees on the same literal. Slot and containment
facts still read the same selected storage aliases and offsets.

### Fact query projection

`query_facts(project, family, *, unit=None, module=None, name=None,
instance=None, formal=None, unresolved_only=False, limit=None, budget=None)`
projects one policy-free fact family from a loaded project or `ProjectIndex`.
`FactFamily` names six families: `storage-inventory`, `semantic-facts`,
`journal-facts`, `event-facts`, `call-arguments`, and `parameter-bindings`.
`FactRow` carries common ownership and source fields (`owner`, `program`,
`library`, `source`, `file`, `span`, `line`, `column`), a family-specific payload,
and a shared `ResolutionOutcome` when the fact has a resolution status.
`FactRow.to_json(fields=...)` projects optional family fields while always
keeping common identity fields. The projection reuses the existing index,
storage, semantic fact, call, and binding APIs; it does not recompute facts or
walk the AST. It resolves the unit catalog from `programs_by_unit()` without
constructing definitions, and unit-scoped queries keep index work confined to
the selected unit and its dependency closure.

`storage-inventory` includes expanded instances, unique storage locations,
unresolved facts, aliases, modifiers, paths, and expansion limits. The query
accepts an optional `StorageBudget` and reports `budget_exhausted` and explicit
`expansion-limit` rows. Raw resolution status fields are not duplicated beside
the shared `outcome`; unresolved storage rows use `gap_kind` for the structural
gap kind. `semantic-facts`, `journal-facts`, and `event-facts` project their
existing groups; event constraints keep their raw state under
`constraint_outcome`. Journal and event rows include explicit no-location facts
such as `pending_time_filter_status` and `queue_layout` with null ownership and
source fields. `call-arguments` includes instance-aware calls and their
argument facts. `parameter-bindings` supports formal-level and unresolved-only
queries. Every family propagates `budget_exhausted` when a supplied budget
truncated its underlying storage expansion.

Unit selection uses the loaded unit key or name and rejects an unknown unit.
Module selectors use the shared canonical rules: slash and dot separators,
quoted segments, normalized `TypeDef:` prefixes, full module path prefixes, and
single module-type names. A selector matches declared module paths, instance
paths, and enclosing module-type names where those paths belong to the row.
Name matching uses the language fold. `unresolved_only` keeps rows whose
outcome is unresolved, ambiguous, or unproven. Unknown units, instances,
formals, families, or module selectors raise `FactQueryError`. A known module or
module type whose exact path does not match any row of the requested family
raises an explicit path-shape explanation when other rows were filtered, while
a valid filter with no matching rows returns an empty successful result.

`FactQueryResult` reports its projection state: `limit`, `limit_truncated`,
`truncated`, `filter_matched`, `empty_reason` (`filter`, `budget`, or `None`),
and `expansion_required`, along with `kind_counts()`, `outcome_counts()`, and
`summary()`. Row limits stop generation as soon as enough rows are collected
instead of materializing the full family first.

### Module contract summary

`module_contract(project, *, unit, module_path=None, instance_path=None,
formal=None, budget=None, unresolved_limit=None, unresolved_all=False,
show_unresolved=False, unresolved_group_by="reason", summary=False)` returns a
`ModuleContract` for a module definition or concrete instance. Definition
selection uses canonical module paths, including slash or dot separators,
quoted segments, normalized `TypeDef:<name>` segments, scope paths, and
module-type or definition names; instance selection uses the concrete expanded
instance path. Selectors and formals are validated before storage expansion
runs. Unknown subjects raise `ContractQueryError`; invalid selector combinations
raise `ContractOptionError`.

Storage expansion is scoped to the selected subject through
`StorageExpansionScope`. A module-type definition expands from its matching
instances with a relative path free of synthetic `TypeDef:` segments, and a
definition nested in a module type scopes through its nearest enclosing module
type; a concrete instance expands its own subtree. An empty
`StorageExpansionScope()` behaves like no scope and treats the whole target unit
as the subject. Ancestor paths expand as non-budgeted support context, depth is
measured from the subject, and `budget_exhausted` reports only subject-scoped
exhaustion.

Formal rows carry datatype, direction derived from body access evidence,
initializer/default presence, const/state/modifiers, declaration span, record
shape, and binding outcome. Definition queries mark formals without an instance
as `unproven`/`parameter_unresolved`. Variable rows report access status and
modifiers. Mapping rows include selected, duplicate/unselected, and extra
entries from the shared mapping core with explicit outcomes and storage
snapshots. Instance queries include direct child instances, caller bindings
with source storage/aliases, and instance-aware calls whose argument references
point back to caller declarations. Unresolved storage facts scoped to the
subject and every expansion-limit fact are included, with `budget_exhausted`
always reported.

Unresolved detail rows default to `DEFAULT_UNRESOLVED_LIMIT` (10). The result
always carries `unresolved_total`, `unresolved_truncated`, `unresolved_summary`
grouped by reason, and a `ContractSummary` with `outcomes` counted by kind and
reason, `unresolved_by_reason`, `unresolved_total`, `unresolved_shown`,
`unresolved_truncated`, and `budget_exhausted`. `unresolved_limit` and
`unresolved_all` control the shown detail rows, and `summary=True` drops
detailed formals, variables, mappings, children, and unresolved rows unless
`show_unresolved=True` or the unresolved limit options keep them. The summary
path projects those fields directly from the resolved index facets without
building the dropped row detail, aliases, access rows, or record shapes, and
produces the same identity, outcome, unresolved summary and totals, budget
state, and JSON as a projection of the full result for definitions and
instances, including formal filters and explicit budgets.

### Project-aware query and structural search

`ProjectIndex` also backs explicit project queries in the CLI for definitions,
references, calls, accesses, instances, and mappings. Rows preserve ownership,
source location, module and instance paths, and shared outcomes instead of raw
unresolved status fields. `ProjectQueryRequest` validates one request,
`parse_query_requests` parses newline-delimited JSON batch requests, and
`ProjectQuerySession` holds one loaded project and its resolved index across
queries. `ProjectQuerySession.query(request)` returns projected rows,
`execute(request)` returns a `ProjectQueryOutcome` with rows or a captured
`ProjectQueryError`, and `execute_many(requests)` runs a batch in order on the
same loaded project and index. The CLI `query --queries-file` batch mode uses
the session so one project load serves every request. Unknown units, malformed
requests, and unmatched module selectors are explicit query errors.

`parse_structural_pattern(text)` accepts a deterministic JSON pattern with a
public `node` name and optional `fields` constraints. Exact JSON scalars, nested
node patterns, `{"length": N}`, and `{"items": [...]}` are supported. Duplicate
keys, unknown nodes or fields, bare arrays, wildcard, regex, or approximate
constructs, non-finite numbers, and nesting deeper than 32 levels raise
`PatternSyntaxError`. `structural_node_catalog()` lists every supported node kind
and field name. `search_structural(project, pattern, *, unit=None, module=None,
name=None, limit=None, resolve=True)` walks loaded ASTs through the public walker
and returns `StructuralMatch` values with ownership, source location, module and
structural paths, span, node and pattern evidence, and shared resolution
outcomes for reference, call, and instance facts. Search builds the resolved
project index only when a matched pattern kind needs resolution evidence, and
`resolve=False` skips resolution facts entirely, so non-resolving structural
searches do not expand the index. Module selectors use the shared canonical
rules, filter on the walked candidate module path even when resolved output
reports a resolved module path, and reject unmatched selectors explicitly.
Search never matches formatted text; a valid pattern with no matches returns an
empty success.

## Entity location and related search

`ProjectSession` holds one loaded project and builds its derived indexes lazily.
`ProjectQuerySession` extends it, so existing project queries, locate, slices
and freshness share the same state and refuse stale reads.
`locate` indexes resolved definitions and references together with review rows,
including comments and literals, and returns matches with explicit evidence for
the indexed field and matching mode. The review rows are built from the loaded
project AST and the source text decoded through the same parse-path decoder, so
indexing does not decode or parse each unit a second time. Identifier comparison uses CP1252 folding;
paths match unit and module segments. Ordering is fixed by field, mode,
definition status, path specificity and source position. Each unit is saturated
before the global limit is applied, and the unsaturated total is reported.

`find_related` starts from a parsed node selected by unit and source position.
It can compare normalized AST shape, the semantic fingerprint, resolved target
identity and normalized module contracts. Contract matching removes subject
identity and source positions while retaining the contract facets and their
counts. Each result reports the dimensions that matched. Shape and fingerprint
representations are versioned separately from the existing semantic
fingerprint API. Contract matching derives a canonical normalized summary
projection directly from the resolved index for every definition candidate
instead of constructing a full contract, then compares and hashes that
projection, so equality, evidence digests, ordering, and self-exclusion are
unchanged.

`ProjectSession.freshness()` compares the current source snapshots with those
held when the session was built. The initial snapshots come from the loaded
project's source proof when present, and the check uses the same content digest
as the AST cache, so an edit that preserves size and modification time still
makes the session stale. `ProjectSession.source_snapshots` exposes the held load
proof. A project loaded from files retains its source discovery scope:
the ordered roots, load mode, strictness, and the requested target set or the
default target set discovered under those roots. `freshness()` also discovers
the direct-root unit names under that same scope and reports newly selected
names in `Freshness.added`, so adding a selected unit makes the session stale.
Files outside the retained roots, nested files, ignored extensions or invalid
unit names, and files outside an explicit target set leave the session fresh.
`changed` and `removed` remain the snapshot and digest comparison for existing
units. A project built with `from_programs` retains no discovery scope and
remains fresh for its existing units when a sibling file appears. Queries
refuse stale state. `refresh(new_project)` replaces the project, its discovery
scope, and discards every derived index.

`ProjectSession.source_slice(entity, lines=...)` returns the exact text from the
original source at the entity span, with zero surrounding lines, N full lines
on each side, or the complete source. The slice result preserves original line
endings and reports its line bounds and clamping flags.

`parse_and_validate_file` composes the existing file reader with the same
strict validation used by `parse_and_validate`. `discover_targets` exposes the
default direct-root target rule used by the CLI without moving CLI
presentation into the project layer.

## Caches

The project caches are opt-in: supply `cache_dir=` to create and own the
lookup, whole-file AST, fragment, and semantic cache handles, or inject
`lookup_cache=`, `ast_cache=`, and `semantic_cache=` handles directly or
through a `ProjectLoadSession`. The fragment cache is created only when
`cache_dir=` yields an enabled whole-file AST cache; the semantic cache is
created independently of AST and fragment enablement. Injected handles act
without a `cache_dir` and leave the fragment cache unset, so incremental
fragment reuse requires `cache_dir=` and an enabled whole-file AST cache.
With no `cache_dir` and no injected handles, the project layer reads and
writes no project cache and shares no project cache state; the separate
compiled Lark grammar cache is described below. `cache_dir` cannot be combined
with injected cache handles. A supplied `cache_dir` must be a directory this
user owns privately: the level itself and every directory above it, so no
other user can rename the tree and replace it. A root-owned sticky directory
such as the system temporary directory is an acceptable ancestor, because
another user cannot rename an entry they do not own there. Never point
`cache_dir` at a shared location; a location that cannot be proven private
disables the caches instead of being tightened or followed.

`FileLookupCache.close()` flushes pending mutations and releases the directory
descriptor; a closed or disabled handle behaves as a cache miss and ignores
writes. `FileASTCache.close()` releases its descriptors and disables the
handle. Cache read, decode, validation, and write failures stay misses or
no-ops and never fail a load. `FileASTCache.profile_entries(repeats=1,
validate=False)` returns a read-only `ASTCacheProfile` with valid and skipped
entry counts, signed entry and payload byte totals, and a `DecodeProfile` of
per-class counts and exclusive decode time. It uses the validated directory
handle and entry signatures, never touches or mutates entries, and supports
cache-cost profiling without exposing the private envelope layout.

### Incremental parser AST reuse

When `cache_dir` supplies a secure private root and the whole-file
`FileASTCache` is enabled, the session creates a `FragmentASTCache` under
`<cache_dir>/fragments` beside the whole-file `FileASTCache` under
`<cache_dir>/file_ast`. Both handles share the same privacy gating and close
with the session. Injected `lookup_cache=` or `ast_cache=` handles, and a
disabled whole-file AST cache, do not create a fragment cache.

On a whole-file AST cache miss, the parser runs the incremental parse path over
identity-decoded plain source. It scans header and footer shells, ordered
sections, gap regions, and top-level declarations. A cached layout record stores
the previous source snapshot, decode and parser identity, layout content checks,
and references to cached section and declaration records. A declaration fragment
reuses its cached node only when the canonical declaration identity, section
layout, and effective datecode match. A changed declaration is reparsed as one
fragment from its own source slice and its spans are rebased into the new file.
Unchanged sibling declarations reuse cached fragments. Module type instances
carry no datecode:
they reuse only through an unchanged cached section, otherwise they are reparsed
with their rebuilt section. Structural checks verify spans, bounds, source
order, section homogeneity, node types, nesting depth, and container aggregates
before the assembled picture is accepted. The result matches a full parse for
the AST, spans, comments, diagnostics, and semantic query results.

The whole-file `FileASTCache` keeps its own format and behavior. After a
successful parse the parent stores the new fragment state and the whole-file
AST. Fragment state is stored before the whole-file AST is frozen or written so
shared nodes cannot be frozen in place first. With `workers > 1`, workers
receive the parent's fragment-cache-enabled state and open read-only
`FragmentASTCache` handles from the validated cache root only when the parent
fragment cache is enabled, read layout and fragment state, and return the new
state in their parse outcome. Disabled or injected parent handles never open a
preexisting worker fragment store. Workers never write fragment files. The parent stores that state after the worker
finishes, only when the outcome has a source snapshot that still matches disk
and the parent fragment cache is enabled and writable. A disabled, read-only,
or failing fragment cache never fails a load. Parent-side whole-file cache hits
and prelookups neither read nor write fragment state.

The incremental path falls back to a full parse whenever reuse cannot be proven:
missing, corrupt, version-mismatched, or layout-mismatched cache state or
fragments; coded streams; compressed or marker-mapped input; changes to the
root header, footer, section order, section kinds, section count, gaps, or
opaque sections; added, removed, renamed, reordered, or relocated declarations;
a datecode-bearing declaration with a missing, conflicting, or duplicate
datecode; missing declaration ranges; scanner ambiguity; fragment parse,
transform, or depth-check failure; structural check failure; or tree-shape
mismatch. A full parse returns fresh fragment state for plain identity source
when its layout is safe. Layout and fragment records persist in the cache
directory across process restarts, so a later load reuses unchanged fragments
without an in-memory previous project. Fragment identities use the same
qualified occurrence paths at `FRAGMENT_CACHE_VERSION` = 2, giving repeated
top-level modules distinct cache entries. Older fragment entries are
discarded.

The compiled Lark grammar cache is separate: it lives under the temporary
directory and may still be written on the first parse, as
`sattline project --no-cache` documents. `sattline project` passes a private directory under the user's cache
root unless `--no-cache` is given, so a repeated load of the same tree skips
parsing.

The companion directory index is not one of those caches. It lives on the load
session or loader that owns it: loads sharing a session reuse its cached
directory listings, and a fresh session lists directories again. Call
`session.invalidate()` after a workspace edit that must be seen by a later load
on the same session; nothing about a companion scan outlives the session.

### Cache diagnostics

`SattLineProject.cache_info` reports a `CacheInfo` snapshot for the load that
built the project:

| Field | Meaning |
| --- | --- |
| `enabled` | Both the lookup cache and the AST cache were usable |
| `disabled_reason` | `CacheDisabledReason.NOT_CONFIGURED`, `PRIVACY`, or `UNAVAILABLE`, or `None` when enabled |
| `ast_hits` | Body parses served from the AST cache |
| `ast_misses` | Body parses that found no usable AST entry |
| `lookup_hits` | Ordered resolutions served from the lookup cache |
| `lookup_misses` | Ordered resolutions that found no usable lookup entry |

`NOT_CONFIGURED` means the caller supplied neither a `cache_dir` nor any
injected cache handles. `PRIVACY` means the supplied directory could not be
proven private to this user. `UNAVAILABLE` means the directory could not be
created or opened, a cache handle was disabled after construction, or injected
handles do not provide both enabled caches (for example only one handle was
supplied or one is disabled). A project built by `from_programs` reports
`NOT_CONFIGURED` and zero counters. The fragment cache is separate from these
fields: a disabled fragment cache does not change `enabled`, and `ast_hits` and
`ast_misses` count whole-file AST cache lookups only. A whole-file miss can
still reuse fragments through the incremental path.

The counters describe this load, using deltas from a shared handle's starting
values when a load session is reused. A cold load reports AST misses; a warm
load of an unchanged tree reports AST hits and no misses. They let a consumer report
real loading performance and verify cache integration without inspecting the
private cache directory. A parallel load performs the AST cache prelookup in the
parent before any pool starts. Each plan is counted once: parent hits are served
in order, miss plans go to workers with `lookup_cache=False` so workers skip the
duplicate lookup, and the snapshot covers the whole load rather than only the
parent process.

### Read-only cache status

`parser_cache_status(cache_dir)` returns a `ParserCacheStatus` snapshot of the
parser-owned per-file AST cache without opening a writable handle. A consumer
that needs cache diagnostics does not construct a `ProjectLoadSession` or read
the private cache layout: the probe reuses the same private-directory proof,
identity digest computation, and `FILE_AST_CACHE_VERSION` as `FileASTCache`.
Pass `None` to report an unconfigured cache.

| Field | Meaning |
| --- | --- |
| `enabled` | The cache root and its `file_ast` directory exist and are proven private to this user |
| `disabled_reason` | `CacheDisabledReason.NOT_CONFIGURED`, `PRIVACY`, or `UNAVAILABLE`, or `None` when enabled |
| `identity_digest` | The exact digest the current parser prefixes its entry names with, or `None` when the package fingerprint cannot be computed |
| `entry_count` | Regular `*.pickle` entries whose names carry the current identity digest; zero when disabled |
| `cache_root` | The resolved cache directory supplied by the caller, or `None` when unconfigured |
| `cache_dir` | The validated `file_ast` directory when enabled, otherwise `None` |
| `identity_matches` | Whether the on-disk identity marker records the current identity exactly |
| `cache_version` | `FILE_AST_CACHE_VERSION` used for the identity digest and entries |

`NOT_CONFIGURED` means `cache_dir` was `None`. `PRIVACY` means the cache root or
`file_ast` directory exists as a directory but cannot be proven private,
including wrong owner, loose mode, a writable ancestor, or a `file_ast` symlink
whose target is a directory. A symlinked cache root resolves to its canonical
directory before validation, matching `FileASTCache`, so a link to a private
cache is usable. `UNAVAILABLE` means the directory or its `file_ast` store is
missing, is not a directory (including a broken symlink or a symlink whose
target is not a directory), a descriptor or platform handle cannot be opened,
or the package fingerprint cannot be computed.

The probe never creates or tightens a directory, prunes or touches entries,
writes an identity marker, or writes an entry. A missing, unreadable, or
non-regular identity marker reports `identity_matches=False`; it does not raise
or repair the marker. A missing directory likewise returns a disabled status
without creating it. Entries from another identity are ignored by `entry_count`
and are left untouched for a writable cache handle to prune.

### Load stats

`SattLineProject.load_stats` returns a `LoadStats` snapshot for the load that
built the project. `ProjectLoader.load_stats`, `LoadedTarget.load_stats`, and
`LoadedShallowTarget.load_stats` expose the same typed value, and a shallow
result forwards its project's stats. A `from_programs` project reports zero
stats. `load_many` target projects share the whole shared load's stats, and
each project adds its own snapshot freeze time. AST cache read validation,
signature verification, payload decode, cache save, and AST freeze time are
reported separately, and warm cache decode time is included when the AST cache
answers a read. A parallel load includes worker source reads, hashes, and cache
validation counts and timings in the parent's snapshot.

| Field | Meaning |
| --- | --- |
| `root_listings` | Directory listings performed by the root index and companion index |
| `files_stat_ed` | Stat calls made by candidate checks, sidecar reads, and source cache revision checks |
| `sidecar_reads` | Dependency sidecars read |
| `bytes_read` | Workspace bytes read from sidecars, source bodies, companions, and cache source verification |
| `bytes_hashed` | Source bytes hashed for load source proof, snapshots, and cache validation |
| `ast_hits`, `ast_misses` | Body parses served from or attempted against the AST cache |
| `ast_saves` | AST cache entries written |
| `lookup_hits`, `lookup_misses` | Lookup cache reads served from or attempted against the lookup cache |
| `lookup_queries` | Ordered resolution requests |
| `lookup_remembered` | Successful resolutions that changed the lookup cache |
| `semantic_hits`, `semantic_misses` | Semantic cache loads that returned or found no usable inventory, as deltas over a shared handle |
| `semantic_saves` | Semantic cache entries written, as deltas over a shared handle |
| `semantic_corrupt_records` | Semantic cache loads that found a corrupt or tampered entry, as deltas over a shared handle |
| `semantic_version_mismatches` | Semantic cache loads that found a cache, record, or load-proof schema version mismatch, as deltas over a shared handle |
| `semantic_stale_candidates` | Semantic cache loads that found a same-path, well-formed entry whose current input proof or exact full context differs, as deltas over a shared handle |
| `discovery_seconds` | Discovery phase duration |
| `parse_seconds` | Parse phase duration |
| `ast_read_seconds` | Signed AST envelope and source-revision validation time, excluding signature verification and payload decode |
| `ast_signature_seconds` | HMAC verification time for signed AST headers and payloads |
| `decode_seconds` | Signed AST cache payload decode time |
| `ast_save_seconds` | AST cache encode and write time |
| `freeze_seconds` | Total AST freeze and copy time for cache entries and the project snapshot |
| `copy_freeze_seconds` | Portion of `freeze_seconds` spent copying a frozen cache entry instead of freezing an owned tree in place |
| `assembly_seconds` | Assembly phase duration |
| `validation_seconds` | Validation phase duration |

Counter semantics stay per load or plan even when a session shares cache
handles across operations: `CacheInfo` and `LoadStats` report the deltas from
the operation's start, not raw handle lifetime totals. `LoadStatsTracker` is the mutable accumulator shared
by the loader and session bindings; normal callers consume the immutable
`LoadStats` snapshot. The six semantic counters (`semantic_hits`,
`semantic_misses`, `semantic_saves`, `semantic_corrupt_records`,
`semantic_version_mismatches`, `semantic_stale_candidates`) follow the same
delta model over a shared `UnitSemanticCache` handle. `ProjectLoader.resolve`
and `ProjectLoader.resolve_many` drive the handle through the declaration
revision inventory consumer, so a cold resolve reports misses and saves and a
warm resolve reports hits; `resolve_shallow` and `plan_project` bypass
semantic reuse and their counters stay zero. Semantic cache enablement never
changes `CacheInfo`, which describes the lookup and AST caches only.

### Lookup cache

`FileLookupCache` persists `(kind, name, mode) -> (base_dir, ext)` resolutions
as JSON. It is versioned (`LOOKUP_CACHE_VERSION`) and flushed periodically
(`DEFAULT_LOOKUP_CACHE_FLUSH_INTERVAL`). A cached resolution is trusted only
when:

- the base is still a configured root;
- the base is still present in the current ordered bases;
- the artifact still exists;
- no higher-precedence base holds the artifact.

On any failure the entry is forgotten and the full ordered scan runs. Cache
membership is decided lexically: the recorded `base_dir` is expanded and
normalised as text and compared with each configured root's lexical and
resolved spelling, so a recorded base outside every configured root is
discarded without being resolved, stat-ed, or opened. On Windows that keeps a
planted UNC path from turning a lookup into an outbound SMB connection; the
lookup then proceeds from the trusted roots. A root that is relative, contains
a symlink, or is written with a trailing separator still hits, because the
writer stores the resolved path and the recorded side is compared with the
root's resolved key as well as its written spelling. Extension preference wins
over the extension recorded in the cache, so an artifact that appeared after
the cache was written is not shadowed. The cached base is resolved through the
same case-insensitive index a cold scan uses, so a dependency spelling whose
case differs from the file name resolves identically warm and cold. A warm
lookup and a cold lookup always agree.

Startup pruning drops a file it cannot use (wrong version, or an entry whose
shape is not `(base_dir, ext)` strings), removes abandoned `*.tmp` siblings older
than an hour, and caps the entry count (`MAX_LOOKUP_CACHE_ENTRIES`); the surplus
is dropped in key order. Pruning never stats a recorded base directory: that
string is untrusted data, and on Windows a planted UNC path would otherwise turn
a startup prune into an outbound SMB connection. The same cap also runs on every
insert, so one long run cannot grow the file past it. Writes stay atomic: a
temporary sibling, `fsync`, then `os.replace`.

### AST cache

`FileASTCache` stores each parsed `BasePicture` in an HMAC-signed envelope: a
small signed JSON metadata header followed by a compact typed AST codec
payload. The envelope magic is `SATTLINE-PARSER-AST-V2`; the codec payload
magic is `SATTLINE-AST-CODEC`, followed by codec version 3 and
`FILE_AST_CACHE_VERSION` 20. The key includes:

- the code path;
- the load mode;
- the package version;
- the resolved grammar fingerprint;
- the installed `lark` and `regex` versions and the interpreter version, so an
  upgrade inside a pin cannot serve an AST parsed by a different parser stack;
- a fingerprint of every regular file shipped in the package, including
  `grammar/`, `models/`, `transformer/`, `preprocessing/`, and non-Python
  resources such as `preprocessing/scanner_tokens.json`; bytecode caches are
  excluded;
- the digest of the source bytes the AST was parsed from.

A `mtime_ns` and `size` stat snapshot is the cheap first filter; on a match the
cached digest is confirmed against the bytes on disk, so the bytes decide. An
edit that keeps the file size and lands inside the filesystem's mtime
granularity, or a restore that puts an old mtime back, is a miss and the body is
reparsed. A cache hit still reads the source to verify the digest, and returns
that verified proof on the loaded project, so a warm load avoids parsing but not
the source read.

The payload is a small self-describing binary stream, not a pickle. It uses a
static registry of model class tags, exact type tags, field-order encoding
without repeated field names, a bounded object reference table that preserves
shared spans, segments, literals, containers, nodes, and repeated string values,
and canonical slots for model nodes so derived views and private caches are
omitted. Decoding validates every tag, length, count, enum member, reference
index, canonical shape, and model field type against fixed byte and object
bounds, and reconstructs only registered model classes. Malformed, truncated,
forged, old pickle envelopes, and older payload versions are cache misses,
never decoding errors or arbitrary reconstruction. The signed JSON header and
HMAC layout, private directory trust boundary, source digest checks, pruning,
parent-only writes, and miss behavior are unchanged.

The load path reads and verifies the signed header first, validates the source
revision, then reads the payload directly from the header offset and verifies
its HMAC incrementally over the header and payload views. It never materializes
a full envelope slice or joins the header and payload into one copy before
verification. The payload decoder shares equal string values through the
reference table, and the cache key still includes the load mode, so official and
draft entries stay separate.

Decoding, span remapping, and identifier folding all change the parsed AST, so
they are part of the fingerprint: a fix there invalidates a cached body through
the key rather than through a version bump. `FILE_AST_CACHE_VERSION` tracks the
envelope and payload codec shape, and the cache format magic belongs to
`sattline-parser`.

The snapshot is taken from the exact bytes that are parsed, and the entry
records those bytes' digest, so an entry can never claim a source revision it
was not parsed from. A body whose source changed while a worker was reading it
is left uncached: the next load reparses it instead of trusting a stale AST.
Every successful body parse hashes its exact bytes once for the load source
proof, even when the AST cache is absent or disabled, including a load with
`cache_dir=None` and no injected AST handle. The same snapshot is stored with
the cache entry when the cache is enabled, so an uncached load still returns
proof and a body that fails to parse is never hashed. `FileASTCache.load` and
`load_read_only` return only the AST, while `load_with_snapshot` and
`load_read_only_with_snapshot` return the AST with the source proof that
validation read.

The namespace and file-format magic belong to `sattline-parser`
(`FILE_AST_CACHE_VERSION`), so another tool's cache never cross-reads.

#### Privacy boundary

The HMAC key lives beside the entries. It proves the entry was written by
whoever could write that directory; it is not a defence against that user. The
real boundary is a directory proven private to this user:

- On POSIX the cache root and every directory above it must be owned by this
  user or by root with no group or world write bit, and the root must have mode
  `0700`. A root-owned sticky ancestor is accepted. On Windows the root must be
  a real directory, not a reparse point, whose owner is this user and whose DACL
  grants write access to nobody else; a failed security-descriptor read disables
  the cache.
- On POSIX the cache root is opened once with `O_DIRECTORY | O_NOFOLLOW` and
  its `(st_dev, st_ino)` is recorded; the `file_ast` subdirectory is opened
  relative to that descriptor, and every entry and key operation is relative to
  it with `O_NOFOLLOW`, so a link is never followed. An entry open is also
  non-blocking, and an entry that is not a regular file is refused after the
  open, so a FIFO named like an entry answers a miss instead of waiting for a
  writer. Windows has no portable directory descriptor: each entry is opened by
  path after the revalidation, the privacy check refuses a reparse point, and
  path-mode reads repeat the regular-file and size checks on the opened handle
  and bound the read. Windows path-based checks cannot hold a directory or entry
  name stable across an operation, so a swap between the path check and the open
  is not excluded the way the POSIX descriptor form excludes it.
- Every load and every save revalidates the directory against the recorded
  identity, the name that still resolves to it, and the owner and mode (through
  the held descriptor on POSIX, and by comparing the path's recorded device and
  inode and checking its security descriptor on Windows). A cache root or
  `file_ast` directory that is renamed, replaced,
  symlinked, or widened after construction disables the handle instead of being
  written into. A removed cache directory is not recreated during that run; the
  next process opens a fresh one.
- Only a writer creates the HMAC key, and it reads and installs the key through
  the validated descriptor. A read with no key is a miss, so a reader never
  creates a key. Entry files and the key are created `0600`.

A read-only handle performs the same revalidation but never prunes, rewrites
the identity marker, touches an entry, or writes one. The parent uses
`FileASTCache.load_read_only` as its non-touching prelookup before a worker pool
starts, serving every hit whose envelope, metadata, stat, and source digest
match exactly; workers on miss tasks skip the lookup and use their read-only
handle only to decide whether they can snapshot parsed bytes for the parent to
cache.

#### Pruning and bounds

Pruning drops an entry whose file name carries another identity, an entry whose
signed header records a source path that no longer exists (a rename, a branch
switch, a deleted temporary checkout), and abandoned `*.tmp` siblings older than
an hour. The vanished-source check reads only the signed header, so it never
decodes a payload it cannot verify and never stats a path from an unverified
header. Entry-level validity (envelope, version, source revision) is decided by
the load path, which is the only place that decodes a payload.

The least recently used entries past `MAX_AST_CACHE_ENTRIES` (1024 by default;
the library constructor accepts `max_entries=`) are dropped as well. A
successful read/write `load` touches the entry, so eviction follows an mtime
approximation of last use. Non-touching `load_read_only` and parent prelookups
leave entry mtimes unchanged, so repeated parallel warm loads do not refresh
that approximation; this deliberate tradeoff keeps parent prelookup read-only
and avoids mtime writes on every parallel hit. The cap runs at startup and again
during a run after `max_entries // 8` writes (capped at 64, at least 1), so a
single process can overshoot the cap by at most that many entries; the next load
starts at the cap.
The full identity and vanished-source pass runs when the cache identity changes,
because the count check only stats files.

A cache read or write failure is a miss; it must not turn a successful parse
into a load failure. The fingerprint is captured when the cache is constructed,
so an install whose package files disappear mid-run disables caching for that
process instead of failing each lookup.

#### Lark parser cache

The compiled-grammar cache is an unsigned pickle shared by every worker. Its
security boundary is the directory, not the file: the per-user directory has a
predictable name under the shared temporary directory, so the directory and its
parent chain are proven private before it is used, and an unusable directory
disables the cache. Inside that directory, the file carries a header naming the
grammar fingerprint, start rule, position mode, Lark version, and interpreter
version; a file with a different header, a partial body from an interrupted
writer, or a file in an older format is discarded and rebuilt.

The file is written to a unique staging sibling, flushed, and published with
`os.replace`, so another process reads either the previous complete file or the
new complete file, never a partial pickle. It is not signed: adding a second key
store for a parser that is already in a private directory would add a secret to
protect without adding a boundary.

## Graphics companions

`resolve_graphics_companion_path(code_path, mode)` uses `with_suffix` in the
code file's directory. It never does a root-ordered lookup:

- `.x` resolves only to `.y`;
- `.s` resolves only to `.g`;
- a `.g` or `.y` input resolves to itself.

The stem is compared with the language name table, so `Pump.S` pairs with
`pump.g` while `Straße` never pairs with `STRASSE`. The exact stem and extension
are tried first and pair directly; only when no exact match exists is a case
variant found through the load's directory index. Only a regular file pairs: a
directory named `Pump.g` is not a companion. When the index holds two case
variants of one companion name, `Main.g` and `MAIN.G`, the alphabetically first
file wins whatever order the directory lists them in, and the load reports
`FOLDED_NAME_COLLISION` naming both and the winner.

A companion from the other artifact family beside the body, for example a `.y`
beside a `.s` body, is never paired and is reported as
`COMPANION_FAMILY_MISMATCH`, so a missing graphics model is explained instead of
silently absent. The report is produced only when no same-family companion
exists, matching the sidecar rule.

The sequential cursor reader produces the authoritative
`GraphicsModel.bindings` and record fields; the independent regex scanner keeps
only `GraphicsModel.inspection_bindings` as uncertain inspection candidates.
Project index graphics references come only from authoritative bindings and
successfully parsed record path rows, never from display text or a line after
positioning was lost.

The loader parses the companion into `program.graphics`. Structural problems
become `GraphicsMessage` values, never exceptions. A companion larger than
`MAX_GRAPHICS_COMPANION_BYTES` (4 MiB) is a file-level refusal instead: it
raises `GraphicsParseError`, which the loader maps onto `ArtifactLoadError` or
`DependencyParseError`, because a partially scanned model would misreport what
the file says. Both `GraphicsParseError` and `MAX_GRAPHICS_COMPANION_BYTES` are
exported from `sattline_parser.project`. See [graphics.md](graphics.md).

## Distribution companion

A distribution companion (`.p` draft, `.q` official) records which systems a
unit is sent to. It is configuration, not proof that the unit is running
anywhere, and it is not a module type: a program and a library both may carry
one.

```mermaid
stateDiagram-v2
    [*] --> Unknown: no .p/.q beside the body
    [*] --> Parsed: companion read
    [*] --> Failed: companion does not match the structure
    Parsed --> Configured: ExecutingSystems lists a target
    Parsed --> Unconfigured: ExecutingSystems is empty
    Configured --> Unconfigured: targets removed
    Unconfigured --> Configured: a target added
```

`resolve_distribution_companion_path(code_path, mode)` uses `with_suffix` in the
code file's directory, never a root-ordered lookup:

- an `.x` body resolves only to `.q`;
- a `.s` body resolves only to `.p`;
- a `.p` or `.q` input resolves to itself.

The stem is compared with the language name table, so `Pump.S` pairs with
`pump.p` while `Straße` never pairs with `STRASSE`. As with graphics, an exact
stem and extension pair directly; only a case-variant lookup through the load's
directory index can produce a collision, which is reported with its winner. A
`.q` beside a `.s` body is not paired and is reported as
`COMPANION_FAMILY_MISMATCH`, which is why `has_executing_system` is `None`
rather than a silent unknown.

The file is a small nested structure of named groups:

```
DistributionData
 ( Version "Distributiondata version 1.0" )
SourceCodeSystems
 (  )
ExecutingSystems
 ( Controller
    ( Name "172.18.0.1"
      Download ShortStopReconfig ) )
```

`parse_distribution_text` and `parse_distribution_file` split distribution
handling into a syntax stage and a consistency stage. `parse_distribution_syntax`
exposes the syntax stage on its own. The syntax stage preserves every top-level
section, every repeated section occurrence, every unknown section, and every
scalar and nested group exactly as written. The consistency stage recognises
sections and target roles, computes download facts, and records observations
without choosing an owner or turning them into lint policy.

`parse_distribution_file` reads the companion into `DistributionData`:

| Field | Meaning |
| --- | --- |
| `version` | The first written `Version` string, kept as exact configuration |
| `versions` | Every written `Version` declaration, in file order |
| `sections` | Every `DistributionSection`, including repeated and unknown sections |
| `source_code_systems` | All targets from every `SourceCodeSystems` section, in file order |
| `executing_systems` | All targets from every `ExecutingSystems` section, in file order |
| `owner_declarations` | Every `Owner` declaration from `SourceCodeSystems` |
| `version_family` | `NAMED_SETTINGS`, `BOOLEAN`, or `UNKNOWN` |
| `facts` | `DistributionFact` observations with source positions |
| `messages` | `DistributionMessage` text derived from the facts |
| `has_executing_system` | `True` when `executing_systems` is non-empty |
| `owners` | View of `owner_declarations` |
| `owner_names` | The names of every owner declaration |
| `has_multiple_owners` | `True` when more than one owner is declared |
| `ambiguities` | Facts that describe an ambiguous owner declaration set |
| `unknown_sections` | Every section whose keyword is not recognised |

A `DistributionSection` keeps its raw `group` syntax plus its parsed `fields`
and `targets`. A `DistributionTarget` keeps `kind` (the section keyword exactly
as written), `name`, `attributes` (all trailing `Keyword Value` pairs in file
order), `role` (`SOURCE_CODE` or `EXECUTING`), source line and column, written
download value, effective download value, effective named setting,
`download_defaulted`, and the recognised kind for its role.

Source-section kinds are `Owner` and `System`; executing-section kinds are
`Controller` and `OpStation`. Comparison is case-insensitive while the written
keyword is retained. Any other keyword stays in its section in file order and
produces an `UNRECOGNISED_KIND` fact without inventing a target meaning or a
download result. A repeated recognised section is preserved and produces a
`DUPLICATE_SECTION` fact; an unknown section is preserved and produces an
`UNRECOGNISED_SECTION` fact.

All `Owner` declarations are kept. One owner is not selected over another: two
or more declarations produce a `MULTIPLE_OWNERS` ambiguity fact, and both the
`owner_declarations` tuple and the `ambiguities` view preserve every declaration.
System names are limited to 32 encoded bytes (CP1252 when encodable, otherwise
UTF-8); the written name is preserved and an overlong name produces a
`SYSTEM_NAME_TOO_LONG` fact.

Download semantics depend on the version family and target kind. The named
settings are `ShortStopReconfig`, `LowMemReconfig`, `InitDownload`,
`NoDownload_ShortStop`, and `NoDownload_LowMem`. The two no-download values map
to the effective setting for the target kind: a `Controller` uses
`NoDownload_ShortStop` and an `OpStation` uses `NoDownload_LowMem`; the other
three named settings keep their own effective setting. Omitted `Download`
written absence stays absent (`written_download` is `None`,
`download_present` is `False`, `download_defaulted` is `True`), while its
effective value starts at `NoDownload_ShortStop`. The boolean version family
reads Boolean `Download` values: `true` maps to `ShortStopReconfig`, while
`false` maps to `NoDownload_ShortStop` for a Controller and
`NoDownload_LowMem` for an OpStation. An unknown value preserves the written
value and produces an `UNKNOWN_DOWNLOAD_VALUE` fact with no effective result.

The version family is inferred from the header version major (`1` for named
settings, `2` for Boolean) or supplied explicitly through `version_family` on
`parse_distribution_text` / `parse_distribution_file`. An exact workstation
version string stays configuration data on `version` and is never replaced by a
universal default. An unrecognised version family preserves written values and
produces an `UNKNOWN_VERSION_FAMILY` fact without inventing an effective value.

Facts carry `kind`, `message`, line, column, optional section, and optional
target. They are observations, not findings or lint policy: a consumer decides
whether an unrecognised kind, unknown value, overlong name, repeated section, or
multiple owners matters. The `DistributionMessage` tuple carries the same
explanations in source order.

`SattLineProgram.has_executing_system` is the three-state answer a consumer
needs:

| Value | Meaning |
| --- | --- |
| `True` | A parsed companion lists at least one executing system |
| `False` | A parsed companion lists none |
| `None` | No companion was found, so the question is unanswerable |

A companion that exists but does not match the structural grammar raises
`DistributionParseError`, which the loader turns into `ArtifactLoadError` (for a
target) or `DependencyParseError` (for a dependency). It is never reported as an
empty list, because "none" and "could not tell" are different answers. A missing
companion is not a diagnostic: distribution data is optional. A companion larger
than `MAX_DISTRIBUTION_COMPANION_BYTES` (1 MiB) is a parse error too, refused
before it is read, because a companion is a small configuration blob.
`MAX_DISTRIBUTION_COMPANION_BYTES` and `DistributionParseError` are exported
from `sattline_parser.project` alongside the graphics companion limit.

This is deliberately stricter about structural grammar than the graphics
companion, where structural problems become `GraphicsMessage` values on a
companion that still loads. A graphics message still describes the file it came
from; an unusable distribution companion cannot answer the one question it
exists to answer, so the load fails instead of reporting the program as
unconfigured. The three-state field therefore describes only what the parser
could establish, and a rejected companion is never mistaken for "no companion".

The companion is read during assembly on every load, including a load served
from a warm AST cache, so editing only the `.q` changes the answer without
re-parsing the body.

## Loading performance

- Each resolved body is parsed once, by resolved code path.
- The parser is shared across files, and lexer scanners compile lazily per
  process with effective-terminal-set deduplication.
- The lookup cache skips repeated ordered scans for a stable layout.
- The AST cache skips re-parsing an unchanged file, and every successful source
  read is hashed once for the load source proof and cache validation. A cold
  load freezes its owned tree once in place before writing the cache entry, so
  the encoder stores the frozen shape and the project attachment freeze is a
  no-op; `copy_frozen_ast` remains for caller-owned trees and the public
  `save_frozen` path. A warm decode arrives with its node locks already set.
  Entries that pass the signed envelope check skip per-node type validation
  during decode; direct codec use keeps validation enabled. The decoder uses
  recursive, state-local value decoding with precomputed class tables, fast
  short-varint paths, direct slot reconstruction, and inlined checks for common
  scalar, class, source-span, identifier-segment, and literal tags. Nesting
  beyond the Python recursion limit is reported as a codec depth error.
- Declaration type-reference binding is deferred per unit during assembly. A
  load that never reads a unit's `diagnostics` skips that binding work, and the
  first read computes and caches the same ordered diagnostics tuple.
- Dependency closures are computed once per distinct dependency set, and an
  acyclic module-type graph is cleared by one global search instead of one
  search per unit.
- The symbol index collects definitions and usages in one AST walk, and
  unit-scoped index queries build only the selected unit and its dependency
  contexts. Lightweight unit catalogs and declaration-only key collection avoid
  building resolved families or full scopes for storage-expansion dependencies
  that only supply datatypes or module-type declarations.
- `INVOKED` scope skips additional validation of a library's unused module
  types, while still checking their type bindings.
- Companion resolution lists each directory once per load session and indexes
  it by language identity and extension. Graphics, distribution, and the
  sidecar family probe share that one scan, so the non-parse phase stays flat as
  a directory fills with units instead of growing with unit count times roles.

Measured with `sattline project` over a 268-program library tree (315 MB of
`.x` bodies, `validate=invoked`) on a 6-core machine:

| Load | Time |
| --- | --- |
| `--workers 1 --no-cache` | 255 s |
| defaults, second load (warm AST cache) | 68 s |

Parsing is 99% of a load. Lookup, sidecar reads, graphics and distribution
companions, and graph assembly together are under a second on that tree, which
is why `workers` is the only lever with a large factor.

`benchmarks/test_bench_project.py` measures generated deep, wide, diamond, and
module-type graphs, plus uncached, cold-cache, and warm-cache loads. See
[testing.md](testing.md).

### AST cache cost profile

`scripts/profile_cache.py` loads a project cold and warm through
`SattLineProject.load`, then reports `LoadStats` phases and counters, signed
cache entry sizes, per-class decode cost through `FileASTCache.profile_entries`,
and cache-manifest/source-proof probing. `--fixture` generates a deterministic
five-unit synthetic project with 40 variables and 80 equations per unit in a
private temporary directory, so the evidence is reproducible from this
repository:

```bash
PYTHONPATH=src python scripts/profile_cache.py --fixture --repeat 5 --decode-repeats 20
```

Output on CPython 3.12.16, Linux 7.3.10-6-omarchy, x86_64, 12 CPUs:

```text
cold (ast_hits=0, ast_misses=5, ast_saves=5)
  discovery_seconds            1.945 ms
  parse_seconds              291.855 ms
  ast_read_seconds             0.236 ms
  ast_signature_seconds        0.000 ms
  decode_seconds               0.000 ms
  ast_save_seconds             9.190 ms
  freeze_seconds               3.228 ms
  copy_freeze_seconds          0.000 ms
  assembly_seconds             0.465 ms
  validation_seconds           4.739 ms
counters cold root_listings=2 files_stat_ed=82 bytes_read=18915 bytes_hashed=18915 ast_hits=0 ast_misses=5 ast_saves=5 lookup_hits=0 lookup_misses=9
warm median over 5 load(s)
  discovery_seconds            1.784 ms
  parse_seconds                7.223 ms
  ast_read_seconds             0.578 ms
  ast_signature_seconds        0.054 ms
  decode_seconds               6.526 ms
  ast_save_seconds             0.000 ms
  freeze_seconds               0.031 ms
  copy_freeze_seconds          0.000 ms
  assembly_seconds             0.376 ms
  validation_seconds           3.575 ms
counters warm median root_listings=2 files_stat_ed=77 bytes_read=18915 bytes_hashed=18915 ast_hits=5 ast_misses=0 ast_saves=0 lookup_hits=5 lookup_misses=4
cache entries=5 skipped_entries=0 entry_bytes=37716 payload_bytes=34746
decode profile wall=12.039 ms over 20 pass(es)
  class                    count   exclusive_ms   share
  VarRef                       800          3.120    26.2%
  SourceSpan                  2100          2.360    19.8%
  tuple                       1280          1.934    16.2%
  FuncCall                     400          1.186    10.0%
  Variable                     200          1.091     9.1%
  Assignment                   400          1.023     8.6%
  IntLiteral                   200          0.357     3.0%
  str                          259          0.150     1.3%
  IdentifierSegment            200          0.148     1.2%
  ScalarDatatype               200          0.134     1.1%
  FloatLiteral                  65          0.127     1.1%
  ModuleSection                 15          0.079     0.7%
  ModuleHeader                   5          0.040     0.3%
  BasePicture                    5          0.040     0.3%
  Equation                       5          0.031     0.3%
  ClippingClause                 5          0.028     0.2%
  ModuleDef                      5          0.020     0.2%
  ModuleArguments                5          0.016     0.1%
  HeaderInfo                     5          0.015     0.1%
  CodeComment                    5          0.012     0.1%
  ModuleCode                     5          0.010     0.1%
manifest and source proof (median over 5)
  cache metadata/source revision (ast_read_seconds) 0.578 ms
  cache identity status probe 0.111 ms
  source proof build 0.084 ms (files=5, bytes=18895)
```

`FileASTCache.profile_entries` verifies each signed entry through the validated
private directory handle and reports malformed or truncated entries as
`skipped_entries` instead of reading the private envelope layout itself. Its
decode profile wraps codec dispatch only during the profiling call, so the
normal decode path has no instrumentation overhead. The timed categories cover
all decoded object and leaf classes the codec constructs, including
`SourceSpan`, `IdentifierSegment`, literal classes, strings, containers,
mappings, enums, and model dataclasses.

Decode dominates the warm cache read (about 90 percent of the warm parse phase
and half of the warm load on this fixture), so a compact projection or split
cache was evaluated. The AST cache format stays at the typed codec and envelope
layout unchanged: compact projection or split caching would not remove
validation or assembly work, would add a second payload contract to verify and
version, and would risk the exact full-model parity that review and analysis
loads depend on. The cache read already verifies the header and source revision
before reading the payload, reads the payload from the header offset without
materializing the full envelope, and verifies the payload HMAC incrementally
over the header and payload views.

A `ProjectLoader` resolves one load. Discovery plans, parse outcomes, and the
registry are per-load state, so a second `resolve()` call raises rather than
doubling the plans over an existing registry; construct another loader.

### Parallel parsing

`workers` parses bodies in that many processes and defaults to `1`; the CLI
defaults to `min(8, cpu_count)` and accepts at most 32. Results do not depend
on the worker count: discovery fixes the plan order before any parse runs.

- A single-threaded caller on Linux before Python 3.14 uses `fork`, which needs
  no `__main__` guard. A caller with other threads gets `forkserver`, because
  forking a threaded process is deprecated in CPython and can inherit a lock
  another thread held at fork time. Python 3.14 and later keep the platform
  default, which no longer prefers `fork`. Discovery parses nothing,
  so the parser is not built before the pool starts. The parent warms only the
  parser itself, and every worker builds it from the on-disk Lark cache, about
  50 ms and 50 MB each; scanner patterns stay lazy until a task reaches them.
- A daemonic process may not start children, a process that is itself a pool
  worker must not start a second pool, and a load constructed while another
  load is resolving is nested. Each of those parses in that process instead of
  raising. The fallback logs one warning per load, not one per body, so a run
  that silently lost its parallelism does not look like a clean parallel load.
- Before starting a pool, the parent performs a non-touching AST cache prelookup
  for every plan. An all-hit load serves the ASTs in the parent, starts no pool,
  and transfers no AST over a pipe. A mixed load sends only the miss plans to
  workers, and each worker sets `lookup_cache=False` so it skips a duplicate
  lookup while still computing the source snapshot from the parsed bytes for the
  load proof and any cache write. The parent owns every write, so the per-user
  key and entry signatures stay single-process.
- If a pool cannot be created (a restricted sandbox, a bootstrap failure), the
  load logs and parses the missed plans in this process, retaining any
  parent-served hits and counters rather than failing.
- A worker that dies mid-load, for example under memory pressure, breaks the
  pool. The load logs that at warning level and reparses the missed plans in the
  parent while retaining parent-served hits, instead of failing, because parsing
  is the load rather than an optimisation. The warning names the pool failure,
  so a run that silently lost its parallelism does not look like a clean
  parallel load.
- An all-hit warm load with `workers > 1` starts no pool and matches serial
  order, outcomes, and `CacheInfo`. A mixed load sends only miss plans to the
  pool; a cold load pays pool startup plus parsing for every plan.

The committed cold-load benchmarks compare serial and `workers=2` over a
five-body synthetic closure. In local pytest runs, serial measured about
0.25 s and `workers=2` about 0.79 s (3.1 times slower) because each worker pays
parser warm-up and a tiny closure does not repay it. Reusable workers are
therefore not kept: the one-shot pool startup is measurable against a tiny
closure, warm all-hit loads already start no pool, and larger callers choose
`workers` explicitly. The public `workers` parameter stays the caller's lever
and its default `1` is unchanged.

## Tests that pin the project layer

| Test | What it protects |
| --- | --- |
| `tests/project/test_discovery.py` | Ordered lookup and path-list notation |
| `tests/project/test_dependencies.py` | Raw dependency entries, spans, extraction, truncation, folding, and duplicates |
| `tests/project/test_resolution.py` | Ordered definition selection and direct visibility, including the `PRIVATE_` marker |
| `tests/project/test_formats.py` | Extension selection and companion pairing |
| `tests/project/test_loader.py` | Recursive loading and post-order |
| `tests/project/test_executor_parent_hits.py` | Parent-side parallel AST hits, miss-only worker dispatch, counters, debug replay, and fallbacks |
| `tests/project/test_load_many.py` | Partial-success multi-target loading and shared closures |
| `tests/project/test_shallow_load.py` | Shallow single-target resolution, frontier unresolved facts, and partial invariants |
| `tests/project/test_index.py` | Definitions and usages across a loaded project |
| `tests/project/test_index_unit_laziness.py` | Unit-scoped lazy index families and lightweight unit catalog |
| `tests/project/test_index_queries.py` | Indexed suffix and location queries, query-scoped collection, limits, and full-build parity |
| `tests/project/test_module_selectors.py` | Canonical module path and module-type selector rules |
| `tests/project/test_query_session.py` | Reusable project query session, batch requests, and selector errors |
| `tests/project/test_deferred_binding.py` | Deferred per-unit type-reference binding and diagnostics order |
| `tests/project/test_shallow_type_binding.py` | Partial-visibility record shape handling in shallow loads |
| `tests/project/test_project_layer_branches.py` | Defensive project-layer branch paths |
| `tests/project/test_project_layer.py` | `SattLineProject` views and graph |
| `tests/project/test_cache_info.py` | Cache configuration and hit/miss diagnostics |
| `tests/project/test_load_session.py` | Shared session reuse, injectable handles, cache lifecycle, index invalidation, lookup reuse, and load stats |
| `tests/project/test_source_proof.py` | Load source proof, cached identifier fold, changed bytes, same-size restored-mtime edits, Windows fallback hashing, missing and unreadable files, and proof handoff |
| `tests/project/test_project_validation.py` | Scopes and datecodes |
| `tests/project/test_reachability.py` | Invoked module-type walk |
| `tests/project/test_lookup_cache.py` | Cache trust, invalidation, and a prune that never stats a recorded base |
| `tests/project/test_ast_cache.py` | Cache key, signature, envelope header, pruning |
| `tests/project/test_ast_cache_privacy.py` | Directory identity, key and entry links, cap during a run, foreign owner |
| `tests/project/test_ast_codec.py` | Compact AST codec round-trip, shared identity, exact types, canonical slots, corruption bounds, and old format rejection |
| `tests/project/test_validation_context_reuse.py` | Per-load validation context reuse, owner and library isolation, ambiguity refusal, and snapshot attachment |
| `tests/project/test_private_directory.py` | Descriptor and path forms of the private directory handle |
| `tests/project/test_graphics_parsing.py` | Companion parsing |
| `tests/project/test_distribution.py` | Distribution companion parsing and pairing |
| `tests/project/test_graphics_records.py` | Composite and picture display records |
| `tests/project/test_companion_fixtures.py` | Committed `.l`/`.z`/`.g`/`.y`/`.p`/`.q` fixtures written from synthetic examples, and CP1252 sidecars |
| `tests/project/test_release_audit_index.py` | Owner-aware nested records, privacy-aware visible definitions, and builtin sequence field resolution |
| `tests/project/test_public_type_graph.py` | Public record graph ownership, modifiers, shapes, ambiguity, and shared leaf expansion |
| `tests/project/test_public_scopes.py` | Public scope graph, owner/library lookup, aliases, and mapping and `GLOBAL` integration |
| `tests/project/test_release_audit_semantics.py` | Journal and event identities, conditional assignment invalidation, and cross-unit journal comparison |
| `tests/project/test_release_audit_storage.py` | Expanded module instances, recursive OpSave storage, effective identities and aliases, unresolved coverage, and instance-specialized calls |
| `tests/project/test_facts.py` | Policy-free fact query projections, selectors, outcomes, storage limits, and journal and event rows |
| `tests/project/test_search.py` | Conservative structural pattern matching, evidence, and refusals |
| `tests/project/test_contracts.py` | Module contract formals, access, mappings, child effects, limits, and errors |
| `tests/project/test_instance_scopes.py` | Concrete instance scopes, frame and nested resolution, mapping and `GLOBAL` provenance, budget and unresolved parity, ordered occurrences, and cache lifetime |
| `tests/parser/test_public_scopes.py` | Typed public lexical scopes, mapping results, aliases, and `GLOBAL` resolution |
| `tests/project/test_release_audit_graphics.py` | Authoritative cursor bindings, uncertain inspection candidates, and no graphics reference from display text or lost positioning |
