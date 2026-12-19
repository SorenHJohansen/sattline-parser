# Validation

Validation answers "is this source well formed as a SattLine unit?" at the
language level. It is **not** a lint policy, a style checker, a data-flow
analysis, or a whole-program audit. It runs on one parsed `BasePicture`, with
optional definitions already loaded from dependencies.

## When validation runs

```mermaid
flowchart TB
    P["parse_source_text"] --> A["BasePicture"]
    A --> V{"caller chooses"}
    V -->|parse only| N["no validation"]
    V -->|parse_and_validate| S["validate_basepicture(bp)"]
    V -->|SattLineProject| L["loader supplies external definitions"]
    L --> B["check declaration type references<br/>in every loaded file"]
    L -->|INVOKED or FULL| S
    S --> D["tuple[Diagnostic, ...]"]
```

`parse_source_text` is a pure parse/transform pipeline. `parse_and_validate` is
the explicit opt-in for single-source validation. `SattLineProject.load`
chooses a validation scope: `INVOKED` (default), `FULL`, or `NONE`.

| Scope | What is validated |
| --- | --- |
| `INVOKED` | Declaration type-reference binding in every loaded file; each target in full; transitively invoked dependency module types |
| `FULL` | Every loaded program |
| `NONE` | Declaration type-reference binding in every loaded file; no additional body validation |

`INVOKED` exists because a library file usually defines far more than any one
consumer uses. Blaming the consumer for an unused library module type is not a
useful finding. See [project.md](project.md) for the reachability walk.

## Entry point

```python
validate_basepicture(
    bp,
    *,
    external_datatypes=(),
    external_moduletype_defs=(),
    allow_unresolved_external_datatypes=False,
    check_depth=True,
    rules=None,
    owner_of=None,
    record_resolver=None,
    validation_context=None,
    unit_key=None,
    partial_unit_keys=(),
) -> tuple[Diagnostic, ...]
```

`validation_context` optionally supplies a per-load `ValidationLoadContext`,
and `unit_key` names the owning unit for owner-aware lookups. Standalone calls
leave both as `None` and create a fresh context for the call; the project loader
shares one context across assembly, every unit, and all `load_many` targets and
exposes it on `SattLineProject.validation_context`. The context caches builtin
record definitions, unit declarations, owner-keyed record definitions, unit
visibility contexts, and origin-to-owner mappings, with no process-global
mutable cache. Every unit cache key includes the owning unit, the exact visible
definition ids, and whether visibility is incomplete, so a definition cannot
leak between units or libraries. Ambiguous same-origin owners resolve to no
owner instead of choosing one.

`partial_unit_keys` names units whose loaded dependency closure is incomplete,
as in `SattLineProject.load_shallow` and `validate_moduletype_definitions`. A
record type in a partial unit whose declaration cannot be proven from that unit,
including a lookup that could be satisfied or shadowed by an unloaded provider,
resolves to an unproven untranscribed shape rather than a known builtin or
missing shape. Field checks through that shape stay unproven, so a skipped
provider cannot produce a false `UNDEFINED_VARIABLE`. Definite missing fields on
known record shapes, including records declared in the partial unit itself,
still report. The flag is included in the shared validation context cache key so
partial and complete contexts never share cached record definitions.

The validator builds one `_ValidationContext` from the shared unit inputs:

- `records`: the builtin record specs, the external definitions, and the
  file's `DATATYPE` definitions, keyed by `fold_identifier`. A declared record
  wins over a same-named builtin transcription, because the transcription
  carries field datatypes but no `State`, `Const`, or `OpSave` modifier. A file
  definition wins over a same-named dependency definition;
- `moduletypes`: external module types, then the file's own;
- `type_graph`: a case-insensitive `TypeGraph` over the same records;
- `scopes`: the immutable `ScopeBuilder` over the picture, visible definitions,
  generated SFC declarations, and per-module mapping storage;
- `allow_unresolved_external_datatypes`: a single-file escape hatch.

Each module-code block then builds a `code.ValidationContext` holding the
current scope, the shared records and type graph, the sequence capability
records from that scope, and the shared diagnostic list. The code walk passes
this one object instead of five positional arguments.

The builtin record catalogue represents the system records modelled here. The
validator does not model a complete system module-type environment.

The single-file caller may legitimately reference a datatype that lives in
another file it has not loaded. `allow_unresolved_external_datatypes=True`
suppresses only unknown-name findings. It does not suppress typo suggestions or
local rules. The project loader never sets it: a project load builds a complete
registry and resolves direct visibility from it, or it raises. When the caller
does hold the dependency definitions, it passes them through
`parse_and_validate`, which forwards the same three arguments to the validator;
it does not have to call `validate_basepicture` itself.

### Depth bound

The expression and statement rules are recursive. `validate_basepicture` first
measures the tree with the iterative walker and rejects a tree whose node nesting
exceeds `MAX_VALIDATED_DEPTH` (256, the same bound as the parser's
`MAX_SOURCE_DEPTH`) with `SourceTooDeepError`. Parsed input never reaches the
bound, because the parser rejects an over-deep source before validation runs.
The guard exists for a hand-built or mutated tree, such as a test fixture that
builds a deep expression directly: the caller gets the documented nesting error
instead of a bare `RecursionError` from inside a rule. The project loader passes
`check_depth=False` because the parser has already enforced the same bound on
every loaded body; that skips the depth walk. Numeric literal range checking
shares the depth traversal when `check_depth=True`, and otherwise runs the
numeric-only traversal, so no separate numeric pass follows the main rules.

