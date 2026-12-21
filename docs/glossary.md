# Glossary

## Language and files

| Term | Meaning |
| --- | --- |
| SattLine | The PLC programming language and file format this package reads. The name is used only to describe the format. |
| BasePicture | The root AST node for one parsed source unit. It is also the name of the root module in the grammar. |
| Module | A nested executable unit. `SingleModule` has a body; `FrameModule` is a pure container; `ModuleTypeInstance` references a named type. |
| Module type | A reusable module definition (`ModuleTypeDef`) that instances reference. It may be declared in this file or in a dependency. |
| ModuleDef | The layout and graphics section of a module: clipping clause, grid, layers, graph objects, interactor objects. |
| ModuleCode | The executable section: sequences and equation blocks. |
| Sequence | An SFC program unit. It contains steps, transitions, alternatives, parallels, and subsequences. |
| Equation | The node produced by the `equationblock` rule (`EQUATIONBLOCK` or `EQUATIONS`). The rule also carries the optional name, coordinates, size, and layer. |
| SFC | Sequential function chart. The step and transition model used by a `Sequence`. |
| Program | In this package, one loaded code artifact (one `.x` or `.s` file). Not one top-level executable program. |
| Unit | One program or library as the loader sees it: the code body plus its dependency sidecar, graphics companion, and distribution companion. Draft is `.s`/`.l`/`.g`/`.p`; official is `.x`/`.z`/`.y`/`.q`. |
| Artifact | A file the project layer can resolve: a code body, a dependency sidecar, a graphics companion, or a distribution companion. |
| Target | A program name passed to `SattLineProject.load`. Its closure is loaded. |
| Root | A directory the project layer searches. Each root is a library. |
| Sidecar | A `.l` / `.z` file that lists a program's declared dependencies. |
| Companion | A `.g` / `.y` graphics file paired with a code body. |
| Distribution companion | A `.p` / `.q` file that records the systems a unit is sent to. |
| Executing system | One target listed under `ExecutingSystems` in a distribution companion. Configuration, not proof of a running unit. |
| Source-code system kind | `Owner` or `System` under `SourceCodeSystems`; every `Owner` declaration is preserved. |
| Distribution fact | A typed observation about distribution consistency, such as multiple owners, an unrecognised kind, or an overlong name. Facts do not encode lint policy. |
| Download setting | Named `Download` values (`ShortStopReconfig`, `LowMemReconfig`, `InitDownload`, `NoDownload_ShortStop`, `NoDownload_LowMem`) or Boolean values in the alternate version family, with written and effective values kept separately. |
| Fallback policy | Whether source selection may cross between `.s` and `.x`; separate from draft/official selection, with strict as the project-loading default. |
| Datecode | A numeric version attached to a module type or datatype. The parser preserves absence; it never invents one. |
| Draft | `.s` code, `.l` dependencies, `.g` graphics, `.p` distribution. |
| Official | `.x` code, `.z` dependencies, `.y` graphics, `.q` distribution. |

## Grammar and parsing

| Term | Meaning |
| --- | --- |
| Terminal | A lexer token, such as `NAME`, `REAL`, or `SEMICOLON`. |
| Rule | A parser production, such as `sequence` or `variable_group`. |
| Contextual lexer | A Lark lexer that selects accepted terminals from the current parser state. |
| SattLineLexer | The custom contextual lexer that models nested comments. |
| Extra | A terminal Lark can accept between any two tokens, such as whitespace. |
| LALR | The parser algorithm Lark uses here. It is deterministic and table-driven. |
| Priority | A terminal precedence, used by the `NOTAIL` tokens. |
| `NOTAIL` | A value terminal with a negative lookahead so a trailing `:` is not consumed as part of the value. |
| Opaque region | A string literal or `(* ... *)` comment that the decoder must not rewrite. |
| Marker | A compact `#NN` code in a compressed source. |
| Coded stream | A binary-framed source with header `\x80 3.1`. |

## Provenance

| Term | Meaning |
| --- | --- |
| Original source | The text or bytes the caller supplied, before any decoding. |
| Normalized text | The decoded text the Lark parser sees. |
| Source document | A `SourceDocument`: original text, normalized text, and the map between them. Import it from `sattline_parser.preprocessing`. |
| Character map | `SourceDocument.char_map`, a read-only `tuple[int, ...] \| None` with one entry per normalized character (`None` for an identity document). |
| `GENERATED` | The sentinel for a normalized character with no exact original offset. |
| Anchor | The nearest preceding real source offset used for a generated character. |
| Remap | Rewrite a position from normalized to original coordinates. |
| Span | A half-open `[start, end)` range plus one-based line and column. In this package, `SourceSpan`. |

