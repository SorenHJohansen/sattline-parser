# sattline-parser documentation

This directory is the durable context for anyone, human or AI agent, working on
`sattline-parser`. It documents the language infrastructure that the package
owns. It does not describe how a consumer should analyse a SattLine program.

## What this package is

`sattline-parser` is **language infrastructure** for the SattLine PLC language.
It answers "what is in this source, and how is it structured?". It does not
answer "is this program good?", "what does this program do?", or "which
variables are never used?".

A SattLine program or library is one unit made of four files: the code body,
the dependency sidecar, the graphics companion, and the distribution companion.
Draft is `.s`, `.l`, `.g`, `.p`; official is `.x`, `.z`, `.y`, `.q`. See
[project.md](project.md#artifact-formats) for how each role is resolved.

| Responsibility | Owned by | Entry point |
| --- | --- | --- |
| Grammar and tokenization | `grammar/` | `create_parser`, `SLTransformer` |
| Compressed-source preprocessing and source provenance | `preprocessing/`, `source_document.py` | `preprocess_source`, `SourceDocument` |
| AST models and transformation | `models/`, `transformer/` | `BasePicture`, `SLTransformer` |
| Shared runtime typing boundaries | `models/_reflection.py`, `_json_types.py`, `_lark_errors.py` | `dataclass_field_items`, `require_json_object`, `parse_error_fields` |
| Syntax diagnostics | `errors.py` | `describe_parse_error` |
| Shared resolution outcomes | `outcomes.py`, `validation/outcome_adapters.py`, `project/outcome_adapters.py` | `sattline_parser.outcomes` |
| Shared record graph, lexical scopes, and leaf expansion | `semantics.py`, `validation/type_graph.py`, `validation/leaf_expansion.py`, `validation/public_scope.py` | `sattline_parser.semantics` |
| Source-preserving review rows | `review.py` | `review_source_text`, `review_source_picture`, `review_source_file` |
| Declaration revision facts | `revisions.py`, `project/revisions.py` | `declaration_revisions`, `project_declaration_revisions` |
| Graphics and distribution companion parsing and data models | `project/graphics_*.py`, `project/distribution.py`, `project/models.py` | `parse_graphics_file`, `parse_distribution_file` |
| SattLine project discovery and root inventory | `project/discovery.py`, `project/inventory.py`, `project/formats.py` | `ProjectLookup`, `SourceIndex.inventory` |
| Draft/official resolution | `project/formats.py` | `LoadMode` |
| Dependency resolution, discovery planning, and project loading | `project/planner.py`, `project/planning.py`, `project/sidecar_cache.py`, `project/companion_resolution.py`, `project/executor.py`, `project/assembler.py`, `project/scope.py`, `project/loader.py`, `project/load_session.py`, `project/load_stats.py`, `project/source_proof.py`, `project/project.py` | `SattLineProject.load`, `plan_project`, `source_snapshot` |
| Language-level structural validation | `validation/` | `validate_basepicture` |
| Scalar type facts and literal inference | `validation/typing.py`, `types.py` | `sattline_parser.types` |
| Cell rendering and whole-file formatting | `formatting/` | `format_expr`, `format_source` |
| JSON-friendly model data | `serialization.py` | `to_jsonable`, `to_json` |
| Resolved project introspection: lazy fact families, definitions, references, calls, access roles, target views, module trees, instantiation graphs, parameter bindings, instance-aware calls, expanded storage inventory, concrete instance scopes and occurrences | `project/index.py`, `project/introspection.py`, `project/instantiation.py`, `project/semantic_facts.py`, `project/storage.py`, `project/instance_semantics.py`, `project/instance_scope.py`, `project/occurrence.py` | `SattLineProject.index` |
| Policy-free project fact, contract, shallow-load, and structural-search projections | `project/facts.py`, `project/contracts.py`, `project/shallow.py`, `project/search.py` | `query_facts`, `module_contract`, `SattLineProject.load_shallow`, `search_structural` |
| Generic parser and project introspection | `cli/` | the `sattline` command |

`preprocess_source` and `SourceDocument` are both importable from
`sattline_parser.preprocessing`. `SourceDocument` carries the original text and
the normalized text, plus a read-only `char_map` property: a tuple with one
original-source offset per decoded character, or `None` when the text needed no
decoding. `map_position`, `map_range`, `line_col`, and `is_decoded_range`
remap a position or span through that map.

### What it deliberately does not own

- Semantic analysis, lint policy, metrics, refactoring, or code generation.
- Cross-project business rules beyond the language-level contract and the
  dependency graph.
- Graphics correlation, asset verification, or rendering. The graphics model
  is parsed data, not a validated UI description.
- A compiler, interpreter, or runtime. The AST preserves what the source says,
  including constructs whose effect is not modelled.

The boundary is enforced by imports: `sattline-parser` never imports a consumer
tool, and its layers only point downward. See [architecture.md](architecture.md).

```mermaid
flowchart LR
    subgraph OWNED["Owned by sattline-parser"]
        G["grammar and tokenization"]
        S["source decoding and provenance"]
        A["AST and transformation"]
        D["syntax diagnostics"]
        GR["companion parsing<br/>graphics and distribution"]
        P["project discovery and loading"]
        V["language-level validation"]
        I["parser and project introspection"]
    end

    subgraph CONSUMER["Owned by the consumer"]
        L["lint policy and metrics"]
        R["refactoring and code generation"]
        C["graphics correlation and rendering"]
        B["business and machine rules"]
    end

    OWNED -->|"facts, spans, diagnostics, graphs"| CONSUMER
    CONSUMER -.->|"must not import back"| OWNED
```

## Reading paths

| If you need to | Read |
| --- | --- |
| Understand the whole package in ten minutes | this file, then [architecture.md](architecture.md) |
| Change or debug parsing | [parse-pipeline.md](parse-pipeline.md), [grammar.md](grammar.md) |
| Work on source positions or compressed files | [source-provenance.md](source-provenance.md) |
| Change the AST or transformer | [ast.md](ast.md), [transformer.md](transformer.md) |
| Add or change validation rules | [validation.md](validation.md) |
| Work on project loading or dependencies | [project.md](project.md) |
| Consume the incremental loader API | [incremental-loader-api.md](incremental-loader-api.md) |
| Work on graphics companions | [graphics.md](graphics.md) |
| Work on distribution companions | [project.md](project.md#distribution-companion) |
| Change the CLI or JSON output | [cli.md](cli.md) |
| Change builtin signatures or record fields | [builtins.md](builtins.md) |
| Run tests, fuzzing, or CI | [testing.md](testing.md) |
| Set up the repository and follow its workflow | [development.md](development.md) |
| See the stable import surface | [api.md](api.md) |
| Look up a term | [glossary.md](glossary.md) |

## Workspace tooling

The repository ships an OpenCode workspace in `.opencode/`:

- the `sattline-parser` skill, with the map, recipes, and verification ladder;
- `/verify`, `/release`, and `/review` commands;
- the read-only `parser-reviewer` subagent.

The pull request template is at `.github/pull_request_template.md`.
`scripts/check_docs.py` and the Docs workflow gate links, prose punctuation, and
Mermaid rendering. See [development.md](development.md) for the local setup.

## The package in one diagram

```mermaid
flowchart TB
    subgraph Consumers["Consumers"]
        APP["Python application"]
        AGENT["AI agent or script"]
        CI["CI job"]
    end

    subgraph Surface["Public surface"]
        API["sattline_parser.api<br/>parse_source_file, parse_source_text"]
        CLI["sattline command<br/>check, parse, query, search, review, project, facts, contract, graphics, decode, diff, corpus, rules, version"]
        PROJ["sattline_parser.project<br/>SattLineProject.load"]
    end

    subgraph Core["Language core"]
        SRC["source_io<br/>read, decode, orchestrate"]
        PRE["preprocessing<br/>coded streams, compressed markers"]
        DOC["source_document<br/>original to decoded provenance"]
        GR["grammar<br/>sattline.lark, constants, lexer"]
        LARK["Lark LALR parser<br/>contextual lexer"]
        TR["transformer<br/>SLTransformer and mixins"]
        AST["models<br/>BasePicture and expression nodes"]
        ERR["errors<br/>parse-error sentences"]
    end

    subgraph Semantic["Language-level semantics"]
        VAL["validation<br/>strict single-source rules"]
        BUILT["builtins<br/>function signatures and record fields"]
    end

    subgraph Graph["Project layer"]
        DISC["discovery and formats<br/>roots, modes, extensions"]
        LOAD["loader<br/>dependency closure, post-order"]
        CACHE["parser-owned caches<br/>lookup and AST"]
        GRAPH["models<br/>SattLineProgram, DependencyGraph"]
        GPARSE["companion parsing<br/>graphics and distribution"]
    end

    APP --> API
    APP --> PROJ
    AGENT --> CLI
    CI --> CLI

    API --> SRC
    API --> VAL
    PROJ --> LOAD

    SRC --> PRE
    SRC --> DOC
    SRC --> LARK
    SRC --> TR
    SRC --> ERR
    LARK --> GR
    TR --> AST
    TR --> GR

    VAL --> AST
    VAL --> BUILT
    LOAD --> SRC
    LOAD --> DISC
    LOAD --> VAL
    LOAD --> GPARSE
    LOAD --> CACHE
    LOAD --> GRAPH
    CLI --> API
    CLI --> PROJ
    CLI --> VAL
    CLI --> GPARSE
```

## Core invariants

1. **Strict, no silent fallback.** An unknown compressed marker raises
   `PreprocessError`. A source that does not parse raises. `SattLineProject.load`
   is all or nothing: a project load failure raises instead of returning a
   partial project. `load_many` is the explicit per-target form, returning a
   result for each target and keeping the targets that succeeded. Nothing is
   silently dropped.
2. **Positions refer to the original text.** Marker-compressed text keeps a
   per-character map, so every `SourceSpan`, diagnostic, and parse error points
   into the text the user supplied. A binary coded stream is decoded before a
   source document exists, so its positions refer to the decoded text.
3. **One grammar is canonical.** `src/sattline_parser/grammar/sattline.lark` is
   the single grammar. `constants.py` supplies its placeholders, and
   `keywords.py` applies case-insensitive keyword matching. The parser cache
   key includes the resolved grammar fingerprint, so a grammar change cannot
   be served a stale cache.
4. **The AST is data, not policy.** The transformer preserves structure,
   spelling, comments, and source order. Validation lives in `validation/` and
   is opt-in through `parse_and_validate` or the project loader.
5. **The CLI adds no semantics.** Every command maps onto a documented library
   call, and the source commands report problems in one finding shape. Exit
   codes are the contract.
6. **Layers point downward.** `source_io` imports neither `api` nor `project`,
   so the project layer can build on it without a cycle. The project layer may
   import the parser core. The public `api` façade re-exports the parser core
   only; the top-level package resolves every documented export lazily from its
   defining module, including the graphics and distribution entry points from
   `project`, on first access.

## Documentation maintenance

This repository is maintained by AI agents. Treat these documents as part of
the product:

- When a public behaviour changes, update the matching document in the same
  change.
- When a new module or subpackage is added, add it to
  [architecture.md](architecture.md) and to the repo map in `AGENTS.md`.
- When a rule, diagnostic code, or JSON schema changes, update
  [validation.md](validation.md) or [cli.md](cli.md).
- Keep Mermaid diagrams in sync with the import graph. A diagram that lies is
  worse than no diagram. `python scripts/check_docs.py` checks links and prose,
  and the Docs workflow renders every diagram.
- Follow `AGENTS.md` for writing style: no dashes used as punctuation, describe
  behaviour rather than origin, and keep the public tree free of third-party
  identifiers.
