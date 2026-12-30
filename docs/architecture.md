# Architecture

## Layer model

The package is a stack of layers. A layer may import the layer below it, never
the layer above. The split exists so the project layer can load files without
importing the public façade back, and so validation can run without a project.

```mermaid
flowchart TB
    subgraph L6["Presentation"]
        CLI["cli/"]
        MAIN["__main__.py"]
    end

    subgraph L5["Public façade"]
        INIT["__init__.py"]
        API["api.py"]
        ASTSURF["ast.py"]
        TYPEFACTS["types.py"]
        SEMANTICS["semantics.py"]
        REVIEW["review.py"]
        FORMATTING["formatting/"]
        SERIAL["serialization.py"]
    end

    subgraph L4["Project layer"]
        PROJECT["project/"]
    end

    subgraph L3["Language semantics"]
        VALIDATION["validation/"]
        BUILTINS["builtins/"]
    end

    subgraph L2["Parse core"]
        SOURCE_IO["source_io.py"]
        INCREMENTAL["incremental/"]
        TRANSFORMER["transformer/"]
        MODELS["models/"]
        DIFF["diff.py"]
        REVISIONS["revisions.py"]
        ERRORS["errors.py"]
        OUTCOMES["outcomes.py"]
        JSON_DATA["_json_data.py"]
    end

    subgraph L1["Language facts"]
        GRAMMAR["grammar/"]
        PREPROCESS["preprocessing/"]
        SOURCE_DOC["source_document.py"]
        NAMES["names.py"]
        MODULE_SELECTORS["module_selectors.py"]
        JSON_TYPES["_json_types.py"]
        LARK_ERRORS["_lark_errors.py"]
        CACHE_SECURITY["_cache_security.py"]
    end

    MAIN --> CLI
    CLI --> INIT
    CLI --> API
    CLI --> ASTSURF
    CLI --> PROJECT
    CLI --> VALIDATION
    CLI --> PREPROCESS
    CLI --> SERIAL
    CLI --> ERRORS
    CLI --> NAMES
    CLI --> JSON_TYPES
    INIT --> API
    INIT --> MODELS
    INIT --> REVISIONS
    INIT --> PREPROCESS
    INIT --> TRANSFORMER
    INIT --> VALIDATION
    INIT --> SERIAL
    INIT --> GRAMMAR
    INIT -.->|lazy first access| PROJECT
    API --> SOURCE_IO
    API --> DIFF
    API --> REVISIONS
    API --> ERRORS
    API --> PREPROCESS
    API --> VALIDATION
    API --> MODELS
    API --> TRANSFORMER
    API --> SOURCE_DOC
    REVIEW --> SOURCE_IO
    REVIEW --> MODELS
    REVIEW --> PREPROCESS
    REVIEW --> NAMES
    REVIEW --> MODULE_SELECTORS
    DIFF --> MODELS
    REVISIONS --> MODELS
    REVISIONS --> NAMES
    ASTSURF --> MODELS
    TYPEFACTS --> MODELS
    TYPEFACTS --> VALIDATION
    FORMATTING --> MODELS
    FORMATTING --> GRAMMAR
    OUTCOMES --> MODELS
    JSON_DATA --> MODELS
    SEMANTICS --> OUTCOMES
    SEMANTICS --> VALIDATION
    SERIAL --> JSON_DATA
    SERIAL --> MODELS
    PROJECT --> SOURCE_IO
    PROJECT --> INCREMENTAL
    PROJECT --> VALIDATION
    PROJECT --> MODELS
    PROJECT --> BUILTINS
    PROJECT --> GRAMMAR
    PROJECT --> TRANSFORMER
    PROJECT --> PREPROCESS
    PROJECT --> ERRORS
    PROJECT --> NAMES
    PROJECT --> REVISIONS
    PROJECT --> MODULE_SELECTORS
    PROJECT --> JSON_TYPES
    PROJECT --> LARK_ERRORS
    PROJECT --> OUTCOMES
    PROJECT --> JSON_DATA
    VALIDATION --> MODELS
    VALIDATION --> OUTCOMES
    VALIDATION --> BUILTINS
    VALIDATION --> NAMES
    VALIDATION --> GRAMMAR
    VALIDATION --> ERRORS
    BUILTINS --> MODELS
    BUILTINS --> NAMES
    BUILTINS --> JSON_TYPES
    SOURCE_IO --> TRANSFORMER
    SOURCE_IO --> MODELS
    SOURCE_IO --> ERRORS
    SOURCE_IO --> GRAMMAR
    SOURCE_IO --> PREPROCESS
    SOURCE_IO --> SOURCE_DOC
    SOURCE_IO --> CACHE_SECURITY
    INCREMENTAL --> SOURCE_IO
    INCREMENTAL --> TRANSFORMER
    INCREMENTAL --> MODELS
    INCREMENTAL --> GRAMMAR
    INCREMENTAL --> PREPROCESS
    INCREMENTAL --> SOURCE_DOC
    INCREMENTAL --> REVISIONS
    INCREMENTAL --> ERRORS
    INCREMENTAL --> NAMES
    TRANSFORMER --> MODELS
    TRANSFORMER --> GRAMMAR
    TRANSFORMER --> NAMES
    TRANSFORMER --> JSON_TYPES
    MODELS --> GRAMMAR
    MODELS --> NAMES
    MODELS -.->|lazy display render| FORMATTING
    ERRORS --> GRAMMAR
    ERRORS --> SOURCE_DOC
    ERRORS --> LARK_ERRORS
    SOURCE_DOC --> LARK_ERRORS
    PREPROCESS --> SOURCE_DOC
    PREPROCESS --> GRAMMAR
    PREPROCESS --> JSON_TYPES
```