## AST

| Term | Meaning |
| --- | --- |
| `SLTransformer` | The Lark transformer that builds the AST. |
| Mixin | One responsibility module of the transformer. |
| `CodeComment` | A preserved `(* ... *)` comment with its role and span. |
| `SLExpression` | The union of every expression node. |
| `SLStmt` | The union of statement nodes. |
| `CodeItem` | A statement or comment inside a code list. |
| `SFCBodyItem` | An SFC node or comment inside a sequence body. |
| `VarRef` | A variable or dotted field reference, optionally with `:Old` or `:New`. |
| `BinOp` | A binary arithmetic node. Chains fold left. |
| `BoolOp` | An n-ary `OR` or `AND` node. |
| `TernaryOp` | An expression-context `IF`/`ELSIF`/`ELSE`/`ENDIF`. |
| `IfStmt` | A statement-context `IF`/`ELSIF`/`ELSE`/`ENDIF`. |

## Validation

| Term | Meaning |
| --- | --- |
| Diagnostic | One validation finding: code, message, span. It is always an error. |
| Rule code | A stable `SL-V###` identifier. |
| Severity | A CLI finding field: `error` for parse, decode, project-load, and validation findings and graphics scan errors; `warning` for graphics scan warnings. |
| Scope | A chain of variable declarations: module parameters and locals, then enclosing modules. |
| Type graph | An owner-aware, case-insensitive map from record datatype to its fields. |
| Builtin record | A record datatype whose fields come from `builtins/records.py`. |
| Retired code | A diagnostic id no longer emitted because the rule was disproved. The id stays reserved so it cannot be reused. |
| `INVOKED` | Type bindings in every loaded file, plus full checks for targets and transitively invoked dependency module types. |
| `FULL` | Type bindings and full checks in every loaded file. |
| `NONE` | Type bindings in every loaded file; no additional validation. |

## Project layer

| Term | Meaning |
| --- | --- |
| `SattLineProject` | The loaded registry and derived dependency graph. |
| `SattLineProgram` | One loaded source artifact with its code, graphics, dependencies, and diagnostics. |
| `DependencyGraph` | Canonical nodes and declared edges. |
| Dependency entry | One raw sidecar line with its raw text, source span, extracted logical name, decoded effective name, delivered name after the 100-byte native limit, and duplicate and normalization facts. |
| Closure | A program plus its transitive dependencies, which loading still walks. |
| Post-order | Dependencies are registered before their consumers. |
| Visible definition | A datatype or module type a unit can resolve through ordered selection: the optional system root, its own declarations, then its effective direct dependency list in lookup order. Loading closure is separate and does not by itself make a transitive definition visible. |
| Reachability | The walk from a target's module tree into the module types it invokes. |
| Expanded module instance | One concrete program, module, frame, or module-type invocation with a fully qualified runtime path and resolved parameter bindings. |
| Effective storage identity | The final owning unit, module path, root and field path, and field offset after parameter aliases resolve; aliases to one actual storage share it. |
| Storage inventory | The expanded module instances, unique leaf storage locations, effective modifiers, and explicit unresolved coverage gaps for a project. |
| Authoritative graphics binding | A binding read by the sequential cursor reader from a valid top-level line or record field before positioning is lost. |
| Inspection binding | A regex-scanner candidate that is never authoritative and never resolves a code variable. |
| Lookup cache | A JSON cache of `(kind, name, mode) -> (base, extension)` resolutions. |
| AST cache | An HMAC-signed compact typed-codec cache of parsed `BasePicture` values. |
| Hermetic load | A load with no `cache_dir` and no injected cache handles: the project caches neither read nor write; the separate Lark grammar cache may still be written. |

## CLI

| Term | Meaning |
| --- | --- |
| Finding | The one reportable-problem shape the CLI emits. |
| Rule | The machine finding identifier carried by JSON and SARIF; text output of `check`, `parse`, `query`, `review`, and `graphics` omits it, while `rules` lists ids and names and `diff` text prints names. |
| Schema | A versioned JSON document id, `sattline.v1.<command>`. |
| `--fail-on` | Which findings turn the exit code into `1`: `none` or `error`. |
| `--jsonl` | A command-specific line stream: finding or row objects per line, with a summary object for finding-reporting commands and a single compact tagged document for single-unit commands. See [cli.md](cli.md#output-modes). |
| Exit code | `0` clean, `1` findings, `2` usage/input/output, `3` internal, `130` interrupted. |
