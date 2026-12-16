# sattline-parser

Standalone parser, AST, and transformer for SattLine source.

This is an independent, unofficial project. It is not affiliated with, endorsed
by, or supported by ABB, and the SattLine name is used only to describe the file
format this package reads.

## Scope

`sattline-parser` is **language infrastructure**. It answers "what is in this
source, and how is it structured?". It does not analyse a program, score it,
refactor it, or decide whether it is correct for a machine.

| Responsibility | Where |
| --- | --- |
| Grammar and tokenization | `src/sattline_parser/grammar/` |
| Compressed-source preprocessing and source provenance | `src/sattline_parser/preprocessing/`, `src/sattline_parser/source_document.py` |
| AST models and transformation | `src/sattline_parser/models/`, `src/sattline_parser/transformer/` |
| Syntax diagnostics | `src/sattline_parser/errors.py` |
| Graphics and distribution companion parsing | `src/sattline_parser/project/graphics_*.py`, `src/sattline_parser/project/distribution.py`, `project/models.py` |
| SattLine project discovery | `src/sattline_parser/project/discovery.py` |
| Draft/official resolution | `src/sattline_parser/project/formats.py` |
| Dependency resolution and project loading | `src/sattline_parser/project/loader.py` |
| Language-level structural validation | `src/sattline_parser/validation/` |
| Generic parser and project introspection | `src/sattline_parser/cli/` |

Out of scope: lint policy, metrics, dead-code analysis, refactoring, code
generation, graphics correlation, asset verification, rendering, and any
consumer-specific rule. The package supplies language facts with source
positions. A consumer applies its own policy on top.

## Documentation

The internals are documented in [`docs/`](docs/README.md):