## Walk

```mermaid
flowchart TB
    ROOT["BasePicture"] --> R2["check_identifiers"]
    ROOT --> R3["build immutable scopes<br/>locals, params, SFC variables"]
    ROOT --> R4["check_variable_declarations"]
    ROOT --> R5["check_record_fields"]
    ROOT --> R6["check_sibling_submodules"]
    ROOT --> R7["check_annotation_tails"]
    ROOT --> R8["walk base module code"]
    ROOT --> R9["walk submodules and module types"]
    R9 --> S1["per module scope"]
    S1 --> S2["declarations, siblings, layout"]
    S2 --> S3["module code"]
    S2 --> S5["module layout tails"]
    R9 --> S6["submodule header tails<br/>parent scope"]
    R9 --> S7["parameter transfers<br/>and mappings"]
    S3 --> S4["nested submodules"]
```

A `Scope` is immutable and carries its owner, module path, kind, folded
declarations, mapping storage, parent link, and origin. The base picture is the
root. An ordinary module starts a new boundary and does not inherit enclosing
ordinary variables. A frame is transparent, so lookup delegates to its parent.
A module-type definition starts its own scope, and a module-type instance
exposes its formal declarations while keeping its caller scope for mapping
sources. Identifier identity uses encoded bytes and the CP1252 language fold
everywhere; a quoted segment's 20-byte limit includes both delimiters, and a
period inside a quoted segment remains content. Record field access resolves
through the top-level `DATATYPE` definitions and the builtin record
specifications. The scope builder accepts a picture with visible definitions or
a target view, and cache ownership belongs to one builder instance or the
immutable project snapshot, never a process-global cache.

Annotation tails are checked in the scope that encloses their container: the
base scope for the unit header and base `ModuleDef`, the parent scope for a
submodule header, and the module scope for that module's `ModuleDef`. The
walker emits each tail once, so a tail shared between a typed clause and the
flat `properties["tails"]` view is not reported twice.

`GroupConn=` names a scan-group path, not a variable. A value such as
`ApplConfig.ApplSetup.SubSystem` is a label for the group a module joins, so it
does not resolve through the variable scope and produces no `SL-V019`.

Expression tails are walked like any other expression: an unresolved name is
`SL-V019`, and ordinary operator diagnostics apply. An `Enable_` expression tail
must be boolean (`SL-V030`). A `ModuleDef` coordinate tail must be real
(`SL-V032`). Bound `InVar_`/`OutVar_` names produce no diagnostic because the
parser does not evidence how the name resolves. The query command reports those
names as unresolved uses instead.

`ModuleHeader.invoke_coord_tails` holds only the tails attached to the five
invocation coordinates, so `SL-V032` applies to them like any other coordinate
tail. `coordinate_tails` is the same tails grouped by coordinate; the rule reads
the flat list, so a tail is checked once. `Enable_`, `Module_In_View`, and assignment tails are children of their
own clauses under `ModuleHeader.arguments`; the `Enable_` boolean rule and the
ordinary expression walk apply through the clause that owns them.
`ModuleDef.clipping` owns the clipping tails, so each is checked once.

These rules keep the `code` rule scope because annotation tails are code
expressions. The rule-group table names `annotations.py` as the file that emits
them, not a separate scope.

## Rule groups

| Module | Rules |
| --- | --- |
| `declarations.py` | Identifier length and keywords, sibling submodule uniqueness, declaration modifiers, datatype references, record fields |
| `annotations.py` | Header, graphics, interact, and module-layout tails: undefined names, boolean `Enable_` conditions, real coordinate positions |
| `code.py` | Module code and SFC: expressions, assignments, calls, conditions, `:Old`/`:New`, const writes, sequence structure, fork targets |
| `sequences.py` | SFC position grammar: S/T/M body shapes for closed, transition, step, and open bodies |
| `transfers.py` | Parameter-transfer type compatibility for a submodule or a module-type instance whose formals are known |
| `parameter_mappings.py` | Submodule and module-type instance mappings: targets, literal and variable types, aliases, const writes |
| `mapping_storage.py` | Mapping storage, effective bindings, field offsets, shared actual identity, and `GLOBAL` climb |
| `sequence_declarations.py` | Generated SFC declarations and capability-gated record field availability |
| `scope_builder.py` | Immutable scope construction over a picture and visible definitions or a target view |
| `typing.py` | Scalar families, literal inference, duration and time payload validation, temporal component facts, datatype typo suggestions |
| `type_rules.py` | Pure operation-specific decision tables for assignment, comparison, conditional expression, mapped variable, mapped literal, and function argument |
| `type_graph.py` | Record field resolution and leaf-path expansion |
| `symbols.py` | Immutable scope model, segment-aware lookup, and reference resolution |
| `builtins.py` | Builtin arity, parameter directions and datatypes, datatype typo helper |

`sattline_parser.types` publishes the pure type facts from `typing.py`. It is a
consumer door over the same helpers, not a second implementation. Expression
typing that needs a validation scope stays in this layer.

## What is checked

### Declarations

- The grammar rejects `On` and `Off` at a declaration position, so `SL-V034` is
  retired. A constructed AST that reuses one of those spellings, or any other
  reserved keyword, reports `SL-V039` instead.
- Identifiers must be at most 20 bytes including quote delimiters and must not be a reserved keyword.
  This covers parameters, locals, and module-code names in single modules and
  frame modules alike.
