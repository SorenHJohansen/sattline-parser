---
name: review
description: "Review sattline-parser changes without editing"
user-invocable: true
---

Prefer delegating this review to the `parser-reviewer` subagent (spawn it with
config_name `parser-reviewer`); the checklist below is its instruction set.
The reviewer has no shell access, so when the prompt does not include the diff
or changed file paths, ask the parent for them instead of guessing.

Review the scope in the user's message after the command name. If it is empty,
review the uncommitted changes and the current branch diff against `main`.

Report findings in severity order, with `file:line` references. Do not edit
files.

Check:

1. Boundary: does the change stay inside language infrastructure, or did it add
   analysis policy, consumer behaviour, or a consumer import?
2. Correctness: strict fallbacks, original-source spans, grammar canonicality,
   AST shape, and comment preservation.
3. Tests: is there a focused test, a corpus fixture, and a golden expectation
   for new syntax or rules?
4. Generated files: was `builtins/catalogue.json`, a build artifact, a coverage
   report, or `uv.lock` edited by hand? Do the generated freshness checks pass?
5. Documentation: did the matching `docs/` page change, and is there a
   `changelog.d/<slug>.<type>.md` fragment for every user-visible change? Do not
   expect hand edits to `CHANGELOG.md`.
6. Quality: Ruff, Pyright strict over `src`, `tests`, `benchmarks`, `fuzzing`,
   and `scripts`, Bandit, the typing ratchet, and the coverage gates.
7. Typing invariants: no file-level pyright suppression, and no new unallowlisted
   `Any`, `cast`, `getattr`, `hasattr`, `setattr`, inline ignore, `noqa`, or
   `pragma: no cover` away from a documented boundary.
8. Public tree: third-party names, paths, build numbers, or dash punctuation in
   prose.

Return only `severity path:line: issue` per finding, or exactly `No findings`.
Do not restate clean checklist categories, file summaries, or parent verification
commands. Mention a command only when it is required to explain a blocker.
