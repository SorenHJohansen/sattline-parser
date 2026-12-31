# AGENTS.md

> AI control-plane entry for the standalone `sattline-parser` package.

## Quick Reference

**Purpose:** `sattline-parser` owns the SattLine grammar, AST models, and `SLTransformer`. It is a standalone parser core for the SattLine language.
**Scope:** language infrastructure only. It owns grammar and tokenization, compressed-source preprocessing and provenance, AST models and transformation, syntax diagnostics, graphics and distribution companion parsing, project discovery, draft/official resolution, dependency resolution and loading, language-level structural validation, and generic parser/project introspection. It does **not** own analysis policy, lint rules, metrics, refactoring, code generation, graphics correlation, rendering, or consumer-specific behaviour.
**Boundary:** this package is self-contained and standalone; it must never import from or depend on other tooling packages. It ships standalone on PyPI as an external dependency.
**Documentation:** `docs/README.md` is the index. Read it before changing an unfamiliar subsystem.
**Communication:** terse and concrete.

## Repo Map

| Path | Role |
| --- | --- |
| `docs/README.md` | Documentation index and responsibility boundary |
| `docs/architecture.md` | Layers, module map, import rules, request flow |
| `docs/parse-pipeline.md` | Bytes to `BasePicture`, failure taxonomy |
| `docs/grammar.md` | Grammar template, lexer, comments, name folding |
| `docs/source-provenance.md` | `SourceDocument`, coded streams, marker decoding |
| `docs/ast.md` | AST model hierarchy and invariants |
| `docs/transformer.md` | Transformer mixins and construction |
| `docs/validation.md` | Strict single-source rules and diagnostic codes |
| `docs/project.md` | Discovery, formats, loading, caches, reachability |
| `docs/graphics.md` | `.g` / `.y` companion parsing |
| `docs/cli.md` | Commands, exit codes, findings, JSON schemas |
| `docs/builtins.md` | Builtin catalogue and record field tables |
| `docs/api.md` | Public import surface and stability boundary |
| `docs/testing.md` | Suites, coverage, fuzzing, CI |
| `docs/development.md` | Setup, workflow, conventions, release |
| `docs/glossary.md` | Terms and file-extension table |
| `.opencode/skills/sattline-parser/SKILL.md` | Repo-local skill: map, invariants, recipes, verification |
| `.opencode/commands/` | Repo-local commands: `verify`, `release`, `review` |
| `.opencode/agents/parser-reviewer.md` | Read-only review subagent |
| `.github/pull_request_template.md` | PR checklist for boundary, tests, docs, generated files |
| `scripts/check_docs.py` | Link, anchor, prose, and Mermaid checks for `docs/`, `.opencode/`, `changelog.d/`, the root Markdown files, and the PR template |
| `scripts/check_typing_ratchet.py` | Allowlisted escape-hatch and suppression ratchet for `src`, `tests`, `benchmarks`, `fuzzing`, and `scripts` |
| `scripts/build_changelog.py` | Validate `changelog.d/` fragments, preview `[Unreleased]`, or cut a dated release |
| `changelog.d/` | One fragment per user-visible change, named `<slug>.<type>.md` |
| `opencode.json` | OpenCode LSP, formatter, edit-deny, and destructive-deletion shell gates |
| `.github/workflows/ci.yml` | Lint, typecheck, tests, coverage, fuzzing, security, docs, packaging, compatibility |
| `.github/workflows/publish.yml` | Tag validation and PyPI trusted publishing |
| `.github/workflows/docs.yml` | Docs CI: links, prose, and Mermaid rendering |
| `src/sattline_parser/api.py` | Public parser-core façade: re-exports the parse pipeline from `source_io`, `diff`, `revisions`, `PARSE_FAILURES`, `ParseErrorDetails`, `SourceTooDeepError`, `source_line_at`, `split_source_lines`, `build_lark_parser`, `decode_source_bytes`, `load_source_text`, `read_text_cp1252`, `source_text_for_parse`, `render_ide_text`, `semantic_fingerprint`, `semantic_diff`, `validate_basepicture`, and owns `parse_and_validate` |
| `src/sattline_parser/revisions.py` | Declaration revision facts from datecodes and source ranges, shared conflict grouping and messages, and guarded revision comparison |
| `src/sattline_parser/incremental/` | Incremental parse primitives: layout scanning, declaration fragment parsing, and immutable span rebasing |
| `src/sattline_parser/ast.py` | Supported AST surface: every node, clause, tail, `SourceSpan`, and the walker |
| `src/sattline_parser/source_io.py` | Parser cache, source decoding, and the source→`BasePicture` pipeline |
| `src/sattline_parser/names.py` | Identifier identity: the CP1252 fold table used by every layer |
| `src/sattline_parser/serialization.py` | Public AST serializer (`to_jsonable`, `to_json`) |
| `src/sattline_parser/outcomes.py` | Policy-free shared resolution outcome model, origins, candidates, and links |
| `src/sattline_parser/semantics.py` | Public façade over shared outcomes, owner-aware record graph, lexical scopes, and leaf expansion |
| `src/sattline_parser/review.py` | Source-preserving compact review rows and exact source slices |
| `src/sattline_parser/formatting/source.py` | Whole-file formatter (`format_source`, `format_module`) |
| `src/sattline_parser/grammar/` | Lark grammar (`sattline.lark`), `constants.py`, `sattline_lexer.py` |
| `src/sattline_parser/models/` | AST models (`ast_model.py`), typed dataclass reflection (`_reflection.py`), identifier segments, datecodes, and semantic fingerprints |
| `src/sattline_parser/diff.py` | Module-path semantic snapshots and diff over `semantic_fingerprint` |
| `src/sattline_parser/_json_types.py` | Recursive JSON value types and validation helpers |
| `src/sattline_parser/_lark_errors.py` | Typed extraction and position/context writes for Lark parse failures |
| `src/sattline_parser/transformer/` | Transformer mixins, `SLTransformer`, and the interim `_payloads.py` |
| `fuzzing/fuzz_harness.py` | Standalone fuzz harness |
| `src/sattline_parser/cli/` | `sattline` command line (never edits a source tree): one module per subcommand in `cli/cmds/` |
| `src/sattline_parser/project/` | Project layer: discovery, resolution, `.g`/`.y` graphics and `.p`/`.q` distribution companions, per-program validation, provenance, caches, resolved index, semantic facts, `SattLineProject` |
| `src/sattline_parser/project/snapshot_keys.py` | Pure deterministic snapshot revision, load proof, and key models: versioned unit, analysis, load proof, closure, and project keys with domain-separated SHA-256 over language identity and content proofs |
| `src/sattline_parser/project/unit_records.py` | Strict versioned JSON codec for persisted version 3 unit analysis records pairing a load-proof key digest with source proof, full revision context, input-proof mapping, advisory analysis key digest, and declaration inventory |
| `src/sattline_parser/project/semantic_cache.py` | Signed per-proof-key semantic cache for version 3 unit records with stale-candidate detection, fail-closed misses, read-only and disabled handles, and path plus SHA-256 proof |
| `src/sattline_parser/project/snapshot_adapter.py` | Adapters from a loaded `SattLineProject` to snapshot key inputs with fail-closed source proof and explicit trust states |
| `src/sattline_parser/project/revision_reuse.py` | Loader-side pre-ProjectIndex declaration revision inventory reuse through the semantic cache's version 3 unit records, driven by resolve and resolve_many |
| `src/sattline_parser/project/_store_envelope.py` | Shared signed-envelope machinery (magic and key-file binding, header parsing, signature verification, atomic entry IO) used by the semantic cache and the access cache |
| `src/sattline_parser/project/access_gate.py` | Project-level exact content gate listing for the resolved-access cache: per-registry unit identity, content SHA-256, and display metadata with a strict codec and fail-closed post-load computor |
| `src/sattline_parser/project/access_records.py` | Strict versioned JSON codec for the project-level resolved-access record pairing the gate listing with per-unit access tuples |
| `src/sattline_parser/project/access_cache.py` | Signed project-level resolved-access store under `<cache_dir>/accesses` with fail-closed loads, read-only and disabled handles, and pruning |
| `src/sattline_parser/project/access_reuse.py` | Session-layer consumer and opportunistic save for the resolved-access cache: all-or-nothing attach through the index attach seam, per-operation owned handles, and per-session counters |
| `src/sattline_parser/project/revisions.py` | Source-proven project declaration revision facts; `unit_revision_context` now lives in `ownership.py` |
| `src/sattline_parser/project/fragment_cache.py` | Signed per-path incremental layout and fragment AST cache with read-only worker handles |
| `src/sattline_parser/project/incremental.py` | Incremental source assembly from cached declaration fragments with full-parse fallback |
| `src/sattline_parser/project/{inventory,sidecar_cache,planning,companion_resolution}.py` | Root inventory, metadata-validated sidecar declaration cache, discovery-only project planning, and shared companion path resolution |
| `src/sattline_parser/project/storage.py` | Expanded module instances, recursive record storage, effective storage identities/modifiers, aliases, unresolved storage, target scopes and `StorageBudget` |
| `src/sattline_parser/project/instantiation.py` | Static module-type and concrete expanded instantiation graph types and builders |
| `src/sattline_parser/project/instance_semantics.py` | Instance-aware call specialization through module-type parameter mappings |
| `src/sattline_parser/project/instance_scope.py` | Read-only concrete-instance scopes, resolutions, parameter bindings, and `GLOBAL` climbing over one expansion |
| `src/sattline_parser/project/occurrence.py` | Ordered expanded-code reference, assignment, and call occurrence values |
| `src/sattline_parser/builtins/` | Builtin function signatures, record field specs, and native string operation facts |
| `src/sattline_parser/validation/` | Validator rules, diagnostics, immutable scopes, public scope facade, mapping storage, type graph, leaf expansion, builtin call checks |
| `src/sattline_parser/source_document.py` | Source provenance: original/normalized text + source map, span remapping |
| `tests/` | Full suite: `tests/parser/`, `tests/project/`, `tests/cli/`, `tests/builtins/`, packaging tests |
| `benchmarks/` | pytest-benchmark matrix, fresh-process probes, deterministic metrics, committed baseline, and advisory comparison script |
| `tests/fixtures/corpus/` | Corpus fixtures (`.s` sources only) for regression and fuzz seeding |
| `tests/fixtures/validation/` | Golden validation manifest for every corpus fixture |