- Sibling submodule instance labels must be unique within their declaration
  scope. A module-type instance is scoped by its folded module-type name, so
  two instances of different types may share a label while spellings that fold
  to one module-type key clash. A single module and a frame module are each
  scoped by kind, so one container may hold a module-type instance, a single
  module, and a frame module under one label. Only siblings that share a label
  and a scope are a duplicate (`SL-V004`). The label is an instance name, not a
  resolvable symbol: it is not entered into the variable scope, so a reference
  to it is undefined.
- A record datatype name and a module-type name are each declared at most once
  per owning unit and namespace (`SL-V001`, `SL-V002`). The record and
  module-type namespaces are separate. Duplicate detection is independent of
  datecode: two declarations with the same name are a duplicate whether their
  datecodes differ, agree, or are absent.
- A formal module parameter cannot be declared `Const` (`SL-V062`).
- Duration payloads are validated as declaration initializers (`SL-V011`):
  components are ordered `d`, `h`, `m`, `s`, `ms`; an underscore may separate
  components; only the final component may carry a fraction; data after a
  fractional component rejects; a standalone number is accepted only when it is
  zero; and other standalone numbers require a unit. Time payloads are validated
  as declaration initializers (`SL-V012`) with a real calendar date and clock
  range, not only by regular-expression shape.
- Record and module-type declarations in nested module bodies belong to the
  unit and take part in duplicate checks, type binding, scopes, and resolution
  with the top-level declarations.
- Declaration modifiers are checked in source order. `Const` must appear alone;
  `State` may appear before `Secure` or `OpSave`; and at most one of `Secure`
  and `OpSave` is allowed. `OpSave State`, `OpSave Const`, `Const State`,
  `State State`, `Secure State`, and `OpSave Secure` are invalid.
- A declared datatype name must resolve to a file datatype, a builtin record,
  or a loaded external datatype, unless the single-file escape hatch applies.
- A near miss of a builtin datatype name is reported as a typo only when exactly
  one builtin is the closest candidate. Two candidates at the same edit distance
  are a tie, so no suggestion is offered and the name is reported as unknown
  instead.
- Record fields must resolve, and every definition of a duplicated datatype
  name is validated on its own. A record declared in a file has a known shape
  even when it declares zero fields, so a field it omits is a typo. A builtin
  record whose field table is not transcribed is declared but not modelled, so
  a field access through it stays unproven. A name declared more than once has
  more than one valid shape, so a field's datatype there is unproven and an
  assignment through it is not type-checked. A same-named definition from a
  loaded dependency is replaced by the file's own, not counted as a duplicate.
  A malformed local duplicate is removed from binding instead of falling back
  to the same-named dependency definition.

### Module code and expressions

- `:Old` and `:New` require a `State` variable, or a field whose declaration is
  state. A builtin record field transcription carries field datatypes only, so
  its `State` modifier is unknown rather than false, and `:Old`/`:New` on a
  builtin record field stays silent.
- A write to a `Const` variable is rejected. The `Const` modifier is read from
  every segment of a dotted target, so `Rec.Field := 1` is rejected when `Rec`
  is `Const`, and the same rule covers a builtin output argument. The
  `setioattribute` `Variable` argument is exempt: it names the object member the
  call writes, so the argument is a value written into the addressed object, not
  a caller variable the callee assigns. The exemption is per builtin and per
  parameter, not a blanket `inout` exemption, so every other output argument
  keeps the rule. An actual write in module code or a builtin output argument
  that reaches a `Const` storage through an effective parameter-mapping alias
  also rejects; merely reading a `Const` source through a mapping is legal.
- References to undefined variables are rejected, except generated SFC
  declarations and the `On`/`Off` runtime constants. Named SFC steps, init
  steps, transitions, and sequences are ordinary typed variables in their
  owning module scope, using the record tables `StepStatus`,
  `InitStepStatus`, `TimerStepStatus`, `TimerInitStepStatus`,
  `TransitionStatus`, and `SeqListAttributes`. Confirmed fields include step
  `X`, `Transit`, `Disable`, timer `T`, transition `Block`, `Force`, `ForceBack`,
  sequence control `Hold`, `Reset`, `Disable`, `Reseted`, `Check`, and timer
  `TimedOut`, `MaxTime`. Timer fields require timer capability. There is no
  program-wide SFC name set and no fixed suffix fallback; a sibling or separate
  module's sequence is not visible from another module. A frame is transparent,
  so a sequence declared inside a frame belongs to the nearest enclosing
  non-frame module. A capability combination without confirmed field
  availability stays unproven rather than inventing a layout. A missing root
  name is undefined. A dotted field path is judged one step at a time: a field
  on a scalar is invalid, a field absent from a record whose shape is known is
  undefined, and a step through a record whose shape is not modelled (an opaque
  system type or an unloaded external record) is unproven, so it stays silent.
  A record name declared more than once has more than one valid shape, so a
  missing field there is unproven too. Temporal values expose only their real
  component accessors: `Date` and `Time` for a time value, `Days` and
  `Milliseconds` for a duration value. Any other field on a temporal value is
  an undefined reference.
