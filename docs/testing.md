# Testing and CI

The repository treats tests as executable evidence. A change is not done until
the focused test passes, then the wider gates pass.

## Test layout

| Path | Scope |
| --- | --- |
| `tests/__init__.py` | Makes `tests` a package, so every module has one stable name (`tests.parser.test_parser`) |
| `tests/parser/` | Grammar, decoding, provenance, AST, transformer, validation, formatter |
| `tests/project/` | Discovery, formats, loader, caches, reachability, graphics, distribution, project validation |
| `tests/cli/` | Every subcommand, exit codes, JSON output, refusal rules |
| `tests/builtins/` | Catalogue freshness and signature shape |
| `tests/test_packaging.py` | Installed-package smoke tests outside the parser tree |
| `benchmarks/` | Deterministic synthetic benchmarks, fresh-process probes, AST and cache size metrics, baseline comparison, outside the coverage suite |
| `tests/fixtures/corpus/` | Every fixture is a `.s` source, grouped by expected behaviour |
| `tests/fixtures/validation/expectations.json` | Golden expectations for validation findings |
| `tests/fixtures/project/companions/` | One committed companion file per artifact kind, written from a synthetic example, plus a CP1252 sidecar |
| `tests/conftest.py` | Shared pytest configuration |
| `tests/_typing_support.py` | Central typed test helpers: `parse_picture`, `assert_isinstance`, `invalid_value` |
| `tests/*/_support.py` | Helpers shared inside one test directory |

`tests` and every test subdirectory are packages. That keeps module names
unique, so two files with the same basename in different directories cannot
collide in `sys.modules`. Helpers shared by several modules in one directory
live in that directory's `_support.py` (for example
`tests/project/_support.py`), never in a star-import hub.

`tests/test_packaging.py` lives outside `tests/parser` on purpose. It proves
that `pytest` (whose `testpaths` is `tests`) runs tests beyond the parser
directory, that grammar and JSON resources ship in the wheel, and that the
public API and console script survive installation. It imports the checkout
through `conftest.py` and pins `PYTHONPATH=src` for any subprocess, so it passes
whether or not `sattline-parser` is installed in the interpreter. Installed
artifact evidence belongs to `scripts/smoke_installed.py`.

## Corpus categories

```mermaid
flowchart LR
    C["tests/fixtures/corpus"] --> V["valid/<br/>must parse, transform, validate cleanly"]
    C --> I["invalid/<br/>must fail strict validation or fail safely"]
    C --> E["edge_cases/<br/>high-risk semantics and parser corners"]
    V --> F["fuzz harness"]
    I --> F
    E --> F
```

The fuzz harness consumes the whole directory through `collect_corpus_inputs`
and re-parses every file on each regression run. A new syntax form needs a
fixture in one of the three directories; a new rule needs an invalid or edge
case fixture plus a golden expectation.

Deep-structure seeds are part of the corpus: `invalid/DeepExpressionChain.s`
holds a 5,000-term left-associative sum and must produce `SourceTooDeepError`,
while `edge_cases/DeepNestedParentheses.s` holds 1,000 nested parentheses and
`edge_cases/DeeplyNestedComments1000.s` holds 1,000 nested comment pairs, both
of which must parse. `tests/parser/test_parser_core_deep_structures.py` pins
them, the iterative walker, the iterative remap, the comment flattening, and
the `RecursionError` backstop.

## Running tests

```bash
pytest -q                                   # full configured suite, parallel by default
pytest -q -n 0                              # full configured suite, serial
pytest tests/parser -q                      # parser only
pytest tests/parser/test_parser_core_grammar.py -q
python scripts/check_branch_coverage.py     # full suite plus both coverage gates
pytest benchmarks --no-cov -q -n 0          # parse, validation, traversal, and project-load benchmarks
pytest benchmarks --no-cov -q -n 0 --benchmark-json=benchmark.json
```