The important import-direction rules:

- `source_io` imports neither `api` nor `project`. It is the shared floor.
- `project/` is layered internally: `planner` resolves, `executor` parses,
  `assembler` registers, `scope` validates. `loader.py` is the orchestrator
  over those four, and `identity.py` names the comparison rules they share.
  `dependencies.py` holds the raw and effective dependency model,
  `unit_names.py` holds the shared bare unit-name rule, and `resolution.py`
  provides the ordered definition selector used by `scope.py`, `reachability.py`,
  `index.py`, and the project view. `load_session.py` owns the reusable ordered
  lookup, companion index, sidecar declaration cache, and lookup, whole-file
  AST, and fragment cache-handle lifecycle for one run; `inventory.py` defines
  the read-only root inventory value types
  built from the source index, `sidecar_cache.py` owns the metadata-validated
  sidecar declaration cache, `companion_resolution.py` shares path-only
  companion resolution between assembly and planning, and `planning.py` builds
  the discovery-only `ProjectPlan` without parsing; `load_stats.py` defines the
  public immutable load counters and phase timings and the internal accumulator
  shared by the loading phases. `index.py` builds the resolved project index
  lazily by family from the immutable snapshot using that shared resolver and
  the `ScopeBuilder`; `introspection.py` holds the resolved fact, access-role,
  and module-tree value types, `storage.py` expands concrete module instances
  and recursive storage under target scopes and budgets, `instance_scope.py`
  resolves concrete instance scopes and bindings over that expansion,
  `occurrence.py` holds ordered expanded-code occurrence values,
  `instantiation.py` builds static and concrete instantiation graphs, and
  `instance_semantics.py` specializes module-type call facts. The package
  imports parser-core modules such as `source_io.parse_source_bytes` and
  `validation.validate_basepicture`. It never imports `api`.
- `incremental/` sits beside `source_io` in the parse core: layout scanning,
  declaration fragment parsing, and immutable span rebasing over `grammar/`,
  `preprocessing/`, `source_document.py`, `models/`, `transformer/`, and
  `source_io.py`. It does not import `project/` or `validation/`.
  `project/incremental.py` owns file assembly and fallback over it, and
  `project/fragment_cache.py` owns the persisted layout and fragment records.
