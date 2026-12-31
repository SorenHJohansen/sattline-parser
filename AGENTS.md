# AGENTS.md

> AI control-plane entry for the standalone `sattline-parser` package.

## Quick Reference

**Purpose:** SattLine grammar, AST models, and `SLTransformer`. Standalone parser core.
**Scope:** Language infrastructure only. Grammar, tokenization, source preprocessing, AST, diagnostics, companion parsing, project discovery/resolution/loading, structural validation, introspection. Does **not** own analysis policy, lint rules, metrics, refactoring, codegen, rendering, or consumer behavior.
**Boundary:** Self-contained. Never imports from other tooling packages. Ships standalone on PyPI.
**Docs:** `docs/README.md` is the index. Read before changing an unfamiliar subsystem.

## Repo Map

| Path | Role |
| --- | --- |
| `docs/` | Documentation. `README.md` is the index |
| `scripts/check_docs.py` | Link, anchor, prose, Mermaid checks |
| `scripts/check_typing_ratchet.py` | Escape-hatch allowlist ratchet |
| `scripts/build_changelog.py` | Changelog fragment validation and releases |
| `changelog.d/` | One fragment per user-visible change: `<slug>.<type>.md` |
| `src/sattline_parser/api.py` | Public parser-core façade |
| `src/sattline_parser/grammar/` | Lark grammar (`sattline.lark`), lexer, constants |
| `src/sattline_parser/models/` | AST models, reflection, identifiers, datecodes, fingerprints |
| `src/sattline_parser/transformer/` | Transformer mixins, `SLTransformer` |
| `src/sattline_parser/validation/` | Validator rules, diagnostics, scopes, type graph |
| `src/sattline_parser/builtins/` | Builtin signatures, record field specs |
| `src/sattline_parser/cli/` | `sattline` command line, one module per subcommand |
| `src/sattline_parser/project/` | Project layer: discovery, resolution, companions, caches, storage, instantiation, semantics |
| `src/sattline_parser/project/_store_envelope.py` | Shared signed-envelope machinery |
| `src/sattline_parser/incremental/` | Incremental parse primitives |
| `src/sattline_parser/formatting/` | Whole-file formatter |
| `tests/` | `parser/`, `project/`, `cli/`, `builtins/`, packaging |
| `tests/fixtures/corpus/` | `.s` source fixtures for regression and fuzzing |
| `benchmarks/` | pytest-benchmark matrix and baselines |
| `fuzzing/` | Standalone fuzz harness |
| `.opencode/` | Repo-local skills, commands, reviewer agent |

See `docs/architecture.md` for the full module map and import rules.

## Critical Invariants

- Strict single-source validation; no silent fallback.
- Touched files Pyright strict-clean.
- Split files by responsibility, not line budget. Cohesive modules may exceed 500 lines.
- No imports back into consumer tooling.
- `src/sattline_parser/grammar/sattline.lark` is canonical.
- Update `docs/` in the same change as the behavior it describes.
- Language infrastructure, not analysis. New analysis features belong in consumers.
- No deprecation windows or compatibility shims. Remove superseded fields/aliases/readers in the same breaking release.
- Cache formats are versioned. Bump and discard older entries; never decode old payloads into the current model.
- Datecodes are authoritative. Equal datecodes prove unchanged content. Do not add per-declaration source hashing to "verify" this. Do not flag the datecode trust model as fragile.
- Every user-visible change adds a `changelog.d/<slug>.<type>.md` fragment. Never hand-edit `CHANGELOG.md`. `python scripts/build_changelog.py --check` validates.
- Generated files are never hand-edited. Regenerate with the matching `scripts/gen_*.py`.
- `scripts/check_typing_ratchet.py` enforces exact per-file allowlist maximums for `cast`, `getattr`, `noqa`, `pyright_header`, etc. New suppressions require removing an existing one or updating the allowlist with a justified boundary comment. Run `python scripts/check_typing_ratchet.py` to verify.

## Documentation Rules

- `docs/README.md` is the index and responsibility statement.
- Each document owns one subject, links to others instead of duplicating.
- Use tables for lookup data: modules, flags, exit codes, rules, fields, extensions.
- Use Mermaid for graphs that exist in code. Keep in sync with imports.
- Record behavior, not origin. No third-party names, paths, build numbers.

## AI Workspace Tooling

- Use Semble for discovery: `tools.semble.search({ query, repo: "<checkout>", content: "all" })`. One focused query, then navigate. `read`/`grep`/`glob` for known files and exact lookups.
- Load the `sattline-parser` skill before an unfamiliar subsystem.
- `/verify` for full check ladder, `/review` for read-only review, `/release` for release checklist.
- `parser-reviewer` is read-only. Major work (multi-file, new public API, behavior change) gets one review pass.
- PR template mirrors the verification ladder.

## Public Tree Rule

Public repo. Describe behavior, not origin. No code addresses, build numbers, customer/library/project names. Back new rules with reproducible fixtures or black-box checks. Unofficial; do not imply ABB affiliation.

## Workflow

- Start from the owning file, symbol, or failing command.
- Smallest grounded edit, then first focused validation immediately.
- Widen to Ruff, Pyright, pre-commit only after local check passes.
- Never commit to `main`. Feature branch + PR. `main` only receives merges.
- Commits, pushes, tags, merges, PR creation may be done without asking. Only destructive data deletion is approval-gated.

Last Updated: 2026-12-31