## Critical Invariants

- Strict single-source validation stays the default; no silent fallback behavior.
- Keep touched Python files Pyright strict-clean.
- Prefer splitting a file when it makes architectural sense (separate
  responsibility). Do **not** split purely to stay under a line budget or into
  mechanical `_part1`/`_part2` files; a cohesive module may exceed 500 lines.
- Do not add imports back into consumer tooling; keep the layers clean.
- Use the grammar file `src/sattline_parser/grammar/sattline.lark` as canonical.
- Update `docs/` in the same change as the behavior it describes. A diagram that
  no longer matches the import graph is a defect.
- Keep the responsibility boundary explicit: this package is language
  infrastructure, not analysis. A new analysis feature belongs in a consumer.
- No deprecation windows and no compatibility shims. A superseded field, alias,
  or name is removed in the same breaking release that replaces it. Do not add
  `metadata={"deprecated": ...}`, an alias kept for old callers, or a fallback
  reader for an earlier cache shape.
- Cache formats are versioned. Bump the cache version and discard older entries;
  never decode an older payload into the current model.
- Datecodes are authoritative. The external SattLine tool guarantees that a
  changed declaration receives a different datecode. Equal effective datecodes
  for a matched declaration prove the declaration is unchanged. Do not add
  per-declaration source hashing to "verify" this guarantee, and do not flag
  the datecode trust model as fragile or untested. A datecode may be bumped
  without a semantic content change (different datecodes do not prove a change),
  but an unchanged datecode always means unchanged content.