- Builtin calls are checked for arity and for output arguments that must be
  writable variable references. Arity, argument-direction, and argument-datatype
  checks need a known signature, so they apply only to names in the catalogue.
  A catalogue name whose documented arity is unknown is carried without a
  parameter list, so no arity or argument check runs for it, and its string
  literal arguments stay rejected because no documented parameter accepts them.
  A documented parameter may narrow its actual permitted argument types: `ABS`
  permits `Integer` and `Real` and rejects Boolean and record arguments with
  `SL-V047`. Its result type follows the argument through its argument-dependent
  return rules, yielding Integer for an Integer argument and Real for a Real
  argument.
- A call name absent from the universal catalogue stays unresolved rather than
  definitively unknown, because the catalogue availability metadata records
  configuration-bound registrations that are not part of the universal table.
  A missing-name error is only possible when the active catalogue is known
  complete and configuration adds no names; the strict validator emits none for
  an unresolved name.
- A string literal argument is accepted only where the resolved signature
  documents an `in` parameter of a string datatype, so `LoggedIn("operator")` is
  legal. A written position (`in var`, `out`, `inout`) names a buffer that the
  call fills or advances, so a literal there is rejected. A callee with no known
  signature stays rejected, because nothing evidences that it takes a value.
- A call to a known procedure is rejected wherever a value is required: an
  assignment source, a condition, an arithmetic or logical operand, a ternary
  branch, and a call argument (`SL-V060`). The catalogue records a call's `kind`
  separately from its return type, so a procedure is known to return no value
  instead of being read as an unproven type. The statement form is the legal way
  to call a procedure, and an unknown callee stays silent because it may be a
  function defined elsewhere.
- A call to a known function cannot form a statement (`SL-V061`): its result is
  a value and must be used where a value is required. The statement form is
  reserved for procedures. An unknown callee stays unresolved because it may be
  a procedure defined elsewhere.
- Numeric operands are required for arithmetic; boolean operands for `AND`,
  `OR`, and `NOT`; a boolean condition for `IF`, `ELSIF`, and `WAIT_FOR`.
- Ordinary assignment uses its own decision table (`SL-V029`): Integer from
  Integer accepts; Integer from Real rejects; Real from Integer accepts with
  Integer to Real conversion; Real from Real accepts; Boolean from Boolean
  accepts; Record from the same resolved record identity rejects; Duration from
  Duration rejects; Time from Time rejects. Every other ordinary assignment
  rejects.
- All six ordinary comparisons require numeric operands, including equality and
  inequality. Integer with Real is allowed after numeric promotion. Boolean,
  string, record, temporal, and temporal-with-numeric comparisons reject
  (`SL-V028`) unless a dedicated function supplies that operation. Each
  offending operand gets its own finding, with that operand's span and name.
- A value-producing conditional expression accepts Boolean branches or numeric
  branches with Integer and Real promotion. String branches, record branches,
  and mixed Boolean and numeric branches reject (`SL-V044`). An imperative `IF`
  statement is not a conditional expression.
- A direct assignment to a native string variable is rejected (`SL-V045`); the
  value is copied with `CopyString` or `CopyVar`. The rule covers every string
  family: `String`, `IdentString`, `TagString`, `MaxString`, and `LineString`.
  The destination datatype decides it, so a source that resolves to one of those
  types reports the finding, and an unproven destination stays silent.
- `AnyType` is exempt from the condition, ternary, assignment, operand, logical,
  builtin-argument, and coordinate rules: it proves nothing about the value.

### Sequences

The SFC position rules are worth reading directly in
`validation/sequences.py`. In summary:

| Position | Constructs |
| --- | --- |
| `S` (step) | `SEQINITSTEP`, `SEQSTEP`, `SUBSEQSTEP`, `PARALLELSEQ` |
| `T` (transition) | `SEQTRANSITION`, `SUBSEQTRANSITION`, `ALTERNATIVESEQ` |
| `M` (structural) | `SUBSEQUENCE` |

Accepted body shapes:

```
closed_body     = (S T | M)+          SEQUENCE, SUBSEQUENCE
transition_body = T (S T | M)*        each ALTERNATIVEBRANCH, SUBSEQTRANSITION
step_body       = M* S (T M* S)*      each PARALLELBRANCH, SUBSEQSTEP
open_body       = S after_step
                | T after_boundary
                | M after_boundary    OPENSEQUENCE
after_step      = empty | T after_boundary
after_boundary  = empty | M after_boundary | S after_step
```

These are parse-time rules in the real language, but they are enforced after
parsing here so comments may appear anywhere. `SEQFORK` occupies no position;
it is a suffix of its host step or transition.

`SL-V021` applies to real step and transition names only. A `SUBSEQUENCE`,
`SUBSEQSTEP`, or `SUBSEQTRANSITION` wrapper names a nested construct, so it may
reuse the name of an element inside its own body.

### Parameter transfers and mappings

- A submodule declaration, including a frame-module declaration, and a
  module-type instance are checked for parameter-transfer type compatibility
  against their own formal parameters. A frame module carries the same
  parameter list and mapping tail as a single module, so it gets the same
  contract. Mapping sources resolve in the invoking scope. A module type
  definition has no mapping list in the grammar, so it carries none to check.
- A target that names no formal parameter is a deleted formal: SattLine keeps
  the mapping after the parameter is removed, so the clause is inert and its
  source is not checked either. When the formal list is unknown, the target
  stays unproven while a source is still checked.