`pyproject.toml` configures pytest to distribute tests across xdist workers
with `-n auto --dist=worksteal`, so idle workers steal queued tests as they
finish. Pass `-n 0` to run serially. The benchmark commands need it because
pytest-benchmark disables measurements while xdist is active.
`scripts/check_branch_coverage.py` inherits the parallel configuration, and
pytest-cov combines the worker reports before both coverage gates run.

`benchmarks/test_bench_project.py` covers generated deep, wide, diamond, and
module-type dependency graphs, and compares uncached, cold-cache, and warm-cache
loads. `benchmarks/test_bench_introspection.py` measures resolved-index build
and query paths. `benchmarks/test_bench_synthetic.py`,
`test_bench_fresh_process.py`, and `test_bench_workflow.py` add deterministic
parse, parse-and-validate, walk, isolated validation, large JSON memory, AST
object and byte metrics, cache payload and encode/decode metrics, fresh-process
parser cache and scanner probes, CLI startup and import counts, repeated
instances, alias chains, serial and worker all-hit, mixed, and cold loads, and
large graphics and distribution companion cases.

The benchmark suite commits `benchmarks/baseline.json` with machine, Python,
parser, Lark, regex, and plugin metadata plus per-entry budgets. Timing budgets
are advisory and generous, with a ratio and absolute floor. Deterministic size,
object, payload-byte, scanner, and import-count budgets are tighter. Capture the
current benchmark JSON and deterministic metrics, then compare:

```bash
SATT_BENCHMARK_METRICS_JSON=bench_metrics.json \
  pytest benchmarks --no-cov -q -n 0 --benchmark-json=benchmark.json
python benchmarks/compare_baseline.py \
  --benchmark-json benchmark.json --metrics-json bench_metrics.json
python benchmarks/compare_baseline.py \
  --benchmark-json benchmark.json --metrics-json bench_metrics.json \
  --fail-on-regression
```

The comparison reports baseline, current, absolute delta, ratio, budget, and
status (`ok`, `advisory-warn`, `regressed`, `missing`, `new`, or
`environment-mismatch`). It exits zero by default even on an advisory warning
or deterministic regression; `--fail-on-regression` is the explicit local
opt-in and also treats an environment mismatch as a failure. An environment
mismatch is reported for both benchmark and metric reports and still shows the
delta. The comparison script can regenerate the baseline with
`--write-baseline`.
`benchmarks/conftest.py` records environment metadata through
`pytest_benchmark_update_machine_info` and deterministic metrics through the
`benchmark_metrics` fixture and the `SATT_BENCHMARK_METRICS_JSON` environment
variable.

`benchmarks/` is outside `testpaths`, so the coverage gate never depends on it.
The benchmark job uploads `benchmark.json` as a CI artifact. It is observational
and does not gate pull requests on timing budgets.

`pyproject.toml` configures:

- `testpaths = ["tests"]`
- `timeout = 60`, `timeout_method = "thread"`
- `--strict-markers`, `--strict-config`
- `-n auto`, `--dist=worksteal`

No custom marker is declared. A marker that no test uses and no workflow
deselects is a documented behaviour that does not exist, so the former `slow`,
`parser`, and `quarantine` markers were removed rather than left unenforced.

A plain `pytest` run does not collect coverage. `scripts/check_branch_coverage.py`
runs the suite with branch coverage and writes the JSON report used by the CI
gates. The script scrubs `PYTEST_ADDOPTS` and `PYTEST_PLUGINS` from the child
environment, so an exported `-k` or plugin cannot narrow the run and still pass
the gate.

The coverage gates:

| Gate | Minimum | Owner |
| --- | --- | --- |
| Line coverage | 100 percent after `pragma: no cover` and configured exclusions | `scripts/check_branch_coverage.py` |
| Branch coverage | 100 percent after `pragma: no cover` and configured exclusions | `scripts/check_branch_coverage.py` |