- Every user-visible change adds one `changelog.d/<slug>.<type>.md` fragment. Never
  edit the `[Unreleased]` section of `CHANGELOG.md` by hand. `python
  scripts/build_changelog.py --check` validates fragments, and a release cuts the
  dated version with `python scripts/build_changelog.py --release <version> --date <date>`.
- Generated files are never hand-edited: regenerate `builtins/catalogue.json` with
  `scripts/gen_builtin_catalogue.py`, refresh the rule table with
  `scripts/gen_rule_table.py`, and keep generated checks passing.
- `scripts/check_typing_ratchet.py` enforces exact per-file allowlist maximums
  for `cast`, `getattr`, `noqa`, `pyright_header`, and other escape hatches. If
  you add a new suppression or cast, either remove an existing one from the same
  file or update the allowlist entry in `scripts/check_typing_ratchet.py` with a
  justified boundary comment. Run `python scripts/check_typing_ratchet.py` to
  verify. The allowlist is intentionally strict: every entry names the boundary
  that justifies the remaining occurrences.

## Documentation Rules

- `docs/README.md` is the index and the responsibility statement. Start there.
- Each document owns one subject and links to the others instead of duplicating
  a fact.
- Use tables for anything a future agent will look up: modules, flags, exit
  codes, rules, fields, extensions.