- Parameter mappings resolve once before all checks share the effective
  binding. Mapped variables and mapped literals have separate tables: a Real
  formal mapped from an Integer variable rejects shared storage (`SL-V027`), an
  Integer formal mapped from a Real variable or literal rejects, a Real formal
  with a Real variable accepts, an Integer literal mapped to a Real formal
  accepts with value conversion, and typed variable mappings require equal
  resolved types except that the native string families (`String`,
  `IdentString`, `TagString`, `MaxString`, and `LineString`) are value-compatible
  with one another. A typed `AnyType` mapping follows its typed path, and an
  untyped formal uses its separate path.
- Each mapping occurrence is stored once with its target formal, ordered
  occurrence, source kind, source segments, source literal, declaring module,
  caller module, field offset, and selected flag. Targets resolve from the
  callee formal list and the first occurrence is selected; a stale target is
  inert and its source is not resolved. A live mapping source must resolve in
  the invoking module scope. A target that does exist makes the clause live, so
  an undeclared source variable is `SL-V019`. The source resolves module-locally:
  a sequence control accessor such as `StateReset => StateSequence.Reset` names
  a sequence declared in the same owning module, not a sibling or separate
  module; a frame is transparent, so its sequence belongs to the enclosing
  non-frame module. A source that resolves still has its `:Old`/`:New` suffix
  checked.
- A variable or parameter chain resolves once to its final source storage and
  accumulates field offsets. The effective binding carries the declared formal
  constraint, effective source datatype, source storage, const, state,
  writability, and alias chain. Two formals pointing at one storage expose the
  same actual identity. A parameter is never const. A native string source
  keeps its declared source datatype when it maps to another native string
  family. Typed variable binding requires equal resolved types in both
  directions outside that string family; literal binding uses literal
  conversion rules, so an Integer literal may bind a Real formal but a Real
  literal cannot bind an Integer formal. A write through an effective alias to
  a Const storage reports the const-write rule.
- A repeated target keeps its own `PARAMETER_MAPPING_DUPLICATE_TARGET`
  finding. The first entry for a target is the one the instance uses; later
  entries are inert and never feed binding checks.
- `GLOBAL` starts at the module containing the parameter and climbs declaration
  scopes one module level at a time, selecting the first declaration. A module
  type definition keeps the base-picture parent for this climb, while ordinary
  lookup still stops at the module-type boundary. A found root stops the climb
  even when its field is unknown. `GLOBAL` does not follow aliases. Unknown
  module capability, malformed mapping cycles, and reaching the top without a
  match return explicit unresolved results.
- Every live mapping is checked for an unknown target, a source that does not
  resolve, and literal or variable type mismatch. Outside a module-type
  definition, a `GLOBAL` source that does not resolve is reported as an
  undefined variable; inside a module-type definition it stays unproven because
  the runtime caller supplies the enclosing global declarations. A resolved
  `GLOBAL` source takes part in transfer type checking just like a variable
  source. The checks are the same for a plain submodule as for a module-type
  instance. A mapping target is one formal
  identifier; a dotted text such as `Settings.Flag` is not a formal identifier
  and is rejected by grammar. A hand-built model carrying a dotted target still
  resolves through the record fields, and an unresolved field is the
  mapping-target rule's finding.
- An absent mapping target is silent. A formal parameter deleted from a
  definition leaves the instance mapping in place, which is how SattLine works,
  so the clause is inert rather than a local typo. When the target type comes
  from a definition that is not loaded, the formals are unknown and the target
  checks stay silent.
- A module-type instance whose type is neither declared in the file nor directly
  visible from a loaded dependency reports `SL-V058`. The single-file escape
  hatch suppresses it; a project load resolves the type through the ordered
  selector against the optional system root, the containing unit, and its
  effective direct dependency list in lookup order, while loading still walks
  the transitive closure.
- Recursion between module types is a project-layer check. The single-file
  validator follows neither external definitions nor the full instantiation
  graph, so a file that only this file references can recurse without a
  single-file finding. `SattLineProject.load` rejects the same graph at load
  time.
- When the module type is external, the mapping rule resolves against the
  loaded definition through the project layer.

### Journal and event facts are not validation findings

Journal and event relationships live on `ProjectIndex.semantic_facts` as
language facts, not diagnostics. They have no rule code, severity, or lint
policy. Layout compatibility, tag identity, storage containment, clamps,
ranges, registrations, hidden variable accesses, interactor property groups,
and queue layouts are values a consumer may inspect; validation stays focused
on malformed language structure and reports no new code for these facts.

## Diagnostics

```python
@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: DiagnosticCode
    message: str
    span: SourceSpan | None = None
```

Every validation diagnostic is an error. The finding shape in the CLI keeps a
severity field because graphics scan messages can be warnings, but validation
never produces one.

`code` is a stable machine identifier (`SL-V###`). `message` is a sentence
about the source. `span` points into the original source. Every finding is
final: a project load either has the whole closure or raises.

A span is present when the model records one for the node the finding names.
Declarations, including equation and sequence names, carry a
`declaration_span`; the finding points at the declaration rather than at an
unrelated token.

The full code table lives in the rule registry, not in the enum. Every
`DiagnosticCode` has exactly one `Rule` in `validation/rules.py` with an id, an
enum name, a scope, a status, a summary, and optional details. `status` is one
`RuleStatus` value, so a rule cannot be both retired and unimplemented. It is
`active` when the validator emits the rule, `retired` when the form was proved
to load and the check was withdrawn or another rule already covers it, and
`unimplemented` when a code was reserved but no check exists yet.