- `api.py` re-exports `source_io`, `diff`, `errors`, `preprocessing`,
  `validation`, and `revisions`, and owns `parse_and_validate`, the one entry
  point that composes parsing with the validator. `source_io` therefore stays
  parse-only and never imports the validation layer. The top-level package
  resolves every documented export lazily from its defining module, including
  the graphics and distribution entry points from the project layer, so
  importing `sattline_parser` or `sattline_parser.api` does not load `project/`.
- `ast.py` is a façade over `models/`: every node, clause, tail, and walker
  name crosses one import door, and it depends on nothing above `models/`.
- `types.py` is a façade over the pure type facts in `validation/typing.py`.
  Expression typing that needs a validation scope stays in the validation
  layer, not in the public module.
- `review.py` builds compact source-preserving review rows over `source_io`,
  `models`, `preprocessing`, and `module_selectors`. It imports neither
  `project` nor the formatter, and slices the exact text whose coordinates the
  parser used. `module_selectors.py` is the pure shared selector value type and
  matching rule used by review, project contracts, facts, search, and queries;
  it imports only `names.py` and the standard library. The project-layer wrapper
  `project/module_selectors.py` adds known-path helpers that need
  `ProjectIndex` without placing that dependency under review.
- `outcomes.py` is the pure layer-2 shared result model. It imports only the
  standard library and `models.ast_model.SourceSpan`, never validation or
  project. Validation and project adapt their internal status families to it
  through exhaustive adapters in their own layers.
- `_json_data.py` is the lower-layer model-to-JSON conversion core. It depends
  only on models; the public layer-5 `serialization.py` re-exports it, and
  project fact projections use it without importing the public façade.
- `semantics.py` is the public semantic façade over outcomes, the owner-aware
  record graph, lexical scopes, and leaf expansion. It imports outcomes and
  validation, never project. `ProjectIndex.type_graph(unit)` and
  `ProjectIndex.scope_graph(unit)` return the public facade types backed by the
  same canonical internal graph and scope builder.
- `formatting/` renders AST values. It imports `models/`, and the model
  `__str__` renderers call it at display time, so `models/` has no module-level
  import edge into `formatting/`. The downward-only rule therefore holds, and
  the public rendering helpers are still the same code path as model display.
- The shared typing boundary helpers stay low in the stack: `_json_types.py`
  and `models/_reflection.py` use only the standard library, and `_lark_errors.py`
  depends only on Lark. Higher layers call them instead of repeating casts and
  dynamic attribute probes.
- `cli/` imports the public API and the project layer, and duplicates no parse
  or validation behaviour.
- `sattline_parser.constants` is the top-level re-export of
  `grammar.constants`, the public vocabulary for grammar keywords, token types,
  and property-map keys. Consumers that need a spelling import it from there
  rather than from a transformer or model module.

## Module map