`check_branch_coverage.py` is the authoritative branch gate because coverage's
config cannot express separate line and branch fail thresholds. It also prints
how many executable lines the exclusion rules keep outside the line gate, so
100 percent is not mistaken for full-source coverage. The report configuration
also excludes one-line signatures whose entire body is `...`, as used by
protocol methods and overload stubs, so those stubs do not need a
`pragma: no cover` comment. Write concrete functions with a real body so this
narrow pattern cannot hide executable behavior.

The gate runs on one matrix leg only (Python 3.13). Coverage totals depend on
interpreter bytecode, so gating every leg triples the most expensive job and can
make the same source pass on one version and fail on another. The 3.12 and 3.14
legs run a plain `pytest`, which still exercises the whole suite.

On Windows, CI runs `python scripts/windows_pytest.py`. The wrapper sets the
test process token's default owner to the current user before starting pytest;
child processes inherit that owner. This keeps private-cache tests usable with
an elevated token whose default owner would otherwise be Administrators, without
changing the cache's owner or DACL checks. API failures fail the job.

## Fuzzing

```mermaid
flowchart TB
    T1["Tier 1<br/>deterministic corpus regression<br/>normal CI"] --> R1["every fixture parses or produces an expected invalid-input error"]
    T2["Tier 2<br/>PR fuzz smoke<br/>normal CI"] --> R2["random inputs do not crash the parser"]
    T3["Tier 3<br/>continuous fuzzing<br/>ClusterFuzzLite"] --> R3["long-running coverage-guided fuzzing"]
```

Tier 1 and tier 2 run in `.github/workflows/ci.yml`. Tier 3 runs from
`.github/workflows/fuzz.yml` and `.clusterfuzzlite/`.

The harness in `fuzzing/fuzz_harness.py` enforces timeouts with a
dedicated worker subprocess:

- the worker parses one input at a time;
- the worker is reused across inputs, so there is no process spawn per input;
- on timeout the worker is killed and replaced;
- Python threads cannot be killed safely, so a hard timeout requires a
  separate process.

The worker protocol is length-prefixed UTF-8 on stdin and length-prefixed JSON
on stdout.

Expected invalid-input errors (`UnexpectedInput`, including
`SourceTooDeepError`, `PreprocessError`, and a transformer `ValueError` that
rejects the source) are classified separately from internal bugs. A `RuntimeError`
or `TypeError` from the transformer is a defect, not ordinary invalid input.

```bash
python -c "from fuzzing.fuzz_harness import run_corpus_regression, assert_no_crashes, assert_no_timeouts; r = run_corpus_regression(); assert_no_crashes(r); assert_no_timeouts(r)"
python -c "from fuzzing.fuzz_harness import run_random_fuzz, assert_no_crashes; r = run_random_fuzz(rounds=50); assert_no_crashes(r)"
python -c "from fuzzing.fuzz_harness import run_random_fuzz, assert_no_crashes; r = run_random_fuzz(rounds=50, seed=20261114); assert_no_crashes(r)"
```

The first random command is seedless, which is fine for local exploration. CI
passes a fixed seed, so a red PR is replayable: each `FuzzResult.input_desc`
carries its per-round seed (`random:seed=<n>`), and
`generate_random_text(length, seed=<n>)` reproduces the exact input. A
successful parse also reports a small `FuzzSummary` (`root_name`, `node_count`)
instead of a picture the subprocess cannot hand back.

`fuzzing/parser_fuzzer.py` and `fuzzing/decode_fuzzer.py` are the Atheris entry points used by
ClusterFuzzLite. The `fuzz` extra installs Atheris, and `dev` never pulls it.
The published Atheris wheels target Linux x86_64 only, so the extra is
supported only on that platform:

```bash
pip install -e ".[dev,fuzz]"   # Linux x86_64 only
```

## CI jobs