`RULES`, `RULES_BY_ID`, and `RULES_BY_NAME` are the lookup tables. `find_rule`
accepts either `SL-V019` or `UNDEFINED_VARIABLE`, case-insensitively.
`render_markdown_table` produces the table below, and a test asserts that the
document and the registry agree, so a code cannot be added without appearing
here. `sattline rules` exposes the same data on the command line.

<!-- RULE-TABLE:START -->
| Id | Name | Status | Scope | Summary |
| --- | --- | --- | --- | --- |
| `SL-V001` | `DUPLICATE_DATATYPE_NAME` | active | declarations | A datatype name may be declared only once per unit and namespace. |
| `SL-V002` | `DUPLICATE_MODULETYPE_NAME` | active | declarations | A module-type name may be declared only once per unit and namespace. |
| `SL-V003` | `DUPLICATE_VARIABLE_NAME` | retired | declarations | A variable name may be declared twice. |
| `SL-V004` | `DUPLICATE_SIBLING_SUBMODULE` | active | declarations | Two siblings in one declaration scope may not share an instance label. |
| `SL-V005` | `OLD_NEW_ON_NON_STATE_VARIABLE` | active | code | `:Old` and `:New` require a State variable. |
| `SL-V006` | `OLD_NEW_ON_NON_STATE_FIELD` | active | code | `:Old` and `:New` require a State record field. |
| `SL-V007` | `WRITE_TO_CONST_VARIABLE` | active | code | A Const variable may not be assigned or written through an output argument. |
| `SL-V008` | `INIT_VALUE_TYPE_MISMATCH` | retired | declarations | An initial value must match its variable's datatype. |
| `SL-V009` | `BARE_DURATION_INIT` | retired | declarations | A duration variable needs a duration literal, not a bare string. |
| `SL-V010` | `BARE_TIME_INIT` | retired | declarations | A time variable needs a time literal, not a bare string. |
| `SL-V011` | `MALFORMED_DURATION_LITERAL` | active | declarations | A duration literal must be well formed. |
| `SL-V012` | `MALFORMED_TIME_LITERAL` | active | declarations | A time literal must be well formed. |
| `SL-V013` | `BUILTIN_WRONG_ARITY` | active | code | A builtin call must supply between its minimum and maximum argument count. |
| `SL-V014` | `BUILTIN_OUT_ARG_NOT_VARIABLE` | active | code | A builtin output argument must be a plain variable reference. |
| `SL-V015` | `STRING_LITERAL_CALL_ARGUMENT` | active | code | A string literal is not accepted in a call argument position. |
| `SL-V016` | `CONSECUTIVE_SEQUENCE_STEPS` | active | sfc | SFC steps must be separated by a transition. |
| `SL-V017` | `SEQUENCE_FORK_UNKNOWN_TARGET` | active | sfc | A SEQFORK target must name an SFC element in the module. |
| `SL-V018` | `BUILTIN_DATATYPE_TYPO` | active | declarations | A near miss of a builtin datatype name is reported as a typo. |
| `SL-V019` | `UNDEFINED_VARIABLE` | active | code | A code reference or assignment target must resolve to a declared variable or parameter. |
| `SL-V020` | `UNKNOWN_DATATYPE_NAME` | active | declarations | A datatype reference must resolve to a builtin or a declared DATATYPE. |
| `SL-V021` | `DUPLICATE_SFC_ELEMENT_NAME` | active | sfc | SFC step and transition names must be unique within a module. |
| `SL-V022` | `SFC_INIT_STEP_PLACEMENT` | retired | sfc | A sequence must contain exactly one init step in a valid position. |
| `SL-V023` | `SFC_ALTERNATIVE_BRANCH_START` | active | sfc | An ALTERNATIVESEQ branch must start with a SEQTRANSITION. |
| `SL-V024` | `SFC_PARALLEL_BRANCH_START` | active | sfc | A PARALLELSEQ branch must start and end with a SEQSTEP. |
| `SL-V025` | `DUPLICATE_RECORD_FIELD_NAME` | retired | declarations | A record may not declare the same field name twice. |
| `SL-V026` | `BUILTIN_DATATYPE_SHADOWED` | retired | declarations | A declaration may not reuse a builtin datatype name. |
| `SL-V027` | `PARAM_TRANSFER_TYPE_MISMATCH` | active | mappings | A submodule argument must be type compatible with the declared module-type parameter. |
| `SL-V028` | `OPERAND_NOT_NUMERIC` | active | code | Arithmetic and unary operators require integer or real operands. |
| `SL-V029` | `ASSIGNMENT_TYPE_MISMATCH` | active | code | An assigned value must have a datatype compatible with the target. |
| `SL-V030` | `CONDITION_NOT_BOOLEAN` | active | code | IF, ELSIF, WAIT_FOR, and Enable_ tail conditions must be boolean. |
| `SL-V031` | `ATTRIBUTE_COMBINATION_INVALID` | active | declarations | Declaration attributes must appear in an accepted order and combination. |
| `SL-V032` | `COORDINATE_NOT_REAL` | active | code | A coordinate value must be real. |
| `SL-V033` | `SEQUENCE_ENDS_WITH_STEP` | active | sfc | A closed sequence must end with a transition, not a step. |
| `SL-V034` | `RESERVED_NAME_DECLARED` | retired | declarations | `On` and `Off` may not be declared. |
| `SL-V035` | `OLD_STATE_NOT_WRITABLE` | active | code | The `:Old` state of a State variable is read-only. |
| `SL-V036` | `SEQUENCE_POSITION_INVALID` | active | sfc | SFC steps, transitions, and structural constructs must occupy valid positions. |
| `SL-V037` | `SEQUENCE_FORK_TARGET_KIND` | active | sfc | A SEQFORK on a step must target a transition, and the reverse. |
| `SL-V038` | `IDENTIFIER_TOO_LONG` | active | declarations | A declared identifier may be at most 20 bytes including quote delimiters. |
| `SL-V039` | `RESERVED_KEYWORD_NAME` | active | declarations | A declaration may not use a reserved SattLine keyword as its name. |
| `SL-V040` | `DATATYPE_TOO_FEW_FIELDS` | retired | declarations | A DATATYPE declaration must declare at least one field. |
| `SL-V041` | `COMPARE_INCOMPATIBLE_OPERANDS` | retired | code | Comparison operators require compatible operand datatypes. |
| `SL-V042` | `DIVISION_BY_ZERO` | retired | code | Division by a literal zero is rejected. |
| `SL-V043` | `LOGICAL_OPERAND_NOT_BOOLEAN` | active | code | Logical operators require boolean operands. |
| `SL-V044` | `TERNARY_BRANCH_TYPES_INCOMPATIBLE` | active | code | IF-expression branches must have compatible datatypes. |
| `SL-V045` | `STRING_ASSIGNMENT_NOT_ALLOWED` | active | code | A string variable is copied with CopyString or CopyVar, not assigned directly. |
| `SL-V046` | `BUILTIN_ARG_NOT_VARIABLE` | active | code | An `in var` builtin parameter requires a variable reference argument. |
| `SL-V047` | `BUILTIN_ARG_TYPE_MISMATCH` | active | code | A builtin argument must match its declared parameter datatype. |
| `SL-V048` | `PARAMETER_MAPPING_TARGET_UNKNOWN` | active | mappings | A mapping target must name a formal parameter the resolved definition exposes. |
| `SL-V049` | `PARAMETER_MAPPING_DUPLICATE_TARGET` | active | mappings | A module-type instance may map each parameter target only once. |
| `SL-V050` | `PARAMETER_MAPPING_TYPE_MISMATCH` | active | mappings | A module-type instance mapping value must match the parameter datatype. |
| `SL-V051` | `STEP_AUTO_VARIABLE_UNAVAILABLE` | active | code | A step or sequence accessor requires the matching SeqControl or SeqTimer flag. |
| `SL-V052` | `SEQUENCE_TRANSITION_AFTER_TRANSITION` | retired | sfc | A transition may not directly follow another transition. |
| `SL-V053` | `PARALLEL_BRANCH_INCOMPLETE` | retired | sfc | A parallel branch must contain a complete step sequence. |
| `SL-V054` | `SUBSEQTRANSITION_STARTS_WITH_STEP` | active | sfc | A SUBSEQTRANSITION body must start with a SEQTRANSITION. |
| `SL-V055` | `SEQUENCE_REQUIRES_INIT_STEP` | retired | sfc | A closed sequence must contain an init step. |
| `SL-V056` | `SEQUENCE_AMBIGUOUS_FORK_TARGET` | active | sfc | A SEQFORK target may not be declared more than once in a module. |
| `SL-V057` | `DATECODE_CONFLICT` | active | project | A unit may not declare one module type or datatype with two datecodes. |
| `SL-V058` | `UNKNOWN_MODULETYPE_NAME` | active | mappings | A module-type instance must name a declared type or one visible from a loaded dependency. |
| `SL-V059` | `NUMERIC_LITERAL_OUT_OF_RANGE` | active | code | A numeric literal that does not fit the 32-bit integer or real range is reported. |
| `SL-V060` | `PROCEDURE_IN_VALUE_POSITION` | active | code | A procedure call returns no value and cannot be used where a value is required. |
| `SL-V061` | `FUNCTION_IN_STATEMENT_POSITION` | active | code | A function call returns a value and cannot form a statement. |
| `SL-V062` | `CONSTANT_FORMAL_PARAMETER` | active | declarations | A formal module parameter cannot be declared Const. |
| `SL-V063` | `PRIVATE_MODULETYPE_INVOCATION` | retired | mappings | A private module type cannot be invoked directly from another unit. |
<!-- RULE-TABLE:END -->