- Use Mermaid for graphs that actually exist in the code: layers, pipelines,
  load order, lexer states. Keep them in sync with the import graph.
- Record behavior, not origin. Keep the public tree free of third-party names,
  paths, and build numbers.

## AI Workspace Tooling

- Use Semble for codebase discovery before broad reading or grepping: where a
  symbol lives, who calls it, which code implements a behavior, which tests
  cover a seam, or what similar code already exists. Call
  `tools.semble.search({ query, repo: "<active checkout or worktree path>", content: "all" })`
  through `execute` once with a focused query, then navigate to returned paths
  and use `find_related` only when callers, tests, or similar code are needed.
  Keep `read`, `grep`, `rg`, and `glob` for known files, exact literals, config
  keys, or a Semble miss.
- Load the `sattline-parser` skill before an unfamiliar subsystem. It holds the
  map, recipes, and verification ladder.
- Use `/verify` for the full check ladder, `/review` for a read-only review, and
  `/release` for the release checklist.
- `parser-reviewer` is a read-only subagent. It reports findings, it does not
  edit files.
- Major work gets one `parser-reviewer` pass, not a review loop. Treat a
  multi-file change, a new public API, or a behavior change as major. Apply the
  findings, re-run the verification ladder, and stop; request a second review
  only when the user asks for one.
- The pull request template is the checklist every change must satisfy; it
  mirrors the verification ladder in `.opencode/commands/verify.md` and the
  `sattline-parser` skill.
- `scripts/check_docs.py` checks relative links, `#anchors`, and dash
  punctuation across `docs/`, `.opencode/`, `changelog.d/`, `SECURITY.md`, the
  root Markdown files, and the PR template, and extracts Mermaid blocks for
  rendering. The Docs workflow renders every block.

## Public Tree Rule

This repository is public. Describe behavior, not origin.

- Say what the syntax or tool does ("the syntax accepts `X`"), never where it
  was learned. Keep out code addresses, third-party build numbers, and the
  names of customer libraries, projects or people.
- Back every new rule or data table with something reproducible: a fixture, a
  public manual, or a black-box check against the real tool. Never add data
  extracted from third-party binaries.
- This project is unofficial. Use "SattLine" only to name the file format; do
  not imply affiliation with ABB.

## Workflow

- Start from the owning file, symbol, or failing command.
- Smallest grounded edit that tests the current hypothesis, then the first focused validation immediately (`pytest tests/parser` or targeted file).
- Widen to Ruff, Pyright, or pre-commit only after the local check passes.
- Never commit directly to `main`. Always work on a feature branch and land
  changes through a pull request; `main` only ever receives merges.
- Commits, pushes of feature branches, tags, merges, and PR creation or merge
  may be performed as needed without asking first. Only commands that delete
  data without a recovery path are approval-gated.

## Last Updated

2026-12-29