```mermaid
flowchart LR
    PR["pull request, push, or a call from publish"] --> L["lint"]
    PR --> T["tests 3.12, 3.13, and 3.14"]
    PR --> B["benchmarks"]
    PR --> F["fuzz"]
    PR --> S["security matrix"]
    PR --> D["docs"]
    PR --> P["build-package"]
    PR --> LC["dependency-compat"]
    PR --> W["windows"]
    L --> L1["ruff check"]
    L --> L2["ruff format --check"]
    L --> L3["pyright strict over src, tests, benchmarks, fuzzing, scripts"]
    L --> L4["bandit"]
    L --> L5["pre-commit"]
    L --> L6["build_changelog.py --check"]
    L --> L7["typing ratchet"]
    T --> T1["check_branch_coverage.py on 3.13"]
    T --> T2["plain pytest on 3.12 and 3.14"]
    T --> T3["coverage.xml exists on 3.13"]
    B --> B1["pytest-benchmark"]
    B --> B2["benchmark.json artifact"]
    F --> F1["corpus regression"]
    F --> F2["seeded random fuzz smoke"]
    S --> S1["pip-audit"]
    S --> SG["required Dependency Security Audit check"]
    D --> D1["check_docs.py"]
    D --> D2["render every Mermaid block"]
    D --> D3["mermaid SVG artifact"]
    P --> P1["build wheel and sdist"]
    P --> P2["twine check"]
    P --> P3["artifact-smoke: install each artifact and run smoke_installed.py"]
    P --> P4["sdist-test: run tests from the extracted source archive"]
    LC --> LC1["minimum and latest supported lark and regex"]
    W --> W1["full suite on Windows"]
```

`.github/workflows/ci.yml` runs on pull requests, pushes to `main`, version
tags, manual dispatch, and as a reusable workflow. `.github/workflows/publish.yml`
handles release publication and calls that workflow as one job, so a tag cannot
reach PyPI unless every CI job passed for the same commit, the Windows job and
the dependency compatibility jobs included. The release job then re-checks the tag
version and the built metadata before the upload step. `.github/workflows/docs.yml`
runs when documentation changes and checks relative links, anchors, prose
punctuation, and every Mermaid block.

The required `Dependency Security Audit` check has a stable name and passes
only after every job in the audit matrix succeeds.
Each matrix job also audits the build backend requirements declared in
`pyproject.toml`, separately from the locked environment.

Every action is pinned to a commit SHA with a `# vX.Y.Z` comment, so the pinned
version is readable and a bump is a reviewable one-line change.

### Docs CI

`scripts/check_docs.py` is the local half of the Docs workflow:

- every relative Markdown link resolves, including its `#anchor`;
- no em dash or en dash is used as punctuation outside a code fence;
- Mermaid blocks can be extracted to a directory for rendering.

It owns `docs/**/*.md` (recursively), `.opencode/**/*.md`,
`changelog.d/*.md`, `README.md`, `AGENTS.md`, `CHANGELOG.md`, `SECURITY.md`, and
`.github/pull_request_template.md`.

```bash
python scripts/check_docs.py
python scripts/check_docs.py --mermaid-dir /tmp/sattline-mermaid
```

The workflow also validates `opencode.json` and the Mermaid puppeteer config as
JSON. The Mermaid CLI is pinned by `.github/mermaid/package.json` and
`package-lock.json`, installed with `npm ci`, and the npm download directory is
cached. Extracting zero diagrams is an explicit failure, not an `mmdc` error,
and the rendered SVGs are uploaded as an artifact. A diagram that does not parse
fails the job.

## Quality commands

```bash
ruff check src tests scripts benchmarks fuzzing
ruff format --check src tests scripts benchmarks fuzzing
pyright src tests benchmarks fuzzing scripts
python scripts/check_typing_ratchet.py
bandit -q -r src fuzzing -x tests -c pyproject.toml
pip-audit
python scripts/gen_builtin_catalogue.py --check
python scripts/gen_rule_table.py --check
pre-commit run --all-files
```