### Numeric range findings quote the written literal

`SL-V059` fires for an integer literal outside the 32-bit range. The parser
normalises the stored value to the nearest bound, so the sentence must not quote
it: a written `2147483648` is reported as `2147483648`, not as the stored
`2147483647`. `IntLiteral.written` and `FloatLiteral.written` hold the token text
for exactly this purpose, and a hand-built literal without it falls back to the
stored value. The diagnostic span still covers the written literal. The
normalisation is the parser's own; the value the language stores for such a
literal is not established, only that it is out of range.

### Retired and unimplemented codes

`RETIRED_CODES` in `validation/rules.py` records the retired rules and why they
are not enforced. The enum members stay so existing imports and stored
diagnostics remain valid, but nothing emits them.

Disproved by loading the same source directly. The editor's UI refused to
*create* such a declaration, but the file loaded and parsed from disk. A UI
guard is not a parser rule:

- duplicate variable and record-field names;
- shadowing a builtin datatype;
- a datatype declaration with no fields;
- init value of a different datatype;
- bare duration or time init;
- misplaced or missing init step;
- a literal zero divisor (`DIVISION_BY_ZERO`): the valid full-grammar fixture
  divides by a literal zero, which is runtime semantics.

Superseded by a rule that already covers the shape:

- `SEQUENCE_TRANSITION_AFTER_TRANSITION` is covered by
  `SEQUENCE_POSITION_INVALID`;