| Path | Responsibility | Read when |
| --- | --- | --- |
| `src/sattline_parser/__init__.py` | Public names and version, with all documented names resolved lazily from their defining modules | You need the stable import surface |
| `src/sattline_parser/__version__.py` | Calendar package version | You cut a release |
| `src/sattline_parser/__main__.py` | `python -m sattline_parser` entry point | You change module invocation |
| `src/sattline_parser/_cache_security.py` | Private cache directory checks and platform-specific cache security | You change cache privacy or Windows ACL handling |
| `src/sattline_parser/api.py` | Public façade over `source_io`, `diff`, `errors`, `models`, `transformer`, and `validation`; owns `parse_and_validate` | You add a public parse, diff, or validation entry point |
| `src/sattline_parser/diff.py` | Semantic module-path snapshots and diff over `semantic_fingerprint` | You change module-path semantic comparison |
| `src/sattline_parser/ast.py` | Supported AST surface: every node, clause, tail, and the walker | You import or document the model |
| `src/sattline_parser/types.py` | Public scalar type facts and literal inference | You import a type fact in a consumer |
| `src/sattline_parser/outcomes.py` | Policy-free shared resolution outcomes, origins, candidates, links, and storage snapshots | You consume or adapt resolution results |
| `src/sattline_parser/_json_data.py` | Lower-layer model-to-JSON conversion core and streaming encoder shared by serialization, CLI, and project projections | You change JSON conversion rules |
| `src/sattline_parser/semantics.py` | Public façade over shared outcomes, record graph, lexical scopes, and leaf expansion | You import shared semantic APIs |
| `src/sattline_parser/revisions.py` | Declaration revision facts from datecodes and full source ranges, shared grouping, and guarded comparison | You add or change declaration revision facts or fallback rules |
| `src/sattline_parser/review.py` | Source-preserving compact review rows and exact source slices | You add review rows or slice source spans |
| `src/sattline_parser/serialization.py` | JSON-friendly data for the model | You export AST data |
| `src/sattline_parser/source_io.py` | Parser cache, decoding, the source-to-`BasePicture` pipeline | You change parse orchestration |
| `src/sattline_parser/incremental/` | Incremental layout scanner, declaration fragment parser, and immutable span rebase pass | You change incremental parse primitives or span rebasing |
| `src/sattline_parser/source_document.py` | Original/normalized text and offset mapping | You change positions |
| `src/sattline_parser/_lark_errors.py` | Typed snapshots of parse-failure fields and position writes | You format or remap a parse error |
| `src/sattline_parser/_json_types.py` | Recursive JSON value types and runtime validation helpers | You decode catalogue, cache, or CLI JSON |
| `src/sattline_parser/errors.py` | Parse-error sentences, structured details, logging | You change diagnostics |
| `src/sattline_parser/names.py` | CP1252 identifier folding | You compare identifiers |
| `src/sattline_parser/module_selectors.py` | Canonical slash/dot module path and module-type selector value type, parsing, known-path classification, and instance type-name tracking | You change module selector matching |
| `src/sattline_parser/grammar/` | Lark grammar, constants, keyword casing, custom lexer | You change the language |
| `src/sattline_parser/preprocessing/` | Coded stream decoding, compressed markers, IDE layout | You change source decoding |
| `src/sattline_parser/models/` | AST dataclasses and expression nodes | You change the tree |
| `src/sattline_parser/models/_reflection.py` | Typed dataclass field reflection returning `object` values | You traverse AST nodes structurally |
| `src/sattline_parser/models/_schema.py` | Public dataclass field views, generic equality, repr, hash, and canonical slot state for slotted model nodes | You change canonical AST storage or model method plumbing |
| `src/sattline_parser/models/datecode.py` | Written and effective reduced datecode helper | You change datecode semantics |
| `src/sattline_parser/models/identifiers.py` | Identifier segments, folded segment paths, and quoted-segment parsing | You change dotted name structure |
| `src/sattline_parser/models/semantics.py` | Versioned semantic fingerprint, presentation field-role registry, and closed expression and statement kinds | You change semantic comparison, field classification, or node kinds |
| `src/sattline_parser/transformer/` | `SLTransformer` and responsibility mixins | You change tree construction |
| `src/sattline_parser/validation/` | Strict single-source rules, immutable scopes, generated SFC declarations, mapping storage and aliases, typing | You add a rule |
| `src/sattline_parser/validation/context.py` | Per-load owner-aware validation context sharing declarations, record definitions, and unit contexts | You change validation construction reuse or ownership |
| `src/sattline_parser/validation/scope_builder.py` | Immutable scope construction over a picture and visible definitions or target view | You change scope ownership or module paths |
| `src/sattline_parser/validation/outcome_adapters.py` | Exhaustive validation-side adapters into shared resolution outcomes | You map a validation status or binding fact |
| `src/sattline_parser/validation/type_graph.py` | Canonical owner-aware record graph, public `RecordGraph` facade, and shared modifier derivation | You change record, field, shape, or owner semantics |
| `src/sattline_parser/validation/public_scope.py` | Public read-only scope graph, mapping, alias, and `GLOBAL` facade over canonical validation scopes | You change public scope results or resolution APIs |
| `src/sattline_parser/validation/leaf_expansion.py` | Shared leaf expansion core, issue callback, and per-graph bounded cache | You change leaf ordering, issues, or caching |
| `src/sattline_parser/validation/sequence_declarations.py` | Generated SFC variables and capability-gated field availability | You change SFC status fields |
| `src/sattline_parser/validation/mapping_storage.py` | Parameter mapping storage, effective bindings, field offsets, `GLOBAL` lookup | You change mapping or alias semantics |
| `src/sattline_parser/validation/type_rules.py` | Operation-specific assignment, comparison, and conditional type rules | You change expression type policy |
| `src/sattline_parser/builtins/` | Generated function catalogue and record specs | You change builtin facts |
| `src/sattline_parser/builtins/strings.py` | Native string operation specs, effects, and bounded values | You change string operation facts |
| `src/sattline_parser/formatting/` | `__str__`, public expression rendering, and whole-file source formatting | You change rendered output |
| `src/sattline_parser/project/` | Discovery, identity, planning, parsing, assembly, validation scope, graphics, distribution, caches | You change project behaviour |
| `src/sattline_parser/project/project.py` | `SattLineProject` registry, graph, lazy index, and project-level entry points | You change the loaded project view |
| `src/sattline_parser/project/models.py` | Project value models: `SattLineProgram`, `DependencyGraph`, `ProgramFormat`, distribution models | You change a project model |
| `src/sattline_parser/project/discovery.py` | Ordered roots, `ProjectLookup`, `SourceIndex`, and path resolution | You change discovery |
| `src/sattline_parser/project/inventory.py` | Read-only `RootInventory`, `InventoryFile`, `FileMetadata`, `NameCollision`, and extension classification | You change root inventory values |
| `src/sattline_parser/project/sidecar_cache.py` | Metadata-validated sidecar declaration cache, source proof capture, and workspace sidecar enumeration | You change sidecar declaration caching, proof, or enumeration |
| `src/sattline_parser/project/snapshot_keys.py` | Pure deterministic snapshot revision, load proof, and key models: versioned unit, analysis, load proof, closure, and project keys with canonical domain-separated SHA-256 over language identity and content proofs | You change snapshot key identity, hashing, or proof state |
| `src/sattline_parser/project/unit_records.py` | Strict versioned JSON codec for persisted version 3 unit analysis records pairing a load-proof key digest with source proof, full revision context, input-proof mapping, advisory analysis key digest, and declaration inventory | You change unit record encoding, decoding, or schema validation |
| `src/sattline_parser/project/semantic_cache.py` | Signed per-proof-key semantic cache for version 3 unit records with stale-candidate detection, read-only and disabled handles | You change semantic cache format, identity, pruning, or handle behavior |
| `src/sattline_parser/project/_store_envelope.py` | Shared signed-envelope machinery (magic and key-file binding, header parsing, signature verification, atomic entry IO) used by the semantic cache and the access cache | You change envelope signing, header shape, or key-file handling |
| `src/sattline_parser/project/access_gate.py` | Project-level exact content gate listing for the resolved-access cache: per-registry unit identity, content SHA-256, and display metadata with a strict codec and fail-closed post-load computor | You change access cache gate inputs, listing fields, or listing codec |
| `src/sattline_parser/project/access_records.py` | Strict versioned JSON codec for the project-level resolved-access record pairing the gate listing with per-unit access tuples | You change access record encoding, decoding, or schema validation |
| `src/sattline_parser/project/access_cache.py` | Signed project-level resolved-access store under `<cache_dir>/accesses` with fail-closed loads, read-only and disabled handles, and pruning | You change access cache format, identity, pruning, or handle behavior |
| `src/sattline_parser/project/access_reuse.py` | Session-layer consumer and opportunistic save for the resolved-access cache: all-or-nothing attach, per-operation owned handles, and per-session counters | You change access cache consumption, attach behavior, or save timing |
| `src/sattline_parser/project/snapshot_adapter.py` | Adapters from a loaded `SattLineProject` to snapshot key inputs with fail-closed source proof and trust behavior | You change snapshot key input construction from loaded projects |
| `src/sattline_parser/project/revision_reuse.py` | Loader-side pre-ProjectIndex declaration revision inventory reuse through the semantic cache's version 3 unit records, driven by resolve and resolve_many | You change semantic cache consumption during project loads |
| `src/sattline_parser/project/source_proof.py` | Immutable `SourceSnapshot` proof of path, metadata, and exact SHA-256 for loaded artifact bytes | You change source proof fields or hashing |
| `src/sattline_parser/project/revisions.py` | Source-proven project declaration revision facts; `unit_revision_context` now lives in `ownership.py` | You change project revision fact integration or source-proof coupling |
| `src/sattline_parser/project/planning.py` | Discovery-only `plan_project` and `ProjectPlan` over the shared session | You change public planning results or diagnostics |
| `src/sattline_parser/project/companion_resolution.py` | Shared path-only graphics and companion resolution diagnostics | You change companion path probing |
| `src/sattline_parser/project/load_session.py` | Shared per-run lookup, companion index, sidecar cache, lookup, AST, fragment, and semantic cache handles, lifecycle, invalidation, and session planning | You change session reuse or cache ownership |
| `src/sattline_parser/project/load_stats.py` | Immutable `LoadStats` snapshot with lookup, AST, and semantic cache counters, and internal load-work accumulator | You change load counters or phase timing fields |
| `src/sattline_parser/project/formats.py` | Extension tables, mode selection, and companion index | You change artifact format rules |
| `src/sattline_parser/project/errors.py` | Structured project load errors | You change load failure types |
| `src/sattline_parser/project/ast_cache.py` | HMAC-signed per-file AST cache and read-only cache status probe | You change AST cache format, keys, pruning, or status |
| `src/sattline_parser/project/fragment_cache.py` | Signed per-path incremental layout and fragment AST cache with read-only worker handles | You change fragment cache format, identity, pruning, or read-only behavior |
| `src/sattline_parser/project/incremental.py` | Incremental source assembly from cached declaration fragments with full-parse fallback | You change incremental reuse, fallback, or instrumentation |
| `src/sattline_parser/project/ast_codec.py` | Compact typed AST cache payload codec with a static class registry and bounded validation | You change AST cache payload encoding or decoding |
| `src/sattline_parser/project/lookup_cache.py` | JSON lookup cache for ordered artifact resolutions | You change lookup cache behavior |
| `src/sattline_parser/project/parallel.py` | Worker pool start-method selection and nested-load detection | You change parallel loading |
| `src/sattline_parser/project/plan.py` | Plan representation shared by planner, executor, and assembler | You change plan data gathered during discovery |
| `src/sattline_parser/project/reachability.py` | Invoked module-type reachability walk | You change validation scoping |
| `src/sattline_parser/project/distribution.py` | Distribution companion parser and pairing | You change distribution parsing |
| `src/sattline_parser/project/_atomic.py` | Atomic file writes and private directory operations | You change cache file I/O |
| `src/sattline_parser/project/_cycles.py` | Dependency cycle enumeration and canonicalization | You change cycle reporting |
| `src/sattline_parser/project/graphics_cursor.py` | Sequential graphics cursor with typed reads and source offsets | You change record positioning |
| `src/sattline_parser/project/graphics_bindings.py` | Binding scanner, typed literal parsing, expression keyword tokenising, payload position maps | You change binding payloads or expression parsing |
| `src/sattline_parser/project/graphics_paths.py` | Graphical module navigation grammar, resolver, candidates, and dependency facts | You change module path navigation |
| `src/sattline_parser/project/graphics_parsing.py` | Sequential graphics companion records and picture targets | You change record parsing |
| `src/sattline_parser/project/instantiation.py` | Static module-type and concrete expanded instantiation graph value types and builders | You change instantiation graph semantics |
| `src/sattline_parser/project/dependencies.py` | Raw dependency entries, effective lookup order, positions, duplicate and normalization facts | You change dependency declaration semantics |
| `src/sattline_parser/project/unit_names.py` | Shared bare unit-name validation without filesystem checks | You change what a unit name may contain |
| `src/sattline_parser/project/resolution.py` | Ordered definition selection, privacy status, and direct-visibility lookup maps | You change definition ownership or lookup order |
| `src/sattline_parser/project/outcome_adapters.py` | Exhaustive project-side adapters from selection, storage, instantiation, journal, and event states into shared outcomes | You map a project fact or status |
| `src/sattline_parser/project/ownership.py` | Shared program file, library, and source ownership convention for rows and facts, plus `unit_revision_context` shared by the loader-side revision reuse consumer and project-level revision facts | You change how project rows name source ownership or revision context |
| `src/sattline_parser/project/validation_rows.py` | Validation row ownership projection matching inspection row file, library, and source conventions | You change validation row output |
| `src/sattline_parser/project/module_selectors.py` | Project known-path helpers and instance candidate paths over the shared selector core | You change selector validation or project selector paths |
| `src/sattline_parser/project/facts.py` | Policy-free fact family query projection with shared outcomes and selectors | You add or change a fact query family |
| `src/sattline_parser/project/query_session.py` | Reusable project query session, request validation, batch request parsing, and row projections | You change project query or batch request behavior |
| `src/sattline_parser/project/contracts.py` | Per-module definition and instance contract summary over resolved project facts | You change contract summary fields or access evidence |
| `src/sattline_parser/project/search.py` | Conservative structural pattern parser and AST search over loaded projects | You change structural pattern matching or refusals |
| `src/sattline_parser/project/shallow.py` | Partial single-target project resolution value types and frontier facts | You change shallow result semantics |
| `src/sattline_parser/project/planner.py` | Resolve names into post-order plans; artifact-keyed cycle detection | You change dependency discovery |
| `src/sattline_parser/project/executor.py` | Parse planned bodies, worker pool, whole-file and incremental fragment cache reads, parent cache writes, failure records | You change parsing or parallelism |
| `src/sattline_parser/project/assembler.py` | Registry entries, origins, companions | You change what a loaded unit carries |
| `src/sattline_parser/project/scope.py` | Validation scope, datecode conflicts, module-type recursion | You change a project-level rule |
| `src/sattline_parser/project/identity.py` | Language and filesystem identity types | You compare a name or a path |
| `src/sattline_parser/project/index.py` | Lazy resolved project index families, definitions, references, calls, access roles, target views, ordered merge view, module trees, instantiation graphs, parameter bindings | You answer a project introspection query |
| `src/sattline_parser/project/introspection.py` | Resolved index fact and module-tree value types | You consume resolved definitions, references, calls, or module nodes |
| `src/sattline_parser/project/semantic_facts.py` | Journal and event semantic call relationships over resolved records, offsets, aliases, and journal identities | You change journal or event facts |
| `src/sattline_parser/project/storage.py` | Expanded module instances, recursive record storage, effective storage identities and modifiers, aliases, unresolved coverage, and concrete runtime scope snapshots | You change storage expansion or OpSave inventory facts |
| `src/sattline_parser/project/instance_scope.py` | Read-only concrete-instance scopes, variable, mapping, and `GLOBAL` resolution over one expansion | You change concrete instance scope resolution |
| `src/sattline_parser/project/occurrence.py` | Ordered expanded-code reference, assignment, and call occurrence values | You change expanded occurrence views |
| `src/sattline_parser/project/instance_semantics.py` | Instance-aware specialization of calls through module-type parameter mappings | You change instance call facts or module-type specialization |
| `src/sattline_parser/cli/` | The `sattline` command | You change the interface |
| `src/sattline_parser/cli/_metadata.py` | Static command names, help lines, schema ids, and subparser protocol before command modules load | You change command registration metadata |
| `src/sattline_parser/cli/_project_load.py` | Shared project roots and project-load flag helper | You change project loading options for commands |
| `fuzzing/fuzz_harness.py` | Hard-timeout fuzzing and corpus regression | You change fuzzing |
| `tests/` | Parser, project, CLI, builtins, packaging suites | You verify a change |
| `docs/` | This documentation | You need the design intent |