`pyproject.toml` sets Pyright to `strict` for `src`, `tests`, `benchmarks`,
`fuzzing`, and `scripts`. There are no file-level pyright suppressions. The
`tests/` execution environment disables only `reportPrivateUsage`; every
unknown-type and missing-annotation rule stays enabled for tests. Bare
`# type: ignore` comments are disabled with `enableTypeIgnoreComments = false`,
and `reportUnnecessaryTypeIgnoreComment` rejects stale inline directives. An
inline `pyright: ignore` is allowed only at a narrow boundary that the typing
ratchet lists.

Every test function, fixture, parameterized argument, fake, and helper is fully
annotated. Shared helpers live in `tests/_typing_support.py`: `parse_picture`
returns a typed `BasePicture`, `assert_isinstance` narrows and returns a runtime
checked value, and `invalid_value` is the single escape hatch for tests that
deliberately pass an invalid runtime value. Directory-specific helpers stay in
`tests/*/_support.py`, not in a star-import hub.

Ruff enables annotation rules through the `ANN` family, alongside `E`, `F`, `W`,
`I`, `N`, `UP`, `B`, `BLE`, `C4`, `PLC0415`, `PLR0915`, `S101`, `SIM`, and `RUF`,
with a 120-character line length. `S101` is disabled for tests and benchmarks
because `assert` is the test mechanism. `ANN401` is disabled only for the
central negative-input helper, and `N802` is allowed for files whose methods
mirror grammar terminal names.

`scripts/check_typing_ratchet.py` scans `src/`, `tests/`, `benchmarks/`,
`fuzzing/`, and `scripts/` for new `Any`, `cast`, `getattr`, `hasattr`, or
builtin `setattr` uses, inline ignores, file-level pyright headers, `noqa`
comments, and `pragma: no cover` comments. Its explicit per-file allowlist
documents each remaining boundary; counts below an allowed maximum pass, while
a new category, new file, or higher count fails. CI and the pre-commit hook run
it.

## Helper scripts

| Script | Purpose |
| --- | --- |
| `scripts/build_changelog.py` | Validate fragments, preview `[Unreleased]`, or cut a dated release |
| `scripts/check_branch_coverage.py` | Run the full suite and enforce both coverage gates |
| `scripts/check_docs.py` | Check docs links, anchors, and prose, extract Mermaid blocks |
| `scripts/check_typing_ratchet.py` | Fail on new typing escapes, ignores, or coverage pragmas |
| `scripts/gen_builtin_catalogue.py` | Generate or check `builtins/catalogue.json` |
| `scripts/gen_rule_table.py` | Generate or check the validation rule table |
| `scripts/export_validation_expectations.py` | Export validation expectations |
| `scripts/profile_cache.py` | Profile parser AST cache phases, source proofs, and decoded class costs |
| `scripts/profile_parse.py` | Profile the parse path |
| `scripts/smoke_installed.py` | Smoke-test an installed artifact |

## Packaging

The wheel ships the package, its grammar and JSON resources, and the `py.typed`
marker. The sdist is the input downstream packagers use, so `MANIFEST.in` adds
`CHANGELOG.md`, `SECURITY.md`, `docs/`, `changelog.d/`, `tests/`, and the
`scripts/`, `benchmarks/`, and `fuzzing/` trees the suite imports, including
`benchmarks/baseline.json`. The `build-package` job builds both artifacts, runs
`twine check`, installs each into a clean virtualenv, and runs
`scripts/smoke_installed.py` against it.

## Adding a test

1. Pick the owning suite: parser, project, CLI, or builtins.
2. Add a fixture when the behaviour is syntax or validation related.
3. Assert the shape or the finding, not merely that no exception was raised.
4. Assert the message and the code for a diagnostic, so a rule cannot drift.
5. Run the focused file first, then `pytest -q`, then the coverage script.
6. Add the test to the matching table in the relevant document.