- `PARALLEL_BRANCH_INCOMPLETE` is covered by `SFC_PARALLEL_BRANCH_START` and
  the position rules;
- `COMPARE_INCOMPATIBLE_OPERANDS` is superseded by numeric comparison operands
  in `OPERAND_NOT_NUMERIC`.

Do not reintroduce one of these without new, reproducible evidence.

No code is `unimplemented` today. The status is reserved for a code with no
check at all, so a future gap cannot be mistaken for an enforced rule.

## Relation to the project loader

The loader adds findings the single-file validator cannot know:

| Finding | Why it needs the project |
| --- | --- |
| `DATECODE_CONFLICT` | The same module type or datatype is declared with different datecodes within one unit |
| `UNKNOWN_MODULETYPE_NAME` | The validator emits it; a project load resolves the type through the ordered selector against the optional system root, containing unit, and effective direct dependency list in lookup order, so the finding is final |
| `PARAM_TRANSFER_TYPE_MISMATCH` | The formal parameter is in another file |
| `PARAMETER_MAPPING_TARGET_UNKNOWN` | The formal parameter is in another file |
| `PARAMETER_MAPPING_TYPE_MISMATCH` | The formal parameter is in another file |

The loader scopes datecode conflicts and duplicate declarations to the unit
that declares them. Unrelated programs that happen to declare the same name
never conflict with each other. The written datecode is preserved on the AST,
and the effective reduced value subtracts 2,000,000,000 once when the written
value is at or above that threshold; datecode comparison uses the effective
value. Duplicate record and module-type findings are independent of datecodes.
`PRIVATE_` is recorded as declaration metadata and does not block a direct
invocation from another unit; `SL-V063` is retired.
Definition selection takes the requester unit, name, namespace, and effective
dependency list. It checks the optional system root, the requester's own local
declaration, then ordered external units; loading still walks the transitive
closure. A successful selection carries the definition, its owning unit, and
the dependency entry that supplied it. Multiple dependencies do not raise an
ambiguity error because order chooses one. The effective dependency list keeps
the first position of each folded name and is searched in reverse, so the last
listed unique dependency has first choice, and loading walks the effective
edges from the end of the list.

## What validation deliberately does not do

- It does not verify graphics bindings against variables or assets.
- It does not compute metrics, dead code, or data flow.
- It does not enforce style or naming conventions beyond the language limit.
- It does not compare two files semantically. `sattline diff` compares finding
  and structural counts, not meanings.
- It does not decide whether the program is correct for its machine.

Those are consumer concerns. The package supplies the facts; the consumer
applies its policy.

## Open questions

These are language questions the repository evidence does not settle. Each rule
stays on the narrow side: it reports only what it can prove, and stays silent
where the source is merely unproven.

| Question | Current behaviour |
| --- | --- |
| Is an `AnyType` coordinate tail legal? | `SL-V032` exempts it, because `AnyType` proves nothing about the value. The tail is unproven rather than accepted. |
| Does an out-of-range integer literal keep a value, and which one? | The parser normalises it to the 32-bit bound and records `clamped=True` alongside the written text. What the language stores or reports is not established, so no rule claims the stored value is the language's. |
| Can `SL-V048` distinguish a formal deleted from the resolved definition from a misspelled target? | No. The finding names both causes, because the mapping and the definition are separate files and the validator sees only directly visible definitions. |
| Is a call name absent from the universal builtin catalogue a missing builtin? | No. Configuration supplies 133 further registrations outside the universal table, so an unrecognised name stays unresolved and receives no definitive missing-name error. |

## Adding a rule

1. Prove the rule is real: a fixture, a public manual, or a black-box check.
   The `RETIRED_CODES` list exists because a plausible rule without proof is a
   bug.
2. Add a `DiagnosticCode` member. Do not reuse a code for a different rule.
3. Add the matching `Rule` to `validation/rules.py`: summary, scope, and
   status. The registry test fails until every code has exactly one entry.
4. Put the rule in the owning module: declarations in `declarations.py`, code
   and SFC in `code.py`, type facts in `typing.py`, and so on.
5. Emit a `Diagnostic` with a sentence and a `span` when one is available.
6. Add the fixture to `tests/fixtures/corpus/invalid/` or
   `tests/fixtures/corpus/edge_cases/`, and the golden expectation to
   `tests/fixtures/validation/expectations.json`.
7. Add a focused test.
8. Update this document, then run `python scripts/gen_rule_table.py` to refresh
   the rule table.

## Tests that pin validation

| Test | What it protects |
| --- | --- |
| `tests/parser/test_validation_rules.py` | Rule behaviour |
| `tests/parser/test_validation_types.py` | Type rules, duration and time payloads, temporal accessors, and literal inference |
| `tests/parser/test_wave4_validation.py` | Operation decision tables, duplicate declarations, constant formals, aliases, duration and time ranges, datecode reduction, module-type `GLOBAL` mappings, and retired private invocation |
| `tests/parser/test_validation_expectations.py` | Golden manifest agreement |
| `tests/parser/test_parser_core_sequence_positions.py` | SFC body shapes |
| `tests/parser/test_moduletype_declarations.py` | Declarations and transfers |
| `tests/project/test_project_validation.py` | Project-scope validation |