## Request flow

### Single file

```mermaid
sequenceDiagram
    autonumber
    participant Caller
    participant API as api.py
    participant IO as source_io
    participant PRE as preprocessing
    participant DOC as SourceDocument
    participant LARK as Lark + lexer
    participant TR as SLTransformer
    participant VAL as validation

    Caller->>API: parse_source_file(code_path)
    API->>IO: parse_source_file(code_path)
    IO->>IO: read bytes, strip UTF-8 BOM
    alt coded stream
        IO->>PRE: decode_coded_stream
    else cp1252 text
        IO->>IO: decode cp1252, tolerate undefined bytes in comments only
    end
    IO->>IO: parse_source_bytes -> parse_source_text
    IO->>PRE: preprocess_source(text)
    PRE->>DOC: SourceDocument(original, normalized, char_map)
    IO->>LARK: parse(normalized_text)
    LARK-->>IO: Lark Tree with normalized positions
    IO->>DOC: remap_tree_to_original(tree)
    IO->>TR: transform(tree)
    TR-->>IO: BasePicture
    IO-->>API: BasePicture
    API-->>Caller: BasePicture
    opt parse_and_validate
        API->>VAL: validate_basepicture(bp)
        VAL-->>API: tuple[Diagnostic, ...]
    end
```

### Whole project