- [Architecture](docs/architecture.md): layers, module map, and import rules
- [Parse pipeline](docs/parse-pipeline.md): bytes to `BasePicture`
- [Grammar and tokenization](docs/grammar.md): `sattline.lark`, the lexer, comments
- [Source provenance](docs/source-provenance.md): original-source positions
- [AST models](docs/ast.md): the tree and its invariants
- [Transformer](docs/transformer.md): how the tree is built
- [Validation](docs/validation.md): the strict single-source rules
- [Project layer](docs/project.md): discovery, dependencies, caches
- [Graphics companions](docs/graphics.md): `.g` / `.y` parsing
- [Distribution companions](docs/project.md#distribution-companion): `.p` / `.q` parsing
- [Command line](docs/cli.md): commands, exit codes, JSON schemas
- [Builtins](docs/builtins.md): function signatures and record fields
- [Public API](docs/api.md): the stable import surface
- [Testing and CI](docs/testing.md): suites, coverage, fuzzing
- [Development](docs/development.md): setup, workflow, conventions

## Provenance

Everything in this repository that describes SattLine behaviour was established
from publicly available documentation, from the observable behaviour of real
source and companion files, and from black-box testing against the product
itself.

This package owns the Lark grammar, the strict single-file syntax behavior, the AST models, and the `SLTransformer`, all in one self-contained, installable package.

## Features

- Lark LALR parser for SattLine sources (grammar in `grammar/sattline.lark`)
- Parses plain text and files with any extension: the parser is content-based,
  not extension-based. Code bodies are `.s` (draft) and `.x` (official); `.l`/`.z`
  (dependencies), `.g`/`.y` (graphics), and `.p`/`.q` (distribution) are
  companions, parsed by the project layer
- Strict, no-silent-fallback parsing: unknown compressed markers and unexpected transformer structures raise errors instead of being silently rewritten or dropped
- Structural comments (`(* ... *)`, nested) preserved as role-tagged AST nodes
- Automatic compressed-source decoding with full source provenance: AST spans and error locations always refer to the *original* source (`SourceSpan` carries character offsets plus line/column)
- Lexically aware decoding: string literals and comments are protected, so syntax-looking text inside them is never rewritten
- Parse errors described as sentences about the source, with a location, the
  expected spellings and an actionable hint (`describe_parse_error`)
- AST models in `sattline_parser.ast`
- `SLTransformer`, exported at the top level of `sattline_parser`
- `sattline` command line over the parser, project and graphics layers
  (`check`, `parse`, `query`, `project`, `graphics`, `decode`, `diff`, `corpus`,
  `rules`, `version`) with JSON-first output; it never edits a tree, and
  `project` caches parsed ASTs unless `--no-cache` is given
- PEP 561 typed: `py.typed` ships, so downstream type checkers use the inline
  annotations
- Standalone fuzz harness with hard subprocess timeouts and corpus regression
- Two declared runtime dependencies, `lark[interegular]>=1.3.1,<1.4` and
  `regex>=2023.12.25`, which install three distributions: `lark`, `interegular`,
  and `regex`

## Install

```bash
pip install sattline-parser
```

Requires Python 3.12+.

## Usage

### Command line

The package ships a `sattline` command (also `python -m sattline_parser`) for
tooling and agents that should not write Python glue:

```bash
sattline check SR/*.s --jsonl     # decode + parse + validate, machine-readable
sattline parse M.s --tree         # the AST as JSON
sattline query M.s --what writers # one structural question
sattline rules --json             # the validation rule registry
sattline diff Program.x Program.s # official vs draft code of one unit, findings and counts
sattline version --json           # tool and JSON schema versions
```

Findings are sentences with a location, an optional `help:` line and a
machine-only rule id; exit codes are `0` clean, `1` findings, `2` usage, input,
or output problem, `3` internal, `130` interrupted. Run
`sattline <command> --help` for the full option list of any command.

### Parse a source file

```python
from pathlib import Path
from sattline_parser import parse_source_file

basepicture = parse_source_file(Path("program.s"))
```

### Parse source text

```python
from sattline_parser import parse_source_text

source = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF;\n"
)
basepicture = parse_source_text(source)
```

### Parse source bytes

```python
from pathlib import Path
from sattline_parser import parse_source_bytes

basepicture = parse_source_bytes(Path("program.x").read_bytes())
```

`parse_source_file`, `parse_source_bytes`, and `parse_source_text` all return a `BasePicture` (the module-level model) with the full AST attached.

### Choosing an entry point

`parse_source_file` is for when you have a path on disk. It reads the raw bytes and passes them to `parse_source_bytes`, which handles the file I/O for you: a byte-coded stream (`.x` files with the binary header) is decoded first, and plain or marker-compressed text is decoded as **Windows-1252** (`cp1252`, the only encoding the real SattLine parser accepts, with no fallback to `utf-8` or `latin-1`). Undefined Windows-1252 bytes are tolerated only inside a comment body, and a leading UTF-8 byte-order mark is stripped before classification. The path is passed along so error messages can name the source file.

`parse_source_bytes` is for when you already hold the raw bytes, such as a file read by your own code or a cache key. It decodes coded streams, strips a leading byte-order mark, and applies the same comment-tolerant cp1252 rule as `parse_source_file`.

`parse_source_text` is for when you already hold the source as a string: a snippet, an editor buffer, a response from an API, or content read by your own code. It preprocesses marker compression and parses, but it does not decode byte-coded streams and does not strip a leading `U+FEFF`; pass bytes through `parse_source_bytes` when the input comes from a file on disk. `parse_source_file(path)` is equivalent to `parse_source_bytes(path.read_bytes(), source_path=path)` with path-aware error reporting. Start with `parse_source_file` when you have a path, `parse_source_bytes` for raw bytes, and `parse_source_text` for an existing string.

All three entry points handle cleanup automatically, so you do not need to pre-process the source:

- **Comments are parsed structurally** (`(* ... *)`, including nested ones) and preserved on the AST as `CodeComment` nodes.
- **Compressed sources are detected and decoded** automatically.
- **Coded streams are decoded** automatically by `parse_source_file`, `parse_source_bytes`, and the project loader.

The exposed helpers below exist for the rare case where you are building tooling that needs the intermediate stages (for example, to tokenize, diff, or re-emit sources). For ordinary parsing you can ignore them.

### For power users: handle compressed sources

```python
from sattline_parser import is_compressed, preprocess_sl_text, preprocess_source

if is_compressed(source):
    decoded, mapping = preprocess_sl_text(source)
    # ... or, when you need original-source provenance:
    doc = preprocess_source(source)
    doc.original_text, doc.normalized_text  # original vs preprocessed
```

`is_compressed` answers whether the text uses the compressed encoding.
`preprocess_sl_text` decodes it, returning the decoded text plus the *marker
substitution table* (the seed mapping that was applied). That mapping is **not**
a position map. Use `preprocess_source` for provenance. `preprocess_source`
returns a `SourceDocument` carrying the original text, the decoded text, and a
per-character map from decoded offsets back to the original source; `parse_source_text`
uses it internally so every AST span and diagnostic points into the original source.

Decoding is lexically aware: string literals and `(* ... *)` comments are
protected before any transformation runs, so `#markers` and other syntax-looking
text inside them are never rewritten. An unknown compressed marker raises
`PreprocessError` instead of being silently replaced with whitespace.

Since both parse entry points already detect and decode compressed sources,
these helpers are only needed by tooling that must decode without parsing (for
example, saving a plain-text copy) or by the fuzz harness that drives the
decoder with adversarial inputs.

### Report errors with source locations

```python
from sattline_parser import create_parser, describe_parse_error, parse_source_text

parser = create_parser()
try:
    parse_source_text(source, parser=parser, log_failures=False)
except Exception as exc:
    details = describe_parse_error(exc, source)
    print(f"{details.line}:{details.column} {details.message}")
```

`details.message` is a sentence about the source, not a parser dump. For
`ENDDEF (*BasePicture*)` with the terminating `;` missing it reads:

```text
unexpected end of file; expected ';', '(', 'LOCALVARIABLES', 'ModuleDef' or 'MODULEPARAMETERS'
help: the unit ends before a required ';'; the last construct is incomplete
ENDDEF (*BasePicture*)
                    ^
```

The same information is available structurally for tools: `details.found`,
`details.expected`, `details.hint` and `details.source_line`. Pass
`log_failures=False` to keep the traceback out of the log when you render the
message yourself.

### What is the AST good for?

`parse_source_file` and `parse_source_text` return a `BasePicture`, a tree of Python objects that mirrors the structure of the program. Once you have it, you can inspect and walk the program *as data* instead of as text.

For readers new to ASTs (abstract syntax trees): the parser does not give you the flat file back; it gives you structured objects. `basepicture.program_name` is the program name, `basepicture.moduletype_defs` is the list of type definitions, `basepicture.submodules` is the tree of nested modules, and so on. You can read fields, iterate lists, and check conditions directly in Python. For a small program this prints:

```python
from pathlib import Path
from sattline_parser import parse_source_file

basepicture = parse_source_file(Path("program.s"))
print(basepicture.program_name)
print([submodule.header.name for submodule in basepicture.submodules])
print(len(basepicture.submodules), "submodules")
```

```text
program
['Controller1', 'Controller2']
2 submodules
```

Think of the AST as a structured, machine-readable view of the program, that tools (a linter, a refactorer, an editor, a report generator) can walk without re-parsing the text. Since an AST is just nested objects, answering questions about the program becomes ordinary Python.

For a generic traversal, use the public walker instead of copying the recursion:

```python
from sattline_parser import NodeVisitor, VarRef, walk

for event in walk(basepicture):
    if isinstance(event.node, VarRef):
        print(event.relation, event.node.name)


class Calls(NodeVisitor):
    def __init__(self):
        self.names = []

    def visit_FuncCall(self, call):
        self.names.append(call.name)
        self.generic_visit(call)


visitor = Calls()
visitor.visit(basepicture)
print(visitor.names)
```

`walk` is pre-order and reports the field, indices, and ancestor chain of each
node. `walk(..., emit_leave=True)` adds matching leave events for scope stacks,
and `iter_literal_leaves` reads the literal values a node holds. `NodeVisitor`
dispatches on the class name and supports `leave_<ClassName>` hooks. See
[the AST document](docs/ast.md)
for the covered fields and the parts of the model it deliberately does not
descend into.

### One unit, four files

A SattLine program or library is one unit made of up to four files: the code
body, the dependency sidecar, the graphics companion, and the distribution
companion. Draft is `.s`, `.l`, `.g`, `.p`; official is `.x`, `.z`, `.y`, `.q`.
The resolved body decides the artifact family, so every other file comes from
the same family: a `.s` body pairs only with `.l`, `.g`, and `.p`, and an `.x`
body only with `.z`, `.y`, and `.q`. A missing sidecar is reported as a
diagnostic and a missing companion is recorded as absent, never invented. See
[the artifact formats](docs/project.md#artifact-formats)
for the extension table.

### Project layer: load a whole project

Beyond single sources, `sattline_parser.project` owns the SattLine **project
layer**: ordered search-path discovery, per-artifact draft→official resolution,
recursive dependency resolution through that same path, `.g`/`.y` graphics
companion parsing, and `.p`/`.q` distribution companion parsing. Roots are
searched in the order given, so an earlier root wins.
`SattLineProject.load` resolves one or more targets across
the ordered roots and returns the complete resolved graph:

```python
from pathlib import Path
from sattline_parser.project import LoadMode, SattLineProject

project = SattLineProject.load(
    roots=[Path("programs"), Path("libs")],
    mode=LoadMode.DRAFT,
    targets=["MyProgram"],
)

program = project.get("MyProgram")  # case-insensitive; raises KeyError if absent
print(program.name)
print(list(project.graph().nodes))  # casefolded canonical identities
if program.graphics is not None:  # GraphicsMessage values, never raised
    print(program.graphics.errors)
```

- A `SattLineProgram` is one loaded source artifact (one `.x` or `.s` file),
  not one executable top-level program. A single target can therefore produce
  many entries in `project.programs()` through its dependency closure.
- Each target is resolved across ordered roots, its `.l` / `.z` dependency file
  is read, and dependencies load recursively before the target itself.
- Programs are canonicalized by casefolded identity: each name is visited and
  parsed exactly once, so a dependency diamond costs one parse per unit.
- A cycle is rejected at load, not represented in the graph: a recursive
  dependency chain raises `DependencyCycleError`, and a module type that
  instantiates itself raises `ModuleTypeCycleError`, so `SattLineProject.load`
  never returns a cyclic project. `SattLineProject.cycles()` still reports the
  declared cycles of a project you assemble directly from programs.
- `SattLineProject.load` is all or nothing: a missing or unparseable artifact
  fails the load, so a project is either complete or not returned. Failures
  surface as structured errors (`ProjectLoadError`, `ArtifactLoadError`,
  `DependencyNotFoundError`, `DependencyParseError`, `DependencyCycleError`,
  `ModuleTypeCycleError`). `SattLineProject.load_many` shares discovery and
  parsing across targets and returns one result per target instead.
- `validate=LoadValidation.INVOKED` (default) validates each target in full and
  limits a dependency file to the module types that target invokes,
  transitively, so an imported library's unused module types are never checked
  on the consumer's behalf. `FULL` validates every loaded program, which is what
  a whole-tree audit wants. `NONE` runs declaration type-reference binding in
  every loaded file and no additional body validation. On the command line this
  is `--validate invoked|full|none`.
- `cache_dir=...` optionally enables the parser-owned lookup and per-file AST
  caches (`FileLookupCache` / `FileASTCache`) so repeated loads skip
  re-discovery and re-parsing. When `cache_dir=None` (default) only those
  project-owned caches are disabled: the load reads and writes neither one and
  shares no cache state, but the separate compiled Lark grammar cache under the
  system temporary directory may still be written on the first parse.

```python
# Callers with no project cache are the recommended default:
project = SattLineProject.load(
    roots=[Path("programs"), Path("libs")],
    mode=LoadMode.DRAFT,
    targets=["MyProgram"],
    cache_dir=None,
)
```

## Public API and versioning

Releases use calendar versioning (`YYYY.M.N`). The version orders releases; it
does not encode semantic-version compatibility.

The supported public surface is documented in
[`docs/api.md`](docs/api.md):
the names in the documented `__all__` sets, the `sattline` command, and its JSON
schemas. Submodule paths and names not listed there are internal and may change
between releases.

Within that surface, a breaking change is marked in the changelog and lands in
the release that makes it. A superseded name is removed in the release that
replaces it, so read the changelog before upgrading across a breaking entry.
There is no deprecation window and no compatibility shim. Adding a dataclass
field is not considered breaking; removing or renaming one is.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                                   # full configured suite, parallel by default
pytest -q -n 0                              # full configured suite, serial
pytest benchmarks --no-cov -q -n 0          # parse benchmarks, serial
ruff check src tests scripts benchmarks fuzzing
ruff format --check src tests scripts benchmarks fuzzing
pyright src tests benchmarks fuzzing scripts
bandit -q -r src fuzzing -x tests -c pyproject.toml
pip-audit
python scripts/check_typing_ratchet.py
python scripts/check_branch_coverage.py     # line >= 100%, branch >= 100%
python scripts/check_docs.py                # Markdown links, anchors, prose, Mermaid
python scripts/build_changelog.py --check
```

`pyproject.toml` configures pytest to run in parallel through xdist with
`-n auto --dist=worksteal`. Pass `-n 0` to force a serial run; the benchmark
commands need it because pytest-benchmark disables measurements while xdist is
active.

The repository also ships an OpenCode workspace in `.opencode/`: the
`sattline-parser` skill, the `/verify`, `/release`, and `/review` commands, and a
read-only `parser-reviewer` subagent. `AGENTS.md` is the control plane, and
`docs/development.md` describes the workflow.

`dev` never pulls the `fuzz` extra, because the Atheris wheels published for
this project target Linux x86_64 only. The `fuzz` extra cannot be installed from
PyPI on Windows, macOS, FreeBSD, or other architectures. Add it explicitly only
where it is supported:

```bash
pip install -e ".[dev,fuzz]"                # Linux x86_64 only
```

Line and branch coverage are enforced at 100% after `pragma: no cover` and the
configured `exclude_lines` are applied; `scripts/check_branch_coverage.py` owns
both gates (enforced in CI). That script also prints how many executable lines
the exclusion rules keep outside the line gate, so the 100% number is not
mistaken for full-source coverage. The full test suite is run by CI via
`pytest` (the project's configured `testpaths`), including the packaging tests
in `tests/test_packaging.py` that live outside `tests/parser`.

Fuzzing runs in three tiers, each enforced separately:

- **Deterministic corpus regression**: every fixture in `tests/fixtures/corpus/`
  must parse or produce an *expected* invalid-input error; runs in normal CI.
- **PR fuzz smoke**: a small number of random inputs must not crash the
  parser; runs in normal CI.
- **Continuous fuzzing**: long-running, coverage-guided fuzzing via
  ClusterFuzzLite (`.github/workflows/fuzz.yml`).

The fuzz harness enforces timeouts with a worker subprocess (killed on timeout,
reused across inputs). Expected invalid-input errors are `UnexpectedInput`
(including `SourceTooDeepError`), `PreprocessError`, and a transformer
`ValueError` that rejects the source; `RuntimeError` and other unexpected
exceptions are defects and are treated as crashes. See
[testing.md](docs/testing.md#fuzzing).

## Dependencies

The declared runtime dependencies are `lark[interegular]>=1.3.1,<1.4` and
`regex>=2023.12.25`. The `interegular` extra pulls in `interegular` itself, so
an install has three runtime distributions: `lark`, `interegular`, and `regex`.
The parser imports and calls `regex` directly in preprocessing and in the AST
cache key; `interegular` is used only by Lark's grammar checks. The development
and CI environments install from `uv.lock` with `uv sync --frozen --all-extras`
for a reproducible set of versions; `pip install sattline-parser` resolves the
declared ranges from the package metadata. CI tests the locked versions plus
the latest `lark` below 1.4 that the declared range allows.

## Project layout

- `src/sattline_parser/grammar/` : Lark grammar and constants
- `src/sattline_parser/models/` : AST models
- `src/sattline_parser/preprocessing/` : compressed-source decoding and its scanner table
- `src/sattline_parser/source_document.py` : original-source provenance and span remapping
- `src/sattline_parser/transformer/` : transformer mixins and `SLTransformer`
- `src/sattline_parser/validation/` : validator rules and diagnostics
- `src/sattline_parser/builtins/` : builtin function signatures and record field tables
- `src/sattline_parser/cli/` : the `sattline` command line (one module per command)
- `src/sattline_parser/api.py` : public entry points
- `src/sattline_parser/project/` : project/artifact layer (`SattLineProject`, discovery, resolution, `.g`/`.y` and `.p`/`.q` companion parsing, parser-owned caches)
- `fuzzing/fuzz_harness.py` : standalone fuzzing
- `docs/` : architecture and internals documentation

## License

MIT. Copyright (c) 2025 Søren H. Johansen.
