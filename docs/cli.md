# Command line

The `sattline` command is a JSON-first wrapper over the library. It never
modifies a source tree and has no `--fix`, no network access and no watch mode,
but `project` caches parsed ASTs under the user's cache directory unless
`--no-cache` is given. Every command maps onto a documented library call, and
the source commands report problems in one finding shape. It is designed for
agents, scripts, and CI, not for interactive editing.

```bash
sattline <command> [options]
sattline --debug <command> [options]
python -m sattline_parser <command> [options]
```

There is no `--fix`, no network access, and no watch mode.

## Dispatch and exit codes

```mermaid
flowchart TB
    A["argv"] --> B["build_parser"]
    B --> C{"parse_args"}
    C -->|usage error| U["print message + try --help<br/>exit 2"]
    C -->|ok| D["args.handler(args)"]
    D --> E{"result"}
    E -->|0| OK["exit 0"]
    E -->|1| F["exit 1 findings"]
    E -->|2| U
    E -->|3| I["exit 3 internal"]
    D -->|CliError| U
    D -->|KeyboardInterrupt| K["print interrupted<br/>exit 130"]
    D -->|output error| P["discard stdout<br/>exit 2"]
    D -->|other exception| X{"--debug?"}
    X -->|yes| T["traceback"]
    X -->|no| O["one-line internal error"]
    T --> I
    O --> I
```

| Exit code | Meaning |
| --- | --- |
| `0` | Clean |
| `1` | Findings (or a diff that changed) |
| `2` | Usage, input, or output problem (including a closed stdout) |
| `3` | Internal error (a bug) |
| `130` | Interrupted (Ctrl-C), following the shell convention of 128 + SIGINT |

Agents branch on exit codes, not on prose. Command modules are imported only
when that command is selected; top-level help and `version` use static command
metadata, so short commands and version listing do not import unrelated command
or project modules. CLI JSON output is streamed directly from model values with
bounded chunks instead of building a full intermediate `to_jsonable` tree; key
order, compact and indented forms, escaping, and `allow_nan` behavior match the
public serializer, whose API is unchanged. A traceback is printed only under
`--debug`. `--debug` is a top-level flag, so it comes before the command:
`sattline --debug check program.s`. After the command name it is an unknown
option and exits `2`.

A consumer that closes the output pipe early, as `sattline check SR/*.s | head`
does, stops the report and exits `2`. No explanation is printed, because the
stream that would carry it is the one that closed, and the process does not fall
through to the interpreter's exit flush, which would otherwise report a second
failure and exit `120`.

## Commands

| Command | Maps to | What it answers |
| --- | --- | --- |
| `check` | `parse_and_validate` | Does this source decode, parse, and validate? |
| `parse` | `parse_source_text` | What is the structure of this unit? |
| `query` | `parse_source_text` + AST walk, or `ProjectIndex` in project mode | One structural question: symbols, references, writers, callers, graph objects, interact objects, sequences, or resolved project facts |
| `search` | `search_structural` | Which loaded AST nodes match one conservative structural pattern? |
| `review` | `sattline_parser.review` | What are the compact structural rows, spans, and exact source slices for this unit? |
| `rules` | validation rule registry | Which rules exist, what they mean, and whether they are active? |
| `project` | `SattLineProject.load` | What does this tree contain, and how does it depend? `--partial` uses `load_many` and reports each requested target independently |
| `facts` | `query_facts` | What storage, semantic, journal, event, call, or binding facts does a loaded project contain? |
| `contract` | `module_contract` | What formals, variables, mappings, child effects, and unresolved limits does one module or instance have? |
| `graphics` | `parse_graphics_text` | What bindings and scan messages does this companion have? |
| `decode` | `preprocess_source` | What is this compact/coded source as plain text? |
| `diff` | `analyse` on two units | Which findings and counts moved? |
| `corpus` | `analyse` over a tree | What is the rule histogram for a whole source tree? |
| `version` | package metadata | What tool and schema versions am I talking to? |
| `completion` | CLI argument definitions | What shell completion script matches the current commands and options? |
| `schema` | `sattline_parser.schemas` | What JSON Schema describes one CLI payload, or all payload schemas? |

### `check`

```bash
sattline check SR/*.s --jsonl
sattline check program.s --rule CONSECUTIVE_SEQUENCE_STEPS --fail-on error
sattline check - --stdin-name editor-buffer.s
```

Reads each source exactly like `parse_source_file` and reports parse-or-decode
failures and validator diagnostics in one shape.

`--project-root DIR` (alias `--project-dir`, repeatable) validates exactly one
regular source file through `SattLineProject.load` with the supplied roots in
lookup order, so the file sees its direct dependencies. The target defaults to
the input file stem and can be overridden with `--project-target NAME`; `.x`
uses official mode and other suffixes use draft mode. Stdin, multiple paths,
directories, and companions are refused as usage errors. Without
`--project-root`, the command keeps its strict single-file `parse_and_validate`
default.

`--project-resolution {closure,shallow}` selects how far project resolution
walks. `closure` is the default and loads the full dependency closure. `shallow`
loads the target and its effective direct dependencies strictly and reports
deeper dependencies as explicit unresolved facts without opening or parsing
their bodies or sidecars. It requires `--project-root`. Shallow documents add
`resolution: "shallow"`, `partial: true`, and `unresolved` rows carrying owner,
program, dependency, source ownership, span, and shared outcome. Unresolved rows
become findings under the synthetic `PROJECT_UNRESOLVED` rule, so `ok` is false
and the exit code follows `--fail-on`; direct needed load or parse failures
remain `PROJECT_LOAD_ERROR`. Text output notes the partial resolution and
unresolved count.