```mermaid
sequenceDiagram
    autonumber
    participant Caller
    participant P as SattLineProject
    participant L as ProjectLoader
    participant PL as ProjectPlanner
    participant D as ProjectLookup
    participant FS as filesystem
    participant X as ParseExecutor
    participant S as source_io
    participant A as ProjectAssembler
    participant V as ProjectValidator

    Caller->>P: load(roots, mode, targets, validate)
    P->>L: ProjectLoader(...).resolve(targets)
    loop each dependency, depth first
        L->>PL: resolve targets
        PL->>D: find_code_with_base(name)
        D->>FS: indexed or stat lookup in ordered roots
        FS-->>D: code path and resolving base
        PL->>D: find_deps_beside(code_path, name)
        D-->>PL: .l/.z path or None
        PL->>PL: read dependency names
        PL->>PL: visit each dependency first
        PL->>PL: append the plan after its dependencies
    end
    L->>X: parse(plans)
    X->>X: whole-file cache miss -> incremental fragment parse
    X->>S: parse_source_bytes_incremental / parse_source_bytes
    S-->>X: BasePicture
    L->>A: assemble(plans, outcomes)
    A->>A: record origin, datecodes, sidecar state
    A->>A: parse graphics and distribution companions when present
    alt validate=INVOKED
        L->>V: validate targets, and only invoked library module types
    else validate=FULL
        L->>V: validate every loaded unit
    end
    L-->>P: registry, diagnostics
    P-->>Caller: SattLineProject
```

## Package boundaries

```mermaid
graph LR
    CONSUMER["consumer tooling"] -->|imports| PUBLIC["sattline-parser public API"]
    PUBLIC --> CORE["language core"]
    CORE --> FACTS["grammar, source, AST"]
    CONSUMER -.->|must not be imported by| FACTS
```

The dashed edge is the rule that keeps the package shippable on PyPI: the
parser package must never import a linter, an editor integration, a report
generator, or any other consumer. If a feature needs consumer knowledge, it
belongs in the consumer and not here.

## Design decisions worth knowing

| Decision | Why |
| --- | --- |
| Lark LALR with a contextual lexer | Deterministic parsing, fast enough for batch project loads, and a grammar file that is readable on its own |
| Custom `SattLineLexer` | Nesting `(* ... *)` comments cannot be modelled safely by a merged LALR state machine |
| Per-character source map instead of re-parsing | One parse, and every span still points at the original bytes |
| AST as frozen dataclasses where possible | Hashable, comparable, picklable, and safe to share between the parser and a consumer |
| Validation separate from parsing | Consumers choose whether they want language rules; the project loader chooses the scope |
| Parser-owned caches keyed by grammar fingerprint | A warm cache can never disagree with a cold one after a grammar change |
| One finding shape in the CLI | Agents branch on exit codes and JSON, not on prose |
| Versioned semantic fingerprint with no persisted use | Presentation-free canonical bytes compare revisions or parser output without adding another cache format; the grammar and code fingerprints still invalidate caches |