`--rule` accepts a rule id (`SL-V016`), enum name
(`CONSECUTIVE_SEQUENCE_STEPS`), or one of the two synthetic finding ids this
command emits itself: `PARSE_ERROR` and `DECODE_ERROR`. It is repeatable, so
output can be narrowed to one rule. An unknown rule, an inactive rule, or
another command's synthetic id (such as `READ_ERROR`, which only `corpus`
reports) is a usage error (exit `2`), never a silently empty report. See
[`rules`](#rules) for the registry.

`--json` carries `files`: the display name of every input, in the order read,
rendered by the same `--paths` rule as the `file` field of a finding. Stdin
appears under its `--stdin-name`, so `files` always agrees with the findings.

### `parse`

```bash
sattline parse M.s
sattline parse M.s --tree --depth 3
sattline parse M.s --json
sattline parse M.s --json --compact
```

The default output is a structural summary: program name, encoding, and counts
of module types, submodules, local variables, sequences, equation blocks (the
`equationblocks` key), graph objects, and interact objects. The counts cover the
whole module tree, so a nested submodule's declarations and code blocks are
included, and the summary agrees with a `walk` over the picture. `diff` compares
the same counts. `encoding` names the on-disk flavor and is `plain`,
`compressed` (marker-compressed text), or `coded` (a byte-coded stream). A coded
stream stays `coded` even when its decoded text is still marker-compressed. A
leading UTF-8 byte-order mark is removed before the flavor is decided, so a
marked coded file reports `coded`, exactly as the decoder reads it.
`--tree` emits the AST as JSON, bounded by `--depth` (default 5). At the limit a
composite value is replaced by a placeholder such as `<ModuleDef>` or
`<12 items>`, so nothing silently disappears. `--compact` prints JSON on one
line instead of indented.

Every `--json` parse document carries `ok` and `findings`. A successful unit has
`ok: true` and an empty `findings`; a parse failure has `ok: false` and the
parse finding. A summary document also carries the structural `counts`; a
`--tree` document carries `tree` instead.

### `query`

```bash
sattline query M.s --what writers --name Counter
sattline query M.s --what symbols --module StartMaster/Changelog
sattline query M.s --what sequences --json --limit 5
```

`--what` accepts `symbols`, `references`, `writers`, `callers`,
`graph-objects`, `interact-objects`, and `sequences`. `symbols` reports module
types, submodules, module instances, variables, parameters, datatypes, record
fields, and SFC steps, transitions, subsequences, and substeps. Variable,
parameter, datatype, and record-field rows carry the declaration span in
`line`, `column`, `start`, and `end`; a record-field row uses its datatype name
as the `module` value. Filters are case-insensitive:
`--name` folds with the language name table, so `Straße` and `STRASSE` stay two
names, `--module` matches a slash-separated module path, and `--limit N` stops
after `N` rows. A query with no rows exits `0` and reports an empty result:
`ok: true`, no findings, and `rows: []`.

`--json` emits one document with `file`, `ok`, `counts`, `findings`, and `rows`,
so a success and a parse failure are read the same way. A successful query has
`ok: true`, `counts: {"error": 0}`, and an empty `findings`. `--jsonl` streams
each row object followed by a summary object on success; on a parse failure it
streams the finding and then the summary object, like `parse`.

`references` includes variable uses in header, graphics, interact, and
module-layout annotation tails. A bare bound `InVar_`/`OutVar_` name is reported
with detail `unresolved` because the parser does not evidence how the name
resolves. The row carries the tail's source span. A `LitString` tail is a quoted
symbol, not a variable path, and is not reported. Text-object `VarName`
references and `IntObjPickButton` references are ordinary `VarRef` rows, so
filtering the rows on `VarRef` gives every reference in the unit. These rows are
AST introspection, not a graphics-companion binding, and the validator does not
diagnose them. The `GroupConn=` name is not a variable use and is not listed.

Project mode is explicit and keeps the single-file `--what` choices unchanged:

```bash
sattline query --project-root programs/ --project-root libs/ \
  --project-what definitions --project-target Main --json
sattline query --project-root programs/ --project-what calls --name Abs
```

`--project-root` (alias `--project-dir`) is repeatable, `--project-target`
selects one loaded unit, and `--project-what` accepts `definitions`,
`references`, `calls`, `accesses`, `instances`, and `mappings`. Project mode
accepts the shared project load flags and `--name`, `--module`, `--limit`, and
`--queries-file`. Because project queries never emit validation findings, they
load the project with validation `NONE` regardless of `--validate`, and because
they never expose distribution companion data they skip parsing distribution
companion contents. Rows carry ownership and source location (`owner`, `program`,
`library`, `source`, `file`, `span`, `line`, `column`), module and instance
paths, target or shared `outcome` evidence, and family fields. Raw status fields
are omitted in favor of `ResolutionOutcome`. Project JSON uses
`schema: sattline.v1.query` with `mode`, `what`, `ok`, `counts`, `findings`,
and `rows`; load and selector errors use `PROJECT_LOAD_ERROR` or
`PROJECT_QUERY_ERROR`.

`--module PATH` accepts a slash or dot separated module path prefix, quoted
segments, `TypeDef:<name>` segments in either spelling, or a single module-type
name. It matches declared module paths, instance paths, and enclosing
module-type names where relevant. An unknown selector is a
`PROJECT_QUERY_ERROR`. When the selector names a known module or module type but
no row in the requested family matches while other rows were filtered, the
error explains that no matching module or instance path exists; a selector
combined with `--name` that matches no rows returns an empty success.

`--queries-file FILE` reads newline-delimited JSON query requests, one object
per line, with only the keys `what`, `target`, `module`, `name`, and `limit`.
Blank lines are ignored. The file is read and validated before the project
loads, and all requests run on one loaded project and one shared
`ProjectQuerySession` index. `--queries-file` cannot be combined with
`--project-what`, `--project-target`, `--name`, `--module`, or `--limit`, and
the request file carries those selectors per line. With `--json` the document
has `schema`, `mode`, `batch: true`, `ok`, `counts`, `findings`, `count`, and
`results`, where each result is the per-query document with `schema`, `mode`,
`what`, `ok`, `counts`, `findings`, and `rows`. `--jsonl` emits one per-query
document per line. Text output prints each error or row in request order. Any
query error makes the exit code `1` while the remaining requests still run; a
project load failure emits a batch document with `results: []`.

### `search`

```bash
sattline search programs/ libs/ \
  --pattern '{"node": "Assignment", "fields": {"target": {"node": "VarRef", "fields": {"name": "Flag"}}}}'
sattline search programs/ --of Main --pattern-file pattern.json --json
```

`search` performs conservative structural pattern matching over loaded project
ASTs, never over formatted source text. Patterns are JSON objects with only
`node` and optional `fields` keys; `node` names an AST class emitted by `walk`.
Field constraints accept exact JSON scalars, nested node patterns, `{"length":
N}`, and `{"items": [...]}`. Booleans, integers, reals, and enum strings match
exactly. Duplicate keys, unknown nodes or fields, bare arrays, wildcard,
regex, or approximate constructs, non-finite numbers, and nesting beyond 32
levels are usage errors (exit `2`). A valid pattern with no matches exits `0`
with empty `rows`.

`--pattern` or `--pattern-file` supplies the pattern. `--node NODE` with
repeatable `--field NAME=VALUE` builds a flat scalar pattern as shorthand;
values parse as JSON scalars when valid (including `true`, `false`, numeric
values, and quoted strings) and otherwise match as strings, while arrays and
objects require `--pattern`. `--list-nodes` prints every supported AST node
kind and its fields and exits `0`. Positional roots and the shared project load
flags load the project with validation `NONE` regardless of `--validate` and
skip graphics and distribution companion content parsing, because search never
emits validation findings or companion data; `--of`/`--unit`, `--module`,
`--name`, and `--limit` filter matches. `--module` accepts a module path prefix or module-type name;
an unmatched selector is a `PROJECT_QUERY_ERROR`. `--no-resolve` skips
resolution evidence for `VarRef`, `FuncCall`, and `ModuleTypeInstance` matches.
Search builds the resolved project index only when a matched pattern kind needs
resolution evidence, so structural searches over ownership, spans, and other
non-resolving facts do not expand the project index. Each match carries
ownership, source location, module and structural path, span, node and pattern
evidence, and a shared `ResolutionOutcome` for resolved reference, call, and
instance facts. The JSON document has `schema: sattline.v1.search`, `mode`,
`pattern`, `ok`, `counts`, `findings`, `rows`, and `count`; `--jsonl` emits one
compact schema-tagged document.

### `review`

```bash
sattline review M.s
sattline review M.s --module Child --json
sattline review M.s --jsonl --limit 10
```

`review` prints a compact source-preserving dump of one unit. Rows cover
modules, module instances, equations, sequences, steps, transitions,
subsequences and substeps, expressions, statements, numeric literals, and
comments in source order. Each row carries its module path, span, and exact
original source slice. The slice comes from the text whose coordinates the
parser used: original compressed text for a marker-compressed source, and
decoded text for a coded stream. `written` and `clamped` literal metadata and
comment text are preserved, and source is never rendered through the
formatter.

`--module PATH` keeps rows in the matching module path prefix or rows whose
module-type name matches. An unmatched selector is a usage error. `--kind KIND`
is repeatable or comma-separated, accepts singular or plural row kinds, and is
combined with `--no-comments`, `--no-literals`, and `--outline` (modules,
equations, sequences, steps, and transitions). `--lines START:END` keeps rows
whose one-based start line is inside the inclusive range, and `--limit N` stops
after `N` rows. `--json` emits one document with `file`, `encoding`, `program`,
`ok`, `counts`, `findings`, and `rows`. Each row has `kind`, `module_path`,
`name`, `line`, `column`, `start`, `end`, `source`, `written`, `clamped`,
`comments`, and `detail`. Rows are ordered by original source start offset,
line, and column; a module-definition row covers its full definition and keeps
its `span_scope` in `detail`. `detail` is a structured object whose keys depend
on the row kind; `comments` is a list of comment strings. `--jsonl` streams one
compact row object per line and a schema-tagged summary object. A parse or
decode failure emits the standard finding and exits `1`. Companion inputs are
refused like the other source commands, and stdin requires `--stdin-name`.

### `rules`

```bash
sattline rules
sattline rules SL-V016
sattline rules CONSECUTIVE_SEQUENCE_STEPS --json
```

Lists every rule with its id, enum name, status, and summary. Retired rules are
hidden from the listing unless `--include-retired` is given; a single lookup by
id or name always finds one. `--json` emits one document and `--jsonl` emits one
object per line followed by a summary. An unknown rule exits `2`.

The status is `active` (the validator emits it), `retired` (the form was proved
to load and the check was withdrawn, or another rule already covers it), or
`unimplemented` (a reserved code with no check). The same registry renders the rule table in
[validation.md](validation.md).

### `project`

```bash
sattline project programs/ libs/ --targets MyProgram --json
sattline project programs/ libs/ --graph
sattline project programs/ libs/ --of MyProgram --reverse --depth 2
sattline project programs/ libs/ --validate full --fail-on error
sattline project programs/ libs/ --inspect definitions --of MyProgram --json
sattline project programs/ libs/ --inspect module-tree --name Child --json
sattline project programs/ libs/ --inspect mappings --module Main.Child --json
sattline project programs/ libs/ --inspect instantiation --json
sattline project programs/ libs/ --target MyProgram --rule SL-V016 --json
```

A root is a library directory: the loader indexes artifacts directly inside it.
Roots are searched in the order written, and an earlier root wins. The path
holds one library per name, so a root whose directory name repeats an earlier
root is shadowed entirely and contributes no units or targets. When two roots
with different names hold a unit with the same name, only the earlier body is
loaded. When `--targets` is omitted, every source directly under each effective
root whose stem is a valid unit name is a target; a file with an invalid stem is
left out and reported as `SKIPPED_FILE`.
A missing or unparseable artifact is a load failure: the command reports
`cannot load project` with the underlying error and exits `1`, whatever
`--fail-on` says. When the failure is a body that does not parse, the finding
keeps the parser's sentence, `line`, `column`, and `hint` from the cause, so the
report points at the source rather than only naming the artifact. A recursive
`.l`/`.z` dependency
(`DependencyCycleError`) and a module type that instantiates itself
(`ModuleTypeCycleError`) are load failures too, reported the same way. There is
no partial project: `--fail-on` governs validation findings only.

Each program row reports `distribution` (the resolved companion extension or
`null`), `has_executing_system` (`true`, `false`, or `null` when no companion was
found), and `executing_systems` (one `kind` / `name` / `download` object per
target). A companion that exists but does not parse is a load failure, never an
empty list. See [project.md](project.md#distribution-companion).

| Flag | Meaning |
| --- | --- |
| `--search-path PATH` | Comma-separated roots in lookup order, as an alternative to positional `ROOT...`; backslashes are accepted |
| `--search-path-base DIR` | Resolve relative `--search-path` entries under `DIR` |
| `--mode draft\|official` | Which artifacts to resolve. Default `draft` |
| `--strict` / `--no-strict` | Keep strict source selection (default), or allow official mode to fall back to a draft `.s` body when no `.x` exists |
| `--targets A,B` | Only load these program names. Default: every valid source under the roots |
| `--workers N` | Parse bodies in `N` processes, 1 to 32. Default `min(8, cpu_count)`; `1` parses in this process |
| `--cache-dir DIR` | Parser cache directory |
| `--no-cache` | Bypass the project caches |
| `--validate invoked\|full\|none` | Additional validation scope. Type references in all loaded files are checked even for `none`. Default `invoked`; see [validation scopes](project.md#validation-scopes) |
| `--fail-on none\|error` | Whether a validation finding fails the run. Default `error` |
| `--graph` | Print the dependency edges and validation rows instead of the program table |
| `--of NAME` | Restrict the reported edge tree, validation rows, and inspection scope to the program `NAME` |
| `--reverse` | With `--of`, follow dependents instead of dependencies |
| `--depth N` | With `--of`, limit the graph traversal depth |
| `--inspect KIND` | Inspect one resolved fact family: `module-tree` (aliases `module-trees`, `tree`), `definitions`, `references`, `instances`, `mappings`, `accesses`, or `instantiation` |
| `--module-tree`, `--definitions`, `--references`, `--instances`, `--mappings`, `--accesses`, `--instantiation` | Convenience flags selecting the same inspection kinds; choose only one |
| `--name NAME` | With an inspection kind, keep rows whose name matches under the language fold |
| `--module PATH` | With an inspection kind, keep rows matching this module path prefix or module-type name. Slashes and dots inside quoted names are literal. |
| `--limit N` | With an inspection kind, stop after `N` rows |
| `--target NAME` | Only validation rows for this program, and inspection only for this unit; repeatable, comma-separated names accepted, raises `PROJECT_QUERY_ERROR` for an unknown name |
| `--rule RULE` | Only validation rows for this active rule id or enum name; repeatable and validated before loading |

`--inspect` emits one `sattline.v1.project` JSON document with `inspect`, `rows`,
the matching named key (`module_trees`, `definitions`, `references`, `instances`,
`mappings`, or `accesses`), and filtered `validation`. The `instantiation` kind
also carries `nodes`, `edges`, `unresolved`, and a combined `graph` document.
Rows expose resolved definitions, references with `access_role`, module tree
nodes, expanded instances and bindings, parameter mapping rows with storage and
unresolved reasons, access rows with `role` and `mode`, node and edge rows with
status and unresolved reasons, and instantiation gap rows. Text output prints
one line per row. A known module or module-type selector that matches no row of
the requested inspection kind while other rows were filtered is a
`PROJECT_QUERY_ERROR` explaining the path shape; a selector combined with
`--name` that excludes every row returns an empty success. The `instantiation`
kind applies `--name` and `--module` to nodes, edges, and unresolved gap rows
consistently. `--inspect` cannot be combined with `--graph` or `--sarif`, and
`--reverse` or `--depth` still require `--graph`.

`--target` and `--rule` filter validation output without weakening the strict
load or validation scope: validation still runs with the requested
`--validate` mode and defaults, and the filtered validation rows drive the exit
code as with `check --rule`. Validation rows are rendered with the target
program name. An unknown `--rule` or `--target` is a usage or query error rather
than a silent empty report.

The project caches live under `$XDG_CACHE_HOME/sattline-parser/project` (or
`~/.cache/sattline-parser/project`) unless `--cache-dir` names another private
directory; a relative `XDG_CACHE_HOME` is ignored, and an unknown home directory
disables the cache. `--no-cache` makes the load hermetic: the project caches
neither read nor write. The compiled grammar cache under the temporary directory
is independent of this flag. A first load in an empty directory writes the
cache; every later load of an unchanged tree skips parsing. The directory holds
parsed ASTs of the loaded sources, so keep it private. On Windows the cache is
used only when the directory's security descriptor proves that this user owns it
and that no other trustee can write it; otherwise the caches stay disabled, so a
shared `--cache-dir` never serves a forged cache payload.

`--cycles` is gone, and the JSON payload no longer carries a `cycles` key: a
recursive dependency chain or a self-instantiating module type is a structural
load error, so the command reports `cannot load project` and exits `1` instead
of listing cycles.

### `facts`

```bash
sattline facts programs/ libs/ --family semantic-facts --json
sattline facts programs/ libs/ --family storage-inventory --of Main --unresolved-only
sattline facts programs/ libs/ --family parameter-bindings --formal Speed --instance Main.Pump
```

`facts` loads the project with the same root and load flags as `project`, with
validation `NONE` regardless of `--validate` and distribution companion content
parsing skipped because facts never emit validation findings or distribution
data, then projects one policy-free fact family. `--family` is required and
accepts `storage-inventory`, `semantic-facts`, `journal-facts`, `event-facts`,
`call-arguments`, and `parameter-bindings`.

`--of NAME` restricts the query to one loaded unit. `--module PATH` accepts a
module path prefix or a module-type name and matches module paths, instance
paths, and enclosing module-type names. `--name NAME` matches under the
language fold, and `--limit N` stops after `N` rows. `--instance PATH`
restricts to an instance path prefix, and `--formal NAME` restricts
`parameter-bindings` to one formal; `--formal` with another family is a usage
error. `--unresolved-only` keeps rows whose shared outcome is unresolved,
ambiguous, or unproven. `--fields FIELDS` keeps the named comma-separated
family fields in row output (common identity fields are always kept), and
`--summary` emits counts by family, row kind, and outcome instead of per-row
payloads.

An unknown family is a usage error; an unknown unit, instance, formal, or
module selector is a `PROJECT_QUERY_ERROR` finding, never an empty success. A
valid filter with no matches is an empty success. When an exact module selector
names a known module or module type but no row of the requested family matches
while other rows were filtered by the selector, the command reports a
`PROJECT_QUERY_ERROR` explaining the path shape instead of returning an
unexplained empty result; a `--name` filter that already excludes every row
still returns an empty success.

Each row carries `family`, `kind`, common ownership and source fields (`owner`,
`program`, `library`, `source`, `file`, `span`, `line`, `column`), a shared
`outcome` when the fact has a resolution status, and family-specific fields.
Raw resolution status fields are not duplicated beside `outcome`;
`storage-inventory` uses `gap_kind` for structural gap kind, and event
constraints keep their raw state under `constraint_outcome`. Journal and event
families include explicit no-location rows such as
`pending_time_filter_status` and `queue_layout` with null ownership and source
fields. `storage-inventory` includes instances, locations, unresolved facts,
modifiers, aliases, and `expansion-limit` rows; `parameter-bindings` exposes
formal-level and unresolved-only binding facts; `call-arguments` includes
instance-aware call and argument facts. `budget_exhausted` is reported for every
family whenever a supplied `StorageBudget` truncated the underlying expansion,
including on failure documents.

`--json` and `--jsonl` emit one document with `schema`, `mode`, `family`, `ok`,
`counts`, `findings`, `rows`, `count`, `budget_exhausted`, `limit`,
`limit_truncated`, `truncated`, `filter_matched`, `empty_reason` (`filter`,
`budget`, or `null`), and `expansion_required`. With `--summary`, `rows` is
empty, `rows_omitted` is `true`, and `summary` holds `family`, `total`,
`by_kind`, and `by_outcome`. `--jsonl` emits the compact form of that document,
matching `project`. Text output prints the family and row count followed by one
compact line per row, or kind and outcome counts with `--summary`.

### `contract`

```bash
sattline contract programs/ libs/ --of Main --json
sattline contract programs/ libs/ --of Main --instance Main.Pump --formal Speed
sattline contract programs/ libs/ --of Main --module Child --max-locations 500 --json
```

`contract` loads the project with the shared project-load flags, with validation
`NONE` regardless of `--validate` and distribution companion content parsing
skipped because contract never emits validation findings or distribution data,
and summarizes one module definition or concrete instance for `--of UNIT`. `--module PATH`
selects a definition (the default is the unit root) by module path or
module-type/definition name; `--instance PATH` selects a concrete expanded
instance by slash or dot separated path; combining both is a usage error.
`--formal NAME` restricts formals, mappings, and child bindings. Selectors and
formals are validated before storage expansion runs. The optional `--max-depth`,
`--max-instances`, `--max-locations`, `--max-calls`, `--max-assignments`, and
`--max-code-blocks` flags override `StorageBudget` limits.

Storage expansion is scoped to the selected subject. Ancestor paths above the
subject expand as support context without spending the subject budget, and depth
is measured relative to the subject. `budget_exhausted` therefore reports
subject-scoped exhaustion, not unrelated siblings or support context. The
summary reports formals with datatype, direction derived from body access
evidence, defaults, declaration spans, record shape, and body read/write status;
declared variables with access status, modifiers, const/state, initializers, and
generation; resolved, unresolved, and extra mappings from the shared mapping
core; child instance effects and instance-aware calls mapped back to caller
storage; and storage unresolved facts plus every expansion-limit fact.
Definition queries mark unbound formals with explicit `unproven` outcomes.

Unresolved detail rows default to at most 10 (`DEFAULT_UNRESOLVED_LIMIT`).
`--unresolved-limit N` changes the shown detail count (`0` shows none),
`--unresolved-all` shows every unresolved row, and `--show-unresolved` keeps
unresolved detail rows alongside `--summary`. `--unresolved-group-by reason`
groups the unresolved summary counts by reason. `--summary` omits per-row
formals, variables, mappings, children, and unresolved detail by default while
keeping `unresolved_total`, `unresolved_truncated`, `unresolved_summary`, and
the `summary` object with outcome counts by kind and reason, unresolved total
and shown counts, truncation, and budget state. The summary path computes those
fields without building the omitted detail rows and matches the full contract
projection exactly. Unknown unit, module, instance,
or formal is a `PROJECT_QUERY_ERROR`; a completed query exits `0` even when it
contains unresolved facts or budget exhaustion. The JSON document has
`schema: sattline.v1.contract`, `mode`, `ok`, `counts`, `findings`, and the
contract fields; `--jsonl` emits the compact schema-tagged document. Text output
starts with the definition or instance path and includes explicit
`budget_exhausted=...`, unresolved, and summary lines.

### `graphics`

```bash
sattline graphics drawing.y
sattline graphics drawing.y --json
```

Refuses a `.s`/`.x` source. Conversely, `check`, `parse`, `query`, `review`,
`decode`, and `diff` refuse a `.g`/`.y` graphics companion and a `.p`/`.q`
distribution companion, so a companion is never reported as broken source. The refusal uses
the name that identifies the input: the path itself, or `--stdin-name` when the
input is `-`, so `sattline check --stdin-name x.g -` is refused exactly like a
`.g` path, and `sattline graphics --stdin-name x.s -` is refused exactly like a
`.s` path. Stdin requires `--stdin-name`, as for every source command.

A companion larger than the library's 4 MiB limit is refused as an input
problem (exit `2`) from its size, before its bytes are read. Stdin cannot be
stat'ed, so its length is checked after it has been read.

A scan message is a finding, whether its severity is `warning` (an expression the
grammar could not parse) or `error` (a malformed record), so any scan message
exits `1`: the companion was only partly understood. The message is reduced to
one sentence; the expression parser's expected-token dump and token names are
not reproduced, because the finding already carries the file position and the
raw expression.

### `decode`

```bash
sattline decode coded.x
sattline decode coded.x --report
sattline decode coded.x --json
```

Prints the decoded text by default, a JSON report with `--report`, or the text
inside a JSON document with `--json`.

The report carries `file`, `encoding`, `original_length`, and `decoded_length`.
`encoding` is the same three-way value as `parse`: `plain`, `compressed`
(marker-compressed text), or `coded` (a byte-coded stream). A coded stream stays
`coded` even when the text it decodes to is still marker-compressed.

### `diff`

```bash
sattline diff Program.x Program.s
sattline diff Program.x Program.s --json
sattline diff Program.x Program.s --semantic
sattline diff Program.x Program.s --semantic --module Main.Child --json
```

A SattLine program or library is one unit made of four files: the code body,
the dependency sidecar, the graphics companion, and the distribution companion.
`diff` compares the
official `.x` code body of a unit with its draft `.s` code body. In a unit the
two versions are the official `.x` and the draft `.s`, never two `.s` files;
the command itself accepts any two code sources. It compares findings by
`(rule, message)` and compares structural counts. Exit `1` when anything
changed. When either side does not parse, `counts.changed` is empty: there is
no comparable summary, and the parse failure is already reported as a finding
rather than as every count moving from `null`.

`--semantic` (alias `--by-module`) also parses both sides and compares module
snapshots by module path using semantic fingerprints. A snapshot covers the
root picture, module and frame modules, module-type and record definitions
(`TypeDef:<name>` path segments), and module-type instances. Comments, layout,
spans, descriptions, and other presentation fields are omitted from the
fingerprint, so only structural and value changes appear. A parent fingerprint
includes its children, so a nested change marks both the parent and the nested
module.

The JSON payload then carries `semantic`, either `null` when either side does
not parse or a document with these fields:

| Field | Value |
| --- | --- |
| `changed` | boolean: true when any module entry is added, removed, or changed |
| `entries` | every compared path in deterministic path order |
| `added`, `removed`, `changed_entries`, `unchanged` | entries filtered by their change kind |
| `path`, `display_path`, `kind`, `change` | identity of one change entry; `kind` is `root`, `module`, `frame`, `moduletype`, `record`, or `instance` |
| `old_fingerprint`, `new_fingerprint` | SHA-256 hex digest of the snapshot fingerprint bytes, or `null` when the side is absent |

`--module PATH` limits `--semantic` to one module path and is repeatable. Slash
and dot separators are accepted outside quoted names, so `Main.'A.B'` has two
segments. A selector matches an exact path or any
contiguous path slice, so `Child` and `Sample.Child` both select a nested child
module and its subtree. `--module` without `--semantic` is a usage error (exit
`2`). A filtered diff exits `0` when no selected module changed and no finding
or count changed. Text output prints `+ Path [kind]`, `- Path [kind]`, and
`~ Path [kind]` lines for semantic module changes after the finding and count
lines. `--semantic` does not change the finding or count fields. When either
side does not parse, `semantic` is `null` and the existing finding behavior is
unchanged.

### `corpus`

```bash
sattline corpus tests/fixtures/corpus --summary
sattline corpus src --jobs 8 --json
```

Scans for `.s`/`.x` recursively. `--jobs N` uses a process pool of 1 to 32
workers and produces the same rows in the same order as a serial run. A worker
returns only counts, so no parser, counter, or source text is shared between
jobs. A pool that cannot start, or one whose worker dies, falls back to scanning
in this process with a warning on stderr. The output is a rule histogram plus
the failing files, or a full JSON result unless `--summary` is given.

### `version`

```bash
sattline version
sattline version --json
```

The JSON payload lists every command and its schema id, so a client can verify
compatibility before parsing output.

## Output modes

| Flag | Effect |
| --- | --- |
| (none) | Human-readable text |
| `--json` | One JSON document |
| `--jsonl` | Command-specific stream, described below |
| `--sarif` | A SARIF 2.1.0 log for code scanning (`check`, `project`); exclusive with `--json` and `--jsonl` |

`--json` and `--jsonl` are mutually exclusive. Findings are never printed as a
second document alongside a JSON payload: they ride inside the same object.

Output never fails on a character the stream cannot encode. A source character
that is outside the stream's encoding (the library maps an undefined
Windows-1252 byte inside a comment to U+FFFD) is escaped with a backslash, so a
cp1252 terminal still prints the report and a JSON escape parses back to the
same character.

`--jsonl` does not mean the same thing in every command, because a command that
reports one unit has nothing to stream:

| Command | `--jsonl` output |
| --- | --- |
| `check` | One finding object per line, then a summary object |
| `rules` | One rule object per line, then a summary object |
| `query` | One row object per line then a summary object on success; the finding then a summary object on failure |
| `review` | One compact row object per line then a summary object on success; the finding then a summary object on failure |
| `parse` | One compact summary document on success; the finding then a summary object on failure |
| `project` | One compact document |
| `facts` | One compact schema-tagged document |
| `search` | One compact schema-tagged document |
| `contract` | One compact schema-tagged document |
| `graphics` | One compact document |
| `diff` | One compact document |
| `corpus` | One compact document |
| `decode` | Not accepted; use `--report` or `--json` |
| `version` | Not accepted; use `--json` |

The finding-reporting commands stream the same shape on failure: one finding
object per line, then one summary object with `summary: true`.

## The finding shape

`check`, `parse`, `query`, `review`, and `graphics` report a problem as one `Finding`:

```json
{
  "severity": "error",
  "message": "Reference to undefined variable 'Counter'",
  "rule": "UNDEFINED_VARIABLE",
  "file": "program.s",
  "line": 12,
  "column": 20,
  "start": 345,
  "end": 354,
  "hint": null,
  "source_line": "   Total = Counter + 1;"
}
```

| Field | Meaning |
| --- | --- |
| `severity` | `error` for parse, decode, project-load, and validation findings, and for graphics scan errors; `warning` for graphics scan warnings |
| `message` | A sentence about the source |
| `rule` | Machine-only id: `PARSE_ERROR`, `DECODE_ERROR`, `PROJECT_LOAD_ERROR`, `PROJECT_QUERY_ERROR`, `PROJECT_UNRESOLVED`, `GRAPHICS_SCAN`, a `DiagnosticCode` enum name such as `UNDEFINED_VARIABLE` (`SL-V019` is its id), or a corpus read error |
| `file` | Display path |
| `line`, `column` | One-based location in the original source, or `null` when the failure has no position, as with a decode error |
| `start`, `end` | Zero-based character range in the original source, or `null` when no range is known, as with a parse error or a decode error |
| `hint` | Actionable sentence, when one is known |
| `source_line` | The original source line at `line`, or `null` |

JSON and SARIF carry the machine rule id. Text output of `check`, `parse`,
`query`, `review`, and `graphics` prints the sentence without a rule id;
`sattline rules` lists ids and names, and `sattline diff` text prints rule
names. Rule ids exist for baselines, filters, and diffs.

The document-level `ok` field is present in every `check`, `parse`, `query`,
and `review` JSON document, and is `true` only when the document carries no
finding of any severity. A `graphics` warning therefore makes `ok` `false` and
the exit code `1`, exactly like an error.

`sattline project --json` does not use `Finding`. Its payload carries:

| Key | Shape |
| --- | --- |
| `mode` | The requested load mode, `draft` or `official` |
| `programs` | One row per loaded artifact: `name`, `code`, `graphics`, `deps`, `distribution`, `sidecar`, `dependencies`, `source`, `library`, `resolved_base`, `has_executing_system`, `executing_systems` |
| `edges` | `{"from": dependent, "to": dependency}` over casefolded names |
| `diagnostics` | One row per non-fatal load condition: `kind` (`sidecar-missing`, `sidecar-elsewhere`, `sidecar-empty`, `sidecar-family-mismatch`, `folded-name-collision`, `alias-declarations-unused`, `skipped-file`, `companion-family-mismatch`, or `graphics-missing`), `program`, `detail`, `path` |
| `validation` | One row per diagnostic: `program`, `code` (`SL-V###`), `message`, `line`, `column`, `file`, `library`, `source` |
| `findings` | Present only when the tree could not be loaded at all: one `Finding` with rule `PROJECT_LOAD_ERROR`, or when `--of` names a program outside the graph: one `Finding` with rule `PROJECT_QUERY_ERROR` |

`--graph` emits `edges` and `validation` and prints the validation rows in text
mode, so a finding still visible in the normal report is never hidden by the
graph projection.

A validation row has no `severity`, because every row it carries is an error.
`line` and `column` are `null` when the diagnostic has no span. `file`,
`library`, and `source` carry the owning unit's source identity using the same
conventions as inspection rows, and are taken from the loaded unit whose
diagnostic is reported, never from `--target` or `--of`.

`sattline diff` reports `FindingDelta` rows instead: `rule`, `message`, and
`count`, split into `findings.added` and `findings.removed`, plus
`counts.changed`.

## SARIF output

`sattline check --sarif` and `sattline project --sarif` emit a SARIF 2.1.0 log
for a code-scanning service. The mapping is fixed:

| SARIF field | Source |
| --- | --- |
| `runs[0].tool.driver.name` | `sattline` |
| `runs[0].tool.driver.version` | the package version |
| `runs[0].tool.driver.rules[]` | one descriptor per rule that appears, sorted by id |
| `results[].ruleId` | the `SL-V###` id for a validation finding, or the synthetic finding id |
| `results[].level` | the finding severity, `error` or `warning` |
| `results[].message` | the finding message, with `hint` folded into a `markdown` variant when present |
| `results[].locations[]` | the finding file as a repository-relative, percent-encoded artifact URI when its resolved path is under the working directory, otherwise an absolute file URI; `startLine` and `startColumn` when known |

A result without a location still appears, so a project-load failure is not
dropped. `--sarif` is exclusive with `--json` and `--jsonl`, and on `project` it
also refuses `--of` and `--graph`: asking for two output shapes, or for a
SARIF document of one graph slice, is a usage error. `--max-findings` does not
apply to it, and the exit code is the same as for text output.

## Shared flags

| Flag | Applies to | Meaning |
| --- | --- | --- |
| `--debug` | top level | Print loader progress, the parser failure log, and a traceback for internal errors. It comes before the command |
| `--stdin-name PATH` | source commands | Required when reading `-`, so findings are attributable; a companion suffix here is refused like a companion path |
| `--paths given\|absolute` | source commands | How to render paths, in findings and in the document-level `file` key. Default `given` |
| `--rule RULE` | `check`, `project` | Filter by rule id or enum name, repeatable; on `check` only this command's own synthetic ids (`PARSE_ERROR`, `DECODE_ERROR`) are accepted, while `project` accepts active registry rules |
| `--project-root DIR`, `--project-dir DIR` | `check`, `query` | Validate or query exactly one regular source file through project loading with the supplied roots in lookup order; repeatable |
| `--project-target NAME` | `check --project-root`, `query` | Override or restrict the project unit name |
| `--project-resolution closure\|shallow` | `check --project-root` | Resolve the full dependency closure (default) or only the target and direct dependencies, reporting deeper dependencies as unresolved |
| `--max-findings N` | `check` | Limit printed findings; `0` prints none, a negative value is a usage error, the exit code still reflects all of them, and the withheld count is noted once on stderr |
| `--limit N` | `query`, `search`, `review`, `facts`, `project --inspect` | Stop after `N` rows or matches |
| `--fail-on none\|error` | `check`, `project`, `facts`, `corpus`, `query`, `search`, `contract` | Which findings make the exit code `1`; facts accepts it for project flag parity and does not emit validation rows |
| `--semantic`, `--by-module` | `diff` | Also compare modules by semantic fingerprint |
| `--module PATH` | `diff --semantic`, `review`, `facts`, `project --inspect`, `query`, `search`, `contract` | On `diff`, limit the semantic diff to a module path, repeatable, requires `--semantic`; elsewhere filter or select by module path prefix or module-type name |
| `--compact` | `parse` | Emit JSON on one line |
| `--sarif` | `check`, `project` | Emit a SARIF 2.1.0 log instead of text or JSON |
| `--depth N` | `parse --tree`, `project --of` | Bound output or traversal |

"Source commands" means `check`, `parse`, `query`, `review`, `graphics`,
`decode`, and `diff`: the commands that read a source unit or a companion
through the same input layer.

## JSON schemas

Each `--json` document, and each single compact document emitted by a
single-unit command, carries a top-level `schema` tag of
`sattline.v1.<command>`. In `--jsonl` streams, the per-line finding, row, and
rule objects are untagged; summary objects emitted by `check`, `rules`, and
failure streams carry the schema tag. A successful `query --jsonl` or
`review --jsonl` stream emits untagged row objects followed by a schema-tagged
summary object.

| Command | Schema |
| --- | --- |
| `check` | `sattline.v1.check` |
| `parse` | `sattline.v1.parse` |
| `query` | `sattline.v1.query` |
| `review` | `sattline.v1.review` |
| `project` | `sattline.v1.project` |
| `facts` | `sattline.v1.facts` |
| `contract` | `sattline.v1.contract` |
| `search` | `sattline.v1.search` |
| `graphics` | `sattline.v1.graphics` |
| `decode` | `sattline.v1.decode` |
| `diff` | `sattline.v1.diff` |
| `corpus` | `sattline.v1.corpus` |
| `rules` | `sattline.v1.rules` |
| `version` | `sattline.v1.version` |

`sattline version --json` is the authoritative list. A schema change is a
public change and must be called out in the changelog.

## Input handling

`read_source` mirrors `parse_source_file`:

- a file is read as bytes, decoded as cp1252, and coded streams are decoded
  first;
- stdin is read as bytes and requires `--stdin-name`;
- a decode failure becomes `CliError` and exit `2`;
- marker-compressed text is left as written so provenance stays anchored to the
  original source;
- `--paths absolute` resolves the display path, in findings and in the
  document-level `file` key.

## Tests that pin the CLI

| Test | What it protects |
| --- | --- |
| `tests/cli/test_cli_core.py` | Dispatch, exit codes, shared flags |
| `tests/cli/test_cli_check.py` | Finding shape and filters |
| `tests/cli/test_cli_lazy_startup.py` | Lazy command-module loading, help and schema parity, and import boundaries |
| `tests/cli/test_cli_json_streaming.py` | Streamed JSON output parity and lower peak allocation for large trees |
| `tests/cli/test_cli_check_shallow.py` | Shallow project resolution flags, partial output, and unresolved findings |
| `tests/cli/test_cli_parse.py` | Summary and tree output |
| `tests/cli/test_cli_query.py` | Query kinds and filters |
| `tests/cli/test_cli_query_project.py` | Project-mode query rows, ownership, outcomes, and errors |
| `tests/cli/test_cli_search.py` | Structural search patterns, matches, refusals, and output |
| `tests/cli/test_cli_review.py` | Review rows, source slices, JSON framing, and refusals |
| `tests/cli/test_cli_rules.py` | Rule registry listing and lookup |
| `tests/cli/test_cli_project.py` | Project output and graph |
| `tests/cli/test_cli_project_validation.py` | Validation scope output and `--fail-on` |
| `tests/cli/test_cli_project_validation_ownership.py` | Validation row source ownership across modes and filters |
| `tests/cli/test_cli_facts.py` | Fact family selectors, rows, outcomes, and errors |
| `tests/cli/test_cli_contract.py` | Contract summary selectors, limits, outcomes, and errors |
| `tests/cli/test_cli_graphics.py` | Companion output and refusal |
| `tests/cli/test_cli_decode_diff_corpus.py` | Decode, diff, and corpus |
| `tests/cli/test_cli_coded.py` | Coded input through the CLI |
| `tests/cli/test_adversarial_cli_regressions.py` | Output contract, encoding, and input refusal regressions |
